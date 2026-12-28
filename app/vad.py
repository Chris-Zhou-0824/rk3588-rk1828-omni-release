import ctypes as ct
import pathlib
import sys
import threading
import time

if sys.byteorder != "little":
    raise RuntimeError("requires little-endian PCM")
_so = ct.CDLL(str(pathlib.Path(__file__).resolve().with_name("libc5.so")))
_ptr, _u64, _uint = ct.c_void_p, ct.c_uint64, ct.c_uint
for name, ret, args in (
    ("create", _ptr, []), ("destroy", None, [_ptr]),
    ("push", ct.c_int, [_ptr, _u64, ct.c_char_p, _uint]),
    ("interrupt", _uint, [_ptr, _u64]),
    ("render", _uint, [_ptr, _u64, ct.POINTER(_u64), _ptr]),
    ("vad", ct.c_int, [_ptr, ct.c_char_p]),
):
    fn = getattr(_so, "c5_" + name)
    fn.restype, fn.argtypes = ret, args
