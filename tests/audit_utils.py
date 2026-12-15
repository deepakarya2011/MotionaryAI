"""Reliability-audit helpers: frame hashing, duplicate detection, performance,
memory and leak measurement.

Used by ``tests/test_render_audit.py`` and ``tools/audit_report.py``.
"""
from __future__ import annotations

import ctypes
import hashlib
import os
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from core.export_settings import ExportSettings
from core.frame_renderer import FrameRenderer, RenderOptions, make_temp_dir
from core.video_encoder import build_encoder_plan, motion_blur_plan, run_encoder, temporal_subsamples


# ---------------------------------------------------------------------------
# Hashes
# ---------------------------------------------------------------------------
def frame_hashes(frames_dir: Path) -> List[str]:
    """MD5 of every frame in output order (``f_%06d.png`` only)."""
    return [hashlib.md5(p.read_bytes()).hexdigest()
            for p in sorted(frames_dir.glob("f_[0-9][0-9][0-9][0-9][0-9][0-9].png"))]


def sample_hashes(frames_dir: Path) -> List[str]:
    """MD5 of the primary sample of each frame (``f_%06d_0.png`` or ``f_%06d.png``)."""
    primary = sorted(frames_dir.glob("f_[0-9][0-9][0-9][0-9][0-9][0-9]_0.png"))
    if primary:
        return [hashlib.md5(p.read_bytes()).hexdigest() for p in primary]
    return frame_hashes(frames_dir)


def duplicate_report(hashes: Iterable[str]) -> Dict:
    """Consecutive-duplicate and total-uniqueness statistics for a frame list."""
    hashes = list(hashes)
    runs: List[int] = []
    run = 1
    for prev, cur in zip(hashes, hashes[1:]):
        if cur == prev:
            run += 1
        else:
            runs.append(run)
            run = 1
    if hashes:
        runs.append(run)
    duplicate_runs = [r for r in runs if r > 1]
    return {
        "frames": len(hashes),
        "unique": len(set(hashes)),
        "identical_pairs": sum(1 for a, b in zip(hashes, hashes[1:]) if a == b),
        "duplicate_runs": len(duplicate_runs),
        "longest_run": max(runs) if runs else 0,
    }


# ---------------------------------------------------------------------------
# Performance sampling
# ---------------------------------------------------------------------------
class ResourceSampler(threading.Thread):
    """Samples this process's RSS and FFmpeg's RSS on a background thread."""

    def __init__(self, interval: float = 0.25):
        super().__init__(daemon=True, name="mf-resource-sampler")
        self.interval = interval
        self._stop_flag = threading.Event()
        self.samples: List[Tuple[float, float, float]] = []  # t, self MB, ffmpeg MB

    def run(self) -> None:
        t0 = time.time()
        while not self._stop_flag.is_set():
            self.samples.append((time.time() - t0, self_memory_mb(), ffmpeg_memory_mb()))
            time.sleep(self.interval)

    def stop(self) -> None:
        self._stop_flag.set()
        if self.is_alive():
            self.join(timeout=2)

    def summary(self) -> Dict:
        if not self.samples:
            return {}
        self_mb = [s[1] for s in self.samples]
        ff_mb = [s[2] for s in self.samples]
        return {
            "python_rss_start_mb": round(self_mb[0], 1),
            "python_rss_peak_mb": round(max(self_mb), 1),
            "python_rss_end_mb": round(self_mb[-1], 1),
            "ffmpeg_rss_peak_mb": round(max(ff_mb), 1),
            "samples": len(self_mb),
        }


def self_memory_mb() -> float:
    """Working set of this Python process (Windows) or maxrss (POSIX)."""
    if os.name == "nt":
        class _PMC(ctypes.Structure):
            _fields_ = [("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong),
                        ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]
        counters = _PMC()
        counters.cb = ctypes.sizeof(_PMC)
        try:
            kernel32 = ctypes.windll.kernel32
            psapi = ctypes.windll.psapi
            handle = kernel32.GetCurrentProcess()
            if psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
                return counters.WorkingSetSize / (1024 * 1024)
        except Exception:
            pass
        return 0.0
    import resource

    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0


def ffmpeg_memory_mb() -> float:
    """Summed working set of every running ffmpeg process (MB)."""
    if os.name != "nt":
        return 0.0
    total = 0
    out = subprocess.run(
        ["tasklist", "/FI", "IMAGENAME eq ffmpeg.exe", "/FO", "CSV", "/NH"],
        capture_output=True, text=True, timeout=20,
    ).stdout
    for line in out.splitlines():
        parts = [p.strip('"') for p in line.split('","')]
        if len(parts) >= 5 and parts[0].lower() == "ffmpeg.exe":
            try:
                total += int(parts[4].replace(",", "").replace("K", "")) / 1024.0
            except ValueError:
                pass
    return total


# ---------------------------------------------------------------------------
# Leak checks
# ---------------------------------------------------------------------------
def chromium_process_count(marker: str = "") -> int:
    """Number of live Chromium processes (optionally filtered by command line)."""
    if os.name != "nt":
        return 0
    query = ("Get-CimInstance Win32_Process -Filter \"Name='chrome.exe' or Name='headless_shell.exe' "
             "or Name='chrome-headless-shell.exe'\" | "
             + (f"Where-Object {{ $_.CommandLine -like '*{marker}*' }} | " if marker else "")
             + "Measure-Object | Select-Object -ExpandProperty Count")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", query],
                             capture_output=True, text=True, timeout=40).stdout.strip()
        return int(out or 0)
    except Exception:
        return -1


def temp_dir_entries() -> List[str]:
    from config.settings import TEMP_OUTPUT_ROOT

    if not TEMP_OUTPUT_ROOT.is_dir():
        return []
    return sorted(p.name for p in TEMP_OUTPUT_ROOT.iterdir())


# ---------------------------------------------------------------------------
# Render helper (renderer + optional motion-blur blend + encode)
# ---------------------------------------------------------------------------
@dataclass
class RenderResult:
    frames_dir: Path
    frame_count: int
    seconds: float
    fps_actual: float
    samples: List[str] = field(default_factory=list)
    info: Dict = field(default_factory=dict)
    video: Optional[Path] = None
    video_summary: Optional[Dict] = None
    peak_python_mb: float = 0.0
    peak_ffmpeg_mb: float = 0.0


def render_project(project, settings: ExportSettings, ff, *, cleanup: bool = True,
                   sample_resources: bool = False, cancel_after: Optional[int] = None,
                   cancel_event: Optional[threading.Event] = None) -> RenderResult:
    """Render ``project`` with ``settings`` (same path as the GUI worker).

    The frame folder is kept when ``cleanup`` is False (audit tools hash it).
    """
    sampler = ResourceSampler() if sample_resources else None
    if sampler:
        sampler.start()
    renderer = FrameRenderer(project.root, project.entry)
    frames_dir = make_temp_dir("audit_")
    options = RenderOptions(
        width=settings.width, height=settings.height, fps=settings.fps, duration=settings.duration,
        start_time=settings.start_time, end_time=settings.duration,
        transparent=settings.transparent and settings.format == "PNG Sequence",
        render_scale=settings.render_scale,
    )
    result = RenderResult(frames_dir=frames_dir, frame_count=0, seconds=0.0, fps_actual=0.0)
    try:
        renderer.start(options)
        seen: List[float] = []

        def on_frame(i: int, total: int, t: float) -> None:
            seen.append(t)
            if cancel_after is not None and i + 1 >= cancel_after:
                if cancel_event is not None:
                    cancel_event.set()

        info = renderer.render_frames(options, frames_dir, on_frame=on_frame,
                                      cancel_event=cancel_event)
        result.info = info
        result.frame_count = info["frames"]
        result.seconds = info["seconds"]
        result.fps_actual = info["frames"] / max(1e-6, info["seconds"])
    finally:
        renderer.stop()
    result.samples = sample_hashes(frames_dir)
    subs = temporal_subsamples(frames_dir)
    blend_dir: Optional[Path] = None
    if subs > 1 and result.frame_count:
        blend_dir = make_temp_dir("blend_")
        run_encoder(motion_blur_plan(ff.ffmpeg, frames_dir, settings.fps, blend_dir,
                                     result.frame_count, subs), result.frame_count, lambda p: None)
        source = blend_dir
    else:
        source = frames_dir
    if settings.format != "PNG Sequence" and result.frame_count:
        settings.output_path().parent.mkdir(parents=True, exist_ok=True)
        plan = build_encoder_plan(settings, ff, source, settings.output_path(),
                                  result.frame_count, settings.width, settings.height)
        run_encoder(plan, result.frame_count, lambda p: None)
        result.video = settings.output_path()
    if sampler:
        sampler.stop()
        summary = sampler.summary()
        result.peak_python_mb = summary.get("python_rss_peak_mb", 0.0)
        result.peak_ffmpeg_mb = summary.get("ffmpeg_rss_peak_mb", 0.0)
    if cleanup:
        from core.frame_renderer import cleanup_dir

        cleanup_dir(frames_dir)
        cleanup_dir(blend_dir)
    return result
