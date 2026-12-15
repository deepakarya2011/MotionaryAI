"""Real local OpenAI Whisper integration test (no mocks, no cloud API).

This test is skipped during fast automated discovery unless a cached official
Whisper model (e.g. ``small.pt`` or ``tiny.pt``) is available locally AND
``MOTIONFORGE_REAL_WHISPER=1`` is set (or the file is executed directly).

Run directly:
    python tests/test_local_whisper_integration.py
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

from core.ai.local_whisper_provider import (  # noqa: E402
    WhisperSettings,
    detect_status,
    model_filename,
    transcribe_file,
    unload,
)
from core.ai.task_providers import StageProvider, TaskProviders, WHISPER  # noqa: E402
from core.caption_export import parse_srt, to_srt, to_vtt  # noqa: E402
from core.scene_objects import load_document, validate_document  # noqa: E402
from core.voiceover_motion import captions_from_segments, plan_windows  # noqa: E402
from core.voiceover_options import GenerationOptions  # noqa: E402
from utils.ffmpeg_utils import detect_ffmpeg  # noqa: E402


def _find_cached_model() -> tuple[str, str]:
    """Return ``(model_key, cache_dir)`` if an official .pt weight file already exists."""
    candidates = [
        WhisperSettings().cache_path(),
        Path.home() / ".cache" / "whisper",
    ]
    for model_key in ("tiny", "base", "small"):
        fname = model_filename(model_key)
        for folder in candidates:
            if (folder / fname).is_file():
                return model_key, str(folder)
    return "", ""


def _synthesize_speech_wav(target: Path, text: str) -> bool:
    """Create a real spoken WAV sample offline using Windows SAPI SpeechSynthesizer."""
    if os.name != "nt":
        return False
    ps = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        f"$s.SetOutputToWaveFile('{str(target).replace(chr(39), chr(39) * 2)}'); "
        f"$s.Speak('{text.replace(chr(39), chr(39) * 2)}'); "
        "$s.Dispose()"
    )
    res = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                         capture_output=True, timeout=60)
    return res.returncode == 0 and target.is_file() and target.stat().st_size > 1000


class TestRealLocalWhisperIntegration(unittest.TestCase):
    @unittest.skipUnless(
        os.environ.get("MOTIONFORGE_REAL_WHISPER") == "1" or __name__ == "__main__",
        "Set MOTIONFORGE_REAL_WHISPER=1 to run the real local Whisper model test",
    )
    def test_real_local_audio_transcription_end_to_end(self):
        ff = detect_ffmpeg("", "")
        if not ff.available:
            self.skipTest("FFmpeg/FFprobe required")
        model_key, cache_dir = _find_cached_model()
        if not model_key:
            self.skipTest("No pre-downloaded Whisper .pt model found locally")
        settings = WhisperSettings(model=model_key, device="auto", language="en",
                                   word_timestamps=True, cache_dir=cache_dir)
        status = detect_status(settings, ffmpeg=ff.ffmpeg)
        if not status.package_installed:
            self.skipTest("openai-whisper not installed in this Python interpreter")

        tmp = Path(tempfile.mkdtemp(prefix="mf_real_wsp_"))
        try:
            wav = tmp / "speech.wav"
            if not _synthesize_speech_wav(
                wav, "Hello, welcome to MotionForge Studio. Local transcription is working."
            ):
                self.skipTest("Could not synthesize local speech sample")

            progress_events = []
            result = transcribe_file(
                settings, wav,
                gpu_memory_mb=status.gpu_memory_mb,
                cuda_available=status.cuda_available,
                on_progress=lambda msg, proc, tot: progress_events.append((msg, proc, tot)),
            )
            self.assertEqual(result["engine"], "whisper-local")
            self.assertEqual(result["language"], "en")
            self.assertTrue(result["transcript"].strip())
            self.assertIn("motion", result["transcript"].lower().replace(" ", ""))
            self.assertTrue(result["segments"])
            self.assertTrue(result["words"])
            self.assertTrue(progress_events)

            captions = captions_from_segments(result["segments"], 6.0, result["language"],
                                              words=result["words"])
            self.assertTrue(captions)
            srt = to_srt(captions)
            vtt = to_vtt(captions)
            self.assertTrue(parse_srt(srt))
            self.assertTrue(vtt.startswith("WEBVTT"))
        finally:
            unload()
            shutil.rmtree(tmp, ignore_errors=True)

    @unittest.skipUnless(
        os.environ.get("MOTIONFORGE_REAL_WHISPER") == "1" or __name__ == "__main__",
        "Set MOTIONFORGE_REAL_WHISPER=1 to run the real local Whisper model test",
    )
    def test_real_video_end_to_end_one_click_pipeline(self):
        """Real MP4 video -> FFprobe/FFmpeg -> Local Whisper -> Prompt -> HTML/CSS/JS + Scene Project."""
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        ff = detect_ffmpeg("", "")
        if not ff.available:
            self.skipTest("FFmpeg/FFprobe required")
        model_key, cache_dir = _find_cached_model()
        if not model_key:
            self.skipTest("No pre-downloaded Whisper .pt model found locally")
        whisper_settings = WhisperSettings(
            enabled=True, model=model_key, device="auto", language="en",
            word_timestamps=True, cache_dir=cache_dir,
        )
        status = detect_status(whisper_settings, ffmpeg=ff.ffmpeg)
        if not status.package_installed:
            self.skipTest("openai-whisper not installed in this Python interpreter")

        tmp = Path(tempfile.mkdtemp(prefix="mf_real_e2e_"))
        try:
            wav = tmp / "voice.wav"
            if not _synthesize_speech_wav(
                wav, "Hello, welcome to MotionForge Studio. Automated motion graphics are ready."
            ):
                self.skipTest("Could not synthesize local speech sample")
            video = tmp / "input_clip.mp4"
            res = subprocess.run([
                ff.ffmpeg, "-y",
                "-f", "lavfi", "-i", "color=c=#182438:s=640x360:r=25:d=6",
                "-i", str(wav),
                "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                "-c:a", "aac", str(video),
            ], capture_output=True, text=True, timeout=60)
            self.assertEqual(res.returncode, 0, res.stderr)

            class _FakeManager:
                def __init__(self, settings):
                    self.settings = settings
                    self.custom = None

            class _Settings:
                whisper = whisper_settings.to_dict()
                ai_provider = "Gemini"
                ai_model = "gemini-2.5-flash"
                ai_base_url = ""
                use_custom_provider = False

            from workers.voiceover_motion_worker import VoiceoverMotionWorker

            providers = TaskProviders()
            providers.set("speech", StageProvider(provider=WHISPER))
            options = GenerationOptions()

            def plan_fn(_sys, user_prompt):
                self.assertIn("motion", user_prompt.lower())
                dur = float(worker.media["duration"])
                windows = plan_windows(
                    worker.transcription.get("segments") or [],
                    dur,
                    worker.media.get("silence_regions") or [],
                    worker.captions,
                    getattr(worker.understanding, "scene_changes", []) or [],
                )
                return json.dumps({
                    "summary": "Real E2E narration explainer",
                    "scenes": [
                        {
                            "id": f"scene_{w.index + 1}",
                            "name": f"Scene {w.index + 1}",
                            "start": w.start,
                            "end": w.end,
                            "narration": w.text,
                            "concept": f"Visual for: {w.text[:60]}",
                            "graphic_type": "mixed",
                            "animation_style": "slide-up",
                            "caption": {"enabled": True, "text": "", "design": "Minimal Clean"},
                            "placement": {"x": 0.06, "y": 0.1, "w": 0.42, "h": 0.2},
                            "face_safe": "top-right",
                            "video_background": "use",
                            "motion_only": "",
                            "transition": "fade",
                            "assets": [],
                        }
                        for w in windows
                    ],
                })

            def generate_fn(_sys, user_prompt):
                self.assertTrue(len(user_prompt) > 100)
                dur = round(float(worker.media["duration"]), 3)
                return json.dumps({
                    "summary": "Real E2E animated video",
                    "duration": dur, "width": 640, "height": 360, "fps": 25,
                    "files": {
                        "index.html": "<!DOCTYPE html><html><head><link rel=\"stylesheet\" href=\"style.css\"></head><body><div id=\"stage\"></div><script src=\"app.js\"></script></body></html>",
                        "style.css": "#stage { width: 640px; height: 360px; background: #182438; }",
                        "app.js": f"window.MotionForge = {{ duration: {dur}, fps: 25, renderFrame(t) {{ return t; }} }};",
                    },
                })

            worker = VoiceoverMotionWorker(
                _FakeManager(_Settings()), providers, str(video), "", options, tmp,
                project_name="Real Whisper E2E", ffmpeg=ff, width=640, height=360, fps=25,
                plan_fn=plan_fn, generate_fn=generate_fn, run_generation=True, join_sequences=True,
            )
            results, errors = [], []
            worker.result.connect(results.append)
            worker.error.connect(lambda *args: errors.append(args))
            worker.run()
            self.assertEqual(errors, [])
            self.assertTrue(results)
            self.assertTrue(worker.local_transcription)
            payload = results[0]
            folder = Path(payload["folder"])
            gen_dir = Path(payload["generation_dir"])
            self.assertTrue((folder / "assets" / "media" / "source.mp4").is_file())
            self.assertTrue((folder / "assets" / "media" / "narration.m4a").is_file())
            self.assertTrue((gen_dir / "transcript.json").is_file())
            self.assertTrue((gen_dir / "animation" / "index.html").is_file())
            self.assertTrue((gen_dir / "animation" / "style.css").is_file())
            self.assertTrue((gen_dir / "animation" / "app.js").is_file())
            doc = load_document(folder / "scene_objects.json")
            self.assertEqual(validate_document(doc), [])
            tjson = json.loads((gen_dir / "transcript.json").read_text(encoding="utf-8"))
            self.assertEqual(tjson["language"], "en")
            self.assertTrue(tjson["segments"])
        finally:
            unload()
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    os.environ["MOTIONFORGE_REAL_WHISPER"] = "1"
    unittest.main(verbosity=2)
