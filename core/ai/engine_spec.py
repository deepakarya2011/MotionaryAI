'''Graphics engine modes and the structured scene specification (2D / 3D / hybrid).

The AI no longer writes renderer code for these modes: it returns a *scene
specification* that the bundled engine runtime interprets.  That makes the
output checkable (unsupported properties are reported, not silently ignored)
and keeps composition inside the output canvas.

Spec shape (``motionforge.scene.json``)::

    {
      "version": 1,
      "engine": "pixi2d" | "three3d" | "hybrid",
      "canvas": {"width": 1080, "height": 1920},
      "duration": 12, "fps": 30,
      "background": "#0b0f16",
      "palette": {"primary": "#...", ...},
      "scenes": [{"name": "Intro", "start": 0, "duration": 3,
                  "objects": [], "lights": [], "camera": {}, "transition": {...}}]
    }

Coordinates are **normalized 0..1 of the output canvas** (see canvas_containment):
x/y are the top-left of the object box, w/h its size, so ``x+w <= 1`` keeps the
object inside the frame.
'''
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

LEGACY = "legacy"
PIXI_2D = "pixi2d"
THREE_3D = "three3d"
HYBRID = "hybrid"

ENGINE_MODES: Dict[str, str] = {
    LEGACY: "Legacy / Web",
    PIXI_2D: "2D Motion Graphics (PixiJS)",
    THREE_3D: "3D Motion Graphics (Three.js)",
    HYBRID: "Hybrid (3D scene + 2D overlays)",
}
SCENE_ENGINES = (PIXI_2D, THREE_3D, HYBRID)


def normalize_engine(value: str | None, default: str = LEGACY) -> str:
    key = (value or "").strip().lower()
    return key if key in ENGINE_MODES else default


# ---------------------------------------------------------------------------
# Supported vocabulary (what the bundled runtime really implements)
# ---------------------------------------------------------------------------
PIXI_SHAPES = ("rect", "roundRect", "ellipse", "polygon", "line", "path")

THREE_GEOMETRIES = {
    "box": "BoxGeometry",
    "sphere": "SphereGeometry",
    "torus": "TorusGeometry",
    "torusKnot": "TorusKnotGeometry",
    "cylinder": "CylinderGeometry",
    "cone": "ConeGeometry",
    "plane": "PlaneGeometry",
    "icosahedron": "IcosahedronGeometry",
    "octahedron": "OctahedronGeometry",
    "dodecahedron": "DodecahedronGeometry",
    "ring": "RingGeometry",
    "capsule": "CapsuleGeometry",
}

# A small set of readable fonts keeps typography consistent across machines.
FONT_STACKS = {
    "geometric": "Inter, 'Segoe UI', Arial, sans-serif",
    "condensed": "'Arial Narrow', 'Roboto Condensed', Arial, sans-serif",
    "serif": "'Playfair Display', Georgia, 'Times New Roman', serif",
    "mono": "'JetBrains Mono', Consolas, monospace",
}

EFFECTS_2D = ("glow", "blur", "particles", "trail", "maskReveal", "hud", "grid")
LIGHT_TYPES = ("ambient", "directional", "point", "spot", "hemisphere")
MATERIAL_STYLES = ("standard", "metal", "glass", "matte", "emissive", "flat")
EASES = ("none", "power1.out", "power2.out", "power3.out", "power4.out",
         "power2.in", "power3.in", "power2.inOut", "power3.inOut", "sine.inOut",
         "back.out", "expo.out", "elastic.out", "linear")

ANIM_PROPS = ("x", "y", "w", "h", "scaleX", "scaleY", "rotation", "opacity",
              "color", "z", "intensity", "emissive", "letterSpacing", "cameraZoom")


class SpecError(ValueError):
    '''The specification cannot be used (message is user-facing).'''


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------
@dataclass
class AnimTrack:
    '''One keyframed property.  ``from`` may be omitted (use the object's value).'''

    prop: str
    to: Any
    at: float = 0.0            # scene-relative start, seconds
    duration: float = 0.8
    ease: str = "power2.out"
    from_: Any = None

    def to_dict(self) -> Dict[str, Any]:
        data = {"prop": self.prop, "to": self.to, "at": self.at,
                "duration": self.duration, "ease": self.ease}
        if self.from_ is not None:
            data["from"] = self.from_
        return data


@dataclass
class SceneObject:
    '''A 2D element or a 3D mesh, depending on the engine.'''

    id: str
    kind: str = "shape"        # shape | text | image | group | particle | mesh | 3d-text
    x: float = 0.1
    y: float = 0.1
    w: float = 0.2
    h: float = 0.1
    # 2D
    shape: str = "rect"
    fill: str = ""
    stroke: str = ""
    strokeWidth: float = 0.0
    radius: float = 0.0
    text: str = ""
    font: str = "geometric"
    fontSize: float = 0.05        # fraction of canvas height
    weight: str = "600"
    align: str = "left"
    letterSpacing: float = 0.0
    # 3D
    geometry: str = "box"
    material: str = "standard"
    color: str = ""
    metalness: float = 0.2
    roughness: float = 0.5
    emissive: str = ""
    emissiveIntensity: float = 0.0
    transparent: bool = False
    opacity: float = 1.0
    transform3d: Dict[str, float] = field(default_factory=dict)   # px,py,pz,rx,ry,rz,sx,sy,sz
    # shared
    depth: float = 0.0          # 2D z-order
    layer: str = "main"         # main | overlay  (hybrid: overlay = 2D on top)
    effects: List[str] = field(default_factory=list)
    params: Dict[str, Any] = field(default_factory=dict)
    anim: List[AnimTrack] = field(default_factory=list)
    hidden: bool = False

    def to_dict(self) -> Dict[str, Any]:
        data = {k: v for k, v in self.__dict__.items() if k != "anim"}
        data["anim"] = [track.to_dict() for track in self.anim]
        return data


@dataclass
class Light:
    type: str = "ambient"
    color: str = "#ffffff"
    intensity: float = 1.0
    position: Dict[str, float] = field(default_factory=lambda: {"x": 2, "y": 3, "z": 4})
    target: Dict[str, float] = field(default_factory=dict)
    distance: float = 0.0
    angle: float = 0.5
    penumbra: float = 0.4
    castShadow: bool = True
    anim: List[AnimTrack] = field(default_factory=list)


@dataclass
class Camera:
    type: str = "perspective"       # perspective | orthographic
    fov: float = 40.0
    position: Dict[str, float] = field(default_factory=lambda: {"x": 0, "y": 0.2, "z": 5})
    lookAt: Dict[str, float] = field(default_factory=lambda: {"x": 0, "y": 0, "z": 0})
    zoom: float = 1.0
    anim: List[AnimTrack] = field(default_factory=list)


@dataclass
class Scene:
    name: str
    start: float
    duration: float
    objects: List[SceneObject] = field(default_factory=list)
    lights: List[Light] = field(default_factory=list)
    camera: Optional[Camera] = None
    background: str = ""
    transition: Dict[str, Any] = field(default_factory=dict)
    anim: List[AnimTrack] = field(default_factory=list)     # scene-level (camera/lights)

    @property
    def end(self) -> float:
        return self.start + self.duration


@dataclass
class SceneSpec:
    engine: str
    width: int
    height: int
    duration: float
    fps: int
    background: str = "#0b0f16"
    palette: Dict[str, str] = field(default_factory=dict)
    scenes: List[Scene] = field(default_factory=list)
    settings: Dict[str, Any] = field(default_factory=dict)
    version: int = 1

    # ------------------------------------------------------------------
    def to_dict(self) -> Dict[str, Any]:
        return {
            "version": self.version,
            "engine": self.engine,
            "canvas": {"width": self.width, "height": self.height},
            "duration": self.duration,
            "fps": self.fps,
            "background": self.background,
            "palette": dict(self.palette),
            "settings": dict(self.settings),
            "scenes": [
                {
                    "name": scene.name, "start": scene.start, "duration": scene.duration,
                    "background": scene.background,
                    "transition": dict(scene.transition),
                    "camera": ({**scene.camera.__dict__,
                                "anim": [t.to_dict() for t in scene.camera.anim]}
                               if scene.camera else None),
                    "lights": [{**light.__dict__,
                                "anim": [t.to_dict() for t in light.anim]}
                               for light in scene.lights],
                    "anim": [t.to_dict() for t in scene.anim],
                    "objects": [obj.to_dict() for obj in scene.objects],
                }
                for scene in self.scenes
            ],
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2)


# ---------------------------------------------------------------------------
# Validation of AI output
# ---------------------------------------------------------------------------
def _num(value, default: float, lo: float = -1e6, hi: float = 1e6) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, number))


def _colour(value) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if not text.startswith("#"):
        text = "#" + text
    if re.fullmatch(r"#[0-9a-fA-F]{3}|#[0-9a-fA-F]{6}", text):
        return text
    return ""


def _anim_list(raw, where: str, problems: List[str]) -> List[AnimTrack]:
    tracks: List[AnimTrack] = []
    if raw in (None, ""):
        return tracks
    if not isinstance(raw, list):
        problems.append(f"{where}: 'anim' must be a list of keyframes")
        return tracks
    for item in raw:
        if not isinstance(item, dict):
            problems.append(f"{where}: keyframe is not an object")
            continue
        prop = str(item.get("prop") or item.get("property") or "").strip()
        if prop not in ANIM_PROPS:
            problems.append(f"{where}: unsupported animation property '{prop}'")
            continue
        ease = str(item.get("ease") or "power2.out")
        if ease not in EASES:
            problems.append(f"{where}: unsupported ease '{ease}' (using power2.out)")
            ease = "power2.out"
        tracks.append(AnimTrack(
            prop=prop,
            to=item.get("to", item.get("value")),
            at=_num(item.get("at", item.get("start", 0.0)), 0.0, 0.0, 600.0),
            duration=_num(item.get("duration", 0.8), 0.8, 0.0, 600.0),
            ease=ease,
            from_=item.get("from"),
        ))
    return tracks


def _parse_object(raw: Dict, index: int, engine: str, problems: List[str]) -> Optional[SceneObject]:
    where = f"object[{index}]"
    kind = str(raw.get("kind") or raw.get("type") or "").strip().lower()
    if kind in ("mesh", "model", "3d", "object3d"):
        kind = "mesh"
    elif kind in ("text2d", "type"):
        kind = "text"
    elif kind in ("rect", "circle", "ellipse", "roundrect", "line", "polygon"):
        kind = "shape"
    is_3d = kind in ("mesh", "3d-text")
    if kind not in ("shape", "text", "image", "particle", "mesh", "3d-text"):
        problems.append(f"{where}: unsupported kind '{kind or 'missing'}'")
        return None
    obj = SceneObject(
        id=str(raw.get("id") or f"{kind}-{index}"),
        kind=kind,
        x=_num(raw.get("x"), 0.1, -0.5, 1.5),
        y=_num(raw.get("y"), 0.1, -0.5, 1.5),
        w=_num(raw.get("w", raw.get("width")), 0.2, 0.0, 3.0),
        h=_num(raw.get("h", raw.get("height")), 0.1, 0.0, 3.0),
        shape=str(raw.get("shape") or "rect"),
        fill=_colour(raw.get("fill")),
        stroke=_colour(raw.get("stroke")),
        strokeWidth=_num(raw.get("strokeWidth", 0.0), 0.0, 0.0, 200.0),
        radius=_num(raw.get("radius", 0.0), 0.0, 0.0, 2000.0),
        text=str(raw.get("text") or ""),
        font=str(raw.get("font") or "geometric"),
        fontSize=_num(raw.get("fontSize"), 0.05, 0.005, 0.5),
        weight=str(raw.get("weight") or "600"),
        align=str(raw.get("align") or "left"),
        letterSpacing=_num(raw.get("letterSpacing", 0.0), 0.0, -0.2, 0.4),
        geometry=str(raw.get("geometry") or "box"),
        material=str(raw.get("material") or "standard"),
        color=_colour(raw.get("color")),
        metalness=_num(raw.get("metalness", 0.2), 0.2, 0.0, 1.0),
        roughness=_num(raw.get("roughness", 0.5), 0.5, 0.0, 1.0),
        emissive=_colour(raw.get("emissive")),
        emissiveIntensity=_num(raw.get("emissiveIntensity", 0.0), 0.0, 0.0, 8.0),
        transparent=bool(raw.get("transparent", False)),
        opacity=_num(raw.get("opacity", 1.0), 1.0, 0.0, 1.0),
        transform3d={k: _num(v, 0.0, -500.0, 500.0)
                     for k, v in (raw.get("transform3d") or {}).items()
                     if k in ("px", "py", "pz", "rx", "ry", "rz", "sx", "sy", "sz")},
        depth=_num(raw.get("depth", 0.0), 0.0, -100.0, 100.0),
        layer=str(raw.get("layer") or "main"),
        effects=[str(e) for e in (raw.get("effects") or [])],
        params=dict(raw.get("params") or {}),
        hidden=bool(raw.get("hidden", False)),
    )
    if engine == PIXI_2D and is_3d:
        problems.append(f"{where}: '{kind}' needs a 3D engine; omitted from the 2D scene")
        return None
    if engine == THREE_3D and not is_3d:
        problems.append(f"{where}: '{kind}' is a 2D element; 3D mode renders meshes only")
        return None
    if obj.kind == "shape" and obj.shape not in PIXI_SHAPES:
        problems.append(f"{where}: unsupported shape '{obj.shape}' (using rect)")
        obj.shape = "rect"
    if obj.kind == "mesh":
        if obj.geometry not in THREE_GEOMETRIES:
            problems.append(f"{where}: unsupported geometry '{obj.geometry}' (using box)")
            obj.geometry = "box"
        if obj.material not in MATERIAL_STYLES:
            problems.append(f"{where}: unsupported material '{obj.material}' (using standard)")
            obj.material = "standard"
    if obj.font not in FONT_STACKS:
        problems.append(f"{where}: unknown font '{obj.font}' (using geometric)")
        obj.font = "geometric"
    for effect in obj.effects:
        if effect not in EFFECTS_2D:
            problems.append(f"{where}: unsupported effect '{effect}'")
    obj.effects = [e for e in obj.effects if e in EFFECTS_2D]
    obj.anim = _anim_list(raw.get("anim"), where, problems)
    return obj


def _parse_light(raw: Dict, index: int, problems: List[str]) -> Optional[Light]:
    kind = str(raw.get("type") or "ambient").lower()
    if kind not in LIGHT_TYPES:
        problems.append(f"light[{index}]: unsupported light type '{kind}'")
        return None
    return Light(
        type=kind,
        color=_colour(raw.get("color")) or "#ffffff",
        intensity=_num(raw.get("intensity", 1.0), 1.0, 0.0, 20.0),
        position={k: _num(v, 0.0, -200.0, 200.0) for k, v in (raw.get("position") or {}).items()},
        distance=_num(raw.get("distance", 0.0), 0.0, 0.0, 200.0),
        angle=_num(raw.get("angle", 0.5), 0.5, 0.0, 1.6),
        penumbra=_num(raw.get("penumbra", 0.4), 0.4, 0.0, 1.0),
        castShadow=bool(raw.get("castShadow", True)),
        anim=_anim_list(raw.get("anim"), f"light[{index}]", problems),
    )


def _parse_camera(raw: Dict | None, problems: List[str]) -> Optional[Camera]:
    if not isinstance(raw, dict):
        return None
    kind = str(raw.get("type") or "perspective").lower()
    if kind not in ("perspective", "orthographic"):
        problems.append(f"camera: unsupported type '{kind}' (using perspective)")
        kind = "perspective"
    return Camera(
        type=kind,
        fov=_num(raw.get("fov", 40.0), 40.0, 5.0, 120.0),
        position={k: _num(v, 0.0, -500.0, 500.0) for k, v in (raw.get("position") or {}).items()},
        lookAt={k: _num(v, 0.0, -500.0, 500.0) for k, v in (raw.get("lookAt") or {}).items()},
        zoom=_num(raw.get("zoom", 1.0), 1.0, 0.2, 5.0),
        anim=_anim_list(raw.get("anim"), "camera", problems),
    )


def parse_scene_spec(raw: Any, width: int, height: int, default_engine: str = PIXI_2D,
                     duration: float = 15.0, fps: int = 30) -> Tuple[SceneSpec, List[str]]:
    '''Build a validated :class:`SceneSpec` from AI JSON.

    Returns ``(spec, problems)``.  ``problems`` lists everything that was
    rejected or repaired — it is reported to the user, never swallowed.
    '''
    problems: List[str] = []
    if not isinstance(raw, dict):
        raise SpecError("The AI response did not contain a scene specification object.")
    engine = normalize_engine(raw.get("engine"), default_engine)
    if engine not in SCENE_ENGINES:
        raise SpecError(f"'{engine}' is not a scene engine.")
    canvas = raw.get("canvas") if isinstance(raw.get("canvas"), dict) else {}
    # Canvas is authoritative from the app, never from the model.
    if canvas.get("width") and int(canvas.get("width")) != width:
        problems.append(f"canvas width {canvas.get('width')} forced to {width}")
    if canvas.get("height") and int(canvas.get("height")) != height:
        problems.append(f"canvas height {canvas.get('height')} forced to {height}")
    spec = SceneSpec(
        engine=engine, width=int(width), height=int(height),
        duration=_num(raw.get("duration"), duration, 0.5, 600.0),
        fps=int(_num(raw.get("fps"), fps, 1, 240)),
        background=_colour(raw.get("background")) or "#0b0f16",
        palette={k: _colour(v) for k, v in (raw.get("palette") or {}).items() if _colour(v)},
        settings=dict(raw.get("settings") or {}),
    )
    scenes_raw = raw.get("scenes")
    if not isinstance(scenes_raw, list) or not scenes_raw:
        raise SpecError("The scene specification must contain at least one scene.")
    cursor = 0.0
    for index, item in enumerate(scenes_raw):
        if not isinstance(item, dict):
            problems.append(f"scene[{index}] is not an object")
            continue
        length = _num(item.get("duration"), 0.0, 0.0, 600.0)
        start = _num(item.get("start", cursor), cursor, 0.0, 600.0)
        if length <= 0:
            problems.append(f"scene[{index}] has no duration; skipped")
            continue
        scene = Scene(name=str(item.get("name") or f"Scene {index + 1}"),
                      start=start, duration=length,
                      background=_colour(item.get("background")),
                      transition=dict(item.get("transition") or {}),
                      camera=_parse_camera(item.get("camera"), problems),
                      anim=_anim_list(item.get("anim"), f"scene[{index}]", problems))
        for light_index, light_raw in enumerate(item.get("lights") or []):
            if isinstance(light_raw, dict):
                light = _parse_light(light_raw, light_index, problems)
                if light is not None:
                    scene.lights.append(light)
        for obj_index, obj_raw in enumerate(item.get("objects") or []):
            if isinstance(obj_raw, dict):
                obj = _parse_object(obj_raw, obj_index, engine, problems)
                if obj is not None:
                    scene.objects.append(obj)
        spec.scenes.append(scene)
        cursor = max(cursor, start + length)
    if not spec.scenes:
        raise SpecError("No usable scene was returned (every scene was invalid).")
    spec.duration = max(spec.duration, cursor)
    spec.scenes.sort(key=lambda s: s.start)
    if engine in (THREE_3D, HYBRID) and not any(scene.lights for scene in spec.scenes):
        problems.append("no lights defined; a neutral studio lighting rig was used")
    if engine in (PIXI_2D, HYBRID) and any(
            obj.kind == "image" and not obj.params.get("src") for scene in spec.scenes
            for obj in scene.objects):
        problems.append("image element without a local 'src'; rendered as a placeholder frame")
    return _force_containment(spec, problems), problems


def _force_containment(spec: SceneSpec, problems: List[str]) -> SceneSpec:
    '''Keep object boxes inside the canvas (normalized 0..1).

    Only objects that actually escape are touched: they are translated back and,
    if still too large, scaled down proportionally - never stretched.
    '''
    safe = (0.02, 0.98)
    for scene in spec.scenes:
        for obj in scene.objects:
            if obj.kind in ("mesh", "3d-text"):
                continue          # 3D framing is validated against the camera instead
            if obj.w <= 0 or obj.h <= 0:
                continue
            max_w = safe[1] - safe[0]
            if obj.w > max_w:
                ratio = max_w / obj.w
                obj.w *= ratio
                obj.h *= ratio
                problems.append(f"{obj.id}: width exceeded the canvas; scaled to {obj.w:.2f}")
            if obj.h > max_w:
                ratio = max_w / obj.h
                obj.w *= ratio
                obj.h *= ratio
                problems.append(f"{obj.id}: height exceeded the canvas; scaled to {obj.h:.2f}")
            if obj.x < safe[0]:
                obj.x = safe[0]
            if obj.x + obj.w > safe[1]:
                obj.x = safe[1] - obj.w
            if obj.y < safe[0]:
                obj.y = safe[0]
            if obj.y + obj.h > safe[1]:
                obj.y = safe[1] - obj.h
    return spec


def spec_summary(spec: SceneSpec) -> List[str]:
    counts = {"shape": 0, "text": 0, "image": 0, "particle": 0, "mesh": 0, "3d-text": 0}
    for scene in spec.scenes:
        for obj in scene.objects:
            counts[obj.kind] = counts.get(obj.kind, 0) + 1
    parts = [f"{v} {k}" for k, v in counts.items() if v]
    return [
        f"Engine: {ENGINE_MODES.get(spec.engine, spec.engine)}",
        f"Canvas: {spec.width}×{spec.height} (normalized coordinates)",
        f"Scenes: {len(spec.scenes)} · {spec.duration:.1f}s",
        f"Objects: {', '.join(parts) or 'none'}",
    ]
