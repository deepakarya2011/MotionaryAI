'''Local reference-video measurement: metadata, frame sampling, palette, layout and motion.

Everything here runs on the machine (FFmpeg/FFprobe + PNG frames decoded with the
stdlib).  No AI is involved, so these observations are *measured*, not guessed.
The vision model later adds the design-language opinions on top of them.

Deliberately bounded work
-------------------------
* at most ``MAX_SAMPLES`` frames per video (evenly spaced across its duration);
* each frame is decoded at a small analysis size, never the full resolution;
* palette + motion statistics are computed on a coarse grid of pixels.

Confidence levels
-----------------
Every value carries a ``confidence`` in 0..1.  Measured numbers (dimensions,
palette share, motion per sample pair) are high; anything inferred from a small
number of frames (e.g. "scene change style") is lower and labelled as such.
'''
from __future__ import annotations

import colorsys
import struct
import subprocess
import tempfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Tuple

from utils.ffmpeg_utils import media_summary, probe_media

# Keep child processes windowless on Windows (same flag as the app's FFmpeg use).
_CREATION_FLAGS = 0x08000000 if __import__("platform").system() == "Windows" else 0

# ------------------------------------------------------------------ limits
MAX_SAMPLES = 8            # frames extracted per video
ANALYSIS_SIZE = 160        # decoded frame width for measurement (px)
PALETTE_GRID = 48          # sampling grid used for colour statistics
PALETTE_COLOURS = 6

SUPPORTED_EXTENSIONS = {".mp4", ".mov", ".webm", ".m4v", ".avi", ".mkv"}

PALETTE_KEYS = ("primary", "secondary", "accent", "background", "text", "highlight")


class ReferenceError(RuntimeError):
    '''A reference could not be read (message is user-facing).'''


@dataclass
class ReferenceAnalysis:
    '''Measured facts about one reference video (no AI opinions).'''

    path: str
    duration: float = 0.0
    width: int = 0
    height: int = 0
    fps: float = 0.0
    aspect_ratio: str = ""
    aspect_value: float = 0.0
    codec: str = ""
    frame_count_sampled: int = 0
    palette: Dict[str, str] = field(default_factory=dict)
    palette_share: Dict[str, float] = field(default_factory=dict)
    luminance: float = 0.0
    saturation: float = 0.0
    contrast: float = 0.0
    edge_density: float = 0.0
    text_band: Dict[str, float] = field(default_factory=dict)
    motion: Dict[str, float] = field(default_factory=dict)
    frame_times: List[float] = field(default_factory=list)
    confidence: Dict[str, float] = field(default_factory=dict)
    samples: List[str] = field(default_factory=list)   # extracted PNG paths (temp)
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict:
        data = self.__dict__.copy()
        data.pop("samples", None)   # temp files are never persisted
        return data

    def summary(self) -> str:
        return (f"{self.width}×{self.height} · {self.aspect_ratio} · {self.duration:.1f}s · "
                f"{self.frame_count_sampled} frames analysed")


# ------------------------------------------------------------------ probing
def probe_reference(ffprobe: str, path: str | Path) -> ReferenceAnalysis:
    '''Read stream metadata with FFprobe (cheap, no frame decoding).'''
    path = Path(path)
    if not path.is_file():
        raise ReferenceError(f"Reference video not found: {path.name}")
    if path.suffix.lower() not in SUPPORTED_EXTENSIONS:
        raise ReferenceError(
            f"Unsupported reference format '{path.suffix}'. Use MP4, MOV or WebM.")
    if not ffprobe:
        raise ReferenceError("FFprobe is not available, so reference videos cannot be read.")
    try:
        info = media_summary(probe_media(ffprobe, str(path)))
    except Exception as exc:
        raise ReferenceError(f"Could not read '{path.name}': {str(exc)[:200]}") from exc
    if not info or not info.get("width") or not info.get("height"):
        raise ReferenceError(f"'{path.name}' has no readable video stream.")
    analysis = ReferenceAnalysis(path=str(path))
    analysis.width = int(info.get("width") or 0)
    analysis.height = int(info.get("height") or 0)
    try:
        analysis.fps = float(info.get("fps") or 0)
    except (TypeError, ValueError):
        analysis.fps = 0.0
    try:
        analysis.duration = float(info.get("duration") or 0)
    except (TypeError, ValueError):
        analysis.duration = 0.0
    analysis.codec = str(info.get("video_codec") or "")
    if analysis.duration <= 0 and analysis.fps > 0 and info.get("nb_frames"):
        analysis.duration = float(info["nb_frames"]) / analysis.fps
    analysis.aspect_value = analysis.width / analysis.height if analysis.height else 0.0
    analysis.aspect_ratio = ratio_label(analysis.width, analysis.height)
    analysis.confidence["metadata"] = 1.0
    return analysis


def ratio_label(width: int, height: int) -> str:
    '''Nearest standard ratio label for a pixel size (never claims precision).'''
    if not (width and height):
        return ""
    value = width / height
    for w, h in ((16, 9), (9, 16), (1, 1), (4, 5), (5, 4), (3, 2), (2, 3), (4, 3), (3, 4),
                 (21, 9), (9, 21)):
        if abs(value - w / h) <= 0.015:
            return f"{w}:{h}"
    from math import gcd
    g = gcd(int(width), int(height)) or 1
    w, h = int(width) // g, int(height) // g
    return f"{w}:{h}" if w <= 40 and h <= 40 else f"{value:.2f}:1"


# ------------------------------------------------------------------ sampling
def sample_times(duration: float, count: int = MAX_SAMPLES) -> List[float]:
    '''Evenly spaced timestamps inside the video (avoiding the very first/last frame).'''
    if duration <= 0:
        return [0.0]
    count = max(2, min(MAX_SAMPLES, int(count)))
    step = duration / count
    return [round(step * (i + 0.5), 3) for i in range(count)]


def extract_frames(ffmpeg: str, path: str | Path, times: List[float],
                   out_dir: str | Path) -> List[Tuple[float, Path]]:
    '''Grab one PNG per timestamp, scaled down to ``ANALYSIS_SIZE`` px wide.'''
    if not ffmpeg:
        raise ReferenceError("FFmpeg is not available, so reference frames cannot be extracted.")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    frames: List[Tuple[float, Path]] = []
    for index, stamp in enumerate(times):
        target = out_dir / f"ref_{index:02d}.png"
        command = [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-ss", f"{max(0.0, float(stamp)):.3f}", "-i", str(path),
            "-frames:v", "1", "-vf", f"scale={ANALYSIS_SIZE}:-2:flags=fast_bilinear",
            str(target),
        ]
        try:
            subprocess.run(command, timeout=45, check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                           creationflags=_CREATION_FLAGS)
        except subprocess.CalledProcessError as exc:
            detail = (exc.stderr or b"").decode("utf-8", "replace")[-300:] if exc.stderr else ""
            raise ReferenceError(f"Frame extraction failed at {stamp:.1f}s: {detail}") from exc
        except subprocess.TimeoutExpired as exc:
            raise ReferenceError(f"Frame extraction timed out at {stamp:.1f}s.") from exc
        if target.is_file() and target.stat().st_size > 0:
            frames.append((stamp, target))
    if not frames:
        raise ReferenceError("No frames could be extracted from this reference.")
    return frames


# ------------------------------------------------------------------ PNG decode
def decode_png(path: str | Path) -> Tuple[int, int, List[Tuple[int, int, int]]]:
    '''Minimal PNG reader (8-bit RGB/RGBA, no interlace) → (w, h, pixels).'''
    data = Path(path).read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ReferenceError("Extracted frame is not a PNG image.")
    pos, width, height, depth, colour_type = 8, 0, 0, 0, 0
    idat = bytearray()
    while pos < len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        kind = data[pos + 4:pos + 8]
        chunk = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if kind == b"IHDR":
            width, height, depth, colour_type = struct.unpack(">IIBB", chunk[:10])
            if depth != 8 or colour_type not in (2, 6):
                raise ReferenceError("Unsupported PNG frame format for analysis.")
        elif kind == b"IDAT":
            idat.extend(chunk)
        elif kind == b"IEND":
            break
    raw = zlib.decompress(bytes(idat))
    channels = 4 if colour_type == 6 else 3
    stride = width * channels
    pixels: List[Tuple[int, int, int]] = []
    previous = bytearray(stride)
    offset = 0
    for _row in range(height):
        filter_type = raw[offset]
        offset += 1
        line = bytearray(raw[offset:offset + stride])
        offset += stride
        if filter_type == 1:      # Sub
            for i in range(channels, stride):
                line[i] = (line[i] + line[i - channels]) & 0xFF
        elif filter_type == 2:    # Up
            for i in range(stride):
                line[i] = (line[i] + previous[i]) & 0xFF
        elif filter_type == 3:    # Average
            for i in range(stride):
                left = line[i - channels] if i >= channels else 0
                line[i] = (line[i] + ((left + previous[i]) >> 1)) & 0xFF
        elif filter_type == 4:    # Paeth
            for i in range(stride):
                a = line[i - channels] if i >= channels else 0
                b = previous[i]
                c = previous[i - channels] if i >= channels else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pred = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                line[i] = (line[i] + pred) & 0xFF
        previous = line
        for x in range(width):
            base = x * channels
            pixels.append((line[base], line[base + 1], line[base + 2]))
    return width, height, pixels


# ------------------------------------------------------------------ colour
def _to_hex(rgb: Tuple[int, int, int]) -> str:
    return "#%02x%02x%02x" % rgb


def _luma(rgb: Tuple[int, int, int]) -> float:
    return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]


def _sat(rgb: Tuple[int, int, int]) -> float:
    _hue, lightness, saturation = colorsys.rgb_to_hls(rgb[0] / 255, rgb[1] / 255, rgb[2] / 255)
    return saturation * (1 - abs(2 * lightness - 1))   # HSV saturation: vivid colours score high


def _grid(pixels: List[Tuple[int, int, int]], width: int, height: int, grid: int) -> List[Tuple[int, int, int]]:
    '''Sample pixels on an even grid (bounded work, stable statistics).'''
    if width <= 0 or height <= 0:
        return pixels
    out: List[Tuple[int, int, int]] = []
    step_x = max(1, width // grid)
    step_y = max(1, height // grid)
    for y in range(0, height, step_y):
        for x in range(0, width, step_x):
            out.append(pixels[y * width + x])
    return out


def extract_palette(images: List[Tuple[int, int, List[Tuple[int, int, int]]]]) -> Dict[str, object]:
    '''Quantise sampled pixels into the six role colours.

    Returns ``{role: hex, "share": {role: pct}, "confidence": 0..1}``.
    Roles are assigned by measured luminance/saturation and by area share —
    a documented heuristic, not a claimed semantic classification.
    '''
    buckets: Dict[int, List[float]] = {}
    totals = 0
    for width, height, pixels in images:
        for rgb in _grid(pixels, width, height, PALETTE_GRID):
            totals += 1
            # 6-bit per channel buckets; share across all sampled frames.
            key = (rgb[0] >> 4) << 12 | (rgb[1] >> 4) << 8 | (rgb[2] >> 4)
            bucket = buckets.setdefault(key, [0.0, 0.0, 0.0, 0.0])
            bucket[0] += 1.0
            bucket[1] += rgb[0]
            bucket[2] += rgb[1]
            bucket[3] += rgb[2]
    if not buckets:
        return {"palette": {}, "share": {}, "confidence": 0.0}
    ordered = sorted(buckets.values(), key=lambda item: item[0], reverse=True)
    colours = []
    for count, r, g, b in ordered[:PALETTE_COLOURS * 4]:
        mean = (r / count, g / count, b / count)
        colours.append((count / max(1, totals), (_clamp(mean[0]), _clamp(mean[1]), _clamp(mean[2]))))
    colours = _merge_similar(colours, PALETTE_COLOURS)
    # Roles -----------------------------------------------------------------
    by_luma = sorted(colours, key=lambda item: _luma(item[1]))
    background = by_luma[0][1]
    text = by_luma[-1][1]
    by_sat = sorted(colours, key=lambda item: _sat(item[1]), reverse=True)
    accent = by_sat[0][1]
    vivid = [item for item in colours if _sat(item[1]) > 0.35 and item[1] not in (background, text, accent)]
    primary = vivid[0][1] if vivid else by_luma[max(0, len(by_luma) // 2)][1]
    rest = [item for item in by_sat if item[1] not in (background, text, accent, primary)]
    secondary = rest[0][1] if rest else by_luma[min(len(by_luma) - 1, len(by_luma) // 2)][1]
    highlight = _lighten(accent, 0.45) if _luma(accent) < 200 else accent
    palette = {
        "background": _to_hex(background),
        "text": _to_hex(text),
        "primary": _to_hex(primary),
        "secondary": _to_hex(secondary),
        "accent": _to_hex(accent),
        "highlight": _to_hex(highlight),
    }
    share = {role: round(_share_for(rgb, colours) * 100, 1) for role, rgb in (
        (role, _from_hex(value)) for role, value in palette.items())}
    confidence = max(0.0, min(1.0, 0.45 + 0.08 * len(colours)))
    return {"palette": palette, "share": share, "confidence": round(confidence, 2)}


def _clamp(value: int) -> int:
    return int(max(0, min(255, value)))


def _merge_similar(colours: List[Tuple[float, Tuple[int, int, int]]], limit: int):
    merged: List[Tuple[float, Tuple[int, int, int]]] = []
    for share, rgb in colours:
        for index, (other_share, other_rgb) in enumerate(merged):
            if sum(abs(a - b) for a, b in zip(rgb, other_rgb)) < 42:
                total = other_share + share
                blend = tuple(int((other_rgb[i] * other_share + rgb[i] * share) / max(1e-6, total))
                              for i in range(3))
                merged[index] = (total, blend)
                break
        else:
            merged.append((share, rgb))
        if len(merged) >= limit:
            break
    return sorted(merged[:limit], key=lambda item: item[0], reverse=True)


def _share_for(rgb: Tuple[int, int, int], colours) -> float:
    for share, other in colours:
        if sum(abs(a - b) for a, b in zip(rgb, other)) < 30:
            return share
    return 0.0


def _from_hex(value: str) -> Tuple[int, int, int]:
    value = value.lstrip("#")
    return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)


def _lighten(rgb: Tuple[int, int, int], amount: float) -> Tuple[int, int, int]:
    return tuple(_clamp(int(c + (255 - c) * amount)) for c in rgb)


# ------------------------------------------------------------------ visual stats
def visual_statistics(images: List[Tuple[int, int, List[Tuple[int, int, int]]]]) -> Dict[str, object]:
    '''Luminance, contrast, saturation, edge density and text-band placement.'''
    luma_values: List[float] = []
    sat_values: List[float] = []
    top_dark = bottom_dark = mid_dark = 0
    edge_hits = edge_total = 0
    first = images[0]
    width, height, pixels = first
    grid = _grid(pixels, width, height, PALETTE_GRID * 2)
    for rgb in grid:
        luma_values.append(_luma(rgb))
        sat_values.append(_sat(rgb))
    mean = sum(luma_values) / max(1, len(luma_values))
    variance = sum((value - mean) ** 2 for value in luma_values) / max(1, len(luma_values))
    # Contrast = normalised spread (0..1)
    contrast = min(1.0, (variance ** 0.5) / 128.0)
    # Rough "ink coverage": share of clearly non-background pixels in thirds.
    background = sum(luma_values) / len(luma_values) if luma_values else 128
    stride = max(1, width // PALETTE_GRID)
    for y in range(0, height, stride):
        for x in range(0, width, stride):
            luma = _luma(pixels[y * width + x])
            if abs(luma - background) > 42:
                if y < height / 3:
                    top_dark += 1
                elif y > 2 * height / 3:
                    bottom_dark += 1
                else:
                    mid_dark += 1
            # edge test against the right neighbour
            if x + stride < width:
                edge_total += 1
                if abs(luma - _luma(pixels[y * width + x + stride])) > 26:
                    edge_hits += 1
    total = max(1, top_dark + mid_dark + bottom_dark)
    return {
        "luminance": round(mean / 255, 3),
        "saturation": round(sum(sat_values) / max(1, len(sat_values)), 3),
        "contrast": round(contrast, 3),
        "edge_density": round(edge_hits / max(1, edge_total), 3),
        "text_band": {
            "top": round(100 * top_dark / total, 1),
            "middle": round(100 * mid_dark / total, 1),
            "bottom": round(100 * bottom_dark / total, 1),
        },
    }


def motion_statistics(images: List[Tuple[float, int, int, List[Tuple[int, int, int]]]]) -> Dict[str, float]:
    '''Frame-to-frame change: motion amount, change location and pacing.

    Compares consecutive samples on a coarse grid.  These are *measured*
    differences between sampled frames, not recovered motion curves.
    '''
    if len(images) < 2:
        return {"amount": 0.0, "centre_bias": 0.0, "direction": 0.0, "confidence": 0.0,
                "scene_change_estimate": 0.0}
    amount_total = 0.0
    centre_hits = edge_hits = 0
    dx_total = dy_total = 0.0
    jumps = 0
    for (t0, w0, h0, p0), (t1, w1, h1, p1) in zip(images, images[1:]):
        if (w0, h0) != (w1, h1):
            continue
        grid = PALETTE_GRID
        step_x = max(1, w0 // grid)
        step_y = max(1, h0 // grid)
        changes = 0
        samples = 0
        for y in range(0, h0 - step_y, step_y):
            for x in range(0, w0 - step_x, step_x):
                a = p0[y * w0 + x]
                b = p1[y * w1 + x]
                diff = sum(abs(a[i] - b[i]) for i in range(3))
                samples += 1
                if diff > 45:
                    changes += 1
                    centre = (0.18 * w0 < x < 0.82 * w0) and (0.18 * h0 < y < 0.82 * h0)
                    centre_hits += 1 if centre else 0
                    edge_hits += 0 if centre else 1
                    # Crude direction: which neighbour moved *towards* the new colour
                    if x + step_x < w0:
                        right = p1[y * w1 + x + step_x]
                        left = p1[y * w1 + max(0, x - step_x)]
                        dx_total += 1 if abs(sum(abs(b[i] - right[i]) for i in range(3))) < \
                            abs(sum(abs(b[i] - left[i]) for i in range(3))) else -1
                    if y + step_y < h0:
                        down = p1[(y + step_y) * w1 + x]
                        up = p1[max(0, y - step_y) * w1 + x]
                        dy_total += 1 if abs(sum(abs(b[i] - down[i]) for i in range(3))) < \
                            abs(sum(abs(b[i] - up[i]) for i in range(3))) else -1
        share = changes / max(1, samples)
        amount_total += share
        if share > 0.62:
            jumps += 1
    pairs = max(1, len(images) - 1)
    moved = centre_hits + edge_hits
    return {
        "amount": round(amount_total / pairs, 3),
        "centre_bias": round(centre_hits / max(1, moved), 2),
        "direction_x": round(dx_total / max(1, moved), 2),
        "direction_y": round(dy_total / max(1, moved), 2),
        "scene_change_estimate": round(jumps / pairs, 2),
        "confidence": round(min(0.9, 0.3 + 0.12 * pairs), 2),
    }


def analyse_visually(ffmpeg: str, ffprobe: str, path: str | Path) -> ReferenceAnalysis:
    '''Full local analysis: probe → sample → palette → layout/motion statistics.'''
    analysis = probe_reference(ffprobe, path)
    times = sample_times(analysis.duration)
    workdir = Path(tempfile.mkdtemp(prefix="mf_ref_"))
    frames = extract_frames(ffmpeg, path, times, workdir)
    decoded = [(stamp, *decode_png(frame)) for stamp, frame in frames]
    palette = extract_palette([(w, h, pixels) for _stamp, w, h, pixels in decoded])
    stats = visual_statistics([(w, h, pixels) for _stamp, w, h, pixels in decoded])
    motion = motion_statistics(decoded)
    analysis.frame_times = [stamp for stamp, _ in frames]
    analysis.frame_count_sampled = len(frames)
    analysis.samples = [str(frame) for _, frame in frames]
    analysis.palette = palette["palette"]
    analysis.palette_share = palette["share"]
    analysis.luminance = stats["luminance"]
    analysis.saturation = stats["saturation"]
    analysis.contrast = stats["contrast"]
    analysis.edge_density = stats["edge_density"]
    analysis.text_band = stats["text_band"]
    analysis.motion = motion
    analysis.confidence.update({
        "palette": palette["confidence"],
        "layout": 0.7,
        "motion": motion["confidence"],
    })
    if analysis.duration < 1.0:
        analysis.warnings.append("Very short reference: motion and pacing estimates are weak.")
    return analysis
