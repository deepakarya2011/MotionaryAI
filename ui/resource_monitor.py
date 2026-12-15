"""Resource monitor: CPU / RAM / GPU / render throughput (Part 7).

Values are sampled with native OS calls (no psutil dependency):

* CPU %      — ``GetSystemTimes`` (Windows) or ``/proc/stat`` deltas
* RAM        — ``GlobalMemoryStatusEx`` / ``/proc/meminfo``
* GPU %      — ``GPU Engine\\Utilization Percentage`` perf counters through
               PowerShell, only when the counters exist
* GPU memory — ``GPU Adapter Memory\\Dedicated Usage``, only when exposed

Anything the OS does not expose is shown as ``N/A`` — never a made-up number.
"""
from __future__ import annotations

import platform
import subprocess
import time
from dataclasses import dataclass
from typing import Dict, Optional

from PySide6.QtCore import QObject, QThread, QTimer, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

from ui.widgets import LabeledValue
from utils.logger import get_logger

log = get_logger("resources")

_CREATION_FLAGS = 0x08000000 if platform.system() == "Windows" else 0


# ---------------------------------------------------------------------------
# Sampling primitives
# ---------------------------------------------------------------------------
def cpu_percent() -> Optional[float]:
    """System-wide CPU utilisation since the previous call (None = unavailable)."""
    if platform.system() == "Windows":
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.windll.kernel32

            class FILETIME(ctypes.Structure):
                _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

            def to_int(ft):
                return (ft.dwHighDateTime << 32) | ft.dwLowDateTime

            idle, kernel, user = FILETIME(), FILETIME(), FILETIME()
            if not kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
                return None
            now = (to_int(idle), to_int(kernel), to_int(user))
            state = _state.get("cpu")
            _state["cpu"] = now
            if state is None:
                return None
            d_idle = now[0] - state[0]
            d_kernel = now[1] - state[1]
            d_user = now[2] - state[2]
            total = d_kernel + d_user  # kernel time already includes idle
            if total <= 0:
                return None
            return max(0.0, min(100.0, (1.0 - d_idle / total) * 100.0))
        except Exception:
            return None
    try:
        with open("/proc/stat", "r", encoding="utf-8") as fh:
            parts = [int(x) for x in fh.readline().split()[1:]]
        idle = parts[3] + (parts[4] if len(parts) > 4 else 0)
        total = sum(parts)
        state = _state.get("cpu")
        _state["cpu"] = (idle, total)
        if state is None:
            return None
        d_idle, d_total = idle - state[0], total - state[1]
        return max(0.0, min(100.0, (1.0 - d_idle / max(1, d_total)) * 100.0))
    except Exception:
        return None


def ram_usage() -> tuple:
    """(used_mb, total_mb) or (None, None)."""
    from utils.hardware import memory_status

    total, available = memory_status()
    if total is None:
        return None, None
    used = total - (available or 0)
    return used, total


GPU_COUNTER_SCRIPT = (
    "$ErrorActionPreference='SilentlyContinue';"
    "$s=Get-Counter '\\GPU Engine(*)\\Utilization Percentage','\\GPU Adapter Memory(*)\\Dedicated Usage' "
    "-ErrorAction SilentlyContinue;"
    "if($s){$u=0.0;$m=0;foreach($x in $s.CounterSamples){"
    "if($x.Path -like '*utilization percentage*'){$u+=[double]$x.CookedValue}"
    "else{if($x.CookedValue -gt $m){$m=[double]$x.CookedValue}}};"
    "Write-Output ('{0:N1}|{1:N0}' -f $u,($m/1MB))}else{Write-Output 'NA'}"
)


def gpu_usage() -> tuple:
    """(util_percent or None, vram_used_mb or None) — N/A when counters are missing."""
    if platform.system() != "Windows":
        return None, None
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", GPU_COUNTER_SCRIPT],
            capture_output=True, timeout=12, creationflags=_CREATION_FLAGS,
        )
        raw = (proc.stdout or b"").decode("utf-8", "ignore").strip()
        if not raw or raw.startswith("NA"):
            return None, None
        util, mem = raw.split("|", 1)
        util_v = max(0.0, min(100.0, float(util.replace(",", "."))))
        mem_v = int(float(mem)) if mem else 0
        return util_v, (mem_v if mem_v > 0 else None)
    except Exception:
        return None, None


_state: Dict[str, object] = {}


@dataclass
class ResourceSample:
    cpu: Optional[float] = None
    ram_used_mb: Optional[int] = None
    ram_total_mb: Optional[int] = None
    gpu: Optional[float] = None
    gpu_mem_mb: Optional[int] = None


class _GpuPoller(QThread):
    """Run the potentially slow Windows GPU-counter subprocess off the UI thread."""

    sampled = Signal(object)

    def run(self) -> None:
        self.sampled.emit(gpu_usage())

class ResourceSampler(QObject):
    _gpu_result = Signal(object)
    """Polls resource usage on a timer; GPU polling is slower than CPU/RAM."""

    sampled = Signal(object)  # ResourceSample

    def __init__(self, gpu_interval_ms: int = 2500, parent=None):
        super().__init__(parent)
        self._preview_playback = False
        self._timer = QTimer(self)
        self._timer.setInterval(1200)
        self._timer.timeout.connect(self._tick)
        self._gpu_timer = QTimer(self)
        self._normal_gpu_interval_ms = max(1000, gpu_interval_ms)
        self._gpu_timer.setInterval(self._normal_gpu_interval_ms)
        self._gpu_timer.timeout.connect(self._poll_gpu)
        self._last_gpu = (None, None)
        self._gpu_busy = False
        self._gpu_worker = None
        self._gpu_result.connect(self._on_gpu_result)
        self.sample = ResourceSample()

    def start(self) -> None:
        cpu_percent()  # prime the delta
        self._timer.start()
        self._gpu_timer.start()
        self._poll_gpu()

    def stop(self) -> None:
        self._timer.stop()
        self._gpu_timer.stop()

    def set_preview_playback(self, playing: bool) -> None:
        """Pause the expensive GPU-counter query during active preview."""
        self._preview_playback = bool(playing)
        interval = 15000 if self._preview_playback else self._normal_gpu_interval_ms
        self._gpu_timer.setInterval(interval)
        if not self._preview_playback and self._gpu_timer.isActive():
            QTimer.singleShot(120, self._poll_gpu)

    def set_measure_enabled(self, enabled: bool, reason: str = "") -> None:
        """Stop/restart the OS counter measurements (used around more probes)."""
        if enabled:
            if not self._timer.isActive():
                self._timer.start()
            if not self._gpu_timer.isActive() and not self._preview_playback:
                self._gpu_timer.start()
        else:
            self._timer.stop()
            self._gpu_timer.stop()
            if reason:
                log.debug("Resource measurement paused: %s", reason)

    @property
    def running(self) -> bool:
        return self._timer.isActive()

    def _tick(self) -> None:
        sample = ResourceSample(
            cpu=cpu_percent(),
            ram_used_mb=None,
            ram_total_mb=None,
            gpu=self._last_gpu[0],
            gpu_mem_mb=self._last_gpu[1],
        )
        used, total = ram_usage()
        sample.ram_used_mb, sample.ram_total_mb = used, total
        self.sample = sample
        self.sampled.emit(sample)

    def _poll_gpu(self) -> None:
        if self._preview_playback or self._gpu_busy:
            return
        self._gpu_busy = True
        worker = _GpuPoller(self)
        self._gpu_worker = worker
        worker.sampled.connect(self._gpu_result.emit)
        worker.finished.connect(lambda w=worker: self._finish_gpu_worker(w))
        worker.start()

    def _on_gpu_result(self, result) -> None:
        self._last_gpu = result if isinstance(result, tuple) and len(result) == 2 else (None, None)

    def _finish_gpu_worker(self, worker) -> None:
        if worker is self._gpu_worker:
            self._gpu_worker = None
            self._gpu_busy = False
        worker.deleteLater()


def fmt_pct(value: Optional[float]) -> str:
    return "N/A" if value is None else f"{value:.0f}%"


def fmt_mb(value: Optional[int]) -> str:
    return "N/A" if not value else f"{value / 1024:.1f} GB"


# ---------------------------------------------------------------------------
# Panel
# ---------------------------------------------------------------------------
class ResourceMonitor(QWidget):
    """Compact monitor for CPU / RAM / GPU and the current render job."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Panel")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Maximum)
        self._last_frame_at: Optional[float] = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 6, 10, 8)
        outer.setSpacing(4)
        title = QLabel("SYSTEM RESOURCES")
        title.setObjectName("SectionTitle")
        outer.addWidget(title)

        grid = QHBoxLayout()
        grid.setSpacing(10)
        self.lbl_cpu = LabeledValue("CPU")
        self.lbl_ram = LabeledValue("RAM")
        self.lbl_gpu = LabeledValue("GPU")
        self.lbl_gpu_mem = LabeledValue("GPU memory")
        for w in (self.lbl_cpu, self.lbl_ram, self.lbl_gpu, self.lbl_gpu_mem):
            w.setMinimumWidth(74)
            grid.addWidget(w, 1)
        outer.addLayout(grid)

        row2 = QHBoxLayout()
        row2.setSpacing(10)
        self.lbl_fps = LabeledValue("Render FPS")
        self.lbl_frames = LabeledValue("Frames")
        self.lbl_eta = LabeledValue("Remaining")
        self.lbl_encoder = LabeledValue("Encoder")
        for w in (self.lbl_fps, self.lbl_frames, self.lbl_eta, self.lbl_encoder):
            w.setMinimumWidth(74)
            row2.addWidget(w, 1)
        outer.addLayout(row2)

        self.set_idle("Idle")

    # ------------------------------------------------------------------
    def set_hardware_hint(self, text: str) -> None:
        self.lbl_encoder.set_value(text)
        self.lbl_encoder.setToolTip(text)

    def apply_sample(self, sample: ResourceSample) -> None:
        self.lbl_cpu.set_value(fmt_pct(sample.cpu))
        if sample.ram_total_mb:
            pct = 100.0 * (sample.ram_used_mb or 0) / sample.ram_total_mb
            self.lbl_ram.set_value(f"{pct:.0f}% · {fmt_mb(sample.ram_used_mb)}")
        else:
            self.lbl_ram.set_value("N/A")
        self.lbl_gpu.set_value("N/A" if sample.gpu is None else fmt_pct(sample.gpu))
        self.lbl_gpu_mem.set_value("N/A" if sample.gpu_mem_mb is None else fmt_mb(sample.gpu_mem_mb))

    def set_job(self, done: int, total: int, fps: float, eta: Optional[float]) -> None:
        now = time.time()
        delta = 0.0
        if self._last_frame_at is not None:
            delta = now - self._last_frame_at
        self._last_frame_at = now
        shown_fps = (1.0 / delta) if delta > 0.05 else fps
        self.lbl_fps.set_value(f"{shown_fps:.1f}")
        self.lbl_frames.set_value(f"{done} / {total}")
        if eta is None or done >= total:
            self.lbl_eta.set_value("—" if done >= total else "N/A")
        else:
            s = int(eta)
            self.lbl_eta.set_value(f"{s // 60}m {s % 60:02d}s" if s >= 60 else f"{s}s")

    def set_idle(self, text: str = "Idle") -> None:
        self._last_frame_at = None
        self.lbl_fps.set_value("—")
        self.lbl_frames.set_value("—")
        self.lbl_eta.set_value("—")
        self.lbl_fps.setToolTip(text)

    def set_encoder(self, text: str) -> None:
        self.lbl_encoder.set_value(text or "—")
