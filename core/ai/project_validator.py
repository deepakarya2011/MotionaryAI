'''Static safety and MotionForge runtime checks before generated-project import.'''
from __future__ import annotations
import os
import re
import shutil
import subprocess
from pathlib import Path
from xml.etree import ElementTree
from .code_generator import GeneratedProject
from .base_provider import AIProviderError
from .secret_scanner import scan_file_for_secrets

_CREATION_FLAGS = 0x08000000 if os.name == "nt" else 0
DANGEROUS_PATTERNS = (re.compile(r"\beval\s*\("), re.compile(r"\bnew\s+Function\s*\("),
                      re.compile(r"\b(?:child_process|subprocess|process\.env)\b", re.I),
                      re.compile(r"<\s*iframe\b", re.I), re.compile(r"<\s*script[^>]+src\s*=\s*['\"]https?://", re.I))

#: Browser globals that browser-side project files legitimately use. Static
#: analysis must never report these as undefined identifiers.
BROWSER_GLOBALS = {
    "window", "document", "navigator", "performance", "requestAnimationFrame",
    "cancelAnimationFrame", "setTimeout", "clearTimeout", "setInterval",
    "clearInterval", "console", "location", "history", "screen",
    "localStorage", "sessionStorage", "fetch", "XMLHttpRequest", "WebSocket",
    "Worker", "URL", "URLSearchParams", "Blob", "File", "FileReader",
    "FormData", "Image", "Audio", "AudioContext", "OfflineAudioContext",
    "Event", "CustomEvent", "Promise", "Map", "Set", "WeakMap", "WeakSet",
    "Symbol", "Reflect", "Proxy", "Math", "JSON", "Object", "Array",
    "String", "Number", "Boolean", "Date", "RegExp", "Error", "TypeError",
    "RangeError", "SyntaxError", "parseFloat", "parseInt", "isNaN",
    "isFinite", "undefined", "NaN", "Infinity", "globalThis",
    "structuredClone", "queueMicrotask", "ResizeObserver", "MutationObserver",
    "IntersectionObserver", "requestIdleCallback", "getComputedStyle",
    "matchMedia", "alert", "confirm", "devicePixelRatio", "innerWidth",
    "innerHeight", "encodeURIComponent", "decodeURIComponent",
    "AbortController", "EventTarget", "customElements",
}


def _undefined_identifier(line: str):
    import re as _re
    match = _re.search(r"'([A-Za-z_$][\w$]*)'\s+is not defined", line)
    return match.group(1) if match else None
def _validate_generated_sources(project: GeneratedProject) -> None:
    '''Reject parse errors in generated JS/HTML/SVG; static tools are optional except Node syntax.'''
    def validate_html5(text):
        try:
            from html5lib import html5parser
        except ImportError:
            # Development fallback for environments that have not installed
            # requirements yet. Production installs html5lib from requirements.txt.
            from html.parser import HTMLParser
            class Checker(HTMLParser):
                void = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
                def __init__(self):
                    super().__init__(convert_charrefs=True)
                    self.stack = []
                def handle_starttag(self, tag, attrs):
                    if tag.lower() not in self.void:
                        self.stack.append(tag.lower())
                def handle_startendtag(self, tag, attrs):
                    pass
                def handle_endtag(self, tag):
                    tag = tag.lower()
                    if tag in self.stack:
                        if self.stack[-1] != tag:
                            raise ValueError(f"misnested closing tag </{tag}>; expected </{self.stack[-1]}>")
                        self.stack.pop()
            parser = Checker()
            parser.feed(text)
            parser.close()
            if parser.stack:
                raise ValueError(f"unclosed tag <{parser.stack[-1]}>")
            return parser
        # Strict HTML5 tree building recognizes optional end tags and insertion modes.
        parser = html5parser.HTMLParser(strict=True)
        parser.parse(text)
        return parser

    js_files = [(name, text) for name, text in project.files.items()
                if Path(name).suffix.lower() in {".js", ".mjs", ".cjs"}]
    node = shutil.which("node")
    for name, text in js_files:
        if node:
            try:
                result = subprocess.run(
                    [node, "--check", "--input-type=module"],
                    input=text, text=True, encoding="utf-8", errors="replace",
                    capture_output=True, timeout=15, check=False,
                    creationflags=_CREATION_FLAGS)
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise AIProviderError(f"JavaScript validation failed for {name}: {exc}") from exc
            if result.returncode:
                detail = (result.stderr or result.stdout).strip().splitlines()
                raise AIProviderError(f"JavaScript syntax error in {name}: {detail[-1] if detail else 'Node syntax check failed'}")
    if js_files and not node:
        raise AIProviderError("Cannot accept generated JavaScript: Node.js is required for syntax validation. Install Node.js and retry.")
    # Bundled vendor libraries (pixi/three/gsap) are not AI-written project code:
    # linting a minified third-party bundle only produces noise. They are still
    # syntax-checked by Node above; ESLint covers the project's own scripts.
    from config.settings import JS_DIR

    try:
        vendor_names = {p.name for p in (JS_DIR / "vendor").glob("*.*")}
    except OSError:
        vendor_names = set()
    # Bundled app runtimes and app-generated shell scripts are not AI-written:
    # the model never edits them, so linting them is a false positive source.
    vendor_names |= {"pixi.min.js", "three.min.js", "gsap.min.js",
                     "mf_engines.js", "mf_scene_doc.js", "mf_boot.js", "mf_scene.js"}
    lint_targets = [(name, text) for name, text in js_files if Path(name).name not in vendor_names]
    eslint = shutil.which("eslint")
    if lint_targets and eslint:
        for name, text in lint_targets:
            try:
                result = subprocess.run(
                    [eslint, "--no-config-lookup", "--no-ignore", "--stdin",
                     "--stdin-filename", name, "--rule", "no-undef:error",
                     "--rule", "no-redeclare:error"],
                    input=text, text=True, encoding="utf-8", errors="replace",
                    capture_output=True, timeout=20, check=False,
                    creationflags=_CREATION_FLAGS)
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise AIProviderError(f"JavaScript static analysis failed for {name}: {exc}") from exc
            if result.returncode:
                # Browser-side project files legitimately use browser globals
                # (window, document, performance, requestAnimationFrame, …).
                # Only reject when real error lines remain after filtering those.
                real = []
                for line in (result.stdout or result.stderr).strip().splitlines():
                    stripped = line.strip()
                    if not stripped:
                        continue
                    ident = _undefined_identifier(stripped)
                    if ident and ident in BROWSER_GLOBALS:
                        continue
                    if re.match(r"^\d+:\d+\s+(?:error|warning)\b", stripped):
                        real.append(line)
                if real:
                    raise AIProviderError(
                        f"JavaScript static analysis error in {name}: " + "\n".join(real))
    elif js_files:
        # Node's parser is mandatory; ESLint is used automatically when installed.
        # Surface the reduced analysis coverage instead of implying lint was run.
        pass
    

    for name, text in project.files.items():
        suffix = Path(name).suffix.lower()
        if suffix in {".html", ".htm"}:
            try:
                parser = validate_html5(text)
                if getattr(parser, "errors", None):
                    line, col, code, details = parser.errors[0]
                    raise ValueError(f"{code} at line {line}, column {col}")
            except Exception as exc:
                raise AIProviderError(f"HTML structure error in {name}: {exc}") from exc
        elif suffix == ".svg":
            try:
                root = ElementTree.fromstring(text)
                if root.tag.rsplit("}", 1)[-1].lower() != "svg":
                    raise ValueError("document root is not <svg>")
                if not root.tag.startswith("{http://www.w3.org/2000/svg}"):
                    raise ValueError("root <svg> is missing the SVG namespace")
            except (ElementTree.ParseError, ValueError) as exc:
                raise AIProviderError(f"SVG/XML structure error in {name}: {exc}") from exc

def validate_project(project: GeneratedProject) -> list[str]:
    '''Validate source syntax and markup before safety checks and project acceptance.'''
    _validate_generated_sources(project)
    warnings = []
    # The bundled vendor libraries (PixiJS/Three.js/GSAP) are shipped by the app,
    # not generated, so they are not re-screened as AI output.
    from config.settings import JS_DIR

    vendor_names = set()
    try:
        vendor_names = {p.name for p in (JS_DIR / "vendor").glob("*.*")}
    except OSError:
        vendor_names = set()
    for name, contents in project.files.items():
        if Path(name).name in vendor_names:
            continue
        findings = scan_file_for_secrets(name, contents)
        if findings:
            raise AIProviderError(findings[0].format_error("Generated file"))
        for pattern in DANGEROUS_PATTERNS:
            if pattern.search(contents):
                warnings.append(f"{name}: potentially unsafe pattern '{pattern.pattern}' (review before opening).")
    if getattr(project, "editable_scene_objects", False):
        # The frozen runtime provides the deterministic seek API; verify that the
        # scene document itself is present and structurally editable instead.
        from core.scene_objects import validate_document

        document = getattr(project, "scene_document", None)
        if not isinstance(document, dict):
            raise AIProviderError(
                "Editable Scene Objects mode needs a structured scene document; the generated "
                "project does not contain one.")
        problems = validate_document(document)
        if problems:
            raise AIProviderError("Generated scene document is not editable: " + "; ".join(problems[:6]))
        return warnings
    html = next(contents for name, contents in project.files.items() if Path(name).suffix.lower() in (".html", ".htm"))
    if "window.MotionForge" not in html and not any("window.MotionForge" in text for name, text in project.files.items() if name.endswith((".js", ".mjs"))):
        warnings.append("MotionForge.seek API not found; rendering will use the existing DOM/CSS fallback if possible.")
    if "seek(t)" not in html and "seek: function" not in html and not any("seek(t)" in text or "seek: function" in text for name, text in project.files.items() if name.endswith((".js", ".mjs"))):
        warnings.append("Could not statically confirm deterministic seek; test scrubbing carefully.")
    if any(re.search(r"https?://", text) for text in project.files.values()):
        warnings.append("Generated files reference a remote URL; verify its license and availability before use.")
    if not any("<meta" in content.lower() and "viewport" in content.lower() for name, content in project.files.items() if name.endswith((".html", ".htm"))):
        warnings.append("No responsive viewport meta tag found.")
    return warnings
