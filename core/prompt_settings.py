"""Prompt-aware project settings parser and conflict-safe resolver.

Precedence rules (strict per field, never clobbering unspecified fields):
1. Prompt explicit settings (unless overridden manually in the UI afterwards).
2. User-selected UI settings (Inspector / Project / Export / Rules controls).
3. Application defaults (1920x1080, 16:9, 30 FPS, 15.0s).
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple

from core import aspect_ratio as ar

STANDARD_RATIO_DIMENSIONS: Dict[str, Tuple[int, int]] = {
    "16:9": (1920, 1080),
    "9:16": (1080, 1920),
    "1:1": (1080, 1080),
    "4:5": (1080, 1350),
    "5:4": (1350, 1080),
    "3:2": (1620, 1080),
    "2:3": (1080, 1620),
    "4:3": (1440, 1080),
    "3:4": (1080, 1440),
    "21:9": (2560, 1080),
}

RATIO_VALUES: Dict[str, float] = {
    "16:9": 16 / 9,
    "9:16": 9 / 16,
    "1:1": 1.0,
    "4:5": 4 / 5,
    "5:4": 5 / 4,
    "3:2": 3 / 2,
    "2:3": 2 / 3,
    "4:3": 4 / 3,
    "3:4": 3 / 4,
    "21:9": 21 / 9,
}

ORIENTATION_DEFAULT_RATIO: Dict[str, str] = {
    "vertical": "9:16",
    "portrait": "9:16",
    "landscape": "16:9",
    "horizontal": "16:9",
    "square": "1:1",
}

_RATIO_RE = re.compile(r"(?<!\d)(21|16|9|5|4|3|2|1)\s*:\s*(21|16|9|5|4|3|2|1)(?!\d)")
_RES_RE = re.compile(r"(?<!\d)(\d{3,4})\s*(?:[x×*]|\bby\b)\s*(\d{3,4})(?!\d)", re.I)
_ORIENT_RE = re.compile(r"\b(vertical|portrait|landscape|horizontal|square)\b", re.I)
_FPS_RE = re.compile(r"(?<!\d)(\d{1,3}(?:\.\d+)?)\s*(?:fps|frames?\s*(?:per\s*second|/\s*s))\b", re.I)
_DURATION_RE = re.compile(
    r"(?<!\d)(\d+(?:\.\d+)?)\s*(seconds?|secs?|sec|s|minutes?|mins?|min|m)\b"
    r"|\bduration\s*(?:is|of|:|=)?\s*(\d+(?:\.\d+)?)\s*(seconds?|secs?|sec|s|minutes?|mins?|min|m)?\b",
    re.I,
)
_QUALITY_TIER_RE = re.compile(r"\b(4k|2160p|1440p|1080p|720p|480p)\b", re.I)


def _even(value: float, minimum: int = 16, maximum: int = 7680) -> int:
    rounded = max(minimum, min(maximum, int(round(value))))
    return rounded if rounded % 2 == 0 else max(minimum, rounded - 1)


def _orientation_of_ratio(ratio_text: str) -> str:
    val = RATIO_VALUES.get(ratio_text, 0.0)
    if not val:
        return ""
    if abs(val - 1.0) <= 0.03:
        return "square"
    return "portrait" if val < 1.0 else "landscape"


def _orientation_of_dims(width: int, height: int) -> str:
    if width <= 0 or height <= 0:
        return ""
    if abs(width - height) <= max(2, int(0.03 * max(width, height))):
        return "square"
    return "portrait" if height > width else "landscape"


def _adapt_resolution_to_ratio(width: int, height: int, ratio_text: str) -> Tuple[int, int]:
    """Keep short-edge/pixel scale of (width, height) while obeying ``ratio_text``."""
    target = RATIO_VALUES.get(ratio_text)
    if not target:
        return STANDARD_RATIO_DIMENSIONS.get(ratio_text, (width, height))
    if width > 0 and height > 0:
        current = width / height
        # Same-side flip (e.g. 1920x1080 adapted to 9:16 -> 1080x1920)
        if abs((1.0 / current) - target) <= 0.03:
            return _even(height), _even(width)
        short_edge = min(width, height)
        if target >= 1.0:
            return _even(short_edge * target), _even(short_edge)
        return _even(short_edge), _even(short_edge / target)
    return STANDARD_RATIO_DIMENSIONS.get(ratio_text, (1920, 1080))


@dataclass(frozen=True)
class PromptConflict:
    """Represents a contradictory technical instruction inside one prompt."""

    field: str
    message: str
    aspect_choice: str = ""
    resolution_choice: Tuple[int, int] = (0, 0)
    resolved_note: str = ""


@dataclass
class PromptSettingsDetection:
    """Purely prompt-extracted technical hints before UI/default merging."""

    aspect_ratio: Optional[str] = None
    orientation: Optional[str] = None
    width: Optional[int] = None
    height: Optional[int] = None
    resolution_explicit: bool = False
    duration: Optional[float] = None
    fps: Optional[int] = None
    detected_fields: List[str] = field(default_factory=list)
    conflicts: List[PromptConflict] = field(default_factory=list)

    @property
    def has_any(self) -> bool:
        return bool(self.detected_fields)

    def signature(self) -> Tuple:
        """Stable key used to tell when prompt-specified technical tokens changed."""
        return (
            self.aspect_ratio,
            self.orientation,
            self.width,
            self.height,
            self.duration,
            self.fps,
            len(self.conflicts),
        )


@dataclass
class ResolvedProjectSettings:
    """Single source of truth consumed by UI, AI prompt, Preview, and Export."""

    width: int
    height: int
    aspect_ratio: str
    aspect_key: str
    fps: int
    duration: float
    resolution_tier: str = "1080p"
    sources: Dict[str, str] = field(default_factory=dict)
    detection: Optional[PromptSettingsDetection] = None
    conflicts: List[PromptConflict] = field(default_factory=list)
    banner_text: str = ""

    def to_technical_dict(self) -> Dict:
        return {
            "width": int(self.width),
            "height": int(self.height),
            "aspect_ratio": self.aspect_ratio,
            "aspect_key": self.aspect_key,
            "resolution": self.resolution_tier,
            "fps": int(self.fps),
            "duration": float(self.duration),
            "duration_seconds": float(self.duration),
            "total_frames": self.total_frames(),
        }

    def total_frames(self) -> int:
        return ar.calculate_total_frames(float(self.duration), int(self.fps))


def parse_prompt_settings(prompt: str, conflict_policy: str = "prefer_aspect") -> PromptSettingsDetection:
    """Detect aspect ratio, orientation, resolution, duration, and FPS from prompt text."""
    text = str(prompt or "").strip()
    if not text:
        return PromptSettingsDetection()

    ratios_found: List[str] = []
    for match in _RATIO_RE.finditer(text):
        cand = f"{int(match.group(1))}:{int(match.group(2))}"
        if cand in RATIO_VALUES and cand not in ratios_found:
            ratios_found.append(cand)

    orientations_found: List[str] = []
    for match in _ORIENT_RE.finditer(text):
        word = match.group(1).lower()
        canonical = "portrait" if word in ("vertical", "portrait") else (
            "landscape" if word in ("landscape", "horizontal") else "square"
        )
        if canonical not in orientations_found:
            orientations_found.append(canonical)

    resolutions_found: List[Tuple[int, int]] = []
    for match in _RES_RE.finditer(text):
        w, h = int(match.group(1)), int(match.group(2))
        if 120 <= w <= 7680 and 120 <= h <= 7680:
            pair = (_even(w), _even(h))
            if pair not in resolutions_found:
                resolutions_found.append(pair)

    tier_found: Optional[str] = None
    tier_match = _QUALITY_TIER_RE.search(text)
    if tier_match and not resolutions_found:
        tier_found = tier_match.group(1).lower()

    fps_found: List[int] = []
    for match in _FPS_RE.finditer(text):
        try:
            val = int(round(float(match.group(1))))
        except ValueError:
            continue
        if 1 <= val <= 240 and val not in fps_found:
            fps_found.append(val)

    durations_found: List[float] = []
    for match in _DURATION_RE.finditer(text):
        num_str = match.group(1) or match.group(3)
        unit = (match.group(2) or match.group(4) or "s").lower()
        if not num_str:
            continue
        try:
            raw_val = float(num_str)
        except ValueError:
            continue
        if not math.isfinite(raw_val) or raw_val <= 0:
            continue
        seconds = raw_val * 60.0 if unit.startswith("m") else raw_val
        seconds = round(seconds, 3)
        if 0.5 <= seconds <= 3600.0 and seconds not in durations_found:
            durations_found.append(seconds)

    conflicts: List[PromptConflict] = []
    if len(ratios_found) > 1:
        conflicts.append(PromptConflict(
            field="aspect_ratio",
            message=f"Conflicting aspect ratios requested ({', '.join(ratios_found)}). Using {ratios_found[0]}.",
            resolved_note=f"Using {ratios_found[0]}",
        ))
    if len(orientations_found) > 1:
        conflicts.append(PromptConflict(
            field="orientation",
            message=f"Conflicting orientations requested ({', '.join(orientations_found)}). Using {orientations_found[0]}.",
            resolved_note=f"Using {orientations_found[0]}",
        ))
    if len(resolutions_found) > 1:
        dims_str = ", ".join(f"{w}x{h}" for w, h in resolutions_found)
        conflicts.append(PromptConflict(
            field="resolution",
            message=f"Conflicting resolutions requested ({dims_str}). Using {resolutions_found[0][0]}x{resolutions_found[0][1]}.",
            resolved_note=f"Using {resolutions_found[0][0]}x{resolutions_found[0][1]}",
        ))
    if len(durations_found) > 1:
        conflicts.append(PromptConflict(
            field="duration",
            message=f"Conflicting durations requested ({', '.join(f'{d:g}s' for d in durations_found)}). Using {durations_found[0]:g}s.",
            resolved_note=f"Using {durations_found[0]:g}s",
        ))
    if len(fps_found) > 1:
        conflicts.append(PromptConflict(
            field="fps",
            message=f"Conflicting frame rates requested ({', '.join(f'{f} FPS' for f in fps_found)}). Using {fps_found[0]} FPS.",
            resolved_note=f"Using {fps_found[0]} FPS",
        ))

    aspect = ratios_found[0] if ratios_found else None
    orientation = orientations_found[0] if orientations_found else None
    res = resolutions_found[0] if resolutions_found else None
    fps_val = fps_found[0] if fps_found else None
    dur_val = durations_found[0] if durations_found else None

    # Orientation implies ratio when explicit ratio wasn't given.
    if aspect is None and orientation is not None:
        aspect = ORIENTATION_DEFAULT_RATIO[orientation]
    elif aspect is not None and orientation is not None:
        aspect_orient = _orientation_of_ratio(aspect)
        if aspect_orient and aspect_orient != orientation:
            conflicts.append(PromptConflict(
                field="aspect_orientation",
                message=f"Aspect ratio {aspect} ({aspect_orient}) conflicts with '{orientation}'.",
                aspect_choice=aspect,
                resolved_note=f"Kept {aspect}",
            ))

    # Handle shorthand tiers like "480p", "720p", "1080p", "1440p", "4k" respecting detected orientation/ratio
    if res is None and tier_found is not None:
        ratio_use = aspect or "16:9"
        res = ar.calculate_resolution(ratio_use, tier_found)

    resolution_explicit = res is not None
    # Cross-check aspect ratio vs explicit WxH resolution (e.g. "9:16 1920x1080")
    if aspect is not None and res is not None:
        expected_ratio = RATIO_VALUES.get(aspect, 0.0)
        actual_ratio = res[0] / res[1]
        if expected_ratio and abs(actual_ratio - expected_ratio) / expected_ratio > 0.04:
            adapted = _adapt_resolution_to_ratio(res[0], res[1], aspect)
            res_ratio = ar.ratio_label(res[0], res[1])
            if conflict_policy == "prefer_resolution":
                resolved_msg = f"Kept explicit {res[0]}x{res[1]} ({res_ratio})"
                aspect = res_ratio
                res_out = res
            else:
                resolved_msg = f"Matched {aspect} as {adapted[0]}x{adapted[1]}"
                res_out = adapted
            conflicts.append(PromptConflict(
                field="aspect_resolution",
                message=f"Requested aspect {aspect} conflicts with resolution {res[0]}×{res[1]} ({res_ratio}).",
                aspect_choice=f"{aspect} ({adapted[0]}×{adapted[1]})",
                resolution_choice=res,
                resolved_note=resolved_msg,
            ))
            res = res_out
    elif aspect is not None and res is None:
        res = STANDARD_RATIO_DIMENSIONS.get(aspect)
    elif aspect is None and res is not None:
        aspect = ar.ratio_label(res[0], res[1])
        orientation = _orientation_of_dims(res[0], res[1])

    detected_fields: List[str] = []
    if aspect is not None and (ratios_found or orientations_found or resolution_explicit or tier_found):
        detected_fields.append("aspect_ratio")
    if res is not None:
        detected_fields.append("resolution")
    if dur_val is not None:
        detected_fields.append("duration")
    if fps_val is not None:
        detected_fields.append("fps")

    return PromptSettingsDetection(
        aspect_ratio=aspect,
        orientation=orientation,
        width=res[0] if res else None,
        height=res[1] if res else None,
        resolution_explicit=resolution_explicit,
        duration=dur_val,
        fps=fps_val,
        detected_fields=detected_fields,
        conflicts=conflicts,
    )


def format_detected_banner(
    detection: PromptSettingsDetection,
    resolved: Optional[ResolvedProjectSettings] = None,
) -> str:
    """Format a compact UI summary containing ONLY fields detected in the prompt."""
    if not detection.has_any:
        return ""
    parts: List[str] = []
    if "aspect_ratio" in detection.detected_fields:
        ratio = (resolved.aspect_ratio if resolved else detection.aspect_ratio) or ""
        if ratio:
            parts.append(ratio)
    if "resolution" in detection.detected_fields:
        w = resolved.width if resolved else detection.width
        h = resolved.height if resolved else detection.height
        if w and h:
            parts.append(f"{w}×{h}")
    if "duration" in detection.detected_fields and detection.duration is not None:
        dur = resolved.duration if resolved else detection.duration
        parts.append(f"{dur:g}s")
    if "fps" in detection.detected_fields and detection.fps is not None:
        fps = resolved.fps if resolved else detection.fps
        parts.append(f"{fps} FPS")
    text = "Detected: " + " · ".join(parts) if parts else ""
    if detection.conflicts and text:
        note = detection.conflicts[0].resolved_note
        if note:
            text += f"  ({note})"
    return text


def resolve_project_settings(
    prompt: str,
    *,
    ui_settings: Optional[Dict] = None,
    app_defaults: Optional[Dict] = None,
    manual_overrides: Optional[Iterable[str]] = None,
    conflict_policy: str = "prefer_aspect",
) -> ResolvedProjectSettings:
    """Resolve final project settings using strict precedence:
    Prompt explicit (unless in ``manual_overrides``) > User UI > App defaults.
    Unspecified fields are never overwritten.
    """
    ui = dict(ui_settings or {})
    defaults = {"width": 1920, "height": 1080, "aspect_ratio": "16:9", "fps": 30, "duration": 15.0}
    if app_defaults:
        defaults.update({k: v for k, v in app_defaults.items() if v is not None})
    overrides = set(manual_overrides or ())

    detection = parse_prompt_settings(prompt, conflict_policy=conflict_policy)
    sources: Dict[str, str] = {}

    def _ui_or_default(key: str):
        if key in ui and ui[key] is not None:
            sources[key] = "ui"
            return ui[key]
        sources[key] = "default"
        return defaults[key]

    # Dimensions + Aspect Ratio stay mutually consistent when prompt sets either.
    prompt_sets_dims = (
        ("width" not in overrides and "height" not in overrides and "resolution" not in overrides and "aspect_ratio" not in overrides)
        and (detection.width is not None and detection.height is not None)
    )
    if prompt_sets_dims:
        width = _even(detection.width)
        height = _even(detection.height)
        ratio = detection.aspect_ratio or ar.ratio_label(width, height)
        sources["width"] = "prompt"
        sources["height"] = "prompt"
        sources["aspect_ratio"] = "prompt"
    else:
        width = _even(float(_ui_or_default("width")))
        height = _even(float(_ui_or_default("height")))
        ratio = str(ui.get("aspect_ratio") or "").strip() or ar.ratio_label(width, height)
        if "aspect_ratio" in ui and ui["aspect_ratio"]:
            sources["aspect_ratio"] = "ui"
        else:
            sources["aspect_ratio"] = sources.get("width", "default")

    if detection.fps is not None and "fps" not in overrides:
        fps = int(detection.fps)
        sources["fps"] = "prompt"
    else:
        fps = max(1, min(240, int(_ui_or_default("fps"))))

    if detection.duration is not None and "duration" not in overrides:
        duration = float(detection.duration)
        sources["duration"] = "prompt"
    else:
        duration = max(0.5, float(_ui_or_default("duration")))

    aspect_key = ar.match_preset(width, height)
    res_tier = str(ui.get("resolution") or "").strip() if not prompt_sets_dims else ""
    if not res_tier or prompt_sets_dims:
        res_tier = ar.detect_resolution_tier(width, height)
    else:
        res_tier = ar.normalize_resolution_tier(res_tier)

    conflicts = list(detection.conflicts)
    banner = format_detected_banner(detection)
    # If the user explicitly locked UI generation settings and the prompt requests
    # a different aspect ratio/orientation or FPS, preserve the UI choice and note it cleanly.
    if (
        ("aspect_ratio" in overrides or "resolution" in overrides or "width" in overrides)
        and detection.aspect_ratio
        and detection.aspect_ratio != ratio
    ):
        note = f"Preserved {ratio} ({width}×{height}) from Generation Settings; prompt mentioned {detection.aspect_ratio}"
        conflicts.append(PromptConflict(
            field="ui_override",
            message=note,
            aspect_choice=ratio,
            resolved_note=note,
        ))
        banner = note

    resolved = ResolvedProjectSettings(
        width=width,
        height=height,
        aspect_ratio=ratio,
        aspect_key=aspect_key,
        fps=fps,
        duration=duration,
        resolution_tier=res_tier,
        sources=sources,
        detection=detection,
        conflicts=conflicts,
        banner_text=banner,
    )
    if not banner:
        resolved.banner_text = format_detected_banner(detection, resolved)
    return resolved
