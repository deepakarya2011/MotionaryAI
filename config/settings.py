"""Application-wide constants and persisted settings for motionaryAI."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Dict, List

APP_NAME = "motionaryAI"
APP_VERSION = "1.0.0"
ORG_NAME = "MotionForge"

PACKAGE_ROOT = Path(__file__).resolve().parent.parent
DEMO_PROJECT_DIR = PACKAGE_ROOT / "demo_project"
JS_DIR = PACKAGE_ROOT / "core" / "js"


def asset_path(name: str) -> Path:
    """Resolve bundled assets in source checkouts and PyInstaller builds."""
    import sys
    root = Path(getattr(sys, "_MEIPASS", PACKAGE_ROOT))
    return root / "assets" / name

PROJECT_FILE_NAME = "motionforge.json"
#: Scene document of an Editable Scene Objects project (stored in the project folder).
SCENE_DOC_FILE_NAME = "scene_objects.json"

SUPPORTED_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".avif"}
SUPPORTED_VIDEO_EXTENSIONS = {".mp4", ".webm", ".mov", ".mkv", ".m4v", ".avi", ".ogv"}
SUPPORTED_AUDIO_EXTENSIONS = {".mp3", ".wav", ".ogg", ".m4a", ".aac", ".flac", ".opus"}
SUPPORTED_FONT_EXTENSIONS = {".woff", ".woff2", ".ttf", ".otf", ".eot"}
CODE_EXTENSIONS = {".html", ".htm", ".css", ".js", ".mjs", ".cjs", ".json", ".ts"}

# ---------------------------------------------------------------------------
# Export / render constants
# ---------------------------------------------------------------------------
RESOLUTION_PRESETS: Dict[str, tuple] = {
    "1280x720": (1280, 720),
    "1920x1080": (1920, 1080),
    "1080x1920": (1080, 1920),
    "2560x1440": (2560, 1440),
    "3840x2160": (3840, 2160),
    "Custom": None,
}

FPS_PRESETS: List[int] = [24, 30, 50, 60, 120]

FORMAT_PRESETS: Dict[str, Dict[str, Any]] = {
    "MP4 H.264": {"container": "mp4", "codec": "h264", "ext": ".mp4"},
    "MP4 H.265": {"container": "mp4", "codec": "hevc", "ext": ".mp4"},
    "MOV": {"container": "mov", "codec": "h264", "ext": ".mov"},
    "WebM": {"container": "webm", "codec": "vp9", "ext": ".webm"},
    "PNG Sequence": {"container": "png", "codec": "png", "ext": ""},
}

# CRF profiles (lower = better quality).  Used for x264/x265/vp9 CPU encoders.
QUALITY_CRF: Dict[str, int] = {"Draft": 30, "Medium": 23, "High": 18, "Ultra": 14}
QUALITY_LABELS = list(QUALITY_CRF.keys())

PREVIEW_RESOLUTIONS: Dict[str, Any] = {
    "Fit": "fit",
    "Fill": "fill",
    "100%": 100,
    "50%": 50,
    "25%": 25,
}

# Preview-only render scale.  The percentages apply to the *rendered* preview
# surface (canvas buffers), never to the project or the export.
PREVIEW_QUALITY: Dict[str, float] = {
    "Auto": 0.0,      # adaptive: start high, drop when playback is slow
    "Draft (25%)": 0.25,
    "Low (40%)": 0.40,
    "Medium (60%)": 0.60,
    "High (100%)": 1.0,
}
PREVIEW_QUALITY_LABELS = list(PREVIEW_QUALITY.keys())

# ---------------------------------------------------------------------------
# Aspect ratio presets (project canvas + export)
# ---------------------------------------------------------------------------
# Instagram Reels and YouTube Shorts are both 9:16 at 1080x1920 but are kept as
# separate entries because users think in those platform names.
ASPECT_PRESETS: List[Dict[str, Any]] = [
    {"key": "landscape-16-9", "name": "Landscape", "ratio": "16:9", "ratio_value": 16 / 9,
     "width": 1920, "height": 1080},
    {"key": "portrait-9-16", "name": "Portrait", "ratio": "9:16", "ratio_value": 9 / 16,
     "width": 1080, "height": 1920},
    {"key": "square-1-1", "name": "Square", "ratio": "1:1", "ratio_value": 1.0,
     "width": 1080, "height": 1080},
    {"key": "instagram-reels", "name": "Instagram Reels", "ratio": "9:16", "ratio_value": 9 / 16,
     "width": 1080, "height": 1920},
    {"key": "youtube-shorts", "name": "YouTube Shorts", "ratio": "9:16", "ratio_value": 9 / 16,
     "width": 1080, "height": 1920},
    {"key": "instagram-portrait", "name": "Instagram Portrait", "ratio": "4:5", "ratio_value": 4 / 5,
     "width": 1080, "height": 1350},
    {"key": "portrait-3-4", "name": "Portrait 3:4", "ratio": "3:4", "ratio_value": 3 / 4,
     "width": 1080, "height": 1440},
    {"key": "classic-4-3", "name": "Classic", "ratio": "4:3", "ratio_value": 4 / 3,
     "width": 1440, "height": 1080},
    {"key": "cinematic-21-9", "name": "Cinematic", "ratio": "21:9", "ratio_value": 21 / 9,
     "width": 2560, "height": 1080},
    {"key": "custom", "name": "Custom", "ratio": "Custom", "ratio_value": 0.0,
     "width": 0, "height": 0},
]

# How content is placed on a canvas whose aspect ratio differs from the source.
COMPOSITION_MODES: List[Dict[str, str]] = [
    {"key": "fit", "name": "Fit", "help": "Show the complete composition (letterbox)"},
    {"key": "fill", "name": "Fill / Crop", "help": "Fill the canvas, crop the overflow (preview + export)"},
    {"key": "stretch", "name": "Stretch", "help": "Explicitly stretch to the canvas (may distort)"},
]
COMPOSITION_KEYS = [m["key"] for m in COMPOSITION_MODES]

# ---------------------------------------------------------------------------
# Rendering performance modes (never affect timing or frame accuracy)
# ---------------------------------------------------------------------------
RENDER_MODES: Dict[str, Dict[str, Any]] = {
    "Draft": {
        "preview_scale": 50,
        "render_scale": 1,
        "quality": "Medium",
        "description": "Half-size preview, faster capture, quicker encodes",
    },
    "Balanced": {
        "preview_scale": 75,
        "render_scale": 1,
        "quality": "High",
        "description": "Standard preview and render quality",
    },
    "High Quality": {
        "preview_scale": 100,
        "render_scale": 1,
        "quality": "Ultra",
        "description": "Full resolution, best encoder quality",
    },
}
RENDER_MODE_NAMES = list(RENDER_MODES.keys())

TEMP_OUTPUT_ROOT = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "MotionForge" / "temp"


def settings_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home())
    return Path(base) / "MotionForge"


@dataclass
class AppSettings:
    """Persisted user preferences (settings.json in %APPDATA%/MotionForge)."""

    ffmpeg_path: str = ""
    ffprobe_path: str = ""
    default_output_dir: str = str(Path.home() / "Videos" / "MotionForge")
    use_nvenc_when_available: bool = False
    recent_projects: List[str] = field(default_factory=list)
    last_project_dir: str = ""
    chromium_channel: str = ""  # e.g. "chrome"; empty = bundled playwright chromium
    hardware_concurrency: int = 0  # 0 = auto
    render_mode: str = "Balanced"   # Draft | Balanced | High Quality
    preview_zoom_mode: str = "fit"  # fit | fill | 100 | 50 | 25 | custom
    preview_zoom_custom: int = 60
    preview_quality: str = "Auto"      # Auto | Draft | Low | Medium | High (preview only)
    preview_output_template: str = "Landscape 16:9"
    preview_output_width: int = 1920
    preview_output_height: int = 1080
    preview_viewport_preset: str = "Output frame"
    # Docked workspace: Qt saveState() bytes (base64) + which panels float/hide.
    workspace_layout: Dict[str, Any] = field(default_factory=dict)
    bottom_panel_expanded: bool = False
    bottom_panel_height: int = 210
    bottom_panel_tab: str = "scenes"
    capture_cdp: bool = True        # use CDP screenshot capture when it works
    hardware_accel: bool = False    # let Chromium use the GPU for rendering
    auto_hardware_encoder: bool = True
    encoder_preference: str = "auto"  # auto | cpu | h264_amf | hevc_amf | h264_nvenc | ...
    render_threads: int = 0         # 0 = auto (cores - 1)
    composition_mode: str = "fit"   # fit | fill | stretch (source vs canvas)
    #: Preview-only render scale.  The percentages apply to the *rendered* preview
    ai_generation_aspect: str = "16:9"
    ai_generation_resolution: str = "1080p"
    ai_generation_fps: int = 30
    ai_generation_duration: float = 10.0
    ai_generation_duration_custom: bool = False
    ai_generation_custom_width: int = 1920
    ai_generation_custom_height: int = 1080
    #: AI preferences only; API secrets live exclusively in Windows Credential Manager.
    ai_provider: str = "Gemini"
    ai_model: str = "gemini-2.5-flash"
    ai_configurations: List[Dict[str, Any]] = field(default_factory=list)
    ai_default_configuration_id: str = ""
    ai_active_configuration_id: str = ""
    ai_active_credential_ref: str = ""
    ai_models: List[str] = field(default_factory=list)
    #: Endpoint for providers that allow a custom base URL (e.g. BluesMinds).
    ai_base_url: str = ""
    #: User-defined providers (no secrets — keys live in Credential Manager).
    custom_providers: List[Dict[str, Any]] = field(default_factory=list)
    #: uid of the custom provider used by default ("" = none).
    custom_provider_default: str = ""
    #: Wire the default custom provider into the AI Assistant instead of the built-in one.
    use_custom_provider: bool = False
    #: Per-provider transport choice: True = stream SSE, False = single response.
    ai_streaming: bool = True
    #: AI generation effort level (Low | Medium | High | Max) — core/ai/effort.py.
    ai_effort: str = "Medium"
    #: Master creative rules toggle. Missing in old settings => enabled for compatibility.
    motion_rules_enabled: bool = True
    #: Editable Scene Objects: AI motion graphics are generated as a structured,
    #: individually editable scene document instead of a flattened composition.
    #: Independent of Motion Graphics Rules. Missing in old settings => disabled
    #: so the existing generation behaviour stays the default.
    editable_scene_objects_enabled: bool = False
    #: Motion Graphics Rules: saved style presets (no secrets).
    style_presets: List[Dict[str, Any]] = field(default_factory=list)
    style_presets_deleted: List[str] = field(default_factory=list)
    style_preset_default: str = ""
    active_style_preset: str = ""
    #: Local Whisper speech-to-text (no secrets): model, device, language, task,
    #: word timestamps, model cache directory and execution environment.
    whisper: Dict[str, Any] = field(default_factory=dict)
    #: Caption export folder for SRT/VTT files ("" = the project folder).
    caption_export_dir: str = ""
    #: Voiceover to Motion: independent provider configuration per AI stage
    #: (speech / vision / planning / code). Seed secrets — keys stay in Credential Manager.
    task_providers: Dict[str, Any] = field(default_factory=dict)
    #: Voiceover to Motion panel state: generation options + caption design + last output folder.
    vo2m_options: Dict[str, Any] = field(default_factory=dict)
    vo2m_caption_preset: str = "Minimal Clean"
    vo2m_output_dir: str = ""

    # ------------------------------------------------------------------
    @staticmethod
    def _path() -> Path:
        return settings_dir() / "settings.json"

    @classmethod
    def load(cls) -> "AppSettings":
        p = cls._path()
        data: Dict[str, Any] = {}
        try:
            if p.exists():
                data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # corrupt settings should never block startup
            data = {}
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        settings = cls(**{k: v for k, v in data.items() if k in known})
        # Restore and migrate saved AI configurations safely without mutating credentials.
        try:
            from core.ai.saved_configurations import SavedConfigurations

            store = SavedConfigurations(settings)
            migrated_existing = store.migrate_legacy_records()
            if not settings.ai_configurations and settings.ai_provider in {"Gemini", "OpenRouter", "BluesMinds"}:
                from core.ai_manager import AIManager
                legacy_key = AIManager.get_api_key(settings.ai_provider)
                if legacy_key:
                    migrated = store.save(
                        f"{settings.ai_provider} · {settings.ai_model}",
                        settings.ai_provider,
                        settings.ai_model,
                        settings.ai_model,
                        settings.ai_base_url,
                        legacy_key,
                        {"stream": bool(settings.ai_streaming)},
                        streaming=bool(settings.ai_streaming),
                        persist=False,
                    )
                    settings.ai_default_configuration_id = migrated["id"]
                    settings.ai_active_configuration_id = migrated["id"]
                    migrated_existing = True
            if settings.ai_default_configuration_id and store.get(settings.ai_default_configuration_id):
                try:
                    store.activate(settings.ai_default_configuration_id, persist=False)
                except Exception:
                    pass
            if migrated_existing and p.exists():
                settings.save()
        except Exception:
            pass
        return settings

    def save(self) -> None:
        p = type(self)._path()
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(asdict(self), indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    def add_recent(self, project_dir: str, max_items: int = 12) -> None:
        project_dir = str(Path(project_dir).resolve())
        recents = [r for r in self.recent_projects if Path(r) != Path(project_dir)]
        recents.insert(0, project_dir)
        self.recent_projects = recents[:max_items]
        self.last_project_dir = project_dir
