'''Decode the structured project payload returned by an AI provider.'''
from __future__ import annotations
import json
import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from .base_provider import AIProviderError, save_raw_diagnostic
@dataclass
class GeneratedProject:
    files: dict[str, str]
    summary: str
    duration: float
    width: int
    height: int
    fps: int
    scenes: list[dict] = field(default_factory=list)
    # Structured scene specification (PixiJS/Three.js/hybrid modes). None = legacy
    # HTML/CSS project, which keeps the original behaviour unchanged.
    scene_spec: dict | None = None
    engine: str = "legacy"
    #: Validation problems found in the spec (reported, never swallowed).
    spec_problems: list = field(default_factory=list)
    #: Editable Scene Objects: the validated scene document (None = legacy project,
    #: so the existing generation behaviour is untouched).
    editable_scene_objects: bool = False
    scene_document: dict | None = None
    #: Auto Motion Graphics: extra binary project files (name → bytes), e.g. the
    #: uploaded source video / extracted narration audio.
    binary_files: dict | None = None
    #: Auto Motion Graphics: metadata persisted in motionforge.json (source media,
    #: language, caption state, narration audio path).
    media_meta: dict | None = None
    #: Extra motionforge.json keys written by the generator.
    extra_config: dict | None = None

def _within_relative_root(name: str) -> str:
    if not isinstance(name, str) or not name.strip() or "\\" in name or "\x00" in name:
        raise AIProviderError("Generated project contains an invalid file path.")
    path = PurePosixPath(name)
    if path.is_absolute() or any(part in ("", ".", "..") for part in path.parts) or ":" in path.parts[0]:
        raise AIProviderError("Generated project contains an unsafe file path (path traversal blocked).")
    return path.as_posix()

def _strip_markdown_fences(raw: str) -> str:
    """Remove outer ```json / ``` markdown fences while keeping valid inner JSON."""
    text = (raw or "").lstrip("\ufeff").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.I)
        text = re.sub(r"\s*```\s*$", "", text).strip()
        return text
    # Handle explanatory prose wrapping a ```json ... ``` fenced block.
    match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, flags=re.I | re.S)
    if match:
        return match.group(1).strip()
    return text


def _extract_balanced_json_object(text: str) -> str:
    """Return the first balanced top-level ``{...}`` substring if present."""
    start = text.find("{")
    if start < 0:
        return text
    depth = 0
    in_string = False
    escape = False
    for idx in range(start, len(text)):
        ch = text[idx]
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start:idx + 1]
    return text[start:]


def _looks_truncated_json(text: str, exc: json.JSONDecodeError) -> bool:
    """True when JSON syntax failure indicates cut-off / incomplete output."""
    msg = (exc.msg or "").lower()
    if "unterminated string" in msg:
        return True
    if exc.pos >= max(0, len(text) - 8) and (
        "expecting" in msg or "delimiter" in msg or "property name" in msg
    ):
        return True
    # Check unclosed string or unmatched braces across the candidate object.
    depth = 0
    arr_depth = 0
    in_string = False
    escape = False
    for ch in text:
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        elif ch == "[":
            arr_depth += 1
        elif ch == "]":
            arr_depth -= 1
    return in_string or depth > 0 or arr_depth > 0


def _decode_json_payload(raw: str, error_prefix: str, stage: str = "parse") -> dict:
    """Parse AI response JSON with markdown extraction, diagnostics and truncation detection."""
    if not isinstance(raw, str) or not raw.strip():
        raise AIProviderError(f"{error_prefix}: empty response.", retryable=True)
    cleaned = _strip_markdown_fences(raw)
    candidates = [cleaned]
    extracted = _extract_balanced_json_object(cleaned)
    if extracted and extracted != cleaned:
        candidates.append(extracted)
    # Remove harmless trailing commas before closing } or ] as a non-destructive normalization.
    no_trailing = re.sub(r",(\s*[}\]])", r"\1", extracted or cleaned)
    if no_trailing not in candidates:
        candidates.append(no_trailing)

    last_exc: json.JSONDecodeError | None = None
    for candidate in candidates:
        try:
            data = json.loads(candidate)
            if isinstance(data, dict):
                return data
            save_raw_diagnostic("ai", "", stage, raw, "Top-level JSON value is not an object")
            raise AIProviderError(f"{error_prefix}: expected a JSON object.")
        except json.JSONDecodeError as exc:
            last_exc = exc

    assert last_exc is not None
    truncated = _looks_truncated_json(extracted or cleaned, last_exc)
    diag = save_raw_diagnostic("ai", "", stage, raw, f"{last_exc.msg} (line {last_exc.lineno})")
    diag_note = f" Raw response saved to {diag}." if diag else ""
    if truncated:
        raise AIProviderError(
            f"{error_prefix}: truncated JSON response ({last_exc.msg} at line {last_exc.lineno}).{diag_note}",
            retryable=True,
            truncated=True,
        ) from last_exc
    raise AIProviderError(
        f"{error_prefix}: {last_exc.msg} (line {last_exc.lineno}).{diag_note}",
        retryable=False,
    ) from last_exc


def _validate_code_completeness(files: dict[str, str]) -> None:
    """Reject blatantly truncated HTML/CSS/JS files before project acceptance."""
    for name, content in files.items():
        suffix = PurePosixPath(name).suffix.lower()
        stripped = content.strip()
        if suffix in (".html", ".htm"):
            lowered = stripped.lower()
            if not stripped:
                raise AIProviderError(f"Generated HTML file {name} is empty.", retryable=True, truncated=True)
            if "<html" in lowered and "</html>" not in lowered:
                raise AIProviderError(f"Generated HTML file {name} is incomplete (missing </html>).", retryable=True, truncated=True)
            if "<body" in lowered and "</body>" not in lowered:
                raise AIProviderError(f"Generated HTML file {name} is incomplete (missing </body>).", retryable=True, truncated=True)
            if len(re.findall(r"<\s*script\b", lowered)) > len(re.findall(r"</\s*script\s*>", lowered)):
                raise AIProviderError(f"Generated HTML file {name} has an unclosed <script> block.", retryable=True, truncated=True)
            if len(re.findall(r"<\s*style\b", lowered)) > len(re.findall(r"</\s*style\s*>", lowered)):
                raise AIProviderError(f"Generated HTML file {name} has an unclosed <style> block.", retryable=True, truncated=True)
            if stripped.endswith("<") or (re.search(r"<[A-Za-z][^>]*$", stripped) is not None):
                raise AIProviderError(f"Generated HTML file {name} appears cut off mid-tag.", retryable=True, truncated=True)
        elif suffix == ".css":
            if stripped.count("{") != stripped.count("}"):
                raise AIProviderError(f"Generated stylesheet {name} has unbalanced braces.", retryable=True, truncated=True)


def parse_response(raw: str) -> GeneratedProject:
    data = _decode_json_payload(raw, "The AI response was not valid project JSON", stage="project_json")
    if not isinstance(data, dict) or not isinstance(data.get("files"), dict):
        save_raw_diagnostic("ai", "", "missing_files", raw, "Missing 'files' object")
        raise AIProviderError("The AI response is missing the required 'files' object.")
    files = {}
    for name, contents in data["files"].items():
        safe_name = _within_relative_root(name)
        if not isinstance(contents, str):
            raise AIProviderError(f"Generated file {safe_name} does not contain text.")
        if len(contents.encode("utf-8")) > 2_000_000:
            raise AIProviderError(f"Generated file {safe_name} exceeds the 2 MB safety limit.")
        files[safe_name] = contents
    if not files or not any(PurePosixPath(name).suffix.lower() in (".html", ".htm") for name in files):
        raise AIProviderError("Generated project has no HTML entry-point file.")
    _validate_code_completeness(files)
    try:
        duration = float(data.get("duration", 15))
        width, height, fps = (int(data.get(key, default)) for key, default in (("width", 1920), ("height", 1080), ("fps", 60)))
    except (TypeError, ValueError, OverflowError) as exc:
        raise AIProviderError("The generated project has invalid dimensions or timing.") from exc
    if not 0.05 <= duration <= 600 or not 16 <= width <= 8192 or not 16 <= height <= 8192 or not 1 <= fps <= 240:
        raise AIProviderError("Generated project timing or dimensions are outside supported safety limits.")
    scenes = [scene for scene in data.get("scenes", []) if isinstance(scene, dict)] if isinstance(data.get("scenes"), list) else []
    return GeneratedProject(files, str(data.get("summary", "Generated motion graphics project"))[:500], duration, width, height, fps, scenes)


def parse_scene_response(raw: str, width: int, height: int, engine: str,
                        duration: float, fps: int) -> GeneratedProject:
    """Parse an AI *scene specification* reply into a generated project.

    The AI returns one JSON object with a ``scene`` field; the engine runtime
    interprets it.  The frozen project files (stage + renderers) are built here,
    so no renderer code is generated by the model and nothing can escape the
    canvas contract.  Validation problems are returned with the project.
    """
    from .engine_spec import SpecError, parse_scene_spec

    data = _decode_json_payload(raw, "The AI response was not valid scene JSON", stage="scene_spec_json")
    raw_scene = data.get("scene") if isinstance(data.get("scene"), dict) else data
    try:
        spec, problems = parse_scene_spec(raw_scene, width, height, engine, duration, fps)
    except SpecError as exc:
        raise AIProviderError(str(exc)) from exc
    spec.engine = engine                       # the app decides the engine
    spec.width, spec.height = int(width), int(height)
    files = build_engine_project_files(spec)
    scenes = [{"name": s.name, "start": s.start, "duration": s.duration}
              for s in spec.scenes]
    summary = str(data.get("summary") or "Generated motion graphics project")[:500]
    project = GeneratedProject(files, summary, spec.duration, int(width), int(height),
                               int(fps), scenes)
    project.scene_spec = spec.to_dict()
    project.engine = spec.engine
    project.spec_problems = problems
    return project


def parse_editable_scene_response(raw: str, width: int, height: int, duration: float,
                                  fps: int, document: dict | None = None) -> GeneratedProject:
    """Parse an AI reply for Editable Scene Objects mode.

    The AI must return a *scene document* of separate objects.  Anything else
    (project files, a flattened image / single canvas composition, no scene
    structure) raises :class:`AIProviderError`, so the worker's existing error
    and one-pass correction mechanism can ask for a valid answer instead of
    silently accepting an uneditable graphic.

    ``document`` overrides the AI document with an already validated one (Auto
    Motion Graphics assembles its scenes itself and does not need a second
    parse of raw text).
    """
    from core.scene_objects import SceneDocError, parse_scene_document
    from .base_provider import AIProviderError

    data: dict = {}
    if document is None:
        data = _decode_json_payload(
            raw,
            "The AI response was not valid scene JSON, so no editable scene objects could be created",
            stage="editable_scene_json",
        )
        document = data
    try:
        doc, scenes, problems = parse_scene_document(document, width, height, duration, fps)
    except SceneDocError as exc:
        raise AIProviderError(str(exc)) from exc
    summary = ""
    if isinstance(data, dict):
        summary = str(data.get("summary") or "")[:500]
    files = build_editable_scene_files(doc)
    project = GeneratedProject(
        files, summary or "Editable scene-objects motion graphic",
        doc["duration"], int(width), int(height), int(doc.get("fps") or fps),
        [{"name": s["name"], "start": s["start"], "duration": s["duration"]}
         for s in scenes])
    project.engine = "pixi2d"
    project.editable_scene_objects = True
    project.scene_document = doc
    project.spec_problems = list(problems)
    return project


def build_editable_scene_files(document: dict) -> dict:
    """The frozen project shell + scene document for Editable Scene Objects mode."""
    from .project_generator import editable_scene_files

    return editable_scene_files(document)


def build_engine_project_files(spec) -> dict:
    """The frozen project shell (index.html + stage + renderers) for a spec.

    These files are identical for every project: the spec is the only variable
    part, so the output is deterministic and the renderer is never AI-written.
    """
    from config.settings import JS_DIR
    vendor = JS_DIR / "vendor"
    needed = []
    if spec.engine in ("pixi2d", "hybrid"):
        needed.append("pixi.min.js")
    if spec.engine in ("three3d", "hybrid"):
        needed.append("three.min.js")
    needed.append("gsap.min.js")
    tags = "\n".join(f'  <script src="{name}"></script>' for name in needed)
    html = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8" />
<title>MotionForge — {spec.engine}</title>
<meta name="viewport" content="width=device-width, initial-scale=1" />
<style>
  html, body {{ margin: 0; height: 100%; background: {spec.background}; overflow: hidden; }}
  #stage {{ position: absolute; inset: 0; overflow: hidden; }}
  canvas {{ display: block; }}
</style>
</head><body>
<div id="stage"></div>
{tags}
  <script src="mf_engines.js"></script>
  <script src="mf_scene.js"></script>
  <script src="mf_boot.js"></script>
</body></html>
"""
    boot = ("(function () {\n"
            "  'use strict';\n"
            "  function start() {\n"
            "    try {\n"
            "      window.MFEngines.boot(window.__MF_SCENE__, { startTime: 0 });\n"
            "      window.__MF_BOOT_ERROR = null;\n"
            "    } catch (err) {\n"
            "      window.__MF_BOOT_ERROR = String(err && err.message || err);\n"
            "      document.body.textContent = 'Scene engine error: ' + window.__MF_BOOT_ERROR;\n"
            "    }\n"
            "  }\n"
            "  if (document.readyState === 'loading') {\n"
            "    document.addEventListener('DOMContentLoaded', start);\n"
            "  } else { start(); }\n"
            "})();\n")
    scene_js = "window.__MF_SCENE__ = " + json.dumps(spec.to_dict(), indent=1, ensure_ascii=False) + ";\n"
    files = {
        "index.html": html,
        "mf_scene.js": scene_js,
        "mf_boot.js": boot,
        "mf_engines.js": (JS_DIR / "mf_engines.js").read_text(encoding="utf-8"),
    }
    for name in needed:
        source = vendor / name
        if source.is_file():
            files[name] = source.read_text(encoding="utf-8")
    return files
