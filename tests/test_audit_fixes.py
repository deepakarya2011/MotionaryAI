"""Regression suite for Unicode safety, prompt-aware settings, AI validation/retries, and responsive UI."""
from __future__ import annotations

import io
import json
import logging
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core.ai.base_provider import AIProviderError, call_with_retry, explain_http_error
from core.ai.code_generator import parse_response
from core.ai.project_generator import write_project
from core.ai.project_validator import validate_project
from core.project_loader import import_project
from core.prompt_settings import parse_prompt_settings, resolve_project_settings
from core.timeline import frame_count
from utils.logger import _Utf8SafeStreamHandler
from workers.ai_generation_worker import AIGenerationWorker


HINDI_TEXT = "नमस्ते भारत 🚀 Hinglish — ₹100 · 9:16 Vertical"


class TestUnicodeAndCharmapSafety(unittest.TestCase):
    def test_cp1252_console_handler_never_raises_on_hindi_unicode(self):
        raw_bytes = io.BytesIO()
        cp1252_stream = io.TextIOWrapper(raw_bytes, encoding="cp1252", errors="strict", write_through=True)
        handler = _Utf8SafeStreamHandler(cp1252_stream)
        handler.setFormatter(logging.Formatter("%(message)s"))
        record = logging.LogRecord("test", logging.INFO, __file__, 1, HINDI_TEXT, (), None)
        handler.emit(record)
        output = raw_bytes.getvalue().decode("cp1252", errors="replace")
        self.assertIn("Hinglish", output)

    def test_unicode_js_html_project_validates_and_roundtrips_without_charmap(self):
        html = (
            '<!doctype html><html><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width"></head>'
            f'<body><div id="title">{HINDI_TEXT}</div>'
            '<script src="app.js"></script></body></html>'
        )
        js = (
            f'const label = "{HINDI_TEXT}";\n'
            'window.MotionForge = { duration: 15, seek(t) { return label + t; } };\n'
        )
        raw = json.dumps(
            {
                "files": {"index.html": html, "app.js": js},
                "duration": 15,
                "width": 1080,
                "height": 1920,
                "fps": 60,
                "summary": HINDI_TEXT,
            },
            ensure_ascii=False,
        )
        project = parse_response(raw)
        warnings = validate_project(project)
        self.assertIsInstance(warnings, list)
        with tempfile.TemporaryDirectory() as tmp:
            root, _ = write_project(project, Path(tmp), "HindiMotion")
            cfg_raw = (root / "motionforge.json").read_text(encoding="utf-8")
            self.assertIn("नमस्ते", (root / "index.html").read_text(encoding="utf-8"))
            self.assertIn("नमस्ते", (root / "app.js").read_text(encoding="utf-8"))
            self.assertNotIn("\\u0928", cfg_raw)
            loaded = import_project(root)
            self.assertEqual((loaded.width, loaded.height, loaded.fps), (1080, 1920, 60))


class TestPromptSettingsParserAndResolver(unittest.TestCase):
    def test_detects_ratios_resolutions_durations_fps_and_orientations(self):
        cases = [
            ("Create a 9:16 reel for 30s at 60 FPS", "9:16", 1080, 1920, 30.0, 60),
            ("Portrait 720x1280 promo, 1 minute, 24 FPS", "9:16", 720, 1280, 60.0, 24),
            ("Landscape explainer 1920x1080 15 seconds 50fps", "16:9", 1920, 1080, 15.0, 50),
            ("Square 1:1 product card, 15 sec, 25fps", "1:1", 1080, 1080, 15.0, 25),
            ("Vertical launch card", "9:16", 1080, 1920, None, None),
            ("Photo teaser in 4:5 with 2:3 alt?", "4:5", 1080, 1350, None, None),
        ]
        for text, ratio, w, h, dur, fps in cases:
            det = parse_prompt_settings(text)
            self.assertEqual(det.aspect_ratio, ratio, msg=text)
            self.assertEqual((det.width, det.height), (w, h), msg=text)
            self.assertEqual(det.duration, dur, msg=text)
            self.assertEqual(det.fps, fps, msg=text)

    def test_precedence_does_not_overwrite_unspecified_fields_or_manual_overrides(self):
        ui = {"width": 1280, "height": 720, "aspect_ratio": "16:9", "fps": 50, "duration": 20.0}
        # Only duration specified -> width/height/ratio/fps remain from UI
        res1 = resolve_project_settings("Make it 15 seconds long", ui_settings=ui)
        self.assertEqual((res1.width, res1.height, res1.fps, res1.duration), (1280, 720, 50, 15.0))
        self.assertEqual(res1.sources["duration"], "prompt")
        self.assertEqual(res1.sources["fps"], "ui")

        # Manual override on fps beats prompt fps, while prompt aspect+duration still apply
        res2 = resolve_project_settings(
            "9:16 vertical video 30s 60 FPS", ui_settings=ui, manual_overrides={"fps"}
        )
        self.assertEqual((res2.width, res2.height, res2.fps, res2.duration), (1080, 1920, 50, 30.0))
        self.assertEqual(res2.sources["fps"], "ui")
        self.assertEqual(frame_count(res2.duration, res2.fps), 1500)

    def test_contradictory_prompt_detected_and_deterministically_resolved(self):
        det = parse_prompt_settings("Build a 9:16 vertical motion at 1920x1080")
        self.assertTrue(any(c.field == "aspect_resolution" for c in det.conflicts))
        self.assertEqual((det.width, det.height), (1080, 1920))

        det_res = parse_prompt_settings(
            "Build a 9:16 vertical motion at 1920x1080", conflict_policy="prefer_resolution"
        )
        self.assertEqual((det_res.width, det_res.height), (1920, 1080))


class TestAIResponseValidationAndRetries(unittest.TestCase):
    def test_extracts_fenced_and_prose_wrapped_json(self):
        body = json.dumps(
            {
                "files": {
                    "index.html": '<!doctype html><html><meta name="viewport"><body><div>'
                    f"{HINDI_TEXT}</div></body></html>"
                },
                "duration": 15,
                "width": 1080,
                "height": 1920,
                "fps": 60,
            },
            ensure_ascii=False,
        )
        wrapped = f"Here is your project:\n```json\n{body}\n```\nEnjoy!"
        project = parse_response(wrapped)
        self.assertEqual((project.width, project.height, project.fps), (1080, 1920, 60))

    def test_truncated_json_flags_truncation_and_saves_utf8_diagnostic(self):
        truncated = '{"files": {"index.html": "<html><body>नमस्ते'
        with tempfile.TemporaryDirectory() as tmp, patch(
            "core.ai.base_provider.settings_dir", return_value=Path(tmp)
        ):
            with self.assertRaises(AIProviderError) as ctx:
                parse_response(truncated)
            self.assertTrue(ctx.exception.truncated)
            self.assertTrue(ctx.exception.retryable)
            diag_files = list((Path(tmp) / "diagnostics").glob("*.txt"))
            self.assertEqual(len(diag_files), 1)
            self.assertIn("नमस्ते", diag_files[0].read_text(encoding="utf-8"))

    def test_rejects_incomplete_html_block(self):
        bad = json.dumps(
            {
                "files": {"index.html": "<!doctype html><html><body><script>const x = 1;"},
                "duration": 5,
            }
        )
        with self.assertRaises(AIProviderError):
            parse_response(bad)

    def test_call_with_retry_retries_429_but_never_retries_401(self):
        attempts = [0]

        def flaky():
            attempts[0] += 1
            if attempts[0] < 2:
                raise explain_http_error(429, "rate limited", retry_after=0.05)
            return "ok"

        with patch("core.ai.base_provider.time.sleep"):
            self.assertEqual(call_with_retry(flaky, max_retries=2, base_delay=0.01), "ok")
        self.assertEqual(attempts[0], 2)

        auth_attempts = [0]

        def bad_auth():
            auth_attempts[0] += 1
            raise explain_http_error(401, "invalid key")

        with self.assertRaises(AIProviderError):
            call_with_retry(bad_auth, max_retries=2, base_delay=0.01)
        self.assertEqual(auth_attempts[0], 1)

    def test_worker_recovers_truncated_json_once_and_syncs_resolved_dimensions(self):
        good_json = json.dumps(
            {
                "files": {
                    "index.html": '<!doctype html><html><meta name="viewport"><body><script>window.MotionForge={duration:15,seek(t){}}</script></body></html>'
                },
                "duration": 10,
                "width": 1920,
                "height": 1080,
                "fps": 30,
                "summary": "Vertical synced reel",
            }
        )
        calls = [0]

        class Manager:
            def generate(self, *args, **kwargs):
                calls[0] += 1
                if calls[0] == 1:
                    return '{"files": {"index.html": "<html><body'
                return good_json

        with tempfile.TemporaryDirectory() as tmp:
            worker = AIGenerationWorker(
                Manager(),
                "Gemini",
                "gemini-2.5-flash",
                "system",
                "Create a 9:16 15s 60fps reel",
                parent_folder=Path(tmp),
                project_name="SyncedReel",
                technical={"width": 1080, "height": 1920, "fps": 60, "duration": 15.0},
            )
            results = []
            errors = []
            worker.result.connect(lambda *a: results.append(a))
            worker.error.connect(errors.append)
            worker.run()
            self.assertEqual(errors, [])
            self.assertEqual(calls[0], 2)
            self.assertEqual(len(results), 1)
            folder = Path(results[0][0])
            loaded = import_project(folder)
            self.assertEqual((loaded.width, loaded.height, loaded.fps), (1080, 1920, 60))
            self.assertAlmostEqual(loaded.duration, 15.0, places=2)


class TestResponsiveUIAndGeometry(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_ai_panel_prompt_detection_and_no_clipped_buttons(self):
        from PySide6.QtWidgets import QPushButton
        from ui.ai_assistant_panel import AIAssistantPanel

        panel = AIAssistantPanel()
        panel.resize(360, 520)
        panel.show()
        self.app.processEvents()
        panel.prompt.setPlainText("Vertical 9:16 promo in Hindi नमस्ते for 30s at 60 FPS")
        panel.refresh_detected_settings()
        self.app.processEvents()
        self.assertTrue(panel.detected_settings_label.isVisible())
        self.assertIn("9:16", panel.detected_settings_label.text())
        self.assertIn("1080×1920", panel.detected_settings_label.text())
        self.assertIn("30s", panel.detected_settings_label.text())
        self.assertIn("60 FPS", panel.detected_settings_label.text())
        for btn in panel.findChildren(QPushButton):
            if not btn.isVisible() or not btn.text():
                continue
            self.assertGreaterEqual(btn.width(), btn.fontMetrics().horizontalAdvance(btn.text()))
            self.assertGreaterEqual(btn.height(), btn.fontMetrics().height())

    def test_narrow_dock_panels_do_not_clip_buttons_across_resolutions_and_font_scales(self):
        from PySide6.QtGui import QFont
        from PySide6.QtWidgets import QPushButton
        from ui.control_panel import ControlPanel
        from ui.preview_panel import PreviewPanel
        from ui.voiceover_motion_panel import VoiceoverMotionPanel

        orig_font = self.app.font()
        try:
            for pt in (9, 12, 14):  # ~100%, 133%, 155% logical DPI scale
                f = QFont(orig_font)
                f.setPointSize(pt)
                self.app.setFont(f)
                for width, height in ((320, 680), (420, 720), (960, 768)):
                    cp = ControlPanel()
                    cp.resize(min(width, 320), height)
                    cp.show()
                    vo = VoiceoverMotionPanel()
                    vo.resize(width, height)
                    vo.show()
                    pv = PreviewPanel()
                    pv.resize(max(480, width), height)
                    pv.show()
                    self.app.processEvents()
                    for host in (cp, vo, pv):
                        for btn in host.findChildren(QPushButton):
                            if not btn.isVisible() or not btn.text() or btn.text() in ("▶", "⏸", "⟲", "⛶", "📸"):
                                continue
                            text_w = btn.fontMetrics().horizontalAdvance(btn.text().replace(" ▾", ""))
                            self.assertGreaterEqual(
                                btn.width(), text_w,
                                msg=f"{type(host).__name__} button '{btn.text()}' clipped at {width}x{height} pt={pt}",
                            )
                            self.assertGreaterEqual(
                                btn.height(), btn.fontMetrics().height(),
                                msg=f"{type(host).__name__} button '{btn.text()}' height clipped at pt={pt}",
                            )
                    cp.close()
                    vo.close()
                    pv.close()
        finally:
            self.app.setFont(orig_font)

    def test_main_window_offscreen_boots_and_wires_prompt_detection_and_unelided_tabs(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QTabBar
        from config.settings import AppSettings
        from ui.main_window import MainWindow

        win = MainWindow(AppSettings())
        win.resize(1280, 720)
        win.show()
        self.app.processEvents()
        win.bottom.ai_panel.prompt.setPlainText("Create a 9:16 30s 60 FPS video in Hindi नमस्ते")
        win.bottom.ai_panel.refresh_detected_settings()
        self.app.processEvents()
        self.assertIn("9:16", win.bottom.ai_panel.detected_settings_label.text())
        for bar in win.findChildren(QTabBar):
            self.assertEqual(bar.elideMode(), Qt.ElideNone)
        win.close()


if __name__ == "__main__":
    unittest.main()
