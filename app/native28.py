"""One persistent dual-stage RKNN process. One caller serializes all requests."""
import json
import os
from pathlib import Path
import select
import struct
import subprocess
import sys
import threading
import time


class Native28:
    def __init__(self, root, model="mini", lock_fd=None, interrupt=False, force_listen=0, timeout=90):
        if model not in ("mini",) or not 0 <= force_listen <= 999:
            raise ValueError("invalid profile or force_listen")
        self.root, self.model, self.timeout = Path(root).resolve(), model, timeout
        self.env = dict(os.environ, C28_INTERRUPT=str(int(interrupt)),
                        C28_FORCE_LISTEN=str(force_listen), C28_LOCK_FD="" if lock_fd is None else str(lock_fd))
        self.fds = () if lock_fd is None else (lock_fd,)
        self.ready = threading.Event()

    def __enter__(self):
        self.proc = subprocess.Popen(["bash", "llm.sh", self.model], cwd=self.root, env=self.env,
            pass_fds=self.fds, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.thread = threading.Thread(target=self._logs, daemon=True)
        self.thread.start()
        try:
            deadline = time.monotonic() + self.timeout
            while not self.ready.wait(.1):
                if self.proc.poll() is not None:
                    raise RuntimeError("engine exit before READY: %s" % self.proc.returncode)
                if time.monotonic() >= deadline:
                    raise TimeoutError("engine startup")
            return self
        except BaseException:
            self.__exit__(*sys.exc_info())
            raise

    def _logs(self):
        for line in self.proc.stderr:
            if line.strip() == b"READY":
                self.ready.set()
            else:
                sys.stderr.write(line.decode("utf8", "replace"))

    def _request(self, frame):
        p = self.proc
        data = memoryview(frame)
        deadline = time.monotonic() + self.timeout
        out = bytearray()
        while not out.endswith(b"\n"):
            r, w, _ = select.select([p.stdout], [p.stdin] if data else [], [],
                                     max(0, deadline - time.monotonic()))
            if not r and not w:
                raise TimeoutError("engine step")
            if w:
                data = data[os.write(p.stdin.fileno(), data[:4096]):]
            if r:
                part = os.read(p.stdout.fileno(), 4096)
                if not part or len(out) > 65536:
                    raise IOError("truncated or oversized response")
                out.extend(part)
        result = json.loads(out)
        if "error" in result:
            raise RuntimeError(result["error"])
        return result

    def step(self, seq, ids, rows):
        if len(rows) not in (81920, 606208) or len(ids) > 2048 or ids.count(128244) * 8192 != len(rows):
            raise ValueError("invalid rows or placeholders")
        frame = struct.pack("<4sIII", b"U028", seq, len(ids), len(rows)//8192)
        result = self._request(frame + struct.pack("<%di" % len(ids), *ids) + bytes(rows))
        if result["seq"] != seq:
            raise IOError("out of order")
        return result

    def reset(self):
        if self._request(struct.pack("<4sIII", b"R028", 0, 0, 0)) != {"reset": True}:
            raise IOError("failed KV reset")

    def __exit__(self, typ, exc, tb):
        p = self.proc
        p.stdin.close()
        try:
            p.wait(20)
        except subprocess.TimeoutExpired:
            p.terminate()
            p.wait(20)
        self.thread.join(2)
        p.stdout.close()
        p.stderr.close()
        if typ is None and p.returncode:
            raise RuntimeError("engine exit %s" % p.returncode)
