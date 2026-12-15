"""Render queue worker: captures frames and encodes videos off the GUI thread.

Pipeline per job (``services`` = ``core.frame_renderer`` / ``core.video_encoder``):

1. validate settings + output folder
2. launch Chromium (own Playwright instance), start the local HTTP server
3. prepare the animation timeline (freeze CSS/GSAP/media)
4. seek + screenshot each frame  ->  <temp>/f_%06d.png
5. FFmpeg encode from the frame sequence -> final video
6. FFprobe validation of the output
7. cleanup temp frames
"""
from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Dict, Optional

from PySide6.QtCore import QThread, Signal

from core.export_settings import ExportSettings
from core.render_queue import JobStatus, RenderJob
from utils import governor
from utils.ffmpeg_utils import FfmpegInfo, media_summary, probe_media
from utils.logger import get_logger

log = get_logger("render")


def frame_pct_of_job(speed_fps: float) -> float:
    """Share of the job time that a captured frame represents (0 when idle)."""
    return 0.0 if speed_fps <= 0 else 100.0


class RenderWorker(QThread):
    """Processes a list of render jobs sequentially inside one thread."""

    job_started = Signal(str)
    job_progress = Signal(str, float, int, int, float, object)  # id, pct, frame, total, speed, eta
    job_status = Signal(str, str, str)                         # id, status, message
    job_finished = Signal(str, bool, str)                      # id, ok, message
    job_output = Signal(str, str)                              # id, output path
    log_message = Signal(str)
    queue_done = Signal()
    #: frames done, total, capture fps, eta seconds, per-frame capture ms, capture share %
    frame_stats = Signal(int, int, float, object, float, float)

    def __init__(self, jobs, ffmpeg_info: FfmpegInfo, settings_channel: str = "", parent=None,
                 gpu: bool = False, cdp_capture: bool = True):
        super().__init__(parent)
        self.jobs = list(jobs)
        self.ff = ffmpeg_info
        self.channel = settings_channel
        self.gpu = bool(gpu)
        self.cdp_capture = bool(cdp_capture)
        self.encoder_used = ""
        self._renderer = None
        self._cancel_current = threading.Event()
        self._cancel_all = threading.Event()

    def renderer_snapshot(self):
        """Live renderer for the resource monitor (counters only, read-only)."""
        return self._renderer

    # ------------------------------------------------------------------
    def cancel_job(self, job_id: str) -> None:
        job = next((j for j in self.jobs if j.id == job_id), None)
        if job is not None and job.status == JobStatus.QUEUED:
            job.status = JobStatus.CANCELLED
            job.message = "Cancelled before start"
            self.job_status.emit(job.id, JobStatus.CANCELLED.value, "Cancelled before start")
        self._cancel_current.set()

    def cancel_all(self) -> None:
        self._cancel_all.set()
        self._cancel_current.set()

    # ------------------------------------------------------------------
    def run(self) -> None:  # noqa: C901 - orchestrates one job at a time
        for job in self.jobs:
            if self._cancel_all.is_set():
                if not job.status.finished:
                    job.status = JobStatus.CANCELLED
                    job.message = "Cancelled"
                    self.job_status.emit(job.id, job.status.value, job.message)
                continue
            if job.status == JobStatus.CANCELLED:
                continue
            self._cancel_current.clear()
            self._run_job(job)
        self.queue_done.emit()

    # ------------------------------------------------------------------
    def _run_job(self, job: RenderJob) -> None:
        from core import frame_renderer as fr
        from core import video_encoder as ve
        from core.render_profiler import RenderProfiler

        job.started = time.time()
        job.status = JobStatus.PREPARING
        job.message = "Preparing render"
        self.job_started.emit(job.id)
        self.job_status.emit(job.id, job.status.value, job.message)
        governor.apply_capture_env()

        frames_dir: Optional[Path] = None
        blend_dir: Optional[Path] = None
        renderer = None
        streamer: Optional[ve.StreamingEncoder] = None
        profiler: Optional[RenderProfiler] = None
        try:
            if not self.ff.available:
                raise RuntimeError("FFmpeg/FFprobe not found. Install FFmpeg or set its path in Settings.")

            settings: ExportSettings = job.settings
            job.output_path.parent.mkdir(parents=True, exist_ok=True)
            job.frames_dir = fr.make_temp_dir("frames_")
            frames_dir = job.frames_dir
            total_frames = max(1, int(round(settings.range_duration * settings.fps)))
            job.total_frames = total_frames
            mode_name = governor.normalized(getattr(settings, "perf_mode", "Balanced"))
            profiler = RenderProfiler(total_frames, settings.fps, settings.width, settings.height)
            log.info(
                "Render job %s: %sx%s@%sfps %.2fs (%d frames) mode=%s -> %s",
                job.id, settings.width, settings.height, settings.fps,
                settings.range_duration, total_frames, mode_name, job.output_path,
            )
            self.log_message.emit(
                f"Render mode: {mode_name} · settle {governor.settle_seconds(mode_name) * 1000:.0f} ms · "
                f"encoder quality {governor.effective_quality(settings, mode_name)}")

            # Layer 1 background video (when active in scene_objects.json): capture
            # transparent overlay PNGs (Layer 2 + Layer 3) and composite
            # over the original footage in FFmpeg so video quality/FPS/alpha match.
            bg_video_path = ""
            bg_video_fit = "cover"
            doc_path = job.project_root / "scene_objects.json"
            doc_json: Dict = {}
            if doc_path.is_file():
                from core.scene_objects import load_document  # noqa: PLC0415

                doc_json = load_document(doc_path) or {}
                src_block = doc_json.get("source") if isinstance(doc_json.get("source"), dict) else None
                src_rel = str((src_block or {}).get("src") or "").strip()
                if src_rel and settings.format != "PNG Sequence":
                    candidate = (job.project_root / src_rel).resolve()
                    if candidate.is_file() and candidate.is_relative_to(job.project_root.resolve()):
                        bg_video_path = str(candidate)
                        bg_video_fit = str((src_block or {}).get("fit") or "cover")

            doc_transparent = bool((doc_json.get("media") or {}).get("transparent")) or (
                str(doc_json.get("background") or "") == "transparent"
            )
            overlay_mode = bool(bg_video_path)
            capture_transparent = overlay_mode or (settings.transparent and settings.format == "PNG Sequence") or (
                doc_transparent and settings.format in ("PNG Sequence", "WebM")
            )

            plan_settings = settings.clone()
            if bg_video_path:
                plan_settings.background_video = bg_video_path
                plan_settings.background_fit = bg_video_fit
                self.log_message.emit(
                    f"Compositing transparent motion graphics over original video: {Path(bg_video_path).name}"
                )

            caption_rows: list = []
            if (getattr(plan_settings, "export_srt", False)
                    or getattr(plan_settings, "export_vtt", False)
                    or getattr(plan_settings, "burn_captions", False)):
                from core.caption_export import caption_rows_from_document, write_subtitles  # noqa: PLC0415
                from core.scene_objects import load_document  # noqa: PLC0415

                doc = doc_json or (load_document(doc_path) if doc_path.is_file() else {})
                caption_rows = caption_rows_from_document(doc or {})
                if getattr(plan_settings, "burn_captions", False) and caption_rows:
                    burn_srt = frames_dir / "_burn_captions.srt"
                    write_subtitles(caption_rows, burn_srt, "srt")
                    plan_settings.subtitles_path = str(burn_srt)
                    self.log_message.emit(
                        f"Burning {len(caption_rows)} caption(s) into exported video only (source untouched)."
                    )

            from core.hyperframes import (  # noqa: PLC0415
                detect_hyperframes_status,
                is_hyperframes_project,
                render_hyperframes_frames,
            )

            use_motion_blur = bool(getattr(settings, "motion_blur", False))
            shutter = fr.shutter_frames(settings.fps, motion_blur=use_motion_blur)
            can_stream_pipe = (
                settings.format != "PNG Sequence"
                and shutter <= 1
                and not bool(getattr(self, "_force_disk_frames", False))
            )

            used: Optional[ve.EncoderPlan] = None
            hf_status = detect_hyperframes_status() if is_hyperframes_project(job.project_root) else None
            if hf_status is not None and hf_status.available and not getattr(self, "_force_legacy_capture", False):
                can_stream_pipe = False
                job.status = JobStatus.RENDERING
                self.job_status.emit(job.id, job.status.value, "Rendering HyperFrames overlay")
                self.log_message.emit(
                    f"Voiceover to Motion · HyperFrames v{hf_status.version or '?'} "
                    f"(overlay_only={overlay_mode}, fps={settings.fps})"
                )
                started = time.time()

                def _on_hf_progress(done: int, total: int) -> None:
                    elapsed = max(1e-6, time.time() - started)
                    speed = done / elapsed
                    eta = (total - done) / speed if speed > 0 else None
                    job.current_frame = done
                    job.progress = done / max(1, total)
                    job.speed_fps = speed
                    job.eta_seconds = eta
                    self.job_progress.emit(job.id, job.progress, done, total, speed, eta)

                render_hyperframes_frames(
                    job.project_root,
                    frames_dir,
                    fps=settings.fps,
                    quality=mode_name,
                    overlay_only=overlay_mode,
                    on_progress=_on_hf_progress,
                    cancel_event=self._cancel_current,
                )
                profiler.add_stage("chromium_capture", time.time() - started)
            else:
                entry_target = job.entry
                if hf_status is not None and not hf_status.available:
                    self.log_message.emit(
                        f"HyperFrames CLI unavailable ({hf_status.reason}); rendering via Chromium fallback."
                    )
                renderer = fr.FrameRenderer(job.project_root, entry_target)
                src_w, src_h = settings.width, settings.height
                if str(getattr(settings, "source_canvas", "")):
                    try:
                        src_w, src_h = (int(v) for v in str(settings.source_canvas).lower().split("x"))
                    except ValueError:
                        src_w, src_h = settings.width, settings.height
                options = fr.RenderOptions(
                    width=settings.width,
                    height=settings.height,
                    fps=settings.fps,
                    duration=settings.duration,
                    start_time=settings.start_time,
                    end_time=settings.duration,
                    transparent=capture_transparent,
                    render_scale=settings.render_scale,
                    channel=self.channel,
                    frame_settle=governor.settle_seconds(mode_name),
                    gpu=self.gpu,
                    cdp_capture=self.cdp_capture,
                    perf_mode=mode_name,
                    source_width=src_w if (src_w, src_h) != (settings.width, settings.height) else 0,
                    source_height=src_h if (src_w, src_h) != (settings.width, settings.height) else 0,
                    composition=settings.composition or "fit",
                    background="transparent" if capture_transparent else "",
                    overlay_only=overlay_mode,
                    motion_blur=use_motion_blur,
                )
                t_start0 = time.perf_counter()
                renderer.start(options)
                profiler.add_stage("startup", time.perf_counter() - t_start0)
                self.log_message.emit(
                    f"Chromium ready · {job.project_root.name} · "
                    f"capture={'CDP' if renderer._cdp is not None else 'page.screenshot'}")
                self._renderer = renderer

                if can_stream_pipe:
                    stream_plan = ve.build_stream_encoder_plan(
                        plan_settings, self.ff, job.output_path, total_frames,
                        plan_settings.width * max(1, plan_settings.render_scale),
                        plan_settings.height * max(1, plan_settings.render_scale),
                    )
                    for note in stream_plan.notes:
                        self.log_message.emit(note)
                    profiler.encoder = stream_plan.description
                    profiler.hardware_accelerated = stream_plan.hardware
                    profiler.pipelined = True
                    used = stream_plan

                    def _stream_progress(_p: float) -> None:
                        pass

                    streamer = ve.StreamingEncoder(
                        stream_plan, total_frames, on_progress=_stream_progress,
                        cancel_event=self._cancel_current,
                    )
                    streamer.start()

                job.status = JobStatus.RENDERING
                self.job_status.emit(job.id, job.status.value, "Capturing frames")
                started = time.time()

                def on_frame(i: int, total: int, t: float) -> None:
                    elapsed = time.time() - started
                    done = i + 1
                    speed = done / elapsed if elapsed > 0 else 0.0
                    eta = (total - done) / speed if speed > 0 else None
                    job.current_frame = done
                    job.progress = done / max(1, total)
                    job.speed_fps = speed
                    job.eta_seconds = eta
                    self.job_progress.emit(job.id, job.progress, done, total, speed, eta)
                    counters = renderer._counters
                    shot_ms = float(counters.get("shot_ms", 0.0)) / max(1, counters.get("screenshots", done))
                    self.frame_stats.emit(done, total, speed, eta, shot_ms, frame_pct_of_job(speed))

                def on_control(info: Dict) -> None:
                    job.control_mode = info.get("mode", "")
                    self.job_status.emit(job.id, job.status.value, f"Control mode: {job.control_mode}")
                    if job.control_mode == "raf-replay":
                        self.log_message.emit(
                            "Note: project has no seekable timeline — using virtual-clock replay (approximate)."
                        )

                capture_dir = None if streamer is not None else frames_dir
                try:
                    cap_info = renderer.render_frames(
                        options, capture_dir, on_frame=on_frame,
                        cancel_event=self._cancel_current, on_control=on_control,
                        on_frame_bytes=(
                            (lambda _idx, data, s=streamer: s.write_frame(data))
                            if streamer is not None else None
                        ),
                    )
                except ve.EncodingError:
                    if streamer is not None and used is not None and used.hardware and not self._cancel_current.is_set():
                        # Hardware encoder failed mid-stream: abort pipe and retry cleanly with CPU fallback.
                        streamer.abort(wait=True)
                        streamer = None
                        can_stream_pipe = False
                        replaced = ve.hardware_fallback(settings, self.ff, used.description)
                        if replaced is None:
                            raise
                        cpu_enc, _hw, why = replaced
                        self.log_message.emit(f"Stream fallback: {why}")
                        plan_settings = plan_settings.clone()
                        plan_settings.use_nvenc = False
                        plan_settings.codec = cpu_enc
                        stream_plan = ve.build_stream_encoder_plan(
                            plan_settings, self.ff, job.output_path, total_frames,
                            plan_settings.width * max(1, plan_settings.render_scale),
                            plan_settings.height * max(1, plan_settings.render_scale),
                            force_encoder=cpu_enc,
                        )
                        used = stream_plan
                        profiler.encoder = stream_plan.description
                        profiler.hardware_accelerated = False
                        streamer = ve.StreamingEncoder(
                            stream_plan, total_frames, on_progress=lambda _p: None,
                            cancel_event=self._cancel_current,
                        )
                        streamer.start()
                        cap_info = renderer.render_frames(
                            options, None, on_frame=on_frame,
                            cancel_event=self._cancel_current, on_control=None,
                            on_frame_bytes=lambda _idx, data, s=streamer: s.write_frame(data),
                        )
                    else:
                        raise

                counters = dict(renderer._counters)
                cap_seconds = time.time() - started
                workers_used = int(cap_info.get("workers", 1) or 1)
                seek_sec = (counters.get("go_ms", 0.0) + counters.get("pin_ms", 0.0)) / 1000.0
                write_sec = (streamer.write_seconds if streamer is not None
                             else counters.get("write_ms", 0.0) / 1000.0)
                shot_cpu_sec = counters.get("shot_ms", 0.0) / 1000.0
                profiler.capture_workers = workers_used
                profiler.add_stage("frame_generation", seek_sec / max(1, workers_used))
                profiler.add_stage("chromium_capture", max(0.0, cap_seconds - (seek_sec / max(1, workers_used)) - (write_sec if streamer is None else 0.0)))
                profiler.add_stage("frame_writing", write_sec)
                profiler.sample_resources_once()

                self.log_message.emit(
                    f"Captured {total_frames} frames in {cap_seconds:.1f}s "
                    f"({total_frames / max(1e-6, cap_seconds):.2f} fps · workers={workers_used} · "
                    f"shot {shot_cpu_sec * 1000.0 / max(1, total_frames):.0f} ms, "
                    f"seek {counters.get('go_ms', 0.0) / max(1, total_frames):.1f} ms per frame)")
                renderer.stop()
                renderer = None
                self._renderer = None

            if self._cancel_current.is_set():
                raise fr.RenderCancelled()

            job.status = JobStatus.ENCODING
            job.progress = 0.0 if streamer is None else 0.95
            self.job_status.emit(job.id, job.status.value, "Encoding with FFmpeg")

            if streamer is not None:
                try:
                    streamer.finish()
                    profiler.add_stage("ffmpeg_encoding", max(streamer.encode_wait_seconds, streamer.write_seconds))
                finally:
                    streamer = None
                assert used is not None
                self.encoder_used = used.description
                job.message = used.description
            else:
                frames_source = frames_dir
                subs = ve.temporal_subsamples(frames_dir)
                if subs > 1:
                    tb0 = time.perf_counter()
                    blend_dir = fr.make_temp_dir("blend_")
                    self.log_message.emit(f"Motion blur: averaging {subs} samples per frame")
                    ve.run_encoder(
                        ve.motion_blur_plan(self.ff.ffmpeg, frames_dir, settings.fps, blend_dir,
                                            total_frames, subs),
                        total_frames, on_progress=lambda p: None, cancel_event=self._cancel_current,
                    )
                    profiler.add_stage("image_processing", time.perf_counter() - tb0)
                    frames_source = blend_dir

                plan = ve.build_encoder_plan(
                    plan_settings, self.ff, frames_source, job.output_path, total_frames,
                    plan_settings.width * max(1, plan_settings.render_scale),
                    plan_settings.height * max(1, plan_settings.render_scale),
                )
                for note in plan.notes:
                    self.log_message.emit(note)

                def _encoding_progress(p: float) -> None:
                    job.progress = p
                    self.job_progress.emit(job.id, p, total_frames, total_frames, 0.0, None)

                def _fallback(failed: str):
                    replaced = ve.hardware_fallback(settings, self.ff, failed)
                    if replaced is None:
                        return None
                    encoder, _hw, why = replaced
                    self.log_message.emit(why)
                    cpu_settings = plan_settings.clone()
                    cpu_settings.use_nvenc = False
                    cpu_settings.codec = encoder
                    return ve.build_encoder_plan(
                        cpu_settings, self.ff, frames_source, job.output_path, total_frames,
                        settings.width * max(1, settings.render_scale),
                        settings.height * max(1, settings.render_scale),
                        force_encoder=encoder,
                    )

                te0 = time.perf_counter()
                used = ve.run_encoder(plan, total_frames, on_progress=_encoding_progress,
                                      cancel_event=self._cancel_current, fallback=_fallback)
                profiler.add_stage("ffmpeg_encoding", time.perf_counter() - te0)
                profiler.encoder = used.description
                profiler.hardware_accelerated = used.hardware
                profiler.pipelined = False
                self.encoder_used = used.description
                job.message = used.description

            if caption_rows and settings.format != "PNG Sequence":
                from core.caption_export import write_subtitles  # noqa: PLC0415

                if getattr(settings, "export_srt", False):
                    srt_out = write_subtitles(caption_rows, job.output_path.with_suffix(".srt"), "srt")
                    self.log_message.emit(f"Exported SRT captions: {srt_out.name}")
                if getattr(settings, "export_vtt", False):
                    vtt_out = write_subtitles(caption_rows, job.output_path.with_suffix(".vtt"), "vtt")
                    self.log_message.emit(f"Exported VTT captions: {vtt_out.name}")

            job.status = JobStatus.COMPLETED
            job.progress = 1.0
            job.finished = time.time()
            job.eta_seconds = 0
            target = job.output_path
            out_bytes = target.stat().st_size if target.is_file() else 0
            if profiler is not None:
                if str(getattr(plan_settings, "audio_source", "") or "").strip() or (bg_video_path and settings.audio_enabled):
                    profiler.stage_notes["audio"] = "Audio muxed in single FFmpeg pass"
                perf_report = profiler.finalize(output_size_bytes=out_bytes)
                perf_text = perf_report.format_block()
                log.info("\n%s", perf_text)
                self.log_message.emit(perf_text)
                job.validation = self._validate(job, target)
                job.validation["performance"] = perf_text
                job.validation["avg_fps"] = round(perf_report.average_render_fps, 2)
                job.validation["capture_fps"] = round(perf_report.capture_fps, 2)
                job.validation["encoding_fps"] = round(perf_report.encoding_fps, 2)
            else:
                job.validation = self._validate(job, target)
            message = f"Completed in {job.elapsed:.1f}s ({total_frames / max(1e-6, job.elapsed):.1f} fps)"
            if job.validation.get("warning"):
                message += " · " + job.validation["warning"]
            job.message = message
            self._renderer = None
            self.job_output.emit(job.id, str(target))
            self.job_status.emit(job.id, job.status.value, message)
            self.job_finished.emit(job.id, True, message)
            log.info("Job %s completed: %s", job.id, target)

        except fr.RenderCancelled:
            if streamer is not None:
                streamer.abort(wait=True)
            job.status = JobStatus.CANCELLED
            job.finished = time.time()
            job.message = f"Cancelled after {job.elapsed:.1f}s"
            self.job_status.emit(job.id, job.status.value, job.message)
            self.job_finished.emit(job.id, False, job.message)
            log.warning("Job %s cancelled", job.id)
        except Exception as exc:  # noqa: BLE001 - surfaced to the UI
            if streamer is not None:
                streamer.abort(wait=True)
            job.status = JobStatus.FAILED
            job.finished = time.time()
            job.error = str(exc)
            job.message = str(exc).splitlines()[0][:300] if str(exc) else "Render failed"
            self.job_status.emit(job.id, job.status.value, job.message)
            self.job_finished.emit(job.id, False, job.message)
            log.exception("Job %s failed: %s", job.id, exc)
        finally:
            self._renderer = None
            if streamer is not None:
                streamer.abort(wait=True)
            if renderer is not None:
                try:
                    renderer.stop()
                except Exception:
                    pass
            fr.cleanup_dir(frames_dir)
            fr.cleanup_dir(blend_dir)

    # ------------------------------------------------------------------
    def _validate(self, job: RenderJob, target: Path) -> Dict:
        settings = job.settings
        if settings.format == "PNG Sequence":
            pngs = list(target.glob("*.png")) if target.is_dir() else []
            return {"type": "png", "frames": len(pngs),
                    "warning": "" if pngs else "No PNG frames were written"}
        if not target.exists():
            return {"warning": "Output file missing"}
        if not self.ff.ffprobe:
            return {"warning": "FFprobe missing — duration not verified"}
        try:
            summary = media_summary(probe_media(self.ff.ffprobe, str(target)))
        except Exception as exc:
            return {"warning": f"Validation failed: {exc}"}
        expected = settings.range_duration
        warning = ""
        if abs(summary["duration"] - expected) > max(0.06, 2.5 / settings.fps):
            warning = f"duration {summary['duration']:.3f}s vs expected {expected:.3f}s"
        self.log_message.emit(
            f"Verified: {summary['width']}x{summary['height']} {summary['video_codec']} "
            f"{summary['duration']:.3f}s {summary['fps']}fps"
        )
        return {"type": "video", "summary": summary, "warning": warning}
