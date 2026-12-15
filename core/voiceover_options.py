"""Voiceover to Motion: independent generation options and caption design presets.

Every option is independent and persisted (``AppSettings.vo2m_options``):

===========================  =================================================
option                       effect on the pipeline
===========================  =================================================
generate_captions            visible caption track (speech analysis always runs)
generate_motion_graphics     the animated overlay itself
original_video_background    the uploaded video fills the stage (background layer)
preserve_original_audio      the original narration is muxed into the export
face_protection              captions/graphics keep faces free (safe regions)
motion_only                  no original video at all: graphics alone on a
                             solid or transparent background
background_mode              ``solid`` (baked colour) or ``transparent``
use_uploaded_assets          the AI asset registry is offered as generation context
===========================  =================================================

"Motion Graphics Only" and "Original Video Background" are resolved to a
*composition mode* by :func:`composition_plan`, which is the single place the
renderer, the document and the tests read:

================  =================  ==========================================
original video bg motion_only        composition
================  =================  ==========================================
on                off                ``overlay``   (video + graphics + captions)
on                on                 ``motion``    (motion-only wins)
off               off                ``motion``    (no video, baked background)
off               on                 ``motion``
================  =================  ==========================================

The original media is only ever *read*: analysis files are temporary, the copy in
the project is byte-identical, and nothing in this module writes to an upload.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, asdict
from typing import Any, Dict, List, Optional

BACKGROUND_SOLID = "solid"
BACKGROUND_TRANSPARENT = "transparent"
BACKGROUND_MODES = (BACKGROUND_SOLID, BACKGROUND_TRANSPARENT)

COMPOSITION_OVERLAY = "overlay"
COMPOSITION_MOTION = "motion"

#: Option keys, in UI order, with their labels and help texts.
OPTION_SPECS: List[Dict[str, str]] = [
    {"key": "generate_captions", "label": "Enable Hinglish Captions",
     "help": "Render spoken words as independent timed Roman-script Hinglish captions. Turning this "
             "off leaves Layer 1 video and Layer 2 motion graphics intact."},
    {"key": "generate_motion_graphics", "label": "Enable Motion Graphics",
     "help": "Animate transparent text, diagrams and graphics on Layer 2 above the background. "
             "Turning this off leaves the original video and captions intact."},
    {"key": "original_video_background", "label": "Show Original Video as Background",
     "help": "Render the uploaded footage on Layer 1 beneath transparent motion graphics and captions. "
             "Off excludes the original video from preview and final MP4."},
    {"key": "preserve_original_audio", "label": "Preserve Original Audio",
     "help": "Mux the original narration (untouched) into the exported video."},
    {"key": "face_protection", "label": "Face Protection",
     "help": "Keep captions and graphics away from detected faces (eyes, mouth, whole head)."},
    {"key": "motion_only", "label": "Motion Graphics Only",
     "help": "Never include the original video: graphics alone on a solid or transparent "
             "background. Overrides 'Use Original Video as Background'."},
    {"key": "use_uploaded_assets", "label": "Use Uploaded Assets",
     "help": "Offer the project's uploaded images, logos and video clips to the generator."},
]

DEFAULT_OPTIONS: Dict[str, Any] = {
    "generate_captions": True,
    "generate_motion_graphics": True,
    "original_video_background": True,
    "preserve_original_audio": True,
    "face_protection": True,
    "motion_only": False,
    "background_mode": BACKGROUND_SOLID,
    "use_uploaded_assets": True,
}

BOOL_KEYS = tuple(spec["key"] for spec in OPTION_SPECS)


@dataclass
class GenerationOptions:
    """The Voiceover to Motion checkbox set (independent and persisted)."""

    generate_captions: bool = True
    generate_motion_graphics: bool = True
    original_video_background: bool = True
    preserve_original_audio: bool = True
    face_protection: bool = True
    motion_only: bool = False
    background_mode: str = BACKGROUND_SOLID
    use_uploaded_assets: bool = True

    # ------------------------------------------------------------------
    def __post_init__(self) -> None:
        for key in BOOL_KEYS:
            setattr(self, key, bool(getattr(self, key)))
        if self.background_mode == "transparent":
            self.background_mode = BACKGROUND_TRANSPARENT
        elif self.background_mode not in BACKGROUND_MODES:
            self.background_mode = BACKGROUND_SOLID

    # ------------------------------------------------------------------
    @property
    def composition(self) -> str:
        """``overlay`` (video background) or ``motion`` (graphics only)."""
        return composition_values(self)

    @property
    def transparent(self) -> bool:
        return self.motion_only and self.background_mode == BACKGROUND_TRANSPARENT

    def any_output(self) -> bool:
        """False when neither captions nor motion graphics would be rendered."""
        return self.generate_captions or self.generate_motion_graphics

    def blocked(self) -> str:
        """Why this combination cannot be generated ("" = valid)."""
        if not self.any_output():
            return ("Nothing would be rendered: enable Generate Motion Graphics and/or "
                    "Generate Captions.")
        return ""

    def summary_lines(self) -> List[str]:
        lines = [
            f"Captions: {'ON' if self.generate_captions else 'OFF'}",
            f"Motion graphics: {'ON' if self.generate_motion_graphics else 'OFF'}",
            ("Composition: motion graphics only "
             f"({'transparent' if self.transparent else 'solid'} background, no original video)")
            if self.composition == COMPOSITION_MOTION else
            "Composition: original video background + overlay",
            f"Original audio: {'preserved' if self.preserve_original_audio else 'not muxed'}",
            f"Face protection: {'ON' if self.face_protection else 'OFF'}",
            f"Uploaded assets: {'used' if self.use_uploaded_assets else 'ignored'}",
        ]
        return lines

    # ------------------------------------------------------------------
    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Any) -> "GenerationOptions":
        if isinstance(data, GenerationOptions):
            return copy.deepcopy(data)
        if not isinstance(data, dict):
            return cls()
        known = {f: data[f] for f in cls.__dataclass_fields__ if f in data}  # type: ignore[attr-defined]
        return cls(**known)

    def copy(self) -> "GenerationOptions":
        return GenerationOptions.from_dict(self.to_dict())


def composition_values(options: GenerationOptions) -> str:
    """The composition mode of an option set (see the table in the module docs)."""
    if options.motion_only:
        return COMPOSITION_MOTION
    return COMPOSITION_OVERLAY if options.original_video_background else COMPOSITION_MOTION


def composition_plan(options: GenerationOptions, has_video: bool) -> Dict[str, Any]:
    """What the pipeline must build for this option set and upload.

    Returns ``{"composition", "video_background", "include_video", "transparent",
    "background_mode", "captions", "motion", "audio"}``.  ``include_video`` is
    the only flag that may put the footage inside the composition, so "Motion
    Graphics Only" can never leak the original video into the output.
    """
    composition = composition_values(options)
    include_video = bool(has_video and composition == COMPOSITION_OVERLAY)
    return {
        "composition": composition,
        "video_background": bool(options.original_video_background),
        "include_video": include_video,
        "transparent": bool(options.transparent),
        "background_mode": BACKGROUND_TRANSPARENT if options.transparent else BACKGROUND_SOLID,
        "captions": bool(options.generate_captions),
        "motion": bool(options.generate_motion_graphics),
        "audio": bool(options.preserve_original_audio),
    }


# ---------------------------------------------------------------------------
# Caption design presets
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class CaptionPreset:
    """One caption look applied to the caption objects (never to the transcript)."""

    key: str
    name: str
    description: str
    font: str = "geometric"
    weight: str = "600"
    size_ratio: float = 0.042          # fraction of canvas height
    color: str = "#ffffff"
    highlight: str = ""                # colour for emphasised keywords ("" = none)
    upper_case: bool = False
    letter_spacing: float = 0.0
    max_chars: int = 42
    lines: int = 2                     # words per caption line multiplier (1 or 2)
    band: bool = False                 # translucent band behind the text
    band_color: str = "#000000"
    band_alpha: float = 0.5
    shadow: bool = False
    anchor: str = "bottom"             # bottom | lower-third | center
    animation: str = "fade_up"         # fade | fade_up | pop | type_in | wipe | bounce | glitch | ...
    category: str = "general"
    word_mode: str = "line"            # line | word-highlight | karaoke | scaling-words | pill-sweep | typewriter | underline
    outline_px: float = 0.0
    outline_color: str = "#000000"
    glow_color: str = ""
    gradient_css: str = ""
    pill_radius: int = 8
    source_inspiration: str = "MotionForge"


def _load_presets() -> List[CaptionPreset]:
    from core.caption_presets_catalog import build_caption_preset_rows  # noqa: PLC0415

    return build_caption_preset_rows(CaptionPreset)


CAPTION_PRESETS: List[CaptionPreset] = _load_presets()

CAPTION_PRESETS_BY_KEY = {preset.key: preset for preset in CAPTION_PRESETS}
CAPTION_PRESET_NAMES = [preset.name for preset in CAPTION_PRESETS]


def caption_preset(key_or_name: str) -> CaptionPreset:
    """Resolve a preset by key or display name (unknown → Minimal Clean)."""
    text = str(key_or_name or "").strip()
    if text in CAPTION_PRESETS_BY_KEY:
        return CAPTION_PRESETS_BY_KEY[text]
    for preset in CAPTION_PRESETS:
        if preset.name.lower() == text.lower():
            return preset
    return CAPTION_PRESETS[0]


#: Vertical anchor of the caption band (normalized 0..1, top-left of the box).
CAPTION_ANCHOR_Y: Dict[str, float] = {"bottom": 0.855, "lower-third": 0.70, "center": 0.46}


def caption_placement(preset: CaptionPreset, height_fraction: float = 0.10) -> Dict[str, float]:
    """Normalized caption box for a preset (x, y, w, h)."""
    y = CAPTION_ANCHOR_Y.get(preset.anchor, CAPTION_ANCHOR_Y["bottom"])
    return {"x": 0.07, "y": round(y, 4), "w": 0.86, "h": round(max(0.05, height_fraction), 4)}


def apply_caption_prompt(text: str, preset: CaptionPreset) -> str:
    """Apply only *presentation* (case) to a caption; meaning and words are kept."""
    value = str(text or "")
    return value.upper() if preset.upper_case else value


def option_warnings(options: GenerationOptions, has_video: bool, has_audio: bool) -> List[str]:
    """User-facing notes for option combinations that change the output."""
    notes: List[str] = []
    if options.motion_only and options.original_video_background:
        notes.append("Motion Graphics Only is ON: the original video background is ignored.")
    if options.original_video_background and not has_video:
        notes.append("Use Original Video as Background is ON but no video was uploaded; "
                     "the graphics stand alone.")
    if not options.preserve_original_audio and has_audio:
        notes.append("Preserve Original Audio is OFF: the exported video will be silent.")
    if options.background_mode == BACKGROUND_TRANSPARENT and not options.motion_only:
        notes.append("A transparent background needs Motion Graphics Only; otherwise the video "
                     "or the solid background fills the stage.")
    if not options.generate_motion_graphics and options.generate_captions:
        notes.append("Motion graphics are OFF: only the caption track is rendered.")
    return notes


def default_options() -> GenerationOptions:
    return GenerationOptions(**DEFAULT_OPTIONS)


def options_from_settings(settings) -> GenerationOptions:
    """Load the persisted options (old settings without them keep the defaults)."""
    data = getattr(settings, "vo2m_options", None) if settings is not None else None
    return GenerationOptions.from_dict(data) if data else default_options()


def save_options(settings, options: GenerationOptions, caption_preset_name: str = "",
                 output_dir: Optional[str] = None) -> None:
    """Persist the options (never a secret, never a media path)."""
    if settings is None:
        return
    settings.vo2m_options = options.to_dict()
    if caption_preset_name:
        settings.vo2m_caption_preset = str(caption_preset_name)
    if output_dir is not None:
        settings.vo2m_output_dir = str(output_dir)
