"""Caption export: SRT, WebVTT and the editable internal caption track.

Captions always stay *editable project data* (objects in ``scene_objects.json``);
exporting a subtitle file is a side artefact and burning captions into the picture
is never the default.  The functions here are pure (no Qt, no browser) so the
worker, the panel and the tests share one implementation.

SRT/VTT text is the spoken text of each caption line, in its original language and
script - nothing is translated or transliterated here.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence

FORMAT_SRT = "srt"
FORMAT_VTT = "vtt"
FORMAT_TXT = "txt"
FORMATS = {
    FORMAT_SRT: "SubRip (.srt)",
    FORMAT_VTT: "WebVTT (.vtt)",
    FORMAT_TXT: "Plain Text (.txt)",
}


def _num(value, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if number == number else default


def caption_rows(captions: Iterable) -> List[Dict]:
    """Normalise caption input (dicts, ``CaptionSegment`` objects) into rows."""
    rows: List[Dict] = []
    for item in captions or []:
        if isinstance(item, dict):
            text = str(item.get("text") or "").strip()
            start = _num(item.get("start"))
            end = _num(item.get("end"), start)
        else:
            text = str(getattr(item, "text", "") or "").strip()
            start = _num(getattr(item, "start", 0.0))
            end = _num(getattr(item, "end", start))
        if not text:
            continue
        rows.append({"text": text, "start": start, "end": max(start + 0.05, end)})
    rows.sort(key=lambda row: (row["start"], row["end"]))
    # Never emit overlapping cues: a later cue starts at the previous end.
    cleaned: List[Dict] = []
    for row in rows:
        if cleaned and row["start"] < cleaned[-1]["end"] - 0.001:
            row["start"] = cleaned[-1]["end"]
            if row["end"] <= row["start"]:
                row["end"] = row["start"] + 0.05
        cleaned.append(row)
    return cleaned


def _collect_scene_captions(objects: Iterable, scene_start: float, rows: List[Dict]) -> None:
    for obj in objects or []:
        if not isinstance(obj, dict):
            continue
        if obj.get("caption"):
            text = str(obj.get("text") or "").strip()
            if text:
                start = scene_start + _num(obj.get("start"))
                end = scene_start + _num(obj.get("end"), _num(obj.get("start")) + 1.0)
                rows.append({"text": text, "start": start, "end": max(start + 0.05, end)})
        children = obj.get("children")
        if isinstance(children, list) and children:
            _collect_scene_captions(children, scene_start, rows)


def caption_rows_from_document(doc: Dict) -> List[Dict]:
    """Caption rows of a scene document, converted to absolute media time."""
    rows: List[Dict] = []
    for scene in (doc or {}).get("scenes") or []:
        if not isinstance(scene, dict):
            continue
        scene_start = _num(scene.get("start"))
        _collect_scene_captions(scene.get("objects") or [], scene_start, rows)
    return caption_rows(rows)


def _srt_time(seconds: float) -> str:
    total_ms = max(0, int(round(_num(seconds) * 1000)))
    hours, rest = divmod(total_ms, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    secs, millis = divmod(rest, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def _vtt_time(seconds: float) -> str:
    return _srt_time(seconds).replace(",", ".")


def _clean_text(text: str) -> str:
    """One cue line: no markup, no newlines (the words themselves are untouched)."""
    value = re.sub(r"<[^>]{0,40}>", "", str(text or ""))
    return re.sub(r"\s+", " ", value).strip()


def to_srt(captions: Iterable) -> str:
    """SubRip text for the given caption rows."""
    blocks: List[str] = []
    for index, row in enumerate(caption_rows(captions), 1):
        blocks.append(f"{index}\n{_srt_time(row['start'])} --> {_srt_time(row['end'])}\n"
                      f"{_clean_text(row['text'])}")
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def to_vtt(captions: Iterable) -> str:
    """WebVTT text (header + cues) for the given caption rows."""
    blocks: List[str] = ["WEBVTT", ""]
    for index, row in enumerate(caption_rows(captions), 1):
        blocks.append(f"{index}\n{_vtt_time(row['start'])} --> {_vtt_time(row['end'])}\n"
                      f"{_clean_text(row['text'])}\n")
    return "\n".join(blocks).rstrip("\n") + "\n"


def to_text(captions: Iterable) -> str:
    """Plain transcript text (one cue per line)."""
    return "\n".join(_clean_text(row["text"]) for row in caption_rows(captions))


def write_subtitles(captions: Iterable, target: str | Path,
                    fmt: str = FORMAT_SRT) -> Path:
    """Write ``target`` as SRT, VTT, or TXT (UTF-8; extension enforced from ``fmt``)."""
    rows = caption_rows(captions)
    fmt = (fmt or FORMAT_SRT).lower().lstrip(".")
    if fmt not in FORMATS:
        raise ValueError(f"Unsupported subtitle format '{fmt}'.")
    path = Path(target)
    if path.suffix.lower() != f".{fmt}":
        path = path.with_suffix(f".{fmt}")
    path.parent.mkdir(parents=True, exist_ok=True)
    if fmt == FORMAT_SRT:
        text = to_srt(rows)
    elif fmt == FORMAT_VTT:
        text = to_vtt(rows)
    else:
        plain = to_text(rows)
        text = (plain + "\n") if plain else ""
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def default_subtitle_name(project_name: str, fmt: str = FORMAT_SRT) -> str:
    """Safe file name for an exported subtitle track."""
    base = "".join(c if c.isalnum() or c in "-_ " else "_" for c in (project_name or "captions"))
    return f"{base.strip(' ._') or 'captions'}.{fmt}"


def export_summary(rows: Sequence[Dict]) -> str:
    """One-line description used in the UI/logs (no transcript content)."""
    if not rows:
        return "No caption lines to export."
    span = rows[-1]["end"] - rows[0]["start"]
    return f"{len(rows)} caption line(s) over {span:.1f}s"


def write_all(captions: Iterable, folder: str | Path, base_name: str = "captions") -> List[Path]:
    """Write both SRT and VTT next to the project (explicit user action only)."""
    rows = caption_rows(captions)
    if not rows:
        return []
    directory = Path(folder)
    return [write_subtitles(rows, directory / base_name, FORMAT_SRT),
            write_subtitles(rows, directory / base_name, FORMAT_VTT)]


def parse_srt(text: str) -> List[Dict]:
    """Read a subtitle file back (round-trip check / user-supplied captions)."""
    rows: List[Dict] = []
    pattern = re.compile(
        r"(\d{1,2}:\d{2}:\d{2}[,.]\d{1,3})\s*-->\s*(\d{1,2}:\d{2}:\d{2}[,.]\d{1,3})[^\n]*\n"
        r"([\s\S]*?)(?:\n\s*\n|$)")
    for start, end, body in pattern.findall(text or ""):
        cleaned = " ".join(line.strip() for line in body.strip().splitlines() if line.strip())
        if cleaned:
            rows.append({"text": cleaned, "start": _parse_time(start), "end": _parse_time(end)})
    return rows


def _parse_time(value: str) -> float:
    hours, minutes, rest = value.replace(",", ".").split(":")
    return round(int(hours) * 3600 + int(minutes) * 60 + float(rest), 3)


def caption_export_available(doc: Optional[Dict]) -> bool:
    """Whether a document has a caption track to export."""
    return bool(caption_rows_from_document(doc or {}))
