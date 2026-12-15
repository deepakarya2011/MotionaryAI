"""Regression tests for context-aware credential scanning in generated projects."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from core.ai.base_provider import AIProviderError
from core.ai.code_generator import parse_response
from core.ai.project_generator import write_modified_version
from core.ai.project_validator import validate_project
from core.ai.secret_scanner import scan_file_for_secrets


def _make_project(files: dict[str, str]):
    merged = {
        "index.html": '<!doctype html><html><meta name="viewport"><body><div id="stage"></div></body></html>',
    }
    merged.update(files)
    raw = json.dumps({"files": merged, "duration": 10, "width": 1920, "height": 1080, "fps": 60})
    return parse_response(raw)


class TestSecretScannerFalsePositivesAllowed(unittest.TestCase):
    def test_normal_animation_js_and_config_objects_allowed(self):
        js = (
            'const config = { key: "hero-title", token: "easeOutExpo", duration: 1.5 };\n'
            'window.MotionForge = { duration: 10, seek(t) { config.t = t; } };\n'
        )
        project = _make_project({"script.js": js})
        validate_project(project)
        self.assertEqual(scan_file_for_secrets("script.js", js), [])

    def test_variables_named_key_token_secret_and_credential_label_allowed(self):
        js = (
            'const key = "intro_card_01";\n'
            'const token = "slide_up_transition";\n'
            'const secretAnimation = "revealGlow";\n'
            'const credentialLabel = "Secure Vault Verified";\n'
            'window.MotionForge = { duration: 10, seek(t) {} };\n'
        )
        project = _make_project({"script.js": js})
        validate_project(project)

    def test_css_keyframes_and_variables_allowed(self):
        css = (
            ":root { --token-accent: #4f8cff; --api-key-badge: #10b981; }\n"
            "@keyframes secretReveal { 0% { opacity: 0; } 100% { opacity: 1; } }\n"
        )
        project = _make_project({"style.css": css})
        validate_project(project)

    def test_svg_path_data_allowed(self):
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
            '<path id="keyIcon" d="M12 24 C 30 10, 60 10, 88 24 L 88 88 Z" fill="#4f8cff"/></svg>'
        )
        project = _make_project({"icon.svg": svg})
        validate_project(project)

    def test_placeholder_api_keys_and_tokens_allowed(self):
        js = (
            'const a = { api_key: "YOUR_API_KEY" };\n'
            'const b = { apiKey: "REPLACE_WITH_API_KEY" };\n'
            'const c = { api_key: "API_KEY_PLACEHOLDER" };\n'
            'const d = { access_token: "YOUR_TOKEN_HERE" };\n'
            'const e = { auth_token: "<YOUR_TOKEN>" };\n'
            'const f = { authorization: "Bearer YOUR_TOKEN_HERE" };\n'
            'window.MotionForge = { duration: 10, seek(t) {} };\n'
        )
        project = _make_project({"script.js": js})
        validate_project(project)

    def test_documentation_examples_and_canvas_code_snippets_allowed(self):
        js = (
            '// Example: const api_key = "demo-example-key-12345";\n'
            '/* Authorization: "Bearer sample_token_value" */\n'
            'function draw(ctx) {\n'
            '  ctx.fillText("const STRIPE_API_KEY = \'sk_live_51Nz99...EXPOSED\'; // DANGER", 10, 20);\n'
            '  const snippet = "const API_KEY = \'sk_live_9f8374a9823749a8237\';";\n'
            '  return snippet;\n'
            '}\n'
            'window.MotionForge = { duration: 10, seek(t) {} };\n'
        )
        project = _make_project({"script.js": js})
        validate_project(project)

    def test_minified_normal_animation_js_allowed(self):
        minified = (
            'const a={key:"card1",token:"fadeIn",secretAnim:1},b={ease:"cubic-bezier(0.2,0.8,0.2,1)",'
            'labels:["key","token","credential"]};window.MotionForge={duration:10,seek(t){return a.key+t+b.labels[0]}};'
        )
        project = _make_project({"script.min.js": minified})
        validate_project(project)


class TestSecretScannerGenuineSecretsBlocked(unittest.TestCase):
    def _assert_rejected_cleanly(self, files: dict[str, str], secret_value: str, expected_category: str):
        project = _make_project(files)
        with self.assertRaises(AIProviderError) as ctx:
            validate_project(project)
        msg = str(ctx.exception)
        self.assertIn("credential", msg.lower())
        self.assertIn(expected_category, msg)
        self.assertIn("line ", msg.lower())
        self.assertNotIn(secret_value, msg)

    def test_genuine_google_openai_openrouter_github_keys_blocked(self):
        google_key = "AIzaSy" + "AbCdEfGhIjKlMnOpQrStUvWxYz1234567"
        self._assert_rejected_cleanly(
            {"script.js": f'const g = "{google_key}";\nwindow.MotionForge={{duration:10,seek(t){{}}}};'},
            google_key,
            "Google / Gemini API Key",
        )
        openai_key = "sk-proj-" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5"
        self._assert_rejected_cleanly(
            {"script.js": f'const k = "{openai_key}";\nwindow.MotionForge={{duration:10,seek(t){{}}}};'},
            openai_key,
            "OpenAI / Anthropic API Key",
        )
        or_key = "sk-or-v1-" + "0123456789abcdef0123456789abcdef"
        self._assert_rejected_cleanly(
            {"script.js": f'const r = "{or_key}";\nwindow.MotionForge={{duration:10,seek(t){{}}}};'},
            or_key,
            "OpenRouter API Key",
        )
        gh_key = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
        self._assert_rejected_cleanly(
            {"script.js": f'const gh = "{gh_key}";\nwindow.MotionForge={{duration:10,seek(t){{}}}};'},
            gh_key,
            "GitHub Personal Access Token",
        )

    def test_genuine_bearer_token_and_jwt_blocked(self):
        bearer = "AbCdEfGh1234567890IjKlMnOp"
        self._assert_rejected_cleanly(
            {"script.js": f'const headers = {{"Authorization": "Bearer {bearer}"}};\nwindow.MotionForge={{duration:10,seek(t){{}}}};'},
            bearer,
            "Bearer Authentication Token",
        )
        jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
        self._assert_rejected_cleanly(
            {"script.js": f'const tok = "{jwt}";\nwindow.MotionForge={{duration:10,seek(t){{}}}};'},
            jwt,
            "Signed JWT Token",
        )

    def test_private_key_material_and_hardcoded_password_blocked(self):
        pem_header = "-----BEGIN RSA " + "PRIVATE KEY-----"
        pem_body = pem_header + "\nMIIEowIBAAKCAQEA0123456789abcdef"
        self._assert_rejected_cleanly(
            {"script.js": f'const pem = `{pem_body}`;\nwindow.MotionForge={{duration:10,seek(t){{}}}};'},
            "MIIEowIBAAKCAQEA0123456789abcdef",
            "Private Key Material",
        )
        pw = "SuperS3cret!Pass#99"
        self._assert_rejected_cleanly(
            {"script.js": f'const db_password = "{pw}";\nwindow.MotionForge={{duration:10,seek(t){{}}}};'},
            pw,
            "Hardcoded Password",
        )

    def test_modified_project_scanner_blocks_real_secret_and_allows_placeholders(self):
        project = _make_project({"script.js": 'const api_key = "YOUR_API_KEY";\nwindow.MotionForge={duration:10,seek(t){}};'})
        with tempfile.TemporaryDirectory() as tmp:
            orig = Path(tmp) / "orig"
            orig.mkdir()
            (orig / "index.html").write_text("<html></html>", encoding="utf-8")
            (orig / "notes.js").write_text('const api_key = "YOUR_API_KEY";', encoding="utf-8")
            version, _ = write_modified_version(project, orig)
            self.assertTrue((version / "script.js").is_file())

            (orig / "leaked.js").write_text('const api_key = "liveRealSecretValue9876";', encoding="utf-8")
            with self.assertRaisesRegex(AIProviderError, "credential-like string"):
                write_modified_version(project, orig)


if __name__ == "__main__":
    unittest.main()
