"""Rendering performance modes and their effect on the pipeline.

The three modes change *how much work* is done, never *which moments* are
rendered:

================  ==============  ==============  =================
mode              settle wait     PNG step        encoder
================  ==============  ==============  =================
Draft             short           compressed      quality −1
Balanced          standard        compressed      as selected
High Quality      standard        compressed      as selected
================  ==============  ==============  =================

Frame timestamps are always ``frame_index / fps`` (core.timeline), so no mode
can alter animation timing or skip a frame.
"""
from __future__ import annotations

import os
from typing import Dict

from config.settings import RENDER_MODES

SETTLE_SECONDS: Dict[str, float] = {"Draft": 0.008, "Balanced": 0.015, "High Quality": 0.02}
Quality_ORDER = ["Draft", "Medium", "High", "Ultra"]


def normalized(mode: str) -> str:
    return mode if mode in RENDER_MODES else "Balanced"


MODE_GUIDE: Dict[str, str] = {
    "Draft": "lower preview scale, shorter settle wait, faster encoder preset — for testing animations",
    "Balanced": "standard preview and render quality, moderate resource usage",
    "High Quality": "full selected resolution, best available encoding quality — for the final export",
}


def describe(mode: str) -> str:
    return MODE_GUIDE.get(normalized(mode), "")


def settle_seconds(mode: str) -> float:
    return SETTLE_SECONDS.get(normalized(mode), 0.03)


def preview_scale(mode: str) -> int:
    return int(RENDER_MODES[normalized(mode)]["preview_scale"])


def quality_for(mode: str) -> str:
    return str(RENDER_MODES[normalized(mode)]["quality"])


def downgrade_quality(quality: str) -> str:
    try:
        idx = Quality_ORDER.index(quality)
    except ValueError:
        return "Medium"
    return Quality_ORDER[max(0, idx - 1)]


def effective_quality(settings, mode: str) -> str:
    """Quality actually used by the encoder for this mode."""
    quality = settings.quality if settings.quality in Quality_ORDER else "High"
    if normalized(mode) == "Draft":
        return downgrade_quality(quality)
    return quality


def effective_crf(settings, mode: str) -> int:
    from config.settings import QUALITY_CRF

    if settings.crf is not None:
        return int(settings.crf)
    return QUALITY_CRF.get(effective_quality(settings, mode), 18)


def encoder_preset(settings, mode: str) -> str:
    """libx264/x265 preset: faster iteration in Draft, fast/medium balanced, slow only for Ultra."""
    if normalized(mode) == "Draft":
        return "veryfast"
    if normalized(mode) == "Balanced":
        return "faster" if settings.quality != "Ultra" else "medium"
    return "medium" if settings.quality != "Ultra" else "slow"


def effective_codec(fmt: str) -> str:
    from config.settings import FORMAT_PRESETS

    preset = FORMAT_PRESETS.get(fmt)
    return str(preset["codec"]) if preset else "h264"


def capture_env() -> Dict[str, str]:
    """Process environment tweaks for the render thread (PNG filter cost drop).

    ``FILTER_TYPE`` 4 is "Paeth"; libpng's adaptive filtering (the default) costs
    several extra passes over the whole image for minimal size win on rendered
    frames.  Only affects PNG *compression*, not pixels.
    """
    return {"PIL_PNG_FILTER": "1"}


def apply_capture_env() -> None:
    for key, value in capture_env().items():
        os.environ.setdefault(key, value)
