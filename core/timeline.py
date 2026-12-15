"""Exact frame math for video rendering."""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction


def frame_count(duration_seconds: float, fps: int) -> int:
    """total_frames = duration_seconds * fps (rounded to the nearest frame)."""
    return max(1, int(round(float(duration_seconds) * int(fps))))


def frame_time(frame_number: int, fps: int) -> float:
    """frame_time = frame_number / fps  (exact, computed from the fraction)."""
    return frame_number / int(fps)


@dataclass(frozen=True)
class FrameRange:
    """Half-open [start_frame, end_frame) range at a fixed fps."""

    start_frame: int
    end_frame: int
    fps: int

    def __post_init__(self) -> None:
        if self.fps <= 0:
            raise ValueError("fps must be positive")
        if self.start_frame < 0:
            raise ValueError("start_frame must be >= 0")
        if self.end_frame <= self.start_frame:
            raise ValueError("end_frame must be greater than start_frame")

    @classmethod
    def from_seconds(cls, start: float, end: float, fps: int) -> "FrameRange":
        start_frame = max(0, int(round(float(start) * fps)))
        end_frame = int(round(float(end) * fps))
        return cls(start_frame, max(start_frame + 1, end_frame), int(fps))

    @property
    def count(self) -> int:
        return self.end_frame - self.start_frame

    @property
    def duration_seconds(self) -> float:
        return self.count / self.fps

    def frame_index(self, i: int) -> int:
        """Absolute project frame number for local output frame *i*."""
        return self.start_frame + i

    def time_of(self, i: int) -> float:
        return frame_time(self.frame_index(i), self.fps)

    def iter_frames(self):
        for i in range(self.count):
            yield i, self.frame_index(i), self.time_of(i)


def fps_fraction(fps: int) -> Fraction:
    """Exact framerate fraction (FFmpeg ``-framerate`` accepts ``N/1``)."""
    return Fraction(int(fps), 1)
