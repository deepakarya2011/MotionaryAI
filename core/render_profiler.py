"""Lightweight render performance profiler and hardware utilization sampler.

Measures per-stage timings and system utilization without adding per-frame overhead
inside the capture loop. Never exposes credentials or sensitive user data.
"""
from __future__ import annotations

import platform
import subprocess
import time
from dataclasses import dataclass, field
from typing import Dict, Optional

from utils.logger import get_logger

log = get_logger("render.perf")

_CREATION_FLAGS = 0x08000000 if platform.system() == "Windows" else 0


def _process_memory_mb() -> Optional[float]:
    """Current and peak process working-set RAM in MB (Windows / Linux)."""
    if platform.system() == "Windows":
        try:
            import ctypes
            from ctypes import wintypes

            class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            counters = PROCESS_MEMORY_COUNTERS()
            counters.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.GetCurrentProcess.restype = wintypes.HANDLE
            handle = kernel32.GetCurrentProcess()
            fn = getattr(kernel32, "K32GetProcessMemoryInfo", None)
            if fn is None:
                psapi = ctypes.WinDLL("psapi", use_last_error=True)
                fn = psapi.GetProcessMemoryInfo
            fn.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESS_MEMORY_COUNTERS), wintypes.DWORD]
            fn.restype = wintypes.BOOL
            if fn(handle, ctypes.byref(counters), counters.cb):
                return round(counters.PeakWorkingSetSize / (1024 * 1024), 1)
        except Exception:
            pass
    try:
        import resource

        usage = resource.getrusage(resource.RUSAGE_SELF)
        return round(usage.ru_maxrss / 1024.0, 1)
    except Exception:
        return None


def sample_nvidia_smi() -> tuple[Optional[float], Optional[int]]:
    """Fast GPU% + VRAM used (MB) query via nvidia-smi when an NVIDIA GPU is present."""
    if platform.system() != "Windows":
        return None, None
    try:
        res = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=utilization.gpu,memory.used",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            timeout=2.5,
            creationflags=_CREATION_FLAGS,
        )
        if res.returncode != 0:
            return None, None
        line = (res.stdout or b"").decode("utf-8", "replace").strip().splitlines()[0]
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 2:
            util = max(0.0, min(100.0, float(parts[0])))
            vram = int(float(parts[1]))
            return util, vram
    except Exception:
        pass
    return None, None


def sample_gpu_metrics() -> tuple[Optional[float], Optional[int]]:
    """Lightweight GPU utilization (%) and VRAM used (MB) snapshot."""
    util, vram = sample_nvidia_smi()
    if util is not None:
        return util, vram
    try:
        from ui.resource_monitor import gpu_usage

        return gpu_usage()
    except Exception:
        return None, None


def _system_cpu_snapshot() -> Optional[tuple[int, int, int]]:
    """Raw (idle, kernel, user) Windows FILETIME tuple or Linux (idle, total, 0)."""
    if platform.system() == "Windows":
        try:
            import ctypes
            from ctypes import wintypes

            class FILETIME(ctypes.Structure):
                _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

            def to_int(ft):
                return (ft.dwHighDateTime << 32) | ft.dwLowDateTime

            idle, kernel, user = FILETIME(), FILETIME(), FILETIME()
            if ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
                return (to_int(idle), to_int(kernel), to_int(user))
        except Exception:
            return None
    try:
        with open("/proc/stat", "r", encoding="utf-8") as fh:
            parts = [int(x) for x in fh.readline().split()[1:]]
        idle = parts[3] + (parts[4] if len(parts) > 4 else 0)
        return (idle, sum(parts), 0)
    except Exception:
        return None


@dataclass
class RenderPerformanceReport:
    """Structured timing & resource summary for one completed render job."""

    total_frames: int
    target_fps: int
    width: int = 1920
    height: int = 1080
    encoder: str = ""
    hardware_accelerated: bool = False
    capture_workers: int = 1
    pipelined: bool = False
    startup_seconds: float = 0.0
    frame_generation_seconds: float = 0.0
    chromium_capture_seconds: float = 0.0
    image_processing_seconds: float = 0.0
    frame_writing_seconds: float = 0.0
    ffmpeg_encoding_seconds: float = 0.0
    audio_processing_seconds: float = 0.0
    total_render_seconds: float = 0.0
    cpu_percent: Optional[float] = None
    gpu_percent: Optional[float] = None
    vram_used_mb: Optional[int] = None
    peak_ram_mb: Optional[float] = None
    output_size_bytes: int = 0
    stage_notes: Dict[str, str] = field(default_factory=dict)

    @property
    def average_render_fps(self) -> float:
        return self.total_frames / max(1e-6, self.total_render_seconds)

    @property
    def capture_fps(self) -> float:
        wall = self.chromium_capture_seconds + self.frame_generation_seconds
        if wall <= 1e-6:
            wall = self.total_render_seconds
        return self.total_frames / max(1e-6, wall)

    @property
    def encoding_fps(self) -> float:
        if self.ffmpeg_encoding_seconds <= 1e-6:
            return 0.0
        return self.total_frames / self.ffmpeg_encoding_seconds

    @property
    def bottleneck_stage(self) -> str:
        candidates = {
            "Browser Startup": self.startup_seconds,
            "Frame Generation (JS Seek)": self.frame_generation_seconds,
            "Chromium Capture": self.chromium_capture_seconds,
            "Image Processing / Blend": self.image_processing_seconds,
            "Frame Writing / Transfer": self.frame_writing_seconds,
            "FFmpeg Encoding": self.ffmpeg_encoding_seconds,
            "Audio Processing": self.audio_processing_seconds,
        }
        return max(candidates.items(), key=lambda item: item[1])[0]

    def format_block(self) -> str:
        cpu_str = f"{self.cpu_percent:.1f}%" if self.cpu_percent is not None else "N/A"
        gpu_str = f"{self.gpu_percent:.1f}%" if self.gpu_percent is not None else "N/A"
        vram_str = f"{self.vram_used_mb} MB" if self.vram_used_mb is not None else "N/A"
        ram_str = f"{self.peak_ram_mb:.1f} MB" if self.peak_ram_mb is not None else "N/A"
        lines = [
            "[RENDER PERFORMANCE]",
            f"Total frames: {self.total_frames}",
            f"Target FPS: {self.target_fps}",
            f"Resolution: {self.width}x{self.height}",
            f"Active encoder: {self.encoder or 'unknown'} (hardware={'yes' if self.hardware_accelerated else 'no'})",
            f"Capture pipeline: {'pipelined image2pipe' if self.pipelined else 'file sequence'} ({self.capture_workers} worker(s))",
            "",
            f"Browser startup:        {self.startup_seconds:.2f} seconds",
            f"Frame generation:       {self.frame_generation_seconds:.2f} seconds",
            f"Chromium capture:       {self.chromium_capture_seconds:.2f} seconds",
            f"Image processing:       {self.image_processing_seconds:.2f} seconds",
            f"Frame writing:          {self.frame_writing_seconds:.2f} seconds",
            f"FFmpeg encoding:        {self.ffmpeg_encoding_seconds:.2f} seconds",
            f"Audio processing:       {self.audio_processing_seconds:.2f} seconds",
            "",
            f"Total render time:      {self.total_render_seconds:.2f} seconds",
            f"Average render speed:   {self.average_render_fps:.2f} FPS",
            f"Capture speed:          {self.capture_fps:.2f} FPS",
            f"Encoding speed:         {self.encoding_fps:.2f} FPS",
            f"Bottleneck stage:       {self.bottleneck_stage}",
            f"CPU utilization:        {cpu_str}",
            f"GPU utilization:        {gpu_str} (VRAM: {vram_str})",
            f"Peak RAM usage:         {ram_str}",
        ]
        if self.output_size_bytes > 0:
            lines.append(f"Output file size:       {self.output_size_bytes / (1024 * 1024):.2f} MB")
        return "\n".join(lines)


class RenderProfiler:
    """Non-intrusive wall-clock stopwatch across render stages."""

    def __init__(self, total_frames: int, target_fps: int, width: int = 1920, height: int = 1080) -> None:
        self.total_frames = max(1, int(total_frames))
        self.target_fps = max(1, int(target_fps))
        self.width = int(width)
        self.height = int(height)
        self._t0 = time.perf_counter()
        self._cpu_start = _system_cpu_snapshot()
        self._peak_gpu: Optional[float] = None
        self._peak_vram: Optional[int] = None
        self._peak_ram: Optional[float] = _process_memory_mb()
        self.stages: Dict[str, float] = {
            "startup": 0.0,
            "frame_generation": 0.0,
            "chromium_capture": 0.0,
            "image_processing": 0.0,
            "frame_writing": 0.0,
            "ffmpeg_encoding": 0.0,
            "audio_processing": 0.0,
        }
        self.encoder: str = ""
        self.hardware_accelerated: bool = False
        self.capture_workers: int = 1
        self.pipelined: bool = False
        self.stage_notes: Dict[str, str] = {}

    def add_stage(self, name: str, seconds: float) -> None:
        self.stages[name] = self.stages.get(name, 0.0) + max(0.0, float(seconds))

    def sample_resources_once(self) -> None:
        """Called sparingly (start / end / post-capture) — never per frame."""
        gpu_u, vram = sample_gpu_metrics()
        if gpu_u is not None:
            self._peak_gpu = gpu_u if self._peak_gpu is None else max(self._peak_gpu, gpu_u)
        if vram is not None:
            self._peak_vram = vram if self._peak_vram is None else max(self._peak_vram, vram)
        ram = _process_memory_mb()
        if ram is not None:
            self._peak_ram = ram if self._peak_ram is None else max(self._peak_ram, ram)

    def _elapsed_cpu_percent(self) -> Optional[float]:
        end = _system_cpu_snapshot()
        start = self._cpu_start
        if start is None or end is None:
            return None
        if platform.system() == "Windows":
            d_idle = end[0] - start[0]
            d_total = (end[1] - start[1]) + (end[2] - start[2])
        else:
            d_idle = end[0] - start[0]
            d_total = end[1] - start[1]
        if d_total <= 0:
            return None
        return max(0.0, min(100.0, (1.0 - d_idle / d_total) * 100.0))

    def finalize(self, output_size_bytes: int = 0) -> RenderPerformanceReport:
        self.sample_resources_once()
        total = max(1e-6, time.perf_counter() - self._t0)
        return RenderPerformanceReport(
            total_frames=self.total_frames,
            target_fps=self.target_fps,
            width=self.width,
            height=self.height,
            encoder=self.encoder,
            hardware_accelerated=self.hardware_accelerated,
            capture_workers=self.capture_workers,
            pipelined=self.pipelined,
            startup_seconds=self.stages.get("startup", 0.0),
            frame_generation_seconds=self.stages.get("frame_generation", 0.0),
            chromium_capture_seconds=self.stages.get("chromium_capture", 0.0),
            image_processing_seconds=self.stages.get("image_processing", 0.0),
            frame_writing_seconds=self.stages.get("frame_writing", 0.0),
            ffmpeg_encoding_seconds=self.stages.get("ffmpeg_encoding", 0.0),
            audio_processing_seconds=self.stages.get("audio_processing", 0.0),
            total_render_seconds=total,
            cpu_percent=self._elapsed_cpu_percent(),
            gpu_percent=self._peak_gpu,
            vram_used_mb=self._peak_vram,
            peak_ram_mb=self._peak_ram,
            output_size_bytes=int(output_size_bytes or 0),
            stage_notes=dict(self.stage_notes),
        )

