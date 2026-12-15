"""Hardware detection for systems with little or no dedicated graphics.

Everything here is *verified* instead of assumed:

* a GPU name from WMI does not mean a hardware encoder exists (an integrated
  Radeon, or a build listing h264_nvenc without an NVIDIA driver);
* every listed encoder is smoke-tested by actually encoding a few tiny frames
  with FFmpeg.  If FFmpeg cannot open the encoder, the result is FAILED, and
  the renderer falls back to libx264.

Results are cached (``cached_hardware()``) so the UI can call this freely.
"""
from __future__ import annotations

import os
import platform
import re
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from utils.logger import get_logger

log = get_logger("hardware")

#: candidate hardware encoders, in preference order (with their vendor)
HW_ENCODER_CANDIDATES: List[tuple] = [
    ("h264_nvenc", "NVIDIA"),
    ("hevc_nvenc", "NVIDIA"),
    ("h264_qsv", "Intel"),
    ("hevc_qsv", "Intel"),
    ("h264_amf", "AMD"),
    ("hevc_amf", "AMD"),
    ("h264_mf", "MediaFoundation"),
    ("hevc_mf", "MediaFoundation"),
]

#: selection order used when a hardware encoder is usable
ENCODER_PRIORITY: List[str] = [name for name, _vendor in HW_ENCODER_CANDIDATES]

SMOKE_SIZE = "320x180"
SMOKE_FRAMES = 6
SMOKE_TIMEOUT = 25.0


@dataclass
class GpuInfo:
    name: str = ""
    vendor: str = ""          # AMD | NVIDIA | Intel | MediaFoundation | Unknown
    driver: str = ""
    vram_mb: Optional[int] = None       # dedicated video memory (MB), None = unknown
    shared_mb: Optional[int] = None
    integrated: Optional[bool] = None   # True/False/None(=unknown)

    def describe(self) -> str:
        text = self.name or "unknown GPU"
        if self.vendor and self.vendor != "Unknown":
            text += f" ({self.vendor})"
        if self.integrated is True:
            text += " [integrated]"
        vram = f"{self.vram_mb} MB VRAM" if self.vram_mb else "VRAM N/A"
        return text + f" - {vram}"


@dataclass
class EncoderProbe:
    name: str
    vendor: str
    listed: bool
    verified: bool = False
    error: str = ""
    elapsed: float = 0.0

    @property
    def status(self) -> str:
        if not self.listed:
            return "not in this FFmpeg build"
        return "verified" if self.verified else "listed but unusable"


@dataclass
class HardwareReport:
    cpu_name: str = ""
    logical_cpus: int = 0
    physical_cores: int = 0
    ram_total_mb: Optional[int] = None
    ram_available_mb: Optional[int] = None
    gpus: List[GpuInfo] = field(default_factory=list)
    probes: List[EncoderProbe] = field(default_factory=list)
    chromium_gpu_accel: Optional[bool] = None   # None = not tested
    chromium_gpu_detail: str = ""
    detected_at: float = 0.0

    # ------------------------------------------------------------------
    def verified(self) -> List[EncoderProbe]:
        return [p for p in self.probes if p.verified]

    def encoders_for(self, vendor: str) -> List[str]:
        return [p.name for p in self.verified() if p.vendor == vendor]

    def first_encoder(self) -> Optional[str]:
        """Priority: verified hardware encoder, else None (caller falls back to CPU)."""
        verified = {p.name for p in self.verified()}
        for name in ENCODER_PRIORITY:
            if name in verified:
                return name
        return None

    def prefer_encoder(self, wanted: str) -> Optional[str]:
        """Verified encoder for a codec family: 'h264' or 'hevc'."""
        verified = {p.name for p in self.verified()}
        for name in ENCODER_PRIORITY:
            if wanted in name and name in verified:
                return name
        return None

    def vendor_flags(self) -> Dict[str, bool]:
        return {
            "amd_amf": bool(self.encoders_for("AMD")),
            "nvidia_nvenc": bool(self.encoders_for("NVIDIA")),
            "intel_qsv": bool(self.encoders_for("Intel")),
            "mediafoundation": bool(self.encoders_for("MediaFoundation")),
        }

    def summary_lines(self) -> List[str]:
        cpu = self.cpu_name or "unknown CPU"
        line_cpu = f"CPU: {cpu} - {self.logical_cpus} logical cores"
        if self.physical_cores:
            line_cpu += f" ({self.physical_cores} physical)"
        ram = _gb(self.ram_total_mb)
        line_ram = f"RAM: {ram} total" if ram else "RAM: unknown"
        if self.ram_available_mb:
            line_ram += f", {_gb(self.ram_available_mb)} available"
        gpu = " | ".join(g.describe() for g in self.gpus) if self.gpus else "N/A"
        accel = {True: "GPU acceleration enabled", False: "GPU acceleration not available",
                 None: "not tested"}[self.chromium_gpu_accel]
        flags = self.vendor_flags()
        hw = [f"{k}={'yes' if v else 'no'}" for k, v in flags.items()]
        first = self.first_encoder()
        enc = first or "none (CPU libx264)"
        return [
            line_cpu,
            line_ram,
            f"GPU: {gpu}",
            f"Chromium: {accel}",
            "Hardware encoders: " + ", ".join(hw),
            f"Encoder priority: {enc}",
        ]

    def formatted(self) -> str:
        return "\n".join(self.summary_lines())


def _gb(mb: Optional[int]) -> str:
    if not mb:
        return ""
    return f"{mb / 1024:.1f} GB"


# ---------------------------------------------------------------------------
# CPU / RAM / GPU
# ---------------------------------------------------------------------------
def cpu_name() -> str:
    name = platform.processor() or ""
    if platform.system() == "Windows":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
                value, _ = winreg.QueryValueEx(key, "ProcessorNameString")
                name = str(value).strip()
        except Exception:
            pass
    if not name:
        try:
            with open("/proc/cpuinfo", "r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if line.lower().startswith("model name"):
                        name = line.split(":", 1)[1].strip()
                        break
        except Exception:
            pass
    return re.sub(r"\s+", " ", name).strip()


def memory_status() -> tuple:
    """(total_mb, available_mb) or (None, None) when the OS can't report it."""
    if platform.system() == "Windows":
        try:
            import ctypes

            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            status = MEMORYSTATUSEX()
            status.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return int(status.ullTotalPhys // (1024 * 1024)), int(status.ullAvailPhys // (1024 * 1024))
        except Exception:
            return None, None
    else:
        try:
            with open("/proc/meminfo", "r", encoding="utf-8") as fh:
                values = {}
                for line in fh:
                    k, _, v = line.partition(":")
                    values[k.strip()] = int(v.split()[0])
            return values.get("MemTotal", 0) // 1024 or None, values.get("MemAvailable", 0) // 1024 or None
        except Exception:
            return None, None
    return None, None


def physical_cores() -> int:
    """Physical core count when the OS reports it, else 0 (= unknown)."""
    if platform.system() == "Windows":
        try:
            res = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "(Get-CimInstance Win32_Processor | Measure-Object -Property NumberOfCores -Sum).Sum"],
                capture_output=True, timeout=20, creationflags=0x08000000,
            )
            value = int((res.stdout or b"0").decode("utf-8", "ignore").strip() or 0)
            return max(0, value)
        except Exception:
            return 0
    return 0


def gpu_list() -> List[GpuInfo]:
    """Video controllers with vendor, driver and *reported* VRAM (may be N/A)."""
    if platform.system() != "Windows":
        return []
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_VideoController | Select-Object Name,DriverVersion,AdapterRAM | "
             "ConvertTo-Json -Compress"],
            capture_output=True, timeout=25, creationflags=0x08000000,
        )
        import json

        raw = (res.stdout or b"").decode("utf-8", "ignore").strip()
        data = json.loads(raw) if raw else []
        if isinstance(data, dict):
            data = [data]
        out: List[GpuInfo] = []
        for item in data:
            name = str(item.get("Name") or "").strip()
            if not name:
                continue
            adapter = item.get("AdapterRAM")
            vram = None
            try:
                val = int(adapter)
                # Windows caps this WMI field at 4 GB: treat the cap as "unknown".
                if 0 < val < 4_294_967_000:
                    vram = val // (1024 * 1024)
            except (TypeError, ValueError):
                vram = None
            out.append(GpuInfo(name=name, vendor=_vendor_of(name),
                               driver=str(item.get("DriverVersion") or ""), vram_mb=vram,
                               integrated=_integrated(name, vram)))
        return out
    except Exception as exc:
        log.debug("GPU detection failed: %s", exc)
        return []


def _vendor_of(name: str) -> str:
    low = name.lower()
    if "nvidia" in low or "geforce" in low or "quadro" in low or "rtx" in low or "gtx" in low:
        return "NVIDIA"
    if "amd" in low or "radeon" in low or "ati " in low:
        return "AMD"
    if "intel" in low or "arc " in low or "iris" in low or "uhd graphics" in low:
        return "Intel"
    return "Unknown"


def _integrated(name: str, vram_mb: Optional[int]) -> Optional[bool]:
    low = name.lower()
    if any(k in low for k in ("radeon(tm) graphics", "vega", "uhd graphics", "iris", "hd graphics", "integrated")):
        return True
    if any(k in low for k in ("radeon rx", "geforce", "quadro", "arc a", "arc b")):
        return False
    if vram_mb is None:
        return None
    return vram_mb < 1536


# ---------------------------------------------------------------------------
# Encoder verification
# ---------------------------------------------------------------------------
def smoke_test_encoder(ffmpeg: str, encoder: str, size: str = SMOKE_SIZE,
                       frames: int = SMOKE_FRAMES, timeout: float = SMOKE_TIMEOUT) -> tuple:
    """Encode ``frames`` synthetic frames with ``encoder``.  Returns (ok, error)."""
    cmd = [
        ffmpeg, "-hide_banner", "-v", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=30:duration=1",
        "-frames:v", str(frames),
        "-c:v", encoder,
        *_smoke_codec_args(encoder),
        "-f", "null", "-",
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, timeout=timeout, creationflags=0x08000000
                             if platform.system() == "Windows" else 0)
    except subprocess.TimeoutExpired:
        return False, "timed out"
    except Exception as exc:
        return False, str(exc)
    if res.returncode == 0:
        return True, ""
    err = (res.stderr or b"").decode("utf-8", "replace").strip().splitlines()
    message = err[-1] if err else f"exit code {res.returncode}"
    if "Nothing was written into output file" in message and "conversion failed" not in message.lower():
        message = "no frames produced (encoder/output rejected the stream)"
    return False, message[:240]


def _smoke_codec_args(encoder: str) -> List[str]:
    if encoder.endswith("_nvenc"):
        return ["-pix_fmt", "yuv420p"]
    if encoder.endswith("_amf"):
        return ["-quality", "speed", "-pix_fmt", "yuv420p"]
    if encoder.endswith("_qsv"):
        return ["-global_quality", "26", "-pix_fmt", "nv12"]
    if encoder.endswith("_mf"):
        return ["-b:v", "4M", "-pix_fmt", "yuv420p"]
    return ["-pix_fmt", "yuv420p"]


def detect_hardware_encoders(ffmpeg: Optional[str], encoders: Optional[List[str]] = None,
                             force: bool = False) -> HardwareReport:
    """Fill probe results for every candidate encoder (cached per FFmpeg build).

    A cached report without probes was built before FFmpeg was known; reusing it
    would permanently report "no hardware encoder", so it is rebuilt.
    """
    ffmpeg_key = ffmpeg or ""
    cache = _CACHE.get("report")
    if (cache is not None and not force and cache.probes and cache.detected_at > 0
            and _CACHE.get("ffmpeg") in (None, ffmpeg_key)):
        return cache
    report = _collect(ffmpeg, encoders or [])
    _CACHE["report"] = report
    _CACHE["ffmpeg"] = ffmpeg_key
    return report


def _collect(ffmpeg: Optional[str], encoders: List[str]) -> HardwareReport:
    total, available = memory_status()
    report = HardwareReport(
        cpu_name=cpu_name(),
        logical_cpus=os.cpu_count() or 1,
        physical_cores=physical_cores(),
        ram_total_mb=total,
        ram_available_mb=available,
        gpus=gpu_list(),
        detected_at=time.time(),
    )
    for name, vendor in HW_ENCODER_CANDIDATES:
        probe = EncoderProbe(name=name, vendor=vendor, listed=name in encoders)
        if probe.listed and ffmpeg:
            t0 = time.time()
            ok, err = smoke_test_encoder(ffmpeg, name)
            probe.elapsed = time.time() - t0
            probe.verified = ok
            probe.error = err
            log.info("Encoder %-10s %s%s", name, "verified" if ok else "UNUSABLE",
                     "" if ok else f" ({err})")
        report.probes.append(probe)
    return report


# ---------------------------------------------------------------------------
# Chromium GPU acceleration
# ---------------------------------------------------------------------------
def chromium_gpu_probe(channel: str = "", headless: bool = True) -> tuple:
    """Launch Chromium once and ask it what renderer it got.  (accel, detail)."""
    try:
        from playwright.sync_api import sync_playwright
        from core.browser_manager import gpu_args

        with sync_playwright() as p:
            kwargs = {"headless": headless, "args": gpu_args(enabled=True, headless=headless)}
            if channel:
                kwargs["channel"] = channel
            try:
                browser = p.chromium.launch(**kwargs)
            except Exception:
                kwargs.pop("channel", None)
                browser = p.chromium.launch(**kwargs)
            try:
                page = browser.new_page()
                page.set_content("<html><body style='background:#123'></body></html>")
                info = page.evaluate(
                    """() => {
                        const c = document.createElement('canvas');
                        const gl = c.getContext('webgl') || c.getContext('experimental-webgl');
                        if (!gl) { return { webgl: false, renderer: '', vendor: '' }; }
                        const ext = gl.getExtension('WEBGL_debug_renderer_info');
                        return { webgl: true,
                                 renderer: ext ? gl.getParameter(ext.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER),
                                 vendor: ext ? gl.getParameter(ext.UNMASKED_VENDOR_WEBGL) : gl.getParameter(gl.VENDOR) };
                    }"""
                )
            finally:
                browser.close()
        renderer = str(info.get("renderer") or "")
        software = not info.get("webgl") or any(
            k in renderer.lower() for k in ("swiftshader", "software", "llvmpipe", "basic render"))
        detail = renderer or "WebGL unavailable"
        return (not software), detail
    except Exception as exc:
        return False, f"probe failed: {exc}"


# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------
_CACHE: Dict[str, HardwareReport] = {}
# Re-entrant: cached_hardware() -> detect_hardware_encoders() takes it twice.
_LOCK = threading.RLock()


def cached_hardware(force: bool = False, ffmpeg: Optional[str] = None,
                    encoders: Optional[List[str]] = None) -> HardwareReport:
    with _LOCK:
        return detect_hardware_encoders(ffmpeg, encoders, force=force)


def set_chromium_result(accel: Optional[bool], detail: str = "") -> None:
    report = _CACHE.get("report")
    if report is not None:
        report.chromium_gpu_accel = accel
        report.chromium_gpu_detail = detail


def reset_cache() -> None:
    with _LOCK:
        _CACHE.clear()


def describe() -> str:
    return cached_hardware().formatted()
