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


class TestCustomProviderJsonMode(unittest.TestCase):
    def _make_config(self):
        from core.ai.custom_provider_config import CustomProviderConfig

        return CustomProviderConfig(
            uid="custom-test-1",
            name="TestOpenAI",
            base_url="https://api.example.com/v1",
            model="gpt-4o-mini",
        )

    def test_custom_provider_accepts_and_forwards_json_mode(self):
        import threading
        from core.ai.custom_provider_manager import CustomProvider, CustomProviderManager

        cfg = self._make_config()
        mgr = CustomProviderManager()
        provider = CustomProvider(cfg, "sk-test-fake", mgr)
        cancel = threading.Event()
        seen_calls = []

        def fake_client_generate(*args, **kwargs):
            seen_calls.append((args, kwargs))
            return '{"ok": true}'

        with patch.object(provider.client, "generate", side_effect=fake_client_generate):
            out_false = provider.generate(
                "sys", "usr", on_chunk=None, cancel_event=cancel,
                stream=False, images=None, max_output_tokens=2048,
                effort="medium", json_mode=False,
            )
            out_true = provider.generate(
                "sys", "usr", on_chunk=None, cancel_event=cancel,
                stream=True, images=None, max_output_tokens=4096,
                effort="high", json_mode=True,
            )
            out_default = provider.generate("sys", "usr")

        self.assertEqual(out_false, '{"ok": true}')
        self.assertEqual(out_true, '{"ok": true}')
        self.assertEqual(out_default, '{"ok": true}')
        self.assertEqual(len(seen_calls), 3)
        self.assertIs(seen_calls[0][1]["json_mode"], False)
        self.assertEqual(seen_calls[0][1]["max_output_tokens"], 2048)
        self.assertEqual(seen_calls[0][1]["effort"], "medium")
        self.assertIs(seen_calls[0][1]["stream"], False)
        self.assertIs(seen_calls[1][1]["json_mode"], True)
        self.assertEqual(seen_calls[1][1]["max_output_tokens"], 4096)
        self.assertEqual(seen_calls[1][1]["effort"], "high")
        self.assertIs(seen_calls[1][1]["stream"], True)
        self.assertIs(seen_calls[2][1]["json_mode"], False)

    def test_streaming_nonstreaming_and_response_format_fallback(self):
        from core.ai.custom_provider_manager import CustomProvider, CustomProviderManager

        cfg = self._make_config()
        provider = CustomProvider(cfg, "sk-test-fake", CustomProviderManager())
        sent_payloads = []
        valid_body = payload()

        class _JsonResponse:
            def __init__(self, body_str: str):
                self._raw = json.dumps({"choices": [{"message": {"content": body_str}}]}).encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def read(self):
                return self._raw

        class _StreamResponse:
            def __init__(self, content_str: str):
                self._lines = [
                    f"data: {json.dumps({'choices': [{'delta': {'content': content_str}}]})}\n\n".encode("utf-8"),
                    b"data: [DONE]\n\n",
                ]

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def __iter__(self):
                return iter(self._lines)

        def fake_open_complete(_url, _method, req_payload, _accept):
            sent_payloads.append(dict(req_payload))
            return _JsonResponse(valid_body)

        # Non-streaming with json_mode=True and json_mode=False
        with patch.object(provider.client, "_open", side_effect=fake_open_complete):
            chunks = []
            res_json = provider.generate("sys", "usr", on_chunk=chunks.append, stream=False, json_mode=True)
            res_plain = provider.generate("sys", "usr", stream=False, json_mode=False)
        self.assertEqual(sent_payloads[0].get("response_format"), {"type": "json_object"})
        self.assertNotIn("response_format", sent_payloads[1])
        self.assertEqual(chunks, [valid_body])
        self.assertEqual(parse_response(res_json).duration, 5)
        self.assertEqual(res_plain, valid_body)

        # Streaming with json_mode=True
        stream_payloads = []

        def fake_open_stream(_url, _method, req_payload, _accept):
            stream_payloads.append(dict(req_payload))
            return _StreamResponse(valid_body)

        with patch.object(provider.client, "_open", side_effect=fake_open_stream):
            stream_chunks = []
            res_stream = provider.generate("sys", "usr", on_chunk=stream_chunks.append, stream=True, json_mode=True)
        self.assertEqual(stream_payloads[0].get("response_format"), {"type": "json_object"})
        self.assertTrue(stream_payloads[0].get("stream"))
        self.assertEqual("".join(stream_chunks), valid_body)
        self.assertEqual(parse_response(res_stream).duration, 5)

        # HTTP 400 unsupported response_format falls back cleanly without response_format
        fallback_payloads = []

        def fake_open_fallback(_url, _method, req_payload, _accept):
            fallback_payloads.append(dict(req_payload))
            if "response_format" in req_payload:
                raise AIProviderError("Custom rejected response_format parameter", http_status=400)
            return _JsonResponse(valid_body)

        with patch.object(provider.client, "_open", side_effect=fake_open_fallback):
            res_fallback = provider.generate("sys", "usr", stream=False, json_mode=True)
        self.assertEqual(len(fallback_payloads), 2)
        self.assertIn("response_format", fallback_payloads[0])
        self.assertNotIn("response_format", fallback_payloads[1])
        self.assertEqual(parse_response(res_fallback).duration, 5)

    def test_aimanager_custom_and_builtin_json_mode_reach_project_parser(self):
        from types import SimpleNamespace

        cfg = self._make_config()
        settings = SimpleNamespace(custom_providers=[cfg.to_dict()], custom_provider_default=cfg.uid)
        manager = AIManager(settings)
        valid_body = payload()

        class _JsonResponse:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def read(self):
                return json.dumps({"choices": [{"message": {"content": valid_body}}]}).encode("utf-8")

        with patch("core.ai.openai_compatible_client.OpenAICompatibleClient._open", return_value=_JsonResponse()):
            raw = manager.generate(
                "Custom: TestOpenAI", "gpt-4o-mini", "sys", "usr",
                api_key="sk-test-fake", stream=False, json_mode=True,
            )
        parsed = parse_response(raw)
        self.assertEqual(parsed.duration, 5)
        self.assertIn("index.html", parsed.files)

        # Built-in provider branch continues forwarding json_mode cleanly
        builtin_calls = []

        class _FakeGemini(GeminiProvider):
            def generate(self, system_prompt, user_prompt, on_chunk=None, cancel_event=None,
                         max_output_tokens=None, effort="", images=None, json_mode=False):
                builtin_calls.append(json_mode)
                return valid_body

        with patch.dict(AIManager.providers, {"Gemini": _FakeGemini}):
            out = manager.generate("Gemini", "gemini-2.5-flash", "sys", "usr",
                                   api_key="AIzaSyFakeKey123", json_mode=True)
        self.assertEqual(builtin_calls, [True])
        self.assertEqual(parse_response(out).duration, 5)


if __name__ == "__main__":
    unittest.main()
