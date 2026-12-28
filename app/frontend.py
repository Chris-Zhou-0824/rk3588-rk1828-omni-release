"""16 kHz PCM16LE -> streaming Whisper Mel -> C17 projected FP16 rows."""
import os
from pathlib import Path
import re
import select
import struct
import subprocess
import sys
import threading
import time

import numpy as np


class Mel:
    def __init__(self, assets):
        assets = Path(assets)
        self.hann = np.fromfile(assets / "hann.f32", "<f4").reshape(400)
        self.filters = np.fromfile(assets / "mel_filters.f32", "<f4").reshape(201, 80).T.copy()
        self.pending = bytearray()
        self.buffer = np.zeros(560, dtype=np.float32)
        self.stable = np.empty((80, 0), dtype=np.float32)
        self.units = 0

    def push(self, pcm):
        """Accept arbitrary byte fragments, emit one 33280-byte block per full second."""
        self.pending.extend(pcm)
        blocks = []
        while len(self.pending) >= 32000:
            x = np.frombuffer(self.pending[:32000], "<i2").astype(np.float32) / 32768
            del self.pending[:32000]
            blocks.append(self._block(x))
        return blocks

    def _spec(self, frames):
        stft = np.fft.rfft(frames * self.hann, axis=1)
        power = (stft.real**2 + stft.imag**2).astype(np.float32)
        return np.log10(np.maximum(self.filters @ power.T, 1e-10))

    def _block(self, x):
        self.buffer = np.concatenate((self.buffer, x))
        slid = self.buffer.size >= 480000
        if slid:
            self.buffer = self.buffer[160000:].copy()
            self.stable = self.stable[:, 1000:].copy()
        # The centered 400-sample window has two left-reflected frames.
        # Keep only stable spectra. Recompute both boundaries on a slide.
        shifted = np.pad(self.buffer, 200, mode="reflect")
        # Board image carries NumPy 1.19, before sliding_window_view.
        frames = np.lib.stride_tricks.as_strided(
            shifted, shape=(len(self.buffer) // 160, 400),
            strides=(160 * shifted.itemsize, shifted.itemsize), writeable=False)
        if slid:
            self.stable[:, :2] = self._spec(frames[:2])
        spec = np.concatenate((self.stable, self._spec(frames[self.stable.shape[1]:])), axis=1)
        count = (len(self.buffer) - 200) // 160 + 1
        self.stable = spec[:, :count]
        # 560 samples of initial padding means T = 100*N+3. The last
        # spectrum contributes to peak normalization, not emitted features.
        end = count - 1
        block = spec[:, max(0, end - 104):end]
        floor = spec.max() - 8 if len(self.buffer) >= 80000 else -10
        block = (np.maximum(block, floor) + 4) / 4
        if not self.units:
            block = np.pad(block, ((0, 0), (2, 0)))
        if block.shape != (80, 104) or not np.isfinite(block).all():
            raise ValueError("bad streaming Mel")
        self.units += 1
        return block.astype("<f4", copy=False).tobytes()


class APM:
    """One C17 encoder per conversation. The owner shares the pipeline lock with the LLM."""
    def __init__(self, root, device, lock_fd, timeout=40):
        self.root, self.device, self.lock_fd = Path(root).resolve(), device, lock_fd
        self.timeout = timeout
        self.process = None
        self.resets = 0
        self.failed = False
        marker = self.root / "fastreset"
        self.fastreset = marker.is_file()
        if self.fastreset and (device == "rk3588" or marker.read_bytes() != b"C29-R1\n"):
            raise ValueError("incompatible APM reset protocol")
        if device != "rk3588" and not re.fullmatch(r"[0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7]", device):
            raise ValueError("explicit PCIe BDF required")

    def __enter__(self):
        os.fstat(self.lock_fd)  # owner has already locked this open file description
        self.ready = threading.Event()
        local = self.device == "rk3588"
        lib = os.environ.get("AUDIO_RKNN_LIB", "/opt/rkros/rkros_npu2/lib") if local else "/usr/lib"
        self.process = subprocess.Popen(
            ["./apm29"] if local else ["./sage_apm", self.device], cwd=self.root,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            pass_fds=(self.lock_fd,), env=dict(os.environ, LD_LIBRARY_PATH=lib))
        self.reader = threading.Thread(target=self._diagnostics, daemon=True)
        self.reader.start()
        try:
            deadline = time.monotonic() + self.timeout
            while not self.ready.wait(.1):
                if self.process.poll() is not None:
                    raise RuntimeError("APM failed during initialization")
                if time.monotonic() >= deadline:
                    raise TimeoutError("APM initialization")
            return self
        except BaseException:
            self.__exit__(*sys.exc_info())
            raise

    def _diagnostics(self):
        for line in self.process.stderr:
            if line.strip() == b"READY":
                self.ready.set()
            else:
                sys.stderr.write(line.decode("utf8", "replace"))

    def encode(self, mel):
        if len(mel) != 33280 or not np.isfinite(np.frombuffer(mel, "<f4")).all():
            raise ValueError("APM needs one 80x104 FP32 block")
        dst = self._exchange(mel, 81920)
        if not np.isfinite(np.frombuffer(dst, "<f2")).all():
            self.failed = True
            raise ValueError("nonfinite audio rows")
        return dst

    def reset(self):
        if not self.fastreset:
            raise RuntimeError("worker does not support in-band reset")
        seq = self.resets + 1
        packet = struct.pack("<I4sII", 0x7fc02901, b"R029", seq, 0).ljust(33280, b"\0")
        ack = self._exchange(packet, 16)
        if ack != struct.pack("<I4sII", 0x7fc02901, b"A029", seq, 0):
            self.failed = True
            raise ValueError("APM reset acknowledgment mismatch")
        self.resets = seq

    def _exchange(self, payload, size):
        if self.failed:
            raise RuntimeError("discard failed audio worker")
        self.failed = True
        p = self.process
        deadline = time.monotonic() + self.timeout
        src, dst = memoryview(payload), bytearray()
        while src or len(dst) < size:
            r, w, _ = select.select([p.stdout], [p.stdin] if src else [], [],
                                    max(0.0, deadline - time.monotonic()))
            if not r and not w:
                raise TimeoutError("APM response")
            if w:
                src = src[os.write(p.stdin.fileno(), src[:4096]):]
            if r:
                if src:
                    raise IOError("unexpected stale APM response")
                data = os.read(p.stdout.fileno(), size - len(dst))
                if not data:
                    raise EOFError("truncated APM response")
                dst.extend(data)
        self.failed = False
        return bytes(dst)

    def __exit__(self, typ, exc, tb):
        p = self.process
        p.stdin.close()
        try:
            p.wait(8)
        except subprocess.TimeoutExpired:
            p.terminate()
            try:
                p.wait(3)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        self.reader.join(2)
        p.stdout.close()
        p.stderr.close()
        if typ is None and p.returncode:
            raise RuntimeError("APM exited with code %d" % p.returncode)
