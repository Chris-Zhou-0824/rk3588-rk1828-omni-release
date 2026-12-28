"""One ordered MiniCPM-o 4.5 stream. No recorder or playback dependencies."""
from contextlib import ExitStack
import os
from pathlib import Path
import sys
import time
import numpy as np
from frontend import Mel, APM
HERE = Path(__file__).resolve().parent
ASSETS = HERE.parent / 'models/audio/assets'

def packet(system, audio, image=None, bare=False):
    ids = list(system) + [151683]
    if len(audio) != 81920:
        raise ValueError("audio must be ten FP16 rows")
    if image is not None:
        if len(image) != 524288:
            raise ValueError("image must be 64 vision FP16 rows")
        ids += [151669] + [128244] * 64 + [151670]
        audio = image + audio
    if not np.isfinite(np.frombuffer(audio, "<f2")).all():
        raise ValueError("nonfinite input rows")
    tail = [128244] * 10
    return ids + (tail if bare else [151697] + tail + [151699]), audio


class Session:
    """Single threaded. Dispatch deltas only, caller owns output buffering and cancellation."""
    def __init__(self, engine, assets=ASSETS, on_event=None, model="mini", bare=False):
        if model not in ("mini",):
            raise ValueError("unknown model")
        self.engine, self.on_event = engine, on_event
        self.system = [151644, 8948, 198, 76509, 85225, 50830, 13, 151645]
        self.bare = bare or model == "mini"
        self.seq, self.epoch, self.kv = 0, 0, 0
        self.closed = False

    def step(self, audio, image=None):
        if self.closed:
            raise RuntimeError("fresh APM and engine reset required")
        ids, data = packet(self.system if not self.seq else [], audio, image, self.bare)
        self.closed = True  # a failed or partial request may have advanced KV
        event = self.engine.step(self.seq + 1, ids, data)
        action = event["action"]
        if (event["seq"] != self.seq + 1 or event["kv_before"] != self.kv
                or event["kv"] < self.kv + len(ids)
                or event["rows"] * 8192 != len(data)
                or action not in ("speak", "listen", "delegate")):
            raise ValueError("unexpected model response")
        self.seq, self.kv = event["seq"], event["kv"]
        cancel = bool(event["interrupted"] or action == "delegate")
        if cancel:
            self.epoch += 1
        # Neither control tokens nor text preceding delegate can reach RockTTS.
        text = event["text"] if action == "speak" and not cancel else ""
        if "<|" in text or "\x00" in text or "\ufffd" in text:
            raise ValueError("unsafe/incomplete decoded text")
        event.update(cancel=cancel, epoch=self.epoch, tts_delta=text,
                     flush=bool(action == "speak" and event["end"] and not cancel))
        if self.on_event:
            self.on_event(event)
        self.closed = bool(event.get("reset_required") or action == "delegate")
        return event


class Online29:
    """One caller, one session. Supply a locked pipeline fd owned by the application."""
    def __init__(self, model, lock_fd, apm_root, device, engine_root=HERE,
                 assets=ASSETS, force_listen=0, interrupt=True):
        self.model, self.fd = model, lock_fd
        self.root, self.device = Path(apm_root), device
        self.engine_root, self.assets = Path(engine_root), Path(assets)
        self.force, self.interrupt = force_listen, interrupt
        self.epoch = 0
        self.stack = ExitStack()
        self.context = int(os.environ.get("C28_CTX", "4096"))
        if self.context not in (1024, 2048, 4096):
            raise ValueError("invalid C28_CTX")

    def _open_audio(self):
        self.mel = Mel(self.assets)
        self.apm = self.audio_stack.enter_context(APM(self.root, self.device, self.fd))
        self.session = Session(self.engine, self.assets, model=self.model)
        self.session.epoch = self.epoch

    def __enter__(self):
        sys.path.insert(0, str(self.engine_root))
        from native28 import Native28
        try:
            self.engine = self.stack.enter_context(Native28(
                self.engine_root, self.model, self.fd, self.interrupt, self.force))
            self.audio_stack = self.stack.enter_context(ExitStack())
            self._open_audio()
            return self
        except BaseException:
            self.stack.__exit__(*sys.exc_info())
            raise

    def __exit__(self, *args):
        self.stack.__exit__(*args)

    def reset(self):
        # Only the versioned worker can acknowledge a full in-device clear.
        # Publish fresh state after both the audio and language reset succeed.
        self.epoch = self.session.epoch + 1
        self.session.closed = True
        if self.apm.fastreset is True:
            self.apm.reset()
            self.engine.reset()
            self.mel = Mel(self.assets)
            session = Session(self.engine, self.assets, model=self.model)
            session.epoch = self.epoch
            self.session = session
            return
        self.audio_stack.close()
        self.engine.reset()
        self._open_audio()

    def step(self, pcm_bytes, image_f16=None):
        if len(pcm_bytes) != 32000 or (image_f16 is not None and len(image_f16) != 524288):
            raise ValueError("expected 1 s PCM16 16 kHz mono and optional [64,4096] FP16 image")
        if self.session.closed:
            raise RuntimeError("reset required")
        if image_f16 is not None and not np.isfinite(np.frombuffer(image_f16, "<f2")).all():
            raise ValueError("nonfinite image rows")
        # Always reserve space for the current unit plus the maximum decoder suffix.
        size = (11 if self.session.bare else 13) + (66 if image_f16 is not None else 0)
        if self.session.kv + size + 21 > self.context:
            raise RuntimeError("reset_required")
        try:
            start = time.monotonic()
            mel, = self.mel.push(pcm_bytes)
            mid = time.monotonic()
            audio = self.apm.encode(mel)
            end = time.monotonic()
            event = self.session.step(audio, image_f16)
        except BaseException:
            self.session.closed = True
            raise
        event.update(mel_ms=(mid-start)*1000, apm_ms=(end-mid)*1000)
        if self.session.kv + 79 + 21 > self.context:
            event["reset_required"] = True
            self.session.closed = True
        return event
