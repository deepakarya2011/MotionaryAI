'''Reference style analysis with a vision-capable AI provider.

Takes the locally measured facts (``reference_analysis``) plus a controlled
sample of extracted frames and asks the configured model for the *design and
motion* language only.  Colours are explicitly excluded from the request and
from the result: the user owns the palette (requirement 14).

Limitations are reported, never hidden:

* If the provider cannot analyse images, :class:`AnalysisUnsupported` is raised
  with the reason and the supported alternatives (measured facts still work).
* If the model returns unusable text, :class:`AnalysisFailed` says so.
'''
from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

from core.ai.base_provider import AIProviderError
from core.ai.motion_rules import StyleProfile

MAX_FRAMES_PER_VIDEO = 4          # sent to the vision model (fewer than measured)
MAX_TOTAL_IMAGES = 8              # hard cap across all references
MAX_IMAGE_CHARS = 2_400_000       # base64 budget (~1.8 MB of PNG)


class AnalysisUnsupported(RuntimeError):
    '''The configured provider/model cannot read images.'''


class AnalysisFailed(RuntimeError):
    '''The provider answered, but the answer could not be turned into a style profile.'''


STYLE_SCHEMA = {
    "visual_identity": "short phrase, e.g. 'dark cyber HUD with neon glow'",
    "design_language": ["3-6 short descriptor phrases"],
    "background_style": "what the background is made of",
    "lighting": "light direction/quality and shadow treatment",
    "glow_blur": "glow, bloom or blur treatment (or 'none')",
    "depth": "depth cues: parallax, layers, perspective, flatness",
    "shapes": "shape language: rounded panels, sharp geometric, organic, lines",
    "ui_design": "UI cards / panels / HUD elements and their styling",
    "typography": {"heading": "", "body": "", "weight": "", "hierarchy": "",
                   "alignment": "", "placement": "", "animation": ""},
    "animation": {"entrance": "", "exit": "", "movement": "", "scale_rotation": "",
                  "opacity": "", "easing": "", "speed": ""},
    "composition": {"subject_placement": "", "text_placement": "", "hierarchy": "",
                    "spacing": "", "cards": "", "balance": ""},
    "effects": ["glow", "particles", "..."],
    "scene_structure": {"transitions": "", "repeated_elements": "", "intro_outro": "",
                        "reveal_pattern": ""},
    "transitions": "transition style between scenes",
    "pacing": "slow / medium / fast, with why",
}

SYSTEM_PROMPT = (
    "You are a motion-graphics art director. You analyse frames sampled from a reference video and "
    "describe the DESIGN LANGUAGE and MOTION BEHAVIOUR that another animator must reproduce. "
    "Rules:\n"
    "1. Ignore colours completely. Do NOT name or describe any colour, hue, tint or colour grading. "
    "The final palette is chosen separately by the user.\n"
    "2. Describe what is visible in the frames and what the frame-to-frame changes imply. If the "
    "samples cannot prove something (e.g. a precise easing curve), say 'not determinable' rather "
    "than inventing it.\n"
    "3. Keep every value short (max 12 words). No prose outside the JSON.\n"
    "Return ONLY a JSON object matching this schema:\n" + json.dumps(STYLE_SCHEMA)
)


@dataclass
class VisionResult:
    profile: StyleProfile
    provider: str
    model: str
    frames_sent: int


def _encode_frame(path: Path) -> Optional[str]:
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if len(data) > MAX_IMAGE_CHARS:
        return None
    return base64.b64encode(data).decode("ascii")


def pick_frames(samples: List[str], limit: int = MAX_FRAMES_PER_VIDEO) -> List[Path]:
    '''Evenly reduce the measured samples to the few that are sent to the model.'''
    paths = [Path(p) for p in samples if p and Path(p).is_file()]
    if len(paths) <= limit:
        return paths
    step = len(paths) / limit
    return [paths[min(len(paths) - 1, int(round(i * step)))] for i in range(limit)]


def _user_text(facts: List[Dict]) -> str:
    lines = ["Analyse these reference videos (frames follow each block).", ""]
    for index, fact in enumerate(facts, 1):
        lines.append(f"Reference {index}: {fact.get('width')}×{fact.get('height')} "
                     f"({fact.get('aspect_ratio')}), {fact.get('duration', 0):.1f}s, "
                     f"{fact.get('frame_count_sampled', 0)} frames measured.")
        lines.append(f"  measured luminance {fact.get('luminance')}, contrast {fact.get('contrast')}, "
                     f"saturation {fact.get('saturation')}, edge density {fact.get('edge_density')}")
        lines.append(f"  measured content bands top/middle/bottom: {fact.get('text_band')}")
        lines.append(f"  measured frame-to-frame motion: {fact.get('motion')}")
        if fact.get("warnings"):
            lines.append("  notes: " + "; ".join(fact["warnings"]))
    lines.append("")
    lines.append("Describe design language, typography, animation, composition, effects, transitions "
                 "and pacing. No colours. Reply with the JSON object only.")
    return "\n".join(lines)


def _extract_json(text: str) -> Optional[Dict]:
    text = (text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I).strip()
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else None
    except json.JSONDecodeError:
        pass
    start, end = text.find("{"), text.rfind("}")
    if 0 <= start < end:
        try:
            data = json.loads(text[start:end + 1])
            return data if isinstance(data, dict) else None
        except json.JSONDecodeError:
            return None
    return None


def analyse_references(provider, facts: List[Dict], frame_groups: List[List[Path]]) -> VisionResult:
    '''Ask a vision-capable provider for the style profile of the sampled references.

    ``provider`` is any provider exposing ``generate(system, user, ...,
    images=..., max_output_tokens=...)``.
    '''
    if not getattr(provider, "supports_images", False):
        raise AnalysisUnsupported(
            f"{getattr(provider, 'name', 'The selected provider')} cannot analyse images. "
            "Choose a vision-capable model (for example a Gemini model, or a custom "
            "OpenAI-compatible provider whose model accepts image input), or use the measured "
            "facts only.")
    images: List[Path] = []
    for group in frame_groups:
        for path in pick_frames([str(p) for p in group]):
            if len(images) >= MAX_TOTAL_IMAGES:
                break
            images.append(path)
    if not images:
        raise AnalysisFailed("No reference frames were available to send to the model.")
    payload = [{"path": str(p), "base64": _encode_frame(p)} for p in images]
    payload = [item for item in payload if item["base64"]]
    if not payload:
        raise AnalysisFailed("The extracted frames could not be encoded for the model.")
    try:
        raw = provider.generate(SYSTEM_PROMPT, _user_text(facts), images=payload,
                                max_output_tokens=4096)
    except AIProviderError as exc:
        raise AnalysisFailed(f"Vision analysis failed: {exc}") from exc
    data = _extract_json(raw)
    if data is None:
        raise AnalysisFailed("The model reply was not valid JSON, so no style profile was created.")
    profile = profile_from_json(data)
    return VisionResult(profile=profile, provider=getattr(provider, "name", ""),
                        model=getattr(provider, "model", ""), frames_sent=len(payload))


def _clean(value) -> str:
    text = str(value or "").strip()
    # Requirement 14: never carry a colour statement into the style profile.
    text = re.sub(r"\b(#[0-9a-fA-F]{3,8})\b", "", text)
    for word in ("red", "blue", "green", "yellow", "purple", "pink", "orange", "teal",
                 "cyan", "magenta", "black", "white", "grey", "gray", "gold", "silver",
                 "colorway", "colour palette", "color palette", "colour", "color"):
        text = re.sub(rf"\b{re.escape(word)}\b", "", text, flags=re.I)
    return re.sub(r"\s{2,}", " ", text).strip(" ,.;-")


def profile_from_json(data: Dict) -> StyleProfile:
    def fields(key: str) -> Dict[str, str]:
        value = data.get(key)
        return {str(k): _clean(v) for k, v in value.items() if isinstance(v, (str, int, float))} \
            if isinstance(value, dict) else {}

    language = data.get("design_language")
    effects = data.get("effects")
    profile = StyleProfile(
        visual_identity=_clean(data.get("visual_identity")),
        design_language=[_clean(item) for item in language if _clean(item)] if isinstance(language, list) else [],
        background_style=_clean(data.get("background_style")),
        lighting=_clean(data.get("lighting")),
        glow_blur=_clean(data.get("glow_blur")),
        depth=_clean(data.get("depth")),
        shapes=_clean(data.get("shapes")),
        ui_design=_clean(data.get("ui_design")),
        typography=fields("typography"),
        animation=fields("animation"),
        composition=fields("composition"),
        effects=[_clean(item) for item in effects if _clean(item)] if isinstance(effects, list) else [],
        scene_structure=fields("scene_structure"),
        transitions=_clean(data.get("transitions")),
        pacing=_clean(data.get("pacing")),
        confidence={"vision": 0.65},
    )
    if not (profile.visual_identity or profile.design_language or profile.animation):
        raise AnalysisFailed("The model reply did not describe a design or motion language.")
    return profile


def measured_evidence(facts: List[Dict]) -> List[str]:
    '''Facts the local analysis really measured (shown next to the AI profile).'''
    evidence: List[str] = []
    for fact in facts:
        evidence.append(
            f"{Path(str(fact.get('path', 'reference'))).name}: {fact.get('width')}×{fact.get('height')} "
            f"{fact.get('aspect_ratio')}, {float(fact.get('duration') or 0):.1f}s, "
            f"{fact.get('frame_count_sampled')} frames — luminance {fact.get('luminance')}, "
            f"contrast {fact.get('contrast')}, motion {round(float((fact.get('motion') or {}).get('amount') or 0) * 100)}%")
    return evidence
