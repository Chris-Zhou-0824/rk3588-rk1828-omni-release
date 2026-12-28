"""RK730 DMA timestamp reader. Importing this module never starts capture."""
import argparse
import ctypes as ct
from dataclasses import dataclass, field
import os
from pathlib import Path
import sys
import threading

import numpy as np


class ClockError(RuntimeError):
    pass


@dataclass(frozen=True)
class Event:
    seq: int
    first_us: int
    stamp_us: int
    trigger_us: int
    avail: int
    delay: int
    step_error_us: int
    samples: np.ndarray = field(repr=False, compare=False)

    def sample_us(self, index):
        """Nominal monotonic time of a row. Channels share the same frame time."""
        if type(index) is not int or not 0<=index<480:
            raise IndexError('expected row 0..479')
        return self.first_us + (index*1_000_000+24_000)//48_000

    @property
    def end_us(self):
        """Exclusive end of the 10 ms interval at the nominal sample rate."""
        return self.first_us + 10_000


class _Meta(ct.Structure):
    _fields_ = [(k,ct.c_int64) for k in ('seq','first_us','stamp_us','trigger_us',
                                           'avail','delay','step_error_us')]


def _library():
    p = Path(__file__).resolve().parent/'librk730_clock.so'
    if not p.is_file():
        p = p.parent/'build'/p.name
    try:
        dll = ct.CDLL(str(p))
    except OSError as exc:
        raise ClockError(str(exc)) from exc
    dll.rk_open.argtypes = [ct.POINTER(ct.c_void_p),ct.c_int]
    dll.rk_open.restype = ct.c_int
    dll.rk_read.argtypes = [ct.c_void_p,ct.POINTER(_Meta),ct.c_void_p]
    dll.rk_read.restype = ct.c_int
    dll.rk_close.argtypes = [ct.c_void_p]
    dll.rk_close.restype = None
    dll.rk_check_alsa.argtypes = []
    dll.rk_check_alsa.restype = ct.c_int
    return dll


def _ok(rc, label):
    if rc:
        raise ClockError(f'{label} failed ({rc}, {os.strerror(-rc)})')


def check_alsa():
    """Resolve the required library functions without opening any PCM."""
    _ok(_library().rk_check_alsa(),'ALSA symbols')


class Reader:
    """Use a single context manager for one continuous capture epoch."""
    def __init__(self, *, live=False):
        if live and '--live-rk730' not in sys.argv[1:]:
            raise ClockError('live capture requires a separate --live-rk730 CLI argument')
        self._lock = threading.Lock()
        self._ptr = ct.c_void_p()
        self._dll = _library()
        self._seq = 0
        self._last = None
        _ok(self._dll.rk_open(ct.byref(self._ptr),int(live)),'RK730 open')

    @classmethod
    def live(cls):
        return cls(live=True)

    @classmethod
    def synthetic(cls):
        return cls()

    def _close(self):
        if self._ptr:
            self._dll.rk_close(self._ptr)
            self._ptr = ct.c_void_p()

    def close(self):
        with self._lock:
            self._close()

    def __enter__(self):
        return self

    def __exit__(self,*args):
        self.close()

    def __del__(self):
        if getattr(self,'_ptr',None):
            self._close()

    def __iter__(self):
        return self

    def __next__(self):
        return self.read()

    def read(self):
        with self._lock:
            if not self._ptr:
                raise ClockError('closed reader')
            meta = _Meta()
            samples = np.empty((480,10),dtype='<i2')
            try:
                _ok(self._dll.rk_read(self._ptr,ct.byref(meta),samples.ctypes.data),'capture or timestamp')
                if meta.seq!=self._seq or (self._last is not None and meta.first_us<=self._last):
                    raise ClockError('out-of-order event')
                self._seq += 1
                self._last = meta.first_us
                return Event(*(getattr(meta,k) for k,_ in _Meta._fields_),samples)
            except BaseException:
                samples.fill(0)
                self._close()
                raise


def main():
    p = argparse.ArgumentParser(allow_abbrev=False)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument('--live-rk730',action='store_true',help='Explicitly start the RK730 microphone')
    mode.add_argument('--synthetic',action='store_true')
    mode.add_argument('--check-alsa',action='store_true')
    p.add_argument('--blocks',type=int,default=100)
    args = p.parse_args()
    if args.check_alsa:
        check_alsa()
        print('ALSA symbols OK, no device opened')
        return
    if not 1<=args.blocks<=9000:
        p.error('expected 1..9000 blocks')
    start = None
    max_step = max_avail = max_delay_delta = 0
    with (Reader.live() if args.live_rk730 else Reader.synthetic()) as reader:
        for _ in range(args.blocks):
            e = reader.read()
            if start is None:
                start = e.first_us
            max_step = max(max_step,abs(e.step_error_us))
            max_avail = max(max_avail,e.avail)
            max_delay_delta = max(max_delay_delta,abs(e.avail-e.delay))
            e.samples.fill(0)
    print('RK730', 'live' if args.live_rk730 else 'synthetic','blocks',args.blocks,
          'first_us',start,'last_us',e.first_us,'trigger_us',e.trigger_us,
          'span_error_us',e.first_us-start-(args.blocks-1)*10000,
          'max_step_error_us',max_step,'max_avail_frames',max_avail,
          'max_delay_delta_frames',max_delay_delta)


if __name__=='__main__':
    main()
