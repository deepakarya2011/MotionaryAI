"""Timeline seek plumbing shared by the scene timeline, the scrubber and the preview.

Two small, Qt-light pieces:

``TimelineGeometry``
    The single source of truth for the timeline's coordinate system.  Pixels to
    seconds and back are pure functions of (widget width, duration, margins), so
    the painted playhead, the hit-testing and the time readout can never disagree.

``SeekCoalescer``
    A latest-position-wins gate in front of the (asynchronous) browser seek
    bridge.  A seek request is *committed* immediately — the timeline and the
    clock labels move in the same UI tick as the mouse event — and the page seek
    is issued right away when the bridge is idle.  While a seek is in flight every
    further request only overwrites the pending position, so:

    * dragging never queues a backlog of stale seeks (no latency creep);
    * a slow callback for an old position can never "win" over a newer one;
    * the final position of a drag is always the last one issued.
"""
from __future__ import annotations

import time
from typing import Callable, Optional

# Timeline margins (px) — the clickable track area is [MARGIN, width - MARGIN].
MARGIN = 8


class TimelineGeometry:
    """Pixel <-> seconds mapping for a horizontal timeline."""

    __slots__ = ("width", "duration", "margin")

    def __init__(self, width: int = 1, duration: float = 1.0, margin: int = MARGIN):
        self.width = max(1, int(width))
        self.duration = max(1e-6, float(duration))
        self.margin = int(margin)

    # ------------------------------------------------------------------
    @property
    def usable(self) -> int:
        return max(1, self.width - self.margin * 2)

    def x_for(self, seconds: float) -> float:
        t = _clamp(seconds, 0.0, self.duration)
        return self.margin + self.usable * (t / self.duration)

    def time_for(self, x: float) -> float:
        return _clamp((float(x) - self.margin) / self.usable * self.duration, 0.0, self.duration)

    def clamp(self, seconds: float) -> float:
        return _clamp(float(seconds), 0.0, self.duration)

    def quantize(self, seconds: float, fps: int) -> float:
        """Snap to a frame boundary expressed exactly as frame_index / fps."""
        if fps <= 0:
            return self.clamp(seconds)
        frame = int(round(self.clamp(seconds) * fps))
        return frame / float(fps)


def _clamp(value: float, low: float, high: float) -> float:
    if high < low:
        return low
    return low if value < low else (high if value > high else value)


class SeekCoalescer:
    """Latest-position-wins scheduler for asynchronous seeks (see module doc)."""

    def __init__(self, send: Callable[[float], bool], min_interval: float = 0.0):
        self._send = send
        self.min_interval = max(0.0, float(min_interval))
        self._busy = False
        self._pending: Optional[float] = None
        self._last_sent: Optional[float] = None
        self._last_send_time: Optional[float] = None
        self._generation = 0
        #: incremented whenever the pending position is replaced
        self.coalesced = 0

    # ------------------------------------------------------------------
    @property
    def busy(self) -> bool:
        return self._busy

    @property
    def pending(self) -> Optional[float]:
        return self._pending

    @property
    def last_sent(self) -> Optional[float]:
        return self._last_sent

    def request(self, seconds: float) -> None:
        """Ask for a new position (never blocks, never queues duplicates)."""
        seconds = max(0.0, float(seconds))
        now = time.monotonic()
        if self._busy:
            if self._pending is not None:
                self.coalesced += 1
            self._pending = seconds
            return
        if (
            self.min_interval > 0
            and self._last_send_time is not None
            and now - self._last_send_time < self.min_interval
        ):
            # Throttled: do not emit another browser seek yet.  Remember the
            # newest position and send it once the interval elapses (next
            # request or complete()).
            self._pending = seconds
            return
        self._allocate(seconds)

    def complete(self) -> bool:
        """Called when the in-flight seek finished. Returns True if another was issued."""
        self._busy = False
        if self._pending is None:
            return False
        seconds = self._pending
        self._pending = None
        self._allocate(seconds)
        return True

    def reset(self) -> None:
        """Forget the in-flight state (page reload, project change)."""
        self._busy = False
        self._pending = None
        self._last_sent = None
        self._generation = 0

    # ------------------------------------------------------------------
    def _allocate(self, seconds: float) -> None:
        self._last_sent = seconds
        self._generation += 1
        self._busy = True
        self._last_send_time = time.monotonic()
        try:
            accepted = self._send(seconds)
        except Exception:
            accepted = False
        if not accepted:
            # Nothing was dispatched (no page yet): stay idle for the next request.
            self._busy = False
