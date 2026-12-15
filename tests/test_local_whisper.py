"""Automated tests for the Local OpenAI Whisper Speech-to-Text provider.

Uses mocked Whisper model loaders/inference so the test suite runs offline and
never downloads model weights.  See :mod:`tests.test_local_whisper_integration`
for the real local model + audio integration test.

Run:  python -m unittest tests.test_local_whisper -v
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from config.settings import AppSettings  # noqa: E402
from core.ai import local_whisper_provider as lwp  # noqa: E402
from core.ai.task_providers import (  # noqa: E402
    SPEECH_PROVIDERS,
    WHISPER,
    StageProvider,
    TaskProviders,
    available_providers,
    is_local_provider,
    resolve_key,
)
from core.caption_export import (  # noqa: E402
    caption_rows_from_document,
    parse_srt,
    to_srt,
    to_vtt,
    write_subtitles,
)
from core.export_settings import ExportSettings  # noqa: E402
from core.video_encoder import build_encoder_plan  # noqa: E402
from core.voiceover_motion import captions_from_segments  # noqa: E402
from core.voiceover_options import GenerationOptions  # noqa: E402
from utils.ffmpeg_utils import FfmpegInfo, detect_ffmpeg  # noqa: E402

FF = detect_ffmpeg("", "")
HAS_FFMPEG = bool(FF.available)


class _FakeWhisperModel:
    """Minimal fake matching ``whisper.model.Whisper.transcribe``."""

    def __init__(self, result_or_fn):
        self._result_or_fn = result_or_fn
        self.calls = []

    def transcribe(self, audio_path: str, **kwargs):
        self.calls.append((audio_path, dict(kwargs)))
        if callable(self._result_or_fn):
            return self._result_or_fn(audio_path, **kwargs)
        return dict(self._result_or_fn)


class TestWhisperRegistrationAndSettings(unittest.TestCase):
    def test_whisper_provider_registration(self):
        self.assertIn(WHISPER, SPEECH_PROVIDERS)
        self.assertTrue(is_local_provider(WHISPER))
        self.assertIn(WHISPER, available_providers(None, stage="speech"))
        self.assertNotIn(WHISPER, available_providers(None, stage="code"))
        self.assertEqual(resolve_key(None, WHISPER), "")

        providers = TaskProviders()
        providers.set("speech", StageProvider(provider=WHISPER, model="small"))
        self.assertTrue(providers.supports("speech", "audio"))
        self.assertFalse(providers.supports("speech", "text"))
        resolved = providers.resolve("speech", lambda: ("Gemini", "gemini-2.5-flash", ""))
        self.assertTrue(resolved.get("local"))
        self.assertEqual(resolved["provider"], WHISPER)

        facade = lwp.LocalWhisperProvider()
        self.assertTrue(facade.is_local)
        self.assertEqual(facade.provider_type, "Local Model")
        self.assertEqual(facade.name, lwp.PROVIDER_LABEL)

    def test_settings_round_trip_and_defaults(self):
        settings = AppSettings()
        ws = lwp.WhisperSettings(model="medium", device="cuda", language="hi",
                                 task="translate", word_timestamps=False,
                                 cache_dir="C:/tmp/whisper_cache")
        settings.whisper = ws.to_dict()
        restored = lwp.WhisperSettings.from_dict(settings.whisper)
        self.assertEqual(restored.model, "medium")
        self.assertEqual(restored.device, "cuda")
        self.assertEqual(restored.language, "hi")
        self.assertEqual(restored.task, "translate")
        self.assertFalse(restored.word_timestamps)
        self.assertEqual(restored.cache_dir, "C:/tmp/whisper_cache")

        self.assertEqual(lwp.DEFAULT_MODEL, "small")
        self.assertEqual(lwp.WhisperSettings().model, "small")


class TestModelsCacheAndHardware(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mf_wsp_"))

    def tearDown(self):
        lwp.set_loader(None)
        lwp.unload()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_official_models_and_filenames(self):
        keys = {m.key for m in lwp.WHISPER_MODELS}
        for required in ("tiny", "tiny.en", "base", "base.en", "small", "small.en",
                         "medium", "medium.en", "large", "turbo"):
            self.assertIn(required, keys)
        self.assertEqual(lwp.model_filename("small"), "small.pt")
        self.assertEqual(lwp.model_filename("large"), "large-v3.pt")
        self.assertEqual(lwp.model_filename("turbo"), "large-v3-turbo.pt")

    def test_model_cache_detection_and_delete(self):
        ws = lwp.WhisperSettings(model="small", cache_dir=str(self.tmp))
        before = lwp.model_status(ws, "small")
        self.assertFalse(before["downloaded"])
        self.assertEqual(lwp.cached_models(ws), [])

        (self.tmp / "small.pt").write_bytes(b"weights")
        (self.tmp / "large-v3-turbo.pt").write_bytes(b"turbo")
        after = lwp.model_status(ws, "small")
        self.assertTrue(after["downloaded"])
        self.assertEqual(after["size_bytes"], 7)
        self.assertEqual(lwp.cached_models(ws), ["small", "turbo"])

        # Never re-downloads when already cached.
        called = []
        lwp.set_loader(lambda *a, **kw: called.append((a, kw)) or _FakeWhisperModel({}))
        info = lwp.download_model(ws, "small")
        self.assertTrue(info["downloaded"])
        self.assertEqual(called, [])

        self.assertTrue(lwp.delete_model(ws, "small"))
        self.assertFalse((self.tmp / "small.pt").exists())

    def test_cuda_and_cpu_device_selection_for_6gb_vram(self):
        # RTX 4050 Laptop (6141 MB): small fits CUDA; turbo exceeds safe VRAM reserve -> CPU fallback.
        small_auto = lwp.choose_device("auto", "small", 6141, cuda_available=True)
        self.assertEqual(small_auto["device"], "cuda")
        self.assertFalse(small_auto["fallback"])

        medium_auto = lwp.choose_device("auto", "medium", 6141, cuda_available=True)
        self.assertEqual(medium_auto["device"], "cuda")

        turbo_auto = lwp.choose_device("auto", "turbo", 6141, cuda_available=True)
        self.assertEqual(turbo_auto["device"], "cpu")
        self.assertTrue(turbo_auto["fallback"])
        self.assertIn("VRAM warning", lwp.compatibility_warning("turbo", 6141, cuda_available=True))

        no_cuda = lwp.choose_device("cuda", "small", None, cuda_available=False)
        self.assertEqual(no_cuda["device"], "cpu")
        self.assertTrue(no_cuda["fallback"])


class TestEngineTranscriptionAndErrors(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mf_wsp_eng_"))
        self.audio = self.tmp / "sample.wav"
        self.audio.write_bytes(b"RIFF0000WAVE")

    def tearDown(self):
        lwp.set_loader(None)
        lwp.unload()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_missing_ffmpeg_raises_clear_error(self):
        ws = lwp.WhisperSettings(cache_dir=str(self.tmp))
        with mock.patch("utils.ffmpeg_utils.find_executable", return_value=None):
            with self.assertRaises(lwp.WhisperError) as ctx:
                lwp.transcribe_file(ws, self.audio)
            self.assertIn("FFmpeg", str(ctx.exception))
            with self.assertRaises(lwp.WhisperError):
                lwp.test_transcription(ws, ffmpeg=None)

    def test_missing_whisper_dependency_detection(self):
        ws = lwp.WhisperSettings(cache_dir=str(self.tmp))
        with mock.patch.object(lwp, "_importable", side_effect=lambda mod: mod != "whisper"):
            status = lwp.detect_status(ws, ffmpeg="ffmpeg.exe")
            self.assertFalse(status.package_installed)
            self.assertIn("not installed", status.problem)

        lwp.set_loader(None)
        orig_import = __import__

        def block_whisper(name, *args, **kwargs):
            if name == "whisper":
                raise ImportError("No module named 'whisper'")
            return orig_import(name, *args, **kwargs)

        with mock.patch("builtins.__import__", side_effect=block_whisper):
            with self.assertRaises(lwp.WhisperError) as ctx:
                lwp._load_model(ws, "small", "cpu")
            self.assertIn("Whisper package", str(ctx.exception))

    def test_parse_whisper_result_hindi_english_and_timestamps(self):
        raw_hi = {
            "language": "hi",
            "text": "आज हम मोशन ग्राफिक्स बनाएंगे।",
            "segments": [
                {
                    "start": 0.12,
                    "end": 2.45,
                    "text": " आज हम मोशन ग्राफिक्स बनाएंगे। ",
                    "words": [
                        {"word": "आज", "start": 0.12, "end": 0.45},
                        {"word": "हम", "start": 0.46, "end": 0.72},
                        {"word": "मोशन", "start": 0.75, "end": 1.25},
                        {"word": "ग्राफिक्स", "start": 1.26, "end": 1.85},
                        {"word": "बनाएंगे।", "start": 1.86, "end": 2.45},
                    ],
                }
            ],
        }
        parsed = lwp.parse_whisper_result(raw_hi, duration=3.0, task="transcribe")
        self.assertEqual(parsed["language"], "hi")
        self.assertEqual(parsed["language_name"], "Hindi")
        self.assertEqual(parsed["engine"], "whisper-local")
        self.assertEqual(parsed["segments"][0]["start"], 0.12)
        self.assertEqual(parsed["segments"][0]["end"], 2.45)
        self.assertEqual(len(parsed["words"]), 5)

        captions = captions_from_segments(parsed["segments"], 3.0, parsed["language"],
                                          words=parsed["words"])
        self.assertTrue(captions)
        self.assertIn("मोशन", captions[0].text)
        self.assertAlmostEqual(captions[0].start, 0.12, places=2)

    def test_model_reuse_and_unload(self):
        ws = lwp.WhisperSettings(model="small", device="cpu", cache_dir=str(self.tmp))
        loads = []

        def fake_loader(model, device="cpu", download_root=None):
            loads.append((model, device, download_root))
            return _FakeWhisperModel({
                "language": "en",
                "text": "Hello world.",
                "segments": [{"start": 0.0, "end": 1.5, "text": "Hello world.", "words": []}],
            })

        lwp.set_loader(fake_loader)
        with mock.patch("utils.ffmpeg_utils.find_executable", return_value="ffmpeg"), \
             mock.patch("utils.ffmpeg_utils.probe_media", return_value={"format": {"duration": "2.0"}}), \
             mock.patch("utils.ffmpeg_utils.media_summary", return_value={"duration": 2.0}):
            r1 = lwp.transcribe_file(ws, self.audio, cuda_available=False)
            r2 = lwp.transcribe_file(ws, self.audio, cuda_available=False)
        self.assertEqual(len(loads), 1)
        self.assertFalse(r1["reused"])
        self.assertTrue(r2["reused"])
        self.assertEqual(lwp.loaded_models(), ["small@cpu"])
        self.assertEqual(lwp.unload(), 1)
        self.assertEqual(lwp.loaded_models(), [])

    def test_cuda_failure_falls_back_to_cpu_and_cancellation_works(self):
        ws = lwp.WhisperSettings(model="small", device="cuda", cache_dir=str(self.tmp))

        def fake_loader(model, device="cpu", download_root=None):
            if device == "cuda":
                def fail_cuda(_path, **_kw):
                    raise RuntimeError("CUDA out of memory")

                return _FakeWhisperModel(fail_cuda)
            return _FakeWhisperModel({
                "language": "en",
                "text": "Fallback ok.",
                "segments": [{"start": 0.0, "end": 1.2, "text": "Fallback ok."}],
            })

        lwp.set_loader(fake_loader)
        with mock.patch("utils.ffmpeg_utils.find_executable", return_value="ffmpeg"), \
             mock.patch("utils.ffmpeg_utils.probe_media", return_value={"format": {"duration": "2.0"}}), \
             mock.patch("utils.ffmpeg_utils.media_summary", return_value={"duration": 2.0}):
            out = lwp.transcribe_file(ws, self.audio, gpu_memory_mb=6141, cuda_available=True)
        self.assertEqual(out["device"], "cpu")
        self.assertEqual(out["transcript"], "Fallback ok.")

        # Cancellation before transcribe raises WhisperError immediately.
        cancel = threading.Event()
        cancel.set()
        with mock.patch("utils.ffmpeg_utils.find_executable", return_value="ffmpeg"):
            with self.assertRaises(lwp.WhisperError):
                lwp.transcribe_file(ws, self.audio, cancel=cancel)

        # Download cancellation cleans partial files.
        (self.tmp / "tiny.pt.part").write_bytes(b"partial")
        lwp._remove_partial(self.tmp / "tiny.pt")
        self.assertFalse((self.tmp / "tiny.pt.part").exists())


class TestCaptionExportAndBurnIn(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mf_cap_"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_srt_vtt_export_and_opt_in_burn(self):
        rows = [
            {"text": "Namaste dosto", "start": 0.2, "end": 1.8},
            {"text": "आज हम वीडियो बनाएंगे", "start": 2.0, "end": 4.1},
        ]
        srt_text = to_srt(rows)
        vtt_text = to_vtt(rows)
        self.assertIn("00:00:00,200 --> 00:00:01,800", srt_text)
        self.assertTrue(vtt_text.startswith("WEBVTT"))
        self.assertIn("00:00:02.000 --> 00:00:04.100", vtt_text)
        self.assertEqual(len(parse_srt(srt_text)), 2)

        srt_path = write_subtitles(rows, self.tmp / "out", "srt")
        vtt_path = write_subtitles(rows, self.tmp / "out", "vtt")
        self.assertTrue(srt_path.is_file() and vtt_path.is_file())

        doc = {"scenes": [{"start": 0.0, "duration": 5.0, "objects": [
            {"id": "caption_1", "caption": True, "text": "Namaste dosto", "start": 0.2, "end": 1.8},
        ]}]}
        self.assertEqual(len(caption_rows_from_document(doc)), 1)

        # Default ExportSettings never burns captions.
        es_default = ExportSettings(output_dir=str(self.tmp), filename="video")
        self.assertFalse(es_default.burn_captions)
        ff = FfmpegInfo(ffmpeg="ffmpeg", ffprobe="ffprobe", encoders=["libx264"])
        plan_no_burn = build_encoder_plan(es_default, ff, self.tmp, self.tmp / "v.mp4", 60, 1920, 1080)
        self.assertNotIn("subtitles=", " ".join(plan_no_burn.commands[0]))

        es_burn = ExportSettings(output_dir=str(self.tmp), filename="video",
                                 burn_captions=True, subtitles_path=str(srt_path))
        plan_burn = build_encoder_plan(es_burn, ff, self.tmp, self.tmp / "v.mp4", 60, 1920, 1080)
        self.assertIn("subtitles=", " ".join(plan_burn.commands[0]))


class TestWhisperUIAndPipelineIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mf_wsp_ui_"))

    def tearDown(self):
        lwp.set_loader(None)
        lwp.unload()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_ai_settings_and_voiceover_provider_dialog_include_local_whisper(self):
        from core.ai_manager import AIManager
        from ui.ai_settings_dialog import AISettingsDialog
        from ui.voiceover_provider_dialog import VoiceoverProviderDialog

        settings = AppSettings()
        ai_dlg = AISettingsDialog(settings)
        self.assertTrue(hasattr(ai_dlg, "speech_provider"))
        self.assertTrue(hasattr(ai_dlg, "whisper_widget"))
        idx = ai_dlg.speech_provider.findData(WHISPER)
        self.assertGreaterEqual(idx, 0)
        ai_dlg.speech_provider.setCurrentIndex(idx)
        ai_dlg._save_speech_section()
        restored = TaskProviders.from_dict(settings.task_providers)
        self.assertEqual(restored.get("speech").provider, WHISPER)

        mgr = AIManager(settings)
        vo_dlg = VoiceoverProviderDialog(settings, mgr)
        speech_form = vo_dlg.forms["speech"]
        self.assertGreaterEqual(speech_form.provider.findData(WHISPER), 0)
        self.assertIsNotNone(speech_form.whisper_widget)
        self.assertFalse(speech_form.api_key.isVisible())

    @unittest.skipUnless(HAS_FFMPEG, "FFmpeg required")
    def test_voiceover_worker_runs_local_whisper_without_cloud(self):
        from core.ai_manager import AIManager
        from utils.ffmpeg_utils import run_hidden
        from workers.voiceover_motion_worker import VoiceoverMotionWorker

        audio = self.tmp / "narration.mp3"
        res = run_hidden([FF.ffmpeg, "-y", "-v", "error", "-f", "lavfi",
                          "-i", "sine=frequency=440:duration=4.0", "-c:a", "libmp3lame", str(audio)],
                         timeout=60)
        if res.returncode != 0 or not audio.is_file():
            self.skipTest("FFmpeg could not create test audio")

        settings = AppSettings()
        settings.whisper = lwp.WhisperSettings(model="small", device="cpu",
                                               cache_dir=str(self.tmp / "cache")).to_dict()
        (self.tmp / "cache").mkdir(parents=True, exist_ok=True)
        out_dir = self.tmp / "out"
        out_dir.mkdir(parents=True, exist_ok=True)
        mgr = AIManager(settings)
        mgr.settings = settings

        providers = TaskProviders()
        providers.set("speech", StageProvider(provider=WHISPER, model="small"))

        lwp.set_loader(lambda *a, **kw: _FakeWhisperModel({
            "language": "en",
            "text": "Local Whisper keeps audio private.",
            "segments": [{"start": 0.1, "end": 3.5, "text": "Local Whisper keeps audio private.",
                          "words": [{"word": "Local", "start": 0.1, "end": 0.6},
                                    {"word": "Whisper", "start": 0.65, "end": 1.2}]}],
        }))

        worker = VoiceoverMotionWorker(
            mgr, providers, "", str(audio), GenerationOptions(), out_dir,
            project_name="Local Whisper Project", ffmpeg=FF, width=320, height=180, fps=25,
            run_generation=True,
            plan_fn=lambda _s, _u: json.dumps({"summary": "ok", "scenes": [
                {"id": "scene_1", "name": "Scene 1", "start": 0.0, "end": 4.0,
                 "narration": "Local Whisper keeps audio private.", "concept": "Title card",
                 "graphic_type": "text", "animation_style": "fade",
                 "caption": {"enabled": True, "text": "Local Whisper keeps audio private."},
                 "placement": {"x": 0.08, "y": 0.15, "w": 0.5, "h": 0.2},
                 "transition": "fade"}
            ]}),
            generate_fn=lambda _s, _u: "",
        )
        results, errors = [], []
        worker.result.connect(results.append)
        worker.error.connect(lambda *a: errors.append(a))

        with mock.patch("workers.voiceover_motion_worker.transcribe_with_audio",
                        side_effect=AssertionError("Cloud STT must never be called for local Whisper")), \
             mock.patch.object(lwp, "detect_status", return_value=lwp.WhisperStatus(
                 package_installed=True, torch_available=True, cuda_available=False,
                 ffmpeg=FF.ffmpeg, environment="main")):
            worker.run()

        self.assertEqual(errors, [])
        self.assertTrue(results)
        self.assertTrue(worker.local_transcription)
        payload = results[0]
        self.assertEqual(payload["transcription"]["engine"], "whisper-local")
        self.assertEqual(payload["transcription"]["language"], "en")
        self.assertTrue(Path(payload["folder"]).is_dir())

    def test_transcript_editor_timing_correction_and_panel_retry(self):
        from ui.voiceover_motion_panel import VoiceoverMotionPanel

        panel = VoiceoverMotionPanel()
        panel.set_media(voiceover="C:/tmp/voice.wav")
        panel.set_running("transcribing", "Transcribing…")
        panel.set_error("transcribing", "Simulated failure", "Retry")
        self.assertTrue(panel.retry_button.isEnabled())

        panel.set_transcription(
            {"language": "hi", "language_name": "Hindi", "transcript": "Namaste",
             "segments": [{"start": 0.1, "end": 1.5, "text": "Namaste"}]},
            [{"text": "Namaste", "start": 0.1, "end": 1.5}],
        )
        self.assertTrue(panel.transcript.export_srt_button.isEnabled())
        self.assertTrue(panel.transcript.export_vtt_button.isEnabled())

        captured = []
        panel.transcript.corrected.connect(captured.append)
        panel.transcript.segments.setPlainText("0.25-1.90 | Namaste Dosto")
        panel.transcript._apply()
        self.assertEqual(captured, [{"0": {"text": "Namaste Dosto", "start": 0.25, "end": 1.9}}])


if __name__ == "__main__":
    unittest.main(verbosity=2)
