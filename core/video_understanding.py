"""Video understanding for Voiceover to Motion (Stage 3).

Representative frames are extracted **locally** with FFmpeg (exact seek per
frame, configurable interval), scene changes are detected with FFmpeg's scene
score, faces are detected locally, and the vision provider only *describes* the
frames it is sent.  Nothing here relies on a down-sampled video stream alone:

* :func:`sample_timestamps` plans one frame per scene (start/middle/end) plus
  every scene change, bounded by ``max_frames`` and spread evenly for long media.
* :func:`analyze_video` extracts those frames, runs local face detection on every
  extracted frame (:mod:`core.face_tracking`) and asks the vision provider for
  structured observations with timestamps.
* :func:`parse_observations` validates the provider reply (unknown values are
  dropped, never invented) and :func:`face_regions_from_observations` converts
  reported faces into protected regions when local detection is unavailable.

Observations are *data*: they feed the scene plan and the professional prompt,
and they are stored in the project so the analysis can be reviewed later.
"""
from __future__ import annotations

import base64
import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence

from core.face_tracking import FaceTrackSet, detect_faces, opencv_available, track_faces
from utils.ffmpeg_utils import detect_scene_changes, extract_frame_grid, probe_media

#: Frames sampled per scene window (start / middle / end).
FRAMES_PER_SCENE = 3
#: Hard cap of frames sent to the vision provider in one run.
MAX_FRAMES = 24
#: Longest side of an extracted analysis frame (pixels).
FRAME_WIDTH = 720
#: Local face-detection interval along the video (seconds).
FACE_SCAN_INTERVAL = 0.5

SUBJECTS = ("person", "people", "product", "screen", "text", "object", "landscape", "diagram", "none")
SHOTS = ("close-up", "medium", "wide", "aerial", "macro", "screen-recording")
MOVEMENTS = ("static", "slow-pan", "fast-pan", "handheld", "tracking", "zoom-in", "zoom-out", "cut")
COMPOSITIONS = ("centered", "rule-of-thirds", "left-subject", "right-subject", "full-frame", "split")


# ---------------------------------------------------------------------------
# Sampling
# ---------------------------------------------------------------------------
def sample_timestamps(duration: float, windows: Optional[Sequence] = None,
                      scene_changes: Sequence[float] = (), per_scene: int = FRAMES_PER_SCENE,
                      max_frames: int = MAX_FRAMES) -> List[float]:
    """Timestamps of the frames to analyse (ordered, unique, inside the media).

    One frame at the start/middle/end of every scene window, plus every detected
    scene change, plus a spread of frames over the whole timeline when there are
    no windows (so the complete video is still observed).  Long media is thinned
    evenly instead of being truncated - there is no arbitrary 15-second limit.
    """
    duration = max(0.0, float(duration or 0.0))
    if duration <= 0:
        return []
    picks: List[float] = []
    for window in windows or []:
        start = max(0.0, float(getattr(window, "start", 0.0)))
        length = max(0.05, float(getattr(window, "duration", duration)))
        count = max(1, int(per_scene))
        for index in range(count):
            fraction = 0.15 if count == 1 else 0.1 + 0.8 * index / max(1, count - 1)
            picks.append(min(duration - 0.01, start + length * fraction))
    if not windows:
        # No scene list yet: sample the whole media evenly (never only the cuts).
        base = max(3, int(per_scene))
        picks.extend(duration * (index + 0.5) / base for index in range(base))
    for change in scene_changes or []:
        picks.append(min(duration - 0.01, max(0.0, float(change) + 0.05)))
    picks = sorted({round(p, 3) for p in picks if 0 <= p < duration})
    limit = max(1, int(max_frames))
    if len(picks) > limit:
        # Keep the first and last frame and spread the rest evenly over the whole
        # timeline, so the observation still covers the complete media.
        step = (len(picks) - 1) / (limit - 1) if limit > 1 else 0
        picks = [picks[min(len(picks) - 1, round(i * step))] for i in range(limit)]
        picks = sorted(set(picks))
    return picks


# ---------------------------------------------------------------------------
# Observations
# ---------------------------------------------------------------------------
@dataclass
class FrameObservation:
    time: float
    frame: str = ""
    subject: str = "none"
    background: str = ""
    context: str = ""
    movement: str = "static"
    composition: str = ""
    faces: List[Dict[str, float]] = field(default_factory=list)
    safe_areas: List[str] = field(default_factory=list)
    description: str = ""

    def to_dict(self) -> Dict:
        return {
            "time": round(float(self.time), 3), "frame": self.frame, "subject": self.subject,
            "background": self.background, "context": self.context, "movement": self.movement,
            "composition": self.composition, "faces": [dict(f) for f in self.faces],
            "safe_areas": list(self.safe_areas), "description": self.description,
        }


@dataclass
class VideoUnderstanding:
    """Structured observations of the uploaded footage."""

    observations: List[FrameObservation] = field(default_factory=list)
    scene_changes: List[float] = field(default_factory=list)
    frames: List[str] = field(default_factory=list)
    face_tracks: FaceTrackSet = field(default_factory=FaceTrackSet)
    detector: str = "none"
    provider: str = ""
    model: str = ""
    notes: List[str] = field(default_factory=list)

    # ------------------------------------------------------------------
    def summary(self) -> str:
        subjects = sorted({o.subject for o in self.observations if o.subject not in ("", "none")})
        return (f"{len(self.observations)} frame observation(s) · "
                f"subject: {', '.join(subjects) or 'n/a'} · "
                f"{len(self.scene_changes)} scene change(s) · "
                f"{len(self.face_tracks.tracks)} face track(s) ({self.detector})")

    def subject(self) -> str:
        counts: Dict[str, int] = {}
        for item in self.observations:
            counts[item.subject] = counts.get(item.subject, 0) + 1
        if not counts:
            return "none"
        return max(counts.items(), key=lambda kv: (kv[1], kv[0] != "none"))[0]

    def background(self) -> str:
        for item in self.observations:
            if item.background:
                return item.background
        return ""

    def to_dict(self) -> Dict:
        return {
            "observations": [o.to_dict() for o in self.observations],
            "scene_changes": list(self.scene_changes),
            "faces": self.face_tracks.to_dict(),
            "detector": self.detector,
            "provider": self.provider,
            "model": self.model,
            "notes": list(self.notes),
        }


# ---------------------------------------------------------------------------
# Provider prompt / parsing
# ---------------------------------------------------------------------------
VISION_SYSTEM_PROMPT = (
    "You are MotionForge's video analyst. You receive several frames of one uploaded video, each "
    "labelled with its timestamp in seconds. Describe what the footage really shows so motion "
    "graphics can be placed without covering a speaker or the subject. Never invent people, text "
    "or objects that are not visible. Return ONLY JSON: "
    '{"frames":[{"time":0.0,"subject":"person|people|product|screen|text|object|landscape|diagram|none",'
    '"background":"short description","context":"what is happening",'
    '"movement":"static|slow-pan|fast-pan|handheld|tracking|zoom-in|zoom-out|cut",'
    '"composition":"centered|rule-of-thirds|left-subject|right-subject|full-frame|split",'
    '"faces":[{"x":0.3,"y":0.1,"w":0.2,"h":0.3}],'
    '"safe_areas":["top-left","top-right","left","right","bottom-left","bottom-right"],'
    '"description":"one sentence"}]}. '
    "Face boxes are normalized 0..1 (x/y = top-left corner). Report a face for every visible head. "
    "safe_areas lists the empty areas where graphics are readable."
)


def build_vision_prompt(timestamps: Sequence[float], language: str = "") -> str:
    lines = [
        f"FRAMES: {len(timestamps)} frames at " + ", ".join(f"{t:.2f}s" for t in timestamps) + ".",
        "Return one entry per frame, in the same order, with the exact 'time' value.",
    ]
    if language:
        lines.append(f"The spoken language is {language}; describe text that appears on screen "
                     "verbatim, in its original script.")
    lines.append("Only describe what is visible. Return the JSON object.")
    return "\n".join(lines)


def _num(value, default=0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _clamp_box(raw: Dict) -> Optional[Dict[str, float]]:
    if not isinstance(raw, dict):
        return None
    x = _num(raw.get("x"), -1)
    y = _num(raw.get("y"), -1)
    w = _num(raw.get("w", raw.get("width")), 0)
    h = _num(raw.get("h", raw.get("height")), 0)
    if x < 0 or y < 0 or w <= 0 or h <= 0:
        return None
    x, y = min(x, 1.0), min(y, 1.0)
    w, h = min(w, 1.0 - x), min(h, 1.0 - y)
    if w <= 0.01 or h <= 0.01:
        return None
    return {"x": round(x, 4), "y": round(y, 4), "w": round(w, 4), "h": round(h, 4)}


def _pick(value, allowed: Sequence[str], default: str) -> str:
    text = str(value or "").strip().lower().replace("_", "-")
    return text if text in allowed else default


def parse_observations(raw: str, timestamps: Sequence[float]) -> List[FrameObservation]:
    """Validate a vision reply; unusable entries are dropped, never fabricated."""
    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I).strip()
    try:
        data = json.loads(text)
    except ValueError:
        match = re.search(r"\{[\s\S]*\}", text)
        if not match:
            return []
        try:
            data = json.loads(match.group(0))
        except ValueError:
            return []
    frames = data.get("frames") if isinstance(data, dict) else data
    if not isinstance(frames, list):
        return []
    known = [round(float(t), 3) for t in timestamps]
    observations: List[FrameObservation] = []
    for index, item in enumerate(frames):
        if not isinstance(item, dict):
            continue
        time = item.get("time", item.get("timestamp"))
        try:
            time = round(float(time), 3)
        except (TypeError, ValueError):
            time = known[index] if index < len(known) else (known[-1] if known else 0.0)
        if known and time not in known:
            nearest = min(known, key=lambda t: abs(t - time))
            if abs(nearest - time) > 0.5:
                continue
            time = nearest
        faces = [box for box in (_clamp_box(f) for f in (item.get("faces") or [])) if box]
        observations.append(FrameObservation(
            time=time,
            subject=_pick(item.get("subject"), SUBJECTS, "none"),
            background=str(item.get("background") or "")[:300],
            context=str(item.get("context") or "")[:300],
            movement=_pick(item.get("movement"), MOVEMENTS, "static"),
            composition=_pick(item.get("composition"), COMPOSITIONS, ""),
            faces=faces,
            safe_areas=[str(a)[:40] for a in (item.get("safe_areas") or []) if isinstance(a, str)][:8],
            description=str(item.get("description") or "")[:400],
        ))
    observations.sort(key=lambda o: o.time)
    return observations


# ---------------------------------------------------------------------------
# Analysis
# ---------------------------------------------------------------------------
EncodeFn = Callable[[str], str]


def _encode_png(path: str, width: int = FRAME_WIDTH) -> str:
    """Base64 PNG for the provider (downscaled with PIL when available)."""
    try:
        from PIL import Image

        with Image.open(path) as image:
            image = image.convert("RGB")
            if image.width > width:
                ratio = width / image.width
                image = image.resize((width, max(1, int(image.height * ratio))))
            import io

            buffer = io.BytesIO()
            image.save(buffer, format="JPEG", quality=82)
            return base64.b64encode(buffer.getvalue()).decode("ascii")
    except Exception:  # noqa: BLE001 - PIL optional; the raw PNG still works
        return base64.b64encode(Path(path).read_bytes()).decode("ascii")


def analyze_video(video_path: str, ff, duration: float, work_dir: str,
                  windows: Optional[Sequence] = None,
                  vision_generate: Optional[Callable[[str, str, List[Dict[str, str]]], str]] = None,
                  language: str = "", interval: float = FACE_SCAN_INTERVAL,
                  max_frames: int = MAX_FRAMES, per_scene: int = FRAMES_PER_SCENE,
                  detect_faces_locally: bool = True,
                  progress: Optional[Callable[[str], None]] = None) -> VideoUnderstanding:
    """Stage 3: local frame extraction + faces + (optional) vision observations."""
    say = progress or (lambda _message: None)
    result = VideoUnderstanding()
    work = Path(work_dir)
    work.mkdir(parents=True, exist_ok=True)
    duration = max(0.0, float(duration or 0.0))
    if duration <= 0:
        result.notes.append("The video has no measurable duration; no frame was analysed.")
        return result
    # The reply carries one 'time' per frame we send; keep them in step with the
    # frames that were really extracted (a skipped extraction drops its entry).
    scene_changes: List[float] = []
    if ff is not None and getattr(ff, "available", False):
        say("Detecting scene changes…")
        try:
            scene_changes = detect_scene_changes(ff.ffmpeg, video_path)
        except Exception as exc:  # noqa: BLE001 - optimisation only
            result.notes.append(f"Scene change detection failed: {exc}")
    result.scene_changes = scene_changes
    timestamps = sample_timestamps(duration, windows, scene_changes, per_scene, max_frames)
    if ff is not None and getattr(ff, "available", False) and timestamps:
        say(f"Extracting {len(timestamps)} analysis frame(s)…")
        try:
            extracted = extract_frame_grid(ff.ffmpeg, video_path, str(work / "frames"),
                                            timestamps, width=FRAME_WIDTH, prefix="vf")
            # extract_frame_grid skips unreadable frames: keep times and files in step.
            names = {Path(p).stem for p in extracted}
            kept_times, kept_frames = [], []
            for index, time in enumerate(timestamps):
                expected = f"vf_{index:05d}"
                if expected in names:
                    kept_times.append(time)
                    kept_frames.append(str(work / "frames" / f"{expected}.png"))
            result.frames = kept_frames
            timestamps = kept_times
        except Exception as exc:  # noqa: BLE001 - reported, not hidden
            result.notes.append(f"Frame extraction failed: {exc}")

    # Local face tracking: exact interval sampling of the *video* (not the
    # provider's low frame rate), so tracking is precise between observations.
    if not detect_faces_locally:
        result.detector = "disabled"
    elif not opencv_available():
        result.detector = "unavailable (OpenCV not installed)"
        result.notes.append("Local face detection needs opencv-python-headless; the vision "
                            "provider's face boxes are used instead.")
    elif ff is not None and getattr(ff, "available", False):
        result.detector = "opencv"
        scan_times = [round(i * interval, 3) for i in range(int(duration / interval) + 1)]
        say(f"Tracking faces on {len(scan_times)} sample(s)…")
        scan_frames = extract_frame_grid(ff.ffmpeg, video_path, str(work / "faces"),
                                         scan_times, width=320, prefix="ff")
        observations = []
        for index, frame in enumerate(scan_frames):
            boxes = detect_faces(frame)
            if boxes:
                observations.append((scan_times[index], boxes))
        result.face_tracks = track_faces(
            observations, detector="opencv", interval=interval)
        say(f"Faces tracked · {len(result.face_tracks.tracks)} track(s)")

    # Vision provider: describes the extracted frames (structured observations).
    if vision_generate is not None and result.frames:
        # Cap simultaneous inline frames at 8 uniformly distributed slices to stay well
        # within provider rate/payload limits, retrying once with 4 frames on transient errors.
        pick = list(range(len(result.frames)))
        if len(pick) > 8:
            pick = sorted({int(round(i * (len(result.frames) - 1) / 7.0)) for i in range(8)})
        sel_frames = [result.frames[i] for i in pick]
        sel_times = [timestamps[i] for i in pick]
        say(f"Asking the vision model about {len(sel_frames)} frame(s)…")
        last_exc = None
        for attempt_limit in (len(sel_frames), min(4, len(sel_frames))):
            sub_idx = (
                list(range(len(sel_frames)))
                if attempt_limit == len(sel_frames)
                else sorted({int(round(i * (len(sel_frames) - 1) / max(1, attempt_limit - 1)))
                             for i in range(attempt_limit)})
            )
            sub_frames = [sel_frames[i] for i in sub_idx]
            sub_times = [sel_times[i] for i in sub_idx]
            try:
                images = [{"base64": _encode_png(frame), "mime": "image/jpeg"}
                          for frame in sub_frames]
                reply = vision_generate(VISION_SYSTEM_PROMPT,
                                        build_vision_prompt(sub_times, language), images)
                observations = parse_observations(reply, sub_times)
                if not observations:
                    result.notes.append("The vision provider returned no usable observation.")
                for observation in observations:
                    index = timestamps.index(observation.time) if observation.time in timestamps else -1
                    if 0 <= index < len(result.frames):
                        observation.frame = Path(result.frames[index]).name
                result.observations = observations
                last_exc = None
                break
            except Exception as exc:  # noqa: BLE001 - a failing vision stage is reported
                last_exc = exc
        if last_exc is not None:
            result.notes.append(f"Vision analysis failed: {str(last_exc)[:300]}")
    return result


def face_regions_from_observations(understanding: VideoUnderstanding) -> List[tuple]:
    """Face boxes reported by the provider, as tracking observations."""
    out = []
    for observation in understanding.observations:
        if observation.faces:
            out.append((observation.time, observation.faces))
    return out


def observations_for_window(understanding: VideoUnderstanding, start: float, end: float,
                            limit: int = 3) -> List[Dict]:
    """Observations that describe a scene window (used in the plan prompt)."""
    inside = [o for o in understanding.observations if start - 0.25 <= o.time <= end + 0.25]
    if not inside:
        nearest = sorted(understanding.observations,
                         key=lambda o: min(abs(o.time - start), abs(o.time - end)))
        inside = nearest[:1]
    return [o.to_dict() for o in inside[:limit]]


def understanding_from_dict(data: Dict) -> VideoUnderstanding:
    """Rebuild observations from a saved project (``media.understanding``)."""
    result = VideoUnderstanding()
    if not isinstance(data, dict):
        return result
    for item in data.get("observations") or []:
        if not isinstance(item, dict):
            continue
        try:
            time = float(item.get("time", 0.0))
        except (TypeError, ValueError):
            continue
        result.observations.append(FrameObservation(
            time=time, frame=str(item.get("frame") or ""),
            subject=str(item.get("subject") or "none"),
            background=str(item.get("background") or ""),
            context=str(item.get("context") or ""), movement=str(item.get("movement") or "static"),
            composition=str(item.get("composition") or ""),
            faces=[box for box in (_clamp_box(f) for f in item.get("faces") or []) if box],
            safe_areas=[str(a) for a in item.get("safe_areas") or []],
            description=str(item.get("description") or "")))
    result.scene_changes = [float(x) for x in data.get("scene_changes") or []
                            if isinstance(x, (int, float))]
    result.detector = str(data.get("detector") or "")
    result.provider = str(data.get("provider") or "")
    result.model = str(data.get("model") or "")
    result.notes = [str(n) for n in data.get("notes") or []]
    faces = data.get("faces") or {}
    if isinstance(faces, dict):
        result.face_tracks = FaceTrackSet(
            frames_analyzed=int(faces.get("frames_analyzed") or 0),
            faces_found=int(faces.get("faces_found") or 0),
            detector=str(faces.get("detector") or ""),
            interval=float(faces.get("interval") or 0.0))
    return result


__all__ = [
    "FrameObservation", "VideoUnderstanding", "analyze_video", "build_vision_prompt",
    "face_regions_from_observations", "observations_for_window", "parse_observations",
    "probe_media", "sample_timestamps", "understanding_from_dict", "VISION_SYSTEM_PROMPT",
]
