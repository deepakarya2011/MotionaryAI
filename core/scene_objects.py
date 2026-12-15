"""Editable Scene Objects: the structured scene document and its validation.

An *Editable Scene Objects* motion graphic is never a flattened image, a single
rasterised canvas or a pre-rendered video.  It is a **scene document** made of
separate, individually editable objects that the bundled runtime
(``core/js/mf_scene_doc.js``) renders, the editor edits and the exporter
renders again - preview and export therefore share one scene source.

Document shape (``scene_objects.json`` inside the project folder)::

    {
      "version": 1,
      "kind": "editable_scene_objects",
      "renderer": "pixi2d",
      "canvas": {"width": 1920, "height": 1080},
      "duration": 12, "fps": 30,
      "background": {"id": "bg", "type": "background", "name": "Background",
                     "kind": "gradient",
                     "from": "#0b1020", "to": "#1b2a4a", "angle": 135},
      "palette": {"primary": "#..."},
      "scenes": [
        {"id": "s1", "name": "Intro", "start": 0, "duration": 4,
         "objects": [
           {"id": "title", "type": "text", "name": "Title",
            "text": "Hello", "font": "geometric", "fontSize": 0.08,
            "weight": "700", "color": "#ffffff", "align": "center",
            "x": 0.1, "y": 0.2, "w": 0.8, "h": 0.2,
            "rotation": 0, "scale": 1, "opacity": 1,
            "start": 0, "end": 4, "visible": true, "layer": 1,
            "animation": [{"property": "opacity", "from": 0, "to": 1,
                           "start": 0, "duration": 0.6, "ease": "power2.out"}]}
         ]}
      ]
    }

Coordinates are normalized 0..1 of the output canvas: ``x``/``y`` are the
top-left of the object box and ``w``/``h`` its size.  Animations live on the
object they belong to; a heading's fade-in is a property track of the heading,
never baked into a video.

This module is pure Python (no Qt, no browser) so it can be used by the
generation pipeline, the editor, the tests and the CLI alike.
"""
from __future__ import annotations

import copy
import json
import re
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

SCENE_DOC_FILE_NAME = "scene_objects.json"
SCENE_DOC_KIND = "editable_scene_objects"
SCENE_DOC_VERSION = 1

# ---------------------------------------------------------------------------
# Supported vocabulary (what core/js/mf_scene_doc.js really renders)
# ---------------------------------------------------------------------------
TEXT = "text"
SHAPE = "shape"
BACKGROUND = "background"
GRAPHIC = "graphic"
GROUP = "group"
OBJECT_TYPES = (TEXT, SHAPE, BACKGROUND, GRAPHIC, GROUP)
EDITABLE_TYPES = (TEXT, SHAPE, GRAPHIC)

#: Every generative type the AI may return (background is created once by the app).
GENERATED_TYPES = EDITABLE_TYPES + (GROUP,)

SHAPE_KINDS = (
    "rectangle", "roundRect", "circle", "ellipse", "line", "polygon", "triangle",
    "star", "arrow", "ring", "arc",
)
GRAPHIC_KINDS = (
    "icon", "vector", "decorative", "callout", "arrow", "accent", "badge",
    "arrowRight", "arrowLeft", "arrowUp", "arrowDown", "chevron", "play",
    "check", "cross", "plus", "minus", "sparkle", "star", "burst", "circle",
    "square", "hexagon", "ring", "dot", "line", "zigzag", "wave", "frame", "grid",
)
BACKGROUND_KINDS = ("solid", "gradient", "image")
#: Visual effects the bundled runtime implements (opt-in per object).
EFFECTS = ("glow", "blur")
FONT_FAMILIES = ("geometric", "condensed", "serif", "mono")
TEXT_WEIGHTS = ("300", "400", "500", "600", "700", "800", "900")
TEXT_ALIGNS = ("left", "center", "right")

#: Animation properties, per object type, exactly as the runtime animates them.
ANIM_PROPERTIES: Dict[str, Tuple[str, ...]] = {
    TEXT: ("opacity", "x", "y", "scale", "rotation", "color"),
    SHAPE: ("opacity", "x", "y", "scale", "rotation", "color", "w", "h"),
    GRAPHIC: ("opacity", "x", "y", "scale", "rotation", "color", "w", "h"),
    BACKGROUND: ("opacity", "from", "to", "angle"),
    GROUP: ("opacity", "x", "y", "scale", "rotation"),
}
ALL_ANIM_PROPERTIES = tuple(sorted({p for props in ANIM_PROPERTIES.values() for p in props}))

EASES = (
    "none", "linear", "power1.out", "power2.out", "power3.out", "power4.out",
    "power1.in", "power2.in", "power3.in", "power1.inOut", "power2.inOut",
    "power3.inOut", "sine.in", "sine.out", "sine.inOut", "expo.out", "expo.in",
    "back.out", "back.inOut", "elastic.out", "circ.out",
)

MAX_OBJECTS = 400
MAX_SCENES = 40
MAX_TEXT = 4000


class SceneDocError(ValueError):
    """The AI output cannot be used as an editable scene object document."""


# ---------------------------------------------------------------------------
# Colour / number helpers
# ---------------------------------------------------------------------------
def normalize_colour(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if not text.startswith("#"):
        text = "#" + text
    if re.fullmatch(r"#[0-9a-fA-F]{3}", text):
        return "#" + "".join(c * 2 for c in text[1:]).lower()
    if re.fullmatch(r"#[0-9a-fA-F]{6}", text):
        return text.lower()
    return ""


def _num(value: Any, default: float, lo: float = -1e9, hi: float = 1e9) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if number != number:  # NaN
        return default
    return max(lo, min(hi, number))


def _flag(value: Any, default: bool = True) -> bool:
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() not in ("false", "0", "no", "off", "hidden")
    return bool(value)


def _uid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def _unique_id(raw: Any, used: set, prefix: str, scene_start: float = 0.0) -> str:
    """A global object id; an id already used by another scene gets its scene.

    Ids are addressed across scenes (Control Panel selection, editor hit tests),
    so a later window that reuses a generic id such as ``headline`` is prefixed
    with its own scene marker (``t4_headline``) instead of a generic suffix.
    """
    text = re.sub(r"[^A-Za-z0-9_.:-]+", "-", str(raw or "")).strip("-").lower()
    base = text or _uid(prefix)
    if base not in used:
        candidate = base
    else:
        marker = re.sub(r"[^A-Za-z0-9]+", "", f"t{scene_start:g}") or "s"
        candidate = f"{marker}_{base}"
    index = 2
    while candidate in used:
        candidate = f"{base}-{index}"
        index += 1
    used.add(candidate)
    return candidate


# ---------------------------------------------------------------------------
# Animation tracks
# ---------------------------------------------------------------------------
def make_animation(prop: str, to: Any, at: float = 0.0, duration: float = 0.8,
                   ease: str = "power2.out", from_: Any = None,
                   object_type: str = TEXT) -> Dict[str, Any]:
    """One keyframed property of one object (``at`` is scene-relative seconds)."""
    props = ANIM_PROPERTIES.get(object_type, ALL_ANIM_PROPERTIES)
    track: Dict[str, Any] = {
        "property": prop if prop in props else props[0],
        "to": to,
        "start": round(max(0.0, float(at)), 4),
        "duration": round(max(0.001, float(duration)), 4),
        "ease": ease if ease in EASES else "power2.out",
    }
    if from_ is not None:
        track["from"] = from_
    return track


def _parse_animation(raw: Any, where: str, object_type: str,
                     problems: List[str]) -> List[Dict[str, Any]]:
    if raw in (None, "", []):
        return []
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list):
        problems.append(f"{where}: 'animation' must be a list of property tracks")
        return []
    allowed = ANIM_PROPERTIES.get(object_type, ALL_ANIM_PROPERTIES)
    tracks: List[Dict[str, Any]] = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            problems.append(f"{where}: animation[{index}] is not an object")
            continue
        prop = str(item.get("property") or item.get("prop") or "").strip()
        if prop not in allowed:
            problems.append(f"{where}: animation[{index}] property '{prop or 'missing'}' "
                            f"is not supported for a {object_type} object")
            continue
        ease = str(item.get("ease") or "power2.out").strip()
        if ease not in EASES:
            problems.append(f"{where}: animation[{index}] unknown ease '{ease}' (power2.out used)")
            ease = "power2.out"
        track: Dict[str, Any] = {
            "property": prop,
            "to": item.get("to", item.get("value")),
            "start": round(_num(item.get("start", item.get("at", 0.0)), 0.0, 0.0, 3600.0), 4),
            "duration": round(_num(item.get("duration", 0.8), 0.8, 0.001, 3600.0), 4),
            "ease": ease,
        }
        if prop in ("color", "from", "to"):
            colour = normalize_colour(track["to"])
            if not colour:
                if prop == "color":
                    problems.append(f"{where}: animation[{index}] colour '{track['to']}' is invalid")
                    continue
            else:
                track["to"] = colour
        elif prop in ("opacity",):
            track["to"] = _num(track["to"], 1.0, 0.0, 1.0)
        else:
            track["to"] = _num(track["to"], 0.0)
        if item.get("from") is not None:
            source = item.get("from")
            if prop in ("color", "from", "to"):
                track["from"] = normalize_colour(source) or source
            elif prop == "opacity":
                track["from"] = _num(source, 1.0, 0.0, 1.0)
            else:
                track["from"] = _num(source, 0.0)
        tracks.append(track)
    return tracks


# ---------------------------------------------------------------------------
# Objects
# ---------------------------------------------------------------------------
COMMON_DEFAULTS: Dict[str, Any] = {
    "x": 0.1, "y": 0.1, "w": 0.2, "h": 0.1,
    "rotation": 0.0, "scale": 1.0, "opacity": 1.0,
}


def _common(raw: Dict, obj: Dict[str, Any], problems: List[str]) -> None:
    obj["x"] = round(_num(raw.get("x"), obj["x"], -1.0, 2.0), 5)
    obj["y"] = round(_num(raw.get("y"), obj["y"], -1.0, 2.0), 5)
    obj["w"] = round(_num(raw.get("w", raw.get("width")), obj["w"], 0.0, 3.0), 5)
    obj["h"] = round(_num(raw.get("h", raw.get("height")), obj["h"], 0.0, 3.0), 5)
    obj["rotation"] = round(_num(raw.get("rotation"), 0.0, -3600.0, 3600.0), 3)
    obj["scale"] = round(_num(raw.get("scale"), 1.0, 0.0, 100.0), 4)
    obj["opacity"] = round(_num(raw.get("opacity"), 1.0, 0.0, 1.0), 4)


def _common_extra(raw: Dict, obj: Dict[str, Any], scene_start: float,
                  scene_duration: float, problems: List[str], where: str) -> None:
    local_start = _num(raw.get("start", 0.0), 0.0, 0.0, 3600.0)
    local_end = raw.get("end")
    if local_end is None:
        local_end = scene_duration
    local_end = _num(local_end, scene_duration, 0.0, 3600.0)
    if local_end <= local_start:
        problems.append(f"{where}: ends before it starts (full scene used)")
        local_start, local_end = 0.0, scene_duration
    obj["start"] = round(local_start, 4)
    obj["end"] = round(local_end, 4)
    obj["scene_start"] = round(scene_start, 4)
    visible = bool(_flag(raw.get("visible"), True))
    if _flag(raw.get("hidden"), False):
        visible = False
    obj["visible"] = visible
    layer = raw.get("layer", raw.get("z", raw.get("depth", None)))
    obj["layer"] = int(_num(layer, 0, -1000, 1000))
    obj["locked"] = _flag(raw.get("locked"), False)


def _parse_text(raw: Dict, obj: Dict[str, Any], problems: List[str], where: str) -> None:
    text = raw.get("text", raw.get("content", ""))
    if isinstance(text, (int, float)):
        text = str(text)
    if not isinstance(text, str):
        text = ""
    obj["text"] = text[:MAX_TEXT]
    font = str(raw.get("font") or raw.get("fontFamily") or "geometric").strip()
    if font not in FONT_FAMILIES:
        problems.append(f"{where}: unknown font family '{font}' (geometric used)")
        font = "geometric"
    obj["font"] = font
    obj["fontSize"] = round(_num(raw.get("fontSize", raw.get("size")), 0.05, 0.005, 0.6), 5)
    weight = str(raw.get("weight", raw.get("fontWeight", "600"))) or "600"
    weight = weight.strip()
    if weight not in TEXT_WEIGHTS:
        problems.append(f"{where}: font weight '{weight}' is not supported (600 used)")
        weight = "600"
    obj["weight"] = weight
    align = str(raw.get("align", raw.get("textAlign", "left")) or "left").strip().lower()
    if align not in TEXT_ALIGNS:
        problems.append(f"{where}: text alignment '{align}' is not supported (left used)")
        align = "left"
    obj["align"] = align
    obj["color"] = normalize_colour(raw.get("color", raw.get("fill"))) or "#ffffff"
    obj["letterSpacing"] = round(_num(raw.get("letterSpacing"), 0.0, -0.3, 0.6), 4)
    obj["lineHeight"] = round(_num(raw.get("lineHeight"), 1.2, 0.6, 3.0), 3)


def _parse_shape(raw: Dict, obj: Dict[str, Any], problems: List[str], where: str) -> None:
    kind = str(raw.get("shape") or raw.get("shapeKind") or "").strip()
    if not kind:
        kind = {"circle": "circle"}.get(str(raw.get("type") or ""), "rectangle")
    if kind not in SHAPE_KINDS:
        problems.append(f"{where}: unsupported shape '{kind}' (rectangle used)")
        kind = "rectangle"
    obj["shape"] = kind
    obj["fill"] = normalize_colour(raw.get("fill")) or ""
    obj["stroke"] = normalize_colour(raw.get("stroke")) or ""
    obj["strokeWidth"] = round(_num(raw.get("strokeWidth"), 0.0, 0.0, 400.0), 3)
    obj["radius"] = round(_num(raw.get("radius"), 0.0, 0.0, 4000.0), 3)
    obj["points"] = round(int(_num(raw.get("points"), 5 if kind == "star" else 6, 3, 64)), 0)
    obj["effects"] = _parse_effects(raw, problems, where)
    if kind in ("line", "arrow") and not obj["stroke"]:
        obj["stroke"] = obj["fill"] or "#ffffff"
        if not obj["strokeWidth"]:
            obj["strokeWidth"] = 6.0
    if kind == "ring" and not obj["stroke"]:
        obj["stroke"] = obj["fill"] or "#ffffff"
    if not obj["fill"] and not obj["stroke"]:
        problems.append(f"{where}: shape has neither fill nor stroke (invisible)")


def _parse_graphic(raw: Dict, obj: Dict[str, Any], problems: List[str], where: str) -> None:
    kind = str(raw.get("graphic") or raw.get("shape") or raw.get("shapeKind") or "icon").strip()
    if kind not in GRAPHIC_KINDS:
        problems.append(f"{where}: unsupported graphic '{kind}' (icon used)")
        kind = "icon"
    obj["graphic"] = kind
    obj["fill"] = normalize_colour(raw.get("fill", raw.get("color"))) or ""
    obj["stroke"] = normalize_colour(raw.get("stroke")) or ""
    obj["strokeWidth"] = round(_num(raw.get("strokeWidth"), 0.0, 0.0, 400.0), 3)
    obj["radius"] = round(_num(raw.get("radius"), 0.0, 0.0, 4000.0), 3)
    obj["points"] = round(int(_num(raw.get("points"), 5 if kind == "star" else 6, 3, 64)), 0)
    if not obj["fill"]:
        obj["fill"] = obj["stroke"] or "#ffffff"
    if not obj["stroke"] and obj["strokeWidth"] > 0:
        obj["stroke"] = obj["fill"]
    obj["effects"] = _parse_effects(raw, problems, where)


def _parse_effects(raw: Dict, problems: List[str], where: str) -> List[str]:
    effects = raw.get("effects")
    if effects in (None, "", []):
        return []
    if isinstance(effects, str):
        effects = [effects]
    if not isinstance(effects, list):
        problems.append(f"{where}: 'effects' must be a list")
        return []
    kept: List[str] = []
    for effect in effects:
        name = str(effect).strip().lower()
        if name not in EFFECTS:
            problems.append(f"{where}: unsupported effect '{name}'")
            continue
        kept.append(name)
    return kept


def _parse_background(raw: Dict, obj: Dict[str, Any], problems: List[str],
                      where: str) -> None:
    kind = str(raw.get("backgroundKind") or raw.get("kind") or raw.get("gradient")
               or "").strip().lower()
    if kind in ("solid", "colour", "color", ""):
        kind = "solid" if kind or raw.get("color") or raw.get("fill") else "gradient"
    if kind not in BACKGROUND_KINDS:
        problems.append(f"{where}: unsupported background '{kind}' (gradient used)")
        kind = "gradient"
    obj["backgroundKind"] = kind
    obj["transparent"] = bool(_flag(raw.get("transparent"), False))
    obj["color"] = normalize_colour(raw.get("color", raw.get("fill"))) or ""
    obj["from"] = normalize_colour(raw.get("from")) or ""
    obj["to"] = normalize_colour(raw.get("to")) or ""
    obj["angle"] = round(_num(raw.get("angle"), 135.0, -360.0, 360.0), 2)
    if kind == "solid":
        obj["color"] = obj["color"] or obj["from"] or "#0b0f16"
    elif kind == "gradient":
        obj["from"] = obj["from"] or obj["color"] or "#0b0f16"
        obj["to"] = obj["to"] or obj["color"] or obj["from"]
    else:
        obj["src"] = str(raw.get("src") or "").strip()
        if not obj["src"]:
            problems.append(f"{where}: image background without 'src'; rendered as a gradient")


def _parse_object(raw: Dict, scene_start: float, scene_duration: float,
                  used_ids: set, problems: List[str], index: int,
                  allow_background: bool) -> Optional[Dict[str, Any]]:
    where = f"object[{index}]"
    if not isinstance(raw, dict):
        problems.append(f"{where}: is not an object")
        return None
    kind = str(raw.get("type") or raw.get("kind") or "").strip().lower()
    aliases = {
        "rect": SHAPE, "rectangle": SHAPE, "circle": SHAPE, "ellipse": SHAPE,
        "line": SHAPE, "polygon": SHAPE, "shape": SHAPE, "triangle": SHAPE,
        "star": SHAPE, "arrow": SHAPE, "ring": SHAPE, "arc": SHAPE,
        "type": TEXT, "label": TEXT, "heading": TEXT, "text2d": TEXT,
        "icon": GRAPHIC, "vector": GRAPHIC, "decorative": GRAPHIC,
        "callout": GRAPHIC, "accent": GRAPHIC, "badge": GRAPHIC, "graphic": GRAPHIC,
        "background": BACKGROUND, "bg": BACKGROUND, "group": GROUP,
    }
    kind = aliases.get(kind, kind)
    if kind == BACKGROUND and not allow_background:
        problems.append(f"{where}: a second background is not allowed; attached to the scene")
        return None
    if kind not in OBJECT_TYPES:
        problems.append(f"{where}: unsupported object type '{kind or 'missing'}' "
                        f"(supported: text, shape, graphic, group, background)")
        return None
    obj: Dict[str, Any] = {
        "id": _unique_id(raw.get("id"), used_ids, kind,
                          scene_start=scene_start),
        "type": kind,
        "name": str(raw.get("name") or "").strip() or kind.title(),
    }
    obj.update(COMMON_DEFAULTS)
    # A shape/graphic returned as {"type": "circle"} keeps its shape kind.
    if kind == SHAPE and not raw.get("shape"):
        raw = dict(raw)
        raw["shape"] = str(raw.get("type") or raw.get("kind") or "rectangle").lower()
    if kind == GRAPHIC and not raw.get("graphic"):
        raw = dict(raw)
        raw["graphic"] = str(raw.get("type") or raw.get("kind") or "icon").lower()
    _common(raw, obj, problems)
    _common_extra(raw, obj, scene_start, scene_duration, problems, where)
    if kind == TEXT:
        _parse_text(raw, obj, problems, where)
    elif kind == SHAPE:
        _parse_shape(raw, obj, problems, where)
    elif kind == GRAPHIC:
        _parse_graphic(raw, obj, problems, where)
    elif kind == BACKGROUND:
        _parse_background(raw, obj, problems, where)
        obj["x"], obj["y"], obj["w"], obj["h"] = 0.0, 0.0, 1.0, 1.0
    elif kind == GROUP:
        children = []
        child_ids: set = set()
        for child_index, child in enumerate(raw.get("children") or []):
            parsed = _parse_object(child, scene_start, scene_duration, child_ids,
                                   problems, child_index, allow_background=False)
            if parsed is not None:
                children.append(parsed)
        if not children:
            problems.append(f"{where}: empty group (skipped)")
            return None
        obj["children"] = children
    obj["animation"] = _parse_animation(raw.get("animation", raw.get("anim")), where,
                                        kind, problems)
    # Auto Motion Graphics: the caption flag and the spoken language belong to the
    # object, so they survive a save/reopen (the runtime ignores them).
    for key in ("caption", "language", "emphasized"):
        value = raw.get(key)
        if value not in (None, "", []):
            obj[key] = copy.deepcopy(value)
    return obj


# ---------------------------------------------------------------------------
# Scene documents
# ---------------------------------------------------------------------------
def _blank_background(problems: List[str]) -> Dict[str, Any]:
    return {
        "id": "background", "type": BACKGROUND, "name": "Background",
        "backgroundKind": "gradient", "color": "", "from": "#0b1020", "to": "#1b2a4a",
        "angle": 135.0, "src": "",
        "x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0,
        "rotation": 0.0, "scale": 1.0, "opacity": 1.0,
        "start": 0.0, "end": 1.0, "scene_start": 0.0, "visible": True,
        "layer": -1000, "locked": False, "animation": [],
    }


def parse_scene_document(raw: Any, width: int, height: int, duration: float,
                         fps: int) -> Tuple[Dict[str, Any], List[Dict[str, Any]], List[str]]:
    """Validate AI JSON into ``(document, scenes, problems)``.

    Raises :class:`SceneDocError` when the output cannot be an editable scene at
    all (no scenes, no editable objects).  ``problems`` lists everything that was
    repaired or rejected and is reported to the user, never swallowed.
    """
    problems: List[str] = []
    if not isinstance(raw, dict):
        raise SceneDocError("The AI response did not contain a scene document object.")
    # Accept a document nested under "scene"/"document"/"motion_graphic".
    data = raw
    for key in ("scene", "document", "motion_graphic", "motionGraphic"):
        if isinstance(raw.get(key), dict) and not isinstance(raw.get("scenes"), list):
            data = raw[key]
            break
    if isinstance(data.get("files"), (dict, list)):
        raise SceneDocError(
            "The AI returned project files instead of a structured scene. Editable Scene "
            "Objects requires a scene document of separate objects.")
    scenes_raw = data.get("scenes")
    if not isinstance(scenes_raw, list) or not scenes_raw:
        # A bare object list is a valid single-scene document.
        if isinstance(data.get("objects"), list) and data["objects"]:
            scenes_raw = [{"name": "Scene 1", "objects": data["objects"]}]
        else:
            raise SceneDocError(
                "The scene document has no 'scenes' list, so it contains no editable objects.")

    canvas = data.get("canvas") if isinstance(data.get("canvas"), dict) else {}
    if canvas.get("width") and int(_num(canvas.get("width"), width)) != int(width):
        problems.append(f"canvas width {canvas.get('width')} forced to {width}")
    if canvas.get("height") and int(_num(canvas.get("height"), height)) != int(height):
        problems.append(f"canvas height {canvas.get('height')} forced to {height}")

    doc_duration = _num(data.get("duration"), duration, 0.1, 3600.0)
    scenes: List[Dict[str, Any]] = []
    cursor = 0.0
    scene_ids: set = set()
    object_ids: set = {"background"}
    for scene_index, item in enumerate(scenes_raw[:MAX_SCENES]):
        if not isinstance(item, dict):
            problems.append(f"scene[{scene_index}] is not an object")
            continue
        length = _num(item.get("duration"), 0.0, 0.0, 3600.0)
        start = _num(item.get("start"), cursor, 0.0, 3600.0)
        if length <= 0:
            length = max(0.1, doc_duration - start)
            problems.append(f"scene[{scene_index}] had no duration; {length:.2f}s used")
        scene = {
            "id": _unique_id(item.get("id"), scene_ids, "scene"),
            "name": str(item.get("name") or f"Scene {scene_index + 1}")[:80],
            "start": round(start, 4),
            "duration": round(length, 4),
        }
        # Auto Motion Graphics: the grounded scene plan travels with the scene.
        for key in ("plan", "narration", "concept", "transition"):
            value = item.get(key)
            if value not in (None, "", {}, []):
                scene[key] = copy.deepcopy(value)
        objects: List[Dict[str, Any]] = []
        # Object ids are global (the Control Panel addresses objects by id), so a
        # window that reuses "headline"/"caption_1" must not collide with the
        # previous window: a duplicate is prefixed with its scene id.
        used_ids: set = set(object_ids)
        background_seen = False
        for obj_index, obj_raw in enumerate((item.get("objects") or [])[:MAX_OBJECTS]):
            parsed = _parse_object(
                obj_raw, scene["start"], scene["duration"], used_ids, problems, obj_index,
                allow_background=not background_seen)
            if parsed is None:
                continue
            if parsed["type"] == BACKGROUND:
                background_seen = True
            objects.append(parsed)
        object_ids.update(used_ids)
        # The (single) background is scene-level, not part of the object list.
        scene["background"] = None
        scene["objects"] = []
        for obj in objects:
            if obj["type"] == BACKGROUND and scene["background"] is None:
                scene["background"] = obj
            else:
                scene["objects"].append(obj)
        if scene["background"] is None and isinstance(item.get("background"), dict):
            parsed_bg = _parse_object(
                dict(item["background"], type=BACKGROUND),
                scene["start"], scene["duration"], used_ids, problems, -1,
                allow_background=True,
            )
            if parsed_bg and parsed_bg.get("type") == BACKGROUND:
                scene["background"] = parsed_bg
        if scene["background"] is None:
            scene["background"] = _blank_background(problems)
        scene["background"]["start"] = 0.0
        scene["background"]["end"] = scene["duration"]
        scene["background"]["scene_start"] = scene["start"]
        if not scene["objects"]:
            problems.append(f"scene[{scene_index}] has no editable objects")
        scenes.append(scene)
        cursor = max(cursor, scene["start"] + scene["duration"])
    if not scenes:
        raise SceneDocError("No usable scene was returned (every scene was invalid).")
    scenes.sort(key=lambda s: s["start"])

    # Reject a scene that is a single flattened picture pretending to be editable.
    # Group children count too: they are separate objects in the document.
    editable = [o for s in scenes for o in _walk(s["objects"])
                if o["type"] in EDITABLE_TYPES and o["visible"]]
    if not editable:
        raise SceneDocError(
            "The scene document contains no editable text, shape or graphic objects.")

    total = max(doc_duration, cursor)
    doc: Dict[str, Any] = {
        "version": SCENE_DOC_VERSION,
        "kind": SCENE_DOC_KIND,
        "renderer": "pixi2d",
        "canvas": {"width": int(width), "height": int(height)},
        "duration": round(total, 4),
        "fps": int(max(1, min(240, int(fps or 30)))),
        "background": data.get("background") if isinstance(data.get("background"), str) else "",
        "palette": {str(k): normalize_colour(v) for k, v in (data.get("palette") or {}).items()
                    if normalize_colour(v)} if isinstance(data.get("palette"), dict) else {},
        "scenes": scenes,
    }
    if not doc["background"]:
        first = scenes[0]["background"]
        doc["background"] = first.get("from") or first.get("color") or "#0b0f16"
    _force_containment(doc, problems)
    return doc, scenes, problems


def _force_containment(doc: Dict[str, Any], problems: List[str]) -> None:
    """Keep 2D object boxes inside the canvas; never stretch, only move/scale down."""
    lo, hi = 0.0, 1.0
    for scene in doc["scenes"]:
        for obj in _walk(scene["objects"]):
            if obj["type"] == BACKGROUND:
                continue
            if obj["w"] <= 0 or obj["h"] <= 0:
                continue
            if obj["w"] > hi:
                ratio = hi / obj["w"]
                obj["w"] *= ratio
                obj["h"] *= ratio
                problems.append(f"{obj['id']}: box was wider than the canvas; scaled")
            if obj["h"] > hi:
                ratio = hi / obj["h"]
                obj["w"] *= ratio
                obj["h"] *= ratio
                problems.append(f"{obj['id']}: box was taller than the canvas; scaled")
            clamped_x = min(max(obj["x"], lo), hi - obj["w"])
            clamped_y = min(max(obj["y"], lo), hi - obj["h"])
            if abs(clamped_x - obj["x"]) > 1e-6 or abs(clamped_y - obj["y"]) > 1e-6:
                obj["x"], obj["y"] = round(clamped_x, 5), round(clamped_y, 5)
                problems.append(f"{obj['id']}: moved inside the canvas")


def _walk(objects: Iterable[Dict[str, Any]]) -> Iterable[Dict[str, Any]]:
    for obj in objects:
        yield obj
        if obj.get("children"):
            yield from _walk(obj["children"])


# ---------------------------------------------------------------------------
# Document helpers used by the editor, the worker and the runtime
# ---------------------------------------------------------------------------
def iter_objects(doc: Dict[str, Any]) -> Iterable[Tuple[Dict[str, Any], Dict[str, Any]]]:
    """Yield ``(scene, object)`` for every object of every scene (groups included)."""
    for scene in doc.get("scenes", []):
        for obj in _walk(scene.get("objects", [])):
            yield scene, obj


def find_object(doc: Dict[str, Any], object_id: str) -> Tuple[Optional[Dict], Optional[Dict]]:
    for scene, obj in iter_objects(doc):
        if obj.get("id") == object_id:
            return scene, obj
    return None, None


def remove_object(doc: Dict[str, Any], object_id: str) -> bool:
    for scene in doc.get("scenes", []):
        if _remove_from_list(scene.get("objects", []), object_id):
            return True
    return False


def _remove_from_list(objects: List[Dict], object_id: str) -> bool:
    for index, obj in enumerate(objects):
        if obj.get("id") == object_id:
            objects.pop(index)
            return True
        if obj.get("children") and _remove_from_list(obj["children"], object_id):
            return True
    return False


def object_type_counts(doc: Dict[str, Any]) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for scene in doc.get("scenes", []):
        bg = scene.get("background")
        if bg:
            counts[BACKGROUND] = counts.get(BACKGROUND, 0) + 1
        for obj in _walk(scene.get("objects", [])):
            counts[obj.get("type", "?")] = counts.get(obj.get("type", "?"), 0) + 1
    return counts


def scene_map(doc: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Timeline scenes derived from the document (name/start/duration)."""
    return [{"name": s["name"], "start": s["start"], "duration": s["duration"]}
            for s in doc.get("scenes", [])]


def summary_lines(doc: Dict[str, Any]) -> List[str]:
    counts = object_type_counts(doc)
    parts = ", ".join(f"{v} {k}" for k, v in sorted(counts.items()) if v)
    return [
        "Editable Scene Objects: ON",
        f"Canvas: {doc['canvas']['width']}×{doc['canvas']['height']} (normalized coordinates)",
        f"Scenes: {len(doc.get('scenes', []))} · {doc.get('duration', 0):.1f}s",
        f"Objects: {parts or 'none'}",
        "Every element is a separate editable scene object; preview and export share this scene.",
    ]


def stable_json(doc: Dict[str, Any]) -> str:
    """Deterministic JSON used to write ``scene_objects.json`` / the bundle."""
    return json.dumps(copy.deepcopy(doc), indent=1, ensure_ascii=False, sort_keys=False)


def load_document(path: str | Path) -> Optional[Dict[str, Any]]:
    path = Path(path)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def save_document(path: str | Path, doc: Dict[str, Any]) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(stable_json(doc) + "\n", encoding="utf-8", newline="\n")
    return path


def validate_document(doc: Any) -> List[str]:
    """Problems that make a stored document unrenderable (empty list = usable)."""
    problems: List[str] = []
    if not isinstance(doc, dict):
        return ["the scene document is not a JSON object"]
    if doc.get("kind") != SCENE_DOC_KIND:
        problems.append(f"unknown document kind '{doc.get('kind')}'")
    canvas = doc.get("canvas")
    if not isinstance(canvas, dict) or not canvas.get("width") or not canvas.get("height"):
        problems.append("the canvas size is missing")
    scenes = doc.get("scenes")
    if not isinstance(scenes, list) or not scenes:
        problems.append("the document has no scenes")
        return problems
    ids: set = set()
    for scene_index, scene in enumerate(scenes):
        if not isinstance(scene, dict):
            problems.append(f"scene[{scene_index}] is not an object")
            continue
        for obj in _walk(scene.get("objects") or []):
            object_id = obj.get("id")
            if not object_id:
                problems.append(f"scene[{scene_index}] has an object without an id")
            elif object_id in ids:
                problems.append(f"duplicate object id '{object_id}'")
            else:
                ids.add(object_id)
            if obj.get("type") not in OBJECT_TYPES:
                problems.append(f"object '{object_id}' has unsupported type '{obj.get('type')}'")
            for track in obj.get("animation") or []:
                if track.get("property") not in ANIM_PROPERTIES.get(obj.get("type"), ()):
                    problems.append(f"object '{object_id}' animates unsupported property "
                                    f"'{track.get('property')}'")
    return problems


def sanitize_for_ai(doc: Dict[str, Any]) -> Dict[str, Any]:
    """Strip editor-only bookkeeping before sending the document back to the AI."""
    clean = copy.deepcopy(doc)
    for _scene, obj in iter_objects(clean):
        obj.pop("locked", None)
    return clean
