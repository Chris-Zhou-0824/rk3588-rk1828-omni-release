"""Short-window direction cue for the 35 mm, 8-microphone array."""
from collections import deque
import math
import numpy as np


def distance(a,b):
    return abs((a-b+180)%360-180)


def consensus(angles, minimum=3, spread=32):
    if len(angles)<minimum:
        return None
    x = sum(math.cos(math.radians(a)) for a in angles)
    y = sum(math.sin(math.radians(a)) for a in angles)
    angle = math.degrees(math.atan2(y,x))%360
    good = [v for v in angles if distance(v,angle)<=spread]
    if len(good)<max(minimum,len(angles)*.7):
        return None
    return round(angle)%360


class Direction:
    """Fit plane-wave time differences across four opposing pairs.

    Reject weak, diffuse and inconsistent observations instead of assuming
    a default angle. Channel order and radius must agree with the HCI setup.
    """
    def __init__(self):
        phi = np.arange(4)*np.pi/4.
        self.axes = np.column_stack((np.cos(phi),np.sin(phi)))
        self.shift = 48000*.070/343.
        self.hist = deque(maxlen=12)
        self.win = np.hanning(480)[:,None]
        self.blocked = 0

    def sample(self, i, x):
        # The C11 reference is channels 8+9. HCI output lags the raw array.
        # Avoid using a window dominated by multi-channel loudspeaker leakage.
        if i%2:
            return
        signal = np.asarray(x[:,:8],dtype=float)
        signal = signal-signal.mean(0)
        rms = np.sqrt((signal**2).mean(0))
        if np.median(rms)<24:
            return
        # An 11-sample lag search covers the full array diameter at 48 kHz.
        # Differentiate to sharpen the broad correlation peak in voiced audio.
        # A three-sample difference is less sensitive to high-frequency noise
        # than a one-sample derivative on quiet 16 kHz speech sampled at 48 kHz.
        z = signal*self.win
        y = z[3:]-z[:-3]
        a,b = y[12:-12,:4],y[:,4:]
        norm = np.sqrt((a*a).sum(0)*(b[12:-12]**2).sum(0))+1e-12
        scores = np.array([np.einsum('ij,ij->j',a,b[k:k+len(a)])/norm for k in range(25)])
        idx = np.argmax(scores,axis=0)
        if np.any((idx==0)|(idx==24)):
            return
        cols = np.arange(4)
        lo,mid,hi = [scores[idx+j,cols] for j in (-1,0,1)]
        if np.median(mid)<.52:
            return
        delay = idx-12+.5*(lo-hi)/np.minimum(-1e-9,lo+hi-2*mid)
        delta = self.axes.T@delay/2.
        if not .46*self.shift <= np.linalg.norm(delta) <= 1.2*self.shift:
            return
        if np.sqrt(np.mean((self.axes@delta-delay)**2))>1.45:
            return
        self.hist.append((i, round(math.degrees(math.atan2(delta[1],delta[0])))%360))

    def target_present(self, i, focus):
        if i>=focus.valid_until or focus.target is None:
            return False
        return sum(0<=i-j<=16 and distance(v,focus.target)<=25 for j,v in self.hist)>=3

    def recent(self, i):
        return consensus([v for j,v in self.hist if 0<=i-j<=23])


class Focus:
    """Bind to the direction of an accepted request, without voice prints."""
    def __init__(self, ttl=2000):
        self.ttl = ttl
        self.target = None
        self.valid_until = -1

    def accept(self, i, angle):
        if angle is not None:
            self.target = angle
            self.valid_until = i+self.ttl

    def other(self, i, angle):
        return (i<self.valid_until and self.target is not None and
                angle is not None and distance(self.target,angle)>60)
