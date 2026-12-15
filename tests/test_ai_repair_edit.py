"""End-to-end tests for the shared AI project modification engine.

These tests exercise the REAL file modification + validation pipeline with a
fake AI provider (only the network call is faked). Temporary test projects are
used throughout; nothing touches the user's projects.
"""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from core.ai import repair_engine
from core.ai.project_modifier import (
    BROWSER_GLOBALS,
    ModificationError,
    ProjectModifier,
    collect_errors,
    create_snapshot,
    safe_target,
)
from core.ai.repair_engine import RepairEditEngine

BROWSER_PROJECT_JS = """const el = document.getElementById('t');
window.addEventListener('resize', () => performance.now());
requestAnimationFrame(() => { el.textContent = 'ok'; });
window.MotionForge = { duration: 5, seek: function (t) { el.dataset.t = t; } };
"""

INDEX_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<link rel="stylesheet" href="styles.css">
</head><body><h1 id="t">Hello</h1>
<script src="animation.js"></script>
</body></html>
"""


def make_project(root: Path, js: str = BROWSER_PROJECT_JS,
                 config: dict | None = None, extra: dict | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "index.html").write_text(INDEX_HTML, encoding="utf-8")
    (root / "styles.css").write_text("h1{color:#fff}", encoding="utf-8")
    (root / "animation.js").write_text(js, encoding="utf-8")
    (root / "scenes.json").write_text(json.dumps({"scenes": [{"name": "Intro"}]}), encoding="utf-8")
    cfg = {"project_name": root.name, "entry": "index.html", "width": 640, "height": 360,
           "fps": 30, "duration": 5}
    if config:
        cfg.update(config)
    (root / "motionforge.json").write_text(json.dumps(cfg), encoding="utf-8")
    for name, text in (extra or {}).items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return root


class FakeAI:
    """Stand-in for AIManager.generate: returns scripted replies in order."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def generate(self, provider, model, system_prompt, user_prompt, *args, **kwargs):
        self.calls.append((system_prompt, user_prompt))
        if not self.replies:
            raise AssertionError("FakeAI ran out of replies")
        reply = self.replies.pop(0)
        return reply() if callable(reply) else reply


def repair_reply(changes):
    return json.dumps({"repairs": changes, "analysis": "root cause found"})


def edit_reply(changes):
    return json.dumps({"edits": changes, "summary": "applied edit"})


class TestSharedEngine(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = make_project(self.tmp / "project")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def engine(self, ai):
        return RepairEditEngine(self.root, ai, "Fake", "fake-model", "key")

    # ------------------------------------------------------------------
    def test_browser_globals_are_not_reported_as_errors(self):
        errors, files = collect_errors(self.root)
        self.assertTrue(files)
        js_errors = [e for e in errors if e.relative == "animation.js"]
        self.assertEqual(js_errors, [], f"browser globals flagged: {js_errors}")
        for name in ("document", "window", "performance", "requestAnimationFrame"):
            self.assertIn(name, BROWSER_GLOBALS)

    def test_repair_javascript_syntax_error(self):
        (self.root / "animation.js").write_text("function broken( { \n", encoding="utf-8")
        errors, _ = collect_errors(self.root)
        self.assertTrue(any(e.source == "javascript-syntax" and e.relative == "animation.js"
                            for e in errors))
        ai = FakeAI([repair_reply([{"file": "animation.js", "action": "modify",
                                    "content": BROWSER_PROJECT_JS,
                                    "reason": "restore valid function body"}])])
        result = self.engine(ai).repair()
        self.assertTrue(result.ok, result.report)
        self.assertEqual((self.root / "animation.js").read_text(encoding="utf-8"), BROWSER_PROJECT_JS)
        self.assertGreaterEqual(result.errors_found, 1)
        self.assertIn("AI Repair Report", result.report)
        errors, _ = collect_errors(self.root)
        self.assertFalse([e for e in errors if e.severity == "error"])

    def test_repair_malformed_json(self):
        (self.root / "scenes.json").write_text('{"scenes": [', encoding="utf-8")
        errors, _ = collect_errors(self.root)
        self.assertTrue(any(e.source == "json" for e in errors))
        ai = FakeAI([repair_reply([{"file": "scenes.json", "action": "modify",
                                    "content": '{"scenes":[{"name":"Intro"}]}',
                                    "reason": "close the JSON object"}])])
        result = self.engine(ai).repair()
        self.assertTrue(result.ok, result.report)
        json.loads((self.root / "scenes.json").read_text(encoding="utf-8"))

    def test_repair_missing_file_reference(self):
        (self.root / "index.html").write_text(
            INDEX_HTML.replace("animation.js", "missing.js"), encoding="utf-8")
        errors, _ = collect_errors(self.root)
        self.assertTrue(any(e.source == "reference" and "missing.js" in e.message for e in errors))
        ai = FakeAI([repair_reply([{"file": "index.html", "action": "modify",
                                    "content": INDEX_HTML,
                                    "reason": "point the script tag back to animation.js"}])])
        result = self.engine(ai).repair()
        self.assertTrue(result.ok, result.report)
        errors, _ = collect_errors(self.root)
        self.assertFalse([e for e in errors if e.source == "reference"])

    def test_automatic_correction_loop_is_bounded(self):
        (self.root / "animation.js").write_text("function broken( {", encoding="utf-8")
        bad = "function stillBroken( {"
        ai = FakeAI([
            repair_reply([{"file": "animation.js", "action": "modify",
                           "content": bad, "reason": "attempt"}]),
            repair_reply([{"file": "animation.js", "action": "modify",
                           "content": bad, "reason": "retry"}]),
            repair_reply([{"file": "animation.js", "action": "modify",
                           "content": bad, "reason": "retry"}]),
            repair_reply([{"file": "animation.js", "action": "modify",
                           "content": bad, "reason": "retry"}]),
        ])
        result = self.engine(ai).repair()
        self.assertFalse(result.ok)
        self.assertLessEqual(len(ai.calls), 1 + repair_engine.MAX_REPAIR_ATTEMPTS)
        self.assertGreaterEqual(result.files_still_failing, 1)

    # ------------------------------------------------------------------
    def test_edit_text_object_and_center_title(self):
        ai = FakeAI([edit_reply([{"file": "index.html", "action": "modify",
                                  "content": INDEX_HTML.replace(
                                      "<h1 id=\"t\">Hello</h1>",
                                      "<h1 id=\"t\" style=\"text-align:center\">Hello</h1>"),
                                  "reason": "centre the main title"}])])
        original_css = (self.root / "styles.css").read_text(encoding="utf-8")
        result = self.engine(ai).edit("centre the main title")
        self.assertTrue(result.ok, result.report)
        self.assertIn("text-align:center", (self.root / "index.html").read_text(encoding="utf-8"))
        # unrelated file preserved byte for byte
        self.assertEqual((self.root / "styles.css").read_text(encoding="utf-8"), original_css)

    def test_remove_unnecessary_scene_object(self):
        extra = "const hint = document.createElement('p'); hint.textContent = 'extra'; document.body.appendChild(hint);\n"
        js = BROWSER_PROJECT_JS + extra
        (self.root / "animation.js").write_text(js, encoding="utf-8")
        ai = FakeAI([edit_reply([{"file": "animation.js", "action": "modify",
                                  "content": BROWSER_PROJECT_JS,
                                  "reason": "remove the unnecessary hint element"}])])
        result = self.engine(ai).edit("remove the extra text object")
        self.assertTrue(result.ok, result.report)
        self.assertNotIn("hint", (self.root / "animation.js").read_text(encoding="utf-8"))

    def test_change_existing_animation_property(self):
        ai = FakeAI([edit_reply([{"file": "animation.js", "action": "modify",
                                  "content": BROWSER_PROJECT_JS.replace(
                                      "duration: 5", "duration: 8"),
                                  "reason": "extend duration"}])])
        result = self.engine(ai).edit("make the animation 8 seconds")
        self.assertTrue(result.ok, result.report)
        self.assertIn("duration: 8", (self.root / "animation.js").read_text(encoding="utf-8"))

    def test_edit_preserves_unrelated_project_files(self):
        untouched = {p.name: p.read_bytes() for p in self.root.iterdir() if p.is_file()}
        ai = FakeAI([edit_reply([{"file": "index.html", "action": "modify",
                                  "content": INDEX_HTML, "reason": "no-op"}])])
        self.engine(ai).edit("do nothing visible")
        for name in ("styles.css", "scenes.json", "motionforge.json"):
            self.assertEqual((self.root / name).read_bytes(), untouched[name])

    # ------------------------------------------------------------------
    def test_backup_and_undo(self):
        original_js = (self.root / "animation.js").read_text(encoding="utf-8")
        ai = FakeAI([edit_reply([{"file": "animation.js", "action": "modify",
                                  "content": "window.MotionForge={};",
                                  "reason": "change"},
                                 {"file": "new_file.js", "action": "create",
                                  "content": "const a = 1;", "reason": "add"}])])
        result = self.engine(ai).edit("replace animation")
        self.assertTrue(result.ok, result.report)
        self.assertTrue((self.root / "new_file.js").is_file())
        restored = result.engine.undo()
        self.assertEqual((self.root / "animation.js").read_text(encoding="utf-8"), original_js)
        self.assertFalse((self.root / "new_file.js").exists())
        self.assertTrue(restored)

    def test_failed_repair_rollback(self):
        original = (self.root / "animation.js").read_text(encoding="utf-8")
        modifier = ProjectModifier(self.root)
        modifier.begin()
        modifier.write_file("animation.js", "this is not valid js (", "bad patch")
        modifier.rollback()
        self.assertEqual((self.root / "animation.js").read_text(encoding="utf-8"), original)

    def test_path_traversal_blocked(self):
        with self.assertRaises(ModificationError):
            safe_target(self.root, "../escape.js")
        with self.assertRaises(ModificationError):
            safe_target(self.root, "C:/Windows/system32/evil.js")

    def test_snapshot_captures_bytes(self):
        snap = create_snapshot(self.root)
        self.assertIn("index.html", snap.files)
        self.assertEqual(snap.files["index.html"], (self.root / "index.html").read_bytes())

    # ------------------------------------------------------------------
    def test_validation_after_ai_edit_reports_remaining_errors(self):
        ai = FakeAI([edit_reply([{"file": "animation.js", "action": "modify",
                                  "content": "function oops( {",
                                  "reason": "introduces an error"}])])
        result = self.engine(ai).edit("break the animation")
        self.assertFalse(result.ok)
        self.assertGreaterEqual(result.files_still_failing, 1)
        self.assertTrue(any(e.relative == "animation.js" for e in result.validation_errors))

    def test_reload_after_modification(self):
        """The modified project still imports into the existing preview loader."""
        from core.project_loader import import_project
        ai = FakeAI([edit_reply([{"file": "index.html", "action": "modify",
                                  "content": INDEX_HTML.replace("Hello", "Hello World"),
                                  "reason": "update title"}])])
        result = self.engine(ai).edit("change the title text")
        self.assertTrue(result.ok, result.report)
        project = import_project(self.root)
        self.assertEqual(project.name, self.root.name)
        self.assertTrue(project.is_valid())


class TestProviderReplyParsing(unittest.TestCase):
    def test_markdown_fenced_json(self):
        from core.ai.repair_prompts import extract_json_object
        raw = '```json\n{"edits": [], "summary": "ok"}\n```'
        self.assertEqual(extract_json_object(raw)["summary"], "ok")

    def test_explanatory_prose_around_json(self):
        from core.ai.repair_prompts import extract_json_object
        raw = 'Sure! Here is the fix:\n{"repairs": [{"file": "a.js"}]}\nHope that helps.'
        self.assertEqual(extract_json_object(raw)["repairs"][0]["file"], "a.js")

    def test_invalid_json_raises(self):
        from core.ai.base_provider import AIProviderError
        from core.ai.repair_prompts import extract_json_object
        with self.assertRaises(AIProviderError):
            extract_json_object("no json here")

    def test_empty_response_raises(self):
        from core.ai.base_provider import AIProviderError
        from core.ai.repair_prompts import extract_json_object
        with self.assertRaises(AIProviderError):
            extract_json_object("   ")


class TestWorkerSignals(unittest.TestCase):
    def test_worker_runs_engine_off_thread_and_emits_result(self):
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QCoreApplication
        from workers.ai_repair_edit_worker import AIRepairEditWorker

        _app = QCoreApplication.instance() or QCoreApplication([])
        tmp = Path(tempfile.mkdtemp())
        try:
            root = make_project(tmp / "p")
            (root / "animation.js").write_text("function bad( {", encoding="utf-8")
            ai = FakeAI([repair_reply([{"file": "animation.js", "action": "modify",
                                        "content": BROWSER_PROJECT_JS,
                                        "reason": "fix"}])])
            worker = AIRepairEditWorker(root, ai, "Fake", "m", "k", mode="repair")
            captured = {}
            worker.result.connect(lambda folder, ok, res: captured.update(folder=folder, ok=ok, res=res))
            worker.run()   # synchronous execution of the thread body
            self.assertTrue(captured["ok"])
            self.assertEqual(Path(captured["folder"]), root.resolve())
            self.assertIn("AI Repair Report", captured["res"].report)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
