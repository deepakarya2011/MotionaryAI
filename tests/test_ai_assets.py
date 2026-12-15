"""Asset-aware generation: real file handling, persistence and pipeline tests.

Uses temporary test projects; exercises the actual registry upload/copy flow,
metadata persistence, analysis (local only — no network), prompt context,
reference validation and the generation write pipeline.
"""
from __future__ import annotations

import json
import shutil
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path

from core.ai.asset_context import (
    build_asset_block, repair_reference_prompt, validate_generated_references,
)
from core.ai.asset_registry import AssetError, AssetRegistry
from core.ai.asset_analysis import (
    analyze_asset, analyze_image_local, aspect_label, ffprobe_video,
)
from core.ai.prompt_manager import build_user_prompt
from core.project_loader import import_project, validate_project

# ---------------------------------------------------------------------------
# tiny synthetic media helpers (no third-party fixtures required)
# ---------------------------------------------------------------------------
def make_png(path: Path, size=(320, 180), color=(200, 30, 30, 255)) -> None:
    """Minimal valid PNG written byte-by-byte via zlib."""
    width, height = size
    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))
    raw = b"".join(b"\x00" + bytes(color) * width for _ in range(height))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    body = (chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw))
            + chunk(b"IEND", b""))
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + body)


def make_svg(path: Path) -> None:
    path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="120" height="60">'
        '<rect width="120" height="60" fill="#228"/></svg>', encoding="utf-8")


def make_svg_with_script(path: Path) -> None:
    path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">'
        '<script>alert(1)</script></svg>', encoding="utf-8")


def make_video(path: Path, seconds: float = 1.0, size="160x90", fps: int = 12) -> bool:
    """Real MP4 via the installed FFmpeg (skipped when ffmpeg is unavailable)."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False
    frames = max(2, int(seconds * fps))
    result = subprocess.run(
        [ffmpeg, "-y", "-v", "error", "-f", "lavfi",
         "-i", f"testsrc=size={size}:rate={fps}:duration={seconds}",
         "-frames:v", str(frames), "-pix_fmt", "yuv420p", str(path)],
        capture_output=True, timeout=60, check=False)
    return result.returncode == 0 and path.is_file()


def make_project(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "index.html").write_text(
        '<!doctype html><html><head><meta name="viewport" content="width=device-width">'
        '</head><body><h1 id="t">Hi</h1><script src="animation.js"></script></body></html>',
        encoding="utf-8")
    (root / "animation.js").write_text(
        "window.MotionForge={duration:5,fps:30,seek:function(t){}};\n", encoding="utf-8")
    (root / "motionforge.json").write_text(json.dumps(
        {"project_name": root.name, "entry": "index.html", "width": 640, "height": 360,
         "fps": 30, "duration": 5}), encoding="utf-8")
    return root


class TestUploadAndPersistence(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = make_project(self.tmp / "proj")
        self.registry = AssetRegistry(self.root)
        self.png = self.tmp / "brand_logo.png"
        make_png(self.png)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_upload_image_copies_into_project(self):
        record = self.registry.upload(self.png)
        self.assertTrue((self.root / record.filename).is_file())
        self.assertTrue(record.filename.startswith("assets/logos/"))  # logo-named file
        self.assertEqual(record.original_name, "brand_logo.png")
        # original preserved
        self.assertTrue(self.png.is_file())

    def test_unique_filenames_no_overwrite(self):
        first = self.registry.upload(self.png)
        second = self.registry.upload(self.png)
        self.assertNotEqual(first.filename, second.filename)
        self.assertTrue(second.filename.startswith("assets/logos/brand_logo_1"))
        self.assertTrue((self.root / first.filename).is_file())
        self.assertTrue((self.root / second.filename).is_file())

    def test_metadata_persisted_and_reloaded(self):
        record = self.registry.upload(self.png, usage_hint="logo")
        reloaded = AssetRegistry(self.root)
        records = reloaded.load()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].asset_id, record.asset_id)
        self.assertEqual(records[0].usage_hint, "logo")
        self.assertEqual(records[0].filename, record.filename)
        data = json.loads((self.root / "motionforge.json").read_text(encoding="utf-8"))
        self.assertIn("ai_assets", data)

    def test_project_reopens_with_assets(self):
        record = self.registry.upload(self.png)
        project = import_project(self.root)     # reopen from disk
        self.assertTrue(project.is_valid())
        self.assertTrue((project.root / record.filename).is_file())

    def test_upload_video(self):
        video = self.tmp / "product.mp4"
        if not make_video(video):
            self.skipTest("ffmpeg unavailable")
        record = self.registry.upload(video)
        self.assertEqual(record.kind, "video")
        self.assertTrue((self.root / record.filename).is_file())
        self.assertTrue(record.filename.startswith("assets/videos/"))

    def test_upload_rejects_unsupported_type(self):
        exe = self.tmp / "evil.exe"
        exe.write_bytes(b"MZ\x90\x00")
        with self.assertRaises(AssetError):
            self.registry.upload(exe)
        # nothing was copied or registered
        self.assertEqual(self.registry.records, [])

    def test_upload_rejects_oversize(self):
        from unittest.mock import patch
        big = self.tmp / "big.png"
        make_png(big)
        with patch("core.ai.asset_registry.MAX_ASSET_BYTES", 4):
            with self.assertRaisesRegex(AssetError, "limit"):
                self.registry.upload(big)

    def test_upload_rejects_unsafe_svg(self):
        bad = self.tmp / "script.svg"
        make_svg_with_script(bad)
        with self.assertRaisesRegex(AssetError, "script"):
            self.registry.upload(bad)
        safe = self.tmp / "mark.svg"
        make_svg(safe)
        record = self.registry.upload(safe)
        self.assertTrue(record.svg_validated)

    def test_remove_and_replace(self):
        record = self.registry.upload(self.png)
        old_filename = record.filename
        replacement = self.tmp / "new_logo.png"
        make_png(replacement, size=(100, 100))
        updated = self.registry.replace(record.asset_id, replacement)
        self.assertNotEqual(updated.filename, old_filename)
        self.assertFalse((self.root / old_filename).is_file())
        self.assertTrue((self.root / updated.filename).is_file())
        self.registry.remove(updated.asset_id)
        self.assertEqual(self.registry.records, [])
        self.assertFalse((self.root / updated.filename).is_file())

    def test_missing_file_detection(self):
        record = self.registry.upload(self.png)
        self.assertEqual(self.registry.missing_files(), [])
        (self.root / record.filename).unlink()
        self.assertEqual(self.registry.missing_files(), [record.filename])
        # and the project validator reports it
        project = import_project(self.root)
        problems = validate_project(project)
        self.assertTrue(any("Missing project asset" in p for p in problems))


class TestAnalysis(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = make_project(self.tmp / "proj")
        self.registry = AssetRegistry(self.root)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_image_local_analysis(self):
        path = self.tmp / "img.png"
        make_png(path, size=(320, 180), color=(10, 10, 60, 255))
        info = analyze_image_local(path)
        self.assertEqual(info["width"], 320)
        self.assertEqual(info["height"], 180)
        self.assertFalse(info["transparent"])
        self.assertEqual(info["aspect_ratio"], "16:9")
        self.assertTrue(info["dominant_colors"])
        self.assertEqual(info["background"], "dark")

    def test_transparent_logo_classification(self):
        path = self.tmp / "logo.png"
        make_png(path, size=(420, 140), color=(250, 250, 250, 60))
        record = self.registry.upload(path)
        analyze_asset(record, self.registry)     # no provider → local only
        self.assertEqual(record.classification, "logo")
        self.assertTrue(record.transparent)
        self.assertEqual(record.analysis_status, "analyzed")
        self.assertIn("reveal", record.recommended_usage.lower())

    def test_video_analysis_extracts_frames(self):
        video = self.tmp / "demo.mp4"
        if not make_video(video, seconds=1.2):
            self.skipTest("ffmpeg unavailable")
        record = self.registry.upload(video)
        analyze_asset(record, self.registry)
        self.assertEqual(record.analysis_status, "analyzed")
        self.assertGreater(record.width, 0)
        self.assertGreater(record.duration, 0)
        self.assertTrue(record.frames)
        self.assertTrue((self.root / record.frames[0]).is_file())
        self.assertEqual(record.classification, "footage")
        # ffprobe consistency
        probe = ffprobe_video(self.root / record.filename)
        self.assertGreater(probe.get("fps", 0), 0)

    def test_analysis_failure_reported_honestly(self):
        path = self.tmp / "broken.png"
        path.write_bytes(b"not a png")
        record = self.registry.upload(path)
        analyze_asset(record, self.registry)
        self.assertEqual(record.analysis_status, "failed")
        self.assertIn("failed", record.analysis_message.lower())
        # text-only provider path never fakes vision
        self.assertNotIn("vision", (record.description or "").lower())

    def test_aspect_labels(self):
        self.assertEqual(aspect_label(1920, 1080), "16:9")
        self.assertEqual(aspect_label(1080, 1920), "9:16")
        self.assertEqual(aspect_label(500, 500), "1:1")


class TestAssetContext(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = make_project(self.tmp / "proj")
        self.registry = AssetRegistry(self.root)
        self.logo = self.tmp / "brand_logo.png"
        make_png(self.logo, size=(420, 140), color=(255, 255, 255, 40))
        self.product = self.tmp / "product.png"
        make_png(self.product, size=(640, 480), color=(30, 120, 240, 255))
        self.logo_rec = self.registry.upload(self.logo)
        self.product_rec = self.registry.upload(self.product)
        analyze_asset(self.logo_rec, self.registry)
        analyze_asset(self.product_rec, self.registry)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_inventory_lists_selected_assets(self):
        block = build_asset_block(self.registry)
        self.assertIn("brand_logo.png", block)
        self.assertIn("product.png", block)
        self.assertIn("assets/logos/brand_logo.png", block)
        self.assertIn("Transparency: yes", block)
        self.assertIn("ASSET USAGE RULES", block)
        self.assertIn("supplied by the user", block)

    def test_deselected_asset_excluded(self):
        self.product_rec.selected = False
        self.registry.save()
        block = build_asset_block(self.registry)
        self.assertIn("brand_logo.png", block)
        self.assertNotIn("assets/images/product.png", block)

    def test_usage_preference_respected_in_context(self):
        self.product_rec.usage_hint = "background"
        self.registry.save()
        block = build_asset_block(self.registry)
        self.assertIn("User preference: Background", block)

    def test_prompt_includes_asset_block(self):
        block = build_asset_block(self.registry)
        prompt = build_user_prompt("Use my logo in the final scene", asset_block=block)
        self.assertIn("ASSET-AWARE GENERATION CONTEXT", prompt)
        self.assertIn("brand_logo.png", prompt)
        self.assertIn("Use my logo in the final scene", prompt)

    def test_reference_validation_detects_missing(self):
        files = {"index.html": '<img src="assets/logos/wrong_name.png">'}
        problems = validate_generated_references(self.registry, files)
        self.assertIn("assets/logos/wrong_name.png", problems)

    def test_reference_validation_passes_valid(self):
        rel = self.logo_rec.filename
        files = {"index.html": f'<img src="{rel}"><video src="assets/videos/product.mp4"></video>'}
        problems = validate_generated_references(self.registry, files)
        self.assertIn("assets/videos/product.mp4", problems)   # video not uploaded → missing
        files2 = {"index.html": f'<img src="{rel}">'}
        self.assertEqual(validate_generated_references(self.registry, files2), [])

    def test_repair_prompt_lists_available_assets(self):
        prompt = repair_reference_prompt(["assets/logos/nope.png"], self.registry)
        self.assertIn("assets/logos/nope.png", prompt)
        self.assertIn(self.logo_rec.filename, prompt)
        self.assertIn("Do not remove the uploaded assets", prompt)


class TestGenerationPipeline(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = make_project(self.tmp / "source")
        self.registry = AssetRegistry(self.root)
        self.logo = self.tmp / "brand_logo.png"
        make_png(self.logo, size=(420, 140), color=(255, 255, 255, 40))
        self.logo_rec = self.registry.upload(self.logo)
        analyze_asset(self.logo_rec, self.registry)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_new_project_carries_assets_and_registry(self):
        from core.ai.code_generator import parse_response
        from core.ai.project_generator import copy_project_assets, write_project
        payload = json.dumps({
            "files": {"index.html":
                      '<!doctype html><html><head><meta name="viewport"></head><body>'
                      f'<img src="{self.logo_rec.filename}" id="hero"></body></html>',
                      "styles.css": "body{margin:0}"},
            "duration": 8, "width": 1280, "height": 720, "fps": 30, "summary": "brand"})
        project = parse_response(payload)
        root, _warnings = write_project(project, self.tmp, "Brand", asset_registry=self.registry)
        # asset file copied into the new project
        self.assertTrue((root / self.logo_rec.filename).is_file())
        # registry carried over with valid relative paths
        new_registry = AssetRegistry(root)
        records = new_registry.load()
        self.assertEqual(len(records), 1)
        self.assertTrue((root / records[0].filename).is_file())
        # and the generated project imports with no missing-asset warnings
        imported = import_project(root)
        problems = [p for p in validate_project(imported) if "Missing" in p]
        self.assertEqual(problems, [])
        copied = copy_project_assets(self.root, self.tmp / "manual")
        self.assertTrue(copied)

    def test_generation_worker_validates_asset_references(self):
        from core.ai.code_generator import parse_response
        from workers.ai_generation_worker import AIGenerationWorker
        worker = AIGenerationWorker.__new__(AIGenerationWorker)
        worker.asset_registry = self.registry
        worker.progress = lambda *_: None
        good = parse_response(json.dumps({
            "files": {"index.html": f'<img src="{self.logo_rec.filename}">'},
            "duration": 5, "width": 640, "height": 360, "fps": 30}))
        self.assertEqual(worker._validate_asset_references(good), [])
        bad = parse_response(json.dumps({
            "files": {"index.html": '<img src="assets/logos/missing.png">'},
            "duration": 5, "width": 640, "height": 360, "fps": 30}))
        problems = worker._validate_asset_references(bad)
        self.assertTrue(any("missing.png" in p for p in problems))


class TestAssetPanelIntegration(unittest.TestCase):
    def test_assets_button_beside_generate(self):
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from ui.ai_assistant_panel import AIAssistantPanel
        _app = QApplication.instance() or QApplication([])
        panel = AIAssistantPanel()
        panel.show()
        _app.processEvents()
        panel.show()
        _app.processEvents()
        # both buttons live in the same controls row (visually beside Generate)
        gen_pos = panel.generate_button.mapTo(panel, panel.generate_button.rect().topLeft())
        asset_pos = panel.assets_button.mapTo(panel, panel.assets_button.rect().topLeft())
        self.assertEqual(gen_pos.y(), asset_pos.y())
        self.assertGreater(asset_pos.x(), gen_pos.x())

    def test_assets_dialog_builds_and_uploads(self):
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        _app = QApplication.instance() or QApplication([])
        from ui.assets_dialog import AssetsDialog
        _app = QApplication.instance() or QApplication([])
        tmp = Path(tempfile.mkdtemp())
        try:
            root = make_project(tmp / "proj")
            registry = AssetRegistry(root)
            dialog = AssetsDialog(registry, None, "", "", "")
            image = tmp / "photo.png"
            make_png(image)
            dialog._upload_paths([image])
            self.assertEqual(len(registry.records), 1)
            self.assertEqual(registry.records[0].analysis_status, "analyzed")
            dialog.apply_selection()
            self.assertTrue(registry.records[0].selected)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_ai_assistant_panel_editable_objects_and_tooltips(self):
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from ui.ai_assistant_panel import AIAssistantPanel

        _app = QApplication.instance() or QApplication([])
        panel = AIAssistantPanel()
        self.assertIn("User assets", panel.assets_hint.text())

        panel.set_assets_label("2 assets selected")
        self.assertEqual(panel.assets_hint.text(), "2 assets selected")

        panel.set_editable_objects(True)
        panel.set_editable_objects(True)  # idempotent
        self.assertEqual(panel.mode_label.text().count("Editable Scene Objects ON"), 1)
        self.assertIn("Editable Scene Objects is enabled", panel.assets_hint.toolTip())
        self.assertIn("Editable Scene Objects is enabled", panel.mode_label.toolTip())

        panel.set_editable_objects(False)
        self.assertNotIn("Editable Scene Objects ON", panel.mode_label.text())
        self.assertEqual(panel.assets_hint.toolTip(), "")
        self.assertEqual(panel.mode_label.toolTip(), "")

    def test_main_window_startup_with_editable_scene_objects_enabled(self):
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from config.settings import AppSettings
        from ui.main_window import MainWindow

        _app = QApplication.instance() or QApplication([])
        settings = AppSettings()
        settings.editable_scene_objects_enabled = True
        settings.last_project_dir = ""
        window = MainWindow(settings)
        try:
            panel = window.bottom.ai_panel
            self.assertIn("Editable Scene Objects ON", panel.mode_label.text())
            self.assertIn("Editable Scene Objects is enabled", panel.assets_hint.toolTip())
        finally:
            if hasattr(window.bottom, "resource_monitor_sampler"):
                window.bottom.resource_monitor_sampler.stop()
            window.close()


if __name__ == "__main__":
    unittest.main()
