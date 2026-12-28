"""Live video requires an explicit Camera(live=True) context. No disk recording."""
from collections import deque
from pathlib import Path
import struct
import subprocess
import threading
import time

from frame_window import FrameWindow, Selection, RGB_BYTES

HEADER = struct.Struct("<4Q")
MAGIC = 0x313056413731434F


def micros():
    return time.monotonic_ns() // 1000


def _read(pipe, size):
    data = bytearray()
    while len(data) < size:
        piece = pipe.read(size-len(data))
        if not piece:
            raise EOFError("truncated or closed video pipe")
        data.extend(piece)
    return bytes(data)


def read_frame(pipe, previous):
    magic, pts, seq, size = HEADER.unpack(_read(pipe, HEADER.size))
    if magic != MAGIC or size != RGB_BYTES or seq <= previous:
        raise ValueError("invalid frame header")
    return pts, seq, _read(pipe, size)


class ReplayFrames:
    """Monotonic history independent of VAD, sliced by C16's completed speech interval."""
    def __init__(self, *, max_age_us=2_500_000, max_skew_us=200_000, capacity=64):
        self.window = FrameWindow(max_age_us=max_age_us, max_skew_us=max_skew_us,
                                  capacity=capacity)
        self.history = deque(maxlen=capacity)
        self.lock = threading.Lock()
        self.last_pts = self.epoch = self.last_end = -1
        self.evicted = None
        self.error = None
        self.closed = False

    def feed(self, pts_us, rgb, now_us):
        if type(pts_us) is not int or type(now_us) is not int or not 0 <= pts_us <= now_us:
            raise ValueError("invalid monotonic timestamp")
        if type(rgb) is not bytes or len(rgb) != RGB_BYTES:
            raise ValueError("expected immutable RGB448")
        with self.lock:
            if self.closed:
                raise RuntimeError("video closed")
            if pts_us <= self.last_pts:
                raise ValueError("duplicate or out-of-order frame")
            self.last_pts = pts_us
            if pts_us < self.last_end:
                return
            if len(self.history) == self.history.maxlen:
                self.evicted = self.history[0][0]
            self.history.append((pts_us, rgb))

    def select(self, epoch, start_us, end_us, now_us=None):
        with self.lock:
            now = micros() if now_us is None else now_us
            if self.error or self.closed:
                return Selection("camera_error", epoch, end_us, now)
            if epoch <= self.epoch or start_us < self.last_end:
                return Selection("wrong_turn", epoch, end_us, now)
            if not 0 <= start_us < end_us <= now:
                return Selection("invalid_pts", epoch, end_us, now)
            self.window.begin(epoch, start_us)
            self.epoch, self.last_end = epoch, end_us
            while self.history and self.history[0][0] < end_us:
                pts, rgb = self.history.popleft()
                if pts >= start_us:
                    self.window.push(epoch, pts, rgb, now)
            choice = self.window.select(epoch, end_us, now)
            if choice.status == "missing" and self.evicted is not None and self.evicted >= start_us:
                return Selection("evicted", epoch, end_us, now)
            return choice

    def validate(self, pick, now_us=None):
        with self.lock:
            now = micros() if now_us is None else now_us
            if self.error or self.closed:
                return Selection("camera_error", pick.turn, pick.end_us, now)
            return self.window.validate(pick, now)

    def cancel(self, epoch):
        with self.lock:
            return self.window.cancel(epoch)

    def close(self):
        with self.lock:
            self.closed = True
            self.history.clear()
            if self.epoch >= 0:
                self.window.cancel(self.epoch)


class Camera(ReplayFrames):
    def __init__(self, *, live=False, **kwargs):
        if live is not True:
            raise ValueError("use ReplayFrames offline or explicitly set live=True")
        super().__init__(**kwargs)
        self.proc = self.reader = None
        self.ready = threading.Event()
        self.stopping = threading.Event()

    def _pump(self):
        seq = 0
        try:
            while True:
                pts, seq, rgb = read_frame(self.proc.stdout, seq)
                if not self.stopping.is_set():
                    self.feed(pts, rgb, micros())
                    self.ready.set()
        except Exception as exc:
            if not self.stopping.is_set():
                with self.lock:
                    self.error = type(exc).__name__
                self.ready.set()
                if self.proc.poll() is None:
                    self.proc.terminate()
        finally:
            self.proc.stdout.close()

    def __enter__(self):
        if self.closed or self.proc is not None:
            raise RuntimeError("single-use camera")
        self.proc = subprocess.Popen([Path(__file__).with_name("video36"), "--live"],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        try:
            self.reader = threading.Thread(target=self._pump, name="video62", daemon=True)
            self.reader.start()
            if not self.ready.wait(6) or self.error:
                raise RuntimeError("video62 did not deliver a valid frame")
            return self
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.closed:
            return
        self.stopping.set()
        if self.proc:
            self.proc.stdin.close()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
            if self.reader and self.reader.ident is not None:
                self.reader.join(timeout=2)
            else:
                self.proc.stdout.close()
        super().close()

    def __exit__(self, kind, exc, tb):
        self.close()
        if not kind and (self.error or self.proc.returncode != 0 or self.reader.is_alive()):
            raise RuntimeError("video62 capture or shutdown failed")
