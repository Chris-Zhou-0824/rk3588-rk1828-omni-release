"""Turn-scoped, bounded RGB history. All times are CLOCK_MONOTONIC microseconds."""
from collections import deque
from dataclasses import dataclass, field
from threading import Lock
from typing import Optional


RGB_BYTES = 448 * 448 * 3


def _nonnegative(*values):
    if any(type(x) is not int or x < 0 for x in values):
        raise ValueError("expected nonnegative integer times and identifiers")


@dataclass(frozen=True, eq=False)
class Selection:
    status: str
    turn: int
    end_us: int
    checked_us: int
    pts_us: Optional[int] = None
    rgb: Optional[bytes] = field(default=None, repr=False)

    @property
    def age_us(self):
        return None if self.pts_us is None else self.checked_us - self.pts_us

    @property
    def skew_us(self):
        return None if self.pts_us is None else self.end_us - self.pts_us


class FrameWindow:
    """Select once per utterance. The owner must validate again before LLM dispatch."""
    def __init__(self, *, max_age_us, max_skew_us=50_000, capacity=64):
        _nonnegative(max_age_us, max_skew_us, capacity)
        if not min(max_age_us, max_skew_us, capacity):
            raise ValueError("positive age, skew and capacity required")
        self._age, self._skew = max_age_us, max_skew_us
        self._history = deque(maxlen=capacity)
        self._lock = Lock()
        self._turn = self._start = -1
        self._open = False
        self._selected = None
        self._evicted = None

    def begin(self, turn, start_us):
        _nonnegative(turn, start_us)
        with self._lock:
            if turn <= self._turn or start_us < self._start:
                raise ValueError("turn must increase and start must not go backwards")
            self._history.clear()
            self._turn, self._start = turn, start_us
            self._open = True
            self._selected = self._evicted = None

    def cancel(self, turn):
        _nonnegative(turn)
        with self._lock:
            if turn != self._turn or not self._open:
                return False
            self._open = False
            self._history.clear()
            self._selected = self._evicted = None
            return True

    def push(self, turn, pts_us, rgb, now_us):
        """Copy RGB before returning the camera buffer. Reject invalid or late events."""
        _nonnegative(turn, pts_us, now_us)
        with self._lock:
            if not self._open or turn != self._turn:
                return "wrong_turn"
            if self._selected is not None:
                return "sealed"
            if not self._start <= pts_us <= now_us:
                return "invalid_pts"
            if self._history and pts_us <= self._history[-1][0]:
                return "out_of_order"
            view = memoryview(rgb)
            if view.nbytes != RGB_BYTES or not view.c_contiguous or view.itemsize != 1:
                raise ValueError("expected packed RGB 448x448x3")
            owned = rgb if type(rgb) is bytes else view.tobytes()
            if len(self._history) == self._history.maxlen:
                self._evicted = self._history[0][0]
            self._history.append((pts_us, owned))
            return "ok"

    def select(self, turn, end_us, now_us):
        """Seal the utterance and select the latest frame in [start_us, end_us)."""
        _nonnegative(turn, end_us, now_us)
        with self._lock:
            if not self._open or turn != self._turn:
                return Selection("wrong_turn", turn, end_us, now_us)
            if not self._start < end_us <= now_us:
                raise ValueError("invalid speech interval or timebase")
            if self._selected is not None:
                raise RuntimeError("already selected, call validate instead")
            pts, rgb = next(((p, b) for p, b in reversed(self._history) if p < end_us),
                            (None, None))
            if pts is None:
                status = "evicted" if self._evicted is not None else "missing"
            elif now_us - pts > self._age:
                status = "expired"
            elif end_us - pts > self._skew:
                status = "misaligned"
            else:
                status = "ok"
            self._history.clear()
            self._selected = Selection(status, turn, end_us, now_us, pts,
                                       rgb if status == "ok" else None)
            return self._selected

    def validate(self, choice, now_us):
        """Recheck the chosen image or its corresponding embedding after async work."""
        _nonnegative(now_us)
        if not isinstance(choice, Selection):
            raise TypeError("expected a Selection")
        with self._lock:
            if not self._open or choice is not self._selected:
                return Selection("wrong_turn", choice.turn, choice.end_us, now_us)
            if now_us < choice.checked_us:
                raise ValueError("monotonic clock moved backwards")
            if choice.status != "ok":
                return choice
            status = "expired" if now_us - choice.pts_us > self._age else "ok"
            self._selected = Selection(status, choice.turn, choice.end_us, now_us,
                                       choice.pts_us, choice.rgb if status == "ok" else None)
            return self._selected
