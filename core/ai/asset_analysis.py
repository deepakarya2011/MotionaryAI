"""AI asset analysis: image/logo/vision-based understanding of uploaded assets.

Local analysis (PIL + FFmpeg) always runs: dimensions, transparency, dominant
colors, duration/FPS, representative frames. Vision analysis (what the asset
shows) runs through the configured AI provider when it supports images —
text-only providers are skipped honestly (never pretend to have seen pixels).
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Callable, List, Optional

from core.ai.asset_registry import AssetRecord, AssetRegistry, LOGO_HINTS
from utils.logger import get_logger

log = get_logger("asset-analysis")

ASPECT_TOLERANCE = 0.02

ASPECT_LABELS = (
    ("16:9", 16 / 9), ("9:16", 9 / 16), ("4:3", 4 / 3), ("3:2", 3 / 2),
    ("1:1", 1.0), ("21:9", 21 / 9), ("2:1", 2.0), ("3:4", 3 / 4), ("2:3", 2 / 3),
)


def aspect_label(width: int, height: int) -> str:
    if not width or not height:
        return ""
    ratio = width / height
    for label, value in ASPECT_LABELS:
        if abs(ratio - value) / value <= ASPECT_TOLERANCE:
            return label
    return f"{ratio:.2f}"


# ---------------------------------------------------------------------------
# Local analysis (no network): dimensions, transparency, colors, video probes
# ---------------------------------------------------------------------------
def analyze_image_local(path: Path, transparent_ok: bool = True) -> dict:
    """Dimensions, transparency, dominant colors and aspect ratio via PIL."""
    from PIL import Image

    with Image.open(path) as image:
        width, height = image.size
        mode = image.mode
        rgba = image.convert("RGBA")
        alpha = rgba.getchannel("A")
        min_alpha, max_alpha = alpha.getextrema()
        transparent = transparent_ok and min_alpha < 250
        # Dominant colors from a small thumbnail (fast, deterministic).
        thumb = rgba.convert("RGB").resize((32, 32))
        colors = thumb.getcolors(32 * 32) or []
        colors.sort(reverse=True)
        dominant = []
        for count, color in colors[:5]:
            dominant.append("#%02x%02x%02x" % color)
        background = "transparent" if transparent else (
            "dark" if _luma(dominant[0]) < 90
            else "light" if _luma(dominant[0]) > 180 else "mid-tone")
    return {
        "width": width, "height": height,
        "transparent": transparent,
        "dominant_colors": dominant,
        "background": background,
        "aspect_ratio": aspect_label(width, height),
        "mode": mode,
    }


def _luma(hex_color: str) -> float:
    value = hex_color.lstrip("#")
    r, g, b = (int(value[i:i + 2], 16) for i in (0, 2, 4))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def ffprobe_video(path: Path, ffprobe: str = "ffprobe") -> dict:
    """Duration, resolution, FPS via the existing FFmpeg pipeline."""
    try:
        result = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height,r_frame_rate:format=duration",
             "-of", "json", str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning("ffprobe failed for %s: %s", path, exc)
        return {}
    if result.returncode:
        log.warning("ffprobe error for %s: %s", path, result.stderr[:200])
        return {}
    try:
        data = json.loads(result.stdout or "{}")
        stream = (data.get("streams") or [{}])[0]
        duration = float(data.get("format", {}).get("duration") or 0)
        rate = str(stream.get("r_frame_rate") or "0/1")
        num, _, den = rate.partition("/")
        fps = float(num) / float(den or 1) if den else 0.0
        return {"width": int(stream.get("width") or 0),
                "height": int(stream.get("height") or 0),
                "duration": duration, "fps": fps,
                "aspect_ratio": aspect_label(int(stream.get("width") or 0),
                                             int(stream.get("height") or 0))}
    except (ValueError, KeyError, TypeError, ZeroDivisionError) as exc:
        log.warning("ffprobe parse failed for %s: %s", path, exc)
        return {}


def extract_frames(path: Path, ffmpeg: str = "ffmpeg", count: int = 3,
                   out_dir: Optional[Path] = None) -> List[Path]:
    """Representative frames (start / middle / late) via FFmpeg."""
    probe = ffprobe_video(path)
    duration = float(probe.get("duration") or 0)
    if duration <= 0:
        return []
    out_dir = out_dir or (path.parent / (path.stem + "_frames"))
    out_dir.mkdir(parents=True, exist_ok=True)
    stamps = [duration * f for f in (0.1, 0.5, 0.85)][:count]
    frames: List[Path] = []
    for index, stamp in enumerate(stamps):
        frame = out_dir / f"{path.stem}_frame{index + 1}.jpg"
        try:
            result = subprocess.run(
                [ffmpeg, "-y", "-v", "error", "-ss", f"{stamp:.2f}", "-i", str(path),
                 "-frames:v", "1", "-q:v", "3", str(frame)],
                capture_output=True, timeout=45, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            log.warning("Frame extraction failed at %.2fs: %s", stamp, exc)
            continue
        if result.returncode == 0 and frame.is_file() and frame.stat().st_size > 0:
            frames.append(frame)
    return frames


# ---------------------------------------------------------------------------
# Vision analysis through the configured AI provider
# ---------------------------------------------------------------------------
VISION_SYSTEM_PROMPT = (
    "You are a motion-graphics asset analyst. You receive an image extracted from a "
    "user's uploaded project asset. Describe it factually for a motion designer: "
    "main subject, what it depicts, dominant colors, background characteristics and "
    "whether it looks like a logo, product image, portrait, background, illustration, "
    "text/title card or video footage. Answer ONLY a JSON object:\n"
    '{"subject":"short main-subject phrase","description":"1-2 factual sentences",'
    '"classification":"logo|product|portrait|background|illustration|text|footage","'
    '"recommended_usage":"how to best use this asset in a motion graphic"}'
)


def analyze_asset(record: AssetRecord, registry: AssetRegistry,
                  manager=None, provider: str = "", model: str = "", api_key: str = "",
                  base_url: str = "", on_status: Optional[Callable[[str], None]] = None) -> AssetRecord:
    """Full analysis of one asset. Local analysis always runs; vision analysis
    runs when the provider supports images. Never pretends a text-only model
    has seen the image."""
    def say(message: str) -> None:
        if on_status:
            on_status(message)

    path = registry.absolute_path(record)
    if not path.is_file():
        record.analysis_status = "failed"
        record.analysis_message = "Asset file is missing from the project folder."
        return record
    say(f"Analyzing {record.original_name}…")

    try:
        if record.is_image_like:
            local = analyze_image_local(path)
        elif record.is_video:
            local = ffprobe_video(path)
            frames = extract_frames(path, out_dir=registry.root / "assets" / "frames" / record.asset_id)
            record.frames = [f.relative_to(registry.root).as_posix() for f in frames]
        else:
            local = {}
    except Exception as exc:   # noqa: BLE001 - corrupt/unreadable asset must not abort everything
        record.analysis_status = "failed"
        record.analysis_message = f"Local analysis failed: {exc}"
        return record

    record.width = int(local.get("width") or 0)
    record.height = int(local.get("height") or 0)
    record.duration = float(local.get("duration") or 0)
    record.fps = float(local.get("fps") or 0)
    record.aspect_ratio = local.get("aspect_ratio") or ""
    record.transparent = bool(local.get("transparent"))
    record.dominant_colors = list(local.get("dominant_colors") or [])
    record.background = local.get("background") or ""

    # ---- classification + local description --------------------------------
    name_stem = Path(record.original_name).stem.lower()
    if record.kind == "logo" or any(h in name_stem for h in LOGO_HINTS):
        record.classification = "logo"
    elif record.is_video:
        record.classification = "footage"
    elif record.transparent and min(record.width, record.height) < 600:
        record.classification = record.classification or "product"
    else:
        record.classification = record.classification or "image"

    # ---- vision analysis ----------------------------------------------------
    vision_available = _provider_supports_images(manager, provider)
    image_bytes: Optional[bytes] = None
    if vision_available:
        if record.is_video and record.frames:
            image_bytes = _read_bytes(registry.root / record.frames[0])
        elif record.is_image_like:
            image_bytes = _read_bytes(path)
        if image_bytes is not None and record.size <= 15 * 1024 * 1024:
            say(f"Vision analysis of {record.original_name}…")
            try:
                from core.ai_manager import AIManager
                manager2 = manager or AIManager()
                description = manager2.generate(
                    provider, model, VISION_SYSTEM_PROMPT,
                    "Describe this uploaded motion-graphics asset.",
                    api_key=api_key, base_url=base_url,
                    images=[(image_bytes, "image/jpeg" if image_bytes[:4] != b"\x89PNG" else "image/png")])
                data = json.loads(_strip_json(description))
                record.subject = str(data.get("subject") or "")[:200]
                record.description = str(data.get("description") or "")[:500]
                if data.get("classification") in ("logo", "product", "portrait", "background",
                                                  "illustration", "text", "footage"):
                    record.classification = data["classification"]
                record.recommended_usage = str(data.get("recommended_usage") or "")[:300]
            except Exception as exc:   # noqa: BLE001 - vision failure = manual mode, not abort
                record.analysis_message = f"Vision analysis unavailable: {str(exc)[:140]}"
        elif image_bytes is None:
            record.analysis_message = "No analyzable frame available for vision analysis."
    else:
        record.analysis_message = (
            "Provider has no image support — asset analysed locally (dimensions, colors, "
            "transparency); describe its content in the prompt for best results.")

    record.analysis_status = "analyzed"
    if not record.description:
        record.description = _local_description(record)
    record.recommended_usage = record.recommended_usage or _recommendation(record)
    return record


def _read_bytes(path: Path) -> Optional[bytes]:
    try:
        return path.read_bytes()
    except OSError:
        return None


def _provider_supports_images(manager, provider: str) -> bool:
    if manager is None or not provider:
        return False
    try:
        return bool(manager.supports_images(provider))
    except Exception:   # noqa: BLE001
        return False


def _strip_json(text: str) -> str:
    import re
    fence = re.search(r"```(?:json)?\s*(.*?)\s*```", text or "", re.S | re.I)
    return (fence.group(1) if fence else text or "").strip()


def _local_description(record: AssetRecord) -> str:
    """Honest description from local measurements only (no fake vision claims)."""
    parts = [f"{record.width}×{record.height}"]
    if record.transparent:
        parts.append("transparent background")
    elif record.background:
        parts.append(f"{record.background} background")
    if record.dominant_colors:
        parts.append("colors " + ", ".join(record.dominant_colors[:3]))
    if record.duration:
        parts.append(f"{record.duration:.1f}s video at {record.fps:.0f} fps")
    return f"{record.classification.capitalize()} — " + ", ".join(parts)


def _recommendation(record: AssetRecord) -> str:
    if record.classification == "logo":
        if record.transparent:
            return ("Logo with transparency — ideal for a clean reveal animation "
                    "(scale/fade, mask wipe or particle assembly) as a foreground layer.")
        return "Logo — use a clean reveal animation on a matching background color."
    if record.is_video:
        return ("Video footage — usable as background footage, a masked layer, "
                "a source clip with animated typography, or as visual reference.")
    if record.transparent:
        return "Product/foreground element — float it as a hero object or animated card."
    if record.width >= record.height:
        return "Wide image — works as a background layer or parallax pan."
    return "Image — usable as a hero object, framed card or masked element."
