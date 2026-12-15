'''Style preset storage + the Rule Engine (specification, enforcement, compliance).

``StylePresetStore`` persists presets in the application settings
(``style_presets`` / ``style_preset_default`` / ``active_style_preset``).

``RuleEngine`` is the single place that turns a preset + effort into:

* the *structured* generation specification sent to the AI,
* the system/user prompt text derived from it,
* post-generation compliance checks, and
* the mandatory canvas fix (aspect ratio is never left to the model).
'''
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional

from core.ai.effort import profile as effort_profile
from core.ai.motion_rules import (
    ANIMATION_RULES,
    COMPOSITION_RULES,
    EFFECT_RULES,
    PALETTE_ROLES,
    TYPOGRAPHY_RULES,
    ColorPalette,
    MotionRules,
    RuleError,
    StyleProfile,
)

#: Phrases that reveal a layout built for a website viewport instead of the canvas.
VIEWPORT_PIXELS = (
    "1440px", "1440 x", "1280px", "viewport.width", "innerwidth", "100vw",
    "desktop viewport", "1440\u00d7900", "1440x900",
)

# ---------------------------------------------------------------------------
# Words that identify a foreign visual identity (requirement 8/10)
# ---------------------------------------------------------------------------
STYLE_WORDS = {
    "cyber": "cyberpunk", "cyberpunk": "cyberpunk", "neon": "cyberpunk",
    "cartoon": "cartoon", "anime": "anime", "manga": "anime",
    "luxury": "luxury", "gaming": "gaming", "game": "gaming",
    "watercolor": "watercolor", "hand-drawn": "hand-drawn", "clay": "stylised-3d",
    "3d render": "stylised-3d", "photoreal": "photoreal",
}


@dataclass
class GenerationSpec:
    '''Structured rules handed to the generator (and used by the validator).'''

    rules: MotionRules
    effort: str
    spec_detail: str
    max_output_tokens: int
    scene_limit_hint: int
    planning_stages: int
    prompt: str
    json_spec: Dict

    def summary_lines(self) -> List[str]:
        rules = self.rules
        from core.ai.canvas_containment import DEFAULT_SAFE_INSET
        safe = DEFAULT_SAFE_INSET
        lines = [
            f"Aspect Ratio: {rules.ratio_label} Locked ({rules.width}×{rules.height})",
            f"Theme: {rules.theme_label()}",
            f"Palette: {rules.palette_summary()}" + (" · locked" if rules.palette.locked else ""),
            f"Animation: {ANIMATION_RULES.get(rules.animation, rules.animation)}",
            f"Typography: {TYPOGRAPHY_RULES.get(rules.typography, rules.typography)}",
            f"Composition: {COMPOSITION_RULES.get(rules.composition, rules.composition)}",
            f"Effects: {', '.join(EFFECT_RULES.get(e, e) for e in rules.effects) or 'none'}",
            f"Effort: {self.effort} · {self.planning_stages} stage(s)",
            f"Canvas bounds: normalized 0–1 + {int(safe * 100)}% safe area",
        ]
        return lines


class StylePresetStore:
    '''CRUD for style presets, stored inside :class:`AppSettings`.'''

    def __init__(self, settings=None, builtin_presets: Optional[List[MotionRules]] = None):
        self.settings = settings
        self._overrides: Dict[str, MotionRules] = {}     # created/edited by the user
        self._deleted: set = set()
        self.builtin = builtin_presets or []
        self.reload(settings)

    # ------------------------------------------------------------------
    def reload(self, settings) -> None:
        self.settings = settings
        self._deleted = set()
        self._overrides = {}
        for item in getattr(settings, "style_presets", None) or []:
            rules = MotionRules.from_dict(item)
            if rules is None:
                continue
            base = next((b for b in self.builtin if b.uid == rules.uid), None)
            if base is not None and not rules.modified:
                continue
            self._overrides[rules.uid] = rules
        for uid in getattr(settings, "style_presets_deleted", None) or []:
            self._deleted.add(str(uid))

    def sync_to_settings(self) -> None:
        if self.settings is None:
            return
        self.settings.style_presets = [r.to_dict() for r in self._overrides.values()]
        self.settings.style_presets_deleted = sorted(self._deleted)

    # ------------------------------------------------------------------
    def all(self) -> List[MotionRules]:
        items: List[MotionRules] = []
        for preset in self.builtin:
            if preset.uid in self._deleted:
                continue
            items.append(self._overrides.get(preset.uid, preset))
        for rules in self._overrides.values():
            if not any(r.uid == rules.uid for r in self.builtin) and rules.uid not in self._deleted:
                items.append(rules)
        return items

    def get(self, uid: str) -> Optional[MotionRules]:
        return next((r for r in self.all() if r.uid == uid), None)

    def default_uid(self) -> str:
        return str(getattr(self.settings, "style_preset_default", "") or "")

    def default(self) -> Optional[MotionRules]:
        return self.get(self.default_uid())

    def active(self) -> Optional[MotionRules]:
        '''The preset applied to the next generation ("" = none).'''
        uid = str(getattr(self.settings, "active_style_preset", "") or "")
        return self.get(uid) if uid else None

    def set_active(self, uid: str) -> None:
        if self.settings is None:
            return
        if uid and self.get(uid) is None:
            raise RuleError("That style preset no longer exists.")
        self.settings.active_style_preset = uid

    def set_default(self, uid: str) -> None:
        if uid and self.get(uid) is None:
            raise RuleError("That style preset no longer exists.")
        self.settings.style_preset_default = uid
        self.settings.active_style_preset = uid
        self.sync_to_settings()

    # ------------------------------------------------------------------
    def save(self, rules: MotionRules, replace: bool = True) -> MotionRules:
        rules.validate()
        rules.modified = True
        self._overrides[rules.uid] = rules
        self._deleted.discard(rules.uid)
        self.sync_to_settings()
        return rules

    def duplicate(self, uid: str, new_name: str) -> MotionRules:
        source = self.get(uid)
        if source is None:
            raise RuleError("Preset not found.")
        import uuid
        copy = MotionRules.from_dict(source.to_dict()) or MotionRules()
        copy.uid = uuid.uuid4().hex[:12]
        copy.name = new_name.strip() or f"{source.name} copy"
        copy.palette = ColorPalette.from_dict(source.palette.to_dict())
        copy.references = [dict(r) for r in source.references]
        copy.style = StyleProfile.from_dict(source.style.to_dict())
        return self.save(copy)

    def delete(self, uid: str) -> None:
        self._deleted.add(uid)
        self._overrides.pop(uid, None)
        if self.settings is not None:
            if self.settings.style_preset_default == uid:
                self.settings.style_preset_default = ""
            if self.settings.active_style_preset == uid:
                self.settings.active_style_preset = ""
        self.sync_to_settings()


# ---------------------------------------------------------------------------
# Rule engine
# ---------------------------------------------------------------------------
class RuleEngine:
    '''Builds the structured specification and enforces it on generated output.'''

    def __init__(self, presets: Optional[StylePresetStore] = None):
        self.presets = presets

    # ------------------------------------------------------------------ build
    def build_spec(self, rules: Optional[MotionRules], effort: str, user_prompt: str) -> GenerationSpec:
        effort_cfg = effort_profile(effort)
        rules = rules or MotionRules(name="Default Style", theme="custom",
                                     custom_theme="clean modern motion graphics")
        rules.validate()
        payload = self._json_spec(rules, effort_cfg, user_prompt)
        return GenerationSpec(
            rules=rules, effort=effort_cfg.label, spec_detail=effort_cfg.spec_detail,
            max_output_tokens=effort_cfg.max_output_tokens,
            scene_limit_hint=effort_cfg.scene_limit_hint,
            planning_stages=effort_cfg.planning_stages,
            prompt=self._prompt_text(rules, effort_cfg, payload),
            json_spec=payload,
        )

    def _json_spec(self, rules: MotionRules, effort_cfg, user_prompt: str) -> Dict:
        style = rules.style
        from core.ai.canvas_containment import canvas_spec
        from core.ai.engine_spec import normalize_engine
        bounds = canvas_spec(rules.width, rules.height)
        engine = normalize_engine(getattr(rules, "engine", "legacy"), default="legacy")
        return {
            "rules_version": 1,
            "engine": {"id": engine},
            "canvas": {"width": rules.width, "height": rules.height,
                       "aspect_ratio": rules.ratio_label, "locked": True},
            "design_space": bounds,
            "theme": {"id": rules.theme, "name": rules.theme_label()},
            "palette": {"roles": dict(rules.palette.colors), "locked": bool(rules.palette.locked),
                        "variation": round(float(rules.palette.variation), 2)},
            "animation": {"rule": rules.animation, "label": ANIMATION_RULES.get(rules.animation, "")},
            "typography": {"rule": rules.typography, "label": TYPOGRAPHY_RULES.get(rules.typography, "")},
            "composition": {"rule": rules.composition, "label": COMPOSITION_RULES.get(rules.composition, "")},
            "effects": list(rules.effects),
            "style_profile": {
                "visual_identity": style.visual_identity,
                "design_language": list(style.design_language),
                "background_style": style.background_style,
                "lighting": style.lighting,
                "glow_blur": style.glow_blur,
                "depth": style.depth,
                "shapes": style.shapes,
                "ui_design": style.ui_design,
                "typography": dict(style.typography),
                "animation": dict(style.animation),
                "composition": dict(style.composition),
                "effects": list(style.effects),
                "scene_structure": dict(style.scene_structure),
                "transitions": style.transitions,
                "pacing": style.pacing,
            },
            "effort": {"level": effort_cfg.label, "max_output_tokens": effort_cfg.max_output_tokens,
                       "scene_limit_hint": effort_cfg.scene_limit_hint,
                       "planning_stages": effort_cfg.planning_stages,
                       "detail": effort_cfg.spec_detail},
            "user_brief": user_prompt.strip(),
            "hard_constraints": [
                "canvas.width and canvas.height must be used exactly as given",
                "motionforge.json width/height must equal canvas.width/height",
                "use only the palette roles for colours; do not copy reference video colours",
                "one coherent visual identity across every scene",
                "no unrelated visual styles, third-party logos or extra scene changes",
                "design space is normalized 0..1 of the OUTPUT canvas (see design_space); never use "
                "website-viewport pixels such as 1440x900 for layout",
                "every essential element must fit inside design_space.safe_area for the whole timeline",
                "cards/panels: width 0.4..0.9 of canvas, never exceeding the safe area",
                "never design larger than the canvas and rely on cropping",
            ],
        }

    def _prompt_text(self, rules: MotionRules, effort_cfg, payload: Dict) -> str:
        style = rules.style
        bullets = []
        if style.visual_identity:
            bullets.append(f"- Visual identity to reproduce: {style.visual_identity}")
        if style.design_language:
            bullets.append(f"- Design language: {', '.join(style.design_language)}")
        for label, value in (("Background", style.background_style), ("Lighting", style.lighting),
                             ("Glow / blur", style.glow_blur), ("Depth", style.depth),
                             ("Shapes", style.shapes), ("UI design", style.ui_design),
                             ("Transitions", style.transitions), ("Pacing", style.pacing)):
            if value:
                bullets.append(f"- {label}: {value}")
        for group, values in (("Typography behaviour", style.typography),
                              ("Animation behaviour", style.animation),
                              ("Composition", style.composition),
                              ("Scene structure", style.scene_structure)):
            for key, value in (values or {}).items():
                if value:
                    bullets.append(f"- {group} — {key}: {value}")
        if style.effects:
            bullets.append(f"- Effects: {', '.join(style.effects)}")
        detail_note = {
            "concise": "Keep the plan compact: one primary idea per scene.",
            "standard": "Plan each scene with a clear entrance, focus and exit.",
            "detailed": "Plan scene-by-scene timing, easing and transitions explicitly.",
            "exhaustive": "Plan every scene in depth: composition, motion sequencing, "
                          "typography timing and transitions.",
        }[effort_cfg.spec_detail]
        return (
            "MOTION GRAPHICS RULES (mandatory)\n"
            f"Canvas: {rules.width}×{rules.height} ({rules.ratio_label}) — locked, never change it.\n"
            f"Theme: {rules.theme_label()}\n"
            "Palette (use these exact colours; the reference's own colours must NOT be reused):\n"
            + "\n".join(f"  - {role}: {rules.palette.colors[role]}" for role in PALETTE_ROLES) + "\n"
            f"Animation rule: {ANIMATION_RULES.get(rules.animation, rules.animation)}\n"
            f"Typography rule: {TYPOGRAPHY_RULES.get(rules.typography, rules.typography)}\n"
            f"Composition rule: {COMPOSITION_RULES.get(rules.composition, rules.composition)}\n"
            f"Effects allowed: {', '.join(EFFECT_RULES.get(e, e) for e in rules.effects) or 'none'}\n"
            "Reference style to copy (design + motion only, not colour):\n"
            + ("\n".join(bullets) if bullets else "  - none analysed; use the rules above only.") + "\n"
            f"Effort: {effort_cfg.label} — {detail_note}\n"
            "CANVAS CONTAINMENT (mandatory, checked after generation):\n"
            f"- The design area is exactly {rules.width}×{rules.height}. Use normalized 0..1 coordinates of\n"
            "  THIS canvas for every element; never use website-viewport pixels (e.g. 1440×900).\n"
            "- Essential elements (headings, cards, panels, logos, CTA, main icons) must be fully inside\n"
            "  the 5% safe area: x 0.05..0.95, y 0.05..0.95, at every frame of the animation.\n"
            "- Cards/panels: width 0.4..0.9 of the canvas, stacking room preserved, never wider than the\n"
            "  safe area. On 9:16 stack wide cards vertically instead of placing them beside text.\n"
            "- Do not design a larger layout and rely on cropped edges.\n"
            "Return the structured specification with the project files; every scene must obey the "
            "canvas, palette and animation rules above."
        )

    # -------------------------------------------------------------- enforcement
    def enforce_canvas(self, spec: GenerationSpec, project) -> bool:
        '''Force the locked canvas on the generated project.  Returns True if changed.

        The model is never trusted with the aspect ratio: dimensions and the
        per-scene layout hints are corrected here, before anything is written.
        '''
        canvas = spec.json_spec["canvas"]
        changed = False
        if project.width != canvas["width"] or project.height != canvas["height"]:
            project.width, project.height = canvas["width"], canvas["height"]
            changed = True
        for scene in project.scenes:
            if isinstance(scene, dict) and ("width" in scene or "height" in scene):
                scene["width"], scene["height"] = canvas["width"], canvas["height"]
                changed = True
        return changed

    def validate(self, spec: GenerationSpec, project) -> List[str]:
        '''Rule compliance problems (empty list = compliant).'''
        problems: List[str] = []
        canvas = spec.json_spec["canvas"]
        if (project.width, project.height) != (canvas["width"], canvas["height"]):
            problems.append(
                f"canvas is {project.width}×{project.height} instead of {canvas['width']}×{canvas['height']}")
        if not project.files:
            problems.append("no project files were returned")
            return problems
        html = "\n".join(text for name, text in project.files.items()
                         if name.lower().endswith((".html", ".htm", ".js", ".css")))
        lowered = html.lower()
        # Canvas in the runtime API -------------------------------------------------
        for needle in (f"width:{canvas['width']}", f"width: {canvas['width']}",
                       f"\"width\":{canvas['width']}", f"width={canvas['width']}"):
            if needle in lowered:
                break
        else:
            problems.append(f"window.MotionForge width does not declare {canvas['width']}")
        for needle in (f"height:{canvas['height']}", f"height: {canvas['height']}",
                       f"\"height\":{canvas['height']}", f"height={canvas['height']}"):
            if needle in lowered:
                break
        else:
            problems.append(f"window.MotionForge height does not declare {canvas['height']}")
        # Palette presence (only the required roles, skip pure b/w)
        missing = [role for role in ("primary", "background", "text")
                   if spec.rules.palette.colors[role].lower() not in lowered]
        if missing:
            problems.append("palette colours not used: " + ", ".join(missing))
        # Foreign style fingerprints ------------------------------------------------
        theme = spec.rules.theme
        for word, identity in STYLE_WORDS.items():
            if identity == theme:
                continue
            if word in lowered and (spec.rules.style.visual_identity or "").lower().find(identity) < 0:
                problems.append(f"unrelated visual identity mentioned ('{word}')")
                break
        # Viewport-based layout: a design sized for a desktop page rather than the canvas.
        for needle in VIEWPORT_PIXELS:
            if needle in lowered:
                problems.append(
                    f"layout uses website-viewport dimensions ({needle}); the output canvas "
                    f"{canvas['width']}×{canvas['height']} is the only design space")
                break
        return problems

    def apply_palette_css(self, spec: GenerationSpec, project) -> bool:
        '''Inject the palette as CSS custom properties so styling uses the user's colours.

        This guarantees the palette reaches the rendered output even when the
        model only used the colours in its prose.
        '''
        entry = next((name for name in project.files if name.lower().endswith((".html", ".htm"))), None)
        if not entry:
            return False
        html = project.files[entry]
        colours = spec.rules.palette.colors
        css = ("\n/* MotionForge rule engine: locked palette (reference colours are not reused) */\n"
               ":root{")
        css += "".join(f"--mf-{role}:{colours[role]};" for role in PALETTE_ROLES)
        css += ("--mf-aspect:" + str(round(spec.rules.width / spec.rules.height, 5)) + ";"
                "}\n")
        if "--mf-primary" in html:
            return False
        marker = "</head>" if "</head>" in html.lower() else None
        if marker:
            index = html.lower().index(marker)
            html = html[:index] + f"<style>{css}</style>\n" + html[index:]
        else:
            html = f"<style>{css}</style>\n" + html
        project.files[entry] = html
        return True

    def summary(self, spec: GenerationSpec) -> str:
        return "\n".join(spec.summary_lines())
