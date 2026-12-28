"""RK Audio HCI v1.0.12. One frame = 320 x (8 mics + 2 playback refs)."""
import ctypes as c
import os, json, resource, time
from pathlib import Path
import numpy as np
root = Path(__file__).resolve().parent.parent/'hci'
resource.setrlimit(resource.RLIMIT_CORE, (0,0))
os.umask(0o077)
lib = c.CDLL(str(root/'librk_audio_hci.so'))
P,I,S = c.c_void_p,c.c_int,c.c_char_p
def api(name,ret,*args):
    f=getattr(lib,'rk_audio_hci_'+name)
    f.restype=ret
    f.argtypes=args
    return f
init=api('init',P,S)
process=api('process',I,P,P,I,P)
destroy=api('destroy',None,P)
version=api('get_version',S,P)
vad=api('get_vad',I,P)
def model_config():
    return root/'frontend-s3.json'

class HCI:
    def __init__(self):
        config=model_config()
        if Path.cwd()!=root:
            raise RuntimeError('Run from hci so model paths resolve locally')
        self.ptr=init(os.fsencode(config))
        if not self.ptr: raise RuntimeError('HCI init failed')
        self.version=version(self.ptr).decode(errors='replace')
        self.buf=np.zeros(3200,dtype='<i2')
        self.clips=0
    def frame(self,x):
        if x.shape!=(320,10) or not self.ptr: raise ValueError('invalid frame or closed HCI')
        y=x.astype(np.float64,copy=True)
        y[:,:8]*=5  # SDK capture_hybrid_raw gain, not applied to references
        self.clips+=int(np.count_nonzero(np.abs(y)>32767))
        pcm=np.ascontiguousarray(np.clip(np.rint(y),-32768,32767),dtype='<i2')
        n=process(pcm.ctypes.data,self.buf.ctypes.data,pcm.nbytes,self.ptr)
        if n!=640: raise RuntimeError('expected 640 output bytes, got %d'%n)
        return self.buf[:320].astype(float),vad(self.ptr)
    def close(self):
        if self.ptr: destroy(self.ptr)
        self.ptr=None
