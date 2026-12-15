"""Voiceover to Motion worker: the complete multi-stage pipeline in one thread.

Stages (each reported through ``progress(stage, message, percent)``):

1. ``preparing``    media inspection (FFprobe), audio extraction, scene changes
2. ``transcribing`` official local OpenAI Whisper (never cloud speech)
3. ``understanding`` video understanding with the global vision-capable provider +
                    local face tracking
4. ``planning``     editable scene plan with the global AI provider
5. ``prompt``       the automatic professional prompt from the approved plan
6. ``generating``   the existing code-generation / project pipeline
7. ``validating``   project validation, re-open check, preview

The heavy lifting is *delegated* to the existing pipeline: media analysis
(:mod:`core.media_analysis`), transcription, the project generator
(:class:`workers.auto_motion_worker.AutoMotionWorker`, which writes an Editable
Scene Objects project that the bundled runtime renders), the repair pass
(:func:`core.ai.project_validator.validate_project`) and the renderer.  No second
animation runtime is introduced.

Nothing writes to the uploaded media: analysis files are temporary, and the copy
inside the project is byte-identical.
"""
from __future__ import annotations

import copy
import hashlib
import json
import shutil
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Dict, List, Optional

from PySide6.QtCore import QThread, Signal

from core.ai import local_whisper_provider as lwp
from core.ai.local_whisper_provider import (
    WhisperError,
    WhisperSettings,
)
from core.ai.task_providers import (
    STAGE_LABELS,
    TaskProviderError,
    TaskProviders,
    is_local_provider,
    resolve_key,
)
from core.auto_motion import DEFAULT_PALETTE
from core.face_tracking import conservative_fallback, track_faces
from core.media_analysis import (
    MediaAnalysisError,
    extract_audio,
    inspect_media,
    normalized_segments,
    transcribe_with_gemini,
)
from core.scene_objects import load_document, validate_document
from core.video_understanding import analyze_video, face_regions_from_observations
from core.voiceover_motion import (
    PlanEntry,
    assemble_motion_document,
    build_plan_prompt,
    build_professional_prompt,
    caption_lines,
    caption_overlap_problems,
    captions_from_segments,
    deterministic_plan,
    document_timing_problems,
    parse_plan_reply,
    plan_payload,
    plan_problems,
    plan_system_prompt,
    plan_windows,
    planned_from_plan,
    to_english_semantic_transcript,
    to_hinglish_captions,
)
from core.voiceover_options import (
    GenerationOptions,
    caption_preset,
    composition_plan,
    option_warnings,
)
from utils.logger import get_logger

log = get_logger("voiceover-motion")

STAGES = ("preparing", "transcribing", "understanding", "planning", "prompt",
          "generating", "validating", "ready")

#: Progress checkpoints per stage (the panel shows these as a stepper).
STAGE_PROGRESS = {
    "preparing": (0, 15), "transcribing": (15, 32), "understanding": (32, 46),
    "planning": (46, 60), "prompt": (60, 64), "generating": (64, 88),
    "validating": (88, 98), "ready": (100, 100),
}

JOB_STATE_LABELS = {
    "preparing": "Preparing Media",
    "extracting_audio": "Extracting Audio",
    "transcribing": "Transcribing with Local Whisper",
    "understanding": "Analyzing Video",
    "planning": "Planning Graphics",
    "prompt": "Generating Prompt",
    "generating": "Generating HTML/CSS/JS",
    "validating": "Validating Animation",
    "building": "Building Composition",
    "ready": "Completed",
    "failed": "Failed",
    "cancelled": "Cancelled",
}

MEDIA_DIR = "assets/media"
SOURCE_VIDEO_NAME = "source.mp4"
NARRATION_AUDIO_NAME = "narration.m4a"


class VoiceoverMotionError(RuntimeError):
    """User-facing pipeline failure with the stage it happened in."""

    def __init__(self, stage: str, message: str, hint: str = ""):
        self.stage = stage
        self.hint = hint
        super().__init__(message)


def _sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


class VoiceoverMotionWorker(QThread):
    """Runs preparation → plan in the background (generation is a child worker)."""

    progress = Signal(str, str, int)      # stage, message, percent
    result = Signal(dict)                 # outcome payload
    error = Signal(str, str, str)         # stage, message, hint
    cancelled = Signal()
    plan_ready = Signal(dict)             # analysis + plan + prompt (before generation)
    generation_started = Signal()

    def __init__(self, manager, task_providers: TaskProviders, video_path: str,
                 voiceover_path: str, options: GenerationOptions, parent_folder,
                 project_name: str = "Voiceover Motion", ffmpeg=None,
                 width: int = 1920, height: int = 1080, fps: int = 30,
                 caption_design: str = "Minimal Clean", asset_block: str = "",
                 asset_registry=None, motion_rules_enabled: bool = True,
                 palette: Optional[Dict] = None, skip_analysis: bool = False,
                 previous: Optional[dict] = None, generate_fn=None,
                 transcribe_fn=None, vision_fn=None, plan_fn=None,
                 run_generation: bool = True, join_sequences: bool = False, parent=None):
        super().__init__(parent)
        self.manager = manager
        self.providers = task_providers if isinstance(task_providers, TaskProviders) \
            else TaskProviders.from_dict(task_providers)
        self.video_path = str(video_path or "")
        self.voiceover_path = str(voiceover_path or "")
        self.options = options
        self.parent_folder = Path(parent_folder) if parent_folder else None
        self.project_name = project_name or "Voiceover Motion"
        self.ffmpeg = ffmpeg
        self.width, self.height, self.fps = int(width), int(height), int(fps or 30)
        self.preset = caption_preset(caption_design)
        self.asset_block = asset_block or ""
        self.asset_registry = asset_registry
        self.motion_rules_enabled = bool(motion_rules_enabled)
        self.palette = dict(palette or DEFAULT_PALETTE)
        self.skip_analysis = bool(skip_analysis)
        self.run_generation = bool(run_generation)
        #: Merge consecutive rows with the same graphic/animation into one object
        #: group (used for verification; the default keeps one graphic per scene).
        self.join_sequences = bool(join_sequences)
        # Injection points for tests (no network): each receives the prompts.
        self.generate_fn = generate_fn
        self.transcribe_fn = transcribe_fn
        self.vision_fn = vision_fn
        self.plan_fn = plan_fn
        self._previous = previous or {}
        self._cancel = False
        self._stage = "preparing"
        self.started_at = time.perf_counter()
        self.job_id = f"{int(time.time())}_{uuid.uuid4().hex[:8]}"
        self.job_status = "Pending"
        self._job_logs: List[str] = []
        self.generated_code_project = None
        self.generation_dir: Optional[Path] = None
        self.hyperframes_files: Dict[str, str] = {}
        self.hyperframes_ai_files: Dict[str, str] = {}
        self.hinglish_segments: List[Dict] = list((self._previous.get("transcription") or {}).get("hinglish_captions") or [])
        self.semantic_segments: List[Dict] = list((self._previous.get("transcription") or {}).get("english_semantic_transcript") or [])

        #: Intermediates (kept for retry and for the plan report).
        self.media: Dict = dict(self._previous.get("media") or {})
        self.transcription: Dict = dict(self._previous.get("transcription") or {})
        self.understanding = self._previous.get("understanding")
        from core.auto_captions import CaptionSegment  # noqa: PLC0415

        self.captions = [
            CaptionSegment(
                text=str(c.get("text") or ""),
                start=float(c.get("start") or 0.0),
                end=float(c.get("end") or 0.0),
                language=str(c.get("language") or "und"),
                emphasized=list(c.get("emphasized") or []),
                words=list(c.get("words") or []),
            ) if isinstance(c, dict) else c
            for c in (self._previous.get("captions") or [])
        ]
        raw_plan = self._previous.get("plan") or self._previous.get("plan_rows") or []
        self.plan = []
        for idx, item in enumerate(raw_plan):
            if hasattr(item, "scene_id"):
                self.plan.append(item)
            elif isinstance(item, dict):
                entry = PlanEntry.from_dict(item, idx)
                if entry is not None:
                    self.plan.append(entry)
        self.prompt = str(self._previous.get("prompt") or "")
        self._source_fingerprints = dict(self._previous.get("source_fingerprints") or {})
        self.document: Optional[Dict] = None
        self.project_folder: Optional[Path] = None
        self.notes: List[str] = []
        self.stage_report: List[Dict] = []
        self.resolved: Dict[str, Dict] = {}
        self.media_hashes: Dict[str, str] = {}
        #: True when the narration ran through the local Whisper model.
        self.local_transcription = False
        #: Cancellation event shared with the local model (the flag above is polled).
        self._cancel_event = threading.Event()

    # ------------------------------------------------------------------
    def cancel(self) -> None:
        self._cancel = True
        self._cancel_event.set()

    def _say(self, stage: str, message: str, percent: Optional[int] = None) -> None:
        self._stage = stage
        self.job_status = JOB_STATE_LABELS.get(stage, stage.title())
        if percent is None:
            percent = STAGE_PROGRESS.get(stage, (0, 100))[0]
        stamp = time.strftime("%H:%M:%S")
        self._job_logs.append(f"[{stamp}] [{self.job_status}] {message}")
        self.progress.emit(stage, message, int(percent))

    def _note(self, stage: str, message: str, ok: bool = True) -> None:
        self.stage_report.append({"stage": stage, "message": message, "ok": ok})
        self._say(stage, message)

    def _stop(self) -> bool:
        if self._cancel:
            self.job_status = JOB_STATE_LABELS["cancelled"]
            self.cancelled.emit()
            return True
        return False

    def _resolve(self, stage: str) -> Dict:
        """Resolve a stage provider (never silently substitutes a provider).

        A stage with an injected callback (``transcribe_fn``/``vision_fn``/
        ``plan_fn``) needs no provider configuration: the injected function *is*
        the stage implementation (tests and local engines).
        """
        if stage in self.resolved:
            return self.resolved[stage]
        if self._injected(stage) is not None:
            self.resolved[stage] = {"provider": "injected", "model": "local",
                                    "base_url": "", "enabled": True, "options": {}}
            return self.resolved[stage]
        try:
            config = self.providers.resolve(stage, self._fallback_target)
        except TaskProviderError as exc:
            raise VoiceoverMotionError(
                stage, str(exc),
                "Open Global AI Settings and configure the globally selected provider and model.") from exc
        if config["provider"].startswith("Custom: "):
            config = dict(config)
            config["base_url"] = self.providers.get(stage).base_url
        self.resolved[stage] = config
        return config

    def _injected(self, stage: str):
        return {"speech": self.transcribe_fn, "vision": self.vision_fn,
                "planning": self.plan_fn, "code": self.generate_fn}.get(stage)

    def _fallback_target(self):
        settings = getattr(self.manager, "settings", None)
        provider = str(getattr(settings, "ai_provider", "") or "")
        model = str(getattr(settings, "ai_model", "") or "")
        base = str(getattr(settings, "ai_base_url", "") or "")
        custom = getattr(getattr(self.manager, "custom", None), "default_config", lambda: None)()
        if getattr(settings, "use_custom_provider", False) and custom is not None:
            provider, model, base = custom.display_name(), custom.model, ""
        if not provider:
            provider = str(getattr(self.providers, "fallback_provider", "") or "")
            model = model or str(getattr(self.providers, "fallback_model", "") or "")
            base = base or str(getattr(self.providers, "fallback_base_url", "") or "")
        return provider, model, base

    def _key(self, config: Dict) -> str:
        return resolve_key(self.manager, config["provider"])

    # ------------------------------------------------------------------
    def run(self) -> None:
        work = Path(tempfile.mkdtemp(prefix="mf-vo2m-"))
        self._work = work
        try:
            self._run_pipeline(work)
        except VoiceoverMotionError as exc:
            if self._cancel:
                self.job_status = JOB_STATE_LABELS["cancelled"]
                self.cancelled.emit()
                return
            self.job_status = JOB_STATE_LABELS["failed"]
            self._job_logs.append(f"[FAILED] [{exc.stage}] {exc}")
            self.error.emit(exc.stage, str(exc), exc.hint)
            log.warning("Voiceover to Motion failed (%s): %s", exc.stage, exc)
        except MediaAnalysisError as exc:
            self.job_status = JOB_STATE_LABELS["failed"]
            self._job_logs.append(f"[FAILED] [{self._stage}] {exc}")
            self.error.emit(self._stage, str(exc), "Check that the uploaded file is readable media.")
            log.warning("Voiceover to Motion media error: %s", exc)
        except Exception as exc:  # noqa: BLE001 - one reportable failure
            if self._cancel:
                self.job_status = JOB_STATE_LABELS["cancelled"]
                self.cancelled.emit()
                return
            self.job_status = JOB_STATE_LABELS["failed"]
            self._job_logs.append(f"[FAILED] [{self._stage}] {type(exc).__name__}: {exc}")
            self.error.emit(self._stage, f"{type(exc).__name__}: {exc}",
                            "The completed stages are kept; retry continues from the failed stage.")
            log.exception("Voiceover to Motion failed (%s)", self._stage)
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def _run_pipeline(self, work: Path) -> None:
        self.generation_started.emit()
        self._prepare(work)
        if self._stop():
            return
        self._transcribe(work)
        if self._stop():
            return
        self._understand(work)
        if self._stop():
            return
        self._plan(work)
        if self._stop():
            return
        self._build_prompt()
        if self._stop():
            return
        if not self.options.generate_motion_graphics and not self.options.generate_captions:
            raise VoiceoverMotionError("planning", self.options.blocked(),
                                       "Enable at least one output in Generation Options.")
        self.plan_ready.emit({
            "media": copy.deepcopy(self.media), "transcription": copy.deepcopy(self.transcription),
            "plan": plan_payload(self.plan),
            "plan_rows": [entry.to_dict() for entry in self.plan],
            "source_fingerprints": dict(self._source_fingerprints),
            "prompt": self.prompt,
            "captions": caption_lines(self.captions),
            "understanding": self.understanding.to_dict() if self.understanding else {},
            "warnings": option_warnings(self.options, bool(self.media.get("is_video")),
                                        bool(self.media.get("has_audio"))),
        })
        if not self.run_generation:
            self._emit_result(None, [], [], [], {"stopped": True})
            return
        self._generate(work)
        if self._stop():
            return
        self._validate(work)

    # ------------------------------------------------------------------
    # Stage 1: media preparation
    # ------------------------------------------------------------------
    def _prepare(self, work: Path) -> None:
        self._say("preparing", "Inspecting the uploaded media (FFprobe)…", 2)
        video = self.video_path
        voiceover = self.voiceover_path
        if not video and not voiceover:
            raise VoiceoverMotionError("preparing", "Upload a video, a voiceover, or both.",
                                       "Drag a media file onto the upload area.")
        if self.media.get("duration"):
            fingerprints = self._source_fingerprints
            try:
                video_hash = _sha256(video) if video else ""
                audio_hash = _sha256(voiceover) if voiceover else ""
            except OSError:
                video_hash, audio_hash = "", ""
            if fingerprints.get("video") == video_hash and fingerprints.get("voiceover") == audio_hash:
                self.media_hashes = {k: v for k, v in fingerprints.items() if v}
                self._note("preparing", "Source media unchanged · reusing analysis")
                return
            self.media = {}
            self.transcription = {}
            self.captions = []
            self.plan = []
            self.prompt = ""
            self.understanding = None
        media: Dict = {}
        if video:
            self.media_hashes["video"] = _sha256(video)
            try:
                media = inspect_media(video, self.ffmpeg, allow_silent_video=True)
            except MediaAnalysisError as exc:
                raise VoiceoverMotionError("preparing", f"Video: {exc}") from exc
            self._say("preparing", f"Video {media['width']}x{media['height']} @ "
                                   f"{media['fps']:.0f} fps · {media['duration']:.2f}s", 6)
            audio_source = voiceover or (video if media.get("has_audio") else "")
        else:
            media = inspect_media(voiceover, self.ffmpeg)
            audio_source = voiceover
        if voiceover:
            if voiceover != video:
                self.media_hashes["voiceover"] = _sha256(voiceover)
                if voiceover != audio_source:
                    try:
                        audio_media = inspect_media(voiceover, self.ffmpeg)
                        media["separate_voiceover"] = {
                            "duration": audio_media["duration"],
                            "sample_rate": audio_media.get("sample_rate", 0),
                            "codec": audio_media.get("audio_codec", ""),
                            "filename": Path(voiceover).name,
                        }
                    except MediaAnalysisError as exc:
                        raise VoiceoverMotionError("preparing", f"Voiceover: {exc}") from exc
        if not audio_source:
            raise VoiceoverMotionError(
                "preparing",
                "The uploaded video has no audio and no separate voiceover was supplied, so there is "
                "nothing to transcribe.",
                "Upload the voiceover file, or a video that contains the narration.")
        if not self.ffmpeg or not self.ffmpeg.available:
            raise VoiceoverMotionError("preparing", "FFmpeg/FFprobe are required for media analysis.",
                                       "Install FFmpeg and set its path in Settings.")
        self._say("preparing", "Extracting the narration to a temporary analysis file…", 9)
        analysis_audio = extract_audio(audio_source, self.ffmpeg, work / "analysis_16k.wav",
                                       cancel_event=self._cancel_event)
        # Speech regions for pause handling (the narration itself is not altered).
        from core.media_analysis import detect_speech_regions, speech_span

        if self._stop():
            return
        regions = detect_speech_regions(self.ffmpeg, analysis_audio,
                                        float(media.get("duration") or 0.0))
        media["analysis_audio"] = str(analysis_audio)
        media["speech_regions"] = regions["speech"]
        media["silence_regions"] = regions["silence"]
        first, last = speech_span(regions, float(media.get("duration") or 0.0))
        media["speech_start"], media["speech_end"] = round(first, 3), round(last, 3)
        media["video_path"] = video
        media["voiceover_path"] = voiceover
        media["audio_source"] = audio_source
        media["is_video"] = bool(video)
        media["media_type"] = "video" if video else "audio"
        media["resolution"] = f"{media.get('width', 0)}x{media.get('height', 0)}" if video else ""
        self.media = media
        self._source_fingerprints = {
            "video": self.media_hashes.get("video") or (_sha256(video) if video else ""),
            "voiceover": self.media_hashes.get("voiceover") or (_sha256(voiceover) if voiceover else ""),
        }
        source_text = "video + separate voiceover" if (video and voiceover) else \
            ("video with narration" if video else "voiceover audio")
        self._say("preparing", f"Media prepared · {source_text} · {media['duration']:.2f}s"
                  + (f" · {len(regions['silence'])} pause region(s)" if regions["silence"] else ""), 14)

    # ------------------------------------------------------------------
    # Stage 2: speech analysis
    # ------------------------------------------------------------------
    def _transcribe(self, work: Path) -> None:
        if self.transcription.get("transcript"):
            self._note("transcribing", "Narration already transcribed · reusing the transcript")
            return
        # The workflow always uses the globally configured official local Whisper.
        # Legacy per-stage settings are intentionally ignored here.
        config = {"provider": "Whisper Local — Audio stays on this computer",
                  "model": whisper_settings_from(getattr(self.manager, "settings", None)).model,
                  "local": True}
        self.resolved["speech"] = config
        self._say("transcribing", f"Transcribing narration · {config['provider']} · {config['model']}", 16)
        audio = self.media.get("analysis_audio") or ""
        if not audio or not Path(audio).is_file():
            audio_source = self.media.get("audio_source")
            if audio_source and Path(audio_source).is_file() and self.ffmpeg and self.ffmpeg.available:
                audio = str(extract_audio(audio_source, self.ffmpeg, work / "analysis_16k.wav",
                                          cancel_event=self._cancel_event))
                self.media["analysis_audio"] = audio
            else:
                audio = audio_source
        try:
            if self.transcribe_fn is not None:
                transcript = self.transcribe_fn(audio, float(self.media["duration"]))
            elif config.get("local") or is_local_provider(config.get("provider", "")):
                # Local Whisper: the audio never leaves this computer and no API
                # key is needed.  Never routed through the cloud providers below.
                transcript = self._transcribe_local(audio)
                self.local_transcription = True
            else:
                transcript = transcribe_with_audio(self.manager, config, self._key(config), audio,
                                                   float(self.media["duration"]), self._cancel)
        except MediaAnalysisError as exc:
            raise VoiceoverMotionError("transcribing", str(exc),
                                       "Check the speech provider, model and API key, then retry.") from exc
        except WhisperError as exc:
            raise VoiceoverMotionError("transcribing", str(exc),
                                       "Open Global AI Settings → Whisper, install dependencies and download the model.") from exc
        except Exception as exc:  # noqa: BLE001 - local provider failure
            raise VoiceoverMotionError(
                "transcribing", f"Local Whisper transcription failed: {exc}",
                "Open Global AI Settings → Whisper, verify the local model is installed, then retry.") from exc
        self._set_transcription(transcript)

    def _transcribe_local(self, audio: str) -> Dict:
        """Run the official Whisper model locally (in-process or via the bridge)."""
        settings = whisper_settings_from(getattr(self.manager, "settings", None))
        status = lwp.detect_status(settings, getattr(self.ffmpeg, "ffmpeg", "") if self.ffmpeg else "")
        if not settings.enabled:
            raise WhisperError("Local Whisper is disabled in global Whisper settings.")
        if not status.package_installed:
            raise WhisperError(status.problem or
                               "The official OpenAI Whisper package is not installed. Open Global AI Settings → Whisper "
                               "and install dependencies.")

        def on_progress(message: str, processed: float, total: float) -> None:
            if self._cancel:
                return
            detail = message
            pct = 20
            if total > 0:
                detail = f"{message} · {processed:.1f}s / {total:.1f}s processed"
                pct = 16 + int(14 * min(1.0, max(0.0, processed / total)))
            self._say("transcribing", f"Local Whisper · {detail}", pct)

        # Guided by the status: the separate environment wins only when it is the
        # interpreter that actually has Whisper (never half-installed).
        use_bridge = status.environment == "separate"
        if use_bridge:
            payload = lwp.bridge_transcribe(settings, audio, status, on_progress=on_progress,
                                            cancel=self._cancel_event)
        else:
            payload = lwp.transcribe_file(settings, audio, gpu_memory_mb=status.gpu_memory_mb,
                                          cuda_available=status.cuda_available,
                                          on_progress=on_progress, cancel=self._cancel_event)
        if self._cancel:
            raise VoiceoverMotionError("transcribing", "Transcription cancelled.")
        language = payload.get("language_name") or payload.get("language") or "und"
        self._say("transcribing", f"Local Whisper transcribed on {payload.get('device', 'cpu')} "
                  f"· language {language} · {len(payload.get('segments') or [])} segment(s)", 30)
        return payload

    def _language_ai_fn(self):
        """Optional AI helper for Hinglish conversion & English semantic translation."""
        if self.manager is None:
            return None
        try:
            config = self._resolve("planning")
            key = self._key(config)
            if not key and not config.get("base_url"):
                return None
        except Exception:  # noqa: BLE001 - offline/unconfigured tests use deterministic fallback
            return None
        return lambda sys_p, user_p: self.manager.generate(
            config["provider"], config["model"], sys_p, user_p,
            api_key=key or None, base_url=config.get("base_url", ""),
            stream=False, max_output_tokens=4096, cancel_event=self._cancel_event,
        )

    def _set_transcription(self, transcript: Dict) -> None:
        """Validate a transcript reply and derive Hinglish captions + English semantic text."""
        if not (transcript or {}).get("transcript", "").strip():
            raise VoiceoverMotionError("transcribing",
                                       "Local Whisper returned an empty transcript.",
                                       "Check that the file contains audible speech, then retry.")
        transcript["duration"] = float(self.media["duration"])
        transcript["segments"] = normalized_segments(transcript)
        language = str(transcript.get("language") or "und")
        for index, segment in enumerate(transcript["segments"], 1):
            segment["id"] = index
            segment["segment_id"] = index
            segment["language"] = str(segment.get("language") or segment.get("detected_language") or language)
            segment.setdefault("original_text", segment.get("text", ""))
            segment.setdefault("detected_language", segment["language"])
        transcript["language"] = language
        ai_fn = self._language_ai_fn()
        self._say("transcribing", "Converting captions to Hinglish…", 30)
        self.hinglish_segments = to_hinglish_captions(transcript["segments"], language, ai_fn=ai_fn)
        self._say("transcribing", "Preparing English semantic transcript…", 31)
        self.semantic_segments = to_english_semantic_transcript(transcript["segments"], language, ai_fn=ai_fn)
        transcript["hinglish_captions"] = list(self.hinglish_segments)
        transcript["english_semantic_transcript"] = list(self.semantic_segments)
        self.transcription = transcript
        # Caption lines use Roman-script Hinglish while preserving exact Whisper timing.
        caption_source = self.hinglish_segments or transcript["segments"]
        self.captions = captions_from_segments(caption_source,
                                               float(self.media["duration"]),
                                               transcript.get("language", "und"),
                                               words=transcript.get("words") or [])
        language = transcript.get("language_name") or transcript.get("language") or "und"
        self._say("transcribing", f"Narration transcribed · language {language} · "
                  f"{len(transcript['segments'])} segment(s) · {len(self.captions)} caption line(s)", 31)

    def apply_transcript_corrections(self, corrections: Dict) -> None:
        """Apply user corrections of the transcript (text and/or start-end timing)."""
        duration = float(self.media.get("duration") or 0.0)
        segments = []
        for index, segment in enumerate(self.transcription.get("segments") or []):
            entry = (corrections or {}).get(str(index), (corrections or {}).get(index))
            segment = dict(segment)
            if isinstance(entry, dict):
                if entry.get("text") is not None and str(entry["text"]).strip():
                    segment["text"] = str(entry["text"]).strip()
                for key in ("start", "end"):
                    if entry.get(key) is not None:
                        try:
                            val = max(0.0, float(entry[key]))
                            if duration > 0:
                                val = min(duration, val)
                            segment[key] = round(val, 3)
                        except (TypeError, ValueError):
                            pass
                if float(segment.get("end", 0)) <= float(segment.get("start", 0)):
                    segment["end"] = round(float(segment.get("start", 0)) + 0.1, 3)
            elif entry is not None and str(entry).strip():
                segment["text"] = str(entry).strip()
            segments.append(segment)
        self.transcription["segments"] = segments
        self.transcription["transcript"] = " ".join(s["text"] for s in segments)
        self.captions = captions_from_segments(segments, duration,
                                               self.transcription.get("language", "und"))

    # ------------------------------------------------------------------
    # Stage 3: video understanding
    # ------------------------------------------------------------------
    def _understand(self, work: Path) -> None:
        if self.skip_analysis or not self.media.get("is_video"):
            self._note("understanding", "No video uploaded · visual analysis skipped")
            return
        if self.understanding is not None and getattr(self.understanding, "observations", None):
            self._note("understanding", f"Video already analysed · {self.understanding.summary()}")
            return
        config = None
        vision_fn = self.vision_fn
        try:
            config = self._resolve("vision")
        except VoiceoverMotionError as exc:
            self.notes.append(f"Vision analysis uses local frames only: {exc}")
            config = None
        if config is not None and vision_fn is None:
            supports_images = getattr(self.manager, "supports_images", lambda _p: True)
            if not supports_images(config["provider"]):
                self._note("understanding", "Global provider is not vision-capable · local frames and face tracking only",
                           ok=False)
                config = None
            if config is not None:
                model = config["model"]
                provider = config["provider"]
                key = self._key(config)
                base = config.get("base_url", "")

                def vision_fn(system_prompt, user_prompt, images):  # noqa: E306
                    return self.manager.generate(
                        provider, model, system_prompt, user_prompt, api_key=key or None,
                        base_url=base, stream=False, images=images,
                        max_output_tokens=int(config.get("options", {}).get("max_tokens") or 4096))
        if config is None:
            self._note("understanding", "Vision provider not configured · local frames + faces only",
                       ok=False)
        self._say("understanding", "Extracting frames, detecting scene changes and tracking faces…", 34)
        understanding = analyze_video(
            self.media["video_path"], self.ffmpeg, float(self.media["duration"]), str(work / "video"),
            windows=plan_windows(self.transcription.get("segments") or [],
                                 float(self.media.get("duration") or 0.0),
                                 self.media.get("silence_regions") or [], self.captions),
            vision_generate=vision_fn,
            language=self.transcription.get("language", ""), progress=lambda m: self._say(
                "understanding", m, 38))
        if config is not None:
            understanding.provider, understanding.model = config["provider"], config["model"]
        # Provider-reported faces are used when the local detector found none.
        if understanding.face_tracks.is_empty():
            observations = face_regions_from_observations(understanding)
            if observations:
                understanding.face_tracks = track_faces(observations, detector="vision",
                                                        interval=0.0)
        if self.options.face_protection and understanding.face_tracks.is_empty() \
                and understanding.observations:
            conservative = [
                (t, [rect]) for t, rect in conservative_fallback(0.0, float(self.media["duration"]))
            ]
            understanding.face_tracks = track_faces(conservative, detector="conservative", interval=0.0)
            understanding.notes.append("Face tracking was uncertain; a conservative centre region "
                                       "is protected.")
        self.understanding = understanding
        self._say("understanding", f"Video analysed · {understanding.summary()}", 45)

    # ------------------------------------------------------------------
    # Stage 4: scene planning
    # ------------------------------------------------------------------
    def _plan(self, work: Path) -> None:
        if self.plan and self._previous:
            self._note("planning", f"Scene plan kept · {len(self.plan)} scene(s)")
            return
        self.plan = []
        duration = float(self.media.get("duration") or 0.0)
        language = self.transcription.get("language", "und")
        captions_enabled = bool(self.options.generate_captions)
        windows = plan_windows(self.transcription.get("segments") or [], duration,
                               self.media.get("silence_regions") or [], self.captions,
                               getattr(self.understanding, "scene_changes", []) or [])
        if not windows:
            raise VoiceoverMotionError("planning", "No timeline window could be created from the "
                                                   "narration.")
        comp = composition_plan(self.options, bool(self.media.get("is_video")))
        self._say("planning", f"Timeline · {len(windows)} scene(s) covering {duration:.1f}s", 47)
        config = None
        try:
            config = self._resolve("planning")
        except VoiceoverMotionError as exc:
            self.notes.append(str(exc))
        plan_prompt = build_plan_prompt(windows, duration, language, captions_enabled,
                                        self.understanding, self.options,
                                        self.preset.name if captions_enabled else "",
                                        self.asset_block, comp["composition"],
                                        semantic_segments=self.semantic_segments)
        plan = None
        if config is None and self.plan_fn is None:
            raise VoiceoverMotionError(
                "planning", "The global AI provider is not configured for scene planning.",
                "Open Global AI Settings and configure the selected provider, model and credentials.")
        plan = self._plan_batches(windows, duration, plan_prompt, config)
        if plan is None:
            raise VoiceoverMotionError(
                "planning", "The scene planner failed to return a valid plan after retry.",
                "The transcript and video analysis are retained; retry after checking the global AI provider.")
        self.plan = plan
        # The user prompt is derived automatically from the actual transcript,
        # observed video frames, planned visual beats and all output controls.
        self.prompt = ""
        problems = plan_problems(plan, duration)
        if problems:
            self.notes.extend(problems)
        self._say("planning", f"Scene plan ready · {len(plan)} scene(s) · one per narration segment"
                  + ("" if not problems else f" · {len(problems)} timing note(s)"), 59)

    def _plan_batches(self, windows, duration, plan_prompt, config):
        """Ask the planning provider batch by batch; None when every batch failed."""
        from core.auto_motion import plan_batches

        language = self.transcription.get("language", "und")
        rows: List = []
        failures = 0
        batches = plan_batches(windows)
        for index, batch in enumerate(batches, 1):
            if self._stop():
                return None
            self._say("planning", f"Planning scenes · batch {index} of {len(batches)}", 50)
            prompt = plan_prompt if len(batches) == 1 else build_plan_prompt(
                batch, duration, language, self.options.generate_captions, self.understanding,
                self.options, self.preset.name, self.asset_block,
                composition_plan(self.options, bool(self.media.get("is_video")))["composition"],
                semantic_segments=self.semantic_segments)
            reply = None
            for attempt in range(2):
                try:
                    reply = self._plan_reply(config, prompt)
                    break
                except Exception as exc:  # noqa: BLE001 - retried once, then reported
                    self._say("planning", f"Batch {index} failed (attempt {attempt + 1}): "
                                          f"{str(exc)[:180]}", 52)
            if reply is None:
                failures += 1
                continue
            try:
                rows.extend(parse_plan_reply(reply, batch, duration, self.options, self.preset,
                                             self.captions, self.understanding))
            except Exception as exc:  # noqa: BLE001 - invalid reply is reported
                failures += 1
                self._say("planning", f"Batch {index} reply rejected: {str(exc)[:180]}", 52)
        if failures and rows:
            # Ground the returned rows on the windows they belong to: a batch that
            # failed keeps a deterministic entry built from its own narration.
            have = {entry.start for entry in rows}
            missing = [w for w in windows if all(abs(w.start - start) > 0.01 for start in have)]
            if missing:
                rows.extend(deterministic_plan(missing, duration, self.captions, self.options,
                                               self.preset, self.understanding,
                                               reason="automatic fallback"))
                self.notes.append(f"{failures} planning batch(es) failed; those scenes use the "
                                  "deterministic plan.")
        if not rows:
            return None
        rows.sort(key=lambda entry: entry.start)
        for index, entry in enumerate(rows):
            entry.index = index
        return rows

    def _plan_reply(self, config, prompt: str) -> str:
        if self.plan_fn is not None:
            return self.plan_fn(plan_system_prompt(), prompt)
        options = (config or {}).get("options", {})
        return self.manager.generate(
            config["provider"], config["model"], plan_system_prompt(), prompt,
            api_key=self._key(config) or None, base_url=config.get("base_url", ""),
            stream=False, max_output_tokens=int(options.get("max_tokens") or 8192))

    # ------------------------------------------------------------------
    # Stage 5: automatic professional prompt
    # ------------------------------------------------------------------
    def _build_prompt(self) -> None:
        if self.prompt and self._previous:
            self._note("prompt", "Professional prompt kept from the approved plan")
            return
        self.prompt = ""
        media = dict(self.media, language=self.transcription.get("language", "und"))
        assets = self._selected_assets()
        self.prompt = build_professional_prompt(
            self.plan, media, self.options, self.preset, self.palette, self.understanding,
            assets=assets, semantic_segments=self.semantic_segments,
            hinglish_segments=self.hinglish_segments)
        transcript_lines = [
            f"{float(segment.get('start') or 0):.3f}–{float(segment.get('end') or 0):.3f}s "
            f"[{segment.get('detected_language') or media.get('language', 'und')}] "
            f"{segment.get('original_text') or segment.get('text') or ''}"
            for segment in self.transcription.get("segments") or []]
        self.prompt += ("\n\nCOMPLETE TIMESTAMPED TRANSCRIPT (authoritative):\n"
                        + ("\n".join(transcript_lines) or "(no speech segments)")
                        + "\n\nEXACT ANIMATION SCHEDULE: Every planned visual starts and ends at its "
                          "listed media timestamp. Drive animation from source playback time, never "
                          "arbitrary sequential delays. Maintain separate graphic and caption layers; "
                          "allow only intentional, collision-free overlaps. Preserve exact source "
                          "dimensions, aspect ratio and full duration.")
        self._say("prompt", f"Professional motion prompt composed · {len(self.prompt)} characters"
                  " · editable", 62)

    def _selected_assets(self) -> List[str]:
        if not self.options.use_uploaded_assets or self.asset_registry is None:
            return []
        try:
            return [str(getattr(record, "filename", "")) for record in
                    (self.asset_registry.records or []) if getattr(record, "filename", "")][:20]
        except Exception:  # noqa: BLE001 - assets are optional context
            return []

    # ------------------------------------------------------------------
    # Stage 6: generation (existing pipeline)
    # ------------------------------------------------------------------
    def _generate(self, work: Path) -> None:
        if self.parent_folder is None:
            raise VoiceoverMotionError("generating", "No destination folder was selected.",
                                       "Choose an output folder for the project.")
        self._say("generating", "Building the editable motion-graphics document…", 66)
        planned = planned_from_plan(self.plan, self.width, self.height, self.fps, self.palette,
                                    join_sequences=self.join_sequences)
        source = None
        if composition_plan(self.options, bool(self.media.get("is_video")))["include_video"]:
            source = {
                "src": f"{MEDIA_DIR}/{SOURCE_VIDEO_NAME}",
                "kind": "video",
                "width": int(self.media.get("width") or 0),
                "height": int(self.media.get("height") or 0),
                "fit": "cover",
                "loop": False,
            }
        media_meta = dict(self.media, language=self.transcription.get("language", "und"))
        source_name = Path(self.media.get("audio_source") or self.video_path).name
        document = assemble_motion_document(
            planned, media_meta, self.options, self.preset, self.captions, self.understanding,
            palette=self.palette, source=source, width=self.width, height=self.height,
            fps=self.fps, summary=f"Voiceover to Motion · {source_name}")
        self.document = document
        details = _document_summary(document)
        self._say("generating", f"Editable scene document · {details}", 70)
        self._generate_with_existing_pipeline(work, document, media_meta)
        if self._stop():
            return
        self.stage_report.append({"stage": "generating", "ok": True,
                                  "message": f"Project written · {self.project_folder}"})

    def _generate_with_existing_pipeline(self, work: Path, document: Dict, media_meta: Dict) -> None:
        """Write the project through the existing pipeline (no provider call).

        The staged workflow has already produced (and validated) the scene
        document, so the writer is used directly: this is the same project shell,
        asset copy, config merge and reopen check the automatic workflow uses.
        """
        self._say("generating", f"Generating motion graphics · {STAGE_LABELS['code']}", 72)
        if self.generate_fn is not None:
            self.resolved["code"] = {"provider": "injected", "model": "local", "base_url": "",
                                     "enabled": True, "options": {}}
            try:
                reply = self.generate_fn(_code_prompt_system(), _code_prompt_user(self))
                if str(reply or "").strip():
                    hf_parsed = self._try_parse_hyperframes_ai(reply)
                    if hf_parsed:
                        self.hyperframes_ai_files = hf_parsed
                    else:
                        review = review_code_reply(reply, document)
                        if review["applied"]:
                            self.generated_code_project = review.get("project")
                        self.notes.extend(review["notes"])
            except Exception as exc:  # noqa: BLE001 - reported, the HyperFrames scene builders stay intact
                self.notes.append(f"Injected generation returned no usable code: {str(exc)[:200]}")
        else:
            self._generate_code(document)
        if self._stop():
            return
        from workers.auto_motion_worker import AutoMotionWorker

        writer = AutoMotionWorker(
            self.manager, "staged", "staged", "", self.media.get("audio_source", ""),
            self.parent_folder, project_name=self.project_name, ffmpeg=self.ffmpeg,
            captions_enabled=bool(self.options.generate_captions),
            asset_block=self.asset_block if self.options.use_uploaded_assets else "",
            asset_registry=self.asset_registry if self.options.use_uploaded_assets else None,
            width=self.width, height=self.height, fps=self.fps, palette=self.palette,
            rules_enabled=self.motion_rules_enabled,
            motion_rules_enabled=self.motion_rules_enabled)
        writer.media = dict(media_meta)
        writer.transcription = dict(self.transcription)
        writer.captions = self.captions
        writer.document = document
        payloads: List[dict] = []
        errors: List[tuple] = []
        writer.result.connect(payloads.append)
        writer.error.connect(lambda stage, message: errors.append((stage, message)))
        writer._write_project(work)   # synchronous: preserves media + scene_objects.json sidecar
        if errors:
            stage, message = errors[0]
            raise VoiceoverMotionError("generating", f"{stage}: {message}",
                                       "The completed analysis and plan are kept; retry generation.")
        if not payloads:
            raise VoiceoverMotionError("generating", "The project generation produced no result.")
        payload = payloads[0]
        self.project_folder = Path(payload.get("folder") or "")
        self.document = payload.get("document") or document
        self._build_hyperframes_workspace(self.project_folder, self.document)

    def _try_parse_hyperframes_ai(self, raw: str) -> Dict[str, str]:
        from core.hyperframes import parse_hyperframes_reply  # noqa: PLC0415

        try:
            return parse_hyperframes_reply(
                raw, float(self.media.get("duration") or 0.0),
                self.width, self.height, self.fps,
            )
        except Exception:  # noqa: BLE001
            return {}

    def _validate_hyperframes_ai_stage(self, ai_files: Dict[str, str]) -> str:
        """Stage AI HyperFrames compositions briefly to run CLI lint & runtime checks."""
        from core.hyperframes import (  # noqa: PLC0415
            build_hyperframes_project,
            detect_hyperframes_status,
            run_hyperframes_check,
        )

        status = detect_hyperframes_status()
        if not status.available:
            return ""
        duration = float(self.media.get("duration") or 0.0)
        assets = self._selected_assets()
        with tempfile.TemporaryDirectory(prefix="mf_hf_val_") as tmp_dir:
            if self.options.use_uploaded_assets and self.asset_registry is not None and getattr(self.asset_registry, "root", None):
                src_root = Path(self.asset_registry.root)
                for sub in ("assets/images", "assets/logos"):
                    sdir = src_root / sub
                    if sdir.is_dir():
                        shutil.copytree(sdir, Path(tmp_dir) / sub, dirs_exist_ok=True)
            build_hyperframes_project(
                Path(tmp_dir), self.plan, self.captions, self.semantic_segments,
                self.options, self.preset, self.palette,
                self.width, self.height, self.fps, duration,
                source_video_rel="", understanding=self.understanding,
                ai_files=ai_files, assets=assets,
            )
            chk = run_hyperframes_check(Path(tmp_dir), samples=2, timeout=45, cancel_event=self._cancel_event)
        if chk.get("skipped") or chk.get("ok"):
            return ""
        errs = (chk.get("lint_errors") or []) + (chk.get("runtime_errors") or [])
        return "; ".join(errs[:3]) or "HyperFrames lint/runtime check failed"

    def _build_hyperframes_workspace(self, folder: Path, document: Dict) -> None:
        """Build & validate the isolated HyperFrames composition inside ``folder``."""
        from core.hyperframes import build_hyperframes_project, run_hyperframes_check  # noqa: PLC0415

        self._say("generating", "Building HyperFrames compositions & animations…", 84)
        source_rel = str(((document or {}).get("source") or {}).get("src") or "")
        duration = float(self.media.get("duration") or document.get("duration") or 0.0)
        assets = self._selected_assets()
        written = build_hyperframes_project(
            folder, self.plan, self.captions, self.semantic_segments,
            self.options, self.preset, self.palette,
            self.width, self.height, self.fps, duration,
            source_video_rel=source_rel, understanding=self.understanding,
            ai_files=self.hyperframes_ai_files or None, assets=assets,
        )
        # Validate with HyperFrames check; if custom AI sub-compositions fail linting,
        # cleanly rebuild using deterministic HyperFrames templates and record a note.
        if self.hyperframes_ai_files:
            chk = run_hyperframes_check(folder, samples=3, timeout=60, cancel_event=self._cancel_event)
            if not chk.get("skipped") and not chk.get("ok"):
                err_msg = "; ".join((chk.get("lint_errors") or chk.get("runtime_errors") or ["check failed"])[:3])
                self.notes.append(f"AI HyperFrames sub-compositions replaced with verified templates ({err_msg})")
                self.hyperframes_ai_files = {}
                written = build_hyperframes_project(
                    folder, self.plan, self.captions, self.semantic_segments,
                    self.options, self.preset, self.palette,
                    self.width, self.height, self.fps, duration,
                    source_video_rel=source_rel, understanding=self.understanding,
                    ai_files=None, assets=assets,
                )
        self.hyperframes_files = dict(written)
        cfg_path = Path(folder) / "motionforge.json"
        if cfg_path.is_file():
            try:
                cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                cfg = {}
            cfg["vo2m_engine"] = "hyperframes"
            cfg["hyperframes_license"] = "Apache-2.0"
            self._atomic_write_text(cfg_path, json.dumps(cfg, indent=2, ensure_ascii=False) + "\n")

    def _generate_code(self, document: Dict) -> None:
        """Ask the globally configured code provider; validate with bounded AI repair."""
        try:
            code = self._resolve("code")
        except VoiceoverMotionError as exc:
            raise VoiceoverMotionError(
                "generating", str(exc),
                "Open Global AI Settings and configure the globally selected provider/model and credentials.") from exc
        generation_error = None
        repair_feedback = ""
        base_user_prompt = _code_prompt_user(self)
        for attempt in range(3):
            if self._cancel:
                raise VoiceoverMotionError("generating", "Generation cancelled.")
            user_prompt = base_user_prompt
            if repair_feedback:
                user_prompt += (
                    "\n\nREPAIR REQUIRED (fix every issue below without changing planned timing, "
                    "language, or canvas dimensions):\n" + repair_feedback
                )
            try:
                reply = self.manager.generate(
                    code["provider"], code["model"], _code_prompt_system(), user_prompt,
                    api_key=self._key(code) or None, base_url=code.get("base_url", ""),
                    stream=False,
                    max_output_tokens=int(code.get("options", {}).get("max_tokens") or 16000),
                    cancel_event=self._cancel_event)
                hf_parsed = self._try_parse_hyperframes_ai(reply)
                if hf_parsed:
                    hf_err = self._validate_hyperframes_ai_stage(hf_parsed)
                    if hf_err:
                        raise ValueError(f"HyperFrames check failed: {hf_err}")
                    self.hyperframes_ai_files = hf_parsed
                    self.notes.append("AI returned HyperFrames sub-compositions validated against contract.")
                    self._say("generating", "Generated HyperFrames compositions validated", 75)
                    return
                review = review_code_reply(reply, document)
                if not review["applied"]:
                    raise ValueError("Generated response failed validation: " + "; ".join(review["notes"]))
                self.generated_code_project = review.get("project")
                self.notes.extend(review["notes"])
                self._say("generating", "Generated HTML/CSS/JS animation validated against the MotionForge timeline", 75)
                return
            except Exception as exc:  # noqa: BLE001 - bounded repair/retry
                generation_error = exc
                repair_feedback = str(exc)[:600]
                if attempt < 2:
                    self._say(
                        "generating",
                        f"Code generation check failed (attempt {attempt + 1}/3); requesting targeted repair: {str(exc)[:140]}",
                        74,
                    )
        raise VoiceoverMotionError(
            "generating", f"Code generation failed validation after repair attempts: {generation_error}",
            "No broken animation was kept. The transcript and scene plan remain available for retry.") from generation_error

    # ------------------------------------------------------------------
    # Stage 7: validation
    # ------------------------------------------------------------------
    def _validate(self, work: Path) -> None:
        self._say("validating", "Validating the project · scenes, captions and timing", 90)
        folder = self.project_folder
        if folder is None or not Path(folder).is_dir():
            raise VoiceoverMotionError("validating", "The generated project folder is missing.")
        document = load_document(Path(folder) / "scene_objects.json")
        if not isinstance(document, dict):
            raise VoiceoverMotionError("validating", "The project's scene document cannot be reopened.")
        structural = validate_document(document)
        duration = float(self.media.get("duration") or 0.0)
        timing = document_timing_problems(document, duration)
        overlaps = caption_overlap_problems(document)
        motion_only_leak = _motion_only_leak(document, self.options)
        overrun = _duration_overrun(document, duration)
        problems = list(dict.fromkeys(structural + timing + overlaps + motion_only_leak + overrun))
        self.document = document
        if problems:
            # Repair pass: the existing project validator reports actionable
            # problems; anything that changes pixels is regenerated instead.
            raise VoiceoverMotionError(
                "validating", "Generated project failed validation: " + "; ".join(problems[:4]),
                "The analysis and plan are kept. Retry to regenerate the project.")
        reopened = _reopen_check(Path(folder), self.options)
        self.notes.extend(reopened["notes"])
        self._say("validating", f"Project validated · {_document_summary(document)}", 96)
        timing_report = _timing_report(document, duration)
        self._persist_intermediates(folder)
        self._emit_result(folder, problems, timing_report, reopened["checks"], {})

    # ------------------------------------------------------------------
    def _transcript_json_payload(self) -> Dict:
        language = str(self.transcription.get("language") or "und")
        duration = round(float(self.media.get("duration") or self.transcription.get("duration") or 0.0), 3)
        segments = []
        for idx, segment in enumerate(self.transcription.get("segments") or [], 1):
            segments.append({
                "id": int(segment.get("id") or segment.get("segment_id") or idx),
                "start": round(float(segment.get("start") or 0.0), 3),
                "end": round(float(segment.get("end") or 0.0), 3),
                "text": str(segment.get("text") or ""),
                "language": str(segment.get("language") or segment.get("detected_language") or language),
            })
        return {
            "language": language,
            "duration": duration,
            "segments": segments,
            "hinglish_captions": [
                {
                    "id": int(s.get("id") or idx),
                    "start": round(float(s.get("start") or 0.0), 3),
                    "end": round(float(s.get("end") or 0.0), 3),
                    "text": str(s.get("text") or ""),
                }
                for idx, s in enumerate(self.hinglish_segments or [], 1)
            ],
            "english_semantic_transcript": [
                {
                    "id": int(s.get("id") or idx),
                    "start": round(float(s.get("start") or 0.0), 3),
                    "end": round(float(s.get("end") or 0.0), 3),
                    "text": str(s.get("text") or ""),
                }
                for idx, s in enumerate(self.semantic_segments or [], 1)
            ],
        }

    @staticmethod
    def _atomic_write_text(target: Path, content: str) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_suffix(target.suffix + ".tmp")
        temporary.write_text(content, encoding="utf-8", newline="\n")
        temporary.replace(target)

    def _persist_intermediates(self, folder: Path) -> None:
        "Persist root artifacts and the structured per-job workspace atomically."
        sanitized_media = {
            key: value for key, value in self.media.items()
            if key not in ("analysis_audio", "audio_source", "video_path", "voiceover_path")
        }
        artifacts = {
            "voiceover_transcript.json": self.transcription,
            "voiceover_scene_plan.json": plan_payload(self.plan),
            "voiceover_prompt.txt": self.prompt,
            "voiceover_generation.json": {
                "version": 1, "job_id": self.job_id,
                "options": self.options.to_dict(),
                "source_fingerprints": self._source_fingerprints,
                "providers": {stage: (self.resolved.get(stage) or {}).get("provider", "")
                              for stage in self.resolved},
                "stages": self.stage_report, "media": sanitized_media,
            },
        }
        for filename, payload in artifacts.items():
            target = Path(folder) / filename
            content = payload if isinstance(payload, str) else (json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
            self._atomic_write_text(target, content)

        job_dir = Path(folder) / "generations" / f"generation_{self.job_id}"
        self.generation_dir = job_dir
        (job_dir / "animation").mkdir(parents=True, exist_ok=True)
        (job_dir / "logs").mkdir(parents=True, exist_ok=True)
        (job_dir / "output").mkdir(parents=True, exist_ok=True)

        animation_files: List[str] = []
        code_project = self.generated_code_project
        anim_root = (job_dir / "animation").resolve()
        if code_project is not None and getattr(code_project, "files", None):
            for rel_name, file_text in code_project.files.items():
                rel_clean = str(rel_name).replace("\\", "/").lstrip("/")
                dest = (anim_root / rel_clean).resolve()
                if anim_root == dest or anim_root not in dest.parents:
                    continue
                self._atomic_write_text(dest, str(file_text))
                animation_files.append(rel_clean)
        for rel_name, file_text in (self.hyperframes_files or {}).items():
            rel_clean = str(rel_name).replace("\\", "/").lstrip("/")
            dest = (anim_root / rel_clean).resolve()
            if anim_root == dest or anim_root not in dest.parents:
                continue
            if not dest.exists():
                self._atomic_write_text(dest, str(file_text))
                animation_files.append(rel_clean)

        job_artifacts = {
            "transcript.json": self._transcript_json_payload(),
            "video_analysis.json": self.understanding.to_dict() if self.understanding else {},
            "scene_plan.json": plan_payload(self.plan),
            "generation_prompt.md": self.prompt,
            "generation_metadata.json": {
                "job_id": self.job_id,
                "status": "Completed",
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "duration": float(self.media.get("duration") or 0.0),
                "width": self.width,
                "height": self.height,
                "fps": self.fps,
                "options": self.options.to_dict(),
                "providers": {stage: (self.resolved.get(stage) or {}).get("provider", "")
                              for stage in self.resolved},
                "animation_files": sorted(animation_files),
                "source_fingerprints": self._source_fingerprints,
                "media": sanitized_media,
            },
            "logs/generation.log": "\n".join(self._job_logs) + ("\n" if self._job_logs else ""),
        }
        for rel_path, payload in job_artifacts.items():
            target = job_dir / rel_path
            content = payload if isinstance(payload, str) else (json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
            self._atomic_write_text(target, content)

    def _emit_result(self, folder, problems, timing, checks, extra: dict) -> None:
        self.job_status = JOB_STATE_LABELS["ready"]
        language = self.transcription.get("language_name") or self.transcription.get("language")
        anim_files = sorted(getattr(self.generated_code_project, "files", {}) or {})
        payload = {
            "job_id": self.job_id,
            "job_status": self.job_status,
            "vo2m_engine": "hyperframes",
            "generation_dir": str(self.generation_dir or ""),
            "animation_files": anim_files,
            "folder": str(folder or ""),
            "source_fingerprints": dict(self._source_fingerprints),
            "media": copy.deepcopy(self.media),
            "transcription": copy.deepcopy(self.transcription),
            "captions": caption_lines(self.captions),
            "captions_enabled": bool(self.options.generate_captions),
            "plan": plan_payload(self.plan),
            "prompt": self.prompt,
            "understanding": self.understanding.to_dict() if self.understanding else {},
            "timing": timing,
            "checks": checks,
            "warnings": list(dict.fromkeys(self.notes + option_warnings(
                self.options, bool(self.media.get("is_video")), bool(self.media.get("has_audio"))))),
            "options": self.options.to_dict(),
            "providers": {stage: (self.resolved.get(stage) or {}).get("provider", "")
                          for stage in self.resolved},
            "stage_report": list(self.stage_report),
            "media_hashes": dict(self.media_hashes),
            "document": self.document,
            "elapsed": round(time.perf_counter() - self.started_at, 2),
            "duration": float(self.media.get("duration") or 0.0),
            **extra,
        }
        self._say("ready", f"Ready for preview · {timing['scenes']} scene(s) · "
                  f"{timing['duration']:.1f}s · language {language}", 100)
        self.result.emit(payload)


# ---------------------------------------------------------------------------
# Helpers (pure functions where possible - used by the tests)
# ---------------------------------------------------------------------------
def transcribe_with_audio(manager, config: Dict, api_key: str, audio_path: str, duration: float,
                          cancel_event=None) -> Dict:
    """Transcribe with the configured cloud speech provider (Gemini audio understanding).

    The local Whisper provider never reaches this function: the worker routes it
    to :meth:`VoiceoverMotionWorker._transcribe_local` so no audio is uploaded.
    """
    return transcribe_with_gemini(manager, config["provider"], config["model"], api_key,
                                  config.get("base_url", ""), audio_path, duration,
                                  cancel_event=cancel_event)


def whisper_settings_from(settings) -> WhisperSettings:
    """The persisted local Whisper configuration (defaults when never saved)."""
    data = getattr(settings, "whisper", None) if settings is not None else None
    return WhisperSettings.from_dict(data)


def _code_prompt_system() -> str:
    from core.hyperframes import hyperframes_system_prompt  # noqa: PLC0415

    return hyperframes_system_prompt()


def _code_prompt_user(worker: "VoiceoverMotionWorker") -> str:
    """Automatic coding prompt enriched with HyperFrames composition structure."""
    from core.hyperframes import hyperframes_user_prompt  # noqa: PLC0415

    hf_prompt = hyperframes_user_prompt(
        worker.plan, dict(worker.media, language=worker.transcription.get("language", "und")),
        worker.options, worker.preset, worker.palette, worker.understanding,
        semantic_segments=worker.semantic_segments,
        hinglish_segments=worker.hinglish_segments,
        assets=worker._selected_assets(),
    )
    return worker.prompt + "\n\n" + hf_prompt


def review_code_reply(raw: str, document: Dict) -> Dict:
    """Inspect the code generator's reply against the plan (no second runtime).

    A reply is accepted only when it is an executable project whose duration and
    frame rate match the plan; otherwise the validated scene document is used and
    the reason is reported.  The document itself is never replaced by a flattened
    image or a pre-rendered video.
    """
    from core.ai.code_generator import parse_response

    notes: List[str] = []
    if not (raw or "").strip():
        return {"applied": False, "document": document, "notes": ["empty code reply"]}
    try:
        project = parse_response(raw)
    except Exception as exc:  # noqa: BLE001 - untrusted reply
        return {"applied": False, "document": document,
                "notes": [f"code reply rejected: {str(exc)[:200]}"]}
    if not project.files or not any(name.endswith((".html", ".htm")) for name in project.files):
        return {"applied": False, "document": document, "notes": ["code reply had no HTML entry"]}
    if abs(float(project.duration) - float(document["duration"])) > 0.25:
        return {"applied": False, "document": document,
                "notes": [f"code reply duration {project.duration}s does not match the plan "
                          f"{document['duration']}s"]}
    if abs(float(project.fps) - float(document["fps"])) > 0.01:
        return {"applied": False, "document": document,
                "notes": [f"code reply is {project.fps} fps, the plan is {document['fps']} fps"]}
    from core.ai.project_validator import validate_project
    try:
        warnings = validate_project(project)
    except Exception as exc:  # noqa: BLE001 - generated source is untrusted
        return {"applied": False, "document": document,
                "notes": [f"generated source validation failed: {str(exc)[:200]}"]}
    missing = []
    from html.parser import HTMLParser
    class _LocalRefs(HTMLParser):
        def handle_starttag(self, tag, attrs):
            for key, value in attrs:
                if key.lower() in ("src", "href") and value and not value.startswith(("#", "data:", "http://", "https://")):
                    missing.append(value.split("?", 1)[0])
    for name, content in project.files.items():
        if name.lower().endswith((".html", ".htm")):
            _LocalRefs().feed(content)
    for ref in missing:
        if ref not in project.files:
            return {"applied": False, "document": document,
                    "notes": [f"generated HTML references missing local file '{ref}'"]}
    notes.extend(warnings)
    notes.append("code reply is an HTML/CSS/JS project with matching duration, frame rate and validated local references")
    return {"applied": True, "document": document, "notes": notes, "project": project}


def _document_summary(document: Dict) -> str:
    scenes = document.get("scenes") or []
    objects = sum(len(scene.get("objects") or []) for scene in scenes)
    return f"{len(scenes)} scene(s) · {objects} object(s) · {float(document.get('duration') or 0):.1f}s"


def _timing_report(document: Dict, duration: float) -> Dict:
    scenes = document.get("scenes") or []
    covered = sum(float(scene.get("duration") or 0) for scene in scenes)
    gaps = []
    cursor = 0.0
    for scene in sorted(scenes, key=lambda s: s.get("start", 0)):
        start = float(scene.get("start") or 0)
        if start - cursor > 0.05:
            gaps.append((round(cursor, 3), round(start, 3)))
        cursor = start + float(scene.get("duration") or 0)
    if duration - cursor > 0.05:
        gaps.append((round(cursor, 3), round(duration, 3)))
    return {"duration": round(duration, 3), "covered": round(covered, 3), "scenes": len(scenes),
            "gaps": gaps, "complete": not gaps and abs(covered - duration) <= 0.15}


def _duration_overrun(document: Dict, duration: float) -> List[str]:
    """No scene may extend beyond the real media duration."""
    if duration <= 0:
        return []
    problems: List[str] = []
    for scene in document.get("scenes") or []:
        end = float(scene.get("start") or 0.0) + float(scene.get("duration") or 0.0)
        if end > duration + 0.15:
            problems.append(f"scene '{scene.get('name') or scene.get('id')}' ends at {end:.2f}s, "
                            f"beyond the media duration {duration:.2f}s")
    return problems


def _motion_only_leak(document: Dict, options: GenerationOptions) -> List[str]:
    """A motion-only project must not reference the original footage."""
    problems: List[str] = []
    if not options.motion_only:
        return problems
    if document.get("source"):
        problems.append("Motion Graphics Only but the document still has a video source")
    media = document.get("media") or {}
    if media.get("source_video") or media.get("source"):
        problems.append("Motion Graphics Only but the project still references the original video")
    return problems


def _reopen_check(folder: Path, options: GenerationOptions) -> Dict:
    """Reopen the written project the way the app does (config + document + entry)."""
    checks: List[Dict] = []
    notes: List[str] = []
    config_path = folder / "motionforge.json"
    entry_ok = False
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        notes.append(f"motionforge.json could not be read: {exc}")
        config = {}
    entry = str(config.get("entry") or "index.html")
    entry_ok = (folder / entry).is_file()
    checks.append({"check": "entry document", "ok": entry_ok})
    document_ok = (folder / "scene_objects.json").is_file()
    checks.append({"check": "scene document", "ok": document_ok})
    media = config.get("media") or {}
    if options.preserve_original_audio:
        audio_ok = bool(media.get("narration_audio")) and \
            (folder / str(media.get("narration_audio"))).is_file()
        checks.append({"check": "narration audio preserved", "ok": audio_ok})
        if not audio_ok:
            notes.append("the narration audio is missing from the project")
    if options.original_video_background and not options.motion_only:
        video_ok = bool(media.get("source_video")) and (folder / str(media.get("source_video"))).is_file()
        if media.get("kind") == "video":
            checks.append({"check": "original video preserved", "ok": video_ok})
            if not video_ok:
                notes.append("the original video is missing from the project")
    if not all(item["ok"] for item in checks):
        notes.append("some reopen checks failed; the project may need regeneration")
    return {"checks": checks, "notes": notes}
