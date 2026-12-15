'''Create new, isolated AI project versions; never overwrite a user's existing files.'''
from __future__ import annotations
import json
import shutil
from datetime import datetime
from pathlib import Path
from .code_generator import GeneratedProject
from .project_validator import validate_project
from .base_provider import AIProviderError
from .secret_scanner import scan_file_for_secrets

def _scene_metadata(project: GeneratedProject) -> list[dict]:
    """Use the AI's scene map (start/end or start/duration) for the timeline."""
    scenes = []
    for item in project.scenes:
        try:
            start = float(item["start"])
            if "duration" in item:
                duration = float(item["duration"])
            elif "end" in item:
                duration = float(item["end"]) - start
            else:
                continue
        except (KeyError, TypeError, ValueError):
            continue
        if duration <= 0:
            continue
        scenes.append({"name": str(item.get("name") or f"Scene {len(scenes) + 1}"),
                       "start": start, "duration": duration,
                       "color": str(item.get("color") or "#4f8cff")})
    if scenes:
        return sorted(scenes, key=lambda scene: scene["start"])
    from core.project_manager import default_scenes
    return [{"name": s.name, "start": s.start, "duration": s.duration, "color": s.color}
            for s in default_scenes(project.duration)]

def copy_project_assets(source_root: Path, target_root: Path) -> list[str]:
    """Copy the assets/ directory of a source project into a generated version.

    Used when a new project is generated from an asset-aware prompt: the AI
    references the uploaded files by project-relative path, so those files must
    exist inside the new project folder for it to work standalone.
    """
    assets_dir = Path(source_root) / "assets"
    if not assets_dir.is_dir():
        return []
    copied = []
    for path in assets_dir.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(assets_dir)
        target = Path(target_root) / "assets" / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        copied.append(("assets" / rel).as_posix())
    return copied


def write_project(project: GeneratedProject, parent: Path, name: str | None = None,
                  asset_registry=None) -> tuple[Path, list[str]]:
    parent = Path(parent).resolve()
    if not parent.is_dir():
        raise AIProviderError("The selected destination folder does not exist.")
    base = "".join(c if c.isalnum() or c in "-_ " else "_" for c in (name or "AI Motion")).strip(" ._") or "AI Motion"
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    root = parent / f"{base}_{stamp}"
    suffix = 1
    while root.exists():
        root = parent / f"{base}_{stamp}_{suffix}"
        suffix += 1
    root.mkdir()
    try:
        for relative, contents in project.files.items():
            target = (root / Path(*relative.split("/"))).resolve()
            if not target.is_relative_to(root):
                raise AIProviderError("Generated project file path escapes its destination.")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(contents, encoding="utf-8", newline="\n")
        # Auto Motion Graphics: the uploaded media (and the extracted narration
        # used for export) are part of the project, so it reopens and exports
        # after a move without the original upload.
        for name, data in (getattr(project, "binary_files", None) or {}).items():
            target = (root / Path(*name.split("/"))).resolve()
            if not target.is_relative_to(root):
                raise AIProviderError("Generated project media path escapes its destination.")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        entry_file = next((name for name in project.files if Path(name).suffix.lower() in (".html", ".htm")), "index.html")
        config = {"project_name": root.name, "entry": entry_file, "width": project.width, "height": project.height, "fps": project.fps, "duration": project.duration, "background": "#000",
                  "motion_rules_enabled": bool(getattr(project, "motion_rules_enabled", True)),
                  "scenes": _scene_metadata(project)}
        config.update(_scene_documented_config(project))
        config.update(getattr(project, "extra_config", None) or {})
        (root / "motionforge.json").write_text(json.dumps(config, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception:
        shutil.rmtree(root, ignore_errors=True)
        raise
    # Asset-aware generation: the new project must contain the uploaded asset
    # files the AI referenced, plus adapted registry metadata, so it works
    # standalone after a move/reopen.
    if asset_registry is not None and asset_registry.root is not None:
        copy_project_assets(asset_registry.root, root)
        _copy_registry_entries(asset_registry, root)
    return root, validate_project(project)


def _copy_registry_entries(asset_registry, target_root: Path) -> None:
    """Persist adapted ai_assets metadata into a freshly written project."""
    from .asset_registry import REGISTRY_KEY
    source_records = getattr(asset_registry, "records", []) or []
    if not source_records:
        return
    config_path = target_root / "motionforge.json"
    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
    except Exception:   # noqa: BLE001
        return
    import copy
    adapted = []
    for record in source_records:
        entry = copy.deepcopy(record.to_dict())
        # The asset files were copied into the new project with the same
        # relative path only when the layout matches; otherwise point at the
        # assets/ copy produced by copy_project_assets.
        entry["filename"] = _adapted_asset_path(asset_registry.root, entry["filename"], target_root)
        adapted.append(entry)
    data[REGISTRY_KEY] = adapted
    config_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def _adapted_asset_path(source_root: Path, filename: str, target_root: Path) -> str:
    if (target_root / filename).is_file():
        return filename
    candidate = Path("assets") / Path(filename).name
    if (target_root / candidate).is_file():
        return candidate.as_posix()
    return filename

def inspect_existing_project(root: Path) -> str:
    '''Check an existing project without modifying it; callers must version edits.'''
    from .prompt_manager import inspect_project
    return inspect_project(Path(root))

def write_modified_version(project: GeneratedProject, existing_root: Path) -> tuple[Path, list[str]]:
    '''Create a sibling version and preserve omitted existing text/assets by copying first.'''
    warnings = validate_project(project)
    existing_root = Path(existing_root).resolve()
    if not existing_root.is_dir():
        raise AIProviderError("The selected source project no longer exists.")
    from .prompt_manager import inspect_project
    if not inspect_project(existing_root):
        raise AIProviderError("The source project could not be inspected.")
    parent = existing_root.parent
    base = f"{existing_root.name}_AI"
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    version = parent / f"{base}_{stamp}"
    shutil.copytree(existing_root, version, ignore=shutil.ignore_patterns(".git", "node_modules", "__pycache__", ".venv", "venv"))
    try:
        for relative, contents in project.files.items():
            target = (version / Path(*relative.split("/"))).resolve()
            if not target.is_relative_to(version):
                raise AIProviderError("Generated project file path escapes its destination.")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(contents, encoding="utf-8", newline="\n")
        # Keep existing project settings where valid, but synchronize generated metadata.
        config_path = version / "motionforge.json"
        config = json.loads(config_path.read_text(encoding="utf-8")) if config_path.is_file() else {}
        entry_file = next((n for n in project.files if Path(n).suffix.lower() in (".html", ".htm")), config.get("entry", "index.html"))
        config.update({"entry": entry_file, "width": project.width, "height": project.height, "fps": project.fps, "duration": project.duration,
                       "motion_rules_enabled": bool(getattr(project, "motion_rules_enabled", True)),
                       "scenes": config.get("scenes") or _scene_metadata(project)})
        if getattr(project, "extra_config", None) and "generation_settings" in project.extra_config:
            config["generation_settings"] = dict(project.extra_config["generation_settings"])
        if getattr(project, "editable_scene_objects", False):
            config.update(_scene_documented_config(project))
        else:
            config.pop("editable_scene_objects", None)
        config_path.write_text(json.dumps(config, indent=2, ensure_ascii=False), encoding="utf-8")
        for path in version.rglob("*"):
            if not path.is_file() or any(part.lower() in {".git", "node_modules", "__pycache__", ".venv", "venv"} for part in path.relative_to(version).parts):
                continue
            if path.stat().st_size > 50 * 1024 * 1024:
                path.unlink()
            elif path.suffix.lower() in (".html", ".htm", ".js", ".mjs", ".css"):
                text = path.read_text(encoding="utf-8", errors="replace")
                findings = scan_file_for_secrets(str(path.relative_to(version)).replace("\\", "/"), text)
                if findings:
                    raise AIProviderError(findings[0].format_error("Untrusted modified project"))
    except Exception:
        shutil.rmtree(version, ignore_errors=True)
        raise
    return version, warnings


# ---------------------------------------------------------------------------
# Editable Scene Objects: the frozen project shell around a scene document
# ---------------------------------------------------------------------------
def editable_scene_files(document: dict) -> dict[str, str]:
    """Project files for an Editable Scene Objects motion graphic.

    The model never writes renderer code: the page is a fixed shell that loads
    the bundled runtime and the validated scene document.  Every visible element
    is therefore an entry of ``scene_objects.json`` (one object each), so the
    editor, the preview and the export all read the same structure.
    """
    from config.settings import JS_DIR

    doc = json.loads(json.dumps(document))  # deep copy, deterministic order
    canvas = doc.get("canvas") or {"width": 1920, "height": 1080}
    width, height = int(canvas.get("width", 1920)), int(canvas.get("height", 1080))
    source = doc.get("source") if isinstance(doc.get("source"), dict) else None
    video_src = str(source.get("src") or "") if source else ""
    is_transparent = bool(video_src) or str(doc.get("background") or "") == "transparent" or bool((doc.get("media") or {}).get("transparent"))
    background = "transparent" if is_transparent else str(doc.get("background") or "#0b0f16")
    files: dict[str, str] = {}
    vendor = JS_DIR / "vendor"
    pixi = vendor / "pixi.min.js"
    if pixi.is_file():
        files["pixi.min.js"] = pixi.read_text(encoding="utf-8")
    files["mf_scene_doc.js"] = (JS_DIR / "mf_scene_doc.js").read_text(encoding="utf-8")
    files["scene_objects.json"] = json.dumps(doc, indent=1, ensure_ascii=False) + "\n"
    # The document is fetched (not loaded as a <script>), so it is never
    # interpreted as code and a relative project URL always resolves.
    files["mf_boot.js"] = (
        "(function () {\n"
        "  'use strict';\n"
        "  function start(doc) {\n"
        "    try {\n"
        "      if (!doc) { throw new Error('scene_objects.json is missing'); }\n"
        "      window.__MF_SCENE_DOC__ = doc;\n"
        "      if (!doc.source) {\n"
        "        var stale = document.getElementById('mf-source-video');\n"
        "        if (stale && stale.parentNode) { stale.parentNode.removeChild(stale); }\n"
        "      }\n"
        "      window.MFSceneDoc.boot(doc, { startTime: 0 });\n"
        "      window.__MF_BOOT_ERROR = null;\n"
        "    } catch (err) {\n"
        "      window.__MF_BOOT_ERROR = String(err && err.message || err);\n"
        "      document.body.textContent = 'Scene engine error: ' + window.__MF_BOOT_ERROR;\n"
        "    }\n"
        "  }\n"
        "  function load() {\n"
        "    fetch('scene_objects.json', { cache: 'no-store' })\n"
        "      .then(function (r) { return r.ok ? r.json() : null; })\n"
        "      .then(start)\n"
        "      .catch(function (err) { start(null); });\n"
        "  }\n"
        "  if (document.readyState === 'loading') {\n"
        "    document.addEventListener('DOMContentLoaded', load);\n"
        "  } else { load(); }\n"
        "})();\n")
    script_tags = '\n'.join(
        f'  <script src="{name}"></script>' for name in ("pixi.min.js", "mf_scene_doc.js"))
    media_tag = ''
    if video_src:
        # The user's original footage is the stage background; the scene objects
        # are overlays on top of it (never a black screen or a slideshow).
        media_tag = (f'  <video id="mf-source-video" src="{video_src}" muted playsinline '
                     f'preload="auto" style="position:absolute;left:0;top:0;width:100%;'
                     f'height:100%;object-fit:cover;z-index:0;"></video>\n')
    files["index.html"] = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8" />
<title>MotionForge — editable scene objects</title>
<meta name="viewport" content="width=device-width, initial-scale=1" />
<style>
  html, body {{ margin: 0; height: 100%; background: {background}; overflow: hidden; }}
  #stage {{ position: absolute; left: 0; top: 0; width: {width}px; height: {height}px;
            overflow: hidden; }}
  canvas {{ display: block; }}
</style>
</head><body>
<div id="stage">
{media_tag}</div>
{script_tags}
  <script src="mf_boot.js"></script>
</body></html>
"""
    return files


def _scene_documented_config(project: GeneratedProject) -> dict:
    """Project metadata for an Editable Scene Objects graphic (empty = unchanged)."""
    if not getattr(project, "editable_scene_objects", False):
        return {}
    if not isinstance(getattr(project, "scene_document", None), dict):
        return {}
    return {
        "engine": "pixi2d",
        "editable_scene_objects": True,
        "engine_settings": {"scene_document": "scene_objects.json"},
        "background": "#000",
        "media": getattr(project, "media_meta", None) or {},
    }
