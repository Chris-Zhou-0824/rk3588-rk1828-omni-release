"""Speculative synthesis of one complete prefix, with a cancellable handoff."""
import re
import threading
import time

from clause42 import take_clause

# Typical first PCM time on the board. Slow synthesis can still exceed it.
CONTINUATION_RESERVE = .30


def delay(duration):
    # Supply up to three following 1 s model units with a small synthesis margin.
    # Play sooner when the remainder arrives or the prefix is long enough.
    return min(1.8,max(0.,3.2-duration))


# Predict *when* the next piece may arrive, never its text. Use only short,
# structurally simple continuations. Unknown clauses retain the C45 policy.
_NUMBER = r'[零〇一二三四五六七八九十百千万两0-9]{1,4}'
_BINARY = re.compile(_NUMBER + r'(?:加|减|乘以?|除以?)' + _NUMBER)
_PLACE = re.compile(r'(?:它|他|她|它们|他们|她们)?(?:坐|站|躺|放|停|靠)在[\u3400-\u9fff]{1,2}')


def forecast(text, period):
    """Seconds to cover one model unit, RockTTS startup and scheduling jitter."""
    if not .70 <= period <= 1.22 or not (_BINARY.fullmatch(text) or _PLACE.fullmatch(text)):
        return None
    return max(1.,period)+.73


class Prefix:
    """A prefix and exactly one optional continuation share the same PCM player."""
    def __init__(self, text, adaptive=False):
        self.adaptive = adaptive
        self.created = time.monotonic()
        self.cover_until = None
        self.text = text
        self.event = threading.Event()
        self.lock = threading.Lock()
        self.accepting = True
        self.next = ''

    def offer(self, text):
        with self.lock:
            if not self.accepting:
                return False
            self.accepting = False
            self.next = text
            self.event.set()
            return True

    def observe(self, text, blocks):
        if not self.adaptive or not blocks:
            return
        now = time.monotonic()
        cover = forecast(text,now-self.created) if blocks==1 else None
        with self.lock:
            self.cover_until = now+cover if cover is not None else None

    def wait(self, seconds, stale, duration=None):
        deadline = time.monotonic()+seconds
        while not stale() and not self.event.is_set():
            target = deadline
            if self.adaptive and duration is not None and duration>=1.1:
                with self.lock:
                    if self.cover_until is not None:
                        target = min(target,self.cover_until-duration)
            left = target-time.monotonic()
            if left<=0:
                break
            self.event.wait(min(.02,left))

    def render(self, voice, push, stale):
        pcm=[]
        voice.render_text(self.text,lambda b: pcm.append(bytes(b)) is None,stale)
        if not pcm or stale():
            self.offer('')
            return
        duration = sum(map(len,pcm))/48000
        self.wait(delay(duration),stale,duration)
        # Start the clock before enqueueing. A blocked push consumes audio
        # coverage too. Don't keep aplay open on an empty pipe awaiting text.
        deadline = time.monotonic()+min(3.,max(0.,duration-CONTINUATION_RESERVE))
        for block in pcm:
            if stale() or not push(block):
                self.offer('')
                return
        self.wait(max(0.,deadline-time.monotonic()),stale)
        # Either the producer has already attached the continuation, or it will
        # observe this closed slot and submit a separate job. No dropped suffix.
        self.offer('')
        if self.next and not stale():
            voice.render_text(self.next,push,stale)


class Splitter:
    def __init__(self,adaptive=False):
        self.adaptive=adaptive
        self.prefix=None
        self.reset()

    def reset(self):
        if self.prefix:
            self.prefix.offer('')
        self.prefix=None
        self.blocks=0
        self.first=True

    def split(self, text, final):
        n = take_clause(text,final,self.first,self.blocks)
        if not n:
            if self.prefix:
                self.prefix.observe(text,self.blocks)
            return 0,None
        piece = text[:n].strip()
        self.blocks=0
        if not any(c.isalnum() for c in piece):
            return n,None
        if self.prefix:
            linked=self.prefix.offer(piece)
            self.prefix=None
            if linked:
                return n,None
        soft = self.first and not final and piece[-1] not in '。！？!?；'
        self.first=False
        if soft:
            self.prefix=Prefix(piece,self.adaptive)
            return n,self.prefix
        return n,piece
