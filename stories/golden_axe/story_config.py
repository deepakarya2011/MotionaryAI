"""Golden Axe story configuration (Python side).

This module is the single source of truth for the video settings, the seven
scene definitions and the exact frame ranges.  The same values are mirrored in
``js/gax_config.js`` (the browser side of the isolated renderer); the test suite
checks that both agree, and generates ``motionforge.json`` from this file.

Nothing here imports or modifies the existing MotionForge application.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List

STORY_SLUG = "golden_axe"
STORY_TITLE = "The Honest Woodcutter — The Golden Axe"
STORY_SUBTITLE = "A cinematic 2D storybook short, drawn entirely in code"

WIDTH = 1080
HEIGHT = 1920
FPS = 30
DURATION = 60.0            # seconds
TOTAL_FRAMES = 1800        # DURATION * FPS
ASPECT = "9:16"
SEED = 20261125
MORAL = "Honesty is the best policy."

#: Folder that contains this file (the isolated story root).
STORY_ROOT = Path(__file__).resolve().parent

#: Authored world size.  Only the central vertical band is visible on a 9:16
#: frame; the extra width is head-room for cinematic camera moves.
WORLD_W = 1920
WORLD_H = 3413

#: Visible 9:16 window kept narrow enough that the pond and the woodcutter view
#: never reveal empty world margins.
VIEW_W = 1080
VIEW_X_MIN = 0.0
VIEW_X_MAX = float(WORLD_W - VIEW_W)


@dataclass(frozen=True)
class SceneDef:
    index: int
    key: str
    name: str
    short: str
    start_frame: int
    end_frame: int          # exclusive
    module: str
    color: str
    camera: str

    @property
    def frames(self) -> int:
        return self.end_frame - self.start_frame

    @property
    def start_seconds(self) -> float:
        return self.start_frame / FPS

    @property
    def duration_seconds(self) -> float:
        return self.frames / FPS

    @property
    def end_seconds(self) -> float:
        return self.end_frame / FPS

    def to_dict(self) -> Dict:
        return {
            "index": self.index,
            "key": self.key,
            "name": self.name,
            "short": self.short,
            "startFrame": self.start_frame,
            "endFrame": self.end_frame,
            "frames": self.frames,
            "start": round(self.start_seconds, 6),
            "duration": round(self.duration_seconds, 6),
            "end": round(self.end_seconds, 6),
            "module": self.module,
            "color": self.color,
            "camera": self.camera,
        }


SCENES: List[SceneDef] = [
    SceneDef(1, "forest_intro", "Forest Introduction", "Forest", 0, 300,
             "stories.golden_axe.scenes.scene_01_forest_intro", "#3f8f4a", "slow pan right → follow the woodcutter"),
    SceneDef(2, "axe_falls", "The Axe Falls", "The Fall", 300, 600,
             "stories.golden_axe.scenes.scene_02_axe_falls", "#4d7f8c", "push in on the chopping block, tilt down to the pond"),
    SceneDef(3, "woodcutter_cries", "Woodcutter Cries", "Sorrow", 600, 900,
             "stories.golden_axe.scenes.scene_03_woodcutter_cries", "#3b4f74", "slow rise + settle on the sad woodcutter"),
    SceneDef(4, "golden_axe", "Golden Axe Appears", "The Fairy", 900, 1200,
             "stories.golden_axe.scenes.scene_04_golden_axe", "#d8a232", "low angle push toward the fairy"),
    SceneDef(5, "honest_answer", "Honest Answer", "Honesty", 1200, 1440,
             "stories.golden_axe.scenes.scene_05_honest_answer", "#2f9e8f", "two-shot framing fairy and woodcutter"),
    SceneDef(6, "three_axes", "Three Axes", "Three Axes", 1440, 1680,
             "stories.golden_axe.scenes.scene_06_three_axes", "#9aa7b0", "slow orbit-like drift, axe close-ups"),
    SceneDef(7, "happy_ending", "Happy Ending", "Ending", 1680, 1800,
             "stories.golden_axe.scenes.scene_07_happy_ending", "#e8842f", "slow pull back, final fade"),
]

SCENE_BY_INDEX: Dict[int, SceneDef] = {s.index: s for s in SCENES}
SCENE_BY_KEY: Dict[str, SceneDef] = {s.key: s for s in SCENES}


def scene_for_frame(frame: int) -> SceneDef:
    """Return the scene that owns an absolute (0-based) frame number."""
    frame = max(0, min(TOTAL_FRAMES - 1, int(frame)))
    for scene in SCENES:
        if scene.start_frame <= frame < scene.end_frame:
            return scene
    return SCENES[-1]


def validate() -> None:
    """Fail loudly if the timeline is not exactly 60 s / 1800 frames / 7 scenes."""
    if len(SCENES) != 7:
        raise ValueError(f"exactly 7 scenes are required, found {len(SCENES)}")
    if TOTAL_FRAMES != int(round(DURATION * FPS)):
        raise ValueError("TOTAL_FRAMES must equal DURATION * FPS")
    cursor = 0
    for scene in SCENES:
        if scene.start_frame != cursor:
            raise ValueError(f"scene {scene.index} starts at {scene.start_frame}, expected {cursor}")
        if scene.frames <= 0:
            raise ValueError(f"scene {scene.index} has no frames")
        cursor = scene.end_frame
    if cursor != TOTAL_FRAMES:
        raise ValueError(f"scenes cover {cursor} frames, expected {TOTAL_FRAMES}")
    if sum(s.frames for s in SCENES) != TOTAL_FRAMES:
        raise ValueError("scene frame counts do not add up to the total")


def motionforge_config() -> Dict:
    """The standard MotionForge project description (native app compatibility)."""
    return {
        "project_name": STORY_TITLE,
        "entry": "index.html",
        "width": WIDTH,
        "height": HEIGHT,
        "fps": FPS,
        "duration": DURATION,
        "background": "#0d1a14",
        "scenes": [
            {"name": s.short, "start": round(s.start_seconds, 4),
             "duration": round(s.duration_seconds, 4), "color": s.color}
            for s in SCENES
        ],
    }


def frame_schedule(scene_index: int | None = None) -> List[int]:
    """Absolute frame numbers to render (one scene or all 1800)."""
    if scene_index is None:
        return list(range(TOTAL_FRAMES))
    scene = SCENE_BY_INDEX[int(scene_index)]
    return list(range(scene.start_frame, scene.end_frame))


validate()
