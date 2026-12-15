'''Motion Graphics Rules — data model, presets and the generation specification.

Two ideas are kept deliberately separate:

* **StyleProfile**  — design language + animation behaviour + composition,
  derived from the reference videos *and* freely editable.  It says *how* the
  motion graphic looks and moves; it never dictates which colours are used.
* **ColorPalette**  — the six role colours the user owns.  Reference colours are
  only ever a *suggestion* that must be explicitly accepted.

:class:`MotionRules` binds them with aspect ratio, theme, animation/typography/
composition/effects rules.  :class:`RuleEngine` turns all of that into a
:class:`GenerationSpec` that the AI receives as structured data and that the
validator re-checks after generation.
'''
from __future__ import annotations

import uuid
from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional

from core.aspect_ratio import PRESETS as ASPECT_PRESETS, match_preset, ratio_label

PALETTE_ROLES = ("primary", "secondary", "accent", "background", "text", "highlight")
PALETTE_LABELS = {
    "primary": "Primary", "secondary": "Secondary", "accent": "Accent",
    "background": "Background", "text": "Text", "highlight": "Highlight",
}

#: Requirement 14: aspect ratios offered by the rules panel.
ASPECT_OPTIONS = [
    ("9:16", "9:16 Vertical", 1080, 1920),
    ("16:9", "16:9 Landscape", 1920, 1080),
    ("1:1", "1:1 Square", 1080, 1080),
    ("4:5", "4:5 Portrait", 1080, 1350),
    ("3:2", "3:2 Landscape", 1620, 1080),
    ("custom", "Custom ratio…", 0, 0),
]

THEMES = {
    "reference": "Reference-based",
    "dark_cyber": "Dark Cyber",
    "premium_luxury": "Premium Luxury",
    "minimal_tech": "Minimal Tech",
    "futuristic_hud": "Futuristic HUD",
    "product_showcase": "Clean Product Showcase",
    "cinematic": "Cinematic",
    "custom": "Custom theme",
}

ANIMATION_RULES = {
    "smooth": "Smooth motion",
    "cinematic": "Cinematic motion",
    "kinetic": "Fast kinetic motion",
    "minimal": "Minimal motion",
    "ui": "UI-based animation",
    "product_reveal": "Product reveal animation",
    "custom": "Custom motion behaviour",
}

TYPOGRAPHY_RULES = {
    "bold_headings": "Bold headings",
    "minimal_text": "Minimal text",
    "kinetic": "Kinetic typography",
    "reference": "Reference typography",
    "custom": "Custom text hierarchy",
}

COMPOSITION_RULES = {
    "centered": "Centered composition",
    "grid": "Grid-based layout",
    "product": "Product-focused",
    "text": "Text-focused",
    "ui_card": "UI-card layout",
    "reference": "Reference composition",
}

EFFECT_RULES = {
    "glow": "Glow",
    "particles": "Particles",
    "hud": "HUD",
    "blur": "Blur",
    "light_trails": "Light trails",
    "shadows": "Shadows",
    "depth": "Depth",
    "motion_blur": "Controlled motion blur",
}

DEFAULT_PALETTES = {
    "Dark Cyber Red": {"primary": "#ff3b47", "secondary": "#1a1a24", "accent": "#ff8a3d",
                       "background": "#0a0a12", "text": "#ffffff", "highlight": "#ffd6d8"},
    "Pastel Tech": {"primary": "#7c9cff", "secondary": "#c8b6ff", "accent": "#5eead4",
                    "background": "#f6f7fb", "text": "#232733", "highlight": "#a5b4fc"},
    "Premium Gold": {"primary": "#d4af37", "secondary": "#2a2430", "accent": "#f5d78e",
                     "background": "#110e0a", "text": "#faf3e0", "highlight": "#ffe9a8"},
    "Blue & White": {"primary": "#2f6bff", "secondary": "#7fa8ff", "accent": "#22d3ee",
                     "background": "#ffffff", "text": "#101828", "highlight": "#dbeafe"},
}


class RuleError(ValueError):
    '''An invalid rule / preset value (message is user-facing).'''


def _palette_ok(palette: Dict[str, str]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for role in PALETTE_ROLES:
        value = str(palette.get(role, "")).strip()
        if value and not value.startswith("#"):
            value = "#" + value
        if value and not (len(value) in (4, 7) and all(c in "0123456789abcdefABCDEF" for c in value[1:])):
            value = ""
        out[role] = value or DEFAULT_PALETTES["Blue & White"][role]
    return out


@dataclass
class ColorPalette:
    '''The user's colours.  ``source`` records whether they came from a reference.'''

    colors: Dict[str, str] = field(default_factory=lambda: dict(DEFAULT_PALETTES["Blue & White"]))
    locked: bool = False
    variation: float = 0.0          # 0..1 allowed controlled variation
    source: str = "user"            # "user" | "reference" (reference suggestion only)

    def __post_init__(self) -> None:
        self.colors = _palette_ok(self.colors or {})

    def to_dict(self) -> Dict[str, Any]:
        return {"colors": dict(self.colors), "locked": bool(self.locked),
                "variation": round(float(self.variation or 0), 2), "source": self.source}

    @classmethod
    def from_dict(cls, data: Dict[str, Any] | None, fallback: Optional["ColorPalette"] = None):
        if isinstance(fallback, ColorPalette):
            return cls(colors=dict(fallback.colors), locked=fallback.locked,
                       variation=fallback.variation, source=fallback.source)
        if not isinstance(data, dict):
            return cls()
        return cls(colors=dict(data.get("colors") or {}), locked=bool(data.get("locked", False)),
                   variation=float(data.get("variation", 0) or 0),
                   source=str(data.get("source") or "user"))


@dataclass
class StyleProfile:
    '''Design language and motion behaviour learned from references (no colours).'''

    visual_identity: str = ""            # e.g. "dark cyber, HUD panels, neon glow"
    design_language: List[str] = field(default_factory=list)
    background_style: str = ""
    lighting: str = ""
    glow_blur: str = ""
    depth: str = ""
    shapes: str = ""                     # shape language
    ui_design: str = ""
    typography: Dict[str, str] = field(default_factory=dict)
    animation: Dict[str, str] = field(default_factory=dict)
    composition: Dict[str, str] = field(default_factory=dict)
    effects: List[str] = field(default_factory=list)
    scene_structure: Dict[str, str] = field(default_factory=dict)
    transitions: str = ""
    pacing: str = ""
    confidence: Dict[str, float] = field(default_factory=dict)
    evidence: List[str] = field(default_factory=list)      # measured facts, not guesses

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any] | None) -> "StyleProfile":
        if not isinstance(data, dict):
            return cls()
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})

    def describe(self) -> str:
        '''One short line used by the "Rules Applied" summary.'''
        bits = [self.visual_identity or "reference", self.pacing or "", self.transitions or ""]
        return " · ".join(bit for bit in bits if bit)


@dataclass
class MotionRules:
    '''Everything the user controls for one style preset.'''

    name: str = "Untitled Style"
    aspect_ratio: str = "9:16"
    width: int = 1080
    height: int = 1920
    use_reference_ratio: bool = False
    theme: str = "reference"
    custom_theme: str = ""
    palette: ColorPalette = field(default_factory=ColorPalette)
    animation: str = "smooth"
    typography: str = "reference"
    composition: str = "reference"
    effects: List[str] = field(default_factory=lambda: ["glow"])
    #: Graphics engine this preset generates for (legacy | pixi2d | three3d | hybrid).
    engine: str = "legacy"
    style: StyleProfile = field(default_factory=StyleProfile)
    references: List[Dict[str, Any]] = field(default_factory=list)   # metadata only
    uid: str = ""
    modified: bool = False

    def __post_init__(self) -> None:
        if not self.uid:
            self.uid = uuid.uuid4().hex[:12]
        self.apply_aspect(self.aspect_ratio, self.width, self.height, self.use_reference_ratio)

    # -- aspect ratio ---------------------------------------------------
    def apply_aspect(self, key: str, width: int = 0, height: int = 0, from_reference: bool = False) -> None:
        self.use_reference_ratio = bool(from_reference)
        if from_reference and width and height:
            self.width, self.height = _even(width), _even(height)
            self.aspect_ratio = ratio_label(self.width, self.height)
            return
        for option_key, _label, w, h in ASPECT_OPTIONS:
            if option_key == key and w and h:
                self.aspect_ratio, self.width, self.height = key, w, h
                return
        self.aspect_ratio = "custom"
        self.width, self.height = _even(width or self.width), _even(height or self.height)
        if self.width <= 0 or self.height <= 0:
            raise RuleError("Custom aspect ratio needs both a width and a height.")

    @property
    def ratio_label(self) -> str:
        return ratio_label(self.width, self.height)

    @property
    def aspect_key(self) -> str:
        return match_preset(self.width, self.height)

    def validate(self) -> None:
        if not (self.name or "").strip():
            raise RuleError("The style preset needs a name.")
        if self.width < 16 or self.height < 16 or self.width > 8192 or self.height > 8192:
            raise RuleError("Canvas dimensions must be between 16 and 8192 pixels.")
        if self.theme not in THEMES:
            raise RuleError("Choose a valid theme.")
        if self.theme == "custom" and not self.custom_theme.strip():
            raise RuleError("Describe the custom theme in a few words.")
        if self.animation not in ANIMATION_RULES:
            raise RuleError("Choose a valid animation rule.")
        if self.typography not in TYPOGRAPHY_RULES:
            raise RuleError("Choose a valid typography rule.")
        if self.composition not in COMPOSITION_RULES:
            raise RuleError("Choose a valid composition rule.")
        if any(effect not in EFFECT_RULES for effect in self.effects):
            raise RuleError("Choose only valid effect rules.")
        from core.ai.engine_spec import ENGINE_MODES, normalize_engine
        self.engine = normalize_engine(self.engine, default="legacy")
        if self.engine not in ENGINE_MODES:
            raise RuleError("Choose a valid graphics engine.")
        self.palette.colors = _palette_ok(self.palette.colors)

    # -- serialisation ---------------------------------------------------
    def with_new_uid(self) -> "MotionRules":
        '''A copy with a fresh id ("Save as new" — never silently edits a built-in).'''
        copy = MotionRules.from_dict(self.to_dict()) or MotionRules()
        copy.uid = uuid.uuid4().hex[:12]
        return copy

    def to_dict(self) -> Dict[str, Any]:
        return {
            "uid": self.uid, "name": self.name,
            "aspect_ratio": self.aspect_ratio, "width": self.width, "height": self.height,
            "use_reference_ratio": self.use_reference_ratio,
            "theme": self.theme, "custom_theme": self.custom_theme,
            "palette": self.palette.to_dict(),
            "animation": self.animation, "typography": self.typography,
            "composition": self.composition, "effects": list(self.effects),
            "engine": self.engine,
            "style": self.style.to_dict(),
            "references": [dict(item) for item in self.references],
            "modified": self.modified,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> Optional["MotionRules"]:
        if not isinstance(data, dict):
            return None
        try:
            rules = cls(
                name=str(data.get("name") or "Untitled Style"),
                aspect_ratio=str(data.get("aspect_ratio") or "9:16"),
                width=int(data.get("width") or 1080),
                height=int(data.get("height") or 1920),
                use_reference_ratio=bool(data.get("use_reference_ratio", False)),
                theme=str(data.get("theme") or "reference"),
                custom_theme=str(data.get("custom_theme") or ""),
                palette=ColorPalette.from_dict(data.get("palette")),
                animation=str(data.get("animation") or "smooth"),
                typography=str(data.get("typography") or "reference"),
                composition=str(data.get("composition") or "reference"),
                effects=[str(e) for e in data.get("effects") or []],
                engine=str(data.get("engine") or "legacy"),
                style=StyleProfile.from_dict(data.get("style")),
                references=[dict(r) for r in data.get("references") or [] if isinstance(r, dict)],
                uid=str(data.get("uid") or ""),
            )
            rules.validate()
            return rules
        except (RuleError, TypeError, ValueError):
            return None

    # -- display ---------------------------------------------------------
    def theme_label(self) -> str:
        if self.theme == "custom":
            return self.custom_theme or "Custom theme"
        return THEMES.get(self.theme, self.theme)

    def palette_summary(self) -> str:
        return " / ".join(_role_name(self.palette.colors[r]) for r in ("primary", "background", "text"))


def _even(value: int) -> int:
    value = max(2, int(value))
    return value if value % 2 == 0 else value + 1


def _role_name(hex_value: str) -> str:
    common = {"#000000": "Black", "#ffffff": "White", "#0a0a12": "Near-black", "#f6f7fb": "Off-white"}
    return common.get(hex_value.lower(), hex_value.upper())


def reference_ratio(rules: MotionRules) -> Optional[str]:
    '''Ratio label of the first analysed reference, if any.'''
    for item in rules.references:
        if item.get("aspect_ratio"):
            return str(item["aspect_ratio"])
    return None


__all__ = [
    "PALETTE_ROLES", "PALETTE_LABELS", "ASPECT_OPTIONS", "THEMES", "ANIMATION_RULES",
    "TYPOGRAPHY_RULES", "COMPOSITION_RULES", "EFFECT_RULES", "DEFAULT_PALETTES",
    "ColorPalette", "StyleProfile", "MotionRules", "RuleError", "reference_ratio",
    "ASPECT_PRESETS",
]
