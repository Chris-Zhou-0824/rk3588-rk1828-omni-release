"""A bounded 24 kHz callback and paced 48 kHz stereo sink. No capture."""
import queue
import subprocess
import threading
import time
import numpy as np
import front
from front import check


def stereo(block):
    x = np.frombuffer(block, '<i2').astype(np.float64)
    check(0 < len(x) <= 48000, 'invalid chunk')
    # Bound the playback level of every block to the C9 maximum peak.
    up = np.empty(len(x)*2, dtype=float)
    up[::2] = x
    up[1:-1:2] = .5*(x[1:]+x[:-1])
    up[-1] = x[-1]
    up *= min(1., 1638/max(1., float(np.abs(up).max())))
    return np.repeat(np.rint(up).astype('<i2'), 2).tobytes()


class Player:
    def __init__(self, audible=False, buffer_s=.30):
        self.audible = audible
        self.buffer_s = buffer_s
        self.packets = queue.Queue(maxsize=6)
        self.cancelled = threading.Event()
        self.failure = None
        self.proc = None
        self.start = time.monotonic()
        self.first = None
        self.frames = 0
        self.gaps = []
        self.thread = threading.Thread(target=self.play, name='pcm-playback')

    def plan(self, count):
        # One second of PCM arrives per full block. The longer start delay
        # covers an unknown or CPU-rendered tail without delaying all replies.
        tail = 2*(3+count%25) if count is not None else None
        if count is not None and count < 25:
            self.buffer_s = 0.
        elif count is not None and count <= 75 and tail in {26,28,42,48}:
            self.buffer_s = .35
        else:
            self.buffer_s = 1.70
        print('BUFFER', 'known_codes', count, 'tail_frames', tail, 'seconds', self.buffer_s)

    def push(self, pcm):
        if self.failure:
            raise self.failure
        if self.cancelled.is_set():
            return False
        self.packets.put(pcm, timeout=3)
        return True

    def play(self):
        try:
            cmd = front.command()
            if not self.audible:
                cmd[cmd.index('-D')+1] = 'null'
            packet = self.packets.get(timeout=20)
            if packet is None or self.cancelled.wait(self.buffer_s):
                return
            self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
            clock = time.monotonic()
            while packet is not None and not self.cancelled.is_set():
                block = stereo(packet)
                late = time.monotonic()-clock
                if late > .025:
                    self.gaps.append(round(late,4))
                    clock += late
                for start in range(0,len(block),3840):
                    if self.cancelled.wait(max(0.,clock-time.monotonic())):
                        break
                    part = block[start:start+3840]
                    self.proc.stdin.write(part)
                    self.proc.stdin.flush()
                    if self.first is None:
                        self.first = time.monotonic()-self.start
                    self.frames += len(part)//4
                    clock += len(part)/192000
                if self.cancelled.is_set():
                    break
                packet = self.packets.get(timeout=10)
            if not self.cancelled.is_set():
                self.cancelled.wait(max(0.,clock-time.monotonic()))
                self.proc.stdin.close()
                check(self.proc.wait(timeout=5)==0, 'aplay error')
                err = self.proc.stderr.read()
                check(not err, 'ALSA warning '+err[:120].decode(errors='replace'))
        except BaseException as e:
            self.failure = e
            self.cancelled.set()
        finally:
            if self.proc:
                if self.proc.poll() is None:
                    self.proc.kill()
                    self.proc.wait()
                try:
                    self.proc.stdin.close()
                except BrokenPipeError:
                    pass
                self.proc.stderr.close()

    def __enter__(self):
        if self.audible:
            check(front.idle() and 'values=off' in front.get(46) and
                  'values=off' in front.get(41), 'speaker already active')
            self.before = front.digest()
        try:
            if self.audible:
                front.change('on')
            self.thread.start()
            return self
        except BaseException:
            if self.audible:
                front.change('off')
            raise

    def __exit__(self, kind, exc, tb):
        try:
            if kind:
                self.cancelled.set()
            if self.thread.is_alive():
                self.packets.put(None,timeout=5)
            self.thread.join(timeout=18)
            if self.thread.is_alive():
                self.cancelled.set()
                if self.proc and self.proc.poll() is None:
                    self.proc.kill()
                self.thread.join(timeout=3)
                raise TimeoutError('playback did not drain')
            if self.failure and not kind:
                raise self.failure
        finally:
            if self.audible:
                front.change('off')
                time.sleep(.35)
                check(front.idle() and self.before == front.digest(), 'mixer not restored')
        print('PLAYBACK', 'rk730' if self.audible else 'null', 'first_s', round(self.first or 0,4),
              'frames', self.frames, 'gaps', self.gaps, flush=True)
