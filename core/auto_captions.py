"""Caption track derived from the real speech timestamps of the narration.

Captions are never spread evenly over the video: they follow the provider's
word timestamps where available, fall back to sentence timestamps, and only as a
last resort to the detected speech regions (never across silence).  The spoken
language and script are preserved exactly.

The produced :class:`CaptionSegment` objects are used twice:

* as prompt context for the scene planner (so text does not cover the subject),
* as the visible caption objects of the scene document (when the user enables
  the **Generate Captions** toggle).

With the toggle off this module produces nothing at all: the narration is still
analyzed for scene planning, but no caption object is ever created.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, Iterable, List

#: A caption line stays visible for at least this long.
MIN_CAPTION_SECONDS = 0.6
#: Longer than this and a caption is split at a word boundary.
MAX_CAPTION_SECONDS = 6.5
#: Characters per caption line (readability, not translation).
MAX_CAPTION_CHARS = 68
#: Longest gap a caption may bridge before it is split (a pause ends a line).
MAX_CAPTION_GAP = 0.9

_SENTENCE_END = re.compile(r"[.!?।॥:;…]+\s*$")
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?।॥])\s+")


@dataclass
class CaptionSegment:
    """One visible caption line with its real speech timing."""

    text: str
    start: float
    end: float
    language: str = "und"
    #: Words that carry the meaning (used for a subtle highlight, never for
    #: animating every single word).
    emphasized: List[str] = field(default_factory=list)
    #: Word-level timing inside this caption (empty when the provider gave none).
    words: List[Dict] = field(default_factory=list)

    @property
    def duration(self) -> float:
        return max(0.001, self.end - self.start)

    def to_dict(self) -> Dict:
        return {
            "text": self.text,
            "start": round(self.start, 3),
            "end": round(self.end, 3),
            "language": self.language,
            "emphasized": list(self.emphasized),
            "words": [dict(w) for w in self.words],
        }


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _emphasis(text: str, limit: int = 3) -> List[str]:
    """Meaningful words of a line (longest words, original case preserved)."""
    words = [w.strip(".,!?।॥:;\"'()[]") for w in text.split()]
    words = [w for w in words if len(w) >= 4]
    if not words:
        return []
    ranked = sorted(dict.fromkeys(words), key=lambda w: (-len(w), w))[:limit]
    return ranked


def _split_text(text: str, limit: int = MAX_CAPTION_CHARS) -> List[str]:
    """Split one long sentence at word boundaries, never mid-word."""
    text = _clean(text)
    if len(text) <= limit:
        return [text] if text else []
    parts: List[str] = []
    current = ""
    for word in text.split(" "):
        candidate = f"{current} {word}".strip()
        if len(candidate) > limit and current:
            parts.append(current)
            current = word
        else:
            current = candidate
    if current:
        parts.append(current)
    return parts


def _from_words(words: List[Dict], language: str) -> List[CaptionSegment]:
    """Group word timestamps into readable caption lines."""
    captions: List[CaptionSegment] = []
    line: List[Dict] = []
    start = 0.0

    def flush() -> None:
        nonlocal line, start
        if not line:
            return
        text = _clean(" ".join(str(w["text"]) for w in line))
        if text:
            captions.append(CaptionSegment(
                text=text, start=start, end=float(line[-1]["end"]), language=language,
                emphasized=_emphasis(text), words=[dict(w) for w in line]))
        line = []

    for word in words:
        if not line:
            start = float(word["start"])
        gap = float(word["start"]) - float(line[-1]["end"]) if line else 0.0
        candidate = _clean(" ".join([str(w["text"]) for w in line] + [str(word["text"])]))
        if line and (len(candidate) > MAX_CAPTION_CHARS or gap > MAX_CAPTION_GAP
                     or float(word["end"]) - start > MAX_CAPTION_SECONDS):
            flush()
            start = float(word["start"])
        line.append(word)
        if _SENTENCE_END.search(str(word["text"])) and len(candidate) > 24:
            flush()
    flush()
    return captions


def _from_segments(segments: List[Dict], language: str) -> List[CaptionSegment]:
    """Sentence timestamps → caption lines (long sentences are split evenly)."""
    captions: List[CaptionSegment] = []
    for item in segments:
        text = _clean(item.get("text"))
        if not text:
            continue
        start, end = float(item["start"]), float(item["end"])
        pieces = _split_text(text)
        if not pieces:
            continue
        span = max(0.05, end - start)
        weights = [max(1, len(p)) for p in pieces]
        total = float(sum(weights))
        cursor = start
        for piece, weight in zip(pieces, weights):
            piece_end = min(end, cursor + span * weight / total)
            captions.append(CaptionSegment(
                text=piece, start=cursor, end=max(cursor + 0.05, piece_end),
                language=language, emphasized=_emphasis(piece)))
            cursor = piece_end
    return captions


def _from_regions(transcript: str, speech_regions: Iterable, duration: float,
                  language: str) -> List[CaptionSegment]:
    """Last resort: distribute the transcript over detected speech only."""
    pieces: List[str] = []
    for sentence in _SENTENCE_SPLIT.split(_clean(transcript)):
        pieces.extend(_split_text(sentence))
    if not pieces:
        return []
    regions = [list(r) for r in (speech_regions or [])]
    if not regions:
        regions = [[0.0, float(duration)]]
    total_speech = sum(max(0.05, r[1] - r[0]) for r in regions)
    captions: List[CaptionSegment] = []
    index = 0
    per_char = total_speech / max(1, sum(len(p) for p in pieces))
    for start, end in regions:
        cursor = float(start)
        while index < len(pieces) and cursor < float(end) - 0.05:
            piece = pieces[index]
            length = max(MIN_CAPTION_SECONDS, len(piece) * per_char)
            piece_end = min(float(end), cursor + length)
            captions.append(CaptionSegment(text=piece, start=cursor, end=piece_end,
                                           language=language, emphasized=_emphasis(piece)))
            cursor = piece_end
            index += 1
        if index >= len(pieces):
            break
    return captions


def _normalize(captions: List[CaptionSegment], duration: float) -> List[CaptionSegment]:
    """Clamp, order and drop degenerate captions; keep every line readable."""
    out: List[CaptionSegment] = []
    for caption in sorted(captions, key=lambda c: c.start):
        start = max(0.0, min(float(duration), float(caption.start)))
        end = max(start, min(float(duration), float(caption.end)))
        if end - start < 0.05 or not caption.text:
            continue
        if out and start < out[-1].end - 0.02:
            # Overlapping lines would flicker: start after the previous one.
            start = out[-1].end
            if end - start < 0.05:
                continue
        caption.start, caption.end = start, end
        out.append(caption)
    return out


def build_captions(analysis: Dict, enabled: bool = True) -> List[CaptionSegment]:
    """Caption lines for an analyzed narration (``enabled=False`` → none).

    Priority: word timestamps → sentence timestamps → speech regions.  Never an
    even division of the video, and never any translation.
    """
    if not enabled:
        return []
    duration = float(analysis.get("duration") or 0.0)
    if duration <= 0:
        return []
    language = str(analysis.get("language") or "und")
    words = [w for w in (analysis.get("words") or []) if isinstance(w, dict)]
    segments = [s for s in (analysis.get("segments") or []) if isinstance(s, dict)]
    if len(words) >= 2:
        captions = _from_words(words, language)
    elif segments:
        captions = _from_segments(segments, language)
    else:
        captions = _from_regions(str(analysis.get("transcript") or ""),
                                 analysis.get("speech_regions") or [], duration, language)
    return _normalize(captions, duration)


def caption_summary(captions: List[CaptionSegment], language: str = "") -> str:
    if not captions:
        return "Captions: OFF (no caption track is generated)"
    span = captions[-1].end - captions[0].start
    return (f"Captions: {len(captions)} line(s) over {span:.1f}s"
            + (f" · language {language}" if language else ""))


# ---------------------------------------------------------------------------
# Scene-document objects for the caption track
# ---------------------------------------------------------------------------
#: Caption safe area: bottom strip, never the middle of the frame.
CAPTION_Y = 0.855
CAPTION_H = 0.10
CAPTION_LAYER = 900


def _scene_index_for(doc_scenes: List[Dict], time_seconds: float) -> int:
    for index, scene in enumerate(doc_scenes):
        start = float(scene.get("start", 0.0))
        end = start + float(scene.get("duration", 0.0))
        if start - 1e-6 <= time_seconds < end - 1e-6:
            return index
    return max(0, len(doc_scenes) - 1)


def caption_objects(captions: List[CaptionSegment], doc_scenes: List[Dict],
                    colour: str = "#ffffff") -> Dict[int, List[Dict]]:
    """Caption objects grouped by scene index, timed scene-relative.

    Each caption is a separate text object with a soft fade/slide entrance and a
    fade exit; the words that carry the meaning get a brief colour highlight
    track.  Nothing is animated word by word.
    """
    grouped: Dict[int, List[Dict]] = {}
    for index, raw_caption in enumerate(captions):
        if isinstance(raw_caption, dict):
            caption = CaptionSegment(
                text=str(raw_caption.get("text") or ""),
                start=float(raw_caption.get("start") or 0.0),
                end=float(raw_caption.get("end") or 0.0),
                language=str(raw_caption.get("language") or "und"),
                emphasized=list(raw_caption.get("emphasized") or []),
                words=list(raw_caption.get("words") or []),
            )
        else:
            caption = raw_caption
        if not doc_scenes:
            return {}
        scene_index = _scene_index_for(doc_scenes, caption.start)
        scene = doc_scenes[scene_index]
        scene_start = float(scene.get("start", 0.0))
        scene_end = scene_start + float(scene.get("duration", 0.0))
        start = max(0.0, caption.start - scene_start)
        end = max(start + 0.05, min(caption.end, scene_end) - scene_start)
        fade = 0.22
        obj = {
            "id": f"caption_{index + 1}",
            "type": "text",
            "name": f"Caption {index + 1}",
            "text": caption.text,
            "font": "geometric",
            "fontSize": 0.042,
            "weight": "600",
            "color": colour,
            "align": "center",
            "x": 0.08,
            "y": CAPTION_Y,
            "w": 0.84,
            "h": CAPTION_H,
            "rotation": 0,
            "scale": 1,
            "opacity": 1,
            "start": round(start, 4),
            "end": round(end, 4),
            "visible": True,
            "layer": CAPTION_LAYER,
            "caption": True,
            "language": caption.language,
            "animation": [
                {"property": "opacity", "from": 0, "to": 1, "start": round(start, 4),
                 "duration": fade, "ease": "power2.out"},
                {"property": "y", "from": round(CAPTION_Y + 0.018, 4), "to": CAPTION_Y,
                 "start": round(start, 4), "duration": fade + 0.1, "ease": "power3.out"},
            ],
        }
        exit_at = max(start + fade, end - fade)
        if end - exit_at > 0.02:
            obj["animation"].append(
                {"property": "opacity", "from": 1, "to": 0, "start": round(exit_at, 4),
                 "duration": round(min(fade, end - exit_at), 4), "ease": "power1.in"})
        grouped.setdefault(scene_index, []).append(obj)
    return grouped


def strip_caption_objects(doc: Dict) -> int:
    """Remove every caption object from a scene document (returns the count)."""
    removed = 0
    for scene in doc.get("scenes", []):
        kept = []
        for obj in scene.get("objects", []):
            if obj.get("caption") or str(obj.get("id", "")).startswith("caption_"):
                removed += 1
                continue
            kept.append(obj)
        scene["objects"] = kept
    return removed
