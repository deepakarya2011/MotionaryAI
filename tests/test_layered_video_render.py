"""Real end-to-end layered rendering & pixel-composition tests for Voiceover to Motion.

Verifies without mocking pixel outputs:
1. Original uploaded video appears as Layer 1 background when Background Mode is ON.
2. Original video is excluded when Background Mode is OFF.
3. Layer 2 + Layer 3 Chromium overlay capture preserves real alpha transparency (alpha == 0 pixels).
4. Layer 2 graphics & Layer 3 Roman-script Hinglish captions appear above the source video in final MP4.
5. Hinglish captions vs English semantic transcript remain separate and timestamp-aligned.
6. Caption toggle & Motion Graphics toggle act independently without breaking Layer 1 video.
7. Separate voiceover keeps the original video background and narration audio in the final MP4.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.ai.task_providers import TaskProviders  # noqa: E402
from core.export_settings import ExportSettings  # noqa: E402
from core.face_tracking import FaceTrack, FaceTrackSet  # noqa: E402
from core.frame_renderer import FrameRenderer, RenderOptions  # noqa: E402
from core.render_queue import JobStatus, RenderJob  # noqa: E402
from core.scene_objects import load_document  # noqa: E402
from core.video_understanding import VideoUnderstanding  # noqa: E402
from core.voiceover_motion import (  # noqa: E402
    PlanEntry,
    assemble_motion_document,
    build_plan_prompt,
    captions_from_segments,
    has_devanagari,
    plan_to_planned_scene,
    plan_windows,
    to_english_semantic_transcript,
    to_hinglish_captions,
)
from core.voiceover_options import GenerationOptions, caption_preset  # noqa: E402
from utils.ffmpeg_utils import detect_ffmpeg, probe_media  # noqa: E402
from workers.render_worker import RenderWorker  # noqa: E402
from workers.voiceover_motion_worker import VoiceoverMotionWorker  # noqa: E402

FF = detect_ffmpeg("", "")
HAS_FFMPEG = bool(FF.available)


def _has_playwright() -> bool:
    try:
        from playwright.sync_api import sync_playwright  # noqa: F401
        return True
    except Exception:
        return False


HAS_PLAYWRIGHT = _has_playwright()


def _make_colored_video(target: Path, color: str = "#e63946", duration: float = 3.0,
                        freq: int = 440, with_audio: bool = True) -> Path:
    cmd = [
        FF.ffmpeg, "-y", "-v", "error",
        "-f", "lavfi", "-i", f"color=c={color}:s=320x180:r=10:d={duration}",
    ]
    if with_audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency={freq}:duration={duration}"]
        cmd += ["-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac"]
    else:
        cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-an"]
    cmd.append(str(target))
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=45)
    if res.returncode != 0:
        raise RuntimeError(res.stderr)
    return target


def _extract_frame(video: Path, time_sec: float, out_png: Path) -> Path:
    res = subprocess.run(
        [
            FF.ffmpeg, "-y", "-v", "error",
            "-ss", f"{time_sec:.3f}", "-i", str(video),
            "-frames:v", "1", str(out_png),
        ],
        capture_output=True, text=True, timeout=30,
    )
    if res.returncode != 0:
        raise RuntimeError(res.stderr)
    return out_png


def _render_project_mp4(project_dir: Path, out_mp4: Path, duration: float,
                        audio_source: str = "") -> Path:
    settings = ExportSettings(
        width=320, height=180, fps=10, duration=duration,
        format="MP4 H.264", codec="libx264", encoder="libx264",
        perf_mode="Draft", audio_source=audio_source,
        output_dir=str(out_mp4.parent), filename=out_mp4.stem,
    )
    job = RenderJob(
        name="Layered Test", project_root=project_dir, entry="index.html",
        settings=settings, output_path=out_mp4,
    )
    worker = RenderWorker([job], FF, cdp_capture=True)
    worker.run()
    if job.status != JobStatus.COMPLETED:
        raise RuntimeError(f"Render failed: {job.status} - {job.error or job.message}")
    return out_mp4


class TestHinglishAndEnglishTranscriptSeparation(unittest.TestCase):
    def test_hinglish_captions_and_english_semantic_transcript_alignment(self):
        raw_segments = [
            {"id": 1, "start": 0.0, "end": 2.5, "text": "आज हम AI agents के बारे में जानेंगे।"},
            {"id": 2, "start": 2.5, "end": 5.0, "text": "यह API और database को जोड़ता है।"},
        ]

        def fake_ai(sys_p, _user_p):
            if "Roman-script Hinglish" in sys_p:
                return json.dumps({"segments": [
                    {"id": 1, "text": "Aaj hum AI agents ke baare mein jaanenge."},
                    {"id": 2, "text": "Yeh API aur database ko jodta hai."},
                ]})
            return json.dumps({"segments": [
                {"id": 1, "text": "Today we will learn about AI agents."},
                {"id": 2, "text": "It connects APIs and databases."},
            ]})

        hinglish = to_hinglish_captions(raw_segments, "hi", ai_fn=fake_ai)
        english = to_english_semantic_transcript(raw_segments, "hi", ai_fn=fake_ai)

        self.assertEqual(len(hinglish), 2)
        self.assertEqual(len(english), 2)
        for idx in range(2):
            self.assertFalse(has_devanagari(hinglish[idx]["text"]))
            self.assertEqual(hinglish[idx]["start"], raw_segments[idx]["start"])
            self.assertEqual(hinglish[idx]["end"], raw_segments[idx]["end"])
            self.assertEqual(english[idx]["start"], raw_segments[idx]["start"])
            self.assertEqual(english[idx]["end"], raw_segments[idx]["end"])
        self.assertIn("AI agents", hinglish[0]["text"])
        self.assertIn("Today we will learn", english[0]["text"])
        self.assertNotEqual(hinglish[0]["text"], english[0]["text"])

        # Fallback without AI must still strip Devanagari from Hinglish captions cleanly.
        offline_hinglish = to_hinglish_captions(raw_segments, "hi", ai_fn=None)
        self.assertFalse(has_devanagari(offline_hinglish[0]["text"]))
        self.assertIn("AI agents", offline_hinglish[0]["text"])

        # Planning prompt receives English semantic meaning alongside narration.
        windows = plan_windows(raw_segments, 5.0)
        prompt = build_plan_prompt(windows, 5.0, "hi", True, semantic_segments=english)
        self.assertIn("Today we will learn about AI agents.", prompt)

    def test_face_protection_moves_overlapping_graphics_and_captions(self):
        tracks = FaceTrackSet(tracks=[
            FaceTrack(track_id=1, samples=[(0.0, {"x": 0.02, "y": 0.05, "w": 0.45, "h": 0.45}),
                                           (3.0, {"x": 0.02, "y": 0.05, "w": 0.45, "h": 0.45})]),
        ])
        understanding = VideoUnderstanding(face_tracks=tracks)
        entry = PlanEntry(
            index=0, scene_id="scene_1", name="Scene 1", start=0.0, end=3.0,
            narration="AI agents architecture", concept="Architecture card",
            graphic_type="text", animation_style="slide-up",
            placement={"x": 0.06, "y": 0.10, "w": 0.40, "h": 0.22},
        )
        planned = [plan_to_planned_scene(entry, {}, 320, 180, 10, {})]
        caps = captions_from_segments([{"start": 0.2, "end": 2.6, "text": "Aaj hum AI agents dekhenge."}], 3.0, "hi-Latn")
        doc = assemble_motion_document(
            planned, {"duration": 3.0, "is_video": True, "language": "hi"},
            GenerationOptions(face_protection=True), caption_preset("Minimal Clean"),
            captions=caps, understanding=understanding,
            source={"src": "assets/media/source.mp4", "kind": "video", "width": 320, "height": 180, "fit": "cover"},
            width=320, height=180, fps=10,
        )
        objs = doc["scenes"][0]["objects"]
        headline = next(o for o in objs if o.get("id") == "scene_1_headline")
        self.assertTrue(headline.get("face_safe") or headline.get("x", 0) > 0.45 or headline.get("y", 0) > 0.48)


@unittest.skipUnless(HAS_FFMPEG and HAS_PLAYWRIGHT, "FFmpeg and Playwright required for real pixel render tests")
class TestLayeredVideoMP4Composition(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mf_layered_mp4_"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run_worker(self, video: Path, voiceover: str = "",
                    options: GenerationOptions | None = None) -> tuple[Path, dict]:
        options = options or GenerationOptions()
        providers = TaskProviders()
        dur = 3.0

        def transcribe_fn(_audio, _d):
            return {
                "language": "hi", "language_name": "Hindi",
                "transcript": "आज हम AI agents के बारे में जानेंगे।",
                "segments": [{"start": 0.1, "end": 2.7, "text": "आज हम AI agents के बारे में जानेंगे।"}],
                "words": [],
            }

        def plan_fn(_sys, _user):
            return json.dumps({
                "summary": "AI agents visual",
                "scenes": [{
                    "id": "scene_1", "name": "AI Agents", "start": 0.0, "end": dur,
                    "narration": "आज हम AI agents के बारे में जानेंगे।",
                    "concept": "AI Agents Architecture", "graphic_type": "mixed",
                    "animation_style": "fade",
                    "placement": {"x": 0.06, "y": 0.08, "w": 0.45, "h": 0.20},
                    "video_background": "use" if options.original_video_background else "none",
                }],
            })

        worker = VoiceoverMotionWorker(
            None, providers, str(video), voiceover, options, self.tmp,
            project_name="Layered Render Test", ffmpeg=FF, width=320, height=180, fps=10,
            caption_design="Minimal Clean", transcribe_fn=transcribe_fn, plan_fn=plan_fn,
            generate_fn=lambda _s, _u: "", run_generation=True, join_sequences=True,
        )
        results, errors = [], []
        worker.result.connect(results.append)
        worker.error.connect(lambda *a: errors.append(a))
        worker.run()
        self.assertEqual(errors, [])
        self.assertTrue(results)
        return Path(results[0]["folder"]), results[0]

    def test_real_transparent_overlay_over_source_video_and_toggle_off(self):
        from PySide6.QtGui import QImage

        src_video = _make_colored_video(self.tmp / "vivid_red.mp4", color="#e63946", duration=3.0, freq=520)
        folder, payload = self._run_worker(src_video)

        # 1. Hinglish captions + English semantic transcript + transparent scene background check.
        gen_dir = Path(payload["generation_dir"])
        tjson = json.loads((gen_dir / "transcript.json").read_text(encoding="utf-8"))
        self.assertFalse(has_devanagari(tjson["hinglish_captions"][0]["text"]))
        doc = load_document(folder / "scene_objects.json")
        self.assertEqual((doc.get("source") or {}).get("src"), "assets/media/source.mp4")
        self.assertTrue((doc["scenes"][0].get("background") or {}).get("transparent"))

        # 2. Chromium overlay capture must preserve real alpha == 0 pixels.
        png_dir = self.tmp / "alpha_probe"
        renderer = FrameRenderer(folder, "index.html")
        try:
            renderer.start(RenderOptions(
                width=320, height=180, fps=10, duration=0.4,
                transparent=True, overlay_only=True, background="transparent",
            ))
            renderer.render_frames(
                RenderOptions(width=320, height=180, fps=10, duration=0.4,
                              transparent=True, overlay_only=True, background="transparent"),
                png_dir,
            )
        finally:
            renderer.stop()
        png_files = sorted(png_dir.glob("*.png"))
        self.assertTrue(png_files)
        probe_png = QImage(str(png_files[-1]))
        self.assertFalse(probe_png.isNull())
        # Right corner pixel is empty -> must be alpha 0 (transparent background revealed).
        self.assertEqual(probe_png.pixelColor(310, 10).alpha(), 0)

        # 3. Render real final MP4 with Background Mode ON -> red video appears behind graphics & captions.
        narration = str(folder / "assets" / "media" / "narration.m4a")
        mp4_on = _render_project_mp4(folder, self.tmp / "out_bg_on.mp4", 3.0, audio_source=narration)
        info_on = probe_media(FF.ffprobe, str(mp4_on))
        self.assertTrue(any(s.get("codec_type") == "audio" for s in info_on.get("streams") or []))
        frame_on = QImage(str(_extract_frame(mp4_on, 1.5, self.tmp / "frame_on.png")))
        bg_px = frame_on.pixelColor(305, 12)
        self.assertGreater(bg_px.red(), 180, f"Expected red background video, got {bg_px.name()}")
        self.assertLess(bg_px.green(), 90)
        self.assertLess(bg_px.blue(), 90)
        # Overlay card/text pixels appear above the red background cleanly (different from solid red).
        changed = 0
        for y in range(20, 175, 4):
            for x in range(20, 300, 6):
                c = frame_on.pixelColor(x, y)
                if abs(c.red() - bg_px.red()) > 25 or abs(c.green() - bg_px.green()) > 25:
                    changed += 1
        self.assertGreater(changed, 25, "Expected visible motion graphics / caption overlay above video")

        # 4. Separate voiceover keeps original video as Layer 1 background.
        voice_wav = _make_colored_video(self.tmp / "sep_voice.mp4", color="#000000", duration=3.0, freq=700)
        sep_folder, _ = self._run_worker(src_video, voiceover=str(voice_wav))
        sep_mp4 = _render_project_mp4(sep_folder, self.tmp / "out_sep.mp4", 3.0,
                                      audio_source=str(sep_folder / "assets" / "media" / "narration.m4a"))
        sep_frame = QImage(str(_extract_frame(sep_mp4, 1.2, self.tmp / "sep_frame.png")))
        self.assertGreater(sep_frame.pixelColor(305, 12).red(), 180)

        # 5. Background Mode OFF -> source video excluded from final MP4.
        off_folder, _ = self._run_worker(
            src_video,
            options=GenerationOptions(original_video_background=False),
        )
        off_doc = load_document(off_folder / "scene_objects.json")
        self.assertIsNone(off_doc.get("source"))
        mp4_off = _render_project_mp4(off_folder, self.tmp / "out_bg_off.mp4", 3.0,
                                      audio_source=str(off_folder / "assets" / "media" / "narration.m4a"))
        frame_off = QImage(str(_extract_frame(mp4_off, 1.5, self.tmp / "frame_off.png")))
        self.assertLess(frame_off.pixelColor(305, 12).red(), 80, "Background OFF must exclude red source video")

        # 6. Independent Captions OFF / Motion Graphics OFF toggles keep Layer 1 & other layer intact.
        no_cap_folder, _ = self._run_worker(
            src_video,
            options=GenerationOptions(generate_captions=False, generate_motion_graphics=True,
                                      original_video_background=True),
        )
        no_cap_doc = load_document(no_cap_folder / "scene_objects.json")
        self.assertEqual((no_cap_doc.get("source") or {}).get("src"), "assets/media/source.mp4")
        self.assertFalse(any(o.get("caption") for o in no_cap_doc["scenes"][0]["objects"]))
        self.assertTrue(any(not o.get("caption") for o in no_cap_doc["scenes"][0]["objects"]))

        no_gfx_folder, _ = self._run_worker(
            src_video,
            options=GenerationOptions(generate_captions=True, generate_motion_graphics=False,
                                      original_video_background=True),
        )
        no_gfx_doc = load_document(no_gfx_folder / "scene_objects.json")
        self.assertEqual((no_gfx_doc.get("source") or {}).get("src"), "assets/media/source.mp4")
        self.assertTrue(any(o.get("caption") for o in no_gfx_doc["scenes"][0]["objects"]))
        self.assertFalse(any(not o.get("caption") for o in no_gfx_doc["scenes"][0]["objects"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
