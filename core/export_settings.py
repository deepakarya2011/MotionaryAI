"""Export settings shared by the UI, render jobs and the encoder."""
from __future__ import annotations

import copy
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Dict, Optional

from config.settings import FORMAT_PRESETS, QUALITY_CRF, RESOLUTION_PRESETS


@dataclass
class ExportSettings:
    width: int = 1920
    height: int = 1080
    fps: int = 60
    duration: float = 10.0
    start_time: float = 0.0
    format: str = "MP4 H.264"
    quality: str = "High"
    bitrate: str = ""            # e.g. "20M"; empty = CRF based (CPU) / auto (GPU)
    crf: Optional[int] = None    # None = derive from quality
    codec: str = ""              # "auto" = h264/hevc from format; or explicit
    audio_enabled: bool = False
    audio_bitrate: str = "192k"
    output_dir: str = ""
    filename: str = "render"
    transparent: bool = False
    use_nvenc: bool = False
    scale_to_even: bool = True
    render_scale: int = 1        # supersampling factor (1 = off)
    perf_mode: str = "Balanced"  # Draft | Balanced | High Quality
    motion_blur: bool = False    # opt-in 2x temporal sub-sampling for <60fps exports
    # Part 4 — where the output dimensions come from:
    #   "project" = the project canvas, "aspect" = a chosen aspect preset,
    #   "custom"  = the width/height fields.
    size_mode: str = "custom"
    aspect_key: str = ""         # aspect preset key for size_mode == "aspect"
    composition: str = "fit"     # fit | fill | stretch (see config.COMPOSITION_MODES)
    crop_overscan: bool = False  # fill: render the source larger, crop in FFmpeg
    source_canvas: str = ""      # authored "WxH" of the project (blank = export size)
    encoder: str = "auto"        # auto | cpu | h264_amf | hevc_amf | h264_nvenc | libx264 ...
    threads: int = 0             # 0 = auto (cores - 1) for libx264/libx265
    #: Media integration: the user's original voiceover/video audio is muxed
    #: over the rendered motion graphics (the narration is never replaced).
    audio_source: str = ""
    #: Optional caption export (SRT/VTT sidecars and opt-in burn-in; never burned by default).
    export_srt: bool = False
    export_vtt: bool = False
    burn_captions: bool = False
    subtitles_path: str = ""
    #: Optional source background video composited underneath transparent overlay PNGs.
    background_video: str = ""
    background_fit: str = "cover"

    # ------------------------------------------------------------------
    def __post_init__(self) -> None:
        if self.scale_to_even:
            self.width = make_even(self.width)
            self.height = make_even(self.height)

    @property
    def end_time(self) -> float:
        return min(self.duration, self.start_time + max(0.1, self.duration - self.start_time))

    @property
    def range_duration(self) -> float:
        return max(0.1, self.duration - self.start_time)

    @property
    def container(self) -> str:
        return FORMAT_PRESETS.get(self.format, FORMAT_PRESETS["MP4 H.264"])["container"]

    @property
    def extension(self) -> str:
        if self.format == "PNG Sequence":
            return ""
        preset = FORMAT_PRESETS.get(self.format)
        if preset is None:
            preset = FORMAT_PRESETS["MP4 H.264"]
        return str(preset["ext"])

    @property
    def effective_crf(self) -> int:
        if self.crf is not None:
            return int(self.crf)
        return QUALITY_CRF.get(self.quality, 18)

    def crf_for_mode(self, mode: str) -> int:
        """CRF honoured at encode time (Draft steps one quality level down)."""
        from utils.governor import effective_crf

        return effective_crf(self, mode)

    def output_path(self) -> Path:
        directory = Path(self.output_dir or ".")
        name = (self.filename or "render").strip()
        if self.format == "PNG Sequence":
            return directory / sanitize_name(name)
        ext = self.extension
        if name.lower().endswith(ext.lower()):
            name = name[: -len(ext)]
        return directory / (sanitize_name(name) + ext)

    def frame_size(self) -> tuple:
        s = max(1, int(self.render_scale))
        return self.width * s, self.height * s

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ExportSettings":
        known = set(cls.__dataclass_fields__)  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in (data or {}).items() if k in known})

    def clone(self) -> "ExportSettings":
        return ExportSettings(**copy.deepcopy(self.to_dict()))

    def summary(self) -> str:
        return (
            f"{self.width}x{self.height} @ {self.fps}fps · {self.range_duration:.2f}s · "
            f"{self.format} · {self.quality} · {self.perf_mode}"
        )


def make_even(value: int) -> int:
    v = max(2, int(value))
    return v if v % 2 == 0 else v + 1


def sanitize_name(name: str) -> str:
    invalid = '<>:"/\\|?*'
    cleaned = "".join("_" if c in invalid else c for c in name).strip(" .")
    return cleaned or "render"


def resolution_pairs() -> Dict[str, tuple]:
    return {k: v for k, v in RESOLUTION_PRESETS.items() if v}
