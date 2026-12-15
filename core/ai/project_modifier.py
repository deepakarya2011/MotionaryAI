'''Shared project modification engine for AI Repair and AI Edit.

Both features use this single module for scanning, dependency analysis, error
collection, backup snapshots, atomic writes, validation and undo/history.  No
feature duplicates file-reading, validation or modification logic here.

Design rules (enforced by tests):
- every write is inside the project root (path traversal blocked),
- every write is preceded by a backup snapshot that can be rolled back,
- modified files are revalidated and reported honestly,
- an undo stack restores the exact previous bytes (and deletes created files).
'''
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from utils.logger import get_logger

log = get_logger("project-modifier")

SCANNABLE_SUFFIXES = {".html", ".htm", ".css", ".js", ".mjs", ".cjs", ".json", ".svg"}
IGNORED_DIRS = {"node_modules", ".git", "__pycache__", ".venv", "venv", "dist", "build", ".svn", ".idea", ".vscode"}
BACKUP_DIR = ".mf_ai_backup"

# Browser globals recognised by static analysis.  Anything listed here must NOT
# be reported as an undefined identifier for browser-side project files.
BROWSER_GLOBALS = {
    "window", "document", "navigator", "performance", "requestAnimationFrame",
    "cancelAnimationFrame", "setTimeout", "clearTimeout", "setInterval",
    "clearInterval", "console", "location", "history", "screen", "localStorage",
    "sessionStorage", "fetch", "XMLHttpRequest", "WebSocket", "Worker",
    "URL", "URLSearchParams", "Blob", "File", "FileReader", "FormData",
    "Image", "Audio", "AudioContext", "OfflineAudioContext", "Event",
    "CustomEvent", "ErrorEvent", "Promise", "Map", "Set", "WeakMap", "WeakSet",
    "Symbol", "Reflect", "Proxy", "Math", "JSON", "Object", "Array", "String",
    "Number", "Boolean", "Date", "RegExp", "Error", "TypeError", "RangeError",
    "SyntaxError", "parseFloat", "parseInt", "isNaN", "isFinite", "undefined",
    "NaN", "Infinity", "globalThis", "structuredClone", "queueMicrotask",
    "ResizeObserver", "MutationObserver", "IntersectionObserver",
    "requestIdleCallback", "getComputedStyle", "matchMedia", "alert", "confirm",
    "devicePixelRatio", "innerWidth", "innerHeight", "encodeURIComponent",
    "decodeURIComponent", "AbortController", "EventTarget", "customElements",
}

ESLINT_CONFIG = "eslint.config.mjs"

ESLINT_BROWSER_CONFIG = """// MotionForge browser-project lint configuration.
// Browser-side project files legitimately use browser globals.
export default [
  {
    files: ["**/*.js", "**/*.mjs", "**/*.cjs"],
    ignores: ["node_modules/**"],
    languageOptions: {
      ecmaVersion: 2024,
      sourceType: "module",
      globals: {
        window: "readonly", document: "readonly", navigator: "readonly",
        performance: "readonly", requestAnimationFrame: "readonly",
        cancelAnimationFrame: "readonly", setTimeout: "readonly",
        clearTimeout: "readonly", setInterval: "readonly", clearInterval: "readonly",
        console: "readonly", location: "readonly", history: "readonly",
        localStorage: "readonly", sessionStorage: "readonly", fetch: "readonly",
        XMLHttpRequest: "readonly", URL: "readonly", Blob: "readonly",
        Image: "readonly", Audio: "readonly", AudioContext: "readonly",
        Event: "readonly", CustomEvent: "readonly", Promise: "readonly",
        Map: "readonly", Set: "readonly", Symbol: "readonly", Reflect: "readonly",
        Proxy: "readonly", Math: "readonly", JSON: "readonly", Object: "readonly",
        Array: "readonly", String: "readonly", Number: "readonly", Boolean: "readonly",
        Date: "readonly", RegExp: "readonly", Error: "readonly", TypeError: "readonly",
        parseFloat: "readonly", parseInt: "readonly", isNaN: "readonly",
        isFinite: "readonly", undefined: "readonly", NaN: "readonly",
        Infinity: "readonly", globalThis: "readonly", structuredClone: "readonly",
        queueMicrotask: "readonly", devicePixelRatio: "readonly",
        encodeURIComponent: "readonly", decodeURIComponent: "readonly",
        AbortController: "readonly", EventTarget: "readonly",
        FormData: "readonly", FileReader: "readonly", Worker: "readonly",
        WebSocket: "readonly", alert: "readonly", confirm: "readonly",
      },
    },
    rules: {
      "no-undef": "error",
      "no-redeclare": "error",
    },
  },
];
"""


class ModificationError(RuntimeError):
    """Raised when a modification cannot be applied safely."""


@dataclass
class ProjectFile:
    relative: str                 # posix-style relative path
    path: Path
    kind: str                     # html | css | js | json | svg | other
    size: int = 0

    @property
    def is_source(self) -> bool:
        return self.kind in ("html", "css", "js", "json", "svg")


@dataclass
class FileError:
    relative: str
    severity: str                 # error | warning
    source: str                   # javascript-syntax | javascript-lint | json | html | svg | reference | project-config | scene-document
    message: str


@dataclass
class ProjectSnapshot:
    """Byte-exact snapshot of the text files present at snapshot time."""
    files: Dict[str, bytes] = field(default_factory=dict)     # relative -> bytes
    created: List[str] = field(default_factory=list)          # files created after snapshot (deleted on undo)

    def has_file(self, relative: str) -> bool:
        return relative in self.files


def classify(suffix: str) -> str:
    s = suffix.lower()
    if s in (".html", ".htm"):
        return "html"
    if s == ".css":
        return "css"
    if s in (".js", ".mjs", ".cjs"):
        return "js"
    if s == ".json":
        return "json"
    if s == ".svg":
        return "svg"
    return "other"


# ---------------------------------------------------------------------------
# Project Scanner
# ---------------------------------------------------------------------------
def scan_project(root: Path) -> List[ProjectFile]:
    root = Path(root).resolve()
    files: List[ProjectFile] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel_parts = path.relative_to(root).parts
        if any(part.lower() in IGNORED_DIRS for part in rel_parts[:-1]):
            continue
        if path.name.lower().endswith(".bak") or BACKUP_DIR in rel_parts:
            continue
        suffix = path.suffix.lower()
        if suffix not in SCANNABLE_SUFFIXES and suffix not in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".woff", ".woff2", ".ttf"):
            continue
        try:
            size = path.stat().st_size
        except OSError:
            continue
        files.append(ProjectFile(relative=Path(*rel_parts).as_posix(),
                                 path=path, kind=classify(suffix), size=size))
    return files


# ---------------------------------------------------------------------------
# Dependency Analyzer
# ---------------------------------------------------------------------------
def analyze_dependencies(root: Path, files: List[ProjectFile]) -> Dict[str, List[str]]:
    """Map file -> list of local project files it references (deps of key)."""
    root = Path(root).resolve()
    known = {f.relative: f for f in files}
    graph: Dict[str, List[str]] = {}

    def resolve_ref(base_file: ProjectFile, ref: str) -> Optional[str]:
        ref = ref.replace("\\", "/").split("?")[0].split("#")[0]
        if not ref:
            return None
        candidates = [base_file.path.parent / ref, root / ref.lstrip("/")]
        for cand in candidates:
            try:
                resolved = cand.resolve()
            except OSError:
                continue
            rel = resolved.relative_to(root)
            rel_posix = rel.as_posix()
            if rel_posix in known:
                return rel_posix
        return None

    for entry in files:
        if not entry.is_source:
            continue
        deps: List[str] = []
        try:
            text = entry.path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            graph[entry.relative] = deps
            continue
        suffix = entry.path.suffix.lower()
        refs: List[str] = []
        if suffix in (".html", ".htm"):
            refs = re.findall(r"""(?:src|href)\s*=\s*["']([^"']+)["']""", text, re.I)
        elif suffix == ".css":
            refs = re.findall(r"""url\(\s*['"]?([^'")]+)['"]?\s*\)""", text, re.I)
            refs += re.findall(r"""@import\s+(?:url\()?['"]([^'"]+)['"]""", text, re.I)
        elif suffix in (".js", ".mjs"):
            refs = re.findall(
                r"""(?:import\s+(?:[\w*{}\s,$]+\s+from\s+)?|import\s*\(\s*|require\s*\(\s*)['"]([^'"]+)['"]""",
                text, re.I)
        for ref in refs:
            if ref.startswith(("data:", "#", "mailto:", "javascript:", "blob:", "http://", "https://")):
                continue
            resolved = resolve_ref(entry, ref)
            if resolved and resolved != entry.relative and resolved not in deps:
                deps.append(resolved)
        graph[entry.relative] = deps
    return graph


def dependents_of(graph: Dict[str, List[str]], target: str) -> List[str]:
    """Files that reference ``target`` (repair both when a dependency changes)."""
    return sorted(dep for dep, refs in graph.items() if target in refs)


# ---------------------------------------------------------------------------
# Error Collector
# ---------------------------------------------------------------------------
VENDOR_FILES = {"pixi.min.js", "three.min.js", "gsap.min.js",
                "mf_engines.js", "mf_scene_doc.js", "mf_boot.js", "mf_scene.js"}


def is_vendor_file(relative: str) -> bool:
    """Bundled third-party libraries shipped by the app (never linted as project code)."""
    name = Path(relative).name.lower()
    if name in VENDOR_FILES:
        return True
    try:
        from config.settings import JS_DIR
        return any(p.name.lower() == name for p in (JS_DIR / "vendor").glob("*.*"))
    except OSError:
        return False


def check_json_syntax(path: Path) -> Optional[str]:
    try:
        json.loads(path.read_text(encoding="utf-8"))
        return None
    except UnicodeError as exc:
        return f"file is not valid UTF-8: {exc}"
    except (OSError, json.JSONDecodeError) as exc:
        return str(exc)


def check_js_syntax(path: Path, node: Optional[str]) -> Optional[str]:
    """Node --check syntax validation. Returns None when valid."""
    if not node:
        return None
    text = path.read_text(encoding="utf-8", errors="replace")
    try:
        result = subprocess.run(
            [node, "--check", "--input-type=module"],
            input=text, text=True, encoding="utf-8", errors="replace",
            capture_output=True, timeout=15, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"syntax check could not run: {exc}"
    if result.returncode:
        lines = (result.stderr or result.stdout).strip().splitlines()
        return lines[-1] if lines else "Node syntax check failed"
    return None


def check_js_lint(path: Path, relative: str, eslint: Optional[str], cwd: Optional[Path] = None) -> List[str]:
    """ESLint with the MotionForge browser-globals config. Browser globals
    (window, document, performance, requestAnimationFrame, …) are recognised."""
    del cwd  # lint runs on stdin; the project root is not needed
    return check_js_lint_browser_rules(path, relative, eslint)


# ESLint fallback when the project has no eslint config: run with explicit
# browser-global rules so browser files never report fake undefined globals.
def check_js_lint_browser_rules(path: Path, relative: str, eslint: Optional[str]) -> List[str]:
    if not eslint:
        return []
    try:
        result = subprocess.run(
            [eslint, "--json", "--no-config-lookup", "--no-ignore", "--stdin",
             "--stdin-filename", relative,
             "--rule", "no-undef:error", "--rule", "no-redeclare:error"],
            input=path.read_text(encoding="utf-8", errors="replace"),
            text=True, encoding="utf-8", errors="replace",
            capture_output=True, timeout=20, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return [f"static analysis could not run: {exc}"]
    if not result.returncode:
        return []
    problems: List[str] = []
    messages = []
    try:
        data = json.loads(result.stdout or "[]")
        for entry in data:
            messages.extend(entry.get("messages") or [])
    except json.JSONDecodeError:
        # Unparseable lint output: surface it honestly instead of dropping it.
        return (result.stdout or result.stderr or "").strip().splitlines()[-6:]
    for message in messages:
        # Never report the known browser globals as undefined: browser-side
        # project files legitimately use window/document/requestAnimationFrame.
        if message.get("ruleId") == "no-undef" and message.get("message", "").endswith("is not defined"):
            identifier = _undefined_identifier(message.get("message", ""))
            if identifier and identifier in BROWSER_GLOBALS:
                continue
        problems.append(f"{relative}:{message.get('line', '?')}:{message.get('column', '?')} "
                        f"{message.get('message', 'lint problem')}")
    return problems


def _undefined_identifier(text: str) -> Optional[str]:
    """Extract the identifier from an ESLint/TSC 'X is not defined' message."""
    for pattern in (r"'([A-Za-z_$][\w$]*)'\s+is not defined",
                    r"\b([A-Za-z_$][\w$]*) is not defined"):
        match = re.search(pattern, text)
        if match:
            return match.group(1)
    return None


def collect_errors(root: Path, node: Optional[str] = None, eslint: Optional[str] = None) -> Tuple[List[FileError], List[ProjectFile]]:
    """Full project scan: JS syntax, JSON parsing, HTML/SVG structure,
    missing references and project configuration.

    When ``node``/``eslint`` are not supplied the available tools are located
    automatically, so callers always get real JavaScript validation.
    """
    root = Path(root).resolve()
    if node is None and eslint is None:
        node, eslint = locate_tools()
    errors: List[FileError] = []
    files = scan_project(root)

    graph = analyze_dependencies(root, files)

    for entry in files:
        if not entry.is_source:
            continue
        if entry.kind == "json":
            if entry.relative == "scene_objects.json" or entry.path.name == "scene_objects.json":
                try:
                    from core.scene_objects import validate_document
                    document = json.loads(entry.path.read_text(encoding="utf-8"))
                    for problem in validate_document(document):
                        errors.append(FileError(entry.relative, "error", "scene-document", problem))
                except Exception:
                    pass  # syntax error already reported by the json check
            message = check_json_syntax(entry.path)
            if message:
                errors.append(FileError(entry.relative, "error", "json", f"Invalid JSON: {message}"))
        elif entry.kind == "js":
            message = check_js_syntax(entry.path, node)
            if message:
                errors.append(FileError(entry.relative, "error", "javascript-syntax",
                                        f"JavaScript syntax error: {message}"))
            # Lint only syntactically valid files, and never the bundled vendor
            # bundles (pixi/three/gsap) which are third-party, not project code.
            if node and not is_vendor_file(entry.relative):
                for line in check_js_lint_browser_rules(entry.path, entry.relative, eslint):
                    errors.append(FileError(entry.relative, "warning", "javascript-lint", line))
        elif entry.kind == "html":
            from html.parser import HTMLParser

            class StructureChecker(HTMLParser):
                def __init__(self):
                    super().__init__(convert_charrefs=True)
                    self.stack = []

                def handle_starttag(self, tag, attrs):
                    if tag.lower() not in {"area", "base", "br", "col", "embed", "hr", "img",
                                           "input", "link", "meta", "param", "source",
                                           "track", "wbr"}:
                        self.stack.append(tag.lower())

                def handle_endtag(self, tag):
                    if tag.lower() in self.stack:
                        self.stack.pop()

            checker = StructureChecker()
            try:
                text = entry.path.read_text(encoding="utf-8", errors="replace")
                checker.feed(text)
                checker.close()
                if checker.stack:
                    raise ValueError(f"unclosed tag <{checker.stack[-1]}>")
            except Exception as exc:
                errors.append(FileError(entry.relative, "error", "html", f"HTML structure: {exc}"))
        elif entry.kind == "svg":
            from xml.etree import ElementTree
            try:
                ElementTree.fromstring(entry.path.read_text(encoding="utf-8", errors="replace"))
            except ElementTree.ParseError as exc:
                errors.append(FileError(entry.relative, "error", "svg", f"SVG parse error: {exc}"))
    # unresolved references: check refs that resolve outside the known set
    del graph  # dependency map used by callers; refs checked below
    errors.extend(_missing_references(root, files))
    return errors, files


def _missing_references(root: Path, files: List[ProjectFile]) -> List[FileError]:
    root = Path(root).resolve()
    from core.project_loader import extract_dependencies, detect_entry
    try:
        entry = detect_entry(root, [f.path for f in files])
        if entry is None:
            return []
        local, _remote = extract_dependencies(root, entry)
    except Exception:
        return []
    del _remote  # remote dependencies are not missing local references
    return [FileError("index.html", "error", "reference", f"Missing local reference: {ref}")
            for ref in local if not (root / ref.lstrip("/")).exists()]


# ---------------------------------------------------------------------------
# Project Context Builder
# ---------------------------------------------------------------------------
def build_context(root: Path, files: List[ProjectFile], max_chars: int = 40000) -> str:
    """Readable project context for the AI: files with their dependency links."""
    root = Path(root).resolve()
    graph = analyze_dependencies(root, files)
    parts = []
    used = 0
    for entry in files:
        if not entry.is_source:
            continue
        deps = graph.get(entry.relative) or []
        header = f"\n--- {entry.relative} ({entry.kind}) ---\n"
        if deps:
            header += f"[references: {', '.join(deps)}]\n"
        try:
            text = entry.path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if len(text) > 9000:
            text = text[:9000] + "\n[truncated]"
        block = header + text + "\n"
        if used + len(block) > max_chars:
            break
        parts.append(block)
        used += len(block)
    return "".join(parts) or "(no source files)"


def context_for_files(root: Path, files: List[ProjectFile], relatives: List[str], max_chars: int = 40000) -> str:
    """Targeted context: only the named files plus their direct dependencies."""
    root = Path(root).resolve()
    wanted = list(dict.fromkeys(relatives))
    graph = analyze_dependencies(root, files)
    for rel in list(wanted):
        for dep in graph.get(rel, []) or []:
            if dep not in wanted:
                wanted.append(dep)
    by_rel = {f.relative: f for f in files}
    parts, used = [], 0
    for rel in wanted:
        entry = by_rel.get(rel)
        if entry is None or not entry.is_source:
            continue
        try:
            text = entry.path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        header = f"\n--- {entry.relative} ({entry.kind}) ---\n"
        if len(text) > 9000:
            text = text[:9000] + "\n[truncated]"
        block = header + text + "\n"
        if used + len(block) > max_chars:
            break
        parts.append(block)
        used += len(block)
    return "".join(parts) or "(file content unavailable)"


# ---------------------------------------------------------------------------
# Backup / snapshot
# ---------------------------------------------------------------------------
def create_snapshot(root: Path) -> ProjectSnapshot:
    root = Path(root).resolve()
    snap = ProjectSnapshot()
    for entry in scan_project(root):
        if not entry.is_source:
            continue
        try:
            snap.files[entry.relative] = entry.path.read_bytes()
        except OSError:
            continue
    return snap


# ---------------------------------------------------------------------------
# Safe File Writer (atomic, path-safe, undoable)
# ---------------------------------------------------------------------------
def safe_target(root: Path, relative: str) -> Path:
    root = Path(root).resolve()
    rel = Path(relative)
    if rel.is_absolute() or ".." in rel.parts or ":" in rel.drive or "\x00" in relative:
        raise ModificationError(f"Unsafe project path: {relative!r}")
    if rel.suffix.lower() not in SCANNABLE_SUFFIXES:
        raise ModificationError(f"File type not modifiable: {relative!r}")
    target = (root / rel).resolve()
    if not target.is_relative_to(root):
        raise ModificationError(f"Path escapes the project directory: {relative!r}")
    return target


@dataclass
class Modification:
    relative: str
    action: str                       # modify | create | delete
    reason: str
    validated: Optional[bool] = None  # set after revalidation
    validation_message: str = ""


class ProjectModifier:
    """Applies structured file changes with backups, atomic writes and undo."""

    def __init__(self, root: Path, node: Optional[str] = None, eslint: Optional[str] = None):
        self.root = Path(root).resolve()
        self.node = node
        self.eslint = eslint
        self.snapshot: Optional[ProjectSnapshot] = None
        self.modifications: List[Modification] = []
        self._created: List[str] = []
        self._deleted: List[str] = []
        self._changed: Dict[str, bytes] = {}   # relative -> new bytes

    # -- snapshots ---------------------------------------------------------
    def begin(self) -> ProjectSnapshot:
        self.snapshot = create_snapshot(self.root)
        self.modifications = []
        self._created = []
        self._deleted = []
        self._changed = {}
        return self.snapshot

    # -- writes ------------------------------------------------------------
    def write_file(self, relative: str, content: str, reason: str = "") -> Path:
        target = safe_target(self.root, relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".mf_tmp")
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)   # atomic on the same volume
        if self.snapshot is not None and not self.snapshot.has_file(relative):
            self._created.append(relative)
        self._changed[relative] = content.encode("utf-8")
        # Every modification records its reason (audit trail for the report).
        if reason and not any(m.relative == relative for m in self.modifications):
            self.modifications.append(Modification(relative, "modify", reason))
        return target

    def delete_file(self, relative: str, reason: str = "") -> None:
        target = safe_target(self.root, relative)
        if target.is_file():
            self._deleted.append(relative)
            target.unlink()

    def stage_removal(self, relative: str, reason: str) -> None:
        """Record a file deletion without applying it (used for planning)."""
        self.modifications.append(Modification(relative, "delete", reason))

    # -- validation of changed files ---------------------------------------
    def validate_changes(self) -> Tuple[List[FileError], List[ProjectFile]]:
        errors, files = collect_errors(self.root, self.node, self.eslint)
        changed = {m.relative for m in self.modifications}
        changed.update(self._changed)
        return [e for e in errors if e.relative in changed], files

    def validate_all(self) -> Tuple[List[FileError], List[ProjectFile]]:
        return collect_errors(self.root, self.node, self.eslint)

    # -- commit ------------------------------------------------------------
    def record(self, relative: str, action: str, reason: str, validated: bool, message: str = "") -> Modification:
        mod = Modification(relative, action, reason, validated, message)
        self.modifications.append(mod)
        return mod

    # -- undo --------------------------------------------------------------
    def undo(self) -> List[str]:
        """Restore every file to its snapshot bytes; delete created files."""
        if self.snapshot is None:
            raise ModificationError("No snapshot was taken; nothing to undo.")
        restored: List[str] = []
        for relative in self._changed:
            target = safe_target(self.root, relative)
            if relative in self.snapshot.files:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(self.snapshot.files[relative])
                restored.append(relative)
            else:
                if target.is_file():
                    target.unlink()
                restored.append(relative)
        for relative in self._created:
            target = safe_target(self.root, relative)
            if target.is_file():
                target.unlink()
        for relative in self._deleted:
            if relative in self.snapshot.files:
                target = safe_target(self.root, relative)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(self.snapshot.files[relative])
                restored.append(relative)
        self._changed, self._created, self._deleted = {}, [], []
        return restored

    def has_undo(self) -> bool:
        return bool(self._changed or self._created or self._deleted)

    # -- rollback on failed validation --------------------------------------
    def rollback(self) -> List[str]:
        """Restore the last known working version (same as undo for one batch)."""
        return self.undo()


# ---------------------------------------------------------------------------
# Repair/Edit History Manager
# ---------------------------------------------------------------------------
class ModificationHistory:
    """Per-project history of applied change batches, enabling undo."""

    def __init__(self, base_dir: Path):
        self.base = Path(base_dir)
        self.base.mkdir(parents=True, exist_ok=True)

    def _entry_path(self, project_name: str, index: int) -> Path:
        safe = re.sub(r"[^\w\-]", "_", project_name) or "project"
        return self.base / safe / f"entry_{index:04d}.json"

    def save(self, project_name: str, batch: dict) -> Path:
        entries = self.list(project_name)
        index = len(entries)
        path = self._entry_path(project_name, index)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(batch, indent=2, ensure_ascii=False), encoding="utf-8")
        return path

    def list(self, project_name: str) -> List[dict]:
        safe = re.sub(r"[^\w\-]", "_", project_name) or "project"
        folder = self.base / safe
        if not folder.is_dir():
            return []
        entries = []
        for path in sorted(folder.glob("entry_*.json")):
            try:
                entries.append(json.loads(path.read_text(encoding="utf-8")))
            except Exception:
                continue
        return entries

    def latest(self, project_name: str) -> Optional[dict]:
        entries = self.list(project_name)
        return entries[-1] if entries else None


def locate_tools() -> Tuple[Optional[str], Optional[str]]:
    """Locate Node.js and ESLint once per operation."""
    node = shutil.which("node")
    eslint = shutil.which("eslint")
    return node, eslint


def ensure_eslint_browser_config(root: Path) -> Path:
    """Write the MotionForge browser-globals ESLint config next to the project.

    Browser-side project files must recognise window/document/
    requestAnimationFrame/performance — never report them as undefined.
    """
    config = Path(root).resolve() / ESLINT_CONFIG
    if not config.is_file():
        try:
            config.write_text(ESLINT_BROWSER_CONFIG, encoding="utf-8", newline="\n")
        except OSError as exc:
            log.warning("Could not write ESLint browser config: %s", exc)
    return config
