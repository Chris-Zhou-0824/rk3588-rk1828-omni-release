"""8 microphones plus 2 reference channels. DSP runs in the capture child."""
import time
import numpy as np
import front
import vad
from hci import HCI

class ArrayOnline:
    def __init__(self):
        self.filters=[front.Filter() for _ in range(10)]
        self.fx=HCI()
        self.vad=vad._so.c5_create()
        if not self.vad:
            self.fx.close()
            raise RuntimeError('VAD init')
        self.first=None
        self.pending=np.zeros(160)
        self.times=[]
        print('HCI_ACTIVE',self.fx.version,'8+2, 20ms, C4 endpoint detector',flush=True)
    def process(self,x,inject=None):
        start=time.perf_counter()
        z=np.column_stack([fn(col) for fn,col in zip(self.filters,x.T)])
        if inject is not None:z[:,:8]+=inject[:,None]
        before=self.fx.clips
        # Buffer one 10 ms input. Deliver a continuous 10 ms stream to C9.
        if self.first is None:
            self.first=z
            y=self.pending
        else:
            both,_=self.fx.frame(np.vstack((self.first,z)))
            self.first=None
            y,self.pending=both[:160],both[160:]
        ev=vad._so.c5_vad(self.vad,front.pcm(y))
        front.check(ev>=0,'C4 VAD')
        out=(ev,front.power(z[:,9]),front.power(y-y.mean()),y,self.fx.clips>before)
        self.times.append((time.perf_counter()-start)*1000)
        return out
    def close(self):
        vad._so.c5_destroy(self.vad)
        self.fx.close()
        pairs=len(self.times)//2
        if pairs:
            ms=np.array(self.times[:2*pairs]).reshape(-1,2).sum(axis=1)
            print('HCI_TIMING pairs',pairs,'p95_ms',round(float(np.percentile(ms,95)),2),
                  'over20',int(np.sum(ms>20)),'clip_samples',self.fx.clips,flush=True)
