"""Local Speech-to-Text with the official OpenAI Whisper package (no cloud API).

This module is the *local* speech stage of Voiceover to Motion.  It uses the
official ``openai-whisper`` package and the official model weights from OpenAI's
release URLs - audio never leaves the machine:

    audio file ──► whisper.load_model(size, device, download_root)  ──► transcribe()

Design rules (they are the acceptance criteria):

* **No API key, no network for inference.**  The only network access is the
  explicit, user-confirmed *model download* through Whisper's own loader.
* **Heavy imports stay lazy.**  ``torch``/``whisper`` are imported only when a
  model is actually loaded, so the application (and every test) starts without
  them.
* **Never break the main environment.**  Torch/CUDA is *inspected*, never
  installed or upgraded.  Whisper can run in a separate environment
  (:func:`install_whisper_environment`) and be called through the bridge in this
  module, so an existing NumPy/Torch/ComfyUI setup is left untouched.
* **Never exhaust GPU memory.**  Each model size has a VRAM estimate; a model is
  only loaded on CUDA when it plausibly fits, the device is chosen before any
  download, and a CUDA failure falls back to CPU with a clear message.
* **One copy per model.**  Loaded models are cached and reused for later jobs;
  :func:`unload` frees them safely.
* **Original language & script.**  ``task="transcribe"`` keeps the spoken language
  verbatim; ``task="translate"`` is the opt-in English translation.
* **Progress, cancel, cleanup.**  Jobs run in a background Qt worker that reports
  model loading, transcription progress, processed audio and elapsed time, and
  can be cancelled; temporary files are removed in a ``finally`` block.
* **Privacy.**  Transcript text is never logged (only counts/language/timing).
"""
from __future__ import annotations

import contextlib
import gc
import hashlib
import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from utils.logger import get_logger

log = get_logger("whisper")

#: Provider label used everywhere in the UI / stage configuration.
PROVIDER_LABEL = "Whisper Local — Audio stays on this computer"
#: Short label for tight spaces (stage dropdowns keep the full one).
PROVIDER_SHORT = "Whisper Local"
#: Official PyPI distribution name.
PIP_NAME = "openai-whisper"
#: Official repository (used by the install hint only).
PIP_SPEC = "openai-whisper>=20231117"


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class WhisperModel:
    """One official Whisper model size and the hardware it needs."""

    key: str                 # name understood by ``whisper.load_model``
    label: str
    params: str
    download_mb: int         # approx. weight size on disk
    ram_mb: int              # approx. RAM/VRAM for inference
    multilingual: bool
    english_only: bool = False
    note: str = ""
    recommended_for: str = ""

    @property
    def bytes(self) -> int:
        return int(self.download_mb) * 1024 * 1024


#: Official sizes, multilingual and the ``.en`` English-only variants.
WHISPER_MODELS: List[WhisperModel] = [
    WhisperModel("tiny", "Tiny", "39 M", 75, 400, True,
                 recommended_for="Quick drafts"),
    WhisperModel("tiny.en", "Tiny (English only)", "39 M", 75, 400, False, True,
                 recommended_for="Fast English drafts"),
    WhisperModel("base", "Base", "74 M", 140, 700, True, recommended_for="Short clips"),
    WhisperModel("base.en", "Base (English only)", "74 M", 140, 700, False, True,
                 recommended_for="English clips"),
    WhisperModel("small", "Small (multilingual)", "244 M", 470, 1600, True,
                 note="Recommended default for Hindi / Hinglish / English on a 6 GB GPU.",
                 recommended_for="Hindi, Hinglish and English (default)"),
    WhisperModel("small.en", "Small (English only)", "244 M", 470, 1600, False, True,
                 recommended_for="English only"),
    WhisperModel("medium", "Medium (multilingual)", "769 M", 1500, 3300, True,
                 note="Higher accuracy; needs free GPU memory (6 GB is tight with video "
                      "analysis running). CPU works but is much slower.",
                 recommended_for="Higher accuracy (when GPU memory allows)"),
    WhisperModel("medium.en", "Medium (English only)", "769 M", 1500, 3300, False, True),
    WhisperModel("large", "Large (multilingual)", "1550 M", 3000, 6500, True,
                 note="Best accuracy; usually exceeds a 6 GB laptop GPU - expect the CPU "
                      "fallback (very slow, several times the audio length).",
                 recommended_for="Maximum accuracy on a large GPU"),
    WhisperModel("turbo", "Turbo (large-v3, multilingual)", "809 M", 1600, 5200, True,
                 note="Fast large-class model; needs more VRAM than 'small'. On a 6 GB GPU "
                      "run it only when video analysis is off - otherwise it uses the CPU.",
                 recommended_for="Fast high-quality output with a strong GPU"),
]

MODELS_BY_KEY: Dict[str, WhisperModel] = {model.key: model for model in WHISPER_MODELS}

#: Recommended default for an RTX 4050 Laptop (6 GB VRAM).
DEFAULT_MODEL = "small"
#: Most VRAM the application is willing to use by itself (fraction of a 6 GB GPU
#: is left for Chromium/WebGL and the desktop compositor).
GPU_SAFE_RESERVE_MB = 1200

#: Whisper uses the ISO 639-1 codes the tokenizer knows; this list is the safe set.
WHISPER_LANGUAGES: Dict[str, str] = {
    "": "Auto detect",
    "en": "English",
    "hi": "Hindi",
    "ur": "Urdu",
    "bn": "Bengali",
    "ta": "Tamil",
    "te": "Telugu",
    "mr": "Marathi",
    "gu": "Gujarati",
    "kn": "Kannada",
    "ml": "Malayalam",
    "pa": "Punjabi",
    "ne": "Nepali",
    "si": "Sinhala",
    "ar": "Arabic",
    "zh": "Chinese",
    "ja": "Japanese",
    "ko": "Korean",
    "ru": "Russian",
    "es": "Spanish",
    "fr": "French",
    "de": "German",
    "pt": "Portuguese",
    "it": "Italian",
    "nl": "Dutch",
    "tr": "Turkish",
    "id": "Indonesian",
    "vi": "Vietnamese",
    "th": "Thai",
    "uk": "Ukrainian",
    "pl": "Polish",
    "fa": "Persian",
}

LANGUAGE_NAMES: Dict[str, str] = {
    "en": "English", "hi": "Hindi", "ur": "Urdu", "bn": "Bengali", "ta": "Tamil",
    "te": "Telugu", "mr": "Marathi", "gu": "Gujarati", "kn": "Kannada", "ml": "Malayalam",
    "pa": "Punjabi", "ne": "Nepali", "si": "Sinhala", "ar": "Arabic", "zh": "Chinese",
    "ja": "Japanese", "ko": "Korean", "ru": "Russian", "es": "Spanish", "fr": "French",
    "de": "German", "pt": "Portuguese", "it": "Italian", "nl": "Dutch", "tr": "Turkish",
    "id": "Indonesian", "vi": "Vietnamese", "th": "Thai", "uk": "Ukrainian",
    "pl": "Polish", "fa": "Persian", "und": "Unknown",
}

TRANSCRIBE = "transcribe"
TRANSLATE = "translate"
TASKS = {TRANSCRIBE: "Transcribe (keep the spoken language)", TRANSLATE: "Translate to English"}


class WhisperError(RuntimeError):
    """A user-facing local-Whisper problem (missing dependency, download, memory…)."""


# ---------------------------------------------------------------------------
# Settings (persisted in AppSettings.whisper)
# ---------------------------------------------------------------------------
@dataclass
class WhisperSettings:
    """Local Whisper configuration (no secrets - there is no API key)."""

    model: str = DEFAULT_MODEL
    device: str = "auto"            # auto | cuda | cpu
    language: str = ""              # "" = auto detect, otherwise an ISO code
    task: str = TRANSCRIBE
    word_timestamps: bool = True
    cache_dir: str = ""             # "" = %APPDATA%\MotionForge\whisper_models
    environment: str = "auto"       # auto | main | separate
    enabled: bool = True

    def __post_init__(self) -> None:
        if self.model not in MODELS_BY_KEY:
            self.model = DEFAULT_MODEL
        if self.device not in ("auto", "cuda", "cpu"):
            self.device = "auto"
        if self.task not in TASKS:
            self.task = TRANSCRIBE
        if self.language not in WHISPER_LANGUAGES:
            self.language = ""
        if self.environment not in ("auto", "main", "separate"):
            self.environment = "auto"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "model": self.model, "device": self.device, "language": self.language,
            "task": self.task, "word_timestamps": bool(self.word_timestamps),
            "cache_dir": self.cache_dir, "environment": self.environment,
            "enabled": bool(self.enabled),
        }

    @classmethod
    def from_dict(cls, data: Any) -> "WhisperSettings":
        if isinstance(data, WhisperSettings):
            return WhisperSettings(**data.to_dict())
        if not isinstance(data, dict):
            return cls()
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in data.items() if k in known})

    def cache_path(self) -> Path:
        return Path(self.cache_dir).expanduser() if self.cache_dir.strip() else default_cache_dir()


def default_cache_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home())
    return Path(base) / "MotionForge" / "whisper_models"


_MODEL_FILENAMES: Dict[str, str] = {
    "large": "large-v3.pt",
    "turbo": "large-v3-turbo.pt",
}
_FILENAME_TO_MODEL: Dict[str, str] = {v: k for k, v in _MODEL_FILENAMES.items()}


def model_filename(model: str) -> str:
    """The file name Whisper's loader uses for a size (``turbo`` → ``large-v3-turbo.pt``)."""
    return _MODEL_FILENAMES.get(model, f"{model}.pt")


def resolve_cached_model_path(settings: WhisperSettings, model: Optional[str] = None) -> Path:
    """Return the cached weight path in the configured dir or Whisper's default cache."""
    fname = model_filename(model or settings.model)
    configured = settings.cache_path() / fname
    if configured.is_file() or settings.cache_dir.strip():
        return configured
    standard = Path.home() / ".cache" / "whisper" / fname
    return standard if standard.is_file() else configured


def model_status(settings: WhisperSettings, model: Optional[str] = None) -> Dict[str, Any]:
    """Whether a model is already downloaded / cached (no network access)."""
    key = model or settings.model
    path = resolve_cached_model_path(settings, key)
    info = MODELS_BY_KEY.get(key)
    return {
        "model": key,
        "path": str(path),
        "downloaded": path.is_file(),
        "size_bytes": path.stat().st_size if path.is_file() else 0,
        "expected_bytes": info.bytes if info else 0,
        "cache_dir": str(path.parent),
    }


def cached_models(settings: WhisperSettings) -> List[str]:
    dirs = [settings.cache_path()]
    if not settings.cache_dir.strip():
        standard = Path.home() / ".cache" / "whisper"
        if standard not in dirs:
            dirs.append(standard)
    names = []
    for directory in dirs:
        if not directory.is_dir():
            continue
        for path in directory.glob("*.pt"):
            if not path.is_file():
                continue
            names.append(_FILENAME_TO_MODEL.get(path.name, path.stem))
    return sorted(set(names))


# ---------------------------------------------------------------------------
# Environment / dependency detection
# ---------------------------------------------------------------------------
SEPARATE_ENV_DIR = Path(__file__).resolve().parents[2] / ".venv-whisper"
#: Marker file written by :func:`install_whisper_environment` after a good install.
ENV_MARKER = "mf_whisper_ready.json"


def whisper_python() -> Path:
    """Interpreter of the separate Whisper environment."""
    return SEPARATE_ENV_DIR / ("Scripts" if os.name == "nt" else "bin") / (
        "python.exe" if os.name == "nt" else "python")


def _python_can_import(python: str | Path, module: str) -> bool:
    """Whether an interpreter can import ``module`` (used by the install check)."""
    try:
        result = subprocess.run([str(python), "-c", f"import {module}"], capture_output=True,
                                timeout=180, creationflags=_creation_flags())
    except Exception:  # noqa: BLE001 - probing must never raise
        return False
    return result.returncode == 0


def _creation_flags() -> int:
    return 0x08000000 if os.name == "nt" else 0


@dataclass
class WhisperStatus:
    """Everything the settings UI needs to explain what is (not) ready."""

    package_installed: bool = False
    package_version: str = ""
    torch_available: bool = False
    torch_version: str = ""
    torch_cuda_build: str = ""
    cuda_available: bool = False
    gpu_name: str = ""
    gpu_memory_mb: Optional[int] = None
    hardware_gpu_name: str = ""
    hardware_gpu_memory_mb: Optional[int] = None
    ffmpeg: str = ""
    interpreter: str = ""
    environment: str = "main"          # which interpreter provides Whisper
    separate_env_installed: bool = False
    models_cached: List[str] = field(default_factory=list)
    problem: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return dict(self.__dict__)

    def summary_lines(self) -> List[str]:
        cuda_line = (
            f"CUDA: available · {self.gpu_name}"
            + (f" ({self.gpu_memory_mb} MB VRAM)" if self.gpu_memory_mb else "")
            if self.cuda_available
            else "CUDA: not available (CPU only)"
            + (f" · detected GPU: {self.hardware_gpu_name} ({self.hardware_gpu_memory_mb} MB VRAM)"
               if self.hardware_gpu_name else "")
        )
        lines = [
            f"Whisper package: {'installed ' + self.package_version if self.package_installed else 'NOT installed'}",
            f"PyTorch: {'available ' + self.torch_version if self.torch_available else 'not available'}",
            cuda_line,
            f"FFmpeg: {self.ffmpeg or 'not found'}",
            f"Interpreter: {self.interpreter} ({self.environment})",
            f"Cached models: {', '.join(self.models_cached) if self.models_cached else 'none'}",
        ]
        if self.problem:
            lines.append("Problem: " + self.problem)
        return lines


def _probe_nvidia_smi() -> tuple:
    """Return ``(gpu_name, vram_mb)`` via nvidia-smi when Torch has no CUDA."""
    smi = shutil.which("nvidia-smi")
    if not smi:
        return "", None
    try:
        res = subprocess.run(
            [smi, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, timeout=5, creationflags=_creation_flags())
        if res.returncode != 0:
            return "", None
        first = (res.stdout or b"").decode("utf-8", "replace").strip().splitlines()[0]
        parts = [p.strip() for p in first.split(",")]
        name = parts[0] if parts else ""
        vram = int(float(parts[1])) if len(parts) > 1 and parts[1] else None
        return name, vram
    except Exception:  # noqa: BLE001 - optional hardware hint
        return "", None


def detect_status(settings: Optional[WhisperSettings] = None,
                  ffmpeg: Optional[str] = None) -> WhisperStatus:
    """Inspect installed packages / CUDA / FFmpeg (local probes only)."""
    settings = settings or WhisperSettings()
    status = WhisperStatus()
    status.separate_env_installed = whisper_python().is_file() and (
        SEPARATE_ENV_DIR / ENV_MARKER).is_file()
    php = whisper_python()
    main_python = sys.executable
    use_separate = settings.environment == "separate" or (
        settings.environment == "auto" and status.separate_env_installed)
    python = str(php) if use_separate and php.is_file() else main_python
    status.interpreter = python
    status.environment = "separate" if python != main_python else "main"

    if python == main_python:
        status.package_installed = _importable("whisper")
        if status.package_installed:
            status.package_version = _module_version("whisper")
        status.torch_available = _importable("torch")
        if status.torch_available:
            torch = sys.modules.get("torch")
            status.torch_version = str(getattr(torch, "__version__", "") or "")
            status.torch_cuda_build = str(getattr(torch, "version", None) and
                                          getattr(torch.version, "cuda", "") or "")
            try:
                status.cuda_available = bool(torch.cuda.is_available())
                if status.cuda_available:
                    status.gpu_name = str(torch.cuda.get_device_name(0))
                    props = torch.cuda.get_device_properties(0)
                    status.gpu_memory_mb = int(props.total_memory // (1024 * 1024))
            except Exception:  # noqa: BLE001 - a broken driver is "no CUDA"
                status.cuda_available = False
    else:
        probe = _probe_python(python)
        status.package_installed = bool(probe.get("whisper"))
        status.package_version = str(probe.get("whisper_version") or "")
        status.torch_available = bool(probe.get("torch"))
        status.torch_version = str(probe.get("torch_version") or "")
        status.torch_cuda_build = str(probe.get("torch_cuda") or "")
        status.cuda_available = bool(probe.get("cuda_available"))
        status.gpu_name = str(probe.get("gpu_name") or "")
        status.gpu_memory_mb = probe.get("gpu_memory_mb")
        if probe.get("error"):
            status.problem = str(probe["error"])

    if not status.cuda_available:
        hw_name, hw_vram = _probe_nvidia_smi()
        status.hardware_gpu_name = hw_name
        status.hardware_gpu_memory_mb = hw_vram
    else:
        status.hardware_gpu_name = status.gpu_name
        status.hardware_gpu_memory_mb = status.gpu_memory_mb

    if ffmpeg is None:
        try:
            from utils.ffmpeg_utils import find_executable  # noqa: PLC0415

            ffmpeg = find_executable("ffmpeg") or ""
        except Exception:  # noqa: BLE001
            ffmpeg = ""
    status.ffmpeg = str(ffmpeg or "")
    status.models_cached = cached_models(settings)
    if settings.enabled and not status.package_installed:
        status.problem = status.problem or (
            "The Whisper package is not installed. Use 'Install dependencies' in the Whisper "
            "settings.")
    return status


def _importable(module: str) -> bool:
    try:
        __import__(module)
        return True
    except Exception:  # noqa: BLE001 - missing/broken module
        return False


def _module_version(module: str) -> str:
    try:
        mod = __import__(module)
        return str(getattr(mod, "__version__", "") or "")
    except Exception:  # noqa: BLE001
        return ""


_PROBE_SOURCE = r"""
import json
out = {}
try:
    import whisper
    out["whisper"] = True
    out["whisper_version"] = getattr(whisper, "__version__", "") or ""
except Exception as exc:
    out["whisper"] = False
    out["whisper_error"] = str(exc)[:200]
try:
    import torch
    out["torch"] = True
    out["torch_version"] = torch.__version__
    out["torch_cuda"] = getattr(torch.version, "cuda", "") or ""
    out["cuda_available"] = bool(torch.cuda.is_available())
    if out["cuda_available"]:
        out["gpu_name"] = torch.cuda.get_device_name(0)
        out["gpu_memory_mb"] = int(torch.cuda.get_device_properties(0).total_memory // (1024 * 1024))
except Exception as exc:
    out["torch"] = False
    out.setdefault("error", str(exc)[:200])
print(json.dumps(out, ensure_ascii=False))
"""


def _probe_python(python: str | Path) -> Dict[str, Any]:
    try:
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
        result = subprocess.run([str(python), "-c", _PROBE_SOURCE], capture_output=True,
                                env=env, timeout=600, creationflags=_creation_flags())
    except Exception as exc:  # noqa: BLE001
        return {"error": f"Could not run {python}: {exc}"}
    text = (result.stdout or b"").decode("utf-8", "replace").strip().splitlines()
    if not text:
        return {"error": (result.stderr or b"").decode("utf-8", "replace")[-300:]}
    try:
        data = json.loads(text[-1])
    except ValueError:
        return {"error": "Unexpected probe output."}
    return data if isinstance(data, dict) else {}


# ---------------------------------------------------------------------------
# Device selection
# ---------------------------------------------------------------------------
def choose_device(requested: str, model: str, gpu_memory_mb: Optional[int],
                  cuda_available: bool) -> Dict[str, Any]:
    """Pick the generation device *before* anything is downloaded.

    ``auto`` uses CUDA only when it is available **and** the model plausibly fits
    in the free VRAM (weight size + activation headroom + a reserve for the rest of
    the application).  Otherwise it uses the CPU, which always works.
    """
    info = MODELS_BY_KEY.get(model, MODELS_BY_KEY[DEFAULT_MODEL])
    needed = info.ram_mb + GPU_SAFE_RESERVE_MB
    if requested == "cpu":
        return {"device": "cpu", "reason": "CPU selected", "fallback": cuda_available}
    if not cuda_available:
        return {"device": "cpu", "reason": "CUDA is not available on this machine"
                + (" (CPU selected)" if requested == "cuda" else " · CPU selected"),
                "fallback": requested == "cuda"}
    if requested == "cuda":
        if gpu_memory_mb and gpu_memory_mb < needed:
            return {"device": "cpu",
                    "reason": f"NVIDIA GPU selected but '{model}' needs about "
                              f"{needed} MB and the GPU has {gpu_memory_mb} MB · CPU selected",
                    "fallback": True}
        return {"device": "cuda", "reason": "NVIDIA GPU selected", "fallback": False}
    # auto
    if gpu_memory_mb and gpu_memory_mb >= needed:
        return {"device": "cuda",
                "reason": f"Auto: '{model}' fits in {gpu_memory_mb} MB VRAM", "fallback": False}
    return {"device": "cpu",
            "reason": f"Auto: '{model}' needs ~{needed} MB VRAM for the GPU and only "
                      f"{gpu_memory_mb or 0} MB is available · CPU selected",
            "fallback": cuda_available}


def compatibility_warning(model: str, gpu_memory_mb: Optional[int],
                          cuda_available: bool = True) -> str:
    """Text shown before a download when the model may not run on the GPU."""
    info = MODELS_BY_KEY.get(model)
    if info is None:
        return ""
    if not cuda_available or not gpu_memory_mb:
        hint = (f" ({gpu_memory_mb} MB GPU detected, but PyTorch CUDA is unavailable in this "
                "environment)" if gpu_memory_mb else "")
        return (f"CPU execution: '{info.label}' (~{info.download_mb} MB download, "
                f"~{info.ram_mb} MB RAM) will run on CPU{hint}.")
    needed = info.ram_mb + GPU_SAFE_RESERVE_MB
    if gpu_memory_mb < needed:
        return (f"VRAM warning: '{info.label}' needs about {needed} MB of VRAM "
                f"(model + headroom) and this GPU has {gpu_memory_mb} MB. Auto mode will use CPU "
                "fallback to avoid exhausting GPU memory.")
    if model == "medium" and gpu_memory_mb <= 6400:
        return (f"VRAM note: '{info.label}' needs about {needed} MB VRAM with headroom on a "
                f"{gpu_memory_mb} MB GPU (tight if video analysis or rendering is active).")
    return ""


# ---------------------------------------------------------------------------
# Model cache: load / reuse / unload
# ---------------------------------------------------------------------------
_LOADED: Dict[tuple, Any] = {}
_LOADED_LOCK = threading.RLock()
#: ``(model, device)`` currently being loaded (prevents duplicate loads).
_LOADING: Dict[tuple, threading.Lock] = {}
#: Injectable loader for tests (``whisper.load_model`` compatible).
_LOADER: Optional[Callable[..., Any]] = None


def set_loader(loader: Optional[Callable[..., Any]]) -> None:
    """Replace the model loader (tests use a fake Whisper module)."""
    global _LOADER
    with _LOADED_LOCK:
        _LOADER = loader
        _LOADED.clear()


def loaded_models() -> List[str]:
    with _LOADED_LOCK:
        return [f"{model}@{device}" for (model, device) in _LOADED]


def _load_model(settings: WhisperSettings, model: str, device: str):
    """Load (or reuse) one model; a single instance per (model, device)."""
    key = (model, device)
    with _LOADED_LOCK:
        if key in _LOADED:
            return _LOADED[key], True
        lock = _LOADING.setdefault(key, threading.Lock())
    with lock:
        with _LOADED_LOCK:
            if key in _LOADED:
                return _LOADED[key], True
        if device == "cuda":
            # Keep at most one model resident on the GPU so switching sizes
            # never exhausts 6 GB VRAM.
            with _LOADED_LOCK:
                stale = [k for k in _LOADED if k != key and k[1] == "cuda"]
                for k in stale:
                    inst = _LOADED.pop(k, None)
                    del inst
            if stale:
                gc.collect()
                _empty_cuda_cache()
        loader = _LOADER
        if loader is None:
            try:
                import whisper  # noqa: PLC0415 - heavy import, only when loading
            except Exception as exc:  # noqa: BLE001 - missing/broken install
                raise WhisperError(
                    "The Whisper package could not be imported (" + str(exc)[:200]
                    + "). Open AI Settings or Voiceover to Motion → Provider Settings and press "
                      "'Install Dependencies'.") from exc
            loader = whisper.load_model
        cache = resolve_cached_model_path(settings, model).parent
        cache.mkdir(parents=True, exist_ok=True)
        started = time.perf_counter()
        try:
            instance = loader(model, device=device, download_root=str(cache))
        except Exception as exc:  # noqa: BLE001 - CUDA/OOM/driver failures land here
            raise WhisperError(_explain_load_error(exc, model, device)) from exc
        with _LOADED_LOCK:
            if key in _LOADED:            # another thread won the race
                return _LOADED[key], True
            _LOADED[key] = instance
        log.info("Whisper model %s loaded on %s in %.1fs", model, device,
                 time.perf_counter() - started)
        return instance, False


def unload(model: Optional[str] = None) -> int:
    """Free loaded models (all, or one size). Returns how many were unloaded."""
    with _LOADED_LOCK:
        keys = [key for key in _LOADED if model is None or key[0] == model]
        for key in keys:
            instance = _LOADED.pop(key, None)
            try:
                del instance
            except Exception:  # noqa: BLE001
                pass
    if keys:
        gc.collect()
        _empty_cuda_cache()
        log.info("Whisper unloaded %d model(s)", len(keys))
    return len(keys)


def _empty_cuda_cache() -> None:
    try:
        import torch  # noqa: PLC0415

        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:  # noqa: BLE001 - optional
        pass


def _explain_load_error(exc: Exception, model: str, device: str) -> str:
    text = f"{type(exc).__name__}: {exc}"
    lowered = text.lower()
    if "out of memory" in lowered:
        return (f"Not enough GPU memory to load '{model}' on {device}. Choose a smaller model, "
                "switch the device to CPU, or close other GPU applications. Details: "
                + text[:200])
    if device == "cuda" and any(token in lowered for token in
                                ("cuda", "cudnn", "driver", "no kernel image")):
        return (f"CUDA could not load '{model}' ({text[:160]}). The provider will retry on the "
                "CPU.")
    if "download" in lowered or "urlopen" in lowered or "http" in lowered:
        return ("The model weights could not be downloaded. Check the internet connection and "
                "retry 'Download model'.")
    return f"Whisper could not load '{model}' on {device}. {text[:300]}"


# ---------------------------------------------------------------------------
# Downloading
# ---------------------------------------------------------------------------
def download_progress_sizes(model: str) -> int:
    info = MODELS_BY_KEY.get(model)
    return info.bytes if info else 0


def cached_size(settings: WhisperSettings, model: str) -> int:
    path = settings.cache_path() / model_filename(model)
    try:
        return path.stat().st_size if path.is_file() else 0
    except OSError:
        return 0


# Official OpenAI Whisper release URLs (mirrors whisper._MODELS for cancel-safe
# streaming downloads even before importing torch/whisper).
_OFFICIAL_MODEL_URLS: Dict[str, str] = {
    "tiny.en": "https://openaipublic.azureedge.net/main/whisper/models/d3dd57d32accea0b295c96e26691aa14d8822fac7d9d27d5dc00b4ca2826dd03/tiny.en.pt",
    "tiny": "https://openaipublic.azureedge.net/main/whisper/models/65147644a518d12f04e32d6f3b26facc3f8dd46e5390956a9424a650c0ce22b9/tiny.pt",
    "base.en": "https://openaipublic.azureedge.net/main/whisper/models/25a8566e1d0c1e2231d1c762132cd20e0f96a85d16145c3a00adf5d1ac670ead/base.en.pt",
    "base": "https://openaipublic.azureedge.net/main/whisper/models/ed3a0b6b1c0edf879ad9b11b1af5a0e6ab5db9205f891f668f8b0e6c6326e34e/base.pt",
    "small.en": "https://openaipublic.azureedge.net/main/whisper/models/f953ad0fd29cacd07d5a9eda5624af0f6bcf2258be67c92b79389873d91e0872/small.en.pt",
    "small": "https://openaipublic.azureedge.net/main/whisper/models/9ecf779972d90ba49c06d968637d720dd632c55bbf19d441fb42bf17a411e794/small.pt",
    "medium.en": "https://openaipublic.azureedge.net/main/whisper/models/d7440d1dc186f76616474e0ff0b3b6b879abc9d1a4926b7adfa41db2d497ab4f/medium.en.pt",
    "medium": "https://openaipublic.azureedge.net/main/whisper/models/345ae4da62f9b3d59415adc60127b97c714f32e89e936602e85993674d08dcb1/medium.pt",
    "large": "https://openaipublic.azureedge.net/main/whisper/models/e5b1a55b89c1367dacf97e3e19bfd829a01529dbfdeefa8caeb59b3f1b81dadb/large-v3.pt",
    "turbo": "https://openaipublic.azureedge.net/main/whisper/models/aff26ae408abcba5fbf8813c21e62b0941638c5f6eebfb145be0c9839262a19a/large-v3-turbo.pt",
}


def download_model(settings: WhisperSettings, model: str, device: str = "cpu",
                   progress: Optional[Callable[[int, int], None]] = None,
                   cancel: Optional[threading.Event] = None) -> Dict[str, Any]:
    """Download the official weights once into ``cache_path`` (user-confirmed).

    Progress is reported as ``(bytes_downloaded, expected_bytes)``; cancellation
    aborts immediately and removes any temporary partial file so the next
    attempt starts cleanly.
    """
    if cancel is not None and cancel.is_set():
        raise WhisperError("Model download cancelled.")
    path = settings.cache_path() / model_filename(model)
    if path.is_file():
        return model_status(settings, model)
    settings.cache_path().mkdir(parents=True, exist_ok=True)
    expected = download_progress_sizes(model)
    started = time.perf_counter()

    if _LOADER is not None:
        stop = threading.Event()
        done = threading.Event()

        def poll() -> None:
            while not done.wait(0.25):
                if cancel is not None and cancel.is_set():
                    stop.set()
                    return
                if progress is not None:
                    try:
                        progress(cached_size(settings, model), expected)
                    except Exception:  # noqa: BLE001
                        pass

        poller = threading.Thread(target=poll, daemon=True)
        poller.start()
        try:
            _load_model(settings, model, device)
            if progress is not None:
                progress(cached_size(settings, model), expected)
        except WhisperError:
            if stop.is_set() or (cancel is not None and cancel.is_set()):
                _remove_partial(path)
                raise WhisperError("Model download cancelled.") from None
            raise
        finally:
            done.set()
        if stop.is_set() or (cancel is not None and cancel.is_set()):
            _remove_partial(path)
            unload(model)
            raise WhisperError("Model download cancelled.")
        return model_status(settings, model)

    url = _OFFICIAL_MODEL_URLS.get(model)
    if not url:
        raise WhisperError(f"Unknown Whisper model '{model}'.")
    expected_sha256 = url.split("/")[-2]
    part = path.with_suffix(".pt.part")
    _remove_partial(path)
    hasher = hashlib.sha256()
    downloaded = 0
    try:
        with urllib.request.urlopen(url, timeout=60) as resp, open(part, "wb") as out:
            total = int(resp.info().get("Content-Length") or expected or 0)
            while True:
                if cancel is not None and cancel.is_set():
                    raise WhisperError("Model download cancelled.")
                chunk = resp.read(65536)
                if not chunk:
                    break
                out.write(chunk)
                hasher.update(chunk)
                downloaded += len(chunk)
                if progress is not None:
                    try:
                        progress(downloaded, total)
                    except Exception:  # noqa: BLE001
                        pass
        if cancel is not None and cancel.is_set():
            raise WhisperError("Model download cancelled.")
        if hasher.hexdigest() != expected_sha256:
            raise WhisperError(
                f"Downloaded weights for '{model}' failed SHA256 verification. Please retry.")
        os.replace(str(part), str(path))
    except WhisperError:
        _remove_partial(path)
        raise
    except Exception as exc:  # noqa: BLE001
        _remove_partial(path)
        raise WhisperError(
            f"Could not download Whisper model '{model}': {type(exc).__name__}: {str(exc)[:200]}"
        ) from exc

    log.info("Whisper model %s ready in %.1fs (%d MB)", model, time.perf_counter() - started,
             cached_size(settings, model) // (1024 * 1024))
    return model_status(settings, model)


def _remove_partial(path: Path) -> None:
    for suffix in (".pt.incomplete", ".pt.part"):
        try:
            candidate = path.with_suffix(suffix)
            if candidate.is_file():
                candidate.unlink()
        except OSError:
            pass


def delete_model(settings: WhisperSettings, model: str) -> bool:
    """Unload and delete one cached model file (user-confirmed action)."""
    unload(model)
    path = settings.cache_path() / model_filename(model)
    if path.is_file():
        path.unlink()
        log.info("Whisper model %s deleted", model)
        return True
    return False


# ---------------------------------------------------------------------------
# Transcription
# ---------------------------------------------------------------------------
ProgressFn = Callable[[str, float, float], None]   # message, processed seconds, total seconds


def transcribe_file(settings: WhisperSettings, audio_path: str | Path,
                    gpu_memory_mb: Optional[int] = None, cuda_available: Optional[bool] = None,
                    on_progress: Optional[ProgressFn] = None,
                    cancel: Optional[threading.Event] = None,
                    language: Optional[str] = None, task: Optional[str] = None,
                    model: Optional[str] = None) -> Dict[str, Any]:
    """Transcribe ``audio_path`` locally and return the app's transcript structure.

    Returns ``{"language", "language_name", "transcript", "segments", "words",
    "task", "device", "model"}`` - exactly the shape
    :func:`core.media_analysis.normalized_segments` and the caption pipeline use.
    """
    from utils.ffmpeg_utils import find_executable, probe_media  # noqa: PLC0415

    audio = Path(audio_path)
    if not audio.is_file():
        raise WhisperError("The extracted narration audio file is missing.")
    ffprobe = find_executable("ffprobe")
    ffmpeg = find_executable("ffmpeg")
    if not ffmpeg or not ffprobe:
        raise WhisperError("FFmpeg/FFprobe are required to read the narration audio. Install "
                           "FFmpeg (Settings → FFmpeg) and retry.")
    duration = 0.0
    try:
        from utils.ffmpeg_utils import media_summary  # noqa: PLC0415

        duration = float(media_summary(probe_media(ffprobe, str(audio))).get("duration") or 0.0)
    except Exception:  # noqa: BLE001 - duration is only for progress
        duration = 0.0

    if cancel is not None and cancel.is_set():
        raise WhisperError("Transcription cancelled.")
    model_key = model or settings.model
    language = settings.language if language is None else language
    task_name = task or settings.task
    device_info = choose_device(settings.device, model_key,
                                gpu_memory_mb, bool(cuda_available) if cuda_available is not None
                                else detect_status(settings).cuda_available)
    device = device_info["device"]
    if on_progress is not None:
        on_progress(f"Loading model '{model_key}' on {device}…", 0.0, duration)
    instance, reused = _load_model(settings, model_key, device)
    if cancel is not None and cancel.is_set():
        raise WhisperError("Transcription cancelled.")
    if on_progress is not None:
        on_progress(f"Transcribing narrated audio on {device}…", 0.0, duration)

    # Disable previous-text conditioning so code-switched / Hinglish pauses do
    # not trigger repetition loops or truncate remaining audio in a 30s chunk.
    kwargs: Dict[str, Any] = {"task": task_name, "fp16": device == "cuda",
                              "word_timestamps": bool(settings.word_timestamps),
                              "condition_on_previous_text": False,
                              "verbose": False}
    if language:
        kwargs["language"] = language
    try:
        result = _run_transcribe(instance, str(audio), device, kwargs, ffmpeg,
                                 on_progress, duration, cancel)
    except WhisperError:
        raise
    except Exception as exc:  # noqa: BLE001 - CUDA OOM/driver errors fall back to CPU
        if device == "cuda" and _is_device_failure(exc):
            log.warning("Whisper CUDA inference failed; retrying on the CPU")
            unload(model_key)
            instance, _ = _load_model(settings, model_key, "cpu")
            device = "cpu"
            kwargs["fp16"] = False
            if on_progress is not None:
                on_progress("GPU inference failed · retrying on the CPU…", 0.0, duration)
            try:
                result = _run_transcribe(instance, str(audio), device, kwargs, ffmpeg,
                                         on_progress, duration, cancel)
            except WhisperError:
                raise
            except Exception as cpu_exc:  # noqa: BLE001
                raise WhisperError(_explain_infer_error(cpu_exc, model_key)) from cpu_exc
        else:
            raise WhisperError(_explain_infer_error(exc, model_key)) from exc
    if cancel is not None and cancel.is_set():
        raise WhisperError("Transcription cancelled.")

    payload = parse_whisper_result(result, duration, task=task_name)
    payload.update({"device": device, "model": model_key, "reused": bool(reused),
                    "device_reason": device_info["reason"]})
    if on_progress is not None:
        on_progress("Transcription complete", duration, duration)
    return payload


_PATH_LOCK = threading.Lock()
_TQDM_LOCK = threading.Lock()


@contextlib.contextmanager
def _ffmpeg_on_path(ffmpeg: str):
    """Ensure Whisper's ``load_audio`` finds MotionForge's configured FFmpeg."""
    ffmpeg_dir = str(Path(ffmpeg).resolve().parent) if ffmpeg else ""
    if not ffmpeg_dir:
        yield
        return
    with _PATH_LOCK:
        old_path = os.environ.get("PATH", "")
        parts = old_path.split(os.pathsep) if old_path else []
        added = ffmpeg_dir not in parts
        if added:
            os.environ["PATH"] = ffmpeg_dir + os.pathsep + old_path
        try:
            yield
        finally:
            if added:
                os.environ["PATH"] = old_path


@contextlib.contextmanager
def _whisper_progress_hook(on_progress: Optional[ProgressFn], duration: float,
                           cancel: Optional[threading.Event]):
    """Hook ``whisper.transcribe.tqdm.tqdm`` for chunk progress and cancellation."""
    if on_progress is None and cancel is None:
        yield
        return
    try:
        wt = importlib.import_module("whisper.transcribe")
        tqdm_mod = getattr(wt, "tqdm", None)
        orig_tqdm = getattr(tqdm_mod, "tqdm", None)
        if orig_tqdm is None:
            yield
            return
    except Exception:  # noqa: BLE001 - fake/mocked tests without real whisper installed
        yield
        return
    last = {"at": 0.0}

    class _TrackedTqdm(orig_tqdm):
        def update(self, n=1):  # noqa: ANN001
            if cancel is not None and cancel.is_set():
                raise WhisperError("Transcription cancelled.")
            res = super().update(n)
            processed = min(duration, float(self.n) / 100.0) if duration > 0 else float(self.n) / 100.0
            now = time.time()
            if on_progress is not None and now - last["at"] >= 0.25:
                last["at"] = now
                total = duration if duration > 0 else max(processed, float(self.total or 0) / 100.0, 1.0)
                on_progress(f"Transcribed {min(processed, total):.1f}s of {total:.1f}s",
                            processed, total)
            return res

    with _TQDM_LOCK:
        wt.tqdm.tqdm = _TrackedTqdm
        try:
            yield
        finally:
            wt.tqdm.tqdm = orig_tqdm


def _run_transcribe(instance, path: str, device: str, kwargs: Dict[str, Any], ffmpeg: str = "",
                    on_progress: Optional[ProgressFn] = None, duration: float = 0.0,
                    cancel: Optional[threading.Event] = None):
    if cancel is not None and cancel.is_set():
        raise WhisperError("Transcription cancelled.")
    if device == "cuda":
        _empty_cuda_cache()
    with _ffmpeg_on_path(ffmpeg), _whisper_progress_hook(on_progress, duration, cancel):
        return instance.transcribe(path, **kwargs)


def _is_device_failure(exc: Exception) -> bool:
    text = f"{type(exc).__name__}: {exc}".lower()
    return any(token in text for token in
               ("out of memory", "cuda", "cudnn", "driver", "kernel", "device-side"))


def _explain_infer_error(exc: Exception, model: str) -> str:
    text = f"{type(exc).__name__}: {exc}"
    lowered = text.lower()
    if "out of memory" in lowered:
        return (f"Not enough memory to transcribe with '{model}'. Use a smaller model, switch the "
                "device to CPU, or trim the audio. Details: " + text[:200])
    return f"Whisper transcription failed with '{model}': {text[:300]}"


def parse_whisper_result(result: Any, duration: float = 0.0,
                         task: str = TRANSCRIBE) -> Dict[str, Any]:
    """Convert Whisper's ``Result`` dict into the application's transcript format.

    Keeps the model's actual text (no transliteration, no rewriting), converts its
    ``(start, end, text)`` segments and optional ``word_timestamps`` words.
    """
    if not isinstance(result, dict):
        raise WhisperError("Whisper returned no result.")
    language = str(result.get("language") or "und")[:40] or "und"
    segments_raw = result.get("segments") or []
    segments: List[Dict[str, Any]] = []
    words: List[Dict[str, Any]] = []
    for index, item in enumerate(segments_raw):
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        start, end = _time_pair(item, duration)
        segments.append({"segment_id": len(segments) + 1, "text": text, "start": start,
                         "end": end, "original_text": text,
                         "detected_language": language})
        for word in item.get("words") or []:
            if not isinstance(word, dict):
                continue
            word_text = str(word.get("word") or word.get("text") or "").strip()
            if not word_text:
                continue
            w_start, w_end = _time_pair(word, end)
            words.append({"text": word_text, "start": w_start, "end": w_end})
        del index
    if not segments:
        text = str(result.get("text") or "").strip()
        if text:
            segments = [{"text": text, "start": 0.0, "end": round(float(duration), 3)}]
    transcript = " ".join(segment["text"] for segment in segments).strip()
    return {
        "language": language,
        "language_name": LANGUAGE_NAMES.get(language, language.upper() if len(language) <= 3
                                            else language),
        "transcript": transcript,
        "segments": segments,
        "words": words,
        "task": task,
        "engine": "whisper-local",
    }


def _time_pair(item: Dict[str, Any], default_end: float) -> tuple:
    try:
        start = max(0.0, float(item.get("start", 0.0)))
    except (TypeError, ValueError):
        start = 0.0
    try:
        end = float(item.get("end", default_end))
    except (TypeError, ValueError):
        end = default_end
    end = max(start + 0.01, end)
    return round(start, 3), round(end, 3)


# ---------------------------------------------------------------------------
# Kit: the "kitchen sink" test transcription
# ---------------------------------------------------------------------------
def test_transcription(settings: WhisperSettings, ffmpeg: Optional[str] = None,
                       seconds: float = 2.0, on_progress: Optional[ProgressFn] = None,
                       cancel: Optional[threading.Event] = None) -> Dict[str, Any]:
    """Transcribe a silent 2 s tone to verify loading/inference end to end.

    The audio is generated locally with FFmpeg in a temporary folder and deleted
    afterwards - nothing is uploaded and no user file is touched.
    """
    from utils.ffmpeg_utils import find_executable  # noqa: PLC0415

    ffmpeg = ffmpeg or find_executable("ffmpeg")
    if not ffmpeg:
        raise WhisperError("FFmpeg was not found, so the test audio cannot be created.")
    work = Path(tempfile.mkdtemp(prefix="mf-whisper-test-"))
    target = work / "test.wav"
    try:
        result = subprocess.run(
            [ffmpeg, "-y", "-v", "error", "-f", "lavfi",
             "-i", f"sine=frequency=440:duration={seconds}", "-ar", "16000", "-ac", "1", str(target)],
            capture_output=True, timeout=60, creationflags=_creation_flags())
        if result.returncode != 0 or not target.is_file():
            raise WhisperError("FFmpeg could not create the test audio.")
        status = detect_status(settings, ffmpeg=ffmpeg)
        if not status.package_installed:
            raise WhisperError(status.problem or "Whisper is not installed.")
        if status.environment == "separate" and _LOADER is None:
            payload = bridge_transcribe(settings, target, status=status,
                                        on_progress=on_progress, cancel=cancel)
        else:
            payload = transcribe_file(settings, target, gpu_memory_mb=status.gpu_memory_mb,
                                      cuda_available=status.cuda_available,
                                      on_progress=on_progress, cancel=cancel)
        payload["minutes"] = round(seconds / 60.0, 4)
        return payload
    finally:
        shutil.rmtree(work, ignore_errors=True)


# ---------------------------------------------------------------------------
# Installation (separate environment, never the application's Torch)
# ---------------------------------------------------------------------------
def install_hint() -> str:
    """The official installation command (documented by the Whisper repository)."""
    return (f"pip install -U {PIP_SPEC}   (requires PyTorch, which also installs FFmpeg for "
            "audio loading; MotionForge reuses its own FFmpeg)")


def install_whisper_environment(progress: Optional[Callable[[str], None]] = None,
                                cancel: Optional[threading.Event] = None) -> Dict[str, Any]:
    """Create ``.venv-whisper`` and install Whisper there (CPU wheels on Windows).

    The application's own environment is *not* modified: no Torch/NumPy upgrades
    are forced into an existing setup.  The separate interpreter is then used for
    local transcription through the bridge in this module.
    """
    say = progress or (lambda _message: None)
    env_dir = SEPARATE_ENV_DIR
    python = whisper_python()
    pip = [str(python), "-m", "pip"]

    def run(args: List[str], label: str, timeout: float = 3600.0) -> None:
        if cancel is not None and cancel.is_set():
            raise WhisperError("Installation cancelled.")
        say(label)
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
        process = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   stdin=subprocess.DEVNULL, env=env, creationflags=_creation_flags())
        try:
            assert process.stdout is not None
            while True:
                if cancel is not None and cancel.is_set():
                    process.kill()
                    raise WhisperError("Installation cancelled.")
                line = process.stdout.readline()
                if not line:
                    break
                text = line.decode("utf-8", "replace").strip()
                if text:
                    log.debug("pip: %s", text[-200:])
            process.wait(timeout=timeout)
        finally:
            if process.stdout is not None:
                process.stdout.close()
        if process.returncode != 0:
            raise WhisperError(f"'{label}' failed (exit {process.returncode}). "
                               "See the application log for the installer output.")

    if not python.is_file():
        say(f"Creating the Whisper environment in {env_dir} …")
        result = subprocess.run([sys.executable, "-m", "venv", str(env_dir)],
                                capture_output=True, timeout=300, creationflags=_creation_flags())
        if result.returncode != 0 or not python.is_file():
            raise WhisperError("The Whisper environment could not be created "
                               f"({env_dir}). " + (result.stderr or b"").decode("utf-8", "replace")[-300:])
        python = whisper_python()
        pip = [str(python), "-m", "pip"]

    run(pip + ["install", "--upgrade", "pip"], "Updating pip in the Whisper environment…")
    # Torch (CPU build on Windows) is Whisper's own documented dependency.
    run(pip + ["install", "torch", "--index-url", "https://download.pytorch.org/whl/cpu"],
        "Installing PyTorch (CPU) for Whisper…")
    run(pip + ["install", PIP_SPEC], f"Installing {PIP_NAME}…")
    probe = _probe_python(python)
    if not probe.get("whisper"):
        raise WhisperError("Whisper was installed but cannot be imported: "
                           + str(probe.get("error") or probe.get("whisper_error") or "")[:300])
    marker = env_dir / ENV_MARKER
    marker.write_text(json.dumps({"whisper": probe.get("whisper_version", ""),
                                  "python": str(python)}, ensure_ascii=False), encoding="utf-8")
    say("Whisper environment ready.")
    return {"interpreter": str(python), "version": probe.get("whisper_version", ""),
            "torch": probe.get("torch_version", "")}


# ---------------------------------------------------------------------------
# Bridge: run transcription inside the separate environment
# ---------------------------------------------------------------------------
_SAFE_MODEL = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-_")


def bridge_transcribe(settings: WhisperSettings, audio_path: str | Path,
                      status: Optional[WhisperStatus] = None,
                      on_progress: Optional[ProgressFn] = None,
                      cancel: Optional[threading.Event] = None) -> Dict[str, Any]:
    """Transcribe through the separate Whisper environment (same result shape)."""
    from utils.ffmpeg_utils import find_executable  # noqa: PLC0415

    if not all(ch in _SAFE_MODEL for ch in str(settings.model)):
        raise WhisperError("Invalid model name.")
    python = whisper_python()
    if not python.is_file():
        raise WhisperError("The separate Whisper environment is not installed. Press "
                           "'Install dependencies' in the Whisper settings.")
    audio = Path(audio_path)
    if not audio.is_file():
        raise WhisperError("The extracted narration audio file is missing.")
    ffmpeg = find_executable("ffmpeg")
    if not ffmpeg:
        raise WhisperError("FFmpeg/FFprobe are required to read the narration audio.")
    ffprobe = find_executable("ffprobe")
    duration = 0.0
    if ffprobe:
        try:
            from utils.ffmpeg_utils import media_summary, probe_media  # noqa: PLC0415

            duration = float(media_summary(probe_media(ffprobe, str(audio))).get("duration") or 0.0)
        except Exception:  # noqa: BLE001
            duration = 0.0
    status = status or detect_status(settings, ffmpeg=ffmpeg)
    device_info = choose_device(settings.device, settings.model, status.gpu_memory_mb,
                                status.cuda_available)
    command = [
        str(python), str(Path(__file__).resolve()), "--transcribe",
        "--audio", str(audio),
        "--model", settings.model,
        "--device", device_info["device"],
        "--task", settings.task,
        "--language", settings.language or "",
        "--cache", str(settings.cache_path()),
        "--words", "1" if settings.word_timestamps else "0",
        "--duration", str(duration),
        "--ffmpeg-dir", str(Path(ffmpeg).resolve().parent),
    ]
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    if on_progress is not None:
        on_progress(f"Loading model '{settings.model}' on {device_info['device']}…", 0.0, 0.0)
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               stdin=subprocess.DEVNULL, text=True, encoding="utf-8",
                               errors="replace", env=env, creationflags=_creation_flags())
    done = threading.Event()
    lines: List[str] = []

    def reader() -> None:
        assert process.stdout is not None
        for line in process.stdout:
            line = line.strip()
            if not line:
                continue
            if line.startswith("PROGRESS "):
                try:
                    parts = json.loads(line[len("PROGRESS "):])
                    if on_progress is not None:
                        on_progress(str(parts.get("message") or "Transcribing…"),
                                    float(parts.get("processed") or 0.0),
                                    float(parts.get("total") or 0.0))
                except ValueError:
                    pass
                continue
            lines.append(line)
        done.set()

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    try:
        while not done.wait(0.2):
            if cancel is not None and cancel.is_set():
                process.kill()
                raise WhisperError("Transcription cancelled.")
        process.wait(timeout=30)
    finally:
        if process.poll() is None:
            process.kill()
    output = "\n".join(lines)
    marker = "RESULT "
    payload_line = next((line[len(marker):] for line in reversed(lines)
                         if line.startswith(marker)), "")
    try:
        payload = json.loads(payload_line) if payload_line else None
    except ValueError:
        payload = None
    if process.returncode != 0 or not isinstance(payload, dict):
        detail = (output or "").strip().splitlines()
        message = detail[-1][:300] if detail else f"exit code {process.returncode}"
        raise WhisperError("Local Whisper (separate environment) failed: " + message)
    if "error" in payload:
        raise WhisperError(str(payload["error"]))
    payload.setdefault("device", device_info["device"])
    payload["device_reason"] = device_info["reason"]
    return payload


def _bridge_main(argv: List[str]) -> int:
    """Entry point of the separate environment: ``python local_whisper_provider.py …``."""
    import argparse

    parser = argparse.ArgumentParser(description="MotionForge local Whisper bridge")
    parser.add_argument("--transcribe", action="store_true")
    parser.add_argument("--audio", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--task", default=TRANSCRIBE)
    parser.add_argument("--language", default="")
    parser.add_argument("--cache", default="")
    parser.add_argument("--words", default="1")
    parser.add_argument("--duration", type=float, default=0.0)
    parser.add_argument("--ffmpeg-dir", default="")
    args = parser.parse_args(argv)

    def emit(payload: Dict[str, Any]) -> None:
        print("RESULT " + json.dumps(payload, ensure_ascii=False), flush=True)

    def progress(message: str, processed: float, total: float) -> None:
        print("PROGRESS " + json.dumps({"message": message, "processed": processed,
                                       "total": total}), flush=True)

    try:
        import whisper  # noqa: PLC0415

        if args.ffmpeg_dir:
            os.environ["PATH"] = args.ffmpeg_dir + os.pathsep + os.environ.get("PATH", "")
        device = args.device
        progress(f"Loading model '{args.model}' on {device}…", 0.0, args.duration)
        model = whisper.load_model(args.model, device=device,
                                   download_root=args.cache or None)
        kwargs: Dict[str, Any] = {"task": args.task, "fp16": device == "cuda",
                                  "word_timestamps": args.words == "1", "verbose": False}
        if args.language:
            kwargs["language"] = args.language
        progress(f"Transcribing narrated audio on {device}…", 0.0, args.duration)
        try:
            with _whisper_progress_hook(progress, args.duration, None):
                result = model.transcribe(args.audio, **kwargs)
        except Exception as exc:  # noqa: BLE001 - CUDA OOM/driver fallback
            if device == "cuda" and _is_device_failure(exc):
                progress("GPU inference failed · retrying on the CPU…", 0.0, args.duration)
                device = "cpu"
                kwargs["fp16"] = False
                model = whisper.load_model(args.model, device="cpu",
                                           download_root=args.cache or None)
                with _whisper_progress_hook(progress, args.duration, None):
                    result = model.transcribe(args.audio, **kwargs)
            else:
                raise
        payload = parse_whisper_result(result, args.duration, task=args.task)
        payload["device"] = device
        emit(payload)
        return 0
    except Exception as exc:  # noqa: BLE001 - always reported to the parent as JSON
        emit({"error": _explain_infer_error(exc, args.model)})
        return 1


class LocalWhisperProvider:
    """Speech-to-Text provider facade compatible with MotionForge's provider system.

    Audio stays strictly on the local machine; no API key is ever required.
    """

    name: str = PROVIDER_LABEL
    category: str = "Local Speech-to-Text"
    provider_type: str = "Local Model"
    is_local: bool = True
    supports_audio: bool = True
    supports_text: bool = False
    supports_images: bool = False

    def __init__(self, settings: Optional[WhisperSettings] = None):
        self.settings = settings or WhisperSettings()

    def status(self, ffmpeg: Optional[str] = None) -> WhisperStatus:
        return detect_status(self.settings, ffmpeg=ffmpeg)

    def model_info(self, model: Optional[str] = None) -> Dict[str, Any]:
        return model_status(self.settings, model=model)

    def download(self, model: Optional[str] = None,
                 progress: Optional[Callable[[int, int], None]] = None,
                 cancel: Optional[threading.Event] = None) -> Dict[str, Any]:
        key = model or self.settings.model
        st = self.status()
        device_info = choose_device(self.settings.device, key, st.gpu_memory_mb, st.cuda_available)
        return download_model(self.settings, key, device=device_info["device"],
                              progress=progress, cancel=cancel)

    def delete(self, model: Optional[str] = None) -> bool:
        return delete_model(self.settings, model or self.settings.model)

    def unload(self, model: Optional[str] = None) -> int:
        return unload(model)

    def transcribe(self, audio_path: str | Path, on_progress: Optional[ProgressFn] = None,
                   cancel: Optional[threading.Event] = None,
                   language: Optional[str] = None, task: Optional[str] = None,
                   model: Optional[str] = None) -> Dict[str, Any]:
        st = self.status()
        if not st.package_installed:
            raise WhisperError(st.problem or "Whisper is not installed.")
        if st.environment == "separate" and _LOADER is None:
            override = WhisperSettings(**{
                **self.settings.to_dict(),
                "language": self.settings.language if language is None else language,
                "task": task or self.settings.task,
                "model": model or self.settings.model,
            })
            return bridge_transcribe(override, audio_path, status=st,
                                     on_progress=on_progress, cancel=cancel)
        return transcribe_file(
            self.settings, audio_path,
            gpu_memory_mb=st.gpu_memory_mb, cuda_available=st.cuda_available,
            on_progress=on_progress, cancel=cancel,
            language=language, task=task, model=model,
        )

    def test_connection(self, ffmpeg: Optional[str] = None,
                        on_progress: Optional[ProgressFn] = None,
                        cancel: Optional[threading.Event] = None) -> Dict[str, Any]:
        return test_transcription(self.settings, ffmpeg=ffmpeg,
                                  on_progress=on_progress, cancel=cancel)


if __name__ == "__main__":  # pragma: no cover - run inside the separate environment
    raise SystemExit(_bridge_main(sys.argv[1:]))
