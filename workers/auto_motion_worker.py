"""Auto Motion Graphics worker: media → analysis → scenes → project.

One background thread performs the complete automatic workflow inside the
existing AI generation architecture (same provider manager, same scene document,
same bundled runtime, same renderer).  Stages:

    analyze media → transcribe narration → (captions) → plan scenes
    → assemble scene document → validate → write project

Everything is reported through the existing ``progress`` / ``result`` / ``error``
signals so the AI Assistant panel can show real progress without blocking the
UI.  Intermediates that succeed (analysis, transcription, per-batch scenes) are
kept in the returned payload, so a failed batch can be retried on its own via
:meth:`AutoMotionWorker.retry_failed_batches` without restarting the workflow.
"""
from __future__ import annotations

import copy
import json
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Dict, List, Optional

from PySide6.QtCore import QThread, Signal

from core.auto_captions import build_captions, caption_summary
from core.auto_motion import (
    DEFAULT_PALETTE,
    AutoMotionPlanner,
    SceneWindow,
    assemble_document,
    build_scene_plan,
    document_problems,
    plan_scene_windows,
    scene_timing_report,
)
from core.media_analysis import (
    MediaAnalysisError,
    analyze_media,
    extract_audio_for_mux,
    normalized_segments,
    transcribe_with_gemini,
)
from core.scene_objects import load_document, save_document, summary_lines, validate_document
from core.voiceover_motion import unique_object_ids
from utils.logger import get_logger

log = get_logger("auto-motion")

MEDIA_DIR = "assets/media"
SOURCE_VIDEO_NAME = "source.mp4"
NARRATION_AUDIO_NAME = "narration.m4a"

STAGES = (
    "analyzing",
    "transcribing",
    "planning",
    "generating",
    "captions",
    "building",
    "validating",
    "ready",
)


class AutoMotionError(RuntimeError):
    """User-facing failure with a stage label and a recovery hint."""


class AutoMotionWorker(QThread):
    """Runs the complete automatic workflow in a background thread."""

    progress = Signal(str, str, int)     # stage, message, percent
    result = Signal(dict)                # outcome payload (see _emit_result)
    error = Signal(str, str)             # stage, message
    cancelled = Signal()

    def __init__(self, manager, provider: str, model: str, api_key: str, media_path: str,
                 parent_folder, project_name: str = "Auto Motion", ffmpeg=None,
                 base_url: str = "", captions_enabled: bool = True,
                 asset_block: str = "", asset_registry=None,
                 width: int = 1920, height: int = 1080, fps: int = 30,
                 palette: Optional[Dict[str, str]] = None,
                 rules_enabled: bool = True, motion_rules_enabled: bool = True,
                 previous: Optional[dict] = None, generate_fn=None,
                 transcribe_fn=None, parent=None):
        super().__init__(parent)
        self.manager = manager
        self.provider, self.model, self.api_key = provider, model, api_key
        self.base_url = base_url
        self.media_path = str(media_path)
        self.parent_folder = Path(parent_folder) if parent_folder else None
        self.project_name = project_name or "Auto Motion"
        self.ffmpeg = ffmpeg
        self.captions_enabled = bool(captions_enabled)
        self.asset_block = asset_block or ""
        self.asset_registry = asset_registry
        self.width, self.height, self.fps = int(width), int(height), int(fps or 30)
        self.palette = dict(palette or DEFAULT_PALETTE)
        self.rules_enabled = bool(rules_enabled)
        self.motion_rules_enabled = bool(motion_rules_enabled)
        self.generate_fn = generate_fn
        self.transcribe_fn = transcribe_fn
        self._previous = previous or {}
        self._cancel = False
        #: Everything resolved so far (kept for partial retry and reporting).
        self.media: Dict = dict(self._previous.get("media") or {})
        self.transcription: Dict = dict(self._previous.get("transcription") or {})
        self.captions = list(self._previous.get("captions") or [])
        self.windows: List[SceneWindow] = list(self._previous.get("windows") or [])
        self.planned: List = list(self._previous.get("planned") or [])
        self.document: Optional[Dict] = self._previous.get("document")
        self.project_folder: Optional[Path] = self._previous.get("project_folder")
        self.planner: Optional[AutoMotionPlanner] = None
        self.failures: List[Dict] = []
        self.started_at = time.perf_counter()

    # ------------------------------------------------------------------
    def cancel(self) -> None:
        self._cancel = True

    def _say(self, stage: str, message: str, percent: int = 0) -> None:
        self.progress.emit(stage, message, int(percent))

    def _stop(self) -> bool:
        """Return True when the run must abort (cancelled)."""
        if self._cancel:
            self.cancelled.emit()
            return True
        return False

    def _generate(self, system_prompt: str, user_prompt: str) -> str:
        if self.generate_fn is not None:
            return self.generate_fn(system_prompt, user_prompt)
        from core.ai.effort import profile as effort_profile
        cfg = effort_profile("Medium")
        return self.manager.generate(
            self.provider, self.model, system_prompt, user_prompt,
            on_chunk=None, cancel_event=None, api_key=self.api_key,
            base_url=self.base_url, stream=False,
            max_output_tokens=cfg.max_output_tokens)

    # ------------------------------------------------------------------
    def run(self) -> None:
        try:
            self._run_pipeline()
        except Exception as exc:  # noqa: BLE001 - one reportable failure
            if self._cancel:
                self.cancelled.emit()
                return
            stage = getattr(self, "_stage", "generating")
            if isinstance(exc, (MediaAnalysisError, AutoMotionError)):
                self.error.emit(stage, str(exc))
            else:
                self.error.emit(stage, f"{type(exc).__name__}: {exc}")
            log.warning("Auto Motion Graphics failed (%s): %s", stage, exc)

    def _run_pipeline(self) -> None:
        work = Path(tempfile.mkdtemp(prefix="mf-auto-"))
        self._work = work
        try:
            self._analyze(work)
            if self._stop():
                return
            self._transcribe(work)
            if self._stop():
                return
            self._build_captions()
            self._plan_scenes()
            if self._stop():
                return
            self._assemble()
            if self._stop():
                return
            self._write_project(work)
        finally:
            if not self._cancel:
                shutil.rmtree(work, ignore_errors=True)

    # ------------------------------------------------------------------
    def _analyze(self, work: Path) -> None:
        self._stage = "analyzing"
        if self.media.get("duration"):
            self._say("analyzing", "Media already analyzed · reusing analysis", 12)
            return
        self._say("analyzing", "Analyzing audio and video (FFprobe)…", 4)
        try:
            self.media = analyze_media(self.media_path, self.ffmpeg, work / "media")
        except MediaAnalysisError as exc:
            raise AutoMotionError(str(exc))
        detail = (f"{self.media['media_type'].title()} · {self.media['duration']:.1f}s"
                  f" · {self.media.get('audio_codec') or 'audio'}")
        if self.media.get("is_video"):
            detail += (f" · {self.media['width']}×{self.media['height']}"
                       f" @ {self.media['fps']:.0f}fps")
        if self.media.get("sample_rate"):
            detail += f" · {self.media['sample_rate']} Hz"
        silences = len(self.media.get("silence_regions") or [])
        self._say("analyzing", f"Media analyzed · {detail}"
                  + (f" · {silences} pause region(s)" if silences else ""), 12)

    def _transcribe(self, work: Path) -> None:
        self._stage = "transcribing"
        if self.transcription.get("transcript"):
            self._say("transcribing", "Narration already transcribed · reusing transcription", 26)
            return
        self._say("transcribing", "Transcribing narration and detecting language…", 16)
        audio = self.media.get("analysis_audio") or self.media.get("path")
        if not audio:
            raise AutoMotionError("No narration audio was found in the uploaded media.")
        try:
            if self.transcribe_fn is not None:
                transcript = self.transcribe_fn(audio, float(self.media["duration"]))
            else:
                transcript = transcribe_with_gemini(
                    self.manager, self.provider, self.model, self.api_key, self.base_url,
                    audio, float(self.media["duration"]))
        except MediaAnalysisError as exc:
            raise AutoMotionError(str(exc))
        except AutoMotionError as exc:
            raise AutoMotionError(str(exc))
        except Exception as exc:  # noqa: BLE001 - provider failure
            raise AutoMotionError(
                "Transcription failed: " + str(exc)
                + " — check the AI provider/key in AI Settings and retry; the media analysis "
                  "was kept.") from exc
        transcript["duration"] = float(self.media["duration"])
        transcript["segments"] = normalized_segments(transcript)
        self.transcription = transcript
        language = transcript.get("language_name") or transcript.get("language") or "und"
        words = len(transcript.get("words") or [])
        self._say("transcribing", f"Narration transcribed · language {language} · "
                  f"{len(transcript.get('segments') or [])} segment(s)"
                  + (f" · {words} word timestamp(s)" if words else ""), 26)

    def _build_captions(self) -> None:
        """Caption track (only when the toggle is ON; never affects analysis)."""
        analysis = dict(self.transcription, duration=self.media.get("duration", 0.0),
                        speech_regions=self.media.get("speech_regions") or [])
        self.captions = build_captions(analysis, enabled=self.captions_enabled)
        self._say("captions", caption_summary(self.captions, analysis.get("language", "")),
                  32 if self.captions_enabled else 30)

    # ------------------------------------------------------------------
    def _plan_scenes(self) -> None:
        self._stage = "generating"
        duration = float(self.media.get("duration") or 0.0)
        failures = list(self._previous.get("failed_windows") or [])
        if self.planned and not failures:
            # Already planned by the caller (Voiceover to Motion hands over a
            # reviewed plan): never re-plan, never call a provider again.
            self._say("planning", f"Scene plan already approved · {len(self.planned)} scene(s)", 34)
            return
        self.windows = plan_scene_windows(
            self.transcription.get("segments") or [], duration,
            self.media.get("silence_regions") or [], self.captions)
        self._say("planning", f"Scene plan · {len(self.windows)} scene(s) cover "
                  f"{duration:.1f}s of narration", 34)
        if failures:
            # Retry only the windows that failed: successful scenes are kept.
            retry = [w for w in self.windows if w.index in failures]
            if retry:
                self._say("generating", f"Retrying {len(retry)} failed scene(s) only", 36)
                planner = self._planner()
                replacement = planner.plan_batch(
                    retry, duration, self.transcription.get("language", "und"),
                    self.captions_enabled, self.captions,
                    self.transcription.get("transcript", ""), self.asset_block,
                    bool(self.media.get("is_video")))
                by_index = {item.window.index: item for item in replacement}
                self.planned = [by_index.get(item.window.index, item) for item in self.planned]
                self.failures = planner.failures
                return
        planner = self._planner()
        self._say("generating", "Generating motion graphics for every narration segment…", 40)
        self.planned = planner.plan(
            self.windows, duration, self.transcription.get("language", "und"),
            self.captions_enabled, self.captions,
            self.transcription.get("transcript", ""), self.asset_block,
            bool(self.media.get("is_video")))
        self.failures = planner.failures

    def _planner(self) -> AutoMotionPlanner:
        if self.planner is None:
            self.planner = AutoMotionPlanner(
                self._generate, self.width, self.height, self.fps, self.palette,
                progress=lambda message: self._say("generating", message, 42))
        return self.planner

    # ------------------------------------------------------------------
    def _assemble(self) -> None:
        self._stage = "building"
        duration = float(self.media.get("duration") or 0.0)
        source = None
        if self.media.get("is_video"):
            source = {
                "src": f"{MEDIA_DIR}/{SOURCE_VIDEO_NAME}",
                "kind": "video",
                "width": int(self.media.get("width") or 0),
                "height": int(self.media.get("height") or 0),
                "fit": "cover",
                "loop": False,
            }
        self.document = assemble_document(
            self.planned, self.width, self.height, self.fps, duration,
            language=self.transcription.get("language", "und"),
            captions=self.captions, captions_enabled=self.captions_enabled,
            source=source, palette=self.palette,
            summary=f"Automatic motion graphics for {Path(self.media_path).name}")
        self._say("building", f"Building project · {len(self.planned)} scene(s), "
                  f"{sum(len(s.get('objects') or []) for s in self.document['scenes'])} object(s)",
                  70)

    def _write_project(self, work: Path) -> None:
        """Write the scene document + project files (staged pipeline entry point)."""
        self._stage = "validating"
        document = copy.deepcopy(self.document)
        # One document-wide id namespace: the written document never holds a
        # duplicate id (impossible to address in the Control Panel / editor).
        renamed = unique_object_ids(document)
        if renamed:
            self._say("validating", f"Normalised {renamed} duplicate object id(s)", 77)
        self.document = document
        problems = document_problems(document)
        structural = validate_document(document)
        if structural:
            raise AutoMotionError("The generated scene document is invalid: "
                                  + "; ".join(structural[:4]))
        self._say("validating", "Validating scenes · timing, objects and language", 78)
        self._write_project_files(work, problems)

    def _write_project_files(self, work: Path, problems: List[str]) -> None:
        """Write the validated document as an Editable Scene Objects project."""
        if self.parent_folder is None and self.project_folder is None:
            raise AutoMotionError("No destination folder was selected for the project.")
        from core.ai.code_generator import parse_editable_scene_response
        from core.ai.project_generator import write_project
        from core.ai.project_validator import validate_project

        document = copy.deepcopy(self.document)
        project = parse_editable_scene_response(
            "", self.width, self.height, float(self.document["duration"]), self.fps,
            document=document)
        # The runtime reads only scenes/canvas/palette, so its normalised copy
        # drops the media block; the written document keeps it (the project needs
        # to know about its footage, narration audio and caption state).
        written = copy.deepcopy(project.scene_document or document)
        for key in ("media", "source", "summary"):
            value = self.document.get(key)
            if isinstance(value, dict) and value:
                written[key] = copy.deepcopy(value)
            elif isinstance(value, str) and value:
                written[key] = value
        project.scene_document = written
        self.document = written
        project.files["scene_objects.json"] = json.dumps(written, indent=1, ensure_ascii=False) + "\n"
        binary: Dict[str, bytes] = {}
        media_meta: Dict = {
            "auto_motion_graphics": True,
            "source": {
                "filename": Path(self.media_path).name,
                "kind": self.media.get("media_type", "audio"),
                "duration": float(self.media.get("duration") or 0.0),
                "width": int(self.media.get("width") or 0),
                "height": int(self.media.get("height") or 0),
                "fps": float(self.media.get("fps") or 0.0),
            },
            "language": self.transcription.get("language", "und"),
            "language_name": self.transcription.get("language_name", ""),
            "captions": bool(self.captions_enabled),
            "caption_count": len(self.captions),
            "narration_audio": "",
            "source_video": "",
        }
        try:
            video_source = self.media.get("video_path") or (
                self.media_path if self.media.get("is_video") else ""
            )
            audio_source = self.media.get("audio_source") or self.media_path
            if self.media.get("is_video") and written.get("source") and video_source:
                # Preserve the original footage inside the project (it is the
                # stage background the scene overlays are designed for).
                target = Path(video_source)
                if target.is_file():
                    if target.suffix.lower() == ".mp4":
                        binary[f"{MEDIA_DIR}/{SOURCE_VIDEO_NAME}"] = target.read_bytes()
                        media_meta["source_video"] = f"{MEDIA_DIR}/{SOURCE_VIDEO_NAME}"
                    elif self.ffmpeg and getattr(self.ffmpeg, "ffmpeg", ""):
                        remuxed = work / SOURCE_VIDEO_NAME
                        res = subprocess.run(
                            [
                                self.ffmpeg.ffmpeg, "-y", "-v", "error", "-i", str(target),
                                "-c:v", "copy", "-an", str(remuxed),
                            ],
                            capture_output=True,
                            text=True,
                            encoding="utf-8",
                            errors="replace",
                            timeout=120,
                            check=False,
                        )
                        if res.returncode == 0 and remuxed.is_file():
                            binary[f"{MEDIA_DIR}/{SOURCE_VIDEO_NAME}"] = remuxed.read_bytes()
                            media_meta["source_video"] = f"{MEDIA_DIR}/{SOURCE_VIDEO_NAME}"
                        else:
                            ext = target.suffix.lower() or ".mp4"
                            binary[f"{MEDIA_DIR}/source{ext}"] = target.read_bytes()
                            media_meta["source_video"] = f"{MEDIA_DIR}/source{ext}"
                    else:
                        ext = target.suffix.lower() or ".mp4"
                        binary[f"{MEDIA_DIR}/source{ext}"] = target.read_bytes()
                        media_meta["source_video"] = f"{MEDIA_DIR}/source{ext}"
                    # Build a seekable VP8 WebM preview proxy for PySide6 QtWebEngineView
                    # (open-source QtWebEngine lacks proprietary H.264/MP4 decoders).
                    if self.ffmpeg and getattr(self.ffmpeg, "ffmpeg", ""):
                        preview_webm = work / "preview.webm"
                        enc_res = subprocess.run(
                            [
                                self.ffmpeg.ffmpeg, "-y", "-v", "error", "-i", str(target),
                                "-c:v", "libvpx", "-crf", "26", "-b:v", "1200k",
                                "-deadline", "realtime", "-cpu-used", "8", "-g", "15",
                                "-vf", "scale='min(720,iw)':'-2'", "-an", str(preview_webm),
                            ],
                            capture_output=True,
                            text=True,
                            encoding="utf-8",
                            errors="replace",
                            timeout=120,
                            check=False,
                        )
                        if enc_res.returncode == 0 and preview_webm.is_file() and preview_webm.stat().st_size > 0:
                            binary[f"{MEDIA_DIR}/preview.webm"] = preview_webm.read_bytes()
                            media_meta["preview_video"] = f"{MEDIA_DIR}/preview.webm"
            audio_is_video = bool(
                video_source
                and audio_source
                and Path(audio_source) == Path(video_source)
                and self.media.get("is_video")
            )
            narration = extract_audio_for_mux(
                audio_source, self.ffmpeg, work / NARRATION_AUDIO_NAME,
                video=audio_is_video, cancel_event=None)
            binary[f"{MEDIA_DIR}/{NARRATION_AUDIO_NAME}"] = Path(narration).read_bytes()
            media_meta["narration_audio"] = f"{MEDIA_DIR}/{NARRATION_AUDIO_NAME}"
        except Exception as exc:  # noqa: BLE001 - footage/audio copy is best effort
            self._say("building", f"Media copy warning: {exc}", 72)
        if binary:
            project.binary_files = binary
        # The document names the project-relative media it owns (the runtime
        # ignores these keys; the editor, export and reopen use them).
        media_block = written.setdefault("media", {})
        media_block.update({
            "narration_audio": media_meta.get("narration_audio", ""),
            "source_video": media_meta.get("source_video", ""),
            "kind": media_meta["source"]["kind"],
            "captions": bool(self.captions_enabled),
            "language": media_meta.get("language", "und"),
        })
        if media_meta.get("source_video") and written.get("source"):
            written["source"]["src"] = media_meta["source_video"]
            if media_meta.get("preview_video"):
                written["source"]["previewSrc"] = media_meta["preview_video"]
        project.files["scene_objects.json"] = json.dumps(written, indent=1, ensure_ascii=False) + "\n"
        project.media_meta = media_meta
        project.extra_config = {
            "media": media_meta,
            "auto_motion_graphics": True,
            "motion_rules_enabled": self.motion_rules_enabled,
        }
        project.scene_document = written
        project.motion_rules_enabled = self.motion_rules_enabled
        warnings = validate_project(project)
        for line in summary_lines(written)[:4]:
            self._say("validating", line, 82)
        self._say("building", "Creating the project files…", 86)
        if self.project_folder is not None and Path(self.project_folder).is_dir():
            folder = self._rewrite(Path(self.project_folder), project, written)
            write_warnings: List[str] = []
        else:
            folder, write_warnings = write_project(
                project, self.parent_folder, self.project_name,
                asset_registry=self.asset_registry)
        self.project_folder = Path(folder)
        if self.asset_registry is not None and self.asset_registry.root is not None:
            from core.ai.project_generator import copy_project_assets
            copy_project_assets(self.asset_registry.root, folder)
        warnings = list(dict.fromkeys(warnings + write_warnings + problems))
        # Reopen check: the written project must load as an editable scene.
        reopened = load_document(Path(folder) / "scene_objects.json")
        if not isinstance(reopened, dict):
            raise AutoMotionError("The project was written but its scene document cannot be "
                                  "reopened; nothing was lost, retry the build.")
        timing = scene_timing_report(self.planned, float(self.media.get("duration") or 0.0))
        # Report the document *as written*, including its media blocks.
        self._emit_result(copy.deepcopy(written), warnings, timing)

    def _rewrite(self, folder: Path, project, document: Dict) -> Path:
        """Rewrite an existing (previous attempt) project in place."""
        save_document(folder / "scene_objects.json", document)
        for name, text in project.files.items():
            if name in ("index.html", "mf_boot.js", "mf_scene_doc.js", "pixi.min.js"):
                target = folder / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, encoding="utf-8", newline="\n")
        for name, data in (project.binary_files or {}).items():
            target = folder / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        config_path = folder / "motionforge.json"
        try:
            config = json.loads(config_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            config = {}
        config.update(project.extra_config or {})
        config.update({"duration": document.get("duration", config.get("duration")),
                       "width": self.width, "height": self.height, "fps": self.fps,
                       "editable_scene_objects": True, "engine": "pixi2d",
                       "engine_settings": {"scene_document": "scene_objects.json"}})
        config_path.write_text(json.dumps(config, indent=2, ensure_ascii=False), encoding="utf-8")
        return folder

    # ------------------------------------------------------------------
    def _emit_result(self, document: Dict, warnings: List[str], timing: Dict) -> None:
        failed = [f["windows"] for f in self.failures]
        failed_indices = sorted({i for group in failed for i in group})
        # The runtime's normalised copy only knows scenes/canvas/palette; the
        # report always carries the media blocks the written project has.
        document = copy.deepcopy(document)
        for key in ("media", "source", "summary"):
            value = self.document.get(key) if isinstance(self.document, dict) else None
            if isinstance(value, dict) and value:
                document[key] = copy.deepcopy(value)
            elif isinstance(value, str) and value:
                document[key] = value
        payload = {
            "folder": str(self.project_folder),
            "document": document,
            "media": copy.deepcopy(self.media),
            "transcription": copy.deepcopy(self.transcription),
            "captions": [c.to_dict() for c in self.captions],
            "captions_enabled": self.captions_enabled,
            "scene_plan": build_scene_plan(self.planned),
            "timing": timing,
            "warnings": warnings,
            "failures": copy.deepcopy(self.failures),
            "failed_windows": failed_indices,
            "batch_reports": copy.deepcopy(self.planner.batch_reports) if self.planner else [],
            "narration_audio": (document.get("media") or {}).get("narration_audio", ""),
            "source_video": (document.get("media") or {}).get("source_video", ""),
            "duration": float(self.media.get("duration") or 0.0),
            "elapsed": round(time.perf_counter() - self.started_at, 2),
            # Kept so a failed scene can be retried without redoing the rest.
            "windows": self.windows,
            "planned": self.planned,
        }
        language = self.transcription.get("language_name") or self.transcription.get("language")
        self._say("ready", f"Ready for preview · {timing['scenes']} scene(s) · "
                  f"{timing['duration']:.1f}s · language {language}"
                  + ("" if timing["complete"] else " · timing check reported a gap"), 100)
        self.result.emit(payload)
