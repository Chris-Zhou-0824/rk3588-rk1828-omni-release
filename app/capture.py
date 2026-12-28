"""Capture state and timing. No input transcription."""
from collections import deque
import itertools
import os
import select
import sys
import time
import numpy as np
from array_input import ArrayOnline
from hci import vad as hci_vad
from direction import Direction, Focus, consensus
from audio30 import make_listener
from audio32 import streaming_listener
from rk730_clock import Reader
clock = time.monotonic

class Endpoint:
    def __init__(self, emit):
        self.emit = emit
        self.head = deque(maxlen=51)
        self.activity = deque(maxlen=16)
        self.candidate = None
        self.floor = []
        self.data = None
        self.epoch = 0

    def feed(self, i, ev, db, y, native, far_db):
        self.head.append(y)
        if i < 80:
            self.floor.append(db)
            return
        if i == 80:
            self.threshold = min(-45., max(-57., float(np.median(self.floor))+9))
            self.emit('READY', round(self.threshold,1))
        if self.data is None:
            if ev & 1:
                self.candidate = i
                self.activity.clear()
            if self.candidate is None:
                return
            if ev & 4:
                self.emit('SUPPRESS',self.candidate,i)
                self.candidate = None
                self.activity.clear()
                return
            # C4 opens on energy alone. Keep the old answer alive until the
            # HCI voice flag overlaps sustained post-AEC energy. Keep evaluating
            # an open C4 segment: a real question may follow an initial click.
            strong = db >= max(-42.,self.threshold+6.)
            self.activity.append((strong, strong and native>0, far_db))
            loud = sum(a for a,_,_ in self.activity)
            voiced = sum(v for _,v,_ in self.activity)
            if loud<12 or voiced<8:
                return
            onset = max(self.candidate,i-15)
            self.candidate = None
            self.epoch += 1
            self.emit('START', self.epoch, clock(), i, int((self.origin+onset*.01)*1e6))
            self.emit('CONFIRM',self.epoch,'extra_ms',(i-onset)*10,'strong',loud,'voice',voiced,
                      'ref_db',round(max(far for _,_,far in self.activity),1))
            self.data = list(self.head)[-(36+i-onset):]
            self.last = self.trigger = i
            self.activity.clear()
            return
        self.data.append(y)
        if db >= self.threshold:
            self.last = i
        if i-self.last >= 95:
            x = np.concatenate(self.data[:-(i-self.last-24)]).astype('<f4')/32768.
            self.emit('DATA', self.epoch, clock(), len(x), int((self.origin+(self.last+1)*.01)*1e6), pcm=x.tobytes())
            self.data = None
            self.head.clear()
        elif i-self.trigger >= 1270:
            self.emit('REJECT', self.epoch)
            self.data = None
            self.head.clear()



class Listener(Endpoint):
    quiet = 72

    def __init__(self, emit):
        super().__init__(emit)
        self.focus, self.beam = Focus(), Direction()
        self.rejected = False
        self.angles = []
        self.completed = None
        self.protected = False
        self.waiting = False

    def accept(self, epoch, i):
        if self.completed == epoch == self.epoch:
            angle = consensus(self.angles)
            self.focus.accept(i,angle)
            self.protected = self.focus.target is not None and i<self.focus.valid_until
            self.emit('CONFIRM',epoch,'focus',angle)
            self.completed = None

    def step(self, i, x, f):
        self.beam.sample(i,x)
        ev, far, db, y, _ = f.process(x)
        self.update(i,ev,db,y,hci_vad(f.fx.ptr),far,self.beam.recent(i))

    def update(self, i, ev, db, y, native, far, angle):
        if self.data is None:
            if ev&1:
                self.rejected = False
                self.waiting = False
            if ev&1 or self.candidate is not None:
                target = self.beam.target_present(i,self.focus)
                if target:
                    self.rejected = False
                elif angle is not None and self.focus.other(i,angle):
                    if not self.rejected:
                        self.emit('SUPPRESS','direction',i,angle,'focus',self.focus.target)
                    self.rejected = True
                elif angle is not None:
                    self.rejected = False
                if self.protected and i<self.focus.valid_until and not target:
                    if not self.waiting:
                        self.emit('SUPPRESS','unverified',i,'focus',self.focus.target)
                    self.waiting = True
                    self.activity.clear()
                    native = 0
                elif self.rejected:
                    self.activity.clear()
                    native = 0
            super().feed(i,ev,db,y,native,far)
            if self.data is not None:
                self.angles = [] if angle is None else [angle]
                self.completed = None
            return
        self.data.append(y)
        if db >= self.threshold:
            self.last = i
            if angle is not None and not i%2 and native>0:
                self.angles.append(angle)
        if i-self.last >= self.quiet:
            x = np.concatenate(self.data[:-(i-self.last-24)]).astype('<f4')/32768.
            self.completed = self.epoch
            self.emit('DATA', self.epoch, clock(), len(x), int((self.origin+(self.last+1)*.01)*1e6),
                      pcm=x.tobytes())
        elif i-self.trigger >= 1270:
            self.emit('REJECT', self.epoch)
        else:
            return
        self.data = None
        self.head.clear()



Listener = streaming_listener(make_listener(Listener,'baseline'))

def capture(pipe):
    def emit(*fields, pcm=b''):
        pipe.write((' '.join(map(str, fields))+'\n').encode('ascii')+pcm)
        pipe.flush()

    ep = Listener(emit)
    dsp = ArrayOnline()
    try:
        emit('INIT')
        if os.read(0,1) != b'!':
            return
        with Reader.live() as source:
            for i in itertools.count():
                while select.select([0],[],[],0)[0]:
                    key = os.read(0,1)
                    if not key or key == b'q':
                        return
                    if key == b'~':
                        ep.protected = False
                    elif key[0] >= 128:
                        if ep.epoch % 128 == key[0]-128:
                            ep.accept(ep.epoch,i)
                    else:
                        raise ValueError('unexpected control')
                event = source.read()
                ep.origin = event.first_us/1e6-i*.01
                ep.step(i,event.samples.astype(float),dsp)
    finally:
        dsp.close()


if __name__ == '__main__':
    if len(sys.argv)!=3 or sys.argv[2]!='--live-rk730' or os.environ.get('OMNI_DEMO')!='live':
        raise SystemExit(2)
    with os.fdopen(int(sys.argv[1]),'wb') as pipe:
        try:
            capture(pipe)
        except Exception as exc:
            pipe.write(('FAIL '+type(exc).__name__+'\n').encode('ascii'))
            raise
