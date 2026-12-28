"""RockTTS V1 child process for the existing C17 turn and camera controller."""
import asyncio
import os
from pathlib import Path
import select
import struct
import subprocess
import tempfile
import time

from front import check
HERE = Path(__file__).resolve().parent.parent / 'rocktts'


class Voice:
    def __init__(self):
        self.read_fd, out = os.pipe()
        env = dict(os.environ, LD_LIBRARY_PATH=str(HERE/'lib'))
        self.p = None
        try:
            try:
                self.p = subprocess.Popen(['unshare','-n','./probe','--pipe',str(out)],
                    stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    pass_fds=(out,), cwd=HERE, env=env, bufsize=0)
            finally:
                os.close(out)
            check(self.header(time.monotonic()+20) == -1, 'V1 startup')
        except BaseException:
            self.close()
            raise

    def read(self, n, until):
        data = bytearray()
        while len(data)<n:
            if not select.select([self.read_fd], [], [], max(0.,until-time.monotonic()))[0]:
                raise TimeoutError('V1 callback timeout')
            part = os.read(self.read_fd,n-len(data))
            if not part:
                raise RuntimeError('V1 worker exited')
            data.extend(part)
        return bytes(data)

    def header(self, until):
        return struct.unpack('<i',self.read(4,until))[0]

    def render_text(self, text, push, stopped):
        payload = ' '.join(text.split()).encode('utf-8')
        check(payload and len(payload)<=500 and b'\x00' not in payload, 'V1 text')
        if stopped():
            return
        start = time.monotonic()
        request = b'turn\t'+payload+b'\n'
        check(self.p.stdin.write(request)==len(request),'V1 request')
        samples = blocks = 0
        # Consume through the end marker even after a cut. Never pass stale PCM
        # on to the next turn. The SDK can finish a short request in one callback.
        while True:
            n = self.header(start+16)
            if n==0:
                break
            check(0<n<=360000-samples, 'V1 invalid length')
            data = self.read(2*n,start+16)
            if not blocks:
                first = time.monotonic()-start
            blocks += 1
            samples += n
            for off in range(0,len(data),48000):
                if stopped() or not push(data[off:off+48000]):
                    break
        check(samples>0, 'V1 empty answer')
        print('V1 PCM',samples,'blocks',blocks,'first_ms',round(1000*first,2),
              'drain_ms',round(1000*(time.monotonic()-start),2),flush=True)

    def close(self):
        os.close(self.read_fd)
        if self.p is not None:
            self.p.stdin.close()
            try:
                self.p.wait(timeout=4)
            except subprocess.TimeoutExpired:
                self.p.kill()
                self.p.wait()
