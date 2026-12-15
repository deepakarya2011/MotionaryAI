"""System information: Python, display, GPU, Playwright/Chromium availability."""
from __future__ import annotations

import os
import platform
from dataclasses import dataclass
from pathlib import Path
from typing import List

from utils.ffmpeg_utils import run_hidden
from utils.logger import get_logger

log = get_logger("system")


@dataclass
class SystemInfo:
    python_version: str
    platform: str
    machine: str
    logical_cpus: int
    memory_gb: float
    gpus: List[str]
    playwright_version: str
    chromium_ready: bool
    chromium_detail: str
    pyside6_version: str

    def formatted(self) -> str:
        return (
            f"Python {self.python_version} · {self.platform} ({self.machine})\n"
            f"CPU: {self.logical_cpus} logical cores · RAM: {self.memory_gb:.1f} GB\n"
            f"GPU: {', '.join(self.gpus) if self.gpus else 'unknown'}\n"
            f"PySide6 {self.pyside6_version}\n"
            f"Playwright {self.playwright_version}\n"
            f"Chromium: {'ready — ' if self.chromium_ready else 'NOT READY — '}{self.chromium_detail}"
        )


def _memory_gb() -> float:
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
            return status.ullTotalPhys / (1024 ** 3)
    except Exception:
        pass
    return 0.0


def _gpus() -> List[str]:
    if platform.system() != "Windows":
        return []
    try:
        res = run_hidden(
            ["wmic", "path", "win32_VideoController", "get", "name"], timeout=15
        )
        lines = [
            ln.strip()
            for ln in (res.stdout or b"").decode("utf-8", "ignore").splitlines()[1:]
            if ln.strip()
        ]
        if lines:
            return lines
    except Exception:
        pass
    try:
        res = run_hidden(
            ["powershell", "-NoProfile", "-Command",
             "(Get-CimInstance Win32_VideoController).Name"], timeout=20
        )
        return [
            ln.strip()
            for ln in (res.stdout or b"").decode("utf-8", "ignore").splitlines()
            if ln.strip()
        ]
    except Exception:
        return []


def playwright_browsers_dir() -> Path:
    env = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if env and env not in ("0", "default"):
        return Path(env)
    if platform.system() == "Windows":
        return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "ms-playwright"
    return Path.home() / ".cache" / "ms-playwright"


def chromium_status() -> tuple:
    """Return (ready: bool, executable_path_or_message: str)."""
    try:
        from playwright.sync_api import sync_playwright  # noqa: F401
    except Exception:
        return False, "playwright python package not installed (pip install playwright)"
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            path = p.chromium.executable_path
            if path and Path(path).exists():
                return True, path
            return False, f"chromium not downloaded ({path}). Run: python -m playwright install chromium"
    except Exception as exc:
        return False, f"cannot start playwright: {exc}"


def playwright_version() -> str:
    try:
        from importlib.metadata import version

        return version("playwright")
    except Exception:
        return "not installed"


def pyside_version() -> str:
    try:
        import PySide6

        return PySide6.__version__
    except Exception:
        return "not installed"


def collect_system_info() -> SystemInfo:
    ready, detail = chromium_status()
    return SystemInfo(
        python_version=platform.python_version(),
        platform=f"{platform.system()} {platform.release()}",
        machine=platform.machine(),
        logical_cpus=os.cpu_count() or 1,
        memory_gb=_memory_gb(),
        gpus=_gpus(),
        playwright_version=playwright_version(),
        chromium_ready=ready,
        chromium_detail=detail,
        pyside6_version=pyside_version(),
    )
