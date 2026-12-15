"""Auto Motion Graphics: media → narration → scene plan → project.

Covers the acceptance criteria of the automatic workflow: upload types, duration
detection, language-preserving transcription (Hindi / Hinglish / English), scene
timing over the complete media duration, captions ON/OFF, asset integration,
project save + reopen, preview runtime and export synchronisation, failure
recovery and the existing prompt/asset-aware generation regressions.

Run:  python -m unittest tests.test_auto_motion -v
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.auto_captions import (  # noqa: E402
    CaptionSegment,
    build_captions,
    caption_objects,
    strip_caption_objects,
)
from core.auto_motion import (  # noqa: E402
    DEFAULT_PALETTE,
    AutoMotionPlanner,
    SceneWindow,
    assemble_document,
    build_batch_prompt,
    build_scene_plan,
    document_problems,
    fallback_scene,
    palette_from_rules,
    parse_batch_reply,
    plan_batches,
    plan_scene_windows,
    scene_timing_report,
)
from core.media_analysis import (  # noqa: E402
    MEDIA_EXTENSIONS,
    MediaAnalysisError,
    analyze_media,
    detect_speech_regions,
    inspect_media,
    media_kind,
    normalized_segments,
    transcribe_with_gemini,
)
from core.scene_objects import load_document, parse_scene_document, validate_document  # noqa: E402
from utils.ffmpeg_utils import detect_ffmpeg  # noqa: E402

FF = detect_ffmpeg("", "")
HAS_FFMPEG = bool(FF.available)

HINDI = "आज हम एक नया AI tool देखने वाले हैं।"
HINGLISH = "Aaj hum ek new AI tool dekhne wale hain."
ENGLISH = "Today we are exploring a new AI tool."


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------
def narration(duration: float, sentences=None, language: str = "en") -> dict:
    sentences = sentences or [
        (0.4, 3.2, ENGLISH),
        (3.4, 7.0, "The tool removes backgrounds automatically."),
        (7.3, 11.0, "It works with one click and exports a clean video."),
        (11.2, 14.6, "That saves a lot of editing time."),
    ]
    segments = []
    words = []
    for start, end, text in sentences:
        if isinstance(text, dict):
            text = dict(text)
            text = text.get("text", "")
        segments.append({"text": text, "start": start, "end": end, "language": language})
        pieces = text.split()
        step = (end - start) / max(1, len(pieces))
        for index, piece in enumerate(pieces):
            words.append({"text": piece, "start": round(start + index * step, 3),
                          "end": round(start + (index + 1) * step, 3)})
    return {"duration": duration, "language": language, "transcript": " ".join(s[2] for s in sentences),
            "segments": segments, "words": words}


def scene_reply(windows, palette=None) -> str:
    """A provider reply with one grounded scene per window."""
    palette = palette or DEFAULT_PALETTE
    scenes = []
    for window in windows:
        keyword = " ".join(window.text.split()[:3]) or f"Pause {window.index}"
        scenes.append({
            "name": f"Scene {window.index + 1}",
            "start": window.start,
            "duration": window.duration,
            "concept": f"Visual explanation of: {window.text[:60]}",
            "motion": "headline rise + card reveal + accent sweep",
            "text": keyword,
            "transition": "fade through accent",
            "background": {"type": "background", "kind": "gradient",
                           "from": palette["background"], "to": palette["surface"]},
            "objects": [
                {"id": f"headline_{window.index}", "type": "text", "text": keyword,
                 "fontSize": 0.07, "weight": "700", "color": palette["text"],
                 "align": "left", "x": 0.08, "y": 0.22, "w": 0.84, "h": 0.16, "layer": 3,
                 "animation": [{"property": "opacity", "from": 0, "to": 1, "start": 0,
                                "duration": 0.5, "ease": "power2.out"},
                               {"property": "y", "from": 0.28, "to": 0.22, "start": 0,
                                "duration": 0.6, "ease": "power3.out"}]},
                {"id": f"card_{window.index}", "type": "shape", "shape": "roundRect",
                 "fill": palette["surface"], "radius": 24,
                 "x": 0.08, "y": 0.46, "w": 0.5, "h": 0.3, "layer": 1,
                 "animation": [{"property": "scale", "from": 0.7, "to": 1, "start": 0.2,
                                "duration": 0.6, "ease": "back.out"}]},
                {"id": f"accent_{window.index}", "type": "graphic", "graphic": "arrowRight",
                 "fill": palette["accent"], "x": 0.68, "y": 0.55, "w": 0.18, "h": 0.1,
                 "layer": 2,
                 "animation": [{"property": "x", "from": 0.62, "to": 0.68, "start": 0.4,
                                "duration": 0.5}]},
            ],
        })
    return json.dumps({"summary": "Narration explainer", "scenes": scenes})


class FakeGenerate:
    """Provider double: records prompts, answers with grounded scenes."""

    #: Window every reply is split into a separate provider call (isolates failures).
    windows_per_call = 1

    def __init__(self, fail_windows=(), reply=None):
        self.calls = []
        self.fail_windows = set(fail_windows)
        self.reply = reply

    def __call__(self, system_prompt, user_prompt):
        self.calls.append(user_prompt)
        windows = _windows_from_prompt(user_prompt)
        if any(w.index in self.fail_windows for w in windows):
            raise RuntimeError("provider exploded for this batch")
        return self.reply(windows) if callable(self.reply) else scene_reply(windows)


class OneWindowPlanner(AutoMotionPlanner):
    """Planner that sends one window per provider call (isolated retries)."""

    def plan(self, windows, duration, language, captions_enabled, captions=(),
             narration="", asset_block="", source_is_video=False):
        planned = []
        for index, window in enumerate(windows):
            self._say(f"Planning scenes · batch {index + 1} of {len(windows)}")
            planned.extend(self.plan_batch([window], duration, language, captions_enabled,
                                           captions, narration, asset_block, source_is_video))
        planned.sort(key=lambda item: item.window.start)
        return planned


def _windows_from_prompt(prompt: str):
    """Recover the windows a batch prompt describes (test helper)."""
    import re
    windows = []
    pattern = re.compile(r"WINDOW (\d+): start ([0-9.]+)s, duration ([0-9.]+)s\n")
    for match in pattern.finditer(prompt):
        index, start, length = match.groups()
        windows.append(SceneWindow(int(index) - 1, float(start), float(start) + float(length), ""))
    return windows


def transcribe_stub(language: str, transcript: str):
    def _stub(audio_path, duration):
        return {"language": language, "language_name": language.title(),
                "transcript": transcript,
                "segments": [{"text": transcript, "start": 0.2, "end": max(0.6, duration - 0.2)}],
                "words": []}
    return _stub


# ---------------------------------------------------------------------------
# 1. Upload types and media inspection
# ---------------------------------------------------------------------------
class TestMediaUpload(unittest.TestCase):
    def test_supported_extensions_cover_the_required_formats(self):
        required = {".mp3", ".wav", ".m4a", ".aac", ".mp4", ".mov", ".mkv", ".webm"}
        self.assertTrue(required.issubset(MEDIA_EXTENSIONS))

    def test_media_kind_detection(self):
        self.assertEqual(media_kind("voice.mp3"), "audio")
        self.assertEqual(media_kind("clip.MOV"), "video")
        self.assertEqual(media_kind("notes.txt"), "")

    def test_unsupported_media_is_rejected(self):
        with self.assertRaises(MediaAnalysisError):
            inspect_media(ROOT / "requirements.txt", FF)

    def test_missing_file_is_rejected(self):
        with self.assertRaises(MediaAnalysisError):
            inspect_media(ROOT / "does_not_exist.mp3", FF)

    def test_analysis_requires_ffmpeg(self):
        with self.assertRaises(MediaAnalysisError):
            inspect_media(ROOT / "x.mp3", None)


@unittest.skipUnless(HAS_FFMPEG, "FFmpeg is required to generate test media")
class TestMediaInspectionWithFFmpeg(unittest.TestCase):
    """Real files generated by FFmpeg (audio-only, video with and without audio)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="mf_auto_media_"))
        cls.audio = cls.tmp / "voice.mp3"
        cls.video = cls.tmp / "clip.mp4"
        cls.silent_video = cls.tmp / "silent.mp4"
        import subprocess
        base = [FF.ffmpeg, "-y", "-v", "error"]
        subprocess.run(base + ["-f", "lavfi", "-i", "sine=frequency=220:duration=5.5",
                               "-ac", "1", "-ar", "44100", str(cls.audio)],
                       capture_output=True, timeout=120)
        subprocess.run(base + ["-f", "lavfi", "-i", "testsrc=size=640x360:rate=25:duration=5.5",
                               "-f", "lavfi", "-i", "sine=frequency=330:duration=5.5",
                               "-shortest", "-pix_fmt", "yuv420p", str(cls.video)],
                       capture_output=True, timeout=180)
        subprocess.run(base + ["-f", "lavfi", "-i", "testsrc=size=640x360:rate=25:duration=3",
                               "-pix_fmt", "yuv420p", str(cls.silent_video)],
                       capture_output=True, timeout=180)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_audio_only_upload(self):
        media = analyze_media(self.audio, FF, self.tmp / "analysis")
        self.assertFalse(media["is_video"])
        self.assertTrue(media["is_audio_only"])
        self.assertTrue(media["has_audio"])
        self.assertAlmostEqual(media["duration"], 5.5, delta=0.25)
        self.assertGreater(media["sample_rate"], 0)
        self.assertTrue(Path(media["analysis_audio"]).is_file())
        self.assertIn("speech_regions", media)
        self.assertIn("silence_regions", media)

    def test_video_with_audio_upload(self):
        media = inspect_media(self.video, FF)
        self.assertTrue(media["is_video"])
        self.assertTrue(media["has_audio"])
        self.assertEqual((media["width"], media["height"]), (640, 360))
        self.assertAlmostEqual(media["fps"], 25.0, delta=0.5)
        self.assertAlmostEqual(media["duration"], 5.5, delta=0.3)

    def test_video_without_audio_is_reported(self):
        with self.assertRaises(MediaAnalysisError) as ctx:
            inspect_media(self.silent_video, FF)
        self.assertIn("no audio", str(ctx.exception))
        media = inspect_media(self.silent_video, FF, allow_silent_video=True)
        self.assertFalse(media["has_audio"])
        self.assertTrue(media["is_video"])

    def test_speech_regions_are_detected(self):
        from core.media_analysis import extract_audio
        wav = extract_audio(self.audio, FF, self.tmp / "analysis.wav")
        regions = detect_speech_regions(FF, wav, 5.5)
        self.assertIn("speech", regions)
        self.assertIn("silence", regions)
        self.assertTrue(all(a < b for a, b in regions["silence"]))


# ---------------------------------------------------------------------------
# 2. Transcription and language preservation
# ---------------------------------------------------------------------------
class FakeGeminiClient:
    def __init__(self, payload):
        self.payload = payload
        self.deleted = []

        class Files:
            def __init__(self, outer):
                self.outer = outer

            def delete(self, name):
                self.outer.deleted.append(name)

        class Models:
            def __init__(self, outer):
                self.outer = outer

            def generate_content(self, model, contents, config=None):
                class Response:
                    text = json.dumps(self.outer.payload, ensure_ascii=False)
                return Response()

        self.files = Files(self)
        self.models = Models(self)


class TestTranscription(unittest.TestCase):
    def _run(self, language, transcript):
        client = FakeGeminiClient({
            "language": language, "language_name": language,
            "transcript": transcript,
            "segments": [{"text": transcript, "start": 0.3, "end": 4.0}],
            "words": [{"text": w, "start": 0.3 + i * 0.4, "end": 0.6 + i * 0.4}
                      for i, w in enumerate(transcript.split())],
        })
        return transcribe_with_gemini(None, "Gemini", "gemini-2.5-flash", "", "",
                                      "audio.wav", 5.0, client=client)

    def test_hindi_transcription_keeps_devanagari(self):
        result = self._run("hi", HINDI)
        self.assertEqual(result["language"], "hi")
        self.assertEqual(result["transcript"], HINDI)
        self.assertIn("देखने", result["transcript"])
        self.assertNotIn("Aaj hum", result["transcript"])

    def test_hinglish_transcription_keeps_roman_script(self):
        result = self._run("hi-Latn", HINGLISH)
        self.assertEqual(result["transcript"], HINGLISH)
        # Roman Hinglish is never converted to Devanagari.
        self.assertFalse(any("\u0900" <= ch <= "\u097f" for ch in result["transcript"]))

    def test_english_transcription(self):
        result = self._run("en", ENGLISH)
        self.assertEqual(result["transcript"], ENGLISH)
        self.assertEqual(result["language"], "en")

    def test_word_timestamps_are_clamped_and_ordered(self):
        result = self._run("en", ENGLISH)
        words = result["words"]
        self.assertTrue(words)
        self.assertTrue(all(0 <= w["start"] <= 5.0 for w in words))
        self.assertEqual(words, sorted(words, key=lambda w: (w["start"], w["end"])))

    def test_segments_are_normalized_and_cover_the_media(self):
        analysis = {"duration": 5.0, "language": "en", "transcript": "One. Two.",
                    "segments": [{"text": "One.", "start": 0, "end": 2},
                                 {"text": "Two.", "start": 2, "end": 5}]}
        segments = normalized_segments(analysis)
        self.assertEqual([s["text"] for s in segments], ["One.", "Two."])
        self.assertEqual(segments[-1]["end"], 5.0)

    def test_empty_transcript_is_an_error(self):
        client = FakeGeminiClient({"language": "en", "transcript": ""})
        with self.assertRaises(MediaAnalysisError):
            transcribe_with_gemini(None, "Gemini", "m", "", "", "a.wav", 5.0, client=client)

    def test_non_gemini_provider_without_client_is_rejected(self):
        with self.assertRaises(MediaAnalysisError) as ctx:
            transcribe_with_gemini(None, "OpenRouter", "m", "k", "", "a.wav", 5.0)
        self.assertIn("Gemini", str(ctx.exception))


# ---------------------------------------------------------------------------
# 3. Scene planning and timing
# ---------------------------------------------------------------------------
class TestSceneWindows(unittest.TestCase):
    def test_windows_cover_the_complete_duration(self):
        analysis = narration(14.6)
        windows = plan_scene_windows(analysis["segments"], 14.6)
        self.assertEqual(windows[0].start, 0.0)
        self.assertAlmostEqual(windows[-1].end, 14.6, places=3)
        for first, second in zip(windows, windows[1:]):
            self.assertAlmostEqual(first.end, second.start, places=3)

    def test_long_media_is_not_limited_to_short_durations(self):
        # 2 minutes 35 seconds, one sentence every ~4s.
        total = 155.0
        sentences = []
        cursor = 0.3
        index = 0
        while cursor < total - 4.0:
            sentences.append({"text": f"Sentence number {index} explains step {index}.",
                              "start": cursor, "end": cursor + 3.6, "language": "en"})
            cursor += 4.0
            index += 1
        windows = plan_scene_windows(sentences, total)
        self.assertGreater(len(windows), 5)
        self.assertAlmostEqual(windows[-1].end, total, places=3)
        covered = sum(w.duration for w in windows)
        self.assertAlmostEqual(covered, total, delta=0.05)

    def test_scene_boundaries_follow_sentences(self):
        segments = [{"text": "A", "start": 0, "end": 2.0},
                    {"text": "B", "start": 2.0, "end": 4.0},
                    {"text": "C", "start": 9.0, "end": 11.0}]
        windows = plan_scene_windows(segments, 12.0)
        # The 5s pause stays inside the scene that is already on screen.
        self.assertEqual(len(windows), 2)
        self.assertAlmostEqual(windows[0].end, 9.0, places=3)

    def test_silence_only_media_still_covers_the_duration(self):
        windows = plan_scene_windows([], 8.0)
        self.assertEqual(len(windows), 1)
        self.assertTrue(windows[0].pause)
        self.assertAlmostEqual(windows[0].end, 8.0, places=3)

    def test_batches_stay_small_and_ordered(self):
        windows = plan_scene_windows(narration(155.0)["segments"], 155.0)
        batches = plan_batches(windows)
        self.assertGreater(len(batches), 1)
        flat = [w.index for batch in batches for w in batch]
        self.assertEqual(flat, sorted(flat))
        self.assertEqual(len(flat), len(windows))


class TestBatchPlanning(unittest.TestCase):
    def test_reply_must_cover_every_window(self):
        windows = plan_scene_windows(narration(14.6)["segments"], 14.6)
        reply = json.loads(scene_reply(windows))
        reply["scenes"] = reply["scenes"][:1]
        with self.assertRaises(Exception):
            parse_batch_reply(json.dumps(reply), windows, 1920, 1080, 30)

    def test_scene_timing_is_forced_to_the_window(self):
        windows = plan_scene_windows(narration(14.6)["segments"], 14.6)
        reply = json.loads(scene_reply(windows))
        for scene in reply["scenes"]:
            scene["start"] = 0          # the provider got the timing wrong
            scene["duration"] = 1
        planned = parse_batch_reply(json.dumps(reply), windows, 1920, 1080, 30)
        for item in planned:
            self.assertAlmostEqual(item.scene["start"], item.window.start, places=3)
            self.assertAlmostEqual(item.scene["duration"], item.window.duration, places=3)

    def test_planning_fields_are_extracted(self):
        windows = plan_scene_windows(narration(14.6)["segments"], 14.6)
        planned = parse_batch_reply(scene_reply(windows), windows, 1920, 1080, 30)
        self.assertTrue(planned[0].plan["concept"])
        self.assertTrue(planned[0].plan["motion"])
        self.assertTrue(planned[0].plan["transition"])
        plan = build_scene_plan(planned)
        for field in ("scene_id", "start", "end", "narration", "visual_concept",
                      "motion_elements", "animated_text", "assets", "transition"):
            self.assertIn(field, plan[0])

    def test_prompt_keeps_the_language_and_forbids_translation(self):
        windows = plan_scene_windows(narration(14.6)["segments"], 14.6)
        prompt = build_batch_prompt(windows, 14.6, "hi", False, [], "", "", DEFAULT_PALETTE)
        self.assertIn("never translate", prompt.lower())
        self.assertIn("Spoken language: hi", prompt)
        self.assertIn("Captions are OFF", prompt)

    def test_captions_on_prompt_frees_the_lower_third(self):
        windows = plan_scene_windows(narration(14.6)["segments"], 14.6)
        prompt = build_batch_prompt(windows, 14.6, "en", True, [], "", "", DEFAULT_PALETTE)
        self.assertIn("Captions are ON", prompt)


class TestFullDurationGeneration(unittest.TestCase):
    def test_planner_produces_a_complete_timeline(self):
        analysis = narration(14.6)
        windows = plan_scene_windows(analysis["segments"], 14.6)
        planner = AutoMotionPlanner(FakeGenerate(), 1920, 1080, 30)
        planned = planner.plan(windows, 14.6, "en", True)
        timing = scene_timing_report(planned, 14.6)
        self.assertTrue(timing["complete"], timing)
        self.assertEqual(timing["gaps"], [])
        self.assertEqual(len(planned), len(windows))

    def test_long_media_is_planned_in_batches(self):
        total = 155.0
        sentences = [(0.3 + i * 4.0, 3.9 + i * 4.0, f"Step {i} explains the workflow.")
                     for i in range(38)]
        analysis = narration(total, sentences=sentences)
        windows = plan_scene_windows(analysis["segments"], total)
        generate = FakeGenerate()
        planner = AutoMotionPlanner(generate, 1920, 1080, 30)
        planned = planner.plan(windows, total, "en", False)
        self.assertGreater(len(generate.calls), 1)      # batched, not one huge call
        timing = scene_timing_report(planned, total)
        self.assertTrue(timing["complete"], timing)
        self.assertAlmostEqual(timing["covered"], total, delta=0.2)

    def test_no_scene_is_duplicated_to_fill_time(self):
        windows = plan_scene_windows(narration(14.6)["segments"], 14.6)
        planner = AutoMotionPlanner(FakeGenerate(), 1920, 1080, 30)
        planned = planner.plan(windows, 14.6, "en", True)
        starts = [item.scene["start"] for item in planned]
        self.assertEqual(len(set(starts)), len(starts))
        # Different windows get different content, not one repeated scene.
        contents = [json.dumps(item.scene.get("objects"), sort_keys=True) for item in planned]
        self.assertEqual(len(set(contents)), len(contents))

    def test_scene_timing_report_detects_a_gap(self):
        planned = [fallback_scene(SceneWindow(0, 0.0, 2.0, "a"), 1920, 1080, 30),
                   fallback_scene(SceneWindow(1, 3.0, 5.0, "b"), 1920, 1080, 30)]
        timing = scene_timing_report(planned, 5.0)
        self.assertFalse(timing["complete"])
        self.assertTrue(timing["gaps"])


# ---------------------------------------------------------------------------
# 4. Failure recovery
# ---------------------------------------------------------------------------
class TestFailureRecovery(unittest.TestCase):
    def test_failed_batch_is_retried_on_its_own(self):
        windows = plan_scene_windows(narration(14.6)["segments"], 14.6)
        broken = windows[1].index
        generate = FakeGenerate(fail_windows={broken})
        planner = OneWindowPlanner(generate, 1920, 1080, 30, attempts=2)
        planned = planner.plan(windows, 14.6, "en", True)
        self.assertEqual(len(planned), len(windows))
        self.assertTrue(planner.failures)
        failed = {w for f in planner.failures for w in f["windows"]}
        self.assertEqual(failed, {broken})
        # Only the failed window fell back; the others are real scenes.
        fallbacks = [item for item in planned if not item.generated]
        self.assertEqual([item.window.index for item in fallbacks], [broken])
        # The failed batch was retried, the healthy one was called once.
        self.assertEqual(len(generate.calls), len(windows) + 1)

    def test_a_failed_batch_never_loses_the_whole_plan(self):
        windows = plan_scene_windows(narration(14.6)["segments"], 14.6)
        planner = AutoMotionPlanner(FakeGenerate(fail_windows={0}), 1920, 1080, 30, attempts=1)
        planned = planner.plan(windows, 14.6, "en", True)
        # One batch covers both windows: both fall back, none is lost.
        self.assertEqual(len(planned), len(windows))
        self.assertTrue(all(item.scene["objects"] for item in planned))
        self.assertFalse(any(item.generated for item in planned))
        self.assertEqual(scene_timing_report(planned, 14.6)["complete"], True)

    def test_deterministic_fallback_scene_is_valid(self):
        scene = fallback_scene(SceneWindow(0, 0, 4.0, "Background remove tool"), 1920, 1080, 30)
        self.assertTrue(scene.scene["objects"])
        self.assertTrue(any(obj["animation"] for obj in scene.scene["objects"]))
        self.assertFalse(scene.generated)
        document = assemble_document([scene], 1920, 1080, 30, 4.0, "en", [], False)
        self.assertEqual(validate_document(document), [])
        self.assertEqual(document_problems(document), [])

    def test_retrying_only_failed_windows_keeps_the_rest(self):
        windows = plan_scene_windows(narration(14.6)["segments"], 14.6)
        failed_index = windows[1].index
        first = FakeGenerate(fail_windows={failed_index})
        planner = OneWindowPlanner(first, 1920, 1080, 30, attempts=1)
        planned = planner.plan(windows, 14.6, "en", True)
        self.assertTrue(planner.failures)
        self.assertEqual(set(planner.failures[0]["windows"]), {failed_index})
        self.assertEqual(len(first.calls), len(windows))
        # Second pass: the provider works now, only the failed window is requested.
        second = FakeGenerate()
        retry_planner = AutoMotionPlanner(second, 1920, 1080, 30, attempts=1)
        retried = retry_planner.plan_batch(
            [windows[1]], 14.6, "en", True, [], "", "", False)
        by_index = {item.window.index: item for item in retried}
        merged = [by_index.get(item.window.index, item) for item in planned]
        self.assertEqual(len(merged), len(windows))
        self.assertTrue(all(item.generated for item in merged))
        self.assertEqual(len(second.calls), 1)

    def test_invalid_reply_raises_for_the_retry(self):
        windows = plan_scene_windows(narration(14.6)["segments"], 14.6)
        with self.assertRaises(Exception):
            parse_batch_reply("not json at all", windows, 1920, 1080, 30)


# ---------------------------------------------------------------------------
# 5. Captions
# ---------------------------------------------------------------------------
class TestCaptions(unittest.TestCase):
    def test_captions_use_real_word_timestamps(self):
        analysis = narration(14.6)
        captions = build_captions(analysis, enabled=True)
        self.assertTrue(captions)
        for caption in captions:
            self.assertLessEqual(caption.start, caption.end)
            self.assertGreaterEqual(caption.start, 0.0)
            self.assertLessEqual(caption.end, 14.6)
        # Timestamps follow the speech, not an even division of the video.
        starts = [c.start for c in captions]
        self.assertGreater(starts[0], 0.0)
        gaps = {round(b.start - a.start, 3) for a, b in zip(captions, captions[1:])}
        self.assertGreater(len(gaps), 1)

    def test_captions_off_creates_nothing(self):
        self.assertEqual(build_captions(narration(14.6), enabled=False), [])

    def test_caption_timing_stays_inside_the_speech(self):
        analysis = narration(14.6)
        analysis["speech_regions"] = [[0.4, 3.2], [3.4, 7.0], [7.3, 11.0], [11.2, 14.6]]
        captions = build_captions(analysis, enabled=True)
        self.assertGreaterEqual(captions[0].start, 0.35)
        self.assertLessEqual(captions[-1].end, 14.7)

    def test_caption_text_preserves_the_script(self):
        analysis = {"duration": 6.0, "language": "hi", "transcript": HINDI,
                    "segments": [{"text": HINDI, "start": 0.2, "end": 5.5}], "words": []}
        captions = build_captions(analysis, enabled=True)
        self.assertIn("देखने", " ".join(c.text for c in captions))

    def test_long_sentences_are_split_at_word_boundaries(self):
        text = " ".join(["word"] * 40)
        analysis = {"duration": 10.0, "language": "en", "transcript": text,
                    "segments": [{"text": text, "start": 0.2, "end": 9.8}], "words": []}
        captions = build_captions(analysis, enabled=True)
        self.assertGreater(len(captions), 1)
        self.assertTrue(all(len(c.text) <= 70 for c in captions))

    def test_caption_objects_are_timed_scene_relative(self):
        doc_scenes = [{"start": 0.0, "duration": 7.0}, {"start": 7.0, "duration": 7.6}]
        captions = [CaptionSegment("First line", 1.0, 3.0, "en"),
                    CaptionSegment("Second line", 8.0, 9.5, "en")]
        grouped = caption_objects(captions, doc_scenes)
        self.assertEqual(sorted(grouped), [0, 1])
        first = grouped[0][0]
        self.assertAlmostEqual(first["start"], 1.0, places=3)
        self.assertAlmostEqual(first["end"], 3.0, places=3)
        second = grouped[1][0]
        self.assertAlmostEqual(second["start"], 1.0, places=3)
        self.assertAlmostEqual(second["end"], 2.5, places=3)
        # Captions sit in the lower third and never cover the subject.
        self.assertGreater(first["y"], 0.8)
        self.assertTrue(first["animation"])

    def test_strip_removes_only_captions(self):
        doc = {"scenes": [{"objects": [{"id": "caption_1", "caption": True},
                                       {"id": "headline", "type": "text"}]}]}
        self.assertEqual(strip_caption_objects(doc), 1)
        self.assertEqual([o["id"] for o in doc["scenes"][0]["objects"]], ["headline"])


# ---------------------------------------------------------------------------
# 6. Document assembly (captions ON/OFF, media, assets)
# ---------------------------------------------------------------------------
class TestDocumentAssembly(unittest.TestCase):
    def _planned(self, total=14.6, captions_enabled=True):
        analysis = narration(total)
        windows = plan_scene_windows(analysis["segments"], total)
        planner = AutoMotionPlanner(FakeGenerate(), 1920, 1080, 30)
        planned = planner.plan(windows, total, "en", captions_enabled)
        captions = build_captions(analysis, enabled=captions_enabled)
        doc = assemble_document(planned, 1920, 1080, 30, total, "en", captions,
                                captions_enabled=captions_enabled)
        return doc, planned, captions

    def test_document_is_valid_and_a_unique_scene_tiling(self):
        doc, _planned, _captions = self._planned()
        # Uniqueness/order is checked directly: validate_document() only knows a
        # document generated by the planner (ids are not forced unique there).
        seen = set()
        for scene in doc["scenes"]:
            for obj in scene["objects"]:
                self.assertNotIn(obj["id"], seen, f"duplicate object id {obj['id']}")
                seen.add(obj["id"])
        self.assertEqual(document_problems(doc), [])
        self.assertTrue(validate_document(doc) == [])
        self.assertEqual(doc["kind"], "editable_scene_objects")
        self.assertAlmostEqual(doc["duration"], 14.6, places=2)

    def test_captions_on_adds_caption_objects(self):
        doc, _planned, captions = self._planned(captions_enabled=True)
        caption_objects_in_doc = [o for s in doc["scenes"] for o in s["objects"]
                                  if o.get("caption")]
        self.assertEqual(len(caption_objects_in_doc), len(captions))
        self.assertTrue(doc["media"]["captions"])

    def test_captions_off_keeps_motion_graphics(self):
        doc, planned, _captions = self._planned(captions_enabled=False)
        caption_objects_in_doc = [o for s in doc["scenes"] for o in s["objects"]
                                  if o.get("caption")]
        self.assertEqual(caption_objects_in_doc, [])
        # The narration was still analyzed and used for the scenes.
        self.assertEqual(len(doc["scenes"]), len(planned))
        self.assertTrue(all(s["objects"] for s in doc["scenes"]))
        self.assertTrue(all(s.get("narration") for s in doc["scenes"]))
        self.assertFalse(doc["media"]["captions"])

    def test_scene_plan_is_grounded_in_the_narration(self):
        doc, _planned, _captions = self._planned()
        for scene in doc["scenes"]:
            self.assertTrue(scene.get("narration"))
            self.assertTrue(scene.get("plan", {}).get("concept"))

    def test_video_source_is_part_of_the_document(self):
        planned = [fallback_scene(SceneWindow(0, 0, 4.0, "clip"), 1920, 1080, 30)]
        doc = assemble_document(planned, 1920, 1080, 30, 4.0, "en", [], False,
                                source={"src": "assets/media/source.mp4", "kind": "video",
                                        "width": 640, "height": 360})
        self.assertEqual(doc["source"]["src"], "assets/media/source.mp4")
        self.assertEqual(doc["media"]["kind"], "video")

    def test_palette_from_rules_uses_the_active_preset(self):
        class Rules:
            class rules:
                class palette:
                    colors = {"background": "#101820", "surface": "#1b2a3a",
                              "primary": "#ff5c00", "accent": "#ffd166", "text": "#ffffff"}
        palette = palette_from_rules(Rules)
        self.assertEqual(palette["primary"], "#ff5c00")
        self.assertEqual(palette_from_rules(None)["primary"], DEFAULT_PALETTE["primary"])


# ---------------------------------------------------------------------------
# 7. Worker end to end (fake provider, real FFmpeg media, real files)
# ---------------------------------------------------------------------------
class FakeManager:
    """Minimal provider manager double used by the worker in tests."""

    def __init__(self, reply=None, fail=False):
        self.calls = []
        self.reply = reply or scene_reply
        self.fail = fail

    def generate(self, provider, model, system_prompt, user_prompt, **kwargs):
        self.calls.append((system_prompt, user_prompt))
        if self.fail:
            raise RuntimeError("provider unavailable")
        windows = _windows_from_prompt(user_prompt)
        return self.reply(windows)


@unittest.skipUnless(HAS_FFMPEG, "FFmpeg is required for the end-to-end worker test")
class TestAutoMotionWorker(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import subprocess
        cls.tmp = Path(tempfile.mkdtemp(prefix="mf_auto_e2e_"))
        cls.media = cls.tmp / "narration.mp3"
        subprocess.run([FF.ffmpeg, "-y", "-v", "error", "-f", "lavfi", "-i",
                        "sine=frequency=200:duration=12", "-ac", "1", str(cls.media)],
                       capture_output=True, timeout=120)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _worker(self, captions=True, manager=None, media=None):
        from workers.auto_motion_worker import AutoMotionWorker
        return AutoMotionWorker(
            manager or FakeManager(), "Gemini", "gemini-2.5-flash", "", str(media or self.media),
            self.tmp, project_name="AutoE2E", ffmpeg=FF, captions_enabled=captions,
            transcribe_fn=transcribe_stub("en", ENGLISH),
            width=1920, height=1080, fps=30)

    def _run(self, worker):
        """Run the pipeline and capture the emitted payload (like the thread does)."""
        captured = {}
        errors = []
        worker.result.connect(lambda payload: captured.update(payload))
        worker.error.connect(lambda stage, message: errors.append((stage, message)))
        worker.run()
        return captured, errors

    def test_full_automatic_generation_writes_a_reopenable_project(self):
        worker = self._worker(captions=True)
        payload, errors = self._run(worker)
        self.assertEqual(errors, [])
        folder = Path(payload["folder"])
        self.assertTrue((folder / "index.html").is_file())
        self.assertTrue((folder / "scene_objects.json").is_file())
        self.assertTrue((folder / "motionforge.json").is_file())
        # The original narration is part of the project (never replaced).
        narration_rel = payload["document"]["media"].get("narration_audio", "")
        self.assertTrue(narration_rel)
        narration = folder / narration_rel
        self.assertTrue(narration.is_file())
        self.assertGreater(narration.stat().st_size, 0)
        # Full duration coverage.
        self.assertTrue(payload["timing"]["complete"], payload["timing"])
        self.assertAlmostEqual(payload["timing"]["duration"], 12.0, delta=0.3)
        self.assertTrue(payload["captions"])
        # Project reopens as an editable scene project with the right duration.
        from core.project_loader import import_project
        project = import_project(folder)
        self.assertTrue(project.editable_scene_objects)
        self.assertAlmostEqual(project.duration, 12.0, delta=0.4)
        self.assertTrue(project.narration_audio_path is not None)
        self.assertEqual(project.media.get("language"), "en")
        document = load_document(project.scene_doc_path)
        self.assertTrue(any(o.get("caption") for s in document["scenes"]
                            for o in s["objects"]))
        # Save/reopen keeps the media metadata.
        from config.settings import settings_dir
        project.save(settings_dir())
        reopened = import_project(folder)
        self.assertEqual(reopened.media.get("captions"), True)

    def test_captions_off_produces_no_caption_track(self):
        worker = self._worker(captions=False)
        payload, errors = self._run(worker)
        self.assertEqual(errors, [])
        self.assertFalse(payload["captions_enabled"])
        document = payload["document"]
        self.assertFalse(document["media"]["captions"])
        self.assertFalse(any(o.get("caption") for s in document["scenes"]
                             for o in s["objects"]))
        # Motion graphics still exist for the whole duration.
        self.assertTrue(payload["timing"]["complete"])
        self.assertTrue(all(s["objects"] for s in document["scenes"]))

    def test_transcription_failure_keeps_the_media_analysis(self):
        from workers.auto_motion_worker import AutoMotionWorker

        def boom(audio_path, duration):
            raise RuntimeError("transcription service down")

        worker = AutoMotionWorker(
            FakeManager(), "Gemini", "m", "", str(self.media), self.tmp,
            project_name="Fail", ffmpeg=FF, transcribe_fn=boom)
        payload, errors = self._run(worker)
        self.assertTrue(errors)
        self.assertEqual(errors[0][0], "transcribing")
        self.assertIn("Transcription failed", errors[0][1])
        # Analysis already succeeded and is reusable for a retry.
        self.assertAlmostEqual(worker.media["duration"], 12.0, delta=0.3)
        self.assertTrue(worker.media.get("analysis_audio"))

    def test_retry_reuses_transcription_and_successful_scenes(self):
        from workers.auto_motion_worker import AutoMotionWorker
        first = self._worker(captions=True)
        payload, errors = self._run(first)
        self.assertEqual(errors, [])
        # Simulate a retry of one failed window with the stored state.
        broken = first.windows[0].index
        previous = {
            "media": first.media, "transcription": first.transcription,
            "captions": first.captions, "windows": first.windows,
            "planned": first.planned, "failed_windows": [broken],
            "project_folder": payload["folder"],
        }
        retry = AutoMotionWorker(
            FakeManager(), "Gemini", "m", "", str(self.media), self.tmp,
            project_name="Retry", ffmpeg=FF, captions_enabled=True,
            transcribe_fn=transcribe_stub("en", ENGLISH), previous=previous)
        captured, errors = self._run(retry)
        self.assertEqual(errors, [])
        self.assertTrue(captured["timing"]["complete"])
        self.assertEqual(captured["failed_windows"], [])

    def test_provider_failure_falls_back_and_is_reported(self):
        worker = self._worker(captions=True, manager=FakeManager(fail=True))
        payload, errors = self._run(worker)
        self.assertEqual(errors, [])
        self.assertTrue(payload["failures"])
        self.assertTrue(payload["failed_windows"])
        self.assertTrue(payload["timing"]["complete"])
        self.assertTrue(all(s["objects"] for s in payload["document"]["scenes"]))

    def test_video_upload_keeps_the_original_footage(self):
        import subprocess
        video = self.tmp / "clip.mp4"
        subprocess.run([FF.ffmpeg, "-y", "-v", "error", "-f", "lavfi", "-i",
                        "testsrc=size=320x240:rate=24:duration=6",
                        "-f", "lavfi", "-i", "sine=frequency=300:duration=6",
                        "-shortest", "-pix_fmt", "yuv420p", str(video)],
                       capture_output=True, timeout=180)
        worker = self._worker(captions=False, media=video)
        payload, errors = self._run(worker)
        self.assertEqual(errors, [])
        folder = Path(payload["folder"])
        document = payload["document"]
        self.assertEqual(document["source"]["src"], "assets/media/source.mp4")
        self.assertTrue((folder / "assets/media/source.mp4").is_file())
        self.assertTrue((folder / "assets/media/narration.m4a").is_file())
        from core.project_loader import import_project
        project = import_project(folder)
        self.assertTrue(project.source_media_path is not None)
        self.assertEqual(project.media.get("source", {}).get("kind"), "video")


# ---------------------------------------------------------------------------
# 8. Export synchronisation
# ---------------------------------------------------------------------------
class TestExportSynchronisation(unittest.TestCase):
    def _plan(self, **kwargs):
        from core.export_settings import ExportSettings
        from core.video_encoder import build_encoder_plan
        from utils.ffmpeg_utils import FfmpegInfo

        settings = ExportSettings(width=1920, height=1080, fps=30, duration=10, **kwargs)
        frames = Path(tempfile.gettempdir()) / "mf_frames"
        plan = build_encoder_plan(settings, FfmpegInfo(), frames, frames / "out.mp4",
                                  300, 1920, 1080)
        return " ".join(str(part) for part in plan.commands[0] if part is not None)

    def test_encoder_muxes_the_original_narration(self):
        command = self._plan(audio_source=str(Path(tempfile.gettempdir()) / "narration.m4a"))
        self.assertIn("narration.m4a", command)
        self.assertIn("-map 0:v:0", command)
        self.assertIn("-map 1:a:0", command)
        self.assertIn("aac", command)
        self.assertNotIn("-an", command)

    def test_no_narration_keeps_the_silent_export(self):
        self.assertIn("-an", self._plan())

    def test_project_exposes_the_narration_audio_path(self):
        from core.project_manager import MotionForgeProject
        tmp = Path(tempfile.mkdtemp(prefix="mf_auto_export_"))
        try:
            (tmp / "assets/media").mkdir(parents=True)
            (tmp / "assets/media/narration.m4a").write_bytes(b"x")
            project = MotionForgeProject(tmp)
            project.media = {"narration_audio": "assets/media/narration.m4a"}
            self.assertEqual(project.narration_audio_path.name, "narration.m4a")
            project.media = {}
            self.assertIsNone(project.narration_audio_path)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# 9. Preview runtime (real Chromium): captions, overlays and seeking
# ---------------------------------------------------------------------------
def _chromium_ready() -> tuple:
    try:
        from utils.system_info import chromium_status
        return chromium_status()
    except Exception as exc:  # pragma: no cover
        return False, str(exc)


CHROMIUM_OK, CHROMIUM_MSG = _chromium_ready()


@unittest.skipUnless(CHROMIUM_OK, f"Chromium unavailable: {CHROMIUM_MSG}")
class TestAutoDocumentInBrowser(unittest.TestCase):
    """The generated document really renders, seeks and shows captions."""

    @classmethod
    def setUpClass(cls):
        import tempfile as _t
        from playwright.sync_api import sync_playwright

        from core.ai.code_generator import parse_editable_scene_response
        from core.ai.project_generator import write_project
        from core.local_server import LocalServer

        analysis = narration(12.0)
        windows = plan_scene_windows(analysis["segments"], 12.0)
        planner = AutoMotionPlanner(FakeGenerate(), 1280, 720, 30)
        planned = planner.plan(windows, 12.0, "en", True)
        captions = build_captions(analysis, enabled=True)
        document = assemble_document(planned, 1280, 720, 30, 12.0, "en", captions, True)
        project = parse_editable_scene_response("", 1280, 720, 12.0, 30, document=document)
        cls.tmp = Path(_t.mkdtemp(prefix="mf_auto_browser_"))
        cls.folder, _warnings = write_project(project, cls.tmp, "AutoBrowser")
        cls.server = LocalServer(cls.folder)
        cls.server.start()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()
        cls.errors = []
        cls.page = cls.browser.new_page(viewport={"width": 1280, "height": 720})
        cls.page.on("pageerror", lambda exc: cls.errors.append(str(exc)))
        cls.page.goto(cls.server.url_for("index.html"))
        cls.page.wait_for_timeout(900)

    @classmethod
    def tearDownClass(cls):
        import shutil as _shutil
        try:
            cls.browser.close()
            cls.playwright.stop()
        finally:
            cls.server.stop()
            _shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_01_boots_and_reports_the_full_duration(self):
        self.assertIsNone(self.page.evaluate("window.__MF_BOOT_ERROR"))
        duration = self.page.evaluate("window.MotionForge.duration")
        self.assertAlmostEqual(duration, 12.0, delta=0.2)

    def test_02_scene_list_matches_the_plan(self):
        scenes = self.page.evaluate("window.MotionForge.scenes")
        self.assertGreaterEqual(len(scenes), 2)
        self.assertAlmostEqual(scenes[0]["start"], 0.0, delta=0.01)
        self.assertAlmostEqual(scenes[-1]["end"], 12.0, delta=0.3)

    def test_03_seeking_is_deterministic(self):
        first = self.page.evaluate(
            "() => { window.MotionForge.seek(4.0); return window.MFSceneDoc.objects().length; }")
        self.page.evaluate("window.MotionForge.seek(9.0)")
        second = self.page.evaluate(
            "() => { window.MotionForge.seek(4.0); return window.MFSceneDoc.objects().length; }")
        self.assertEqual(first, second)

    def test_04_caption_objects_exist_and_animate(self):
        ids = self.page.evaluate("window.MFSceneDoc.objects().map(o => o.id)")
        self.assertTrue(any(str(i).startswith("caption_") for i in ids))
        self.page.evaluate("window.MotionForge.seek(2.0)")
        alphas = self.page.evaluate(
            "() => window.MFSceneDoc.objects()"
            ".filter(o => String(o.id).startsWith('caption_'))"
            ".map(o => window.MFSceneDoc.adapter().byId[o.id].node.alpha)")
        self.assertTrue(alphas)
        self.assertTrue(any(a > 0.05 for a in alphas))

    def test_05_no_page_errors(self):
        self.assertEqual(self.errors, [])


# ---------------------------------------------------------------------------
# 10. Regression: existing prompt generation and asset-aware generation
# ---------------------------------------------------------------------------
class TestRegressions(unittest.TestCase):
    def test_prompt_generation_still_works_without_media(self):
        from core.ai.prompt_manager import build_system_prompt, build_user_prompt
        # Automatic media-driven generation is an opt-in argument: prompting
        # without media must keep producing exactly the old prompt.
        system = build_system_prompt(None, rules_enabled=False)
        user = build_user_prompt("Create a 10 second logo reveal", "", [], mode="generate")
        self.assertIn("motion-graphics engineer", system)
        self.assertIn("Create a 10 second logo reveal", user)
        self.assertNotIn("MEDIA-DRIVEN", user.upper())
        self.assertNotIn("AUTOMATIC MEDIA", build_user_prompt("x", "", [], mode="generate").upper())
        # The automatic block is only added when media analysis is supplied.
        with_media = build_user_prompt("x", "", [], mode="generate",
                                       automatic_media={"transcript": "hi"})
        self.assertIn("AUTOMATIC MEDIA-DRIVEN GENERATION", with_media)

    def test_editable_scene_generation_is_unaffected(self):
        from core.ai.code_generator import parse_editable_scene_response
        raw = json.dumps({"summary": "s", "scenes": [{
            "name": "One", "start": 0, "duration": 3,
            "objects": [{"id": "t", "type": "text", "text": "Hello", "x": 0.1, "y": 0.1,
                         "w": 0.5, "h": 0.2,
                         "animation": [{"property": "opacity", "from": 0, "to": 1,
                                        "start": 0, "duration": 0.5}]}]}]})
        project = parse_editable_scene_response(raw, 1920, 1080, 3, 30)
        self.assertTrue(project.editable_scene_objects)
        self.assertIn("scene_objects.json", project.files)
        self.assertNotIn("source", project.scene_document)

    def test_asset_block_still_reaches_the_prompt(self):
        from core.ai.asset_context import build_asset_block
        from core.ai.asset_registry import AssetRecord, AssetRegistry
        registry = AssetRegistry(None)
        registry.records = [AssetRecord(asset_id="asset_1", filename="assets/logos/logo.png",
                                        kind="logo", original_name="logo.png", selected=True)]
        block = build_asset_block(registry)
        self.assertIn("assets/logos/logo.png", block)
        self.assertIn("ASSET USAGE RULES", block)

    def test_auto_prompt_carries_the_asset_block(self):
        windows = plan_scene_windows(narration(14.6)["segments"], 14.6)
        prompt = build_batch_prompt(windows, 14.6, "en", True, [], "", 
                                    "UPLOADED ASSETS:\n- assets/logos/logo.png", DEFAULT_PALETTE)
        self.assertIn("assets/logos/logo.png", prompt)

    def test_project_without_media_has_no_media_metadata(self):
        from core.project_manager import MotionForgeProject
        project = MotionForgeProject(ROOT / "demo_project")
        self.assertEqual(project.media, {})
        self.assertIsNone(project.narration_audio_path)


if __name__ == "__main__":
    unittest.main(verbosity=2)
