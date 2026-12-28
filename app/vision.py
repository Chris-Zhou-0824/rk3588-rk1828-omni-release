"""Persistent RGB448 -> 64x4096 FP16. No frame persistence or camera access."""
import fcntl
import os
from pathlib import Path
import select
import subprocess
import sys
import threading
import time


class Vision28:
    def __init__(self, root, model, lock_fd, timeout=60):
        if model not in ("mini",):
            raise ValueError("unknown visual profile")
        self.base = Path(root).resolve().parent
        self.fd, self.timeout = lock_fd, timeout
        self.ready = threading.Event()
        self.bad = False

    def __enter__(self):
        # The binary uses fd 3 for tensor bytes and stderr for diagnostics.
        bdf=os.environ.get('MINIAV_SECOND','0004:41:00.0')
        env = dict(os.environ, LD_LIBRARY_PATH='/usr/lib', LC_ALL='C')
        for key in ('LD_PRELOAD','NETWORK_SOCKET_DEVICES'):
            env.pop(key,None)
        self.p = subprocess.Popen(['bash','-c','exec 3>&1 1>&2; exec "$PWD/bin/vision_stream" "$PWD/models/vision" "$1" --fd3','vision',bdf],
            cwd=self.base, env=env, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.reader = threading.Thread(target=self._logs, daemon=True)
        self.reader.start()
        try:
            deadline = time.monotonic() + self.timeout
            while not self.ready.wait(.1):
                if self.p.poll() is not None:
                    raise RuntimeError("vision startup exit %s" % self.p.returncode)
                if time.monotonic() > deadline:
                    raise TimeoutError("vision startup")
            return self
        except BaseException:
            self.__exit__(*sys.exc_info())
            raise

    def _logs(self):
        for line in self.p.stderr:
            if line.strip() == b"READY":
                self.ready.set()
            else:
                sys.stderr.write(line.decode("utf8", "replace"))

    def encode(self, rgb):
        if self.bad:
            raise RuntimeError("discard failed vision session")
        data = memoryview(rgb).cast("B")
        if len(data) != 602112:
            raise ValueError("expected 448x448 RGB8")
        p, out = self.p, bytearray()
        self.bad = True
        deadline = time.monotonic() + self.timeout
        while data or len(out) < 524288:
            r, w, _ = select.select([p.stdout], [p.stdin] if data else [], [],
                                     max(0, deadline-time.monotonic()))
            if not r and not w:
                raise TimeoutError("vision frame")
            if w:
                data = data[os.write(p.stdin.fileno(), data[:4096]):]
            if r:
                part = os.read(p.stdout.fileno(), 524288-len(out))
                if not part:
                    raise EOFError("truncated image features")
                out.extend(part)
        self.bad = False
        return bytes(out)

    def __exit__(self, typ, exc, tb):
        self.p.stdin.close()
        try:
            self.p.wait(15)
        except subprocess.TimeoutExpired:
            self.p.terminate()
            self.p.wait(10)
        self.reader.join(2)
        self.p.stdout.close()
        self.p.stderr.close()
        if typ is None and self.p.returncode:
            raise RuntimeError("vision exit %d" % self.p.returncode)
