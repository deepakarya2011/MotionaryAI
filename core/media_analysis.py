"""Automatic media inspection, analysis and transcription for Auto Motion Graphics.

The uploaded voiceover (or the original audio track of an uploaded video) is the
creative source of a generated motion graphic.  Nothing here writes inside the
user's original media: analysis produces metadata, speech regions and (once) an
extracted PCM audio file that the transcription provider and the export muxer
use.

Two entry points matter:

* :func:`inspect_media`   - FFprobe metadata + duration + resolution + fps.
* :func:`analyze_media`   - inspect + audio extraction + silence/speech regions.

``transcribe_*`` functions turn the extracted audio into a verbatim transcript
with language and (where the provider reports them) word timestamps.  The
original language and script are always preserved: nothing is translated or
transliterated.
"""
from __future__ import annotations

import json
import re
import subprocess
import threading
from pathlib import Path
from typing import Dict, List, Optional

from utils.ffmpeg_utils import FfmpegInfo, media_summary, probe_media

#: Media the Auto Motion Graphics workflow accepts.
MEDIA_EXTENSIONS = {".mp3", ".wav", ".m4a", ".aac", ".mp4", ".mov", ".mkv", ".webm"}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm"}

#: Pauses longer than this are reported as silence regions.
SILENCE_MIN_SECONDS = 0.45
#: 0..1 dynamic peak relative to the analysed noise floor.
SILENCE_THRESHOLD_DB = -38.0

_CREATION_FLAGS = 0x08000000 if __import__("platform").system() == "Windows" else 0


class MediaAnalysisError(ValueError):
    """User-facing media problem (unsupported, unreadable, no narration)."""


def media_kind(path: str | Path) -> str:
    """``audio`` or ``video`` (by extension; FFprobe confirms it)."""
    suffix = Path(path).suffix.lower()
    if suffix in VIDEO_EXTENSIONS:
        return "video"
    if suffix in MEDIA_EXTENSIONS:
        return "audio"
    return ""


# ---------------------------------------------------------------------------
# Inspection
# ---------------------------------------------------------------------------
def inspect_media(path: str | Path, ff: Optional[FfmpegInfo], allow_silent_video: bool = False) -> Dict:
    """Probe duration, streams, dimensions and source characteristics.

    ``allow_silent_video`` lets a video without an audio stream through (the
    caller then has no narration to analyse); by default a video without audio
    is rejected with an actionable message.
    """
    source = Path(path).expanduser().resolve()
    if source.suffix.lower() not in MEDIA_EXTENSIONS:
        raise MediaAnalysisError(
            f"Unsupported media type: {source.suffix or '(no extension)'}. "
            "Supported: MP3, WAV, M4A, AAC, MP4, MOV, MKV, WebM.")
    if not source.is_file():
        raise MediaAnalysisError("The selected media file does not exist.")
    if ff is None or not ff.available:
        raise MediaAnalysisError("FFmpeg/FFprobe are required to analyze uploaded media.")
    try:
        raw = probe_media(ff.ffprobe, str(source))
    except Exception as exc:  # noqa: BLE001 - ffprobe reports corrupt files here
        raise MediaAnalysisError(f"The media file could not be read (corrupt or unsupported): {exc}")
    summary = media_summary(raw)
    streams = raw.get("streams") or []
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    duration = max(float(summary.get("duration") or 0),
                   max((float(s.get("duration") or 0) for s in streams), default=0))
    if duration <= 0:
        raise MediaAnalysisError("FFprobe could not determine a valid media duration.")
    if audio is None and not allow_silent_video:
        if video is not None:
            raise MediaAnalysisError(
                "The uploaded video has no audio stream, so there is no narration to analyze. "
                "Upload a video with speech, or an audio voiceover.")
        raise MediaAnalysisError("The uploaded file contains no audio stream.")
    return {
        **summary,
        "duration": duration,
        "path": str(source),
        "filename": source.name,
        "media_type": "video" if video is not None else "audio",
        "is_video": video is not None,
        "is_audio_only": video is None,
        "sample_rate": int((audio or {}).get("sample_rate") or 0),
        "audio_channels": int((audio or {}).get("channels") or 0),
        "audio_codec": (audio or {}).get("codec_name", ""),
        "has_audio": audio is not None,
        "video_streams": sum(1 for s in streams if s.get("codec_type") == "video"),
        "audio_streams": sum(1 for s in streams if s.get("codec_type") == "audio"),
        "video_codec": (video or {}).get("codec_name", ""),
        "width": int((video or {}).get("width") or 0),
        "height": int((video or {}).get("height") or 0),
        "fps": float(summary.get("fps") or 0),
    }


# ---------------------------------------------------------------------------
# Audio extraction
# ---------------------------------------------------------------------------
def extract_audio(path: str | Path, ff: FfmpegInfo, destination: str | Path,
                  cancel_event: Optional[threading.Event] = None) -> Path:
    """Extract the first audio stream to mono 16 kHz PCM WAV."""
    target = Path(destination)
    target.parent.mkdir(parents=True, exist_ok=True)
    command = [ff.ffmpeg, "-y", "-hide_banner", "-v", "error", "-i", str(path),
               "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(target)]
    proc = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                            stdin=subprocess.DEVNULL, creationflags=_CREATION_FLAGS)
    try:
        while proc.poll() is None:
            if cancel_event is not None and cancel_event.is_set():
                proc.kill()
                raise RuntimeError("Media analysis cancelled.")
            (cancel_event or threading.Event()).wait(0.1)
        if proc.returncode:
            error = (proc.stderr.read() if proc.stderr else b"").decode("utf-8", "replace")
            raise MediaAnalysisError("Could not extract the media audio stream: " + error[-400:])
    finally:
        if proc.stderr is not None:
            proc.stderr.close()
    return target


def extract_audio_for_mux(path: str | Path, ff: FfmpegInfo, destination: str | Path,
                          video: bool = True, cancel_event=None) -> Path:
    """Extract the narration audio that is muxed over the exported frames.

    For a video upload the original audio track is copied untouched (stream
    copy).  For an audio upload every sample is preserved by re-encoding to AAC
    once, so the exported movie always carries the user's own narration.
    """
    target = Path(destination)
    target.parent.mkdir(parents=True, exist_ok=True)
    args = [ff.ffmpeg, "-y", "-hide_banner", "-v", "error", "-i", str(path), "-map", "0:a:0",
            "-vn", "-ac", "2", "-ar", "48000"]
    if video:
        # Copying the codec is lossless; some containers are incompatible with
        # the target, so fall back to AAC when the copy fails.
        copy_args = args + ["-c:a", "copy", str(target)]
        if _run_quiet(copy_args, cancel_event) and target.is_file() and target.stat().st_size > 0:
            return target
    args += ["-c:a", "aac", "-b:a", "192k", str(target)]
    if not _run_quiet(args, cancel_event) or not target.is_file():
        raise MediaAnalysisError("The narration audio could not be prepared for export.")
    return target


def _run_quiet(args: List[str], cancel_event=None) -> bool:
    try:
        proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                stdin=subprocess.DEVNULL, creationflags=_CREATION_FLAGS)
    except Exception:
        return False
    try:
        while proc.poll() is None:
            if cancel_event is not None and cancel_event.is_set():
                proc.kill()
                return False
            (cancel_event or threading.Event()).wait(0.1)
        return proc.returncode == 0
    finally:
        if proc.stderr is not None:
            proc.stderr.close()


# ---------------------------------------------------------------------------
# Silence / speech regions
# ---------------------------------------------------------------------------
def detect_speech_regions(ff: FfmpegInfo, audio_path: str | Path,
                          duration: float) -> Dict[str, List[List[float]]]:
    """Detect speech and silence regions with FFmpeg's ``silencedetect``.

    Returns ``{"speech": [[start, end], ...], "silence": [[start, end], ...]}``
    in seconds.  A failure is not fatal: the narration is still usable, only the
    pause handling degrades (the caller reports it).
    """
    silence: List[List[float]] = []
    try:
        proc = subprocess.run(
            [ff.ffmpeg, "-hide_banner", "-nostats", "-i", str(audio_path),
             "-af", f"silencedetect=noise={SILENCE_THRESHOLD_DB}dB:d={SILENCE_MIN_SECONDS}",
             "-f", "null", "-"],
            capture_output=True, timeout=max(60.0, duration * 2.0),
            creationflags=_CREATION_FLAGS)
        text = (proc.stderr or b"").decode("utf-8", "replace")
        starts = [float(x) for x in re.findall(r"silence_start:\s*(-?[0-9.]+)", text)]
        ends = [float(x) for x in re.findall(r"silence_end:\s*(-?[0-9.]+)", text)]
        for index, start in enumerate(starts):
            end = ends[index] if index < len(ends) else duration
            start = max(0.0, start)
            end = min(duration, max(start, end))
            if end - start >= SILENCE_MIN_SECONDS:
                silence.append([round(start, 3), round(end, 3)])
    except Exception:
        return {"speech": [], "silence": []}
    speech: List[List[float]] = []
    cursor = 0.0
    for start, end in silence:
        if start - cursor > 0.12:
            speech.append([round(cursor, 3), round(start, 3)])
        cursor = max(cursor, end)
    if duration - cursor > 0.12 and silence:
        speech.append([round(cursor, 3), round(duration, 3)])
    return {"speech": speech, "silence": silence}


def speech_span(regions: Dict[str, List[List[float]]], duration: float) -> tuple:
    """(first speech start, last speech end); (0, duration) when unknown."""
    speech = regions.get("speech") or []
    if not speech:
        return 0.0, float(duration)
    return float(speech[0][0]), float(speech[-1][1])


# ---------------------------------------------------------------------------
# Transcription
# ---------------------------------------------------------------------------
def _timestamps(words: List[dict], duration: float) -> List[dict]:
    """Clamp and order provider word timestamps (dropping unusable entries)."""
    cleaned = []
    for word in words:
        if not isinstance(word, dict):
            continue
        text = str(word.get("text") or word.get("word") or "").strip()
        if not text:
            continue
        try:
            start = max(0.0, min(duration, float(word.get("start", word.get("startTime", 0)))))
            end = max(start, min(duration, float(word.get("end", word.get("endTime", start)))))
        except (ValueError, TypeError):
            continue
        if end <= start:
            end = min(duration, start + 0.12)
        cleaned.append({"text": text, "start": round(start, 3), "end": round(end, 3)})
    cleaned.sort(key=lambda item: (item["start"], item["end"]))
    return cleaned


def _clamp_segments(segments: List[dict], duration: float) -> List[dict]:
    out = []
    for item in segments or []:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        try:
            start = max(0.0, min(duration, float(item.get("start", 0))))
            end = max(start, min(duration, float(item.get("end", start))))
        except (TypeError, ValueError):
            continue
        if end <= start:
            continue
        row = dict(item)
        row.update({"text": text, "start": round(start, 3), "end": round(end, 3)})
        row.setdefault("original_text", text)
        row.setdefault("segment_id", len(out) + 1)
        row.setdefault("detected_language", item.get("language") or "und")
        out.append(row)
    out.sort(key=lambda item: item["start"])
    return out


TRANSCRIBE_INSTRUCTION = (
    "Transcribe this recording verbatim in its original language and script. Do not translate, "
    "do not transliterate, do not convert Hindi to Hinglish (or the reverse), do not normalize "
    "Hinglish and do not omit fillers. Detect the spoken language. Return ONLY JSON: "
    '{"language":"BCP-47 code or natural language name","language_name":"English name",'
    '"transcript":"full verbatim transcript","segments":[{"text":"sentence or phrase",'
    '"start":0.0,"end":1.0}],"words":[{"text":"word","start":0.0,"end":0.3}]}. '
    "Times are seconds from the start of the recording. Preserve Devanagari when Hindi is spoken "
    "in Devanagari and keep Roman-script Hindi/Hinglish exactly as spoken."
)


def _existing_time_salvage(raw: str) -> Optional[dict]:
    """Last-resort parse: a provider that returned prose still gives us the text."""
    match = re.search(r"\{[\s\S]*\}", raw or "")
    if match:
        try:
            data = json.loads(match.group(0))
            if isinstance(data, dict) and str(data.get("transcript") or "").strip():
                return data
        except ValueError:
            pass
    return None


def transcribe_with_gemini(manager, provider: str, model: str, api_key: str,
                           base_url: str, media_path: str, duration: float,
                           cancel_event: Optional[threading.Event] = None,
                           client=None) -> Dict:
    """Transcribe with the configured Gemini multimodal audio understanding.

    ``client`` is injectable for tests (any object exposing ``files`` and
    ``models`` like the google-genai client).  Nothing is translated: the
    transcript keeps the spoken language and script.
    """
    if client is None and provider != "Gemini":
        raise MediaAnalysisError(
            "Automatic speech transcription needs a Gemini AI provider (or a local Whisper "
            "service). Choose Gemini in AI Settings and try again.")
    uploaded = None
    api = None
    try:
        if client is None:
            from google.genai import types

            api = manager.create_provider(provider, model, api_key, base_url)
            client = api.client
            uploaded = client.files.upload(file=str(media_path))
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("Media analysis cancelled.")
            part = types.Part.from_uri(file_uri=uploaded.uri, mime_type=uploaded.mime_type)
            response = client.models.generate_content(
                model=model, contents=[part, TRANSCRIBE_INSTRUCTION],
                config=types.GenerateContentConfig(temperature=0,
                                                   response_mime_type="application/json"))
        else:
            response = client.models.generate_content(
                model=model, contents=[str(media_path), TRANSCRIBE_INSTRUCTION],
                config={"temperature": 0, "response_mime_type": "application/json"})
        raw = str(getattr(response, "text", "") or "")
        data = _existing_time_salvage(raw)
        if data is None:
            raise MediaAnalysisError("The transcription provider returned no structured transcript.")
        text = str(data.get("transcript") or "").strip()
        if not text:
            raise MediaAnalysisError("No spoken narration was detected in the uploaded audio.")
        language = str(data.get("language") or "und")[:40] or "und"
        return {
            "language": language,
            "language_name": str(data.get("language_name") or language)[:60],
            "transcript": text,
            "segments": _clamp_segments(data.get("segments") or [], duration),
            "words": _timestamps(data.get("words") or [], duration),
        }
    finally:
        if uploaded is not None and api is not None:
            # Provider files are temporary; deleting is best effort.
            try:
                api.client.files.delete(name=uploaded.name)
            except Exception:  # noqa: BLE001
                pass


def normalized_segments(analysis: Dict) -> List[Dict]:
    """Return monotonically timed narration segments, keeping the original text."""
    duration = float(analysis.get("duration") or 0.0)
    language = analysis.get("language", "und")
    segments = _clamp_segments(analysis.get("segments") or [], duration)
    if segments:
        return [dict(item, language=item.get("language") or language) for item in segments]
    transcript = str(analysis.get("transcript") or "").strip()
    if not transcript:
        return []
    return [{"text": transcript, "start": 0.0, "end": duration, "language": language}]


def analyze_media(path: str | Path, ff: FfmpegInfo, work_dir: str | Path,
                  cancel_event: Optional[threading.Event] = None) -> Dict:
    """Full inspection: FFprobe metadata, extracted audio and speech regions."""
    media = inspect_media(path, ff)
    work = Path(work_dir)
    work.mkdir(parents=True, exist_ok=True)
    analysis_audio = extract_audio(media["path"], ff, work / "analysis_16k.wav", cancel_event)
    media["analysis_audio"] = str(analysis_audio)
    regions = detect_speech_regions(ff, analysis_audio, media["duration"])
    media["speech_regions"] = regions["speech"]
    media["silence_regions"] = regions["silence"]
    first, last = speech_span(regions, media["duration"])
    media["speech_start"] = round(first, 3)
    media["speech_end"] = round(last, 3)
    return media
