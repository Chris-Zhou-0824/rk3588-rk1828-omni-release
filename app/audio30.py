"""Opt-in C17 listener subclass. Keeps only bounded numeric confidence flags."""
from collections import deque
import math

from direction import consensus, distance


def make_listener(Listener, profile='baseline', *, quiet=None):
    """Return a drop-in listener class. Durations are counts of 10 ms blocks."""
    if profile not in ('baseline','balanced'):
        raise ValueError('invalid C30 listener profile')
    if quiet is not None and (type(quiet) is not int or not 60<=quiet<=95):
        raise ValueError('quiet must be 60..95 blocks')
    if profile=='baseline' and quiet is None:
        return Listener
    limit = quiet if quiet is not None else (72 if profile=='baseline' else 68)

    class Tuned(Listener):
        quiet = limit

        def __init__(self,emit):
            super().__init__(emit)
            self._votes = deque(maxlen=4)
            self._had_pause = False

        def _restore_votes(self,i,ev,db,native,far,angle):
            # The inherited gate discards early HCI positives until it has
            # three direction observations. Reuse at most four qualifying
            # blocks, and only after that same gate has confirmed the target.
            if ev&1 or ev&4 or self.candidate is None:
                self._votes.clear()
            focus = self.focus
            if (not self.protected or focus.target is None or i>=focus.valid_until
                    or (self.candidate is None and not ev&1) or ev&4 or i<=80
                    or (self.candidate is not None and i-self.candidate>15)
                    or native<=0 or not math.isfinite(db) or not math.isfinite(far)
                    or db<max(-42.,self.threshold+6.) or far>-55 or db-far<15
                    or not self.beam.hist or angle is not None and distance(angle,focus.target)>25):
                self._votes.clear()
                return
            j,theta = self.beam.hist[-1]
            if not (0<=i-j<=1 and distance(theta,focus.target)<=18):
                self._votes.clear()
                return
            if self._votes and (self._votes[-1][0]!=i-1 or self._votes[-1][1]!=focus.target):
                self._votes.clear()
            if not self.beam.target_present(i,focus):
                self._votes.append((i,focus.target,far))
            elif self._votes:
                # Current block is appended exactly once by Endpoint.feed.
                self.activity.clear()
                self.activity.extend((True,True,f) for _,_,f in self._votes)
                self._votes.clear()

        def update(self,i,ev,db,y,native,far,angle):
            if profile=='baseline':
                return super().update(i,ev,db,y,native,far,angle)
            if self.data is None:
                self._had_pause = False
                self._restore_votes(i,ev,db,native,far,angle)
                super().update(i,ev,db,y,native,far,angle)
                if self.data is not None:
                    self._votes.clear()
                return
            if db>=self.threshold and i-self.last>24:
                self._had_pause = True
            if limit<72 and i-self.last>=limit:
                # Short, uncertain and previously paused turns keep the old margin.
                target = self.focus.target
                current = consensus(self.angles[-12:],minimum=6)
                if (self.last-self.trigger<60 or self._had_pause or i>=self.focus.valid_until
                        or target is None or current is None or distance(current,target)>18):
                    self.quiet = 72
            try:
                super().update(i,ev,db,y,native,far,angle)
            finally:
                self.quiet = limit
    return Tuned
