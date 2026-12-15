"""Isolated HyperFrames integration layer for Voiceover to Motion ONLY.

Attribution: uses the HyperFrames composition contract and CLI
(https://github.com/heygen-com/hyperframes, Apache-2.0). Normal MotionForge
video editing, timeline, and non-Voiceover projects do not import or run this
package.
"""
from __future__ import annotations

from core.hyperframes.adapters import render_registry_composition
from core.hyperframes.bridge import (
    HyperFramesError,
    HyperFramesStatus,
    detect_hyperframes_status,
    render_hyperframes_frames,
    run_hyperframes_check,
)
from core.hyperframes.composer import (
    build_hyperframes_project,
    is_hyperframes_project,
    parse_hyperframes_reply,
    update_hyperframes_layer_toggles,
)
from core.hyperframes.prompts import (
    hyperframes_system_prompt,
    hyperframes_user_prompt,
)
from core.hyperframes.registry import (
    get_motion_entry,
    list_transitions,
    list_visual_styles,
    registry_summary,
    search_motion_registry,
)

__all__ = [
    "HyperFramesError",
    "HyperFramesStatus",
    "build_hyperframes_project",
    "detect_hyperframes_status",
    "get_motion_entry",
    "hyperframes_system_prompt",
    "hyperframes_user_prompt",
    "is_hyperframes_project",
    "list_transitions",
    "list_visual_styles",
    "parse_hyperframes_reply",
    "registry_summary",
    "render_hyperframes_frames",
    "render_registry_composition",
    "run_hyperframes_check",
    "search_motion_registry",
    "update_hyperframes_layer_toggles",
]
