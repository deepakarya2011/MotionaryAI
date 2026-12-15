"""End-to-end render tests against the bundled demo project.

These tests launch Chromium and FFmpeg (slow, ~1-3 min).  They validate the
complete workflow described in the specification:

    1. project imports      -> 2. preview page loads   -> 3. play / pause / seek
    4. restart              -> 5. frame seeking        -> 6. 30 fps export
    7. 60 fps export        -> 8. video plays (decodes)-> 9. duration correct
    10. worker reports progress events in order

Run:  python -m pytest tests/test_render_pipeline.py -v -s
  or: python tests/test_render_pipeline.py
"""
from __future__ import annotations

import os
import sys
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", "")

from config.settings import DEMO_PROJECT_DIR  # noqa: E402
from core.export_settings import ExportSettings  # noqa: E402
from core.frame_renderer import (  # noqa: E402
    FrameRenderer,
    RenderOptions,
    cleanup_dir,
    make_temp_dir,
)
from core.project_loader import import_project  # noqa: E402
from core.timeline import frame_count  # noqa: E402
from core.video_encoder import (  # noqa: E402
    build_encoder_plan,
    motion_blur_plan,
    run_encoder,
    temporal_subsamples,
)
from utils.ffmpeg_utils import detect_ffmpeg, media_summary, probe_media  # noqa: E402
from utils.system_info import chromium_status  # noqa: E402

FF = detect_ffmpeg()
CHROMIUM_OK, CHROMIUM_MSG = chromium_status()
OUTPUT_DIR = ROOT / "output" / "tests"


def setUpModule() -> None:
    if not CHROMIUM_OK:
        raise unittest.SkipTest(f"Chromium unavailable: {CHROMIUM_MSG}")
    if not FF.available:
        raise unittest.SkipTest("FFmpeg/FFprobe unavailable")


def _pixel_diff(a: Path, b: Path) -> float:
    """Mean absolute difference of two PNGs (0..255) using the browser's own decoder."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        result = page.evaluate(
            """async ([a, b]) => {
                const load = (src) => new Promise((res, rej) => {
                    const img = new Image(); img.onload = () => res(img); img.onerror = rej; img.src = src;
                });
                const [ia, ib] = await Promise.all([load(a), load(b)]);
                const w = 320, h = Math.round(320 * ia.height / ia.width);
                const draw = (img) => {
                    const c = document.createElement('canvas'); c.width = w; c.height = h;
                    const ctx = c.getContext('2d'); ctx.drawImage(img, 0, 0, w, h);
                    return ctx.getImageData(0, 0, w, h).data;
                };
                const da = draw(ia), db = draw(ib);
                let sum = 0;
                for (let i = 0; i < da.length; i += 4) {
                    sum += Math.abs(da[i] - db[i]) + Math.abs(da[i+1] - db[i+1]) + Math.abs(da[i+2] - db[i+2]);
                }
                return sum / (da.length / 4) / 3;
            }""",
            ["data:image/png;base64," + _b64(a), "data:image/png;base64," + _b64(b)],
        )
        browser.close()
        return float(result)


def _b64(path: Path) -> str:
    import base64

    return base64.b64encode(path.read_bytes()).decode()


def _sig(path: Path) -> int:
    """Cheap content signature: PNG hashes for frames produced at different times."""
    import hashlib

    return int(hashlib.md5(path.read_bytes()).hexdigest()[:12], 16)


class TestPreviewControls(unittest.TestCase):
    """Preview controls: play, pause, restart and frame seeking."""

    renderer: FrameRenderer

    def setUp(self) -> None:
        self.project = import_project(DEMO_PROJECT_DIR)
        self.renderer = FrameRenderer(self.project.root, self.project.entry)
        self.renderer.start(RenderOptions(width=1280, height=720, fps=30, duration=self.project.duration))

    def tearDown(self) -> None:
        self.renderer.stop()

    def test_runtime_api_detected(self) -> None:
        probe = self.renderer.controller.probe()
        self.assertTrue(probe.has_api, "demo project must expose window.MotionForge")
        self.assertAlmostEqual(probe.duration_hint, 12.0)
        self.assertEqual(probe.fps_hint, 60)

    def _seek_times(self) -> list:
        page = self.renderer._page
        page.evaluate("() => window.__mf.prepare({durationMs: 12000})")
        values = []
        for t in (0.0, 1.5, 3.25, 6.0, 9.5, 11.9):
            page.evaluate("t => window.__mf.go(t)", t * 1000)
            values.append(page.evaluate("() => window.MotionForge.time()"))
        return values

    def test_exact_seeking(self) -> None:
        values = self._seek_times()
        for expected, actual in zip((0.0, 1.5, 3.25, 6.0, 9.5, 11.9), values):
            self.assertAlmostEqual(actual, expected, places=3)

    def test_rewind_is_deterministic(self) -> None:
        first = self._seek_times()
        page = self.renderer._page
        page.evaluate("t => window.__mf.go(t)", 12000)  # jump to the end first
        second = self._seek_times()
        self.assertEqual(first, second, "seeking must be idempotent (no state drift)")

    def test_restart_returns_to_zero(self) -> None:
        page = self.renderer._page
        page.evaluate("() => window.__mf.prepare({durationMs: 12000})")
        page.evaluate("t => window.__mf.go(t)", 8000)
        page.evaluate("t => window.__mf.go(t)", 0)
        self.assertEqual(page.evaluate("() => window.MotionForge.time()"), 0)

    def test_play_pause_live(self) -> None:
        page = self.renderer._page
        page.evaluate("() => window.__mf.live()")
        page.evaluate("() => window.MotionForge.play()")
        time.sleep(0.6)
        t_playing = page.evaluate("() => window.MotionForge.time()")
        page.evaluate("() => window.MotionForge.pause()")
        time.sleep(0.3)
        t_paused = page.evaluate("() => window.MotionForge.time()")
        time.sleep(0.4)
        t_after = page.evaluate("() => window.MotionForge.time()")
        self.assertGreater(t_playing, 0.1, "animation should advance while playing")
        self.assertAlmostEqual(t_paused, t_after, places=6, msg="pause must stop the animation")

    def test_frames_differ_across_time(self) -> None:
        frames_dir = make_temp_dir("seek_")
        try:
            page = self.renderer._page
            page.evaluate("([o, t]) => window.__mf.prepareFrame(o, t)", [{"durationMs": 12000}, 0])
            sigs = {}
            for t in (0.5, 2.0, 4.5, 7.5, 10.5):
                page.evaluate("t => window.__mf.go(t)", t * 1000)
                time.sleep(0.05)
                path = frames_dir / f"t{t}.png"
                page.screenshot(path=str(path))
                sigs[t] = _sig(path)
            self.assertEqual(len(set(sigs.values())), len(sigs), "each timestamp needs a distinct frame")
        finally:
            cleanup_dir(frames_dir)


class TestRenderWorkflow(unittest.TestCase):
    """Full export via the same code path the GUI worker uses."""

    project = None

    @classmethod
    def setUpClass(cls) -> None:
        cls.project = import_project(DEMO_PROJECT_DIR)
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    def _render(self, fps: int, duration: float, name: str, quality: str = "Medium",
                width: int = 1280, height: int = 720) -> tuple:
        settings = ExportSettings(
            width=width, height=height, fps=fps, duration=duration, format="MP4 H.264",
            quality=quality, output_dir=str(OUTPUT_DIR), filename=name,
        )
        frames_dir = make_temp_dir(f"e2e_{fps}_")
        decisions = []
        renderer = FrameRenderer(self.project.root, self.project.entry)
        try:
            renderer.start(RenderOptions(width=width, height=height, fps=fps, duration=duration))
            total = frame_count(duration, fps)
            seen = []

            def on_frame(i, n, t):
                seen.append((i, n, t))

            info = renderer.render_frames(
                RenderOptions(width=width, height=height, fps=fps, duration=duration),
                frames_dir, on_frame=on_frame,
                on_control=lambda c: decisions.append(c),
            )
        finally:
            renderer.stop()
        self.assertEqual(info["frames"], total)
        # frames are complete, ordered and use exact timestamps
        self.assertEqual([s[0] for s in seen], list(range(total)))
        self.assertTrue(all(s[1] == total for s in seen))
        self.assertAlmostEqual(seen[1][2], 1 / fps)
        # Motion blur writes several sub-frame samples per output frame
        # (f_000000_0.png ...), so count complete output frames, not files.
        pngs = sorted(frames_dir.glob("f_*.png"))
        captured_frames = {name.name.split("_")[1].split(".")[0] for name in pngs}
        self.assertEqual(len(captured_frames), total, "no missing frames")
        source_dir = frames_dir
        blend_dir = None
        if temporal_subsamples(frames_dir) > 1:
            # This helper captures in a simple loop (no motion-blur averaging), so
            # combine the sub-frame samples exactly as RenderWorker does.
            blend_dir = make_temp_dir("e2e_blend_")
            run_encoder(motion_blur_plan(FF.ffmpeg, frames_dir, fps, blend_dir,
                                         total, temporal_subsamples(frames_dir)), total, lambda p: None)
            source_dir = blend_dir
        plan = build_encoder_plan(settings, FF, source_dir, settings.output_path(), total, width, height)
        progress = []
        run_encoder(plan, total, lambda p: progress.append(p))
        self.assertGreater(len(progress), 1)
        self.assertEqual(progress[-1], 1.0)
        cleanup_dir(frames_dir)
        cleanup_dir(blend_dir)
        return settings.output_path(), decisions

    def _check_video(self, path: Path, fps: int, duration: float, width: int, height: int) -> dict:
        self.assertTrue(path.exists(), f"missing output {path}")
        summary = media_summary(probe_media(FF.ffprobe, str(path)))
        self.assertEqual((summary["width"], summary["height"]), (width, height))
        self.assertEqual(summary["video_codec"], "h264")
        self.assertAlmostEqual(summary["fps"], fps, delta=0.01)
        self.assertAlmostEqual(summary["duration"], duration, delta=max(0.12, 2.0 / fps))
        self.assertEqual(summary["nb_frames"], frame_count(duration, fps))
        # decodes end-to-end without errors
        from utils.ffmpeg_utils import run_hidden

        res = run_hidden([FF.ffmpeg, "-v", "error", "-i", str(path), "-f", "null", "-"], timeout=300)
        self.assertEqual(res.returncode, 0, (res.stderr or b"").decode("utf-8", "replace"))
        return summary

    def test_01_deterministic_control_mode(self) -> None:
        out, decisions = self._render(30, 2.0, "e2e_mode_check")
        self.assertEqual(decisions[0]["mode"], "api")

    def test_02_export_30fps(self) -> None:
        out, _ = self._render(30, 3.0, "e2e_30fps", quality="Medium")
        summary = self._check_video(out, 30, 3.0, 1280, 720)
        self.assertEqual(summary["nb_frames"], 90)

    def test_03_export_60fps(self) -> None:
        out, _ = self._render(60, 3.0, "e2e_60fps", quality="High")
        summary = self._check_video(out, 60, 3.0, 1280, 720)
        self.assertEqual(summary["nb_frames"], 180)

    def test_04_export_vertical_custom_size(self) -> None:
        out, _ = self._render(24, 1.5, "e2e_vertical", width=1080, height=1920)
        self._check_video(out, 24, 1.5, 1080, 1920)


class TestRenderWorkerSignals(unittest.TestCase):
    """The Qt worker must report ordered progress and never block the GUI thread."""

    def test_worker_progress_and_completion(self) -> None:
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance() or QApplication([])
        from core.render_queue import JobStatus, RenderJob
        from workers.render_worker import RenderWorker

        project = import_project(DEMO_PROJECT_DIR)
        settings = ExportSettings(width=640, height=360, fps=30, duration=1.5, quality="Draft",
                                  output_dir=str(OUTPUT_DIR), filename="worker_signal_test")
        job = RenderJob(name="worker-test", project_root=project.root, entry=project.entry,
                        settings=settings, output_path=settings.output_path())
        worker = RenderWorker([job], FF)
        events = []
        worker.job_status.connect(lambda jid, st, msg: events.append(("status", st, msg)))
        worker.job_progress.connect(lambda jid, pct, f, t, s, e: events.append(("progress", pct, f, t)))
        worker.job_finished.connect(lambda jid, ok, msg: events.append(("finished", ok, msg)))

        done = threading.Event()
        worker.queue_done.connect(done.set)
        ticker = {"ticks": 0}

        def gui_tick():
            ticker["ticks"] += 1
            if not done.is_set():
                from PySide6.QtCore import QTimer

                QTimer.singleShot(20, gui_tick)

        worker.start()
        gui_tick()
        deadline = time.time() + 300
        while not done.is_set() and time.time() < deadline:
            app.processEvents()
            time.sleep(0.01)
        worker.wait(5000)
        self.assertTrue(done.is_set(), "worker did not finish")
        self.assertGreater(ticker["ticks"], 5, "GUI event loop must keep running during render")
        frames = [e for e in events if e[0] == "progress"]
        self.assertGreater(len(frames), 3)
        self.assertTrue(any(e[0] == "finished" and e[1] for e in events), events[-3:])
        self.assertEqual(job.status, JobStatus.COMPLETED)
        self.assertTrue(job.output_path.exists())
        summary = media_summary(probe_media(FF.ffprobe, str(job.output_path)))
        self.assertAlmostEqual(summary["duration"], 1.5, delta=0.1)


class TestFallbackProject(unittest.TestCase):
    """A project without the MotionForge API still renders (CSS/rAF fallback)."""

    @classmethod
    def setUpClass(cls) -> None:
        import tempfile

        cls.tmp = Path(tempfile.mkdtemp(prefix="mf_fallback_"))
        (cls.tmp / "index.html").write_text(
            """<!DOCTYPE html><html><head><style>
            body { margin:0; background:#111; }
            .box { width:120px; height:120px; background:#4f8cff; margin:60px;
                   animation: slide 1.5s linear infinite; }
            @keyframes slide { from { transform: translateX(0); } to { transform: translateX(400px); } }
            </style></head><body><div class="box"></div></body></html>""",
            encoding="utf-8",
        )

    def test_css_fallback_seek(self) -> None:
        project = import_project(self.tmp)
        renderer = FrameRenderer(project.root, project.entry)
        try:
            renderer.start(RenderOptions(width=640, height=360, fps=30, duration=1.5))
            frames_dir = make_temp_dir("fallback_")
            info = renderer.render_frames(
                RenderOptions(width=640, height=360, fps=30, duration=1.5), frames_dir, on_control=None
            )
            self.assertEqual(info["frames"], 45)
            sigs = {_sig(next(frames_dir.glob(f"f_{i:06d}_*.png"), frames_dir / f"f_{i:06d}.png"))
                    for i in (0, 15, 40)}
            self.assertGreater(len(sigs), 1, "CSS animations must be baked per timestamp")
            cleanup_dir(frames_dir)
        finally:
            renderer.stop()


if __name__ == "__main__":
    unittest.main(verbosity=2)
