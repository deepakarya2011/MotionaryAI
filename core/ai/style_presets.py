'''Built-in style presets + rule-engine access from application settings.

:func:`rules_store` returns the preset store bound to an ``AppSettings``
instance; :func:`build_generation_spec` returns the structured specification a
generation must follow (or ``None`` when no preset is applied and the rules
panel is switched off).
'''
from __future__ import annotations

from typing import List, Optional

from core.ai.motion_rules import (
    ColorPalette,
    MotionRules,
    StyleProfile,
    DEFAULT_PALETTES,
)
from core.ai.rule_engine import GenerationSpec, RuleEngine, StylePresetStore


def _preset(uid: str, name: str, aspect: str, width: int, height: int, theme: str,
            palette: str, animation: str, typography: str, composition: str,
            effects: List[str], identity: str, extra: dict | None = None) -> MotionRules:
    style = StyleProfile(visual_identity=identity, **(extra or {}))
    return MotionRules(
        uid=uid, name=name, aspect_ratio=aspect, width=width, height=height,
        theme=theme, palette=ColorPalette(colors=dict(DEFAULT_PALETTES[palette])),
        animation=animation, typography=typography, composition=composition,
        effects=list(effects), style=style,
    )


BUILTIN_PRESETS: List[MotionRules] = [
    _preset(
        "builtin_dark_cyber_red", "Dark Cyber Red", "9:16", 1080, 1920, "dark_cyber",
        "Dark Cyber Red", "kinetic", "kinetic", "ui_card",
        ["glow", "hud", "particles", "depth", "light_trails"],
        "dark cyber HUD interface with sharp panels and thin separator lines",
        {
            "design_language": ["HUD panels", "thin rule lines", "sharp corners", "glitching accents"],
            "background_style": "near-black void with faint grid",
            "lighting": "rim light on panels, dark shadow fill",
            "glow_blur": "tight glow on key elements, slight bloom",
            "depth": "layered panels with parallax",
            "shapes": "sharp geometric rectangles, thin strokes",
            "ui_design": "corner brackets, stat readouts, ticker bars",
            "typography": {"heading": "condensed uppercase", "weight": "bold",
                           "alignment": "left-aligned within panels",
                           "animation": "fast type-on and letter stagger"},
            "animation": {"entrance": "slide with clip reveal", "exit": "quick fade and slide",
                          "movement": "left-to-right panel sweeps", "easing": "expo-out for entrances, in-out for holds",
                          "speed": "fast (0.25-0.5s)"},
            "composition": {"subject_placement": "off-centre with HUD frame",
                            "hierarchy": "big headline, small data labels",
                            "balance": "dense upper area, breathing bottom"},
            "scene_structure": {"transitions": "hard cut with flash frame", "reveal_pattern": "panel build-up"},
            "transitions": "hard cut with a one-frame flash",
            "pacing": "fast, 0.5-1.0s per beat",
        },
    ),
    _preset(
        "builtin_premium_gold", "Premium Gold Startup", "16:9", 1920, 1080, "premium_luxury",
        "Premium Gold", "cinematic", "bold_headings", "centered",
        ["glow", "shadows", "depth", "blur"],
        "premium luxury brand film with soft gold light and deep vignette",
        {
            "design_language": ["elegant serif display", "soft vignette", "slow parallax"],
            "background_style": "deep gradient with soft light bloom",
            "lighting": "soft key light, long shadows, cinematic falloff",
            "glow_blur": "gentle bloom, shallow depth of field",
            "depth": "foreground product, blurred midground",
            "shapes": "smooth curves, thin gold rules",
            "typography": {"heading": "elegant serif", "weight": "light-to-medium",
                           "alignment": "centred", "animation": "slow letter-spacing drift"},
            "animation": {"entrance": "slow fade and rise", "exit": "soft fade",
                          "movement": "camera push and parallax", "easing": "smooth ease-in-out",
                          "speed": "slow (1.5-2.5s)"},
            "composition": {"balance": "symmetrical, generous margins", "spacing": "airy"},
            "scene_structure": {"transitions": "dissolve", "reveal_pattern": "light sweep"},
            "transitions": "slow dissolve with light sweep",
            "pacing": "slow, 2-3s per beat",
        },
    ),
    _preset(
        "builtin_minimal_tech", "Minimal Tech Explainer", "1:1", 1080, 1080, "minimal_tech",
        "Pastel Tech", "smooth", "minimal_text", "grid",
        ["shadows", "depth", "blur"],
        "clean minimal tech explainer with rounded cards on a light background",
        {
            "design_language": ["rounded card", "clean grid", "line icons"],
            "background_style": "flat light surface",
            "lighting": "soft ambient, no harsh shadows",
            "glow_blur": "none",
            "depth": "flat with subtle card elevation",
            "shapes": "rounded rectangles, circles",
            "ui_design": "stacked cards, progress pills",
            "typography": {"heading": "geometric sans", "weight": "semibold",
                           "alignment": "left", "animation": "mask reveal"},
            "animation": {"entrance": "card scale and fade", "exit": "fade",
                          "movement": "vertical list build", "easing": "out-cubic",
                          "speed": "medium (0.6-1s)"},
            "composition": {"balance": "grid of four", "spacing": "consistent 24px gutter"},
            "scene_structure": {"transitions": "soft wipe", "reveal_pattern": "list build"},
            "transitions": "soft directional wipe",
            "pacing": "medium, 1-1.5s per beat",
        },
    ),
    _preset(
        "builtin_hud_reveal", "Futuristic HUD Blue", "9:16", 1080, 1920, "futuristic_hud",
        "Blue & White", "smooth", "kinetic", "centered",
        ["hud", "glow", "particles", "depth"],
        "futuristic HUD with concentric rings, scanning lines and data overlays",
        {
            "design_language": ["concentric rings", "scanning line", "data labels"],
            "background_style": "deep gradient with radial glow",
            "glow_blur": "soft glow on rings and text",
            "depth": "rings at different scales imply depth",
            "shapes": "circles, arcs, thin lines",
            "typography": {"heading": "wide uppercase", "weight": "medium",
                           "alignment": "centred", "animation": "letter tracking in"},
            "animation": {"entrance": "ring draw-on", "exit": "fade",
                          "movement": "slow rotation", "easing": "in-out-sine",
                          "speed": "medium (0.8-1.2s)"},
            "transitions": "radial morph",
            "pacing": "medium, 1-2s per beat",
        },
    ),
]


def rules_store(settings) -> StylePresetStore:
    return StylePresetStore(settings, builtin_presets=BUILTIN_PRESETS)


def active_rules(settings) -> Optional[MotionRules]:
    store = rules_store(settings)
    return store.active()


def build_generation_spec(settings) -> Optional[GenerationSpec]:
    '''Specification for generation, or None when the master creative toggle is OFF.'''
    if not bool(getattr(settings, "motion_rules_enabled", True)):
        return None
    store = rules_store(settings)
    rules = store.active()
    if rules is None:
        return None
    effort = str(getattr(settings, "ai_effort", "Medium") or "Medium")
    return RuleEngine(store).build_spec(rules, effort, "")
