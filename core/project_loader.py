"""Project importing: entry-point detection, dependency scanning and validation."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from config.settings import (
    PROJECT_FILE_NAME,
    SUPPORTED_IMAGE_EXTENSIONS,
    SUPPORTED_VIDEO_EXTENSIONS,
)
from core.project_manager import MotionForgeProject, Scene
from utils.logger import get_logger

log = get_logger("loader")

IGNORED_DIRS = {"node_modules", ".git", ".svn", "__pycache__", ".vscode", ".idea", "dist", "build"}
REMOTE_URL_RE = re.compile(r"""(?:https?:)?//[^\s"')]+""")
SRC_ATTR_RE = re.compile(r"""(?:src|href|data-src|poster|srcset)\s*=\s*["']([^"']+)["']""", re.I)
CSS_URL_RE = re.compile(r"""url\(\s*['"]?([^'")]+)['"]?\s*\)""", re.I)
CSS_IMPORT_RE = re.compile(r"""@import\s+(?:url\()?['"]([^'"]+)['"]""", re.I)
JS_IMPORT_RE = re.compile(
    r"""(?:import\s+(?:[\w*{}\s,$]+\s+from\s+)?|import\s*\(\s*|require\s*\(\s*)['"]([^'"]+)['"]""",
    re.I,
)
DURATION_HINT_RE = re.compile(r"""duration\s*[:=]\s*([0-9]*\.?[0-9]+)\s*(?:,|\})""", re.I)
GSAP_TO_HINT_RE = re.compile(r"""\.to\s*\([^;]*?\{[^}]*?duration\s*:\s*([0-9]*\.?[0-9]+)""", re.I)
GSAP_TIMELINE_HINT_RE = re.compile(r"""(?:timeline|tl)\s*\(\s*\{[^}]*?duration\s*:\s*([0-9]*\.?[0-9]+)""", re.I)
SCENE_OBJECT_RE = re.compile(
    r"\{\s*name\s*:\s*['\"]([^'\"]+)['\"]\s*,\s*start\s*:\s*([0-9]*\.?[0-9]+)\s*,\s*"
    r"(duration|end)\s*:\s*([0-9]*\.?[0-9]+)(?:\s*,\s*color\s*:\s*['\"]([^'\"]+)['\"])?",
    re.I,
)


class ProjectImportError(Exception):
    """Raised when a folder cannot be imported as a motion project."""


@dataclass
class AssetEntry:
    path: Path
    kind: str  # image | video | audio | font | script | style | other
    size: int = 0


@dataclass
class ProjectStructure:
    root: Path
    entry: Optional[Path]
    files: List[Path] = field(default_factory=list)
    assets: List[AssetEntry] = field(default_factory=list)
    config: Dict = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)

    def rel(self, path: Path) -> str:
        try:
            return str(path.relative_to(self.root)).replace("\\", "/")
        except ValueError:
            return str(path)


# ---------------------------------------------------------------------------
# Scanning
# ---------------------------------------------------------------------------
def scan_folder(root: Path) -> List[Path]:
    files: List[Path] = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if any(part.lower() in IGNORED_DIRS for part in path.relative_to(root).parts[:-1]):
            continue
        files.append(path)
    return files


def classify_asset(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in SUPPORTED_IMAGE_EXTENSIONS:
        return "image"
    if ext in SUPPORTED_VIDEO_EXTENSIONS:
        return "video"
    if ext in {".mp3", ".wav", ".ogg", ".m4a", ".aac", ".flac", ".opus"}:
        return "audio"
    if ext in {".woff", ".woff2", ".ttf", ".otf", ".eot"}:
        return "font"
    if ext in {".js", ".mjs", ".cjs", ".ts"}:
        return "script"
    if ext in {".css", ".scss", ".less"}:
        return "style"
    return "other"


def _html_score(path: Path, files: List[Path]) -> Tuple[int, str]:
    name = path.name.lower()
    try:
        content = path.read_text(encoding="utf-8", errors="replace").lower()
    except Exception:
        content = ""
    score = 0
    reasons = []
    if name == "index.html":
        score += 100
        reasons.append("index.html")
    elif name in ("main.html", "app.html"):
        score += 60
        reasons.append(name)
    else:
        score += 10
    if "gsap" in content:
        score += 40
        reasons.append("gsap")
    if "window.motionforge" in content.replace(" ", ""):
        score += 50
        reasons.append("MotionForge API")
    score += min(10, content.count("<canvas"))
    score += min(10, content.count("<svg"))
    if "<script" in content:
        score += 15
    if len(content) > 400:
        score += 5
    # Prefer HTML files that live next to more sibling assets.
    siblings = sum(1 for f in files if f.parent == path.parent)
    score += min(10, siblings)
    return score, ", ".join(reasons) or "fallback"


def detect_entry(root: Path, files: List[Path]) -> Optional[Path]:
    html_files = [f for f in files if f.suffix.lower() in (".html", ".htm")]
    if not html_files:
        return None
    config = _read_config(root)
    if isinstance(config.get("entry"), str):
        candidate = (root / config["entry"]).resolve()
        if candidate.is_file():
            return candidate
    # Prefer root-level HTML files.
    html_files.sort(key=lambda p: (len(p.relative_to(root).parts), p.name.lower()))
    scored = sorted((( _html_score(f, files)[0], -i, f) for i, f in enumerate(html_files)), reverse=True)
    return scored[0][2] if scored else None


def _read_config(root: Path) -> Dict:
    cfg = root / PROJECT_FILE_NAME
    if cfg.is_file():
        try:
            data = json.loads(cfg.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception as exc:
            log.warning("motionforge.json could not be parsed: %s", exc)
    return {}


def extract_dependencies(root: Path, entry: Path) -> Tuple[List[str], List[str]]:
    """Return (local references, remote references) found in HTML/CSS/JS files."""
    local: List[str] = []
    remote: List[str] = []
    root_res = root.resolve()
    seen = set()
    queue = [entry]
    while queue:
        current = queue.pop(0)
        if current in seen or not current.is_file():
            continue
        seen.add(current)
        try:
            content = current.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        ext = current.suffix.lower()
        if ext in (".html", ".htm"):
            refs = SRC_ATTR_RE.findall(content)
        elif ext == ".css":
            refs = CSS_URL_RE.findall(content) + CSS_IMPORT_RE.findall(content)
        elif ext in (".js", ".mjs"):
            refs = JS_IMPORT_RE.findall(content)
        else:
            refs = []
        for ref in refs:
            ref = ref.strip()
            if not ref or ref.startswith(("data:", "#", "mailto:", "javascript:", "blob:")):
                continue
            if REMOTE_URL_RE.match(ref):
                remote.append(ref)
                continue
            if ref.startswith("srcset"):
                continue
            ref_path = ref.split("?")[0].split("#")[0]
            if "," in ref_path and ext in (".html", ".htm"):
                # srcset lists: "a.png 1x, b.png 2x"
                for part in ref_path.split(","):
                    part = part.strip().split(" ")[0]
                    if part:
                        _check_ref(root_res, current, part, local)
                continue
            target = _check_ref(root_res, current, ref_path, local)
            if target is not None and target.suffix.lower() in (".css", ".js", ".mjs"):
                queue.append(target)
        # Bare local <script type="module"> relative imports handled above.
        if ext in (".html", ".htm"):
            for m in re.finditer(r"""<script[^>]*src=["']([^"']+)["']""", content, re.I):
                src = m.group(1).strip()
                if not REMOTE_URL_RE.match(src) and not src.startswith("data:"):
                    target = _check_ref(root_res, current, src.split("?")[0], local)
                    if target is not None:
                        queue.append(target)
    return sorted(set(local)), sorted(set(remote))


def _check_ref(root: Path, base_file: Path, ref: str, missing_out: List[str]) -> Optional[Path]:
    ref = ref.replace("\\", "/")
    candidates = [
        (base_file.parent / ref),
        (root / ref.lstrip("/")),
    ]
    for cand in candidates:
        try:
            resolved = cand.resolve()
        except Exception:
            continue
        if resolved.exists():
            return resolved
    missing_out.append(ref)
    return None


def _detect_duration(root: Path, entry: Path, files: List[Path]) -> Tuple[Optional[float], str, List[Scene]]:
    """Best-effort duration/scene detection from HTML/JS sources."""
    sources = [entry] + [f for f in files if f.suffix.lower() in (".js", ".mjs", ".html") and f != entry]
    best: Optional[float] = None
    scenes: List[Scene] = []
    for path in sources:
        try:
            content = path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        # 1) Explicit motionforge duration declaration
        for m in re.finditer(r"""MotionForge\s*=\s*\{(.*?)\}""", content, re.S):
            block = m.group(1)
            d = re.search(r"""duration\s*:\s*([0-9]*\.?[0-9]+)""", block)
            if d:
                best = float(d.group(1))
            if isinstance(_read_config(root).get("scenes"), list):
                pass
        # 2) Scene map in JS: normalise start/end and start/duration declarations.
        if not scenes:
            for match in SCENE_OBJECT_RE.finditer(content):
                name, start, kind, value, color = match.groups()
                duration = float(value) if kind.lower() == "duration" else float(value) - float(start)
                if duration <= 0:
                    continue
                scenes.append(Scene(name=name, start=float(start), duration=duration,
                                    color=color or "#4f8cff"))
        # 3) GSAP hints
        if best is None:
            tl = [float(x) for x in GSAP_TIMELINE_HINT_RE.findall(content)]
            tos = [float(x) for x in GSAP_TO_HINT_RE.findall(content)]
            cand = max(tl + tos) if (tl or tos) else None
            if cand and 0.2 <= cand <= 600:
                best = cand
    if best is None:
        cand = _read_config(root).get("duration")
        if isinstance(cand, (int, float)) and cand > 0:
            best = float(cand)
    if scenes:
        scene_end = max(scene.end for scene in scenes)
        best = max(best or 0.0, scene_end)
    return best, ("source scan" if best else "default"), scenes


def build_structure(root: Path) -> ProjectStructure:
    root = root.resolve()
    if not root.is_dir():
        raise ProjectImportError(f"Folder does not exist: {root}")
    files = scan_folder(root)
    if not files:
        raise ProjectImportError("The folder is empty — nothing to render.")
    entry = detect_entry(root, files)
    if entry is None:
        raise ProjectImportError(
            "No HTML file found in this folder. Motion projects need an index.html (or another .html) entry point."
        )
    assets = [AssetEntry(path=f, kind=classify_asset(f), size=f.stat().st_size) for f in files]
    return ProjectStructure(root=root, entry=entry, files=files, assets=assets, config=_read_config(root))


def import_project(root: str | Path) -> MotionForgeProject:
    """Import a folder into a MotionForgeProject (no files are modified)."""
    structure = build_structure(Path(root))
    project = MotionForgeProject(structure.root)
    project.apply_dict(structure.config, keep_unknown=True)
    if not structure.config.get("entry"):
        project.entry = structure.rel(structure.entry)  # type: ignore[arg-type]
    if project.entry_path.resolve() != structure.entry:
        # Config pointed somewhere unusable — fall back to detected entry.
        if structure.entry is not None:
            project.entry = structure.rel(structure.entry)
    if structure.config.get("duration") and isinstance(structure.config["duration"], (int, float)):
        project.set_duration(float(structure.config["duration"]), "project")

    if project.duration_source != "project" or not project.scenes:
        detected, source, scenes = _detect_duration(structure.root, structure.entry, structure.files)  # type: ignore[arg-type]
        if project.duration_source != "project" and detected:
            project.set_duration(detected, "detected")
        if scenes and not project.scenes:
            project.scenes = scenes
            project.scenes_source = "detected"

    if not project.is_valid():
        raise ProjectImportError(f"Entry file not found: {project.entry}")
    if project.editable_scene_objects:
        _load_scene_document(project)
    project.ensure_scenes()
    log.info(
        "Imported %s (entry=%s, %sx%s@%sfps, %.2fs)", project.root.name, project.entry,
        project.width, project.height, project.fps, project.duration,
    )
    return project


def _load_scene_document(project: MotionForgeProject) -> None:
    """Validate the editable scene document of an Editable Scene Objects project."""
    from core.scene_objects import load_document, scene_map, validate_document

    document = load_document(project.scene_doc_path)
    if not isinstance(document, dict):
        project.scene_validation = [
            f"Editable Scene Objects project is missing {project.scene_doc_path.name}"]
        return
    problems = validate_document(document)
    project.scene_validation = problems
    if problems:
        return
    # Auto Motion Graphics: caption objects are identifiable by their id prefix
    # even after the runtime's normalised save (it keeps only rendered keys).
    for scene in document.get("scenes", []):
        for obj in scene.get("objects") or []:
            if str(obj.get("id", "")).startswith("caption_"):
                obj["caption"] = True
    canvas = document.get("canvas") or {}
    if canvas.get("width") and canvas.get("height"):
        project.source_width, project.source_height = int(canvas["width"]), int(canvas["height"])
    if document.get("duration"):
        project.set_duration(float(document["duration"]), "scene-document")
    scenes = scene_map(document)
    if scenes:
        project.scenes = [
            Scene(name=item["name"], start=float(item["start"]),
                  duration=float(item["duration"]))
            for item in scenes
        ]
        project.scenes_source = "scene-document"


def validate_project(project: MotionForgeProject) -> List[str]:
    """Return human readable problems/warnings for the project."""
    issues: List[str] = []
    if not project.root.is_dir():
        issues.append(f"Project folder is missing: {project.root}")
        return issues
    if not project.is_valid():
        issues.append(f"Entry file not found: {project.entry}")
        return issues
    for problem in getattr(project, "scene_validation", []) or []:
        issues.append(f"Scene document: {problem}")
    # Auto Motion Graphics: a project whose narration audio disappeared cannot be
    # exported with its original voiceover any more.
    media = getattr(project, "media", None) or {}
    if isinstance(media, dict) and media.get("narration_audio"):
        if not (project.root / str(media["narration_audio"])).is_file():
            issues.append(f"Missing narration audio: {media['narration_audio']}")
    if isinstance(media, dict) and media.get("source_video"):
        if not (project.root / str(media["source_video"])).is_file():
            issues.append(f"Missing source video: {media['source_video']}")
    # AI asset-aware generation: detect uploaded assets whose files disappeared
    # (e.g. the project was moved without its assets folder).
    registry_raw = _read_config(project.root).get("ai_assets")
    if isinstance(registry_raw, list) and registry_raw:
        for entry in registry_raw:
            if isinstance(entry, dict) and entry.get("filename"):
                if not (project.root / entry["filename"]).is_file():
                    issues.append(f"Missing project asset: {entry['filename']}")
    files = scan_folder(project.root)
    local, remote = extract_dependencies(project.root, project.entry_path)
    if local:
        issues.append("Missing local references: " + ", ".join(local[:12]) + ("…" if len(local) > 12 else ""))
    if remote:
        issues.append("Remote/external dependencies: " + ", ".join(remote[:8]) + ("…" if len(remote) > 8 else ""))
    blank_sizes = [f for f in files if f.stat().st_size == 0]
    if blank_sizes:
        issues.append(f"{len(blank_sizes)} zero-byte file(s) found (e.g. {blank_sizes[0].name})")
    return issues
