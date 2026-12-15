"""Aspect ratio presets and resolution math shared by the inspector and the export dialog.

All resolution values stay inside MotionForge as integers; ratios are only used
to *derive* a missing dimension, never to scale content (the canvas element
keeps its own aspect ratio and is letterboxed, so animations are never
stretched).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Tuple

from config.settings import ASPECT_PRESETS

CUSTOM_KEY = "custom"


@dataclass(frozen=True)
class AspectPreset:
    key: str
    name: str
    ratio: str
    ratio_value: float
    width: int
    height: int

    @property
    def is_custom(self) -> bool:
        return self.key == CUSTOM_KEY or not self.width or not self.height

    def label(self) -> str:
        if self.is_custom:
            return f"{self.name} ({self.ratio})"
        return f"{self.name} · {self.ratio} · {self.width}×{self.height}"


PRESETS: List[AspectPreset] = [AspectPreset(**p) for p in ASPECT_PRESETS]


def preset(key: str) -> Optional[AspectPreset]:
    return next((p for p in PRESETS if p.key == key), None)


def preset_by_name(name: str) -> Optional[AspectPreset]:
    return next((p for p in PRESETS if p.name == name), None)


def match_preset(width: int, height: int) -> str:
    """Key of the preset whose dimensions match exactly (else 'custom')."""
    for p in PRESETS:
        if not p.is_custom and p.width == int(width) and p.height == int(height):
            return p.key
    return CUSTOM_KEY


def ratio_label(width: int, height: int) -> str:
    """Nearest common ratio label for arbitrary dimensions (e.g. '16:9')."""
    if not width or not height:
        return "Custom"
    exact = match_preset(width, height)
    if exact != CUSTOM_KEY:
        return (preset(exact) or PRESETS[0]).ratio
    candidates = [(16, 9), (9, 16), (1, 1), (4, 5), (5, 4), (3, 4), (4, 3), (21, 9), (9, 21), (2, 3), (3, 2)]
    value = width / height
    best = min(candidates, key=lambda c: abs(c[0] / c[1] - value))
    if abs(best[0] / best[1] - value) <= 0.02:
        return f"{best[0]}:{best[1]}"
    from math import gcd

    g = gcd(int(width), int(height)) or 1
    w, h = int(width) // g, int(height) // g
    if w > 40 or h > 40:
        return f"{value:.3f}:1"
    return f"{w}:{h}"


def fit_dimensions(width: int, height: int, max_width: int, max_height: int) -> Tuple[int, int]:
    """Largest size with the (width, height) aspect ratio that fits the box."""
    if width <= 0 or height <= 0:
        return max(1, max_width), max(1, max_height)
    scale = min(max_width / width, max_height / height)
    return max(1, int(width * scale)), max(1, int(height * scale))


def fill_scale(width: int, height: int, view_width: int, view_height: int) -> float:
    """Zoom factor that covers the view (the excess is cropped by the view only)."""
    if width <= 0 or height <= 0:
        return 1.0
    # A small margin keeps the canvas edge visible instead of cropping content.
    return max(view_width / width, view_height / height) * 0.985


def size_for_ratio(ratio_value: float, reference: int = 1080, axis: str = "height") -> Tuple[int, int]:
    """Even dimensions for a ratio using ``reference`` as width or height."""
    if ratio_value <= 0:
        return 0, 0
    if axis == "width":
        w = reference
        h = int(round(reference / ratio_value))
    else:
        h = reference
        w = int(round(reference * ratio_value))
    return _even(w), _even(h)


# ---------------------------------------------------------------------------
# Composition: source aspect ratio vs canvas aspect ratio
# ---------------------------------------------------------------------------
def composition_warning(source_w: int, source_h: int, canvas_w: int, canvas_h: int,
                        mode: str = "fit") -> str:
    """Human-readable note when the source and canvas ratios differ.

    Returns "" when both ratios match (within 0.5 %).
    """
    if not (source_w and source_h and canvas_w and canvas_h):
        return ""
    src = source_w / source_h
    dst = canvas_w / canvas_h
    if abs(src - dst) / max(1e-6, dst) <= 0.005:
        return ""
    src_ratio = ratio_label(source_w, source_h)
    dst_ratio = ratio_label(canvas_w, canvas_h)
    effect = {
        "fit": "the whole composition is shown with letterbox bars",
        "fill": "the composition fills the canvas and the overflow is cropped",
        "stretch": "the composition is stretched — proportions will change",
    }.get(mode, "")
    return (f"Source is {src_ratio} but the canvas is {dst_ratio}: {effect}."
            " Original project files are not modified.")


def staged_size(source_w: int, source_h: int, canvas_w: int, canvas_h: int,
                mode: str = "fit") -> Tuple[int, int]:
    """Rendered size of the source content inside the canvas (even pixels).

    * fit     — largest source-aspect rect that fits (bars on two sides)
    * fill    — source-aspect rect that covers the canvas (cropped by the canvas)
    * stretch — the canvas itself
    """
    if not (source_w and source_h and canvas_w and canvas_h):
        return canvas_w, canvas_h
    if mode == "stretch":
        return _even(canvas_w), _even(canvas_h)
    if mode == "fill":
        scale = max(canvas_w / source_w, canvas_h / source_h)
    else:
        scale = min(canvas_w / source_w, canvas_h / source_h)
    return _even(round(source_w * scale)), _even(round(source_h * scale))


def _even(v: int) -> int:
    v = max(2, int(v))
    return v if v % 2 == 0 else v + 1


# ---------------------------------------------------------------------------
# AI Assistant generation settings: central resolution & preset math
# ---------------------------------------------------------------------------
AI_ASPECT_OPTIONS: List[Tuple[str, str]] = [
    ("16:9", "16:9 — Landscape"),
    ("9:16", "9:16 — Portrait"),
    ("1:1", "1:1 — Square"),
    ("4:3", "4:3 — Standard"),
    ("3:4", "3:4 — Portrait Standard"),
    ("21:9", "21:9 — Cinematic"),
    ("custom", "Custom"),
]

RESOLUTION_TIERS: List[Tuple[str, str]] = [
    ("480p", "480p"),
    ("720p", "720p HD"),
    ("1080p", "1080p Full HD"),
    ("1440p", "1440p QHD"),
    ("2160p", "2160p 4K"),
]

AI_FPS_OPTIONS: List[int] = [24, 25, 30, 50, 60]

DEFAULT_AI_DURATION: float = 10.0

AI_DURATION_OPTIONS: List[Tuple[object, str]] = [
    (5.0, "5 seconds"),
    (10.0, "10 seconds"),
    (15.0, "15 seconds"),
    (20.0, "20 seconds"),
    (30.0, "30 seconds"),
    (45.0, "45 seconds"),
    (60.0, "60 seconds"),
    (CUSTOM_KEY, "Custom Duration"),
]


def calculate_total_frames(duration_seconds: float, fps: int) -> int:
    """Centralized frame-count calculation (duration * fps, minimum 1)."""
    from core.timeline import frame_count

    return frame_count(float(duration_seconds), int(fps))

RESOLUTION_SHORT_EDGE = {
    "480p": 480,
    "720p": 720,
    "1080p": 1080,
    "1440p": 1440,
    "2160p": 2160,
}

RESOLUTION_MATRIX: dict = {
    "16:9": {
        "480p": (854, 480),
        "720p": (1280, 720),
        "1080p": (1920, 1080),
        "1440p": (2560, 1440),
        "2160p": (3840, 2160),
    },
    "9:16": {
        "480p": (480, 854),
        "720p": (720, 1280),
        "1080p": (1080, 1920),
        "1440p": (1440, 2560),
        "2160p": (2160, 3840),
    },
    "1:1": {
        "480p": (480, 480),
        "720p": (720, 720),
        "1080p": (1080, 1080),
        "1440p": (1440, 1440),
        "2160p": (2160, 2160),
    },
    "4:3": {
        "480p": (640, 480),
        "720p": (960, 720),
        "1080p": (1440, 1080),
        "1440p": (1920, 1440),
        "2160p": (2880, 2160),
    },
    "3:4": {
        "480p": (480, 640),
        "720p": (720, 960),
        "1080p": (1080, 1440),
        "1440p": (1440, 1920),
        "2160p": (2160, 2880),
    },
    "21:9": {
        "480p": (1120, 480),
        "720p": (1680, 720),
        "1080p": (2560, 1080),
        "1440p": (3440, 1440),
        "2160p": (5120, 2160),
    },
}


def normalize_resolution_tier(tier: str) -> str:
    clean = str(tier or "1080p").strip().lower()
    if clean in ("4k", "2160", "2160p 4k"):
        return "2160p"
    if clean in ("qhd", "1440", "1440p qhd"):
        return "1440p"
    if clean in ("fhd", "1080", "1080p full hd", "full hd"):
        return "1080p"
    if clean in ("hd", "720", "720p hd"):
        return "720p"
    if clean in ("sd", "480"):
        return "480p"
    return clean if clean in RESOLUTION_SHORT_EDGE else "1080p"


def calculate_resolution(
    ratio_str: str,
    resolution_tier: str,
    custom_size: Tuple[int, int] = (1920, 1080),
) -> Tuple[int, int]:
    """Return even (width, height) for a given aspect ratio and resolution tier."""
    clean_ratio = str(ratio_str or "16:9").strip()
    if clean_ratio.lower() == CUSTOM_KEY:
        cw, ch = custom_size
        return _even(cw or 1920), _even(ch or 1080)
    tier = normalize_resolution_tier(resolution_tier)
    by_ratio = RESOLUTION_MATRIX.get(clean_ratio)
    if by_ratio and tier in by_ratio:
        return by_ratio[tier]
    short_edge = RESOLUTION_SHORT_EDGE[tier]
    if ":" in clean_ratio:
        try:
            a, b = (float(x) for x in clean_ratio.split(":", 1))
            if a > 0 and b > 0:
                val = a / b
                axis = "height" if val >= 1.0 else "width"
                return size_for_ratio(val, reference=short_edge, axis=axis)
        except (TypeError, ValueError):
            pass
    return RESOLUTION_MATRIX["16:9"][tier]


def detect_resolution_tier(width: int, height: int) -> str:
    """Closest named resolution tier (``480p``..``2160p``) for a dimension pair."""
    w, h = int(width or 0), int(height or 0)
    if not w or not h:
        return "1080p"
    short_edge = min(w, h)
    return min(
        RESOLUTION_SHORT_EDGE.items(),
        key=lambda item: abs(item[1] - short_edge),
    )[0]


def normalize_ai_aspect(ratio_str: str) -> str:
    clean = str(ratio_str or "16:9").strip()
    valid = {k for k, _lbl in AI_ASPECT_OPTIONS}
    if clean in valid:
        return clean
    low = clean.lower()
    if low in valid:
        return low
    return CUSTOM_KEY
