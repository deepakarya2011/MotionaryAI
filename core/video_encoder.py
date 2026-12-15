"""FFmpeg command building and execution for MotionForge exports.

The encoder consumes a *frame sequence directory* produced by the frame
renderer, so encoding never depends on browser performance: frames are always
captured complete and in order before encoding starts.
"""
from __future__ import annotations

import platform
import queue
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional

from core.export_settings import ExportSettings
from utils.ffmpeg_utils import FfmpegInfo
from utils.governor import effective_crf, effective_quality, encoder_preset, normalized
from utils.hardware import ENCODER_PRIORITY as HW_ENCODER_PRIORITY
from utils.logger import get_logger

log = get_logger("encoder")

PROGRESS_CALLBACK = Callable[[float], None]


class EncodingError(RuntimeError):
    pass


@dataclass
class EncoderPlan:
    commands: List[List[str]]
    description: str
    hardware: bool = False
    notes: List[str] = None  # type: ignore[assignment]
    frames: Optional[Path] = None   # frame folder the encode consumes
    cleanup: Optional[Path] = None  # intermediate folder to delete afterwards

    def __post_init__(self) -> None:
        if self.notes is None:
            self.notes = []


def motion_blur_plan(ffmpeg: str, frames_dir: Path, fps: int, out_dir: Path,
                     frame_count: int, subs: int) -> EncoderPlan:
    """Average the sub-frame samples of each exported frame (toolbar-style).

    The renderer stores every sample of a frame slot as ``f_%06d_{k}.png``
    (``k = 0..subs-1``).  All samples are averaged with
    ``blend=all_mode=average`` and written to ``out_dir`` as plain
    ``f_%06d.png`` (yuv420p, the format the video encoder consumes), which then
    feeds the encoder (``out_dir`` must differ from ``frames_dir``).
    """
    count = max(1, int(subs))
    if count <= 1:
        return EncoderPlan(commands=[], description="No sub-frame blending", notes=[])
    inputs: List[str] = []
    filters: List[str] = []
    for k in range(count):
        inputs += ["-framerate", str(fps), "-start_number", "0", "-i",
                   str(frames_dir / f"f_%06d_{k}.png")]
        filters.append(f"[{k}:v]format=rgba[f{k}]")
    prev = "f0"
    for k in range(1, count):
        filters.append(f"[{prev}][f{k}]blend=all_mode=average[m{k}]")
        prev = f"m{k}"
    filters.append(f"[{prev}]format=rgba[out]")
    command = [ffmpeg, "-y", "-hide_banner", "-v", "error", *inputs,
               "-filter_complex", ";".join(filters),
               "-map", "[out]", "-frames:v", str(frame_count),
               str(out_dir / "f_%06d.png")]
    return EncoderPlan(
        commands=[command],
        description=f"Blend {count} sub-frame samples",
        notes=[f"Motion blur: {count} samples per exported frame"],
        frames=out_dir,
    )


def butteraugli_safe(name: str) -> str:
    return name.replace("'", "")


def _codec_for(settings: ExportSettings) -> str:
    """Resolved codec family name (``h264``/``hevc``/``vp9``/``png``) for the export."""
    from utils.governor import effective_codec

    codec = (settings.codec or "").lower().strip()
    if codec in ("", "auto"):
        codec = effective_codec(settings.format)
    return codec


def _crf_for_hw(quality_crf: int) -> int:
    """Map CRF (0-51) to NVENC's qp-ish scale (0-51, lower = better)."""
    return int(max(0, min(51, quality_crf)))


def _encoder_threads(settings=None) -> int:
    """libx264/x265 thread count (settings override, else all cores minus one)."""
    try:
        import os

        configured = int(getattr(settings, "threads", 0) or 0) if settings is not None else 0
        if configured > 0:
            return configured
        cores = os.cpu_count() or 1
        return max(1, cores - 1)
    except Exception:
        return 0


def temporal_subsamples(frames_dir: Path) -> int:
    """Samples per exported frame written by the renderer (0 = none).

    The renderer stores every sample inside the frame slot, ``f_%06d_0.png``
    (the event frame) up to ``f_%06d_{N-1}.png``, next to each other.
    """
    names = [p.stem for p in frames_dir.glob("f_*_*.png")]
    if not names:
        return 0
    # f_000123_1  ->  "1"; the highest sample index + 1 = samples per frame
    indices = set()
    for stem in names:
        try:
            indices.add(int(stem.rsplit("_", 1)[1]))
        except ValueError:
            continue
    return (max(indices) + 1) if indices else 0


def pick_encoder(settings: ExportSettings, ff: FfmpegInfo) -> tuple:
    """Return (encoder_name, hardware: bool, note).

    Encoder priority (Part 5):

    1. a hardware encoder that was smoke-tested successfully on this machine
       (NVENC / AMF / Quick Sync / MediaFoundation), chosen per codec family;
    2. the CPU encoder (libx264 / libx265 / libvpx-vp9).

    A GPU name or an encoder listed by ``ffmpeg -encoders`` is *not* enough —
    only :mod:`utils.hardware` verifies encoders by encoding real frames.
    """
    codec = _codec_for(settings)
    if settings.format == "PNG Sequence":
        return "png", False, "PNG image sequence — lossless frames, no video codec"

    use_hw = bool(settings.use_nvenc)
    family = "hevc" if codec in ("hevc", "h265", "libx265") else "h264"
    # Manual override: an explicit encoder name wins over automatic selection,
    # but only if FFmpeg lists it and the family matches the requested codec.
    forced = str(getattr(settings, "encoder", "") or "").strip()
    if forced and forced != "auto" and forced in ("libx264", "libx265", "libvpx-vp9") \
            and ff.has_encoder(forced):
        return forced, False, f"{forced} CPU encoder (manual override)"
    if forced and forced != "auto" and forced in HW_ENCODER_PRIORITY and ff.has_encoder(forced):
        report = _hw_report(ff)
        if any(p.name == forced and p.verified for p in report.probes):
            return forced, True, f"{_hw_label(forced)} hardware encoder (manual override, verified)"
        log_warning_override(forced)
    if use_hw and codec in ("h264", "libx264", "hevc", "h265", "libx265"):
        hw = _verified_hw(family, ff)
        if hw:
            return hw, True, f"{_hw_label(hw)} hardware encoder (verified by test encode)"
    if codec in ("h264", "libx264"):
        if ff.has_encoder("libx264"):
            note = "libx264 CPU encoder (broad compatibility)"
            if use_hw:
                note += " — no verified hardware encoder, CPU fallback"
            return "libx264", False, note
        return "h264_mf", False, "MediaFoundation H.264 (libx264 unavailable in this build)"
    if codec in ("hevc", "h265", "libx265"):
        if ff.has_encoder("libx265"):
            return "libx265", False, "libx265 CPU encoder"
        if ff.has_encoder("hevc_mf"):
            return "hevc_mf", False, "MediaFoundation H.265"
        raise EncodingError("No H.265 encoder available in this FFmpeg build (install a full build).")
    if codec in ("vp9", "libvpx-vp9"):
        if ff.has_encoder("libvpx-vp9"):
            return "libvpx-vp9", False, "libvpx VP9 CPU encoder"
        raise EncodingError("VP9 encoder (libvpx-vp9) not available in this FFmpeg build.")
    if codec in ("png", "apng"):
        return "png", False, "PNG frames"
    raise EncodingError(f"Unsupported codec: {settings.codec}")


def _hw_report(ff: FfmpegInfo):
    from utils.hardware import cached_hardware

    return cached_hardware(ffmpeg=ff.ffmpeg, encoders=list(ff.encoders))


def log_warning_override(encoder: str) -> None:
    log.warning("Encoder override %r is not usable on this machine; falling back", encoder)


def _verified_hw(family: str, ff: FfmpegInfo) -> Optional[str]:
    """Verified hardware encoder for 'h264'/'hevc' (cached probe, throttled re-test)."""
    from utils.hardware import HW_ENCODER_CANDIDATES

    report = _hw_report(ff)
    usable = {p.name for p in report.verified()}
    for name, _vendor in HW_ENCODER_CANDIDATES:
        if family in name and name in usable and ff.has_encoder(name):
            return name
    return None


def hardware_fallback(settings: ExportSettings, ff: FfmpegInfo, failed: str) -> Optional[tuple]:
    """CPU replacement for a hardware encoder that failed at runtime."""
    codec = _codec_for(settings)
    if codec in ("h264", "libx264") and ff.has_encoder("libx264"):
        return "libx264", False, f"{failed} failed at runtime — libx264 CPU fallback"
    if codec in ("hevc", "h265", "libx265") and ff.has_encoder("libx265"):
        return "libx265", False, f"{failed} failed at runtime — libx265 CPU fallback"
    return None


def _hw_label(encoder: str) -> str:
    if "nvenc" in encoder:
        return "NVIDIA NVENC"
    if "amf" in encoder:
        return "AMD AMF"
    if "qsv" in encoder:
        return "Intel Quick Sync"
    if "_mf" in encoder:
        return "MediaFoundation"
    return encoder


def _build_encode_command(
    settings: ExportSettings,
    ff: FfmpegInfo,
    output: Path,
    frame_count: int,
    width: int,
    height: int,
    *,
    pattern: Optional[str] = None,
    stream_pipe: bool = False,
    force_encoder: str = "",
) -> EncoderPlan:
    out_w = settings.width * max(1, settings.render_scale)
    out_h = settings.height * max(1, settings.render_scale)
    bg_video = str(getattr(settings, "background_video", "") or "").strip()
    bg_fit = str(getattr(settings, "background_fit", "cover") or "cover").strip().lower()
    if bg_video and not Path(bg_video).is_file():
        bg_video = ""

    scale = f"scale={settings.width}:{settings.height}:flags=lanczos"
    need_scale = (width != settings.width or height != settings.height)
    burn_caps = bool(
        getattr(settings, "burn_captions", False)
        and str(getattr(settings, "subtitles_path", "") or "").strip()
    )
    filter_chain: List[str] = []
    if need_scale:
        filter_chain.append(scale)
    if burn_caps:
        sub_path = str(settings.subtitles_path).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
        filter_chain.append(f"subtitles='{sub_path}'")
        filter_chain.append("format=rgba")

    if stream_pipe:
        video_input_args = ["-framerate", str(settings.fps), "-f", "image2pipe", "-vcodec", "png", "-i", "pipe:0"]
    else:
        assert pattern is not None
        video_input_args = ["-framerate", str(settings.fps), "-start_number", "0", "-i", pattern]

    if settings.format == "PNG Sequence":
        out_dir = output
        out_dir.mkdir(parents=True, exist_ok=True)
        ffmpeg_cmd = [
            ff.ffmpeg, "-y", "-hide_banner", "-v", "error", "-stats",
            *video_input_args,
            "-vf", f"scale={settings.width}:{settings.height}:flags=lanczos",
            "-frames:v", str(frame_count),
            str(out_dir / "frame_%06d.png"),
        ]
        return EncoderPlan([ffmpeg_cmd], f"Export PNG sequence ({frame_count} frames)", False,
                           ["PNG sequence written to the output folder"])

    encoder, hw, note = pick_encoder(settings, ff)
    if force_encoder:
        encoder = force_encoder
        hw = "_nvenc" in encoder or "_amf" in encoder or "_qsv" in encoder
        note = f"{encoder} (explicit)"
    notes = [note]
    mode = getattr(settings, "perf_mode", "Balanced")
    quality = effective_quality(settings, mode)
    crf = effective_crf(settings, mode)
    if quality != settings.quality:
        notes.append(f"{normalized(mode)} mode: quality preset {settings.quality} → {quality}")
    codec_args: List[str] = []
    if encoder in ("libx264", "libx265"):
        codec_args = ["-c:v", encoder, "-preset", encoder_preset(settings, mode),
                      "-crf", str(crf), "-pix_fmt", "yuv420p"]
        if encoder == "libx265":
            codec_args += ["-tag:v", "hvc1", "-x265-params", "log-level=error"]
    elif encoder in ("h264_nvenc", "hevc_nvenc"):
        # NVENC: p1 (fastest) in Draft, p4 Balanced, p5 High Quality; -cq drives constant-quality VBR.
        preset = "p1" if normalized(mode) == "Draft" else ("p5" if normalized(mode) == "High Quality" else "p4")
        codec_args = ["-c:v", encoder, "-preset", preset, "-tune", "hq", "-rc", "vbr",
                      "-cq", str(_crf_for_hw(crf)), "-b:v", "0", "-pix_fmt", "yuv420p"]
        if settings.bitrate:
            codec_args = ["-c:v", encoder, "-preset", preset, "-tune", "hq", "-rc", "vbr",
                          "-b:v", settings.bitrate, "-maxrate", settings.bitrate, "-pix_fmt", "yuv420p"]
        if encoder == "hevc_nvenc":
            codec_args += ["-tag:v", "hvc1"]
    elif encoder in ("h264_amf", "hevc_amf"):
        amf_quality = "speed" if normalized(mode) == "Draft" else "balanced"
        qp = str(_crf_for_hw(crf))
        codec_args = ["-c:v", encoder, "-quality", amf_quality, "-rc", "cqp",
                      "-qp_i", qp, "-qp_p", qp, "-pix_fmt", "yuv420p"]
        if settings.bitrate:
            codec_args = ["-c:v", encoder, "-quality", amf_quality, "-b:v", settings.bitrate,
                          "-maxrate", settings.bitrate, "-pix_fmt", "yuv420p"]
        if encoder == "hevc_amf":
            codec_args += ["-tag:v", "hvc1"]
    elif encoder in ("h264_qsv", "hevc_qsv"):
        qsv_preset = "veryfast" if normalized(mode) == "Draft" else "faster"
        codec_args = ["-c:v", encoder, "-preset", qsv_preset, "-global_quality", str(_crf_for_hw(crf)),
                      "-pix_fmt", "nv12"]
        if encoder == "hevc_qsv":
            codec_args += ["-tag:v", "hvc1"]
    elif encoder == "libvpx-vp9":
        codec_args = ["-c:v", "libvpx-vp9", "-crf", str(crf), "-b:v", "0",
                      "-row-mt", "1", "-pix_fmt", "yuv420p", "-deadline", "good", "-cpu-used", "2"]
        if settings.bitrate:
            codec_args = ["-c:v", "libvpx-vp9", "-b:v", settings.bitrate, "-row-mt", "1",
                          "-pix_fmt", "yuv420p", "-deadline", "good", "-cpu-used", "2"]
    elif encoder in ("h264_mf", "hevc_mf"):
        codec_args = ["-c:v", encoder, "-b:v", settings.bitrate or "20M", "-pix_fmt", "yuv420p"]
    else:  # pragma: no cover
        raise EncodingError(f"Encoder {encoder} is not supported")

    if encoder in ("libx264", "libx265"):
        threads = _encoder_threads(settings)
        if threads:
            codec_args += ["-threads", str(threads)]

    audio_args: List[str] = ["-an"]
    audio_input: Optional[str] = None
    audio_stream_idx = 2 if bg_video else 1
    video_map_args: List[str] = []
    if str(getattr(settings, "audio_source", "") or "").strip():
        audio_input = str(settings.audio_source)
        audio_args = ["-map", f"{audio_stream_idx}:a:0", "-c:a", "aac",
                      "-b:a", settings.audio_bitrate, "-shortest"]
        if not bg_video:
            audio_args = ["-map", "0:v:0", *audio_args]
        notes.append(f"Audio: original narration muxed from {Path(audio_input).name} (AAC)")
    elif bg_video and settings.audio_enabled:
        audio_args = ["-map", "0:a?", "-c:a", "aac", "-b:a", settings.audio_bitrate, "-shortest"]
    elif settings.audio_enabled:
        audio_args = ["-c:a", "aac", "-b:a", settings.audio_bitrate]
        notes.append("Audio: no audio track exists in HTML projects — the video is silent "
                     "(add a video with audio and it will be skipped).")

    container_args: List[str] = []
    if settings.container == "mp4":
        container_args = ["-movflags", "+faststart"]
        if settings.transparent and not bg_video:
            notes.append("MP4 does not support transparency — the background is baked in.")
    if settings.container == "webm":
        container_args = ["-f", "webm"]
    if settings.transparent and settings.format != "PNG Sequence" and not bg_video:
        notes.append("Transparent background is supported by the PNG sequence export; "
                     "video formats keep the page background.")
    if settings.transparent and not bg_video and encoder in ("libx264", "libx265", "h264_nvenc", "hevc_nvenc"):
        notes.append("H.264/H.265 cannot store alpha. Transparent exports need PNG sequence or WebM + VP9.")

    if bg_video:
        bg_ss = ["-ss", f"{float(settings.start_time or 0):.4f}"] if float(settings.start_time or 0) > 0 else []
        if bg_fit in ("contain", "fit"):
            bg_scale = (
                f"scale={settings.width}:{settings.height}:force_original_aspect_ratio=decrease,"
                f"pad={settings.width}:{settings.height}:(ow-iw)/2:(oh-ih)/2:black"
            )
        elif bg_fit == "stretch":
            bg_scale = f"scale={settings.width}:{settings.height}"
        else:
            bg_scale = (
                f"scale={settings.width}:{settings.height}:force_original_aspect_ratio=increase,"
                f"crop={settings.width}:{settings.height}"
            )
        ov_steps = [f"scale={settings.width}:{settings.height}:flags=lanczos"] if (width != settings.width or height != settings.height or out_w != settings.width or out_h != settings.height) else []
        ov_steps.extend(["setpts=PTS-STARTPTS", "format=rgba"])
        tail_steps = []
        if burn_caps:
            sub_path = str(settings.subtitles_path).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
            tail_steps.append(f"subtitles='{sub_path}'")
        tail_steps.append("format=yuv420p")
        filter_complex = (
            f"[0:v]{bg_scale},fps={settings.fps},setpts=PTS-STARTPTS,format=rgba[bg];"
            f"[1:v]{','.join(ov_steps)}[ov];"
            f"[bg][ov]overlay=0:0:format=rgb:shortest=1,{','.join(tail_steps)}[vout]"
        )
        notes.append(f"Composited transparent overlay over background video: {Path(bg_video).name}")
        ffmpeg_cmd = [
            ff.ffmpeg, "-y", "-hide_banner", "-v", "error",
            *bg_ss, "-i", bg_video,
            *video_input_args,
            *(["-i", audio_input] if audio_input else []),
            "-filter_complex", filter_complex,
            "-map", "[vout]",
            "-frames:v", str(frame_count),
            *codec_args,
            *audio_args,
            *container_args,
            "-progress", "pipe:1", "-nostats",
            str(output),
        ]
        return EncoderPlan([ffmpeg_cmd], f"Composite {settings.format} with {encoder}", hw, notes)

    vf_args = ["-vf", ",".join(filter_chain)] if filter_chain else []
    ffmpeg_cmd = [
        ff.ffmpeg, "-y", "-hide_banner", "-v", "error",
        *video_input_args,
        *(["-i", audio_input] if audio_input else []),
        *vf_args,
        "-frames:v", str(frame_count),
        *codec_args,
        *video_map_args,
        *audio_args,
        *container_args,
        "-progress", "pipe:1", "-nostats",
        str(output),
    ]
    return EncoderPlan([ffmpeg_cmd], f"Encode {settings.format} with {encoder}", hw, notes)


def build_encoder_plan(settings: ExportSettings, ff: FfmpegInfo, frames_dir: Path, output: Path,
                       frame_count: int, width: int, height: int,
                       force_encoder: str = "") -> EncoderPlan:
    return _build_encode_command(
        settings, ff, output, frame_count, width, height,
        pattern=str(frames_dir / "f_%06d.png"),
        stream_pipe=False,
        force_encoder=force_encoder,
    )


def build_stream_encoder_plan(settings: ExportSettings, ff: FfmpegInfo, output: Path,
                              frame_count: int, width: int, height: int,
                              force_encoder: str = "") -> EncoderPlan:
    """Build an FFmpeg plan reading an ordered PNG stream directly from stdin."""
    return _build_encode_command(
        settings, ff, output, frame_count, width, height,
        pattern=None,
        stream_pipe=True,
        force_encoder=force_encoder,
    )


def run_encoder(plan: EncoderPlan, total_frames: int, on_progress: PROGRESS_CALLBACK,
                cancel_event: Optional[threading.Event] = None,
                fallback: Optional[Callable[[str], Optional[EncoderPlan]]] = None) -> EncoderPlan:
    """Run every command in the plan, reporting encoding progress (0..1).

    If a hardware encode fails (driver/VCN hiccup), ``fallback(failed_description)``
    may return a CPU plan that is then run instead — the export never fails
    just because the GPU encoder did.
    """
    used = plan
    for cmd in plan.commands:
        try:
            _run_ffmpeg(cmd, total_frames, on_progress, cancel_event)
        except EncodingError:
            if cancel_event is not None and cancel_event.is_set():
                raise
            if fallback is None or not plan.hardware:
                raise
            replacement = fallback(plan.description)
            if replacement is None:
                raise
            log.warning("Hardware encode failed; retrying with %s", replacement.description)
            for note in replacement.notes or []:
                log.info(note)
            for fallback_cmd in replacement.commands:
                _run_ffmpeg(fallback_cmd, total_frames, on_progress, cancel_event)
            used = replacement
            break
    return used


class StreamingEncoder:
    """Pipelined FFmpeg stdin writer fed incrementally during frame capture."""

    def __init__(self, plan: EncoderPlan, total_frames: int, on_progress: PROGRESS_CALLBACK,
                 cancel_event: Optional[threading.Event] = None) -> None:
        if len(plan.commands) != 1:
            raise EncodingError("StreamingEncoder requires a single-command EncoderPlan")
        self.plan = plan
        self.cmd = plan.commands[0]
        self.total_frames = max(1, int(total_frames))
        self.on_progress = on_progress
        self.cancel_event = cancel_event
        self.proc: Optional[subprocess.Popen] = None
        self._stderr_lines: queue.Queue = queue.Queue()
        self._stdout_thread: Optional[threading.Thread] = None
        self._stderr_thread: Optional[threading.Thread] = None
        self.write_seconds: float = 0.0
        self.encode_wait_seconds: float = 0.0
        self.frames_written: int = 0
        self._closed = False

    def start(self) -> None:
        log.info("ffmpeg (pipe): %s", " ".join(self.cmd))
        self.proc = subprocess.Popen(
            self.cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.PIPE,
            bufsize=4 * 1024 * 1024,
            creationflags=0x08000000 if platform.system() == "Windows" else 0,
        )

        def pump_stderr():
            try:
                assert self.proc is not None and self.proc.stderr is not None
                for raw in self.proc.stderr:
                    self._stderr_lines.put(raw.decode("utf-8", "replace").rstrip())
            except Exception:
                pass

        def pump_stdout():
            last_report = 0.0
            try:
                assert self.proc is not None and self.proc.stdout is not None
                for raw in self.proc.stdout:
                    line = raw.decode("utf-8", "replace").strip()
                    if line.startswith("frame="):
                        try:
                            frame = int(line.split("=", 1)[1])
                        except ValueError:
                            continue
                        now = time.time()
                        if now - last_report > 0.15:
                            self.on_progress(min(1.0, frame / self.total_frames))
                            last_report = now
            except Exception:
                pass

        self._stderr_thread = threading.Thread(target=pump_stderr, daemon=True)
        self._stdout_thread = threading.Thread(target=pump_stdout, daemon=True)
        self._stderr_thread.start()
        self._stdout_thread.start()

    def write_frame(self, png_bytes: bytes) -> None:
        if self.proc is None or self.proc.stdin is None:
            raise EncodingError("StreamingEncoder not started")
        if self.cancel_event is not None and self.cancel_event.is_set():
            self.abort()
            raise EncodingError("Encoding cancelled")
        t0 = time.perf_counter()
        try:
            self.proc.stdin.write(png_bytes)
            self.frames_written += 1
        except (BrokenPipeError, OSError) as exc:
            self.abort(wait=True)
            err = []
            while not self._stderr_lines.empty():
                err.append(self._stderr_lines.get())
            detail = "\n".join(err[-12:]) or str(exc)
            raise EncodingError(f"FFmpeg pipe closed unexpectedly:\n{detail}") from exc
        finally:
            self.write_seconds += time.perf_counter() - t0

    def finish(self) -> None:
        if self.proc is None:
            return
        t0 = time.perf_counter()
        try:
            if self.proc.stdin is not None and not self._closed:
                self._closed = True
                try:
                    self.proc.stdin.flush()
                except Exception:
                    pass
                try:
                    self.proc.stdin.close()
                except Exception:
                    pass
            while self.proc.poll() is None:
                if self.cancel_event is not None and self.cancel_event.is_set():
                    self.proc.kill()
                    raise EncodingError("Encoding cancelled")
                time.sleep(0.02)
            for th in (self._stdout_thread, self._stderr_thread):
                if th is not None:
                    th.join(timeout=2.0)
            for stream in (self.proc.stdout, self.proc.stderr):
                try:
                    if stream is not None:
                        stream.close()
                except Exception:
                    pass
        finally:
            self.encode_wait_seconds = time.perf_counter() - t0
        if self.proc.returncode != 0:
            err = []
            while not self._stderr_lines.empty():
                err.append(self._stderr_lines.get())
            message = "\n".join(err[-12:]) or f"FFmpeg exited with code {self.proc.returncode}"
            raise EncodingError(f"FFmpeg encoding failed:\n{message}")
        self.on_progress(1.0)

    def abort(self, wait: bool = False) -> None:
        if self.proc is None:
            return
        try:
            if self.proc.stdin is not None and not self._closed:
                self._closed = True
                self.proc.stdin.close()
        except Exception:
            pass
        try:
            if self.proc.poll() is None:
                self.proc.kill()
        except Exception:
            pass
        if wait:
            try:
                self.proc.wait(timeout=3.0)
            except Exception:
                pass
            for th in (self._stdout_thread, self._stderr_thread):
                if th is not None:
                    th.join(timeout=1.0)
        for stream in (self.proc.stdout, self.proc.stderr):
            try:
                if stream is not None:
                    stream.close()
            except Exception:
                pass


def _run_ffmpeg(cmd: List[str], total_frames: int, on_progress: PROGRESS_CALLBACK,
                cancel_event: Optional[threading.Event]) -> None:
    log.info("ffmpeg: %s", " ".join(cmd))
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
        universal_newlines=True,
        encoding="utf-8",
        errors="replace",
        creationflags=0x08000000 if platform.system() == "Windows" else 0,
    )

    stderr_lines: queue.Queue = queue.Queue()

    def pump_stderr():
        try:
            for line in proc.stderr:  # type: ignore[union-attr]
                stderr_lines.put(line.rstrip())
        except Exception:
            pass

    threading.Thread(target=pump_stderr, daemon=True).start()
    last_report = 0.0
    try:
        for line in proc.stdout:  # type: ignore[union-attr]
            if cancel_event is not None and cancel_event.is_set():
                proc.kill()
                raise EncodingError("Encoding cancelled")
            line = line.strip()
            if line.startswith("frame="):
                try:
                    frame = int(line.split("=", 1)[1])
                except ValueError:
                    continue
                now = time.time()
                if now - last_report > 0.15:
                    pct = min(1.0, frame / max(1, total_frames))
                    on_progress(pct)
                    last_report = now
    finally:
        proc.wait()
        for stream in (proc.stdout, proc.stderr):
            try:
                if stream is not None:
                    stream.close()
            except Exception:
                pass
    if proc.returncode != 0:
        err = []
        while not stderr_lines.empty():
            err.append(stderr_lines.get())
        message = "\n".join(err[-12:]) or f"FFmpeg exited with code {proc.returncode}"
        raise EncodingError(f"FFmpeg encoding failed:\n{message}")
    on_progress(1.0)


def encoder_capabilities(ff: FfmpegInfo) -> Dict[str, bool]:
    from utils.hardware import cached_hardware

    report = cached_hardware(ffmpeg=ff.ffmpeg, encoders=list(ff.encoders))
    verified = {p.name for p in report.verified()}
    return {
        "h264": ff.has_encoder("libx264") or bool(verified & {"h264_nvenc", "h264_amf", "h264_qsv", "h264_mf"}),
        "hevc": ff.has_encoder("libx265") or bool(verified & {"hevc_nvenc", "hevc_amf", "hevc_qsv", "hevc_mf"}),
        "vp9": ff.has_encoder("libvpx-vp9"),
        "nvenc": "h264_nvenc" in verified or "hevc_nvenc" in verified,
        "amf": "h264_amf" in verified or "hevc_amf" in verified,
        "qsv": "h264_qsv" in verified,
    }
