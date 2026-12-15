"""Voiceover to Motion pipeline: timeline → editable plan → prompt → document.

This module is pure Python (no Qt, no browser) so the worker, the tests and the
CLI can use it.  It reuses the existing building blocks instead of duplicating
them:

* :mod:`core.auto_motion` - scene windows, the provider batching, scene
  validation and the deterministic fallback scene;
* :mod:`core.auto_captions` - caption lines built from real speech timestamps;
* :mod:`core.scene_objects` - the editable scene document vocabulary;
* :mod:`core.face_tracking` - face-safe placement;
* :mod:`core.video_understanding` - structured observations of the footage.

Stages implemented here:

* :func:`plan_windows`             - Stage 4 input: timeline slots that tile the
  complete media duration, cut on narration sentence boundaries and aligned with
  the video's scene changes.
* :func:`parse_plan_reply` / :func:`build_plan` - the editable scene plan (JSON)
  and its validation; every plan entry carries its caption, design, placement,
  face-safe region, background usage, motion-only behaviour, transition and asset
  references.
* :func:`apply_plan_edits`         - user edits of the plan (before generation).
* :func:`build_professional_prompt` - Stage 5: the automatic, specialised prompt.
* :func:`assemble_motion_document` - Stage 6 input: the editable scene document
  with captions, face-safe placement and the chosen background.
"""
from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

from core.auto_captions import CaptionSegment, caption_objects
from core.auto_motion import (
    DEFAULT_PALETTE,
    PlannedScene,
    SceneWindow,
    _extract_json,
    _retile,
    fallback_scene,
    plan_scene_windows,
)
from core.face_tracking import (
    FaceTrackSet,
    Placement,
    covers_face,
    protected_rects,
    resolve_placement,
    safe_band,
)
from core.scene_objects import MAX_OBJECTS, MAX_SCENES, normalize_colour
from core.video_understanding import VideoUnderstanding, observations_for_window
from core.voiceover_options import (
    COMPOSITION_OVERLAY,
    CaptionPreset,
    GenerationOptions,
    caption_placement,
    caption_preset,
    composition_plan,
)

GRAPHIC_TYPES = ("text", "shape", "graphic", "group", "mixed")
ANIMATION_STYLES = ("fade", "slide-up", "slide-left", "pop", "scale", "reveal", "type-on", "tracking")
TRANSITIONS = ("cut", "fade", "whip", "slide", "zoom", "dissolve", "none", "fade-through-accent")


# ---------------------------------------------------------------------------
# Stage 4 input: timeline slots
# ---------------------------------------------------------------------------
def _snap(value: float, cuts: Sequence[float], tolerance: float = 0.6) -> float:
    for cut in cuts:
        if abs(cut - value) <= tolerance:
            return float(cut)
    return value


def plan_windows(segments: Sequence[Dict], duration: float,
                 silence_regions: Optional[Sequence[Sequence[float]]] = None,
                 captions: Sequence[CaptionSegment] = (),
                 scene_changes: Sequence[float] = ()) -> List[SceneWindow]:
    """Scene windows covering ``[0, duration]`` with no gap and no overlap.

    Boundaries follow narration sentence starts (the existing planner); a video
    scene change close to a boundary moves it onto the cut so the picture matches
    the graphic.  The first window always starts at 0 and the last ends exactly at
    the media duration, so long media is covered completely (no 15 s limit).
    """
    windows = plan_scene_windows(segments, duration, silence_regions, captions)
    cuts = sorted({round(float(c), 3) for c in scene_changes or []
                   if 0.4 < float(c) < float(duration) - 0.4})
    if cuts and windows:
        for window in windows[1:]:
            window.start = round(_snap(window.start, cuts), 4)
        windows = _retile(windows, duration)
        # Snap the realigned boundaries onto the cut (the card is the picture).
        for window in windows[1:]:
            window.start = round(min(window.end - 0.2, _snap(window.start, cuts)), 4)
        windows = _retile(windows, duration)
    _cap_scene_length(windows, duration)
    return windows


def _cap_scene_length(windows: List[SceneWindow], duration: float) -> None:
    """Split absurdly long slots so one graphic never sits still for minutes."""
    max_length = 30.0
    out: List[SceneWindow] = []
    for window in windows:
        length = window.end - window.start
        if length <= max_length:
            out.append(window)
            continue
        parts = max(2, int(length // max_length) + 1)
        step = length / parts
        for index in range(parts):
            start = window.start + step * index
            end = duration if index == parts - 1 else window.start + step * (index + 1)
            out.append(SceneWindow(len(out), round(start, 4), round(end, 4), window.text,
                                   window.language, window.pause))
    for index, window in enumerate(out):
        window.index = index
    if out:
        out[0].start = 0.0
        out[-1].end = round(float(duration), 4)
    windows[:] = out


def windows_dict(windows: Sequence[SceneWindow]) -> List[Dict]:
    return [w.to_dict() for w in windows]


# ---------------------------------------------------------------------------
# Stage 4: the editable plan
# ---------------------------------------------------------------------------
def plan_system_prompt() -> str:
    return (
        "You are MotionForge's motion-graphics director. You receive a narration transcript with "
        "timestamps, structured observations of the uploaded video, and one timeline window per "
        "scene. You do NOT write code. Return ONE JSON object: "
        '{"summary":"...","scenes":[{"id":"scene_1","name":"...","start":0.0,"end":5.0,'
        '"narration":"the spoken sentence","concept":"the visual idea","graphic_type":"text|shape|'
        'graphic|group|mixed","animation_style":"fade|slide-up|slide-left|pop|scale|reveal|type-on|'
        'tracking","caption":{"enabled":true,"text":"spoken words","design":"preset name","start":0.0,'
        '"end":5.0},"placement":{"x":0.06,"y":0.1,"w":0.4,"h":0.2,"anchor":"top-left|top-right|left|'
        'right|bottom-left|bottom-right|center"},"face_safe":"the area to keep free of faces",'
        '"video_background":"use|none","motion_only":"the graphic must stand alone",'
        '"transition":"cut|fade|whip|slide|zoom|dissolve|none","assets":["project-relative paths"]}]}. '
        "Rules: one scene per window, in order, with the window's exact start and end; the scenes "
        "must tile the complete media duration. Never invent narration that was not spoken and never "
        "translate or transliterate it. Every scene idea must come from what is said in that window. "
        "Choose graphic_type and animation_style that fit the meaning, not random decoration. When a "
        "person's face is visible, choose a placement away from it."
    )


def build_plan_prompt(windows: Sequence[SceneWindow], duration: float, language: str,
                      captions_enabled: bool, understanding: Optional[VideoUnderstanding] = None,
                      options: Optional[GenerationOptions] = None,
                      caption_design: str = "", asset_block: str = "",
                      composition: str = COMPOSITION_OVERLAY,
                      semantic_segments: Optional[Sequence[Dict]] = None) -> str:
    options = options or GenerationOptions()
    composition_text = (
        "original video as Layer 1 background with transparent motion graphics and captions above"
        if composition == COMPOSITION_OVERLAY
        else "motion graphics only (no original video)"
    )
    captions_text = "ON (Roman-script Hinglish)" if captions_enabled else "OFF"
    if captions_enabled and caption_design:
        captions_text += f" (design: {caption_design})"
    lines = [
        "VOICEOVER TO MOTION - SCENE PLAN.",
        f"Media duration: {duration:.2f}s. Spoken language: {language}. Keep every on-screen word "
        "in Roman-script Hinglish for captions; use the English semantic meaning for visual planning.",
        f"Composition: {composition_text}",
        f"Captions: {captions_text} — never duplicate captions inside the graphics layer.",
        f"Face protection: {'ON' if options.face_protection else 'OFF'}.",
        "Design rules: clean tech-documentary vector graphics, hierarchy, distinct conceptual visuals per segment "
        "(AI agent/pipeline diagram, API flow, numbered process, code/release badge, or strong kinetic typography — numbers "
        "and charts ONLY when actually spoken). Avoid random decorative circles/particles or emojis. On portrait 9:16 frames "
        "avoid covering top title banners (`y < 0.22`), detected faces, or bottom captions (`y > 0.76`).",
        "",
    ]
    if understanding is not None and understanding.observations:
        lines.append("VIDEO OBSERVATIONS (structured, from real frames):")
        lines.append(json.dumps(understanding.to_dict(), ensure_ascii=False)[:6000])
        lines.append("")
    sem_rows = list(semantic_segments or [])
    lines.append("PLAN ONE SCENE FOR EACH WINDOW BELOW (same order, same start/end):")
    for window in windows:
        lines.append(f"WINDOW {window.index + 1}: {window.start:.3f}s - {window.end:.3f}s")
        lines.append(f'  narration: "{window.text}"' if window.text else
                     "  narration: (pause - keep the current visual)")
        matching_sem = [
            str(s.get("text") or "").strip() for s in sem_rows
            if float(s.get("start") or 0) < window.end - 0.01 and float(s.get("end") or 0) > window.start + 0.01
            and str(s.get("text") or "").strip()
        ]
        if matching_sem:
            lines.append(f'  english_meaning: "{" ".join(matching_sem)}"')
        if understanding is not None:
            for observation in observations_for_window(understanding, window.start, window.end):
                lines.append(f"  video at {observation['time']:.1f}s: subject={observation['subject']}, "
                             f"background={observation['background'][:80]}, "
                             f"movement={observation['movement']}, "
                             f"faces={len(observation['faces'])}")
    lines += [
        "",
        "Return ONLY the JSON object with one scene per window.",
    ]
    if asset_block:
        lines += ["", asset_block.strip()]
    try:
        from core.hyperframes.registry import search_motion_registry  # noqa: PLC0415

        hints = search_motion_registry(
            " ".join(w.text for w in windows[:6]),
            has_assets=bool(asset_block and options.use_uploaded_assets),
            limit=6,
        )
        if hints:
            lines.append("")
            lines.append("MOTION REGISTRY MATCHES (for visual diversity):")
            for item in hints:
                lines.append(f"  - {item['id']} [{item['category']}]: {item['name']} — {item['description'][:110]}")
    except Exception:  # noqa: BLE001
        pass
    return "\n".join(lines)


def _str(value, limit: int = 400) -> str:
    if isinstance(value, (list, tuple)):
        return ", ".join(str(v)[:80] for v in value[:8])[:limit]
    return str(value or "").strip()[:limit]


def _pick(value, allowed: Sequence[str], default: str) -> str:
    text = str(value or "").strip().lower().replace("_", "-")
    return text if text in allowed else default


def _time(value, default: float = 0.0) -> float:
    try:
        return round(float(value), 3)
    except (TypeError, ValueError):
        return round(default, 3)


@dataclass
class PlanEntry:
    """One editable scene-plan row."""

    index: int
    scene_id: str
    name: str
    start: float
    end: float
    narration: str
    concept: str = ""
    graphic_type: str = "text"
    animation_style: str = "slide-up"
    caption_text: str = ""
    caption_enabled: bool = True
    caption_design: str = ""
    caption_start: float = 0.0
    caption_end: float = 0.0
    placement: Dict[str, float] = field(default_factory=dict)
    face_safe: str = ""
    video_background: str = "use"
    motion_only: str = ""
    transition: str = "fade"
    assets: List[str] = field(default_factory=list)
    generated: bool = True

    @property
    def duration(self) -> float:
        return max(0.05, self.end - self.start)

    def to_dict(self) -> Dict:
        return {
            "id": self.scene_id, "name": self.name, "start": self.start, "end": self.end,
            "narration": self.narration, "concept": self.concept,
            "graphic_type": self.graphic_type, "animation_style": self.animation_style,
            "caption": {"enabled": self.caption_enabled, "text": self.caption_text,
                        "design": self.caption_design, "start": self.caption_start,
                        "end": self.caption_end},
            "placement": dict(self.placement), "face_safe": self.face_safe,
            "video_background": self.video_background, "motion_only": self.motion_only,
            "transition": self.transition, "assets": list(self.assets),
            "generated": self.generated,
        }

    @classmethod
    def from_dict(cls, data: Dict, index: int = 0) -> Optional["PlanEntry"]:
        if not isinstance(data, dict):
            return None
        caption = data.get("caption") if isinstance(data.get("caption"), dict) else {}
        placement = data.get("placement") if isinstance(data.get("placement"), dict) else {}
        entry = cls(
            index=index,
            scene_id=_str(data.get("id") or f"scene_{index + 1}", 60),
            name=_str(data.get("name") or f"Scene {index + 1}", 80),
            start=_time(data.get("start")),
            end=_time(data.get("end"), _time(data.get("start")) + 1.0),
            narration=_str(data.get("narration"), 4000),
            concept=_str(data.get("concept"), 600),
            graphic_type=_pick(data.get("graphic_type"), GRAPHIC_TYPES, "text"),
            animation_style=_pick(data.get("animation_style"), ANIMATION_STYLES, "slide-up"),
            caption_text=_str(caption.get("text"), 500),
            caption_enabled=bool(caption.get("enabled", True)),
            caption_design=_str(caption.get("design"), 60),
            caption_start=_time(caption.get("start"), _time(data.get("start"))),
            caption_end=_time(caption.get("end"), _time(data.get("end"))),
            placement={k: _time(placement.get(k), 0.0) for k in ("x", "y", "w", "h")},
            face_safe=_str(data.get("face_safe"), 200),
            video_background=_pick(data.get("video_background"), ("use", "none"), "use"),
            motion_only=_str(data.get("motion_only"), 200),
            transition=_pick(data.get("transition"), TRANSITIONS, "fade"),
            assets=[_str(a, 300) for a in (data.get("assets") or []) if _str(a, 300)][:12],
            generated=bool(data.get("generated", True)),
        )
        return entry

    def clamp(self, duration: float) -> None:
        self.start = max(0.0, min(self.start, max(0.0, duration - 0.05)))
        self.end = max(self.start + 0.05, min(self.end, max(0.05, duration)))
        if not self.placement.get("w"):
            self.placement["w"] = 0.4
        if not self.placement.get("h"):
            self.placement["h"] = 0.2
        self.placement["x"] = max(0.0, min(float(self.placement.get("x") or 0.06), 1.0))
        self.placement["y"] = max(0.0, min(float(self.placement.get("y") or 0.1), 1.0))
        self.placement["w"] = max(0.05, min(float(self.placement["w"]), 1.0 - self.placement["x"]))
        self.placement["h"] = max(0.03, min(float(self.placement["h"]), 1.0 - self.placement["y"]))
        self.caption_start = max(self.start, min(self.caption_start or self.start, self.end))
        self.caption_end = max(self.caption_start, min(self.caption_end or self.end, self.end))


# ---------------------------------------------------------------------------
# Caption segments for a plan
# ---------------------------------------------------------------------------
def captions_from_segments(segments: Sequence[Dict], duration: float,
                           language: str = "und",
                           words: Optional[Sequence[Dict]] = None) -> List[CaptionSegment]:
    """Convert transcript segments (and optional word timestamps) into caption lines."""
    segments = [s for s in segments or [] if isinstance(s, dict) and _str(s.get("text"))]
    if not segments:
        return []
    # If Whisper's word list is still Devanagari while the segments have been
    # converted to clean Roman Hinglish, build caption lines from the cleaned
    # segments so raw phonetic Devanagari words do not override Hinglish captions.
    segs_have_deva = any(has_devanagari(s.get("text", "")) for s in segments)
    words_have_deva = any(has_devanagari(w.get("text", "")) for w in (words or []) if isinstance(w, dict))
    effective_words = [] if (words_have_deva and not segs_have_deva) else list(words or [])
    # The caption builder already implements word → sentence → speech-region
    # priority and never spreads lines evenly; reuse it with corrected segments.
    from core.auto_captions import build_captions

    return build_captions({"duration": duration, "language": language,
                           "segments": segments, "words": effective_words, "transcript": ""},
                          enabled=True)


def captions_for_window(captions: Sequence[CaptionSegment], start: float, end: float) -> List[CaptionSegment]:
    return [c for c in captions if c.start < end - 0.01 and c.end > start + 0.01]


_DEVANAGARI_RE = re.compile(r"[\u0900-\u097f]")

_DEVA_CONSONANTS = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "n",
    "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "n",
    "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n",
    "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
    "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m",
    "य": "y", "र": "r", "ल": "l", "व": "v", "श": "sh",
    "ष": "sh", "स": "s", "ह": "h", "ळ": "l",
    "क़": "q", "ख़": "kh", "ग़": "gh", "ज़": "z",
    "ड़": "r", "ढ़": "rh", "फ़": "f", "य़": "y",
}
_DEVA_VOWELS = {
    "अ": "a", "आ": "aa", "इ": "i", "ई": "ee", "उ": "u", "ऊ": "oo",
    "ऋ": "ri", "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au", "ऑ": "o",
}
_DEVA_MATRAS = {
    "ा": "aa", "ि": "i", "ी": "ee", "ु": "u", "ू": "oo",
    "ृ": "ri", "े": "e", "ै": "ai", "ो": "o", "ौ": "au", "ॉ": "o",
}
_DEVA_DIGITS = str.maketrans("०१२३४५६७८९।", "0123456789.")


def has_devanagari(text: str) -> bool:
    return bool(_DEVANAGARI_RE.search(str(text or "")))


def devanagari_to_roman(text: str) -> str:
    """Phonetic fallback transliteration from Devanagari to Roman-script Hinglish."""
    source = str(text or "").translate(_DEVA_DIGITS)
    if not _DEVANAGARI_RE.search(source):
        return source
    out: List[str] = []
    i = 0
    n = len(source)
    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""
        # Nukta compound consonant
        pair = ch + nxt if nxt == "\u093c" else ""
        if pair and pair in _DEVA_CONSONANTS:
            base = _DEVA_CONSONANTS[pair]
            i += 2
        elif ch in _DEVA_CONSONANTS:
            base = _DEVA_CONSONANTS[ch]
            i += 1
        elif ch in _DEVA_VOWELS:
            out.append(_DEVA_VOWELS[ch])
            i += 1
            continue
        elif ch in ("ं", "ँ"):
            out.append("n")
            i += 1
            continue
        elif ch == "ः":
            out.append("h")
            i += 1
            continue
        elif ch == "\u094d":
            i += 1
            continue
        else:
            out.append(ch)
            i += 1
            continue
        # Handle trailing virama or vowel matra after consonant
        after = source[i] if i < n else ""
        if after == "\u094d":
            out.append(base)
            i += 1
        elif after in _DEVA_MATRAS:
            out.append(base + _DEVA_MATRAS[after])
            i += 1
        else:
            word_end = (i >= n) or not _DEVANAGARI_RE.match(after) or after in ("ं", "ँ", "ः")
            out.append(base if word_end else base + "a")
    return re.sub(r"\s+", " ", "".join(out)).strip()


def _parse_segment_map(raw: str, count: int) -> Dict[int, str]:
    """Parse AI segment rewrites keyed by 1-based or 0-based index/list."""
    if not (raw or "").strip():
        return {}
    try:
        data = _extract_json(raw)
    except Exception:  # noqa: BLE001 - fall back cleanly to deterministic conversion
        return {}
    if not isinstance(data, dict):
        items = data if isinstance(data, list) else []
    else:
        items = data.get("segments") or data.get("captions") or data.get("items") or []
    mapped: Dict[int, str] = {}
    if not isinstance(items, list):
        return {}
    for pos, item in enumerate(items):
        if isinstance(item, dict):
            idx = item.get("id", pos + 1)
            text = _str(item.get("text") or item.get("caption") or item.get("english") or "", 500)
            try:
                num_idx = int(idx)
            except (TypeError, ValueError):
                num_idx = pos + 1
            key = num_idx - 1 if 1 <= num_idx <= count else pos
            if 0 <= key < count and text:
                mapped[key] = text
        elif isinstance(item, str) and item.strip() and pos < count:
            mapped[pos] = _str(item, 500)
    return mapped


def to_hinglish_captions(segments: Sequence[Dict], language: str = "und",
                         ai_fn=None) -> List[Dict]:
    """Produce Roman-script Hinglish captions preserving technical English terms and timing."""
    rows = [dict(s) for s in (segments or []) if isinstance(s, dict) and _str(s.get("text"))]
    if not rows:
        return []
    lang = str(language or "und").lower()
    needs_roman = any(has_devanagari(r.get("text", "")) for r in rows) or lang.startswith("hi")
    rewrites: Dict[int, str] = {}
    if ai_fn is not None and needs_roman:
        payload = [{"id": idx + 1, "start": round(float(r.get("start") or 0), 3),
                    "end": round(float(r.get("end") or 0), 3), "text": r.get("text", "")}
                   for idx, r in enumerate(rows)]
        sys_p = (
            "Convert speech segments into natural Roman-script Hinglish captions. Rules:\n"
            "1. Use Latin/Roman letters ONLY (never Devanagari Hindi).\n"
            "2. Use crisp conversational Indian Hinglish spelling for Hindi words (e.g., 'Bhai', 'yakeen', "
            "'khatarnak', 'dekho', 'aur', 'is tool ko', 'free mein', 'aap log', 'jaldi', 'kar lo', 'mujhe'), "
            "NOT heavy double-vowel academic transliteration ('bhaaee', 'vo vee', 'karano').\n"
            "3. ALWAYS keep standard English spelling for English words ('AI', 'tool', 'output', 'professionally', "
            "'animation', 'generate', 'content creation', 'interface', 'prompt', 'code', 'bugs', 'fix', "
            "'GitHub ID', 'release', 'project', 'add', 'follow', 'comment') — never spell English words phonetically "
            "like 'phree', 'rileej', 'janaret', 'baks', 'aaeedee', 'propheshanalee'.\n"
            "4. Gently repair obvious Whisper phonetic typos from surrounding context without inventing new claims, "
            "and preserve exact segment ids.\n"
            'Return JSON: {"segments":[{"id":1,"text":"..."}]}.'
        )
        for _attempt in range(2):
            try:
                reply = ai_fn(sys_p, json.dumps({"segments": payload}, ensure_ascii=False))
                rewrites = _parse_segment_map(reply, len(rows))
                if rewrites:
                    break
            except Exception:  # noqa: BLE001
                rewrites = {}
    out: List[Dict] = []
    for idx, seg in enumerate(rows):
        original = str(seg.get("original_text") or seg.get("text") or "")
        text = rewrites.get(idx) or str(seg.get("text") or "")
        if has_devanagari(text):
            text = devanagari_to_roman(text)
        row = dict(seg)
        row["id"] = int(seg.get("id") or seg.get("segment_id") or (idx + 1))
        row["original_text"] = original
        row["text"] = text.strip() or devanagari_to_roman(original)
        row["language"] = "hi-Latn" if needs_roman else str(seg.get("language") or language or "und")
        out.append(row)
    return out


def to_english_semantic_transcript(segments: Sequence[Dict], language: str = "und",
                                   ai_fn=None) -> List[Dict]:
    """Produce timestamp-aligned clear English segments purely for graphics planning."""
    rows = [dict(s) for s in (segments or []) if isinstance(s, dict) and _str(s.get("text"))]
    if not rows:
        return []
    lang = str(language or "und").lower()
    rewrites: Dict[int, str] = {}
    if ai_fn is not None and not lang.startswith("en"):
        payload = [{"id": idx + 1, "start": round(float(r.get("start") or 0), 3),
                    "end": round(float(r.get("end") or 0), 3), "text": r.get("text", "")}
                   for idx, r in enumerate(rows)]
        sys_p = (
            "Translate the spoken segments into clear natural English strictly for motion-graphics planning, "
            "fixing obvious speech-to-text phonetic typos from surrounding context. "
            "Keep full technical context, invent zero facts, and preserve exact segment ids. "
            'Return JSON: {"segments":[{"id":1,"text":"..."}]}.'
        )
        for _attempt in range(2):
            try:
                reply = ai_fn(sys_p, json.dumps({"segments": payload}, ensure_ascii=False))
                rewrites = _parse_segment_map(reply, len(rows))
                if rewrites:
                    break
            except Exception:  # noqa: BLE001
                rewrites = {}
    out: List[Dict] = []
    for idx, seg in enumerate(rows):
        original = str(seg.get("original_text") or seg.get("text") or "")
        translated = rewrites.get(idx) or str(seg.get("text") or "")
        if has_devanagari(translated):
            translated = devanagari_to_roman(translated)
        row = dict(seg)
        row["id"] = int(seg.get("id") or seg.get("segment_id") or (idx + 1))
        row["original_text"] = original
        row["text"] = translated.strip() or original
        row["language"] = "en" if (lang.startswith("en") or idx in rewrites) else str(seg.get("language") or language)
        out.append(row)
    return out


def caption_lines(captions: Sequence[CaptionSegment]) -> List[Dict]:
    """Caption rows of the report (no secrets, no media paths)."""
    return [{"text": c.text, "start": round(c.start, 3), "end": round(c.end, 3),
             "language": c.language, "emphasized": list(c.emphasized)} for c in captions]


# ---------------------------------------------------------------------------
# Plan parsing / building / editing
# ---------------------------------------------------------------------------
DEFAULT_PLACEMENT = {"x": 0.06, "y": 0.10, "w": 0.42, "h": 0.22}
SAFE_PLACEMENT = {"x": 0.06, "y": 0.62, "w": 0.40, "h": 0.20}


def parse_plan_reply(raw: str, windows: Sequence[SceneWindow], duration: float,
                     options: Optional[GenerationOptions] = None,
                     preset: Optional[CaptionPreset] = None,
                     captions: Sequence[CaptionSegment] = (),
                     understanding: Optional[VideoUnderstanding] = None) -> List[PlanEntry]:
    """Validate a provider plan reply against the windows it must cover.

    Raises ``SceneDocError``-style ``ValueError`` when the reply cannot be used
    (fewer scenes than windows, no JSON) so the batch is retried instead of being
    silently stretched.  Timing always comes from the windows, never from the
    model, which is what keeps the plan on the media's real duration.
    """
    from core.scene_objects import SceneDocError

    if not (raw or "").strip():
        raise SceneDocError("The planning provider returned an empty response.")
    data = _extract_json(raw)
    scenes_raw = data.get("scenes") if isinstance(data, dict) else None
    if not isinstance(scenes_raw, list) or not scenes_raw:
        raise SceneDocError("The planning provider returned no scenes.")
    if len(scenes_raw) < len(windows):
        raise SceneDocError(
            f"The planning provider returned {len(scenes_raw)} scene(s) for {len(windows)} "
            "timeline window(s); every window needs its own plan entry.")
    options = options or GenerationOptions()
    preset = preset or caption_preset("Minimal Clean")
    plan: List[PlanEntry] = []
    for index, (window, raw_entry) in enumerate(zip(windows, scenes_raw)):
        entry = PlanEntry.from_dict(raw_entry if isinstance(raw_entry, dict) else {}, index)
        if entry is None:
            continue
        entry.start, entry.end = round(window.start, 3), round(window.end, 3)
        entry.index = index
        entry.scene_id = entry.scene_id or f"scene_{index + 1}"
        if not entry.narration:
            entry.narration = window.text
        if not entry.concept:
            entry.concept = (window.text[:140] or "Keep the current composition")
        # Captions come from the real speech of this window, not from the model.
        window_lines = captions_for_window(captions, window.start, window.end)
        entry.caption_enabled = bool(options.generate_captions)
        entry.caption_design = preset.name
        entry.caption_text = " ".join(c.text for c in window_lines)[:500]
        entry.caption_start = round(window_lines[0].start, 3) if window_lines else window.start
        entry.caption_end = round(window_lines[-1].end, 3) if window_lines else window.end
        if not entry.placement or not entry.placement.get("w"):
            entry.placement = dict(SAFE_PLACEMENT if _window_has_faces(
                understanding, window.start, window.end) else DEFAULT_PLACEMENT)
        entry.video_background = "use" if options.original_video_background and not options.motion_only else "none"
        entry.motion_only = ("motion graphics only" if options.motion_only
                             else ("overlay on original video" if options.original_video_background
                                   else "graphics without the original video"))
        entry.clamp(duration)
        plan.append(entry)
    if not plan:
        raise SceneDocError("The planning provider returned no usable plan entries.")
    return plan


def _window_has_faces(understanding: Optional[VideoUnderstanding], start: float, end: float) -> bool:
    if understanding is None:
        return False
    for observation in understanding.observations:
        if observation.faces and start - 0.25 <= observation.time <= end + 0.25:
            return True
    for track in understanding.face_tracks.tracks:
        if track.samples and track.samples[0][0] <= end and track.samples[-1][0] >= start:
            return True
    return False


def deterministic_plan(windows: Sequence[SceneWindow], duration: float,
                       captions: Sequence[CaptionSegment], options: GenerationOptions,
                       preset: CaptionPreset,
                       understanding: Optional[VideoUnderstanding] = None,
                       reason: str = "") -> List[PlanEntry]:
    """Plan built without the AI (provider failure or no planning provider).

    Every entry is still grounded in its own narration and the timeline, so the
    pipeline can continue honestly and report that the plan was deterministic.
    """
    plan: List[PlanEntry] = []
    for index, window in enumerate(windows):
        lines = captions_for_window(captions, window.start, window.end)
        entry = PlanEntry(
            index=index, scene_id=f"scene_{index + 1}", name=f"Scene {index + 1}",
            start=round(window.start, 3), end=round(window.end, 3),
            narration=window.text, concept=(window.text[:140] or "Kinetic typography"),
            graphic_type="text", animation_style="slide-up",
            caption_text=" ".join(c.text for c in lines)[:500],
            caption_enabled=bool(options.generate_captions), caption_design=preset.name,
            caption_start=round(lines[0].start, 3) if lines else window.start,
            caption_end=round(lines[-1].end, 3) if lines else window.end,
            placement=dict(SAFE_PLACEMENT if _window_has_faces(understanding, window.start, window.end)
                           else DEFAULT_PLACEMENT),
            video_background="use" if options.original_video_background and not options.motion_only else "none",
            motion_only=("motion graphics only" if options.motion_only else ""),
            transition="fade", assets=[], generated=False)
        entry.clamp(duration)
        plan.append(entry)
    if reason:
        for entry in plan:
            entry.concept = (entry.concept + f" ({reason})")[:600]
    return plan


def plan_payload(plan: Sequence[PlanEntry], summary: str = "") -> Dict:
    """The plan document shown in the panel and persisted with the project."""
    return {
        "version": 1,
        "kind": "voiceover_motion_plan",
        "summary": summary,
        "scenes": [entry.to_dict() for entry in plan],
    }


def apply_plan_edits(plan: Sequence[PlanEntry], edits: Dict[str, Dict]) -> List[PlanEntry]:
    """Apply the user's edits (``{scene_id: {field: value}}``) to a plan."""
    result = [PlanEntry.from_dict(entry.to_dict(), entry.index) for entry in plan]
    for entry in result:
        change = (edits or {}).get(entry.scene_id) or (edits or {}).get(entry.name) or {}
        for key, value in change.items():
            if key in ("concept", "graphic_type", "animation_style", "transition", "name"):
                setattr(entry, key, _str(value, 600))
            elif key in ("caption", "caption_text"):
                entry.caption_text = _str(value, 500)
            elif key == "caption_start":
                entry.caption_start = _time(value, entry.start)
            elif key == "caption_end":
                entry.caption_end = _time(value, entry.end)
            elif key == "placement" and isinstance(value, dict):
                entry.placement.update({k: _time(v) for k, v in value.items()
                                        if k in ("x", "y", "w", "h")})
            elif key == "narration":
                continue   # the spoken words are never edited, only displayed
        entry.clamp(duration_for_edits(plan))
    return result


def duration_for_edits(plan: Sequence[PlanEntry]) -> float:
    """Media duration implied by a plan (its last scene end)."""
    return max([float(entry.end) for entry in plan] or [0.0])


def plan_problems(plan: Sequence[PlanEntry], duration: float) -> List[str]:
    """Timing problems of a plan (coverage, order, overlap)."""
    problems: List[str] = []
    if not plan:
        return ["the plan has no scenes"]
    cursor = 0.0
    for entry in sorted(plan, key=lambda e: e.start):
        if abs(entry.start - cursor) > 0.05:
            problems.append(f"{entry.scene_id} starts at {entry.start:.2f}s but the previous scene "
                            f"ends at {cursor:.2f}s")
        if entry.end <= entry.start:
            problems.append(f"{entry.scene_id} has no duration")
        cursor = entry.end
    if abs(cursor - float(duration)) > 0.15:
        problems.append(f"the plan covers {cursor:.2f}s of {float(duration):.2f}s")
    return problems


# ---------------------------------------------------------------------------
# Stage 5: the automatic professional prompt
# ---------------------------------------------------------------------------
DESIGN_SYSTEMS = {
    "cinematic": {"name": "Premium Cinematic", "typography": "serif display for headlines, "
                  "geometric sans for support copy", "motion": "slow exposes, gentle parallax, "
                  "letter-spaced reveals"},
    "creator": {"name": "Bold Creator", "typography": "heavy condensed uppercase headlines, "
                "mono labels", "motion": "snappy pops, fast wipes, keyword punches"},
    "tech": {"name": "Tech Neon", "typography": "monospace labels, geometric headline",
             "motion": "type-on reveals, tracking lines, glow accents"},
    "editorial": {"name": "Editorial", "typography": "serif body with sans kickers",
                  "motion": "careful fade-ups, generous negative space"},
    "minimal": {"name": "Minimal Studio", "typography": "single geometric family",
                "motion": "restrained fades and short slides"},
}


def design_system_for(preset: CaptionPreset, options: GenerationOptions) -> Dict[str, str]:
    key = preset.key
    if key in ("premium_cinematic", "editorial_subtitle"):
        return DESIGN_SYSTEMS["cinematic" if key == "premium_cinematic" else "editorial"]
    if key == "bold_creator":
        return DESIGN_SYSTEMS["creator"]
    if key == "tech_neon":
        return DESIGN_SYSTEMS["tech"]
    if key == "highlight_keywords":
        return DESIGN_SYSTEMS["creator" if options.face_protection is False else "minimal"]
    return DESIGN_SYSTEMS["minimal"]


def build_professional_prompt(plan: Sequence[PlanEntry], media: Dict, options: GenerationOptions,
                              preset: CaptionPreset, palette: Optional[Dict[str, str]] = None,
                              understanding: Optional[VideoUnderstanding] = None,
                              assets: Sequence[str] = (), rules_text: str = "",
                              semantic_segments: Optional[Sequence[Dict]] = None,
                              hinglish_segments: Optional[Sequence[Dict]] = None) -> str:
    """Specialised prompt for MotionForge's own HTML/CSS/JS + scene runtime.

    Describes Layer 1 (source video background), Layer 2 (transparent motion graphics),
    and Layer 3 (independent Roman-script Hinglish captions), plus English semantic
    context, timing, face safety and design rules.
    """
    palette = palette or DEFAULT_PALETTE
    system = design_system_for(preset, options)
    comp = composition_plan(options, bool(media.get("is_video")))
    duration = float(media.get("duration") or 0.0)
    width = int(media.get("width") or 1920)
    height = int(media.get("height") or 1080)
    fps = int(round(media.get("fps") or 30)) or 30
    language = str(media.get("language") or "und")
    if comp["include_video"]:
        composition_line = ("- Composition (Layered): Layer 1 = original video background (preserved); "
                            "Layer 2 = transparent HTML/CSS/JS motion graphics overlay; "
                            "Layer 3 = independent Hinglish caption layer.")
        background_line = "- Background: TRANSPARENT HTML/CSS/JS overlay so Layer 1 video remains visible underneath."
    else:
        composition_line = "- Composition: motion graphics only - the original video must NOT appear."
        background_line = "- Background: " + ("transparent." if comp["transparent"]
                                              else "solid/gradient scene background.")
    sem_lines = [
        f"- {float(s.get('start') or 0):.2f}s–{float(s.get('end') or 0):.2f}s: {s.get('text', '')}"
        for s in (semantic_segments or []) if str(s.get("text") or "").strip()
    ]
    hinglish_lines = [
        f"- {float(s.get('start') or 0):.2f}s–{float(s.get('end') or 0):.2f}s: {s.get('text', '')}"
        for s in (hinglish_segments or []) if str(s.get("text") or "").strip()
    ]
    lines = [
        "MOTIONFORGE PROFESSIONAL MOTION-GRAPHICS BRIEF (generated automatically from the approved scene plan).",
        "",
        "OUTPUT",
        f"- Canvas {width} x {height} px, {fps} fps, exact duration {duration:.3f} s.",
        f"- Language on screen: {language}. Keep the spoken words exactly as spoken (original script); "
        "never translate, transliterate or paraphrase.",
        composition_line,
        background_line,
        "",
        "DESIGN SYSTEM",
        f"- Style: {system['name']}. {system['typography']}.",
        "- Typography: geometric / condensed / serif / mono families available in the runtime.",
        f"- Palette: background {palette['background']}, surface {palette['surface']}, primary "
        f"{palette['primary']}, accent {palette['accent']}, text {palette['text']}.",
        "- Hierarchy: one clear focus per scene, supporting elements secondary, generous safe margins "
        "(objects stay inside 0.06..0.94 of the canvas).",
        "",
        "MOTION BEHAVIOUR",
        f"- Default animation language: {system['motion']}.",
        "- Every object animates in, settles and may animate out; no static slides, no zoom-only scenes.",
        "- Timing is derived from the narration: entrances on the spoken keyword, exits before the "
        "next scene, transitions at the planned boundary.",
        "",
        "CAPTIONS",
    ]
    if comp["captions"]:
        lines += [
            f"- Design preset: {preset.name} ({preset.description}).",
            f"- Font {preset.font}, weight {preset.weight}, size {preset.size_ratio:.3f} x height, "
            f"colour {preset.color}"
            + (f", keyword highlight {preset.highlight}" if preset.highlight else "")
            + (", uppercase" if preset.upper_case else "")
            + (f", dark band {preset.band_color} at {preset.band_alpha:.0%}" if preset.band else "")
            + ".",
            f"- Anchor: {preset.anchor}; max {preset.max_chars} characters per line; animation "
            f"{preset.animation}.",
            "- Captions are rendered separately from the graphics: do not duplicate full sentences "
            "in the scene graphics.",
        ]
    else:
        lines.append("- Captions are OFF: render no subtitle line. Speech still drives the timing.")
    lines += [
        "",
        "FACE SAFETY",
    ]
    if options.face_protection:
        lines += [
            "- Keep captions and graphics away from faces (eyes, mouth and the whole head).",
            "- Prefer the empty side of the frame; move to the opposite side of the speaker; never "
            "cover the face, even briefly.",
            "- Where no empty area exists, use the upper area with a smaller size instead of "
            "overlapping the face.",
        ]
    else:
        lines.append("- Face protection is OFF: follow the planned placements.")
    lines += [
        "",
        "ASSETS",
        ("- Use only these uploaded, project-relative assets: " + ", ".join(assets)[:900]) if assets
        else "- No uploaded assets: use vector text, shapes and graphics from the runtime vocabulary.",
        "",
        "SCENE PLAN (authoritative - follow it exactly)",
    ]
    for entry in plan:
        lines.append(f"{entry.index + 1}. {entry.start:.2f}-{entry.end:.2f}s · {entry.name}")
        if entry.narration:
            lines.append(f'   spoken: "{entry.narration[:220]}"')
        lines.append(f"   concept: {entry.concept}")
        lines.append(f"   graphic: {entry.graphic_type} · animation: {entry.animation_style} · "
                     f"transition: {entry.transition}")
        lines.append(f"   placement: x {entry.placement.get('x', 0):.2f}, y {entry.placement.get('y', 0):.2f}, "
                     f"w {entry.placement.get('w', 0):.2f}, h {entry.placement.get('h', 0):.2f}")
        if entry.face_safe:
            lines.append(f"   keep free: {entry.face_safe}")
        if entry.caption_text and comp["captions"]:
            lines.append(f"   caption: \"{entry.caption_text[:220]}\"")
        if entry.assets:
            lines.append(f"   assets: {', '.join(entry.assets)[:300]}")
    if understanding is not None and understanding.observations:
        lines += ["", "VIDEO OBSERVATIONS (real frames)",
                  understanding.summary()]
        for observation in understanding.observations[:12]:
            lines.append(f"- {observation.time:.1f}s: subject {observation.subject}, "
                         f"background {observation.background or 'n/a'}, "
                         f"movement {observation.movement}"
                         + (f", faces {len(observation.faces)}" if observation.faces else ""))
    lines += [
        "",
        "RUNTIME CONTRACT (MotionForge renders this, do not invent another runtime)",
        "- HTML + CSS + JavaScript only; the page implements "
        "window.MotionForge = {duration, fps, width, height, scenes, seek(t), renderFrame(t), play(), "
        "pause(), time()}.",
        "- seek(t) must derive every pixel from the absolute time t (no incremental state, no "
        "Math.random without a fixed seed, no wall-clock reads).",
        "- scene list [{name, start, duration}] must equal the plan timing above.",
        "- Animate real DOM/SVG/Canvas properties with CSS transitions/keyframes driven from seek(t); "
        "no fake video, no pre-rendered footage, no static slideshow.",
    ]
    if rules_text:
        lines += ["", "PROJECT STYLE RULES", rules_text.strip()[:2000]]
    if sem_lines:
        lines += ["", "ENGLISH SEMANTIC TRANSCRIPT (for visual meaning)"] + sem_lines
    if hinglish_lines:
        lines += ["", "HINGLISH CAPTIONS (Roman script for caption layer)"] + hinglish_lines
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Stage 6 input: the editable scene document
# ---------------------------------------------------------------------------
def plan_to_planned_scene(entry: PlanEntry, plan: Dict, width: int, height: int, fps: int,
                          palette: Dict[str, str]) -> PlannedScene:
    """One plan row → a ``PlannedScene`` in the existing scene vocabulary.

    The graphic type and animation style of the plan (and the user's edits of
    them) really change the objects: text → headline, shape → card/geometry,
    graphic → icon, group → card + icon, and the movements come from the chosen
    animation style.
    """
    window = SceneWindow(entry.index, entry.start, entry.end, entry.narration, "und")
    palette = palette or DEFAULT_PALETTE
    duration = entry.duration
    x, y, w, h = (float(entry.placement.get(k) or d) for k, d in
                  zip(("x", "y", "w", "h"), (0.06, 0.10, 0.42, 0.22)))
    x = max(0.02, min(x, 0.94))
    y = max(0.02, min(y, 0.94))
    w = max(0.12, min(w, 1.0 - x))
    h = max(0.06, min(h, 1.0 - y))
    headline = plan.get("name") or entry.name
    words = [word for word in re.split(r"\s+", entry.narration.strip()) if word]
    headline = " ".join(words[:4]) if words else entry.name
    head_size = max(0.028, min(0.085, h / max(2.4, len(headline) / 10 + 1)))
    ease_in, ease_out = _style_motion(entry.animation_style)
    objects: List[Dict] = []

    def add(obj: Dict) -> None:
        obj.setdefault("layer", 3)
        objects.append(obj)

    if entry.graphic_type in ("text", "mixed", "group"):
        anim = [
            {"property": "opacity", "from": 0, "to": 1, "start": 0.0, "duration": 0.45,
             "ease": "power2.out"},
            {"property": "y", "from": min(1.0, y + 0.04), "to": y, "start": 0.0, "duration": 0.6,
             "ease": ease_in},
        ]
        if duration > 1.0:
            anim.append({"property": "opacity", "from": 1, "to": 0,
                         "start": round(max(0.5, duration - ease_out), 3), "duration": 0.35,
                         "ease": "power1.in"})
        add({"id": f"{entry.scene_id}_headline", "type": "text", "name": "Headline",
             "text": headline, "font": "geometric", "fontSize": round(head_size, 4),
             "weight": "700", "color": palette["text"], "align": "left",
             "x": round(x, 4), "y": round(y, 4), "w": round(w, 4), "h": round(h, 4), "layer": 4,
             "animation": anim})
    if entry.graphic_type in ("shape", "mixed", "group"):
        card_y = min(0.96 - 0.16, y + h + 0.04)
        add({"id": f"{entry.scene_id}_card", "type": "shape", "name": "Card", "shape": "roundRect",
             "fill": palette["surface"], "stroke": palette["primary"], "strokeWidth": 2, "radius": 20,
             "x": round(max(0.02, x - 0.02), 4), "y": round(card_y, 4),
             "w": round(min(w + 0.08, 1.0 - x + 0.02), 4), "h": 0.14, "layer": 2,
             "animation": [{"property": "w", "from": 0.05, "to": round(min(w + 0.08, 1.0), 4),
                            "start": 0.12, "duration": 0.55, "ease": ease_in},
                           {"property": "opacity", "from": 0, "to": 1, "start": 0.12,
                            "duration": 0.3, "ease": "power2.out"}]})
    if entry.graphic_type in ("graphic", "mixed", "group"):
        icon_x = min(0.92 - 0.08, x + w + 0.05)
        add({"id": f"{entry.scene_id}_icon", "type": "graphic", "name": "Accent",
             "graphic": "arrowRight", "fill": palette["accent"],
             "x": round(icon_x, 4), "y": round(y + h + 0.03, 4), "w": 0.08, "h": 0.06, "layer": 3,
             "animation": [{"property": "opacity", "from": 0, "to": 1, "start": 0.35,
                            "duration": 0.4, "ease": "power2.out"},
                           {"property": "x", "from": round(icon_x - 0.03, 4), "to": round(icon_x, 4),
                            "start": 0.35, "duration": 0.5, "ease": ease_in}]})
    background = {"type": "background", "name": "Background", "kind": "gradient",
                  "from": palette["background"], "to": palette["surface"], "angle": 135}
    from core.scene_objects import parse_scene_document

    document, scenes, problems = parse_scene_document(
        {"scenes": [{"name": entry.name, "start": 0.0, "duration": duration,
                     "background": background, "objects": objects}]},
        width, height, duration, fps)
    scene = scenes[0]
    scene["start"] = round(entry.start, 4)
    scene["duration"] = round(duration, 4)
    return PlannedScene(window=window, scene=scene,
                        plan={"concept": entry.concept, "motion": entry.animation_style,
                              "text": headline, "transition": entry.transition,
                              "assets": ", ".join(entry.assets)},
                        generated=entry.generated, problems=list(problems))


def _style_motion(style: str) -> tuple:
    """(entrance ease, exit lead) for a plan animation style."""
    return {
        "fade": ("power1.out", 0.4),
        "slide-up": ("power3.out", 0.45),
        "slide-left": ("power3.out", 0.45),
        "pop": ("back.out", 0.35),
        "scale": ("back.out", 0.4),
        "reveal": ("expo.out", 0.4),
        "type-on": ("power2.out", 0.45),
        "tracking": ("sine.out", 0.5),
    }.get(style, ("power3.out", 0.45))


def assemble_motion_document(planned: Sequence[PlannedScene], media: Dict, options: GenerationOptions,
                             preset: CaptionPreset, captions: Sequence[CaptionSegment] = (),
                             understanding: Optional[VideoUnderstanding] = None,
                             palette: Optional[Dict[str, str]] = None,
                             source: Optional[Dict] = None, width: int = 1920,
                             height: int = 1080, fps: int = 30, summary: str = "") -> Dict:
    """Merge planned scenes + captions + face safety into one scene document."""
    palette = palette or DEFAULT_PALETTE
    duration = float(media.get("duration") or 0.0)
    comp = composition_plan(options, bool(media.get("is_video")))
    tracks = understanding.face_tracks if understanding is not None else FaceTrackSet()
    scenes: List[Dict] = []
    for item in planned:
        scene = copy.deepcopy(item.scene)
        scene["start"] = round(float(item.window.start), 4)
        scene["duration"] = round(float(item.window.duration), 4)
        scene["plan"] = dict(item.plan)
        scene["narration"] = item.window.text
        if not comp["motion"]:
            scene["objects"] = []
            scene["background"] = _scene_background(palette, comp)
        scenes.append(scene)
    scenes.sort(key=lambda s: s["start"])
    if len(scenes) > MAX_SCENES:
        scenes = scenes[:MAX_SCENES]
        scenes[-1]["duration"] = round(max(0.1, duration - scenes[-1]["start"]), 4)
    if not scenes and not (comp["captions"] and captions):
        scenes = [{"id": "scene_1", "name": "Scene 1", "start": 0.0,
                   "duration": round(max(0.1, duration), 4),
                   "background": _scene_background(palette, comp), "objects": []}]
    doc: Dict = {
        "version": 1,
        "kind": "editable_scene_objects",
        "renderer": "pixi2d",
        "canvas": {"width": int(width), "height": int(height)},
        "duration": round(duration, 4),
        "fps": int(max(1, min(240, int(fps or 30)))),
        "palette": {k: normalize_colour(v) for k, v in palette.items() if normalize_colour(v)},
        "scenes": scenes,
        "media": {
            "language": media.get("language", "und"),
            "captions": bool(comp["captions"]),
            "narration": True,
            "composition": comp["composition"],
            "motion_only": bool(options.motion_only),
            "transparent": bool(comp["transparent"]),
            "background_mode": comp["background_mode"],
            "face_protection": bool(options.face_protection),
            "caption_preset": preset.name,
        },
    }
    if comp["include_video"] and source:
        doc["source"] = dict(source)
        doc["background"] = "transparent"
        doc["media"]["source"] = source.get("src", "")
        doc["media"]["kind"] = source.get("kind", "video")
        doc["media"]["transparent"] = True
        for scene in doc["scenes"]:
            scene["background"] = {"type": "background", "name": "Background",
                                   "kind": "solid", "color": "#000000", "transparent": True}
    else:
        # Motion-only: any stale source block is dropped, so the document can
        # never pull the original video into the composition.
        doc.pop("source", None)
        for scene in doc["scenes"]:
            scene["background"] = _scene_background(palette, comp)
    if comp["captions"] and captions and comp["motion"]:
        grouped = caption_objects(list(captions), doc["scenes"], preset.color)
        used = {obj.get("id") for s in doc["scenes"] for obj in (s.get("objects") or [])}
        for scene_index, objects in grouped.items():
            if 0 <= scene_index < len(doc["scenes"]):
                styled = []
                for obj in objects:
                    obj = _style_caption_object(obj, preset, tracks)
                    obj["layer"] = max(8, int(obj.get("layer") or 8))
                    obj["id"] = make_unique(obj["id"], used)
                    used.add(obj["id"])
                    styled.append(obj)
                doc["scenes"][scene_index].setdefault("objects", []).extend(styled)
    elif comp["captions"] and captions:
        # Captions only (motion graphics off): captions live in their own scenes
        # when no graphic scene exists to host them.
        if not doc["scenes"]:
            doc["scenes"] = _caption_only_scenes(captions, preset, tracks, duration, palette)
        if comp["include_video"]:
            for scene in doc["scenes"]:
                scene["background"] = {"type": "background", "name": "Background",
                                       "kind": "solid", "color": "#000000", "transparent": True}
        grouped = caption_objects(list(captions), doc["scenes"], preset.color)
        used = {obj.get("id") for s in doc["scenes"] for obj in (s.get("objects") or [])}
        for scene_index, objects in grouped.items():
            if 0 <= scene_index < len(doc["scenes"]):
                styled = []
                for obj in objects:
                    obj = _style_caption_object(obj, preset, tracks)
                    obj["layer"] = max(8, int(obj.get("layer") or 8))
                    obj["id"] = make_unique(obj["id"], used)
                    used.add(obj["id"])
                    styled.append(obj)
                doc["scenes"][scene_index].setdefault("objects", []).extend(styled)
    if options.face_protection:
        _apply_face_protection(doc, tracks)
        _apply_face_offsets_tracks(doc)
    for scene in doc["scenes"]:
        objects = scene.get("objects") or []
        if len(objects) > MAX_OBJECTS:
            scene["objects"] = objects[:MAX_OBJECTS]
    # One document-wide id namespace: a duplicate is renamed, never dropped.
    unique_object_ids(doc)
    if summary:
        doc["summary"] = summary[:500]
    return doc


def _scene_background(palette: Dict[str, str], comp: Dict) -> Dict:
    if comp["transparent"]:
        return {"type": "background", "name": "Background", "kind": "solid",
                "color": palette["background"], "transparent": True}
    return {"type": "background", "name": "Background", "kind": "gradient",
            "from": palette["background"], "to": palette["surface"], "angle": 135}


def _caption_only_scenes(captions: Sequence[CaptionSegment], preset: CaptionPreset,
                         tracks: FaceTrackSet, duration: float, palette: Dict[str, str]) -> List[Dict]:
    del captions, preset, tracks  # the objects are added by caption_objects() afterwards
    return [{"id": "captions", "name": "Captions", "start": 0.0, "duration": round(duration, 4),
             "background": _scene_background(palette, {"transparent": False}),
             "objects": []}]


def _style_caption_object(obj: Dict, preset: CaptionPreset, tracks: FaceTrackSet) -> Dict:
    """Apply the caption design preset (presentation only, words untouched)."""
    styled = copy.deepcopy(obj)
    styled["text"] = _present(styled.get("text"), preset)
    placement = caption_placement(preset)
    styled["font"] = preset.font
    styled["weight"] = preset.weight
    styled["fontSize"] = preset.size_ratio
    styled["color"] = preset.color
    styled["letterSpacing"] = preset.letter_spacing
    styled["align"] = "center"
    styled["x"], styled["w"] = placement["x"], placement["w"]
    styled["h"] = placement["h"]
    styled["y"] = placement["y"]
    styled["style_preset"] = preset.key
    if preset.highlight:
        styled["emphasized"] = list(styled.get("emphasized") or [])
        styled["highlight"] = preset.highlight
    # Re-time the caption's entrance animation onto its new position.
    offset = 0.018 if preset.animation in ("fade", "fade_up") else 0.03
    for track in styled.get("animation") or []:
        if track.get("property") == "y":
            track["from"] = round(placement["y"] + offset, 4)
            track["to"] = round(placement["y"], 4)
    return styled


def make_unique(object_id: str, used: set) -> str:
    """``object_id`` itself when free, otherwise a numbered variant (``_1``…)."""
    base = str(object_id or "object")
    if base not in used:
        return base
    index = 1
    while f"{base}_{index}" in used:
        index += 1
    return f"{base}_{index}"


def unique_object_ids(doc: Dict) -> int:
    """Make every object id unique across the document (returns renamed count).

    Scene documents address objects by id everywhere (Control Panel, editor, the
    runtime's ``byId`` map), so the *written* document is the single place that
    guarantees uniqueness - whatever pipeline produced it (AI windows, merged
    runs, captions computed on the original, resampled un-animated scenes).
    """
    used: set = set()
    renamed = 0
    for scene in doc.get("scenes") or []:
        for obj in scene.get("objects") or []:
            object_id = str(obj.get("id") or "object")
            if object_id not in used:
                used.add(object_id)
                continue
            new_id = make_unique(object_id, used)
            obj["id"] = new_id
            used.add(new_id)
            renamed += 1
    return renamed


def _present(text, preset: CaptionPreset) -> str:
    value = str(text or "")
    return value.upper() if preset.upper_case else value


def _apply_face_protection(doc: Dict, tracks: FaceTrackSet) -> None:
    """Move / shrink / hide graphic objects that would cover a face.

    The authored position is kept in ``x``/``y``; only an ``offset`` is added so
    the Control Panel still shows the designed placement, and the runtime applies
    the face-safe offset through the object's own animation tracks.
    """
    if tracks is None or tracks.is_empty():
        return
    for scene in doc.get("scenes", []):
        start = float(scene.get("start", 0.0))
        end = start + float(scene.get("duration", 0.0))
        sample_times = [start + (end - start) * f for f in (0.0, 0.25, 0.5, 0.75, 0.99)]
        for obj in scene.get("objects", []):
            if obj.get("caption") or obj.get("type") == "background":
                continue
            rect = {"x": float(obj.get("x", 0)), "y": float(obj.get("y", 0)),
                    "w": float(obj.get("w", 0)), "h": float(obj.get("h", 0))}
            placement = _placement_over_time(rect, tracks, sample_times)
            if placement.hidden:
                obj["visible"] = False
                obj["face_hidden"] = True
                continue
            if placement.moved:
                obj["face_offset"] = {"x": round(placement.rect["x"] - rect["x"], 4),
                                      "y": round(placement.rect["y"] - rect["y"], 4)}
                obj["face_safe"] = placement.reason
                # Reachable through the object's own animation tracks: the runtime
                # animates x/y, so the safe position is expressed as a held track.
                tracks_list = list(obj.get("animation") or [])
                tracks_list.append({"property": "x", "from": round(placement.rect["x"], 4),
                                    "to": round(placement.rect["x"], 4), "start": 0.0,
                                    "duration": 0.001, "ease": "none"})
                tracks_list.append({"property": "y", "from": round(placement.rect["y"], 4),
                                    "to": round(placement.rect["y"], 4), "start": 0.0,
                                    "duration": 0.001, "ease": "none"})
                obj["animation"] = tracks_list
    # Captions: keep the band on the first face-free band of every scene.
    for scene in doc.get("scenes", []):
        start = float(scene.get("start", 0.0))
        end = start + float(scene.get("duration", 0.0))
        caption_objs = [o for o in scene.get("objects", []) if o.get("caption")]
        if not caption_objs:
            continue
        band = safe_band(protected_rects(tracks, start + (end - start) / 2))
        if band is None:
            band = safe_band(protected_rects(tracks, start + (end - start) / 2), top=0.03,
                             bottom=0.97)
        if band is None:
            for obj in caption_objs:
                obj["visible"] = False
                obj["face_hidden"] = True
            continue
        for obj in caption_objs:
            if abs(float(obj.get("y", 0)) - band["y"]) > 1e-3:
                obj["face_offset"] = {"x": round(band["x"] - float(obj.get("x", 0)), 4),
                                      "y": round(band["y"] - float(obj.get("y", 0)), 4)}
                obj["face_safe"] = "caption band moved away from faces"
                obj["y"] = band["y"]
                for track in obj.get("animation") or []:
                    if track.get("property") == "y":
                        track["from"] = round(band["y"] + 0.018, 4)
                        track["to"] = round(band["y"], 4)


def _placement_over_time(rect: Dict, tracks: FaceTrackSet, times: Sequence[float]) -> Placement:
    """A placement valid for *every* sample time (moved to a common safe slot)."""
    placements = [resolve_placement(rect, protected_rects(tracks, t)) for t in times]
    moved = [p for p in placements if p.moved or p.hidden]
    if not moved:
        return placements[0]
    if all(p.hidden for p in placements):
        return placements[0]
    # Prefer a single slot that is safe at every sample (stable, no jumping).
    from core.face_tracking import _candidate_slots

    for slot in _candidate_slots(rect):
        if all(not covers_face(slot, protected_rects(tracks, t)) for t in times):
            return Placement(slot, moved=True, reason="moved away from a face")
    return Placement(placements[0].rect, moved=True,
                     reason="moved as far from faces as the frame allows")


def _apply_face_offsets_tracks(doc: Dict) -> None:
    """Express every face-safe offset as a track the runtime understands.

    The authored ``x``/``y`` stay in the document (the Control Panel shows the
    designed placement and ``face_offset`` records the move), but a track alone
    cannot offset an object - the runtime sets x/y absolutely.  So for a moved or
    hidden object the authored values are replaced by the safe ones and the
    original is kept in ``face_offset`` for the editor to restore.
    """
    for scene in doc.get("scenes", []):
        for obj in scene.get("objects", []):
            offset = obj.get("face_offset")
            if not offset:
                continue
            obj.setdefault("authored", {"x": obj.get("x", 0.0), "y": obj.get("y", 0.0)})
            obj["x"] = round(float(obj.get("x", 0.0)) + float(offset.get("x", 0.0)), 4)
            obj["y"] = round(float(obj.get("y", 0.0)) + float(offset.get("y", 0.0)), 4)
            # Drop the two hold tracks: the base values now are face-safe.
            obj["animation"] = [track for track in (obj.get("animation") or [])
                                if not (track.get("property") in ("x", "y")
                                        and float(track.get("duration") or 0) <= 0.0011
                                        and float(track.get("start") or 0) == 0.0)]


def caption_overlap_problems(doc: Dict) -> List[str]:
    """Captions must not overlap each other or run past their scene."""
    problems: List[str] = []
    for scene in doc.get("scenes", []):
        length = float(scene.get("duration", 0.0))
        captions = sorted((o for o in scene.get("objects", []) if o.get("caption")),
                          key=lambda o: float(o.get("start", 0.0)))
        previous_end = -1.0
        for obj in captions:
            start = float(obj.get("start", 0.0))
            end = float(obj.get("end", 0.0))
            if end <= start:
                problems.append(f"caption '{obj.get('id')}' has no duration")
            if start < previous_end - 0.02:
                problems.append(f"caption '{obj.get('id')}' overlaps the previous caption")
            if end > length + 0.05:
                problems.append(f"caption '{obj.get('id')}' runs past its scene")
            previous_end = max(previous_end, end)
    return problems


def document_timing_problems(doc: Dict, duration: float) -> List[str]:
    """The document must cover the complete media duration without gaps."""
    from core.auto_motion import document_problems

    problems = document_problems(doc)
    if duration and doc.get("duration") and abs(float(doc["duration"]) - float(duration)) > 0.15:
        problems.append(f"the document is {float(doc['duration']):.2f}s but the media is "
                        f"{float(duration):.2f}s")
    return problems


def _merge_sequences(entries: Sequence[PlanEntry]) -> List[List[PlanEntry]]:
    """Consecutive plan rows that would produce the same graphic (one card)."""
    groups: List[List[PlanEntry]] = []
    for entry in sorted(entries, key=lambda e: e.start):
        if groups and entries_join(groups[-1][-1], entry):
            groups[-1].append(entry)
        else:
            groups.append([entry])
    return groups


def entries_join(previous: PlanEntry, current: PlanEntry) -> bool:
    """Two rows share one graphic when they ask for the same look and animation."""
    return (previous.graphic_type == current.graphic_type
            and previous.animation_style == current.animation_style
            and abs(previous.end - current.start) < 0.05)


def planned_from_plan(plan: Sequence[PlanEntry], width: int, height: int, fps: int,
                      palette: Dict[str, str], captions: Sequence[CaptionSegment] = (),
                      join_sequences: bool = False) -> List[PlannedScene]:
    """Plan rows → ``PlannedScene`` list (optionally one graphic per stylised run).

    ``join_sequences`` merges consecutive rows that share a graphic type and
    animation style into one object group: an ``animation_style`` the user did not
    change then really produces one stable graphic instead of a new card per
    sentence.  The merged scene keeps its rows in ``plan['rows']`` so captions and
    timing are unaffected.  ``captions`` is accepted for symmetry with the other
    builders and is not consumed here (captions are added to the document).
    """
    del captions
    payload = plan_payload(plan)
    if not join_sequences:
        return [plan_to_planned_scene(entry, payload, width, height, fps, palette)
                for entry in plan]
    planned: List[PlannedScene] = []
    for group in _merge_sequences(plan):
        first = group[0]
        merged = PlanEntry(**{**first.__dict__, "end": group[-1].end,
                              "narration": " ".join(e.narration for e in group),
                              "caption_text": " ".join(e.caption_text for e in group)})
        merged.scene_id = first.scene_id
        merged.name = first.name
        item = plan_to_planned_scene(merged, payload, width, height, fps, palette)
        # The merged object keeps the first row's scene id, but the document must
        # span every merged row: ids and timing follow the merged scene.
        unique = "-".join(entry.scene_id for entry in group)[:80]
        item.scene["id"] = unique
        for obj in item.scene.get("objects") or []:
            obj["id"] = f"{unique}_{obj['id'].split('_', 1)[-1]}"[:120]
        item.scene["duration"] = round(group[-1].end - first.start, 4)
        item.plan["rows"] = [e.scene_id for e in group]
        planned.append(item)
    return planned


__all__ = [
    "PlanEntry", "apply_plan_edits", "assemble_motion_document", "build_plan_prompt",
    "build_professional_prompt", "caption_lines", "caption_overlap_problems",
    "captions_for_window", "captions_from_segments", "deterministic_plan",
    "devanagari_to_roman", "document_timing_problems", "entries_join", "fallback_scene",
    "has_devanagari", "parse_plan_reply", "plan_payload", "plan_problems",
    "plan_system_prompt", "plan_to_planned_scene", "plan_windows", "planned_from_plan",
    "to_english_semantic_transcript", "to_hinglish_captions", "windows_dict",
]
