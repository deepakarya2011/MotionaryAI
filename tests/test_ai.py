"Unit tests for modular AI providers, safe project parsing and versioning."""
from __future__ import annotations
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from core.ai.base_provider import AIProviderError, explain_http_error
from core.ai.code_generator import parse_response
from core.ai.gemini_provider import GeminiProvider
from core.ai.openrouter_provider import OpenRouterProvider
from core.ai.project_generator import write_modified_version, write_project
from core.project_loader import import_project
from core.ai.project_validator import validate_project
from core.ai.prompt_manager import inspect_project
from core.ai.asset_discovery import OpenverseDiscovery
from core.ai_manager import AIManager

def payload(files=None):
    return json.dumps({"files": files or {"index.html": '<!doctype html><meta name="viewport" content="width=device-width"><script>window.MotionForge={duration:5,seek(t){}}</script>'}, "duration": 5, "width": 640, "height": 360, "fps": 30, "summary": "Test"})

class TestAIProjectSafety(unittest.TestCase):
    def test_parse_project(self):
        generated = parse_response(payload({"index.html": "<html></html>", "styles/main.css": "body{}"}))
        self.assertEqual(generated.duration, 5)
        self.assertEqual(set(generated.files), {"index.html", "styles/main.css"})
    def test_parse_strips_fences(self):
        self.assertEqual(parse_response("```json\n" + payload() + "\n``` ").duration, 5)
    def test_reject_invalid_json(self):
        with self.assertRaises(AIProviderError):
            parse_response("{ nope }")
    def test_rejects_path_traversal(self):
        with self.assertRaisesRegex(AIProviderError, "unsafe file path"):
            parse_response(payload({"../escape.html": "no"}))
    def test_rejects_absolute_and_windows_paths(self):
        for name in ("C:/escape.html", "/escape.html", "folder\\escape.html"):
            with self.subTest(name=name), self.assertRaises(AIProviderError):
                parse_response(payload({name: "x"}))
    def test_generated_script_is_untrusted_warning(self):
        project = parse_response(payload({"index.html": '<html><meta name="viewport"><script>eval("x")</script></html>'}))
        self.assertTrue(any("potentially unsafe" in item for item in validate_project(project)))
    def test_html_nested_scene_markup_and_void_tags(self):
        html = ('<!doctype html><section><article><div><span>Scene</span></div></article></section>'
                '<img src="logo.svg"><input><br><svg xmlns="http://www.w3.org/2000/svg">'
                '<g><path d="M0 0" /></g></svg><script>const x = "<section>";</script>'
                '<style>.scene{color:red}</style>')
        warnings = validate_project(parse_response(payload({"index.html": html})))
        self.assertFalse(any("HTML structure error" in warning for warning in warnings))
    def test_html_misnested_tags_are_rejected(self):
        html = "<section><div>card</section></div>"
        with self.assertRaisesRegex(AIProviderError, "HTML structure error"):
            validate_project(parse_response(payload({"index.html": html})))
    def test_html_orphan_and_missing_closers_are_rejected(self):
        for html in ("<div></section>", "<section><div>unfinished</div>"):
            with self.subTest(html=html), self.assertRaisesRegex(AIProviderError, "HTML structure error"):
                validate_project(parse_response(payload({"index.html": html})))
    def test_api_credentials_rejected(self):
        project = parse_response(payload({"index.html": '<html><meta name="viewport">const api_key="secret"</html>'}))
        with self.assertRaisesRegex(AIProviderError, "credential"):
            validate_project(project)
    def test_new_project_version_never_overwrites(self):
        project = parse_response(payload())
        with tempfile.TemporaryDirectory() as tmp:
            root, _ = write_project(project, Path(tmp), "Demo")
            self.assertTrue((root / "index.html").is_file())
            self.assertTrue((root / "motionforge.json").is_file())
            self.assertTrue(root.name.startswith("Demo_"))
    def test_modification_creates_sibling_and_preserves_omitted(self):
        project = parse_response(payload())
        with tempfile.TemporaryDirectory() as tmp:
            original = Path(tmp) / "source"
            original.mkdir()
            (original / "index.html").write_text("original")
            (original / "image.png").write_bytes(b"assets")
            version, _ = write_modified_version(project, original)
            self.assertNotEqual(version, original)
            self.assertEqual((original / "index.html").read_text(), "original")
            self.assertEqual((version / "image.png").read_bytes(), b"assets")
    def test_inspector_ignores_credential_named_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "index.html").write_text("safe html")
            (root / "api_key.js").write_text("do not include")
            self.assertNotIn("do not include", inspect_project(root))
    def test_error_mapping(self):
        self.assertIn("credits", str(explain_http_error(402, "")))
        self.assertIn("Rate limit", str(explain_http_error(429, "")))
    def test_default_models_explicit(self):
        self.assertIn("Gemini", AIManager.providers)
        self.assertIn("OpenRouter", AIManager.providers)
        self.assertEqual(GeminiProvider.name, "Gemini")
        self.assertEqual(OpenRouterProvider.name, "OpenRouter")
    def test_openverse_requires_explicit_confirmation_to_download(self):
        from core.ai.asset_discovery import AssetResult
        result = AssetResult("Test", "https://example.org/thumb.jpg", "https://example.org/image.jpg", "https://example.org", "Author", "cc-by", "4.0", "image")
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(AIProviderError, "cancelled"):
                OpenverseDiscovery().download(result, Path(tmp) / "image.jpg", lambda asset: False)
    def test_written_project_keeps_ai_scenes_for_timeline(self):
        payload_text = json.dumps({"files": {"index.html": "<html><meta name=\"viewport\"></html>"},
                                   "duration": 10, "scenes": [
                                       {"name": "Intro", "start": 0, "end": 3},
                                       {"name": "Reveal", "start": 3, "end": 7},
                                       {"name": "Finale", "start": 7, "end": 10}]})
        with tempfile.TemporaryDirectory() as tmp:
            root, _ = write_project(parse_response(payload_text), Path(tmp), "Timeline")
            project = import_project(root)
        self.assertEqual(project.duration, 10)
        self.assertEqual([s.name for s in project.scenes], ["Intro", "Reveal", "Finale"])
        self.assertEqual([round(s.duration, 3) for s in project.scenes], [3, 4, 3])
    def test_new_project_template_has_literal_css_braces(self):
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from ui.dialogs import NewProjectDialog
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            dialog = NewProjectDialog(Path(tmp), defaults={"name": "Fresh", "location": tmp,
                                                          "width": 1280, "height": 720})
            folder = dialog.create()
            css = (folder / "styles.css").read_text(encoding="utf-8")
            js = (folder / "animation.js").read_text(encoding="utf-8")
        self.assertIn("html, body { margin: 0", css)
        self.assertNotIn("{bg}", css)
        self.assertIn("seek: function", js)
        self.assertNotIn("{duration}", js)
    def test_openrouter_stream_error_maps_credits(self):
        provider = OpenRouterProvider("test-key", "provider/model")
        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def __iter__(self):
                yield b'data: {"error":{"code":402,"message":"not enough credits"}}\n\n'
        with patch.object(provider, "_request", return_value=Response()):
            with self.assertRaisesRegex(AIProviderError, "credits"):
                provider.generate("system", "prompt")

if __name__ == "__main__":
    unittest.main()
