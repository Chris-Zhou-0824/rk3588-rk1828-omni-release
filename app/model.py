"""MiniCPM-o 4.5 on dual RK1828. Audio and video capture belong to the caller."""
from contextlib import ExitStack
import fcntl
import os
from pathlib import Path
import re

from recurrent41 import Recurrent41
from session import Online29
from vision import Vision28

HERE = Path(__file__).resolve().parent
BASE = HERE.parent


def connect(stack, video=True):
    bdfs = [os.environ.get('MINIAV_FIRST', '0002:21:00.0'),
            os.environ.get('MINIAV_SECOND', '0004:41:00.0')]
    if (bdfs[0].lower() == bdfs[1].lower() or
            not all(re.fullmatch(r'[\da-fA-F]{4}:[\da-fA-F]{2}:[\da-fA-F]{2}\.[0-7]', b) for b in bdfs)):
        raise ValueError('Set MINIAV_FIRST and MINIAV_SECOND to distinct PCIe BDFs')
    for b in bdfs:
        if not (Path('/sys/bus/pci/devices') / b.lower() / 'driver').exists():
            raise RuntimeError('No PCIe driver on ' + b)
    lock = stack.enter_context(open('/run/lock/miniav-rk1828.lock','a'))
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    os.environ['C28_CTX'] = '4096'
    online = stack.enter_context(Online29(model='mini', lock_fd=lock.fileno(),
                        apm_root=BASE/'models/audio', device=bdfs[0], engine_root=HERE))
    online = Recurrent41(online)
    vision = stack.enter_context(Vision28(HERE,'mini',lock.fileno())) if video else None
    return online, vision


class MiniAV:
    """One synchronous ordered session. Use one worker thread, including reset()."""
    def __init__(self, video=True):
        self.video = video
        self.stack = None

    def __enter__(self):
        if self.stack is not None:
            raise RuntimeError('session already active')
        with ExitStack() as setup:
            self.online, self.vision = connect(setup, self.video)
            self.stack = setup.pop_all()
        return self

    def __exit__(self, *exc):
        active, self.stack = self.stack, None
        active.__exit__(*exc)

    def reset(self):
        if self.stack is None:
            raise RuntimeError('session not open')
        self.online.reset()

    def step(self, pcm, rgb=None):
        """One second mono PCM16LE, 16000 Hz. Optional 448 x 448 RGB888."""
        if self.stack is None:
            raise RuntimeError('session not open')
        pcm = bytes(memoryview(pcm).cast('B'))
        if len(pcm) != 32000:
            raise ValueError('expected 32000 bytes PCM16LE')
        if rgb is not None and not self.vision:
            raise ValueError('video disabled')
        frame = None if rgb is None else self.vision.encode(rgb)
        event = self.online.step(pcm,frame)
        return dict(seq=event['seq'],action=event['action'],text_delta=event['tts_delta'],
                    end=bool(event['end']),cancel=bool(event['cancel']),kv=event['kv'],
                    reset_required=bool(event.get('reset_required') or event['action']=='delegate'))
