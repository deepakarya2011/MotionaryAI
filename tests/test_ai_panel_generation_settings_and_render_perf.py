"""Tests for AI Assistant Generation Settings and Render Performance pipeline."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


class TestResolutionCalculator(unittest.TestCase):
    def test_all_aspect_ratios_and_resolutions(self) -> None:
        from core import aspect_ratio as ar

        expected = {
            ("16:9", "480p"): (854, 480),
            ("16:9", "720p"): (1280, 720),
            ("16:9", "1080p"): (1920, 1080),
            ("16:9", "1440p"): (2560, 1440),
            ("16:9", "2160p"): (3840, 2160),
            ("9:16", "480p"): (480, 854),
            ("9:16", "720p"): (720, 1280),
            ("9:16", "1080p"): (1080, 1920),
            ("9:16", "1440p"): (1440, 2560),
            ("9:16", "2160p"): (2160, 3840),
            ("1:1", "480p"): (480, 480),
            ("1:1", "720p"): (720, 720),
            ("1:1", "1080p"): (1080, 1080),
            ("1:1", "1440p"): (1440, 1440),
            ("1:1", "2160p"): (2160, 2160),
            ("4:3", "720p"): (960, 720),
            ("4:3", "1080p"): (1440, 1080),
            ("3:4", "1080p"): (1080, 1440),
            ("21:9", "1080p"): (2560, 1080),
        }
        for (ratio, tier), dims in expected.items():
            actual = ar.calculate_resolution(ratio, tier)
            self.assertEqual(actual, dims, msg=f"{ratio} @ {tier}")
            self.assertEqual(actual[0] % 2, 0)
            self.assertEqual(actual[1] % 2, 0)

    def test_custom_dimensions_round_to_even(self) -> None:
        from core import aspect_ratio as ar

        self.assertEqual(ar.calculate_resolution("custom", "1080p", custom_size=(1201, 675)), (1202, 676))


class TestAIAssistantGenerationSettingsUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def test_selectors_populate_calculate_and_sync_without_clipping(self) -> None:
        from PySide6.QtWidgets import QComboBox, QPushButton
        from core import aspect_ratio as ar
        from ui.ai_assistant_panel import AIAssistantPanel

        panel = AIAssistantPanel()
        panel.resize(360, 560)
        panel.show()
        self.app.processEvents()

        aspect_keys = [panel.aspect_ratio_combo.itemData(i) for i in range(panel.aspect_ratio_combo.count())]
        self.assertEqual(aspect_keys, [k for k, _ in ar.AI_ASPECT_OPTIONS])
        res_keys = [panel.resolution_combo.itemData(i) for i in range(panel.resolution_combo.count())]
        self.assertEqual(res_keys, [k for k, _ in ar.RESOLUTION_TIERS])
        fps_keys = [panel.fps_combo.itemData(i) for i in range(panel.fps_combo.count())]
        self.assertEqual(fps_keys, ar.AI_FPS_OPTIONS)

        emitted = []
        panel.generation_settings_changed.connect(emitted.append)

        panel.aspect_ratio_combo.setCurrentIndex(panel.aspect_ratio_combo.findData("9:16"))
        panel.resolution_combo.setCurrentIndex(panel.resolution_combo.findData("720p"))
        panel.resolution_combo.setCurrentIndex(panel.resolution_combo.findData("1080p"))
        panel.fps_combo.setCurrentIndex(panel.fps_combo.findData(60))
        self.app.processEvents()

        cfg = panel.generation_settings()
        self.assertEqual((cfg["aspect_ratio"], cfg["resolution"], cfg["width"], cfg["height"], cfg["fps"]),
                         ("9:16", "1080p", 1080, 1920, 60))
        self.assertIn("1080×1920", panel.gen_settings_summary.text())
        self.assertIn("60 FPS", panel.gen_settings_summary.text())
        self.assertGreaterEqual(len(emitted), 3)

        panel.aspect_ratio_combo.setCurrentIndex(panel.aspect_ratio_combo.findData("custom"))
        self.app.processEvents()
        self.assertTrue(panel.custom_size_row.isVisible())
        self.assertFalse(panel.resolution_combo.isEnabled())

        for combo in panel.findChildren(QComboBox):
            self.assertGreaterEqual(combo.width(), 80)
        for btn in panel.findChildren(QPushButton):
            if btn.isVisible() and btn.text():
                self.assertGreaterEqual(btn.width(), btn.fontMetrics().horizontalAdvance(btn.text()))
        panel.close()

    def test_end_to_end_priority_prompt_persistence_and_legacy_open(self) -> None:
        from config.settings import AppSettings
        from core.ai.prompt_manager import build_user_prompt
        from core.project_loader import import_project
        from ui.main_window import MainWindow
        from workers.ai_generation_worker import AIGenerationWorker

        prompt_body = build_user_prompt(
            "Create a cinematic product showcase animation.",
            technical_output={
                "aspect_ratio": "9:16",
                "width": 1080,
                "height": 1920,
                "resolution": "1080p",
                "fps": 60,
                "duration": 15.0,
            },
        )
        self.assertIn("Generation Configuration:", prompt_body)
        self.assertIn("Aspect Ratio: 9:16", prompt_body)
        self.assertIn("Width: 1080", prompt_body)
        self.assertIn("Height: 1920", prompt_body)
        self.assertIn("Resolution: 1080p", prompt_body)
        self.assertIn("FPS: 60", prompt_body)

        win = MainWindow(AppSettings())
        win.resize(1280, 760)
        panel = win.bottom.ai_panel
        # Explicit selection of 16:9 beats conflicting prompt hint ("make it vertical")
        idx_169 = panel.aspect_ratio_combo.findData("16:9")
        panel.aspect_ratio_combo.setCurrentIndex(idx_169)
        panel.aspect_ratio_combo.activated.emit(idx_169)
        panel.resolution_combo.setCurrentIndex(panel.resolution_combo.findData("1080p"))
        panel.fps_combo.setCurrentIndex(panel.fps_combo.findData(60))
        panel.prompt.setPlainText("make it vertical portrait showcase")
        panel.refresh_detected_settings()
        self.app.processEvents()

        ui_cfg = win._current_ui_project_settings()
        from core.prompt_settings import resolve_project_settings
        resolved = resolve_project_settings(
            panel.prompt.toPlainText(),
            ui_settings=ui_cfg,
            manual_overrides=win._effective_ai_manual_overrides(),
        )
        self.assertEqual((resolved.aspect_ratio, resolved.width, resolved.height, resolved.fps),
                         ("16:9", 1920, 1080, 60))
        self.assertTrue(any(c.field == "ui_override" for c in resolved.conflicts))
        self.assertIn("Preserved 16:9", panel.detected_settings_label.text())

        # Worker enforces resolved dimensions/fps even if model response tries different ones
        wrong_dims_response = json.dumps({
            "files": {
                "index.html": '<!doctype html><html><meta name="viewport"><body><script>window.MotionForge={duration:15,seek(t){}}</script></body></html>'
            },
            "duration": 10,
            "width": 1920,
            "height": 1080,
            "fps": 24,
            "summary": "Vertical product card",
        })

        class FakeManager:
            def generate(self, *args, **kwargs):
                return wrong_dims_response

        with tempfile.TemporaryDirectory() as tmp:
            worker = AIGenerationWorker(
                FakeManager(), "Gemini", "gemini-3.5-flash-lite", "sys", prompt_body,
                parent_folder=Path(tmp), project_name="VerticalShowcase",
                technical={
                    "aspect_ratio": "9:16",
                    "resolution": "1080p",
                    "width": 1080,
                    "height": 1920,
                    "fps": 60,
                    "duration": 15.0,
                },
            )
            results = []
            worker.result.connect(lambda *a: results.append(a))
            worker.run()
            self.assertEqual(len(results), 1)
            proj_folder = Path(results[0][0])

            loaded = import_project(proj_folder)
            self.assertEqual((loaded.width, loaded.height, loaded.fps), (1080, 1920, 60))
            self.assertEqual(loaded.generation_settings.get("aspect_ratio"), "9:16")
            self.assertEqual(loaded.generation_settings.get("resolution"), "1080p")

            win.open_project(proj_folder)
            self.app.processEvents()
            restored = win.bottom.ai_panel.generation_settings()
            self.assertEqual((restored["aspect_ratio"], restored["resolution"], restored["width"],
                              restored["height"], restored["fps"]),
                             ("9:16", "1080p", 1080, 1920, 60))
            self.assertEqual((win.inspector.width_spin.value(), win.inspector.height_spin.value()),
                             (1080, 1920))

            # Backwards compatibility: legacy project without generation_settings opens safely
            legacy = Path(tmp) / "legacy_proj"
            legacy.mkdir()
            (legacy / "index.html").write_text("<!doctype html><html><body><div>Hi</div></body></html>", encoding="utf-8")
            (legacy / "motionforge.json").write_text(
                json.dumps({"entry": "index.html", "width": 1280, "height": 720, "fps": 25, "duration": 5}),
                encoding="utf-8",
            )
            win.open_project(legacy)
            self.app.processEvents()
            legacy_cfg = win.bottom.ai_panel.generation_settings()
            self.assertEqual((legacy_cfg["aspect_ratio"], legacy_cfg["resolution"],
                              legacy_cfg["width"], legacy_cfg["height"], legacy_cfg["fps"]),
                             ("16:9", "720p", 1280, 720, 25))
        win.close()


class TestRenderOptimizationAndProfiler(unittest.TestCase):
    def test_hardware_encoder_priority_and_shutter_defaults(self) -> None:
        from core.frame_renderer import shutter_frames
        from utils.hardware import HW_ENCODER_CANDIDATES

        vendors = [vendor for _name, vendor in HW_ENCODER_CANDIDATES]
        self.assertEqual(vendors[:6], ["NVIDIA", "NVIDIA", "Intel", "Intel", "AMD", "AMD"])
        self.assertEqual(shutter_frames(30), 1)
        self.assertEqual(shutter_frames(60), 1)
        self.assertEqual(shutter_frames(30, motion_blur=True), 2)

    def test_stream_encoder_plan_preserves_overlay_alpha_and_formats_perf_report(self) -> None:
        from core.export_settings import ExportSettings
        from core.render_profiler import RenderProfiler
        from core.video_encoder import build_stream_encoder_plan
        from utils.ffmpeg_utils import FfmpegInfo

        ff = FfmpegInfo(ffmpeg="ffmpeg", ffprobe="ffprobe", encoders=["libx264", "h264_nvenc"])
        with tempfile.NamedTemporaryFile(suffix=".mp4") as bg_tmp:
            s = ExportSettings(width=1080, height=1920, fps=30, duration=2.0, background_video=bg_tmp.name)
            plan = build_stream_encoder_plan(s, ff, Path("out.mp4"), 60, 1080, 1920)
            joined = " ".join(plan.commands[0])
            self.assertIn("-f image2pipe", joined)
            self.assertIn("-vcodec png", joined)
            self.assertIn("pipe:0", joined)
            self.assertIn("format=rgba", joined)
            self.assertIn("overlay=0:0", joined)

        prof = RenderProfiler(total_frames=90, target_fps=30, width=1920, height=1080)
        prof.encoder = "Encode MP4 H.264 with h264_nvenc"
        prof.hardware_accelerated = True
        prof.pipelined = True
        prof.capture_workers = 3
        prof.add_stage("startup", 0.7)
        prof.add_stage("chromium_capture", 4.5)
        prof.add_stage("ffmpeg_encoding", 0.5)
        with patch("core.render_profiler.sample_gpu_metrics", return_value=(12.0, 512)):
            rep = prof.finalize(output_size_bytes=2_000_000)
        text = rep.format_block()
        self.assertIn("[RENDER PERFORMANCE]", text)
        self.assertIn("Total frames: 90", text)
        self.assertIn("Target FPS: 30", text)
        self.assertIn("Bottleneck stage:       Chromium Capture", text)
        if rep.peak_ram_mb is not None:
            self.assertGreater(rep.peak_ram_mb, 0.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
