"""Native 1 s microphone units, current frames and cancellation-aware speech."""
from contextlib import ExitStack
from pathlib import Path
import os
import queue
import re
import sys
import threading
import time

from duplex_io import Link,PlayerTurn
from camera import Camera
from model import connect
from feed35 import feed
from audio32 import BargeRecovery, frame_target, stream_link, synced_frame, prepare_context


HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def completed_with_underrun(p,exc):
    """Only a fully drained, successful aplay can report this recoverable warning."""
    return (p.failure is exc and p.first is not None and p.frames>0 and p.cut_at is None
            and p.proc is not None and p.proc.returncode==0
            and re.fullmatch(r'ALSA warning underrun!!! \(at least [0-9]+(?:\.[0-9]+)? ms long\)\n?',
                             str(exc)) is not None)


class Playout:
    """Each queued clause belongs to one listener turn and one model generation."""
    def __init__(self,link,voice):
        self.link,self.voice = link,voice
        self.pending = queue.Queue(maxsize=5)
        self.version = 0
        self.closed = threading.Event()
        self.error = None
        self.partial = ''
        self.owner = None
        self.splitter = None
        if os.environ.get('OMNI_EARLY')=='1':
            from pacing42 import Splitter
            self.splitter = Splitter(adaptive=os.environ.get('OMNI_ADAPTIVE')=='1')
        self.thread = threading.Thread(target=self.consume,daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self,typ,exc,tb):
        self.closed.set()
        self.cancel()
        self.thread.join(18)
        if self.thread.is_alive():
            raise TimeoutError('native speech drain')
        if not typ:
            self.check()

    def check(self):
        if self.error:
            raise self.error

    def discard_partial(self):
        # A decoder reset invalidates only the unfinished fragment. Complete
        # clauses remain owned by their microphone epoch and can still be cut.
        if self.partial and self.owner:
            print('NATIVE event',self.owner,'partial',flush=True)
        self.partial = ''
        if self.splitter:
            self.splitter.reset()

    def cancel(self):
        self.version += 1
        self.discard_partial()
        with self.link.lock:
            p = self.link.active
            if p and p.ended is None and not p.cancelled.is_set():
                p.cut(time.monotonic())
        while True:
            try:
                self.pending.get_nowait()
            except queue.Empty:
                break

    def submit(self,event,epoch,stamp):
        self.check()
        if epoch!=self.owner or event['cancel']:
            self.cancel()
            self.owner = epoch
        if event['cancel'] or epoch!=self.link.epoch or epoch==0:
            return
        self.partial += event['tts_delta']
        if self.splitter:
            final = event['flush'] or (event['action']=='listen' and not event['open'])
            self.splitter.blocks += bool(event['tts_delta'])
            while self.partial:
                n,job = self.splitter.split(self.partial,final)
                if not n:
                    break
                self.partial = self.partial[n:]
                if job is not None:
                    try:
                        self.pending.put_nowait((epoch,self.version,stamp,job))
                        print('NATIVE event',epoch,'queued',flush=True)
                    except queue.Full:
                        self.cancel()
                        print('NATIVE backlog',flush=True)
                        break
            if final:
                self.splitter.reset()
            return
        while self.partial:
            match = re.search(r'[。！？!?；\n]',self.partial)
            if match:
                n = match.end()
            elif event['flush'] or len(self.partial)>=24 or (event['action']=='listen' and not event['open']):
                n = min(len(self.partial),24)
            else:
                break
            text,self.partial = self.partial[:n].strip(),self.partial[n:]
            if any(c.isalnum() for c in text):
                try:
                    self.pending.put_nowait((epoch,self.version,stamp,text))
                    print('NATIVE event',epoch,'queued',flush=True)
                except queue.Full:
                    self.cancel()
                    print('NATIVE backlog',flush=True)
                    break

    def consume(self):
        try:
            while not self.closed.is_set():
                try:
                    epoch,ver,stamp,text = self.pending.get(timeout=.1)
                except queue.Empty:
                    continue
                if ver!=self.version or epoch!=self.link.epoch:
                    continue
                p = PlayerTurn(self.link,epoch)
                try:
                    with p:
                        p.buffer_s = 0.
                        def stale():
                            return (self.closed.is_set() or p.cancelled.is_set() or
                                    ver!=self.version or epoch!=self.link.epoch)
                        if isinstance(text,str):
                            self.voice.render_text(text,p.push,stale)
                        else:
                            text.render(self.voice,p.push,stale)
                    cut = p.cancelled.is_set()
                except RuntimeError as exc:
                    if not completed_with_underrun(p,exc):
                        raise
                    # The sink has exited and reported its warning at EOF.
                    # Never re-speak a clause that may already have been heard.
                    print('NATIVE event',epoch,'underrun',flush=True)
                    cut = False
                if cut:
                    feed.interrupted(epoch)
                if p.first is not None:
                    print('NATIVE pcm',epoch,'unit_to_write_ms',round(1000*(p.start+p.first-stamp)),
                          'cut',cut,flush=True)
        except BaseException as exc:
            self.error = exc


def live_native(voice,stop):
    video = True
    model = 'mini'
    with ExitStack() as stack:
        online,vision = connect(stack)
        if stop.is_set():
            return
        factory = Playout
        camera = stack.enter_context(Camera(live=True)) if video else None
        link = stack.enter_context(stream_link(Link)(True))
        out = stack.enter_context(factory(link,voice))
        feed.attach(camera,link)
        print('SERVING',flush=True)
        last = -1
        previous_epoch = 0
        pictured_epoch = None
        checked_endpoint = None
        last_picture = -5
        recover = BargeRecovery() if model=='mini' and os.environ.get('OMNI_QUICK')=='1' else None
        while not stop.is_set():
            link.check()
            out.check()
            try:
                seq,epoch,us,pcm = link.blocks.get(timeout=.25)
            except queue.Empty:
                continue
            if time.monotonic()-us/1e6>1.8:
                out.cancel()
                last = -2
                continue
            if seq!=last+1:
                print('NATIVE discontinuity',flush=True)
                out.cancel()
                online.reset()
                if recover:
                    recover = BargeRecovery()
                # A long reset must not feed stale audio or trigger a reset loop.
                while not link.blocks.empty():
                    try:
                        seq,epoch,us,pcm = link.blocks.get_nowait()
                    except queue.Empty:
                        break
                if time.monotonic()-us/1e6>1.8:
                    last = seq
                    continue
            last = seq
            start = time.monotonic()
            slides = getattr(online,'slides',0)
            if epoch==link.epoch and prepare_context(online,previous_epoch,epoch,video):
                out.discard_partial()
                print('NATIVE event',epoch,'preempt',flush=True)
            previous_epoch = epoch
            # Send one recent frame per new utterance and refresh only during speech.
            current = tuple(link.bounds.get(epoch,()))
            want = (camera and epoch and epoch==link.epoch and current and
                    checked_endpoint!=epoch and (pictured_epoch!=epoch or
                    (len(current)==1 and seq-last_picture>=2)))
            rgb = None
            if want:
                target = frame_target(us,current)
                if len(current)==2 and us>=current[1]:
                    checked_endpoint = epoch
                rgb = synced_frame(camera,target,start_us=current[0],
                        wait_ms=50 if pictured_epoch!=epoch else 0,
                        report=lambda label: print('NATIVE event',epoch,label,flush=True))
            if rgb:
                pictured_epoch = epoch
                last_picture = seq
            if want and not rgb:
                print('NATIVE no_frame',flush=True)
            image = vision.encode(rgb) if rgb else None
            if recover:
                recover.begin(link,epoch)
                if recover.armed and image is not None:
                    recover.image = image
                first,replay = recover.retry(link,us,pcm)
                if replay is not None and epoch==link.epoch and not stop.is_set():
                    if first:
                        out.cancel()
                        online.reset()
                        print('NATIVE event',epoch,'retry',flush=True)
                        print('NATIVE event',epoch,'reset',flush=True)
                    if epoch==link.epoch and not stop.is_set():
                        pcm = replay
                        image = recover.image if first else None
            frame='image' if rgb else 'missing' if want else 'none'
            for extra in (False,True):
                if extra:
                    if not recover or not accepted or stop.is_set() or ev['tts_delta'] or ev.get('end'):
                        break
                    pcm = recover.advance(link,us)
                    if pcm is None or epoch!=link.epoch:
                        break
                    start = time.monotonic()
                    image,frame = None,'none'
                    print('NATIVE event',epoch,'advance',flush=True)
                ev = online.step(pcm,image)
                if epoch and getattr(online,'slides',0)!=slides:
                    print('NATIVE event',epoch,'slide',flush=True)
                print('NATIVE extra' if extra else 'NATIVE step',seq,ev['action'],'kv',ev['kv'],'ms',
                      round(1000*(time.monotonic()-start)),flush=True)
                accepted=bool(epoch and epoch==link.epoch and not stop.is_set())
                if recover and not recover.accept(ev):
                    if accepted:
                        print('NATIVE event',epoch,'old_tail',flush=True)
                    accepted=False
                if epoch:
                    print('NATIVE unit',epoch,ev['action'],len(ev['tts_delta']),frame,
                          int(accepted),int(ev['cancel']),flush=True)
                if accepted:
                    feed.native_step(epoch,ev)
                    out.submit(ev,epoch,us/1e6)
                if ev.get('reset_required') or ev['action']=='delegate':
                    if ev['action']=='delegate':
                        out.cancel()
                    else:
                        out.discard_partial()
                    if epoch:
                        print('NATIVE event',epoch,'reset',flush=True)
                    online.reset()
                    if recover:
                        recover = BargeRecovery()
                    print('NATIVE reset',flush=True)
                    break
            for old in tuple(link.bounds):
                if old<epoch-4:
                    link.bounds.pop(old,None)
            del link.cuts[:-8]
        print('STOPPING',flush=True)
