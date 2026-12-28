"""RK730 playback safety checks and capture conditioning."""
import subprocess as sp
import hashlib
from pathlib import Path
import numpy as np

def check(ok,why):
    if not ok:raise RuntimeError(why)
def cli(*a):return sp.check_output(a,timeout=4).decode().strip()
def digest():return hashlib.sha256(sp.check_output(['amixer','-c0','contents'],timeout=4)).hexdigest()
def get(n):return cli('amixer','-c0','cget','numid='+str(n))
def change(v):cli('amixer','-q','-c0','cset','numid=46',v)
def idle():
    return all(Path('/proc/asound/card0/pcm0'+p+'/sub0/status').read_text().strip()=='closed' for p in 'pc')
def check_board():
    check(b'RK3588 ROBOTIC EVB V11' in Path('/proc/device-tree/model').read_bytes(),'board mismatch')
    check('rockchiprk730' in Path('/proc/asound/card0/id').read_text(),'card mismatch')
    check(idle(),'PCM occupied')
    check("name='OUT2 Switch'" in get(46) and 'values=off' in get(46),'unexpected OUT2')
    for k in (39,40,41,45):check('values=off' in get(k),'other active route')
    check('values=on' in get(42),'Speaker disabled')

t=np.arange(49)-24
fir=np.sinc(t*.29)*np.hamming(49);fir/=fir.sum()
class Filter:
    def __init__(self):
        self.s=np.zeros(48)
    def __call__(self,x):
        a=np.concatenate((self.s,x))
        self.s=a[-48:].copy()
        return np.convolve(a,fir,'valid')[::3]
def power(x):return float(10*np.log10(np.mean(x*x)/32768**2+1e-15))

def command():
    return ['aplay','-q','-D','hw:0,0','-t','raw','-c','2','-r','48000','-f','S16_LE','-F','10000','-B','60000']

def pcm(x):return np.clip(np.rint(x),-32768,32767).astype('<i2').tobytes()
