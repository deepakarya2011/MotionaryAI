"""FFmpeg / FFprobe discovery, capability probing and helper utilities."""
from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from utils.logger import get_logger

log = get_logger("ffmpeg")

_CREATION_FLAGS = 0x08000000 if platform.system() == "Windows" else 0

COMMON_SEARCH_DIRS = [
    r"C:\Program Files\ffmpeg\bin",
    r"C:\Program Files (x86)\ffmpeg\bin",
    r"C:\ffmpeg\bin",
    r"C:\ffmpeg",
    os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WinGet\Links"),
    os.path.expandvars(r"%LOCALAPPDATA%\Programs\ffmpeg\bin"),
    os.path.expandvars(r"%USERPROFILE%\scoop\shims"),
    os.path.expandvars(r"%ProgramData%\chocolatey\bin"),
    "/usr/local/bin",
    "/usr/bin",
    "/opt/homebrew/bin",
]


def run_hidden(args: List[str], timeout: float = 20.0, **kwargs) -> subprocess.CompletedProcess:
    """Run a subprocess without spawning a console window on Windows."""
    kwargs.setdefault("capture_output", True)
    return subprocess.run(
        args,
        timeout=timeout,
        creationflags=_CREATION_FLAGS,
        **kwargs,
    )


def _probe_exe(path: str) -> bool:
    try:
        res = run_hidden([path, "-version"], timeout=10)
        return res.returncode == 0
    except Exception:
        return False


def find_executable(name: str, explicit: str = "") -> Optional[str]:
    """Locate ffmpeg/ffprobe. Order: explicit path -> PATH -> common install dirs."""
    if explicit and Path(explicit).is_file() and _probe_exe(explicit):
        return str(Path(explicit))
    found = shutil.which(name) or shutil.which(name + ".exe")
    if found and _probe_exe(found):
        return found
    exe_name = name + (".exe" if platform.system() == "Windows" else "")
    for d in COMMON_SEARCH_DIRS:
        candidate = Path(d) / exe_name
        if candidate.is_file() and _probe_exe(str(candidate)):
            return str(candidate)
    # Deep scan of Program Files for ffmpeg folders (covers custom folder names).
    if platform.system() == "Windows":
        for root in ("C:\\Program Files", "C:\\Program Files (x86)", "C:\\"):
            try:
                for entry in Path(root).iterdir():
                    if entry.is_dir() and "ffmpeg" in entry.name.lower():
                        for sub in (entry / "bin" / exe_name, entry / exe_name):
                            if sub.is_file() and _probe_exe(str(sub)):
                                return str(sub)
            except Exception:
                continue
    return None


@dataclass
class FfmpegInfo:
    ffmpeg: Optional[str] = None
    ffprobe: Optional[str] = None
    version: str = ""
    encoders: List[str] = field(default_factory=list)
    hardware_encoders: List[str] = field(default_factory=list)
    error: str = ""

    @property
    def available(self) -> bool:
        return bool(self.ffmpeg and self.ffprobe)

    def has_encoder(self, name: str) -> bool:
        return name in self.encoders

    def summary(self) -> str:
        if not self.available:
            return "FFmpeg not found" + (f" ({self.error})" if self.error else "")
        return f"FFmpeg {self.version} — {len(self.encoders)} encoders"

    def status_text(self) -> str:
        if not self.available:
            return "FFmpeg / FFprobe not detected. Install FFmpeg or set the path in Settings."
        hw = self.verified_hardware_encoder()
        gpu = f"{hw} hardware encoder" if hw else "CPU encoding (no verified hardware encoder)"
        return f"FFmpeg {self.version} detected · {gpu}"

    # -- hardware detection -------------------------------------------------
    def has(self, name: str) -> bool:
        return self.has_encoder(name)

    def verified_hardware_encoder(self) -> str:
        """First encoder from :func:`detect_hardware_encoders` that really encodes."""
        try:
            from utils.hardware import cached_hardware

            return cached_hardware().first_encoder() or ""
        except Exception:
            return ""


def detect_ffmpeg(explicit_ffmpeg: str = "", explicit_ffprobe: str = "") -> FfmpegInfo:
    info = FfmpegInfo()
    info.ffmpeg = find_executable("ffmpeg", explicit_ffmpeg)
    info.ffprobe = find_executable("ffprobe", explicit_ffprobe)
    if info.ffmpeg:
        try:
            res = run_hidden([info.ffmpeg, "-hide_banner", "-version"], timeout=20)
            first_line = (res.stdout or b"").decode("utf-8", "replace").splitlines()[0]
            info.version = first_line.split("Copyright")[0].replace("ffmpeg version", "").strip()
        except Exception as exc:  # pragma: no cover - defensive
            info.error = str(exc)
        try:
            res = run_hidden([info.ffmpeg, "-hide_banner", "-encoders"], timeout=20)
            for line in (res.stdout or b"").decode("utf-8", "replace").splitlines():
                parts = line.split()
                if len(parts) >= 2 and parts[0].startswith("V"):
                    info.encoders.append(parts[1])
            # "Listed" is not "working": NVENC/AMF/QSV builds name encoders that
            # fail without the matching driver or GPU.  Only verified encoders
            # (see utils.hardware, which test-encodes) are reported below.
        except Exception as exc:  # pragma: no cover
            info.error = str(exc)
        info.hardware_encoders = []
        try:
            from utils.hardware import detect_hardware_encoders

            report = detect_hardware_encoders(info.ffmpeg, info.encoders)
            info.hardware_encoders = [p.name for p in report.verified() if p.name in info.encoders]
        except Exception as exc:  # pragma: no cover - defensive
            log.debug("hardware encoder detection failed: %s", exc)
    else:
        info.error = "ffmpeg executable not found"
    if not info.ffprobe:
        info.error = "ffprobe executable not found"
    return info


# ---------------------------------------------------------------------------
# Probing media files
# ---------------------------------------------------------------------------
def probe_media(ffprobe: str, path: str) -> Dict:
    """Return parsed ffprobe JSON for a media file."""
    res = run_hidden(
        [
            ffprobe, "-v", "error", "-print_format", "json",
            "-show_format", "-show_streams", str(path),
        ],
        timeout=60,
    )
    if res.returncode != 0:
        raise RuntimeError((res.stderr or b"").decode("utf-8", "replace").strip() or "ffprobe failed")
    return json.loads((res.stdout or b"{}").decode("utf-8", "replace"))


def media_summary(info: Dict) -> Dict:
    """Condense ffprobe output into the fields the app cares about."""
    fmt = info.get("format", {}) or {}
    streams = info.get("streams", []) or []
    video = next((s for s in streams if s.get("codec_type") == "video"), {})
    audio = next((s for s in streams if s.get("codec_type") == "audio"), {})
    fps = 0.0
    rate = video.get("avg_frame_rate") or video.get("r_frame_rate") or "0/0"
    try:
        num, den = rate.split("/")
        fps = float(num) / float(den) if float(den) else 0.0
    except Exception:
        pass
    return {
        "duration": float(fmt.get("duration", 0.0) or 0.0),
        "size": int(fmt.get("size", 0) or 0),
        "bit_rate": int(fmt.get("bit_rate", 0) or 0),
        "format_name": fmt.get("format_name", ""),
        "video_codec": video.get("codec_name", ""),
        "width": int(video.get("width", 0) or 0),
        "height": int(video.get("height", 0) or 0),
        "fps": round(fps, 3),
        "pix_fmt": video.get("pix_fmt", ""),
        "nb_frames": int(video.get("nb_frames", 0) or 0),
        "has_audio": bool(audio),
        "audio_codec": audio.get("codec_name", ""),
    }


def count_frames(ffprobe: str, path: str) -> int:
    info = probe_media(ffprobe, path)
    summary = media_summary(info)
    if summary["nb_frames"]:
        return summary["nb_frames"]
    res = run_hidden(
        [ffprobe, "-v", "error", "-select_streams", "v:0", "-count_packets",
         "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", str(path)],
        timeout=300,
    )
    try:
        return int((res.stdout or b"0").decode().strip().split(",")[0] or 0)
    except Exception:
        return 0


def extract_poster(ffmpeg: str, path: str, out_png: str, time_seconds: float = 0.0) -> bool:
    """Grab a single frame from a video into a PNG (used for asset thumbnails)."""
    try:
        res = run_hidden(
            [ffmpeg, "-y", "-v", "error", "-ss", f"{max(0.0, time_seconds):.3f}", "-i", str(path),
             "-frames:v", "1", "-vf", "scale=320:-2", out_png],
            timeout=60,
        )
        return res.returncode == 0 and Path(out_png).exists()
    except Exception:
        return False


def parse_ffmpeg_progress(line: str) -> Optional[Dict[str, str]]:
    """Parse one `-progress pipe:1` key=value line."""
    if "=" not in line:
        return None
    key, _, value = line.strip().partition("=")
    return {key: value}


def timecode_string(seconds: float, fps: int = 60) -> str:
    if seconds < 0:
        seconds = 0
    total_frames = int(round(seconds * fps))
    frames = total_frames % max(1, fps)
    total_seconds = total_frames // max(1, fps)
    mm, ss = divmod(total_seconds, 60)
    hh, mm = divmod(mm, 60)
    if hh:
        return f"{hh:02d}:{mm:02d}:{ss:02d}:{frames:02d}"
    return f"{mm:02d}:{ss:02d}:{frames:02d}"

def extract_frame_grid(ffmpeg: str, path: str, out_dir: str, times: List[float],
                       width: int = 640, prefix: str = "f", timeout: float = 600.0) -> List[str]:
    """Extract one PNG per timestamp (local frame extraction, exact seek per frame).

    Returns the written file paths in the order of ``times`` (frames that could
    not be read are skipped and reported by a shorter list).  Analysis only: the
    source file is read, never written.
    """
    out: List[str] = []
    directory = Path(out_dir)
    directory.mkdir(parents=True, exist_ok=True)
    for index, seconds in enumerate(times):
        target = directory / f"{prefix}_{index:05d}.png"
        try:
            res = run_hidden(
                [ffmpeg, "-y", "-v", "error", "-ss", f"{max(0.0, float(seconds)):.3f}",
                 "-i", str(path), "-frames:v", "1", "-vf", f"scale={int(width)}:-2", str(target)],
                timeout=min(120.0, timeout),
            )
        except Exception:
            continue
        if res.returncode == 0 and target.exists() and target.stat().st_size > 0:
            out.append(str(target))
    return out


def detect_scene_changes(ffmpeg: str, path: str, threshold: float = 0.32,
                         max_seconds: float = 1200.0) -> List[float]:
    """Scene-change timestamps (seconds) from FFmpeg's ``select`` frame score.

    Runs the built-in scene detector and reads the printed ``pts_time`` values.
    A failure returns an empty list: scene cuts are an optimisation for the
    analysis sampling, never a hard requirement.
    """
    try:
        res = subprocess.run(
            [ffmpeg, "-hide_banner", "-nostats", "-i", str(path),
             "-vf", f"select='gt(scene,{float(threshold)})',metadata=print:file=-",
             "-an", "-f", "null", "-"],
            capture_output=True, timeout=max(60.0, min(max_seconds * 4.0, 1800.0)),
            creationflags=_CREATION_FLAGS,
        )
    except Exception:
        return []
    text = (res.stdout or b"").decode("utf-8", "replace") + \
        (res.stderr or b"").decode("utf-8", "replace")
    times: List[float] = []
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("pts_time:"):
            continue
        try:
            value = float(line.split(":", 1)[1].strip())
        except ValueError:
            continue
        if value == value and value not in (float("inf"), float("-inf")) and value >= 0:
            times.append(round(value, 3))
    ordered = sorted(set(times))
    return [t for i, t in enumerate(ordered) if i == 0 or t - ordered[i - 1] > 0.2]
