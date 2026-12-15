"""Face detection, tracking and face-safe placement for Voiceover to Motion.

Face Protection keeps captions and graphics away from eyes, mouth and the whole
head.  The work is split in two pure parts and one optional vision part:

* :func:`detect_faces` - local face detection of one image.  It uses **OpenCV**
  (``opencv-python-headless``) when it is installed, which is the de-facto
  standard detector and avoids inventing another one.  Without OpenCV the local
  detector reports "unavailable" and the caller falls back to the vision
  provider's observations.
* :func:`track_faces` - links per-frame detections into stable tracks, expands
  every box by a safety margin and interpolates across detection gaps, so a
  frame with a missed detection is still protected.
* :func:`protected_rects` / :func:`resolve_placement` - the placement logic:
  graphics and captions that would cover a face are moved to the nearest free
  slot, shrunk when no slot fits, and hidden for the moment when nothing fits.

Regions are normalized 0..1 with the same convention as the scene document
(``x``/``y`` = top-left, ``w``/``h`` = size).  When tracking is uncertain the
result is conservative: an unknown-but-likely face region is still protected.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

Rect = Dict[str, float]

#: Safety margin around a detected face box (fraction of the canvas, per side).
SAFETY_MARGIN_X = 0.035
SAFETY_MARGIN_Y = 0.045
#: A missing detection is bridged for at most this long (seconds).
MAX_GAP_SECONDS = 1.5
#: Two detections belong to the same face when their centres are this close
#: (fraction of the canvas). A face that moves quickly between two analysis
#: frames must still be matched, otherwise it would look like a new face.
MATCH_DISTANCE = 0.45
#: A track that was not matched for this long is closed (a new face appears).
REACQUIRE_SECONDS = 2.0

#: Human-readable detection states used in reports.
STATE_TRACKED = "tracked"
STATE_INTERPOLATED = "interpolated"
STATE_CONSERVATIVE = "conservative"


def _num(value, default=0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def clamp_rect(rect: Rect) -> Rect:
    x = min(max(_num(rect.get("x")), 0.0), 1.0)
    y = min(max(_num(rect.get("y")), 0.0), 1.0)
    w = min(max(_num(rect.get("w")), 0.0), 1.0 - x)
    h = min(max(_num(rect.get("h")), 0.0), 1.0 - y)
    return {"x": round(x, 4), "y": round(y, 4), "w": round(w, 4), "h": round(h, 4)}


def expand_rect(rect: Rect, margin_x: float = SAFETY_MARGIN_X,
                margin_y: float = SAFETY_MARGIN_Y) -> Rect:
    """Grow a box by a safety margin (the head is bigger than the face detector box)."""
    return clamp_rect({
        "x": _num(rect.get("x")) - margin_x,
        "y": _num(rect.get("y")) - margin_y,
        "w": _num(rect.get("w")) + margin_x * 2,
        "h": _num(rect.get("h")) + margin_y * 2,
    })


def rects_overlap(a: Rect, b: Rect) -> bool:
    return (a["x"] < b["x"] + b["w"] and b["x"] < a["x"] + a["w"]
            and a["y"] < b["y"] + b["h"] and b["y"] < a["y"] + a["h"])


def overlap_area(a: Rect, b: Rect) -> float:
    dx = min(a["x"] + a["w"], b["x"] + b["w"]) - max(a["x"], b["x"])
    dy = min(a["y"] + a["h"], b["y"] + b["h"]) - max(a["y"], b["y"])
    return max(0.0, dx) * max(0.0, dy)


def covers_face(rect: Rect, protected: Iterable[Rect], min_overlap: float = 0.02) -> bool:
    """True when ``rect`` would cover any protected face region."""
    for face in protected:
        if overlap_area(rect, face) > min_overlap:
            return True
    return False


# ---------------------------------------------------------------------------
# Local detection (OpenCV, optional)
# ---------------------------------------------------------------------------
def opencv_available() -> bool:
    try:
        import cv2  # noqa: F401
    except Exception:  # noqa: BLE001 - optional dependency
        return False
    return True


def _cascade():
    """Load OpenCV's bundled frontal-face cascade (part of the wheel, no download)."""
    import cv2

    path = getattr(cv2.data, "haarcascades", "") if hasattr(cv2, "data") else ""
    if path:
        import os

        candidate = os.path.join(path, "haarcascade_frontalface_default.xml")
        if os.path.exists(candidate):
            return cv2.CascadeClassifier(candidate)
    return None


def detect_faces(image_path: str, image_size: Optional[Tuple[int, int]] = None) -> List[Rect]:
    """Face boxes in an image (normalized).  Empty list when none or unavailable.

    ``image_size`` is ``(width, height)`` of the canvas the frame belongs to; the
    boxes are normalized against the *frame*, so callers pass the same frame size
    they feed the detector.
    """
    if not opencv_available():
        return []
    try:
        import cv2

        image = cv2.imread(str(image_path), cv2.IMREAD_GRAYSCALE)
        if image is None:
            return []
        height, width = image.shape[:2]
        if not width or not height:
            return []
        cascade = _cascade()
        if cascade is None or cascade.empty():
            return []
        faces = cascade.detectMultiScale(image, scaleFactor=1.12, minNeighbors=5,
                                         minSize=(max(24, width // 14), max(24, height // 14)))
        boxes = [clamp_rect({"x": x / width, "y": y / height,
                             "w": w / width, "h": h / height})
                 for (x, y, w, h) in faces]
        return sorted(boxes, key=lambda b: (b["x"], b["y"]))
    except Exception:  # noqa: BLE001 - detection must never break the pipeline
        return []


# ---------------------------------------------------------------------------
# Tracking
# ---------------------------------------------------------------------------
@dataclass
class FaceTrack:
    """One face followed through the video."""

    track_id: int
    samples: List[Tuple[float, Rect]] = field(default_factory=list)

    def add(self, time: float, rect: Rect) -> None:
        self.samples.append((round(float(time), 3), rect))

    def at(self, time: float) -> Optional[Rect]:
        """Track box at ``time`` (interpolated inside the track, None outside)."""
        if not self.samples:
            return None
        if time <= self.samples[0][0]:
            return self.samples[0][1] if abs(time - self.samples[0][0]) <= MAX_GAP_SECONDS else None
        if time >= self.samples[-1][0]:
            return self.samples[-1][1] if abs(time - self.samples[-1][0]) <= MAX_GAP_SECONDS else None
        for (t0, r0), (t1, r1) in zip(self.samples, self.samples[1:]):
            if t0 <= time <= t1:
                if t1 - t0 > MAX_GAP_SECONDS:
                    # Long gap: only trust the nearer sample, never invent motion.
                    return r0 if time - t0 <= t1 - time else r1
                p = (time - t0) / max(1e-6, t1 - t0)
                return {"x": round(r0["x"] + (r1["x"] - r0["x"]) * p, 4),
                        "y": round(r0["y"] + (r1["y"] - r0["y"]) * p, 4),
                        "w": round(r0["w"] + (r1["w"] - r0["w"]) * p, 4),
                        "h": round(r0["h"] + (r1["h"] - r0["h"]) * p, 4)}
        return None


@dataclass
class FaceTrackSet:
    """All tracks of a video plus the report fields the UI shows."""

    tracks: List[FaceTrack] = field(default_factory=list)
    frames_analyzed: int = 0
    faces_found: int = 0
    detector: str = ""
    interval: float = 0.0

    def is_empty(self) -> bool:
        return not any(track.samples for track in self.tracks)

    def to_dict(self) -> Dict:
        return {
            "detector": self.detector,
            "frames_analyzed": self.frames_analyzed,
            "faces_found": self.faces_found,
            "tracks": len([t for t in self.tracks if t.samples]),
            "interval": self.interval,
            "spans": [{"id": t.track_id, "start": t.samples[0][0], "end": t.samples[-1][0]}
                      for t in self.tracks if t.samples],
        }


def track_faces(observations: Sequence[Tuple[float, Sequence[Rect]]],
                detector: str = "opencv", interval: float = 0.0,
                reacquire: float = REACQUIRE_SECONDS) -> FaceTrackSet:
    """Link per-time detections into tracks and expand them by the safety margin.

    ``observations`` is ``[(time, [face_box, ...]), ...]`` in time order.  Each
    detection joins the most recent, nearest track whose last sample is fresh
    enough, so a face stays one stable track across frames (a missed detection is
    bridged by interpolation instead of starting a second face).
    """
    result = FaceTrackSet(detector=detector, interval=interval)
    open_tracks: List[FaceTrack] = []
    for time, boxes in sorted(observations, key=lambda item: item[0]):
        time = float(time)
        result.frames_analyzed += 1
        result.faces_found += len(boxes)
        used: set = set()
        for box in boxes:
            box = clamp_rect(box)
            centre = (box["x"] + box["w"] / 2, box["y"] + box["h"] / 2)
            best, best_distance = None, None
            for track in open_tracks:
                if id(track) in used or not track.samples:
                    continue
                last_t, last = track.samples[-1]
                if time - last_t > reacquire:
                    continue
                last_centre = (last["x"] + last["w"] / 2, last["y"] + last["h"] / 2)
                distance = math.hypot(centre[0] - last_centre[0], centre[1] - last_centre[1])
                # Prefer the most recent sample, then the closest centre.
                key = (distance, time - last_t)
                if best_distance is None or key < best_distance:
                    best, best_distance = track, key
            if best is None or best_distance[0] > MATCH_DISTANCE:
                best = FaceTrack(track_id=len(result.tracks))
                result.tracks.append(best)
                open_tracks.append(best)
            best.add(time, expand_rect(box))
            used.add(id(best))
    return result


def conservative_fallback(start: float, end: float) -> List[Tuple[float, Rect]]:
    """A conservative region when detection is impossible but faces are likely.

    A centred head-and-shoulders box: graphics may still use the sides and the
    top, but never the centre of the frame where a speaker usually is.
    """
    region = expand_rect({"x": 0.32, "y": 0.06, "w": 0.36, "h": 0.80})
    return [(round(start, 3), region), (round(max(start, end), 3), region)]


# ---------------------------------------------------------------------------
# Placement
# ---------------------------------------------------------------------------
def protected_rects(tracks: FaceTrackSet, time: float) -> List[Rect]:
    """Expanded face regions visible at ``time``."""
    out = []
    for track in tracks.tracks:
        box = track.at(time)
        if box is not None:
            out.append(box)
    return out


@dataclass
class Placement:
    """Where an object or caption may be drawn, or why it is hidden."""

    rect: Rect
    moved: bool = False
    hidden: bool = False
    reason: str = ""

    def to_dict(self) -> Dict:
        return {"rect": dict(self.rect), "moved": self.moved, "hidden": self.hidden,
                "reason": self.reason}


#: Candidate slots tried in order when the requested position is unsafe.
def _candidate_slots(rect: Rect) -> List[Rect]:
    w, h = rect["w"], rect["h"]
    slots = [
        rect,
        {"x": 0.06, "y": 0.06, "w": w, "h": h},                       # top-left
        {"x": 1 - 0.06 - w, "y": 0.06, "w": w, "h": h},               # top-right
        {"x": 0.06, "y": 0.06, "w": w, "h": h},                       # (same, kept explicit)
        {"x": 1 - 0.06 - w, "y": 0.62, "w": w, "h": h},               # lower-right
        {"x": 0.06, "y": 0.62, "w": w, "h": h},                       # lower-left
        {"x": (1 - w) / 2, "y": 0.04, "w": w, "h": h},                # top-centre
        {"x": (1 - w) / 2, "y": 1 - 0.06 - h, "w": w, "h": h},        # bottom-centre
    ]
    seen = []
    for slot in slots:
        slot = clamp_rect(slot)
        if not any(abs(slot["x"] - s["x"]) < 1e-3 and abs(slot["y"] - s["y"]) < 1e-3
                   for s in seen):
            seen.append(slot)
    return seen


def resolve_placement(rect: Rect, protected: Sequence[Rect],
                      allow_shrink: bool = True) -> Placement:
    """A face-safe position for ``rect``.

    Order: the requested position → the nearest free slot → a shrunk copy → hide.
    Only the *placed* copy moves; the scene document keeps the authored position,
    so a later frame without a face keeps the design intent.
    """
    rect = clamp_rect(rect)
    if not protected:
        return Placement(rect)
    if not covers_face(rect, protected):
        return Placement(rect)
    for slot in _candidate_slots(rect)[1:]:
        if not covers_face(slot, protected):
            return Placement(slot, moved=True, reason="moved away from a face")
    if allow_shrink and rect["w"] > 0.12 and rect["h"] > 0.04:
        narrow = clamp_rect({"x": rect["x"], "y": rect["y"],
                             "w": rect["w"] * 0.6, "h": rect["h"] * 0.75})
        for slot in _candidate_slots(narrow):
            if not covers_face(slot, protected):
                return Placement(slot, moved=True, reason="shrunk to avoid a face")
    return Placement(rect, hidden=True, reason="no face-safe area for this object")


def safe_band(protected: Sequence[Rect], top: float = 0.70, bottom: float = 0.97,
              height: float = 0.10) -> Optional[Rect]:
    """The first horizontal band in ``[top, bottom]`` free of every protected face."""
    y = top
    while y + height <= bottom + 1e-6:
        band = {"x": 0.07, "y": round(y, 4), "w": 0.86, "h": height}
        if not covers_face(band, protected):
            return band
        y += 0.03
    return None


def face_safe_report(objects: Iterable[Tuple[str, Rect]], tracks: FaceTrackSet,
                     times: Sequence[float]) -> Dict:
    """Counts of unsafe placements before and after protection (used in reports/tests)."""
    times = list(times) or [0.0]
    unsafe = 0
    repaired = 0
    samples = 0
    for _obj_id, rect in objects:
        for time in times:
            samples += 1
            protected = protected_rects(tracks, time)
            if covers_face(clamp_rect(rect), protected):
                unsafe += 1
                if not resolve_placement(rect, protected).hidden:
                    repaired += 1
    return {"samples": samples, "unsafe": unsafe, "repaired": repaired,
            "tracks": len([t for t in tracks.tracks if t.samples])}
