"""Transport continuous, post-AEC 16 kHz mono into the model. No file recording."""
import queue
import time
import numpy as np


def streaming_listener(base):
    # Called by the capture child only. Update the original VAD exactly once.
    class Streaming(base):
        def __init__(self,emit):
            super().__init__(emit)
            self.block = bytearray()

        def step(self,i,x,dsp):
            from hci import vad as hci_vad
            if len(dsp.times)>=6000:
                del dsp.times[:-2000]
            self.beam.sample(i,x)
            ev,far,db,y,_ = dsp.process(x)
            self.update(i,ev,db,y,hci_vad(dsp.fx.ptr),far,self.beam.recent(i))
            signal = np.clip(np.rint(y),-32768,32767).astype('<i2')
            self.block.extend(signal.tobytes())
            if len(self.block)==32000:
                stamp = int((self.origin+(i+1)*.01)*1e6)
                self.emit('BLOCK',i//100,self.epoch,stamp,pcm=bytes(self.block))
                self.block.clear()
    return Streaming


class BlockPipe:
    """Keep START and cancellation on C17's original, prompt reader thread."""
    def __init__(self,pipe,blocks,on_start=None):
        self.pipe,self.blocks = pipe,blocks
        self.on_start = on_start

    def __enter__(self):
        return self

    def __exit__(self,*exc):
        self.pipe.close()

    def read(self,n):
        return self.pipe.read(n)

    def readline(self,limit):
        while True:
            row = self.pipe.readline(limit)
            if not row.startswith(b'BLOCK '):
                if self.on_start and row.startswith(b'START '):
                    self.on_start(int(row.split()[1]))
                return row
            seq,epoch,stamp = map(int,row.split()[1:])
            pcm = self.pipe.read(32000)
            if len(pcm)!=32000:
                raise EOFError('short stream')
            # Never block VAD, and never splice discontinuous audio into KV.
            if self.blocks.full():
                try:
                    self.blocks.get_nowait()
                except queue.Empty:
                    pass
            self.blocks.put_nowait((seq,epoch,stamp,pcm))


def stream_link(base):
    class Stream(base):
        def __init__(self,live):
            super().__init__(live)
            self.blocks = queue.Queue(maxsize=3)
            self.barge_epoch = 0

        def note_start(self,epoch):
            # The base reader cuts the player immediately after reading START.
            with self.lock:
                p = self.active
                if p and p.frames and p.ended is None and not p.cancelled.is_set():
                    self.barge_epoch = epoch

        def events(self,pipe):
            return super().events(BlockPipe(pipe,self.blocks,self.note_start))
    return Stream


def retry_audio(x):
    """Re-align a completed HCI utterance in memory. Never use the speaker path."""
    if not 19200 <= len(x) <= 96000 or not np.isfinite(x).all():
        return b''
    # C17 DATA contains about 350 ms of lead-in and 240 ms of tail.
    # Keep 150 ms before the first voiced frame, including weak consonants.
    rms = np.sqrt(np.mean(x[:len(x)//160*160].reshape(-1,160)**2,axis=1))
    voiced = np.flatnonzero(rms >= .0079)
    if len(voiced)<12:
        return b''
    start = min(20,max(0,int(voiced[0])-15))*160
    clip = x[start:]
    peak = float(np.max(np.abs(clip)))
    gain = min(8.,.88/peak,max(1.,.055/float(np.sqrt(np.mean(clip**2)))))
    data = np.rint(clip*(32767*gain)).astype('<i2').tobytes()
    return data.ljust((len(data)+31999)//32000*32000,b'\0')


class BargeRecovery:
    """One bounded retry for a confirmed cut with no new answer. Mini only."""
    def __init__(self):
        self.epoch = 0
        self.open = self.old_tail = self.armed = self.split = False
        self.overlap = 0
        self.remaining = b''
        self.image = None

    def begin(self,link,epoch):
        if epoch == self.epoch:
            return
        prev = link.bounds.get(self.epoch,())
        bounds = link.bounds.get(epoch,())
        # A brief pause may split "stop ... <question>" into two endpoints.
        # Carry eligibility once, never the previous audio or answer.
        split = bool(self.armed and not self.split and epoch==self.epoch+1 and
                     len(prev)==2 and bounds and 0<=bounds[0]-prev[1]<=1_700_000)
        cut = bool(epoch and getattr(link,'barge_epoch',0)==epoch)
        self.epoch = epoch
        self.armed = cut or split
        self.split = split and not cut
        self.old_tail = self.armed and self.open
        self.overlap = 0
        self.remaining = b''
        self.image = None

    def accept(self,ev):
        old = self.old_tail
        self.open = bool(ev.get('open'))
        if ev['action']=='listen':
            self.overlap = 0
        if old:
            # Do not relabel the interrupted answer as the new user's reply.
            if ev['action']=='speak' and ev['tts_delta']:
                self.overlap += 1
            self.old_tail = self.open
            return False
        if ev['tts_delta'] or ev['action']=='delegate' or ev.get('reset_required'):
            self.armed = False
            self.image = None
        return True

    def retry(self,link,stamp,pcm):
        """Start or continue the buffered utterance only in a quiet live slot."""
        if not (self.armed or self.remaining) or self.epoch!=link.epoch:
            return False,None
        bounds = link.bounds.get(self.epoch,())
        if len(bounds)!=2:
            return False,None
        elapsed = stamp-bounds[1]
        # If the old reply occupied multiple units right through the end of
        # the question, use the first full quiet unit. Otherwise let the
        # normal decoder answer first, including follow-up questions.
        if elapsed<(1_000_000 if self.overlap>=2 else 2_000_000):
            return False,None
        # A new onset can precede VAD confirmation. Keep the actual mic block.
        live = np.frombuffer(pcm,'<i2').astype(np.float32).reshape(-1,160)
        if np.max(np.mean(live**2,axis=1)) >= 260**2:
            self.remaining = b''
            if elapsed>4_000_000:
                self.armed = False
                self.image = None
            return False,None
        first = self.armed
        if first:
            self.armed = False
            if elapsed>4_000_000:
                self.image = None
                return False,None
            # DATA is already queued by the normal C17 reader. Snapshot without
            # consuming a newer epoch that raced this check.
            with link.pending.mutex:
                x = next((v for e,_,v in reversed(link.pending.queue) if e==self.epoch),None)
            if x is None:
                self.image = None
                return False,None
            self.remaining = retry_audio(x)
        if not self.remaining or self.epoch!=link.epoch:
            self.image = None
            return False,None
        block,self.remaining = self.remaining[:32000],self.remaining[32000:]
        self.old_tail = self.open = False
        return first,block

    def advance(self,link,stamp):
        """Use spare time for one more existing block. Never fabricate silence."""
        if not self.remaining or self.epoch!=link.epoch or link.error:
            return None
        age = time.monotonic_ns()//1000-stamp
        if not 0<=age<940_000 or not link.blocks.empty():
            return None
        block,self.remaining = self.remaining[:32000],self.remaining[32000:]
        return block


def prepare_context(online,previous,epoch,video=True):
    """Leave room for initial speech, optional images, a short reply and engine reserve."""
    if not epoch or epoch==previous:
        return False
    # Six listen units (<=15 tokens), three images (66 each), three short
    # decode units (~20 each) and Online29's 100-token rollover margin.
    # It is a budget for typical turns, not a fixed utterance length limit.
    reserve=6*15+3*20+100+(3*66 if video else 0)
    if online.session.kv+reserve<=online.context:
        return False
    if hasattr(online, 'slide'):
        # Preserve the decoder state, playout buffer and generation counters.
        online.slide('turn')
        return False
    online.reset()
    return True


def frame_target(stamp,bounds):
    """Never use an image taken after the question to fill a missed frame."""
    if len(bounds)==2:
        return min(stamp,bounds[1]-1)
    return stamp


def synced_frame(camera,stamp,*,start_us=0,wait_ms=0,report=None):
    """Wait at most one frame period plus scheduling slack for delayed RGB.

    The capture timestamp must still precede the audio boundary. When the
    producer already passed that boundary, no later arrival can help.
    """
    deadline=min(time.monotonic_ns()//1000+min(wait_ms,50)*1000,stamp+250_000)
    waited=False
    while True:
        with camera.lock:
            if camera.error or camera.closed:
                raise RuntimeError('camera error')
            now=time.monotonic_ns()//1000
            if now-stamp>1_800_000:
                reason='frame_expired'
                break
            newer=False
            reason='frame_empty'
            match=None
            for pts,rgb in reversed(camera.history):
                if pts>stamp:
                    newer=True
                    reason='frame_future'
                    continue
                if pts<start_us:
                    reason='frame_before'
                elif stamp-pts<=200_000:
                    match=rgb
                else:
                    reason='frame_gap' if newer else 'frame_late'
                break
        if match is not None:
            if waited and report:
                report('frame_recovered')
            return match
        left=deadline-now
        if newer or left<=0 or wait_ms<=0:
            break
        waited=True
        time.sleep(min(.005,left/1e6))
    if report:
        report(reason)
    return None
