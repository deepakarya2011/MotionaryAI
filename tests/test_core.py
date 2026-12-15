"""Unit tests for project import, settings, frame math and encoder command building.

Run:  python -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from config.settings import DEMO_PROJECT_DIR, AppSettings  # noqa: E402
from core.asset_manager import AssetManager  # noqa: E402
from core.export_settings import ExportSettings, make_even  # noqa: E402
from core.frame_renderer import make_temp_dir, cleanup_dir  # noqa: E402
from core.local_server import LocalServer  # noqa: E402
from core.project_loader import (  # noqa: E402
    ProjectImportError,
    detect_entry,
    extract_dependencies,
    import_project,
    scan_folder,
    validate_project,
)
from core.project_manager import MotionForgeProject, default_scenes  # noqa: E402
from core.render_queue import JobStatus, RenderJob, RenderQueue  # noqa: E402
from core.timeline import FrameRange, frame_count, frame_time  # noqa: E402
from core.video_encoder import build_encoder_plan, pick_encoder  # noqa: E402
from utils.ffmpeg_utils import FfmpegInfo  # noqa: E402


class TestFrameMath(unittest.TestCase):
    def test_frame_count(self):
        self.assertEqual(frame_count(12, 60), 720)
        self.assertEqual(frame_count(12, 30), 360)
        self.assertEqual(frame_count(10.5, 24), 252)
        self.assertEqual(frame_count(0.001, 60), 1)

    def test_frame_time_is_exact(self):
        self.assertEqual(frame_time(0, 60), 0.0)
        self.assertEqual(frame_time(1, 60), 1 / 60)
        self.assertAlmostEqual(frame_time(359, 30), 11.9666666667, places=9)

    def test_range_counts(self):
        r = FrameRange.from_seconds(0, 12, 30)
        self.assertEqual(r.count, 360)
        self.assertEqual(r.start_frame, 0)
        self.assertEqual(r.end_frame, 360)
        times = [t for _, _, t in r.iter_frames()]
        self.assertEqual(times[0], 0.0)
        self.assertAlmostEqual(times[-1], 359 / 30)
        # strictly increasing, no duplicates or gaps
        diffs = {round(b - a, 9) for a, b in zip(times, times[1:])}
        self.assertEqual(diffs, {round(1 / 30, 9)})

    def test_range_with_offset(self):
        r = FrameRange.from_seconds(2.0, 4.0, 60)
        self.assertEqual(r.count, 120)
        self.assertEqual(r.frame_index(0), 120)
        self.assertAlmostEqual(r.time_of(0), 2.0)

    def test_range_validation(self):
        with self.assertRaises(ValueError):
            FrameRange(0, 0, 30)
        with self.assertRaises(ValueError):
            FrameRange(0, 10, 0)


class TestProjectImport(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mf_test_"))

    def tearDown(self):
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_project(self, files: dict, config: dict | None = None) -> Path:
        for name, content in files.items():
            path = self.tmp / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        if config is not None:
            (self.tmp / "motionforge.json").write_text(json.dumps(config), encoding="utf-8")
        return self.tmp

    def test_detects_index_html(self):
        self._make_project({"index.html": "<html><body>hi</body></html>"})
        files = scan_folder(self.tmp)
        self.assertEqual(detect_entry(self.tmp, files).name, "index.html")
        project = import_project(self.tmp)
        self.assertTrue(project.is_valid())
        self.assertEqual(project.entry, "index.html")

    def test_prefers_animated_html(self):
        self._make_project({
            "about.html": "<html><body>about</body></html>",
            "scene.html": "<html><head><script src='gsap.min.js'></script></head><body>"
                          "<div id='a'></div><script>MotionForge = {duration: 5}</script></body></html>",
        })
        project = import_project(self.tmp)
        self.assertEqual(project.entry, "scene.html")

    def test_config_is_respected(self):
        self._make_project(
            {"index.html": "<html></html>", "main.js": "console.log(1)"},
            config={"project_name": "Cfg", "entry": "index.html", "width": 1080, "height": 1920,
                    "fps": 24, "duration": 7.5, "background": "#101010",
                    "scenes": [{"name": "A", "start": 0, "duration": 3}]},
        )
        p = import_project(self.tmp)
        self.assertEqual((p.name, p.width, p.height, p.fps), ("Cfg", 1080, 1920, 24))
        self.assertEqual(p.duration, 7.5)
        self.assertEqual(p.duration_source, "project")
        self.assertEqual(len(p.scenes), 1)

    def test_duration_detection_from_motionforge_api(self):
        self._make_project({"index.html": "<html><body><script>window.MotionForge={duration: 4.25}</script></body></html>"})
        p = import_project(self.tmp)
        self.assertEqual(p.duration, 4.25)
        self.assertIn(p.duration_source, ("detected", "page", "source scan"))

    def test_scene_detection(self):
        self._make_project({"index.html": "<html></html>", "a.js":
            "const scenes=[{name:'Intro',start:0,duration:2},{name:'Body',start:2,duration:3}];"})
        p = import_project(self.tmp)
        self.assertEqual([s.name for s in p.scenes], ["Intro", "Body"])

    def test_no_html_raises(self):
        self._make_project({"styles.css": "body{}"})
        with self.assertRaises(ProjectImportError):
            import_project(self.tmp)

    def test_empty_folder_raises(self):
        with self.assertRaises(ProjectImportError):
            import_project(self.tmp)

    def test_missing_folder_raises(self):
        with self.assertRaises(ProjectImportError):
            import_project(self.tmp / "does-not-exist")

    def test_missing_dependency_warning(self):
        self._make_project({"index.html": "<html><body><img src='assets/missing.png'></body></html>"})
        p = import_project(self.tmp)
        issues = validate_project(p)
        self.assertTrue(any("missing.png" in i for i in issues))

    def test_dependencies_found(self):
        self._make_project({
            "index.html": "<html><head><link rel='stylesheet' href='css/a.css'>"
                          "<script src='js/app.js'></script>"
                          "<script src='https://cdn.example.com/gsap.js'></script></head></html>",
            "css/a.css": "@font-face{src:url('../fonts/x.woff2')} body{background:url(bg.png)}",
            "js/app.js": "import x from './lib/helper.js';",
            "js/lib/helper.js": "export default 1;",
            "fonts/x.woff2": "x",
        })
        files = scan_folder(self.tmp)
        entry = detect_entry(self.tmp, files)
        missing, remote = extract_dependencies(self.tmp, entry)
        self.assertEqual(missing, ["bg.png"])
        self.assertTrue(any("cdn.example.com" in r for r in remote))

    def test_demo_project_imports(self):
        p = import_project(DEMO_PROJECT_DIR)
        self.assertEqual(p.width, 1920)
        self.assertEqual(p.height, 1080)
        self.assertEqual(p.fps, 60)
        self.assertEqual(p.duration, 12)
        self.assertEqual(len(p.scenes), 4)
        self.assertEqual(p.total_frames, 720)
        issues = validate_project(p)
        # The demo loads GSAP from a CDN: that is an external dependency warning, not an error.
        self.assertTrue(all(i.startswith("Remote/external") for i in issues), issues)

    def test_save_does_not_modify_project_folder(self):
        self._make_project({"index.html": "<html></html>"})
        p = import_project(self.tmp)
        target = p.save(self.tmp / "appdata")
        self.assertTrue(target.exists())
        self.assertFalse((self.tmp / "motionforge.json").exists(), "original folder must stay untouched")
        data = json.loads(target.read_text())
        self.assertEqual(data["entry"], "index.html")


class TestProjectModel(unittest.TestCase):
    def test_default_scenes(self):
        scenes = default_scenes(12, 3)
        self.assertEqual(len(scenes), 3)
        self.assertAlmostEqual(sum(s.duration for s in scenes), 12)
        self.assertEqual(scenes[-1].end, 12)

    def test_scene_lookup(self):
        p = MotionForgeProject(ROOT)
        p.duration = 9
        p.ensure_scenes()
        p.scenes = default_scenes(9, 3)
        self.assertEqual(p.scene_at(0).name, "Scene 1")
        self.assertEqual(p.scene_at(8.9).name, "Scene 3")

    def test_clone_is_independent(self):
        p = MotionForgeProject(ROOT)
        p.scenes = default_scenes(10)
        c = p.clone()
        c.duration = 3
        self.assertEqual(p.duration, 10)
        self.assertEqual(len(c.scenes), 3)

    def test_ensure_scenes_uses_duration(self):
        p = MotionForgeProject(ROOT)
        p.duration = 9
        p.scenes = []
        p.ensure_scenes()
        self.assertEqual(len(p.scenes), 3)
        self.assertEqual(p.scenes[-1].end, 9)
        self.assertEqual(p.scenes[1].name, "Scene 2")


class TestExportSettings(unittest.TestCase):
    def test_even_dimensions(self):
        self.assertEqual(make_even(1081), 1082)
        self.assertEqual(make_even(1080), 1080)
        s = ExportSettings(width=1279, height=719)
        self.assertEqual((s.width % 2, s.height % 2), (0, 0))

    def test_output_path(self):
        s = ExportSettings(output_dir=str(tempfile.gettempdir()), filename="My Clip", format="MP4 H.264")
        self.assertEqual(s.output_path().name, "My Clip.mp4")
        s.filename = "clip.mp4"
        self.assertEqual(s.output_path().name, "clip.mp4")
        png = ExportSettings(output_dir=str(tempfile.gettempdir()), filename="clip.mp4", format="PNG Sequence")
        self.assertEqual(png.extension, "")
        self.assertEqual(png.output_path().suffix, ".mp4")  # plain folder name is kept verbatim
        s.format = "WebM"
        self.assertEqual(s.output_path().suffix, ".webm")
        s.format = "MOV"
        self.assertEqual(s.output_path().suffix, ".mov")
        s.format = "MP4 H.265"
        self.assertEqual(s.output_path().suffix, ".mp4")

    def test_png_sequence_with_plain_name(self):
        s = ExportSettings(output_dir=str(tempfile.gettempdir()), filename="frames", format="PNG Sequence")
        self.assertEqual(s.output_path().suffix, "")
        self.assertEqual(s.output_path().name, "frames")

    def test_crf_from_quality(self):
        self.assertEqual(ExportSettings(quality="Draft").effective_crf, 30)
        self.assertEqual(ExportSettings(quality="Ultra").effective_crf, 14)
        self.assertEqual(ExportSettings(quality="Ultra", crf=20).effective_crf, 20)

    def test_roundtrip(self):
        s = ExportSettings(width=1920, height=1080, fps=30, duration=5, quality="Medium")
        s2 = ExportSettings.from_dict(s.to_dict())
        self.assertEqual(s2.fps, 30)
        self.assertEqual(s2.quality, "Medium")


class TestEncoderPlan(unittest.TestCase):
    def _ff(self, encoders):
        info = FfmpegInfo(ffmpeg="ffmpeg", ffprobe="ffprobe", version="8.0", encoders=list(encoders))
        info.hardware_encoders = [e for e in encoders if "nvenc" in e]
        return info

    def _hardware_verified(self, name):
        """Give the encoder plan the same verified-hardware view the app uses.

        :func:`core.video_encoder._hw_report` asks :mod:`utils.hardware` for a
        smoke-tested report; a listed-but-unusable encoder must never be picked.
        ``name=None`` simulates "nothing verified on this machine".
        """
        from contextlib import contextmanager
        from unittest import mock

        from utils.hardware import EncoderProbe, HardwareReport

        probes = [EncoderProbe(name=n, vendor="NVIDIA", listed=True, verified=True)
                  for n in ([name] if name else [])]
        report = HardwareReport(probes=probes, detected_at=1.0)

        @contextmanager
        def _ctx():
            with mock.patch("core.video_encoder._hw_report", return_value=report):
                yield

        return _ctx()

    def test_h264_cpu(self):
        s = ExportSettings(fps=30, duration=2, quality="High")
        plan = build_encoder_plan(s, self._ff(["libx264", "libx265"]), Path("frames"), Path("out.mp4"), 60, 640, 360)
        cmd = plan.commands[0]
        self.assertIn("libx264", cmd)
        self.assertIn("18", cmd)  # CRF for High
        self.assertIn("30", cmd)
        self.assertFalse(plan.hardware)

    def test_hevc(self):
        s = ExportSettings(fps=60, duration=2, format="MP4 H.265")
        plan = build_encoder_plan(s, self._ff(["libx264", "libx265"]), Path("f"), Path("out.mp4"), 120, 640, 360)
        self.assertIn("libx265", plan.commands[0])
        self.assertIn("hvc1", plan.commands[0])

    def test_nvenc_when_available(self):
        s = ExportSettings(fps=60, duration=2, use_nvenc=True)
        with self._hardware_verified("h264_nvenc"):
            plan = build_encoder_plan(s, self._ff(["libx264", "h264_nvenc"]), Path("f"),
                                      Path("out.mp4"), 120, 640, 360)
        self.assertIn("h264_nvenc", plan.commands[0])
        self.assertTrue(plan.hardware)

    def test_listed_but_unverified_nvenc_uses_cpu(self):
        # FFmpeg listing an encoder is not proof the GPU/driver can use it.
        s = ExportSettings(fps=60, duration=2, use_nvenc=True)
        with self._hardware_verified(None):
            plan = build_encoder_plan(s, self._ff(["libx264", "h264_nvenc"]), Path("f"),
                                      Path("out.mp4"), 120, 640, 360)
        self.assertIn("libx264", plan.commands[0])
        self.assertFalse(plan.hardware)

    def test_nvenc_fallback_to_cpu(self):
        s = ExportSettings(fps=60, duration=2, use_nvenc=True)
        with self._hardware_verified(None):
            plan = build_encoder_plan(s, self._ff(["libx264"]), Path("f"), Path("out.mp4"), 120, 640, 360)
        self.assertIn("libx264", plan.commands[0])

    def test_webm_vp9(self):
        s = ExportSettings(fps=30, duration=1, format="WebM")
        plan = build_encoder_plan(s, self._ff(["libvpx-vp9"]), Path("f"), Path("out.webm"), 30, 640, 360)
        self.assertIn("libvpx-vp9", plan.commands[0])
        self.assertIn("webm", plan.commands[0])

    def test_png_sequence(self):
        s = ExportSettings(format="PNG Sequence", fps=24, duration=1)
        plan = build_encoder_plan(s, self._ff(["libx264"]), Path("f"), Path("seq_out"), 24, 640, 360)
        self.assertIn("frame_%06d.png", " ".join(plan.commands[0]))

    def test_scale_filter_only_when_needed(self):
        s = ExportSettings(width=1920, height=1080, render_scale=2)
        plan = build_encoder_plan(s, self._ff(["libx264"]), Path("f"), Path("o.mp4"), 10, 3840, 2160)
        self.assertTrue(any(a.startswith("scale=1920:1080:flags=lanczos") for a in plan.commands[0]))

    def test_pick_encoder_unsupported(self):
        from core.video_encoder import EncodingError

        with self.assertRaises(EncodingError):
            pick_encoder(ExportSettings(codec="prores"), self._ff(["libx264"]))


class TestRenderQueue(unittest.TestCase):
    def test_queue(self):
        q = RenderQueue()
        j = q.add(RenderJob(name="a", project_root=ROOT, entry="index.html", settings=ExportSettings()))
        self.assertEqual(q.pending(), [j])
        j.status = JobStatus.COMPLETED
        self.assertEqual(q.completed_count, 1)
        q.clear_finished()
        self.assertEqual(q.jobs, [])

    def test_eta_text(self):
        j = RenderJob(name="a", project_root=ROOT, entry="i", settings=ExportSettings())
        j.eta_seconds = 75
        self.assertEqual(j.eta_text, "1m 15s")


class TestLocalServerAndAssets(unittest.TestCase):
    def test_server_serves_files(self):
        tmp = Path(tempfile.mkdtemp(prefix="mf_srv_"))
        (tmp / "index.html").write_text("<html>ok</html>", encoding="utf-8")
        with LocalServer(tmp) as server:
            from urllib.request import urlopen

            body = urlopen(server.url_for("index.html"), timeout=5).read().decode()
            self.assertIn("ok", body)
            self.assertTrue(server.base_url.startswith("http://127.0.0.1:"))

    def test_asset_manager(self):
        tmp = Path(tempfile.mkdtemp(prefix="mf_assets_"))
        (tmp / "index.html").write_text("<html><img src='img/a.png'><audio src='snd/b.mp3'></audio></html>")
        (tmp / "img").mkdir()
        (tmp / "img" / "a.png").write_bytes(b"fake")
        (tmp / "snd").mkdir()
        (tmp / "snd" / "b.mp3").write_bytes(b"fake")
        am = AssetManager(tmp)
        assets = am.refresh(tmp, tmp / "index.html")
        kinds = sorted(a.kind for a in assets)
        self.assertEqual(kinds, ["audio", "image"])
        cats = am.categories()
        self.assertEqual(len(cats["image"]), 1)
        self.assertEqual(am.missing, [])

    def test_import_files_copies(self):
        tmp = Path(tempfile.mkdtemp(prefix="mf_import_"))
        (tmp / "index.html").write_text("<html></html>")
        src = Path(tempfile.mkdtemp(prefix="mf_src_")) / "pic.png"
        src.write_bytes(b"xx")
        am = AssetManager(tmp)
        am.refresh()
        out = am.import_files([str(src)])
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].parent.name, "images")

    def test_temp_dir_cleanup(self):
        d = make_temp_dir("unit_")
        (d / "x.png").write_bytes(b"1")
        self.assertTrue(d.exists())
        cleanup_dir(d)
        self.assertFalse(d.exists())


class TestSettings(unittest.TestCase):
    def test_recent_projects_de_duplicate(self):
        s = AppSettings()
        s.add_recent(str(ROOT))
        s.add_recent(str(ROOT))
        self.assertEqual(len([r for r in s.recent_projects if Path(r) == ROOT]), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
