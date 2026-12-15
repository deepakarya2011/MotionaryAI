"""MotionForge project model: the `motionforge.json` file plus in-memory settings."""
from __future__ import annotations

import copy
import json
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Dict, List, Optional

from config.settings import PROJECT_FILE_NAME, SCENE_DOC_FILE_NAME
from utils.logger import get_logger

log = get_logger("project")

DEFAULT_PROJECT = {
    "project_name": "Untitled Motion",
    "entry": "index.html",
    "width": 1920,
    "height": 1080,
    "fps": 60,
    "duration": 10,
    "background": "#000000",
    "scenes": [],
    "engine": "legacy",
    "engine_settings": {},
    "motion_rules_enabled": True,
    "editable_scene_objects": False,
    "media": {},
}




@dataclass
class Scene:
    name: str
    start: float
    duration: float
    color: str = "#4f8cff"

    @property
    def end(self) -> float:
        return round(self.start + self.duration, 6)


def default_scenes(duration: float, count: int = 3) -> List[Scene]:
    """Evenly split a duration into named scenes (fallback when a project has none)."""
    count = max(1, count)
    step = round(duration / count, 4)
    scenes = []
    for i in range(count):
        start = round(i * step, 4)
        end = round(duration if i == count - 1 else (i + 1) * step, 4)
        scenes.append(Scene(name=f"Scene {i + 1}", start=start, duration=round(end - start, 4)))
    return scenes


class MotionForgeProject:
    """A project folder + its render settings.

    The folder itself is never modified: `motionforge.json` is stored in the app's
    data directory unless the file already existed inside the project folder.
    """

    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()
        self.name: str = self.root.name
        self.entry: str = "index.html"
        self.width: int = 1920
        self.height: int = 1080
        self.fps: int = 60
        self.duration: float = 10.0
        self.background: str = "#000000"
        self.scenes: List[Scene] = []
        self.extra: Dict[str, Any] = {}
        self.config_path: Optional[Path] = None
        self.config_from_disk: bool = False
        self.duration_source: str = "default"
        self.scenes_source: str = "default"
        self.aspect_key: str = "landscape-16-9"
        # Authored composition size.  set_canvas() changes width/height but never
        # touches these, so the original ratio stays known for Fit/Fill/Stretch.
        self.source_width: int = 0
        self.source_height: int = 0
        self.composition: str = "fit"
        #: Graphics engine: legacy | pixi2d | three3d | hybrid (core/ai/engine_spec).
        #: Absent in older projects, which therefore keep rendering as legacy.
        self.engine: str = "legacy"
        self.engine_settings: Dict[str, Any] = {}
        # Master creative-rule mode is project metadata; legacy projects default ON.
        self.motion_rules_enabled: bool = True
        #: Editable Scene Objects mode: the project is a structured scene document
        #: (``scene_objects.json``) with individually editable objects instead of a
        #: flattened composition.  Set by generation, never inferred.
        self.editable_scene_objects: bool = False
        #: AI Assistant generation settings persisted per project (backward-compatible).
        self.generation_settings: Dict[str, Any] = {}
        #: Auto Motion Graphics: uploaded media metadata (source video, narration
        #: audio, language, caption state).  Empty for prompt-generated projects.
        self.media: Dict[str, Any] = {}
        #: Scene-document schema validation problems (reported, never swallowed).
        self.scene_validation: List[str] = []

    # ------------------------------------------------------------------
    @property
    def entry_path(self) -> Path:
        return (self.root / self.entry).resolve()

    @property
    def total_frames(self) -> int:
        return max(1, int(round(self.duration * self.fps)))

    @property
    def aspect(self) -> str:
        return self.width / self.height if self.height else 1.0

    def set_canvas(self, width: int, height: int, aspect_key: Optional[str] = None) -> None:
        """Change the canvas size; the project keeps its animations, only the
        stage size changes (see mf_stage.js for the non-stretching presentation)."""
        from core import aspect_ratio

        if not self.source_width or not self.source_height:
            # Remember the authored size the first time the canvas moves away
            # from it: composition warnings and Fit/Fill modes need it.
            self.source_width, self.source_height = self.width, self.height
        self.width = max(2, int(width))
        self.height = max(2, int(height))
        # Aspect key is derived from the authoritative dimensions. An explicit
        # preset identifier cannot be allowed to disagree with width/height.
        matched = aspect_ratio.match_preset(self.width, self.height)
        self.aspect_key = matched if matched != aspect_ratio.CUSTOM_KEY else (aspect_key or matched)

    def source_size(self) -> tuple:
        return (self.source_width or self.width, self.source_height or self.height)

    def is_valid(self) -> bool:
        return self.entry_path.is_file()

    @property
    def scene_doc_path(self) -> Path:
        """The editable scene document (only meaningful in Editable Scene Objects mode)."""
        return self.root / SCENE_DOC_FILE_NAME

    def to_dict(self) -> Dict[str, Any]:
        data = {
            "project_name": self.name,
            "entry": self.entry,
            "width": int(self.width),
            "height": int(self.height),
            "aspect_ratio": self.aspect_key,
            "source_width": int(self.source_width or self.width),
            "source_height": int(self.source_height or self.height),
            "composition": self.composition,
            "engine": self.engine,
            "engine_settings": dict(self.engine_settings),
            "motion_rules_enabled": bool(self.motion_rules_enabled),
            "editable_scene_objects": bool(self.editable_scene_objects),
            "fps": int(self.fps),
            "duration": round(float(self.duration), 6),
            "background": self.background,
            "scenes": [asdict(s) for s in self.scenes],
            "media": dict(self.media),
        }
        if self.generation_settings:
            data["generation_settings"] = dict(self.generation_settings)
        data.update(self.extra)
        return data

    def apply_dict(self, data: Dict[str, Any], keep_unknown: bool = False) -> None:
        if not isinstance(data, dict):
            raise ValueError("Project configuration must be a JSON object")
        if "project_name" in data and str(data["project_name"]).strip():
            self.name = str(data["project_name"]).strip()
        if "entry" in data and str(data["entry"]).strip():
            self.entry = str(data["entry"]).strip().replace("\\", "/")
        for key in ("width", "height", "fps"):
            if key in data:
                try:
                    setattr(self, key, int(float(data[key])))
                except (TypeError, ValueError):
                    pass
        if "duration" in data:
            try:
                dur = float(data["duration"])
                if dur > 0:
                    self.duration = dur
                    self.duration_source = "project"
            except (TypeError, ValueError):
                pass
        if "background" in data:
            self.background = str(data["background"])
        from core import aspect_ratio
        matched_aspect = aspect_ratio.match_preset(self.width, self.height)
        self.aspect_key = matched_aspect
        for key in ("source_width", "source_height"):
            if key in data:
                try:
                    setattr(self, key, int(float(data[key])))
                except (TypeError, ValueError):
                    pass
        if data.get("composition") in ("fit", "fill", "stretch"):
            self.composition = str(data["composition"])
        from core.ai.engine_spec import normalize_engine
        self.engine = normalize_engine(data.get("engine"), default="legacy")
        if isinstance(data.get("engine_settings"), dict):
            self.engine_settings = dict(data["engine_settings"])
        self.motion_rules_enabled = bool(data.get("motion_rules_enabled", True))
        self.editable_scene_objects = bool(data.get("editable_scene_objects", False))
        self.media = dict(data["media"]) if isinstance(data.get("media"), dict) else {}
        if isinstance(data.get("generation_settings"), dict):
            self.generation_settings = dict(data["generation_settings"])
        else:
            self.generation_settings = {}
        if not self.source_width or not self.source_height:
            self.source_width, self.source_height = self.width, self.height
        if isinstance(data.get("scenes"), list):
            scenes: List[Scene] = []
            for i, s in enumerate(data["scenes"]):
                if isinstance(s, dict) and "start" in s and ("duration" in s or "end" in s):
                    try:
                        start = float(s["start"])
                        duration = float(s["duration"]) if "duration" in s else float(s["end"]) - start
                        if duration <= 0:
                            continue
                        scenes.append(
                            Scene(
                                name=str(s.get("name", f"Scene {i + 1}")),
                                start=start,
                                duration=duration,
                                color=str(s.get("color", "#4f8cff")),
                            )
                        )
                    except (TypeError, ValueError):
                        continue
            if scenes:
                self.scenes = sorted(scenes, key=lambda x: x.start)
                self.scenes_source = "project"
        if keep_unknown:
            known = set(DEFAULT_PROJECT)
            self.extra = {k: v for k, v in data.items() if k not in known}

    def set_duration(self, duration: float, source: str = "user") -> None:
        self.duration = max(0.05, round(float(duration), 6))
        self.duration_source = source

    def scene_at(self, time_seconds: float) -> Optional[Scene]:
        for scene in self.scenes:
            if scene.start - 1e-6 <= time_seconds < scene.end - 1e-6:
                return scene
        if self.scenes and time_seconds >= self.scenes[-1].end - 1e-6:
            return self.scenes[-1]
        return None

    def ensure_scenes(self) -> None:
        if not self.scenes:
            self.scenes = default_scenes(self.duration)

    def clone(self) -> "MotionForgeProject":
        other = MotionForgeProject(self.root)
        other.config_path = self.config_path
        other.config_from_disk = self.config_from_disk
        other.apply_dict(copy.deepcopy(self.to_dict()), keep_unknown=True)
        other.scene_validation = list(self.scene_validation)
        other.media = copy.deepcopy(self.media)
        other.duration_source = self.duration_source
        other.scenes_source = self.scenes_source
        other.aspect_key = self.aspect_key
        other.source_width = self.source_width
        other.source_height = self.source_height
        other.composition = self.composition
        other.generation_settings = copy.deepcopy(self.generation_settings)
        return other

    # ------------------------------------------------------------------
    def config_location(self, app_config_dir: Path) -> Path:
        """Where to persist settings: inside the project if it was created there,
        otherwise inside the app data dir (project folders are never modified)."""
        if self.config_from_disk and self.config_path:
            return self.config_path
        return app_config_dir / PROJECT_FILE_NAME

    def save(self, app_config_dir: Path) -> Path:
        target = self.config_location(app_config_dir)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
        self.config_path = target
        self.config_from_disk = True
        log.info("Saved project configuration to %s", target)
        return target

    @property
    def narration_audio_path(self) -> Optional[Path]:
        """The narration audio that is muxed into exports (None when absent)."""
        rel = str((self.media or {}).get("narration_audio") or "")
        if not rel:
            return None
        path = self.root / rel
        return path if path.is_file() else None

    @property
    def source_media_path(self) -> Optional[Path]:
        """The original uploaded video kept inside the project (None when absent)."""
        rel = str((self.media or {}).get("source_video") or "")
        if not rel:
            return None
        path = self.root / rel
        return path if path.is_file() else None

    def __repr__(self) -> str:  # pragma: no cover
        return f"<MotionForgeProject {self.name!r} {self.width}x{self.height}@{self.fps} {self.duration}s>"
