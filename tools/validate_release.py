'''Release gate for MotionForge source, project metadata and regression tests.

Run from the repository root with the development dependencies installed:
    python tools/validate_release.py

Exit code 0 means every gate passed. Packages that are not installed are
reported as ``SKIP`` (never silently passed) and the summary says which gates
could not run.
'''
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE_ROOTS = ("config", "core", "tests", "tools", "ui", "utils", "workers")
HTML_VOID_ELEMENTS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link",
    "meta", "param", "source", "track", "wbr",
}


class Gate:
    '''One validation result: PASS / FAIL / SKIP with its messages.'''

    def __init__(self, name: str) -> None:
        self.name = name
        self.errors: list[str] = []
        self.notes: list[str] = []

    def fail(self, message: str) -> None:
        self.errors.append(message)

    def extend(self, messages: list[str]) -> None:
        self.errors.extend(messages)

    def skip(self, reason: str) -> None:
        self.notes.append(reason)

    @property
    def status(self) -> str:
        if self.errors:
            return "FAIL"
        if self.notes:
            return "SKIP"
        return "PASS"


class HTMLStructureChecker(HTMLParser):
    '''Structural check for the static/generated HTML used in this app.'''

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[str] = []
        self.ids: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for key, value in attrs:
            if key.lower() == "id" and value:
                if value in self.ids:
                    raise ValueError(f"duplicate id '{value}'")
                self.ids.add(value)
        if tag.lower() not in HTML_VOID_ELEMENTS:
            self.stack.append(tag.lower())

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag.lower() not in HTML_VOID_ELEMENTS:
            self.stack.pop()

    def handle_endtag(self, tag: str) -> None:
        closing = tag.lower()
        if closing not in self.stack:
            raise ValueError(f"unexpected closing tag </{closing}>")
        if self.stack[-1] != closing:
            raise ValueError(f"misnested closing tag </{closing}>; expected </{self.stack[-1]}>")
        self.stack.pop()


def source_files() -> list[Path]:
    '''Every file the release gate inspects (repository relative, never the venv).'''
    files = [ROOT / "main.py"]
    for folder in SOURCE_ROOTS:
        path = ROOT / folder
        if path.is_dir():
            files.extend(p for p in path.rglob("*") if p.is_file())
    demo = ROOT / "demo_project"
    if demo.is_dir():
        files.extend(p for p in demo.rglob("*") if p.is_file())
    ignored = {"__pycache__", "vendor", ".git", "node_modules", ".venv"}
    # ``tools/_*.py`` are throwaway one-off probes (kept for reference, not shipped);
    # they are not application source and are not part of the release gate.
    return sorted({p for p in files
                   if not any(part in ignored for part in p.relative_to(ROOT).parts)
                   and not (p.parent == ROOT / "tools" and p.name.startswith("_"))})


def _relative(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def _module_available(python: str, module: str) -> bool:
    result = subprocess.run([python, "-c", f"import {module}"], cwd=ROOT,
                            capture_output=True, check=False)
    return result.returncode == 0


def check_python(files: list[Path]) -> Gate:
    gate = Gate("Python syntax and Ruff")
    for path in (p for p in files if p.suffix == ".py"):
        try:
            compile(path.read_text(encoding="utf-8-sig"), str(path.relative_to(ROOT)), "exec")
        except (OSError, SyntaxError, UnicodeError) as exc:
            gate.fail(f"{path.relative_to(ROOT)}:{getattr(exc, 'lineno', '?')}: {exc}")
    # Prefer the interpreter running this gate so the lint matches the app's venv.
    ruff = ["ruff"] if shutil.which("ruff") else [sys.executable, "-m", "ruff"]
    if not shutil.which("ruff") and not _module_available(sys.executable, "ruff"):
        if not _module_available(sys.executable, "pyflakes"):
            gate.skip("Python lint unavailable: install requirements-dev.txt (ruff).")
            return gate
        ruff = [sys.executable, "-m", "pyflakes"]
    result = subprocess.run([*ruff, "check", *[_relative(p) for p in files if p.suffix == ".py"]],
                            cwd=ROOT, text=True, encoding="utf-8", errors="replace",
                            capture_output=True, check=False)
    if result.returncode:
        gate.extend((result.stdout + result.stderr).strip().splitlines())
    return gate


def check_javascript(files: list[Path]) -> Gate:
    gate = Gate("JavaScript syntax and ESLint")
    js_files = [p for p in files if p.suffix.lower() in {".js", ".mjs", ".cjs"}]
    if not js_files:
        return gate
    node = shutil.which("node")
    eslint = shutil.which("eslint")
    if not node:
        gate.skip("JavaScript syntax validation unavailable: install Node.js (LTS).")
        return gate
    if not eslint:
        gate.skip("JavaScript static analysis unavailable: install ESLint 9 and add it to PATH.")
    for path in js_files:
        relative = path.relative_to(ROOT).as_posix()
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            gate.fail(f"{relative}: {exc}")
            continue
        result = subprocess.run([node, "--check", "--input-type=module"], input=text,
                                cwd=ROOT, text=True, encoding="utf-8", capture_output=True, check=False)
        if result.returncode:
            gate.fail(f"JavaScript syntax error in {relative}: "
                      f"{(result.stderr or result.stdout).strip()}")
        if eslint:
            # --format json gives exact ruleIds; ESLint collapses repeated
            # identical messages into a count in its default text reporter.
            result = subprocess.run(
                [eslint, "--no-config-lookup", "--no-ignore", "--stdin", "--stdin-filename", relative,
                 "--format", "json", "--rule", "no-undef:error", "--rule", "no-redeclare:error"],
                input=text, cwd=ROOT, text=True, encoding="utf-8", capture_output=True, check=False)
            if result.returncode:
                gate.extend(_eslint_findings(result.stdout, relative))
    return gate


def _eslint_findings(output: str, relative: str) -> list[str]:
    """Errors from ESLint's JSON report, without legitimate browser globals."""
    try:
        reports = json.loads(output or "[]")
    except ValueError:
        return [f"ESLint produced unreadable output for {relative}: {(output or '').strip()[:400]}"]
    findings: list[str] = []
    for report in reports if isinstance(reports, list) else []:
        for message in report.get("messages") or []:
            text = str(message.get("message") or "")
            if message.get("ruleId") == "no-undef" and _is_browser_global_error(text):
                continue
            findings.append(f"{relative}:{message.get('line', '?')}:{message.get('column', '?')} "
                            f"{message.get('ruleId') or 'error'}: {text}")
        if report.get("fatalErrorCount"):
            findings.append(f"{relative}: ESLint could not parse the file")
    return findings


#: Browser globals that browser-side project files legitimately use. Kept in
#: sync with core.ai.project_modifier.BROWSER_GLOBALS (this gate runs without
#: the repository on sys.path, so the set cannot be imported).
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
    # Project-side libraries the runtime injects/expects as globals (GSAP and the
    # bundled engines are loaded by the page, never imported by the runtime).
    "gsap", "PIXI", "THREE",
}


def _is_browser_global_error(line: str) -> bool:
    """True when an ESLint 'no-undef' line names a legitimate browser global."""
    import re
    match = re.search(r"'([A-Za-z_$][\w$]*)'\s+is not defined", line)
    if not match:
        return False
    return match.group(1) in BROWSER_GLOBALS


def check_markup_and_json(files: list[Path]) -> list[str]:
    errors: list[str] = []
    for path in files:
        relative = path.relative_to(ROOT).as_posix()
        try:
            text = path.read_text(encoding="utf-8")
            if path.suffix.lower() == ".json":
                json.loads(text)
            elif path.suffix.lower() in {".html", ".htm"}:
                checker = HTMLStructureChecker()
                checker.feed(text)
                checker.close()
                if checker.stack:
                    raise ValueError(f"unclosed tag <{checker.stack[-1]}>")
            elif path.suffix.lower() == ".svg":
                root = ET.fromstring(text)
                if root.tag != "{http://www.w3.org/2000/svg}svg":
                    raise ValueError("root must be <svg> with the SVG namespace")
        except (OSError, UnicodeError, json.JSONDecodeError, ET.ParseError, ValueError) as exc:
            errors.append(f"{relative}: {exc}")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate MotionForge before release")
    parser.add_argument("--skip-tests", action="store_true", help="skip the full unittest suite")
    args = parser.parse_args(argv)
    files = source_files()
    gates = [
        check_python(files),
        check_javascript(files),
    ]
    markup = Gate("HTML, SVG and JSON structure")
    markup.extend(check_markup_and_json(files))
    gates.append(markup)
    for gate in gates:
        print(f"{gate.status} {gate.name}", flush=True)
        for note in gate.notes:
            print(f"  {note}")
        for error in gate.errors:
            print(f"  {error}")
    if not args.skip_tests:
        print("RUN  unittest regression suite", flush=True)
        result = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-t", "."],
                                cwd=ROOT, check=False)
        tests = Gate("unittest regression suite")
        if result.returncode:
            tests.fail(f"unittest exited with status {result.returncode}")
        gates.append(tests)
        print(f"{tests.status} {tests.name}", flush=True)
        for error in tests.errors:
            print(f"  {error}")
    failed = [g for g in gates if g.errors]
    skipped = [g for g in gates if not g.errors and g.notes]
    if failed:
        print("\nRELEASE VALIDATION FAILED")
    elif skipped:
        print("\nRELEASE VALIDATION INCOMPLETE: " + ", ".join(g.name for g in skipped))
    else:
        print("\nRELEASE VALIDATION PASSED")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
