"""Voiceover to Motion: dedicated workspace, plan pipeline and generation.

Covers the acceptance criteria with *real* media (FFmpeg-generated files) and
stubbed providers (no network): uploads, audio extraction, Hindi/Hinglish/English
transcription, timestamps, scene-plan JSON, the automatic prompt, every option
combination, original-media preservation, motion-only output, the caption toggle,
face-safe placement, full-duration planning, provider configuration, API errors,
generated-code validation and project save/reopen.

Run:  python -m unittest tests.test_voiceover_motion -v
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.ai.task_providers import (  # noqa: E402
    STAGE_IDS,
    StageProvider,
    TaskProviderError,
    TaskProviders,
)
from core.auto_captions import build_captions  # noqa: E402
from core.face_tracking import (  # noqa: E402
    covers_face,
    detect_faces,
    expand_rect,
    opencv_available,
    resolve_placement,
    safe_band,
    track_faces,
)
from core.media_analysis import MediaAnalysisError, analyze_media, inspect_media  # noqa: E402
from core.scene_objects import load_document, validate_document  # noqa: E402
from core.video_understanding import (  # noqa: E402
    analyze_video,
    face_regions_from_observations,
    parse_observations,
    sample_timestamps,
)
from core.voiceover_motion import (  # noqa: E402
    PlanEntry,
    apply_plan_edits,
    assemble_motion_document,
    build_plan_prompt,
    build_professional_prompt,
    caption_overlap_problems,
    captions_from_segments,
    deterministic_plan,
    document_timing_problems,
    parse_plan_reply,
    plan_payload,
    plan_problems,
    plan_to_planned_scene,
    plan_windows,
)
from core.voiceover_options import (  # noqa: E402
    CAPTION_PRESETS,
    CAPTION_PRESET_NAMES,
    COMPOSITION_MOTION,
    COMPOSITION_OVERLAY,
    GenerationOptions,
    caption_preset,
    composition_plan,
    options_from_settings,
    save_options,
)
from utils.ffmpeg_utils import detect_ffmpeg, run_hidden  # noqa: E402

FF = detect_ffmpeg("", "")
HAS_FFMPEG = bool(FF.available)

ENGLISH = "Today we are exploring a new AI tool. It removes backgrounds automatically."
HINGLISH = "Aaj hum ek naya AI tool dekhenge. Ye background hata deta hai."
HINDI = "आज हम एक नया एआई टूल देखेंगे। यह बैकग्राउंड हटा देता है।"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------
def make_media(folder: Path, name: str, seconds: float = 8.0, video: bool = True,
               audio: bool = True) -> Path:
    """Real media via FFmpeg (tiny video with a tone, or a tone-only audio file)."""
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / name
    if video:
        args = [FF.ffmpeg, "-y", "-v", "error"]
        args += ["-f", "lavfi", "-i", f"testsrc2=size=320x180:rate=25:duration={seconds}"]
        if audio:
            args += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}"]
        args += ["-c:v", "libx264", "-pix_fmt", "yuv420p"]
        args += ["-c:a", "aac", "-shortest"] if audio else ["-an"]
        args += [str(target)]
    else:
        args = [FF.ffmpeg, "-y", "-v", "error", "-f", "lavfi",
                "-i", f"sine=frequency=440:duration={seconds}", "-c:a", "libmp3lame", str(target)]
    result = run_hidden(args, timeout=120)
    if result.returncode != 0 or not target.is_file():
        raise unittest.SkipTest("FFmpeg could not create the test media")
    return target


def segments(text: str, duration: float, count: int = 3) -> list:
    words = text.split()
    per = max(1, len(words) // count)
    out = []
    step = duration / count
    for index in range(count):
        chunk = " ".join(words[index * per:(index + 1) * per] if index < count - 1 else words[index * per:])
        if chunk:
            out.append({"text": chunk, "start": round(index * step + 0.2, 3),
                        "end": round((index + 1) * step - 0.1, 3)})
    return out


def transcript(language: str, text: str, duration: float) -> dict:
    return {"language": language, "language_name": language.upper(),
            "transcript": text, "segments": segments(text, duration), "words": []}


def plan_reply(windows, options=None) -> str:
    options = options or GenerationOptions()
    scenes = []
    for window in windows:
        scenes.append({
            "id": f"scene_{window.index + 1}",
            "name": f"Scene {window.index + 1}",
            "start": window.start, "end": window.end,
            "narration": window.text,
            "concept": f"Visual for: {window.text[:60]}",
            "graphic_type": "mixed",
            "animation_style": "slide-up",
            "caption": {"enabled": options.generate_captions, "text": "", "design": "Minimal Clean"},
            "placement": {"x": 0.06, "y": 0.1, "w": 0.42, "h": 0.2},
            "face_safe": "top-right",
            "video_background": "use" if options.original_video_background else "none",
            "motion_only": "yes" if options.motion_only else "",
            "transition": "fade",
            "assets": [],
        })
    return json.dumps({"summary": "Narration explainer", "scenes": scenes})


def analyse(text: str, language: str, duration: float) -> dict:
    """The transcript → caption → plan windows of one run (shared helper)."""
    data = transcript(language, text, duration)
    captions = captions_from_segments(data["segments"], duration, language)
    windows = plan_windows(data["segments"], duration, [], captions, [])
    return {"transcript": data, "captions": captions, "windows": windows}


# ---------------------------------------------------------------------------
# A. Uploads and media information
# ---------------------------------------------------------------------------
class TestVoiceoverUploads(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mf_vo2m_"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    @unittest.skipUnless(HAS_FFMPEG, "FFmpeg required")
    def test_video_upload_inspection(self):
        video = make_media(self.tmp, "clip.mp4", 6.0)
        media = inspect_media(video, FF)
        self.assertTrue(media["is_video"])
        self.assertTrue(media["has_audio"])
        self.assertAlmostEqual(media["duration"], 6.0, delta=0.4)
        self.assertEqual((media["width"], media["height"]), (320, 180))

    @unittest.skipUnless(HAS_FFMPEG, "FFmpeg required")
    def test_voiceover_upload_inspection(self):
        audio = make_media(self.tmp, "voice.mp3", 5.0, video=False)
        media = inspect_media(audio, FF)
        self.assertFalse(media["is_video"])
        self.assertAlmostEqual(media["duration"], 5.0, delta=0.5)

    @unittest.skipUnless(HAS_FFMPEG, "FFmpeg required")
    def test_video_without_audio_is_rejected_for_narration(self):
        silent = make_media(self.tmp, "silent.mp4", 3.0, audio=False)
        with self.assertRaises(MediaAnalysisError):
            inspect_media(silent, FF)
        allowed = inspect_media(silent, FF, allow_silent_video=True)
        self.assertFalse(allowed["has_audio"])

    def test_unsupported_upload_is_rejected(self):
        path = self.tmp / "notes.txt"
        path.write_text("hello", encoding="utf-8")
        with self.assertRaises(MediaAnalysisError):
            inspect_media(path, FF)

    @unittest.skipUnless(HAS_FFMPEG, "FFmpeg required")
    def test_audio_extraction_and_original_is_untouched(self):
        video = make_media(self.tmp, "narration.mp4", 4.0)
        before = video.read_bytes()
        media = analyze_media(video, FF, self.tmp / "work")
        analysis = Path(media["analysis_audio"])
        self.assertTrue(analysis.is_file())
        self.assertEqual(analysis.suffix, ".wav")
        probe = inspect_media(analysis, FF)
        self.assertGreater(probe["duration"], 3.0)
        self.assertEqual(video.read_bytes(), before, "analysis must never modify the upload")


# ---------------------------------------------------------------------------
# B. Speech analysis: languages, timestamps, caption toggle
# ---------------------------------------------------------------------------
class TestSpeechAnalysis(unittest.TestCase):
    def test_hindi_transcript_is_preserved_verbatim(self):
        data = analyse(HINDI, "hi", 9.0)
        captions = data["captions"]
        self.assertTrue(captions)
        joined = " ".join(c.text for c in captions)
        for word in ("आज", "बैकग्राउंड"):
            self.assertIn(word, joined)
        self.assertEqual(data["transcript"]["language"], "hi")
        # No Latin transliteration was introduced.
        self.assertNotIn("aaj", joined.lower())

    def test_hinglish_stays_roman(self):
        data = analyse(HINGLISH, "hi-Latn", 9.0)
        joined = " ".join(c.text for c in data["captions"])
        self.assertIn("Aaj hum", joined)
        self.assertNotIn("आज", joined)

    def test_english_transcript_and_timestamps(self):
        data = analyse(ENGLISH, "en", 9.0)
        captions = data["captions"]
        # Captions are ordered by time, so pair them with the segment that starts
        # at the same moment rather than by list position.
        by_start = {round(s["start"], 3): s for s in data["transcript"]["segments"]}
        for caption in captions:
            segment = by_start[round(caption.start, 3)]
            self.assertGreaterEqual(caption.start, segment["start"] - 0.01)
            self.assertLessEqual(caption.end, segment["end"] + 0.01)
            self.assertEqual(caption.text, segment["text"])
        # Timestamps are strictly ordered (no invented even split backwards).
        starts = [c.start for c in captions]
        self.assertEqual(starts, sorted(starts))

    def test_word_timestamps_beat_sentence_timestamps(self):
        words = [{"text": w, "start": 0.2 + i * 0.3, "end": 0.5 + i * 0.3}
                 for i, w in enumerate(ENGLISH.split())]
        captions = build_captions({"duration": 12.0, "language": "en",
                                   "segments": [{"text": ENGLISH, "start": 0.2, "end": 11.0}],
                                   "words": words})
        self.assertTrue(captions)
        self.assertAlmostEqual(captions[0].start, 0.2, delta=0.01)

    def test_captions_toggle_off_still_keeps_speech_for_planning(self):
        data = analyse(ENGLISH, "en", 9.0)
        options = GenerationOptions(generate_captions=False)
        plan = deterministic_plan(data["windows"], 9.0, data["captions"], options,
                                  caption_preset("Minimal Clean"))
        self.assertTrue(plan)
        self.assertFalse(any(entry.caption_enabled for entry in plan))
        # The narration still drives planning when captions are off.
        self.assertTrue(any(entry.narration for entry in plan))
        document = assemble_motion_document(
            [plan_to_planned_scene(e, plan_payload(plan), 1920, 1080, 30,
                                   {"background": "#000000", "surface": "#111111",
                                    "primary": "#4f8cff", "accent": "#ffd166",
                                    "text": "#ffffff"}) for e in plan],
            {"duration": 9.0, "is_video": False, "language": "en"}, options,
            caption_preset("Minimal Clean"), data["captions"])
        captions = [o for s in document["scenes"] for o in s["objects"] if o.get("caption")]
        self.assertEqual(captions, [])


# ---------------------------------------------------------------------------
# C. Scene plan
# ---------------------------------------------------------------------------
class TestScenePlan(unittest.TestCase):
    def setUp(self):
        self.data = analyse(ENGLISH, "en", 12.0)

    def test_plan_tiles_the_complete_duration(self):
        windows = self.data["windows"]
        self.assertEqual(windows[0].start, 0.0)
        self.assertAlmostEqual(windows[-1].end, 12.0, places=3)
        for previous, current in zip(windows, windows[1:]):
            self.assertAlmostEqual(previous.end, current.start, places=3)

    def test_long_media_has_no_fifteen_second_limit(self):
        long_text = " ".join([ENGLISH] * 12)
        data = analyse(long_text, "en", 180.0)
        windows = plan_windows(data["transcript"]["segments"], 180.0)
        self.assertAlmostEqual(windows[-1].end, 180.0, places=2)
        self.assertGreater(len(windows), 6)

    def test_scene_changes_snap_to_boundaries(self):
        data = analyse(ENGLISH, "en", 12.0)
        first = data["windows"][1].start
        windows = plan_windows(data["transcript"]["segments"], 12.0, [], data["captions"],
                               [first + 0.1])
        self.assertAlmostEqual(windows[1].start, first + 0.1, delta=0.2)

    def test_plan_reply_is_parsed_and_editable(self):
        windows = self.data["windows"]
        plan = parse_plan_reply(plan_reply(windows), windows, 12.0, GenerationOptions(),
                                caption_preset("Bold Creator"), self.data["captions"])
        self.assertEqual(len(plan), len(windows))
        for entry, window in zip(plan, windows):
            self.assertAlmostEqual(entry.start, window.start, places=2)
            self.assertAlmostEqual(entry.end, window.end, places=2)
            self.assertTrue(entry.caption_text)
        payload = plan_payload(plan)
        self.assertEqual(payload["kind"], "voiceover_motion_plan")
        self.assertEqual(plan_problems(plan, 12.0), [])
        edited = apply_plan_edits(plan, {plan[0].scene_id: {"concept": "A new idea",
                                                           "graphic_type": "shape"}})
        self.assertEqual(edited[0].concept, "A new idea")
        self.assertEqual(edited[0].graphic_type, "shape")

    def test_plan_reply_with_too_few_scenes_is_rejected(self):
        windows = self.data["windows"]
        payload = json.loads(plan_reply(windows[:1]))
        with self.assertRaises(Exception):
            parse_plan_reply(json.dumps(payload), windows, 12.0)

    def test_plan_reply_not_json_is_rejected(self):
        with self.assertRaises(Exception):
            parse_plan_reply("I cannot help with that.", self.data["windows"], 12.0)

    def test_plan_concept_changes_the_generated_objects(self):
        windows = self.data["windows"]
        options = GenerationOptions()
        base = parse_plan_reply(plan_reply(windows), windows, 12.0, options)
        shape = apply_plan_edits(base, {base[0].scene_id: {"graphic_type": "shape"}})
        text = apply_plan_edits(base, {base[0].scene_id: {"graphic_type": "text"}})
        palette = {"background": "#000000", "surface": "#111111", "primary": "#4f8cff",
                   "accent": "#ffd166", "text": "#ffffff"}
        shape_scene = plan_to_planned_scene(shape[0], plan_payload(shape), 1920, 1080, 30, palette)
        text_scene = plan_to_planned_scene(text[0], plan_payload(text), 1920, 1080, 30, palette)
        shape_types = {o["type"] for o in shape_scene.scene["objects"]}
        text_types = {o["type"] for o in text_scene.scene["objects"]}
        self.assertIn("shape", shape_types)
        self.assertNotIn("shape", text_types)
        self.assertIn("text", text_types)


# ---------------------------------------------------------------------------
# D. Professional prompt
# ---------------------------------------------------------------------------
class TestProfessionalPrompt(unittest.TestCase):
    def test_prompt_describes_every_required_section(self):
        data = analyse(ENGLISH, "en", 9.0)
        options = GenerationOptions()
        plan = parse_plan_reply(plan_reply(data["windows"]), data["windows"], 9.0, options,
                                caption_preset("Tech Neon"), data["captions"])
        prompt = build_professional_prompt(
            plan, {"duration": 9.0, "width": 1920, "height": 1080, "fps": 30,
                   "is_video": True, "language": "en"}, options, caption_preset("Tech Neon"),
            {"background": "#0b1020", "surface": "#16213e", "primary": "#4f8cff",
             "accent": "#ffd166", "text": "#f5f7ff"})
        for needle in ("OUTPUT", "1920 x 1080", "9.000 s", "DESIGN SYSTEM", "Typography",
                       "Palette", "MOTION BEHAVIOUR", "CAPTIONS", "Tech Neon", "FACE SAFETY",
                       "ASSETS", "SCENE PLAN", "window.MotionForge", "seek(t)"):
            self.assertIn(needle, prompt)

    def test_motion_only_prompt_forbids_the_original_video(self):
        data = analyse(ENGLISH, "en", 9.0)
        options = GenerationOptions(motion_only=True)
        plan = deterministic_plan(data["windows"], 9.0, data["captions"], options,
                                  caption_preset("Minimal Clean"))
        prompt = build_professional_prompt(
            plan, {"duration": 9.0, "width": 1080, "height": 1920, "fps": 30,
                   "is_video": True, "language": "en"}, options, caption_preset("Minimal Clean"))
        self.assertIn("original video must NOT appear", prompt)

    def test_plan_prompt_contains_windows_and_observations(self):
        data = analyse(ENGLISH, "en", 9.0)
        prompt = build_plan_prompt(data["windows"], 9.0, "en", True, None,
                                   GenerationOptions())
        self.assertIn("WINDOW 1", prompt)
        self.assertIn("Keep every on-screen word", prompt)


# ---------------------------------------------------------------------------
# E. Option combinations / composition
# ---------------------------------------------------------------------------
class TestGenerationOptions(unittest.TestCase):
    def _doc(self, options: GenerationOptions):
        data = analyse(ENGLISH, "en", 9.0)
        palette = {"background": "#0b1020", "surface": "#16213e", "primary": "#4f8cff",
                   "accent": "#ffd166", "text": "#f5f7ff"}
        plan = deterministic_plan(data["windows"], 9.0, data["captions"], options,
                                  caption_preset("Minimal Clean"))
        planned = [plan_to_planned_scene(entry, plan_payload(plan), 1920, 1080, 30, palette)
                   for entry in plan]
        source = {"src": "assets/media/source.mp4", "kind": "video", "width": 320,
                  "height": 180, "fit": "cover"}
        return assemble_motion_document(
            planned, {"duration": 9.0, "is_video": True, "has_audio": True, "language": "en"},
            options, caption_preset("Minimal Clean"), data["captions"], source=source), plan

    def test_every_boolean_combination_is_valid(self):
        keys = ("generate_captions", "generate_motion_graphics", "original_video_background",
                "preserve_original_audio", "face_protection", "motion_only", "use_uploaded_assets")
        for mask in range(2 ** len(keys)):
            values = {key: bool(mask & (1 << i)) for i, key in enumerate(keys)}
            options = GenerationOptions(**values)
            plan = composition_plan(options, has_video=True)
            self.assertEqual(plan["include_video"],
                             values["original_video_background"] and not values["motion_only"])
            expected = (COMPOSITION_MOTION
                        if (values["motion_only"] or not values["original_video_background"])
                        else COMPOSITION_OVERLAY)
            self.assertEqual(plan["composition"], expected)
            self.assertEqual(bool(options.blocked()),
                             not (values["generate_captions"] or values["generate_motion_graphics"]))

    def test_original_video_background_keeps_the_footage(self):
        document, _plan = self._doc(GenerationOptions(original_video_background=True))
        self.assertEqual(document["source"]["src"], "assets/media/source.mp4")
        self.assertEqual(document["media"]["composition"], COMPOSITION_OVERLAY)

    def test_motion_only_never_includes_the_original_video(self):
        document, _plan = self._doc(GenerationOptions(motion_only=True,
                                                     original_video_background=True))
        self.assertNotIn("source", document)
        self.assertEqual(document["media"]["composition"], COMPOSITION_MOTION)
        self.assertNotIn("source", document["media"])

    def test_transparent_background_only_for_motion_only(self):
        options = GenerationOptions(motion_only=True, background_mode="transparent")
        self.assertTrue(options.transparent)
        document, _plan = self._doc(options)
        self.assertTrue(document["media"]["transparent"])
        self.assertTrue(all(s["background"].get("transparent") for s in document["scenes"]))
        non_motion = GenerationOptions(background_mode="transparent")
        self.assertFalse(non_motion.transparent)

    def test_motion_graphics_off_renders_captions_only(self):
        document, _plan = self._doc(GenerationOptions(generate_motion_graphics=False))
        objects = [o for s in document["scenes"] for o in s["objects"]]
        self.assertTrue(objects)
        self.assertTrue(all(o.get("caption") for o in objects))

    def test_options_persist_in_settings(self):
        from config.settings import AppSettings

        settings = AppSettings()
        save_options(settings, GenerationOptions(generate_captions=False, motion_only=True),
                     "Tech Neon", "C:/out")
        restored = options_from_settings(settings)
        self.assertFalse(restored.generate_captions)
        self.assertTrue(restored.motion_only)
        self.assertEqual(settings.vo2m_caption_preset, "Tech Neon")
        self.assertEqual(settings.vo2m_output_dir, "C:/out")


# ---------------------------------------------------------------------------
# F. Captions, face safety and document validation
# ---------------------------------------------------------------------------
class TestCaptionsAndFaceSafety(unittest.TestCase):
    def test_caption_presets_apply_without_touching_words(self):
        self.assertGreaterEqual(len(CAPTION_PRESET_NAMES), 6)
        data = analyse(ENGLISH, "en", 9.0)
        options = GenerationOptions()
        palette = {"background": "#000000", "surface": "#111111", "primary": "#4f8cff",
                   "accent": "#ffd166", "text": "#ffffff"}
        seen_positions = set()
        for preset in CAPTION_PRESETS:
            plan = deterministic_plan(data["windows"], 9.0, data["captions"], options, preset)
            planned = [plan_to_planned_scene(e, plan_payload(plan), 1920, 1080, 30, palette)
                       for e in plan]
            document = assemble_motion_document(
                planned, {"duration": 9.0, "is_video": False, "language": "en"}, options,
                preset, data["captions"])
            captions = [o for s in document["scenes"] for o in s["objects"] if o.get("caption")]
            self.assertTrue(captions, preset.name)
            for obj in captions:
                self.assertEqual(obj["font"], preset.font)
                self.assertAlmostEqual(obj["fontSize"], preset.size_ratio, places=4)
                if preset.upper_case:
                    self.assertEqual(obj["text"], obj["text"].upper())
                else:
                    # Presentation only: the spoken words are kept verbatim.
                    self.assertIn(obj["text"], " ".join(c.text for c in data["captions"]))
            seen_positions.add(round(captions[0]["y"], 2))
            self.assertEqual(caption_overlap_problems(document), [])

    def test_face_tracks_expand_and_interpolate(self):
        tracks = track_faces([(0.0, [{"x": 0.4, "y": 0.1, "w": 0.2, "h": 0.25}]),
                              (1.0, [{"x": 0.45, "y": 0.12, "w": 0.2, "h": 0.25}]),
                              (3.0, [{"x": 0.5, "y": 0.1, "w": 0.2, "h": 0.25}])],
                             detector="test", interval=0.5)
        self.assertEqual(len(tracks.tracks), 1)
        box = tracks.tracks[0].at(0.5)
        self.assertIsNotNone(box)
        self.assertGreater(box["w"], 0.2)   # safety margin applied
        self.assertGreaterEqual(box["x"], 0.365 - 1e-3)   # interpolated between samples
        self.assertLessEqual(box["x"], 0.415 + 1e-3)
        raw = {"x": 0.4, "y": 0.1, "w": 0.2, "h": 0.25}
        self.assertEqual(expand_rect(raw)["w"], round(raw["w"] + 0.07, 4))

    def test_protected_face_forces_a_move_or_hide(self):
        face = expand_rect({"x": 0.40, "y": 0.20, "w": 0.2, "h": 0.3})
        placement = resolve_placement({"x": 0.42, "y": 0.22, "w": 0.16, "h": 0.2}, [face])
        self.assertTrue(placement.moved or placement.hidden)
        if placement.moved and not placement.hidden:
            self.assertFalse(covers_face(placement.rect, [face]))
        band = safe_band([face])
        self.assertIsNotNone(band)
        self.assertFalse(covers_face(band, [face]))

    def test_face_protection_moves_overlapping_graphics(self):
        data = analyse(ENGLISH, "en", 9.0)
        options = GenerationOptions(face_protection=True)
        palette = {"background": "#0b1020", "surface": "#16213e", "primary": "#4f8cff",
                   "accent": "#ffd166", "text": "#f5f7ff"}
        plan = deterministic_plan(data["windows"], 9.0, data["captions"], options,
                                  caption_preset("Minimal Clean"))
        plan[0].placement = {"x": 0.42, "y": 0.22, "w": 0.16, "h": 0.2}
        planned = [plan_to_planned_scene(e, plan_payload(plan), 1920, 1080, 30, palette)
                   for e in plan]
        from core.video_understanding import VideoUnderstanding

        understanding = VideoUnderstanding()
        understanding.face_tracks = track_faces(
            [(t, [{"x": 0.38, "y": 0.15, "w": 0.24, "h": 0.35}])
             for t in (0.0, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0)],
            detector="test", interval=1.0)
        document = assemble_motion_document(
            planned, {"duration": 9.0, "is_video": True, "language": "en"}, options,
            caption_preset("Minimal Clean"), data["captions"],
            understanding=understanding,
            source={"src": "assets/media/source.mp4", "kind": "video"})
        first = document["scenes"][0]["objects"]
        graphics = [o for o in first if not o.get("caption")]
        self.assertTrue(graphics)
        self.assertTrue(any(o.get("face_hidden") or o.get("face_offset") for o in graphics))

    def test_document_covers_the_duration_and_has_no_caption_overlap(self):
        data = analyse(ENGLISH, "en", 9.0)
        options = GenerationOptions()
        palette = {"background": "#000000", "surface": "#111111", "primary": "#4f8cff",
                   "accent": "#ffd166", "text": "#ffffff"}
        plan = deterministic_plan(data["windows"], 9.0, data["captions"], options,
                                  caption_preset("Minimal Clean"))
        planned = [plan_to_planned_scene(e, plan_payload(plan), 1920, 1080, 30, palette)
                   for e in plan]
        document = assemble_motion_document(planned, {"duration": 9.0, "is_video": False},
                                            options, caption_preset("Minimal Clean"),
                                            data["captions"])
        self.assertEqual(document_timing_problems(document, 9.0), [])
        self.assertEqual(validate_document(document), [])
        self.assertEqual(caption_overlap_problems(document), [])


# ---------------------------------------------------------------------------
# G. Provider configuration
# ---------------------------------------------------------------------------
class TestTaskProviders(unittest.TestCase):
    def test_four_stages_with_independent_configuration(self):
        providers = TaskProviders()
        self.assertEqual(tuple(providers.stages), STAGE_IDS)
        providers.set("speech", StageProvider(provider="Gemini", model="audio-model"))
        providers.set("planning", StageProvider(provider="OpenRouter", model="text-model"))
        self.assertEqual(providers.get("speech").model, "audio-model")
        self.assertEqual(providers.get("planning").provider, "OpenRouter")
        stored = TaskProviders.from_dict(json.loads(json.dumps(providers.to_dict())))
        self.assertEqual(stored.get("speech").model, "audio-model")

    def test_auto_stage_falls_back_to_ai_settings(self):
        providers = TaskProviders()
        resolved = providers.resolve("code", lambda: ("Gemini", "gemini-test", ""))
        self.assertEqual(resolved["provider"], "Gemini")
        self.assertEqual(resolved["model"], "gemini-test")

    def test_no_silent_substitution(self):
        providers = TaskProviders()
        providers.set("vision", StageProvider(provider="OpenRouter", model=""))
        with self.assertRaises(TaskProviderError):
            providers.resolve("vision", lambda: ("Gemini", "gemini-test", ""))

    def test_disabled_stage_is_reported_not_replaced(self):
        providers = TaskProviders()
        providers.set("speech", StageProvider(provider="Gemini", model="m", enabled=False))
        resolved = providers.resolve("speech", lambda: ("Gemini", "x", ""))
        self.assertFalse(resolved["enabled"])

    def test_capabilities_are_explicit(self):
        providers = TaskProviders()
        providers.set("speech", StageProvider(provider="OpenRouter", model="m"))
        self.assertFalse(providers.supports("speech", "audio"))
        providers.set("speech", StageProvider(provider="Gemini", model="m"))
        self.assertTrue(providers.supports("speech", "audio"))

    def test_settings_round_trip(self):
        from config.settings import AppSettings

        settings = AppSettings()
        providers = TaskProviders()
        providers.set("speech", StageProvider(provider="Gemini", model="m1"))
        settings.task_providers = providers.to_dict()
        restored = TaskProviders.from_dict(settings.task_providers)
        self.assertEqual(restored.get("speech").model, "m1")
        # Keys are never part of the stored configuration.
        self.assertNotIn("api_key", json.dumps(settings.task_providers).lower())


# ---------------------------------------------------------------------------
# H. Video understanding
# ---------------------------------------------------------------------------
class TestVideoUnderstanding(unittest.TestCase):
    def test_sampling_covers_long_media(self):
        # No windows yet → an even spread over the whole media, plus the cuts
        # (which are moved onto the nearest grid frame).
        first_times = sample_timestamps(600.0, scene_changes=[50.0, 450.0], max_frames=12,
                                        per_scene=5)
        self.assertLessEqual(len(first_times), 12)
        self.assertLess(first_times[0], 60.0)
        self.assertGreater(first_times[-1], 500.0)
        # The timeline stays complete: the grid frames keep every 200 s bucket.
        buckets = {int(t // 200) for t in first_times}
        self.assertEqual(buckets, {0, 1, 2})
        grid = sample_timestamps(600.0, per_scene=4, max_frames=10)
        self.assertEqual(len(grid), 4)
        for index, time in enumerate(grid):
            self.assertAlmostEqual(time, 600.0 * (index + 0.5) / 4, places=2)

    def test_duplicate_ids_between_windows_are_made_unique(self):
        from core.scene_objects import parse_scene_document

        scenes = [
            {"name": "A", "start": 0, "duration": 4,
             "objects": [{"id": "headline", "type": "text", "text": "one"},
                         {"id": "caption_1", "type": "text", "text": "c1"}]},
            {"name": "B", "start": 4, "duration": 4,
             "objects": [{"id": "headline", "type": "text", "text": "two"},
                         {"id": "caption_1", "type": "text", "text": "c2"}]},
        ]
        document, _scenes, problems = parse_scene_document({"scenes": scenes}, 320, 180, 8.0, 25)
        ids = [o["id"] for s in document["scenes"] for o in s["objects"]]
        self.assertEqual(validate_document(document), [])
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual((document["scenes"][1]["objects"][0]["id"],
                          document["scenes"][1]["objects"][1]["id"]), ("t4_headline", "t4_caption_1"))
        self.assertEqual(problems, [])

    def test_observations_are_validated(self):
        reply = json.dumps({"frames": [
            {"time": 0.5, "subject": "person", "background": "office", "movement": "static",
             "faces": [{"x": 0.4, "y": 0.1, "w": 0.2, "h": 0.3}], "safe_areas": ["top-right"]},
            {"time": 2.0, "subject": "made-up-subject", "faces": [{"x": -1}]},
        ]})
        observations = parse_observations(reply, [0.5, 2.0])
        self.assertEqual(len(observations), 2)
        self.assertEqual(observations[0].faces[0]["w"], 0.2)
        self.assertEqual(observations[1].subject, "none")   # unknown value dropped
        self.assertEqual(observations[1].faces, [])

    def test_empty_reply_is_tolerated(self):
        self.assertEqual(parse_observations("", [0.0]), [])
        self.assertEqual(parse_observations("no json here", [0.0]), [])

    @unittest.skipUnless(HAS_FFMPEG, "FFmpeg required")
    def test_real_video_analysis_extracts_frames_and_faces(self):
        tmp = Path(tempfile.mkdtemp(prefix="mf_vis_"))
        try:
            video = make_media(tmp, "scene.mp4", 4.0)
            understanding = analyze_video(video, FF, 4.0, tmp / "work", vision_generate=None)
            self.assertTrue(understanding.frames or not HAS_FFMPEG)
            self.assertEqual(understanding.detector,
                             "opencv" if opencv_available() else "unavailable (OpenCV not installed)")
            skipped = analyze_video(video, FF, 4.0, tmp / "work2", vision_generate=None,
                                    detect_faces_locally=False)
            self.assertEqual(skipped.detector, "disabled")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_provider_faces_become_tracks(self):
        reply = json.dumps({"frames": [
            {"time": 0.0, "faces": [{"x": 0.3, "y": 0.1, "w": 0.2, "h": 0.3}]},
            {"time": 2.0, "faces": [{"x": 0.32, "y": 0.1, "w": 0.2, "h": 0.3}]},
        ]})
        observations = parse_observations(reply, [0.0, 2.0])
        from core.video_understanding import VideoUnderstanding

        understanding = VideoUnderstanding(observations=observations)
        regions = face_regions_from_observations(understanding)
        tracks = track_faces(regions, detector="vision")
        self.assertEqual(len(tracks.tracks), 1)
        self.assertIsNotNone(tracks.tracks[0].at(1.0))

    def test_local_face_detection_reports_availability(self):
        result = detect_faces(str(ROOT / "requirements.txt"))
        self.assertEqual(result, [])   # unreadable image → no faces, never an exception
        self.assertIsInstance(opencv_available(), bool)


# ---------------------------------------------------------------------------
# I. Pipeline worker + project save/reopen (stubbed providers)
# ---------------------------------------------------------------------------
class TestVoiceoverWorkerPipeline(unittest.TestCase):
    def setUp(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        self.tmp = Path(tempfile.mkdtemp(prefix="mf_vo2m_pipe_"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _worker(self, **kwargs):
        from workers.voiceover_motion_worker import VoiceoverMotionWorker

        providers = TaskProviders()
        options = kwargs.pop("options", GenerationOptions())
        video = kwargs.pop("video", "")
        voiceover = kwargs.pop("voiceover", "")
        text = kwargs.pop("text", ENGLISH)
        language = kwargs.pop("language", "en")
        duration = kwargs.pop("duration", 8.0)

        def transcribe_fn(_audio, _duration):
            return transcript(language, text, duration)

        def plan_fn(_system, _user):
            windows = plan_windows(segments(text, duration), duration, [], [], [])
            return plan_reply(windows, options)

        return VoiceoverMotionWorker(
            None, providers, video, voiceover, options, self.tmp,
            project_name="Voiceover Test", ffmpeg=FF, width=320, height=180, fps=25,
            caption_design="Bold Creator",
            transcribe_fn=transcribe_fn, plan_fn=plan_fn,
            generate_fn=lambda _system, _user: "",
            run_generation=True, join_sequences=True)

    @unittest.skipUnless(HAS_FFMPEG, "FFmpeg required")
    def test_full_pipeline_writes_a_reopenable_project(self):
        video = make_media(self.tmp, "input.mp4", 8.0)
        before = video.read_bytes()
        worker = self._worker(video=str(video))
        results, errors = [], []
        worker.result.connect(results.append)
        worker.error.connect(lambda *args: errors.append(args))
        failures: list = []
        original = worker._generate_with_existing_pipeline

        def wrapped(work, document, media_meta):
            try:
                original(work, document, media_meta)
            except Exception as exc:  # noqa: BLE001 - reported for diagnosis
                failures.append(str(exc))
                raise

        worker._generate_with_existing_pipeline = wrapped
        worker.run()   # synchronous: the thread body is exercised directly
        self.assertEqual(errors, [], failures)
        self.assertTrue(results)
        payload = results[0]
        folder = Path(payload["folder"])
        self.assertTrue(folder.is_dir())
        self.assertEqual(worker.media_hashes.get("video"),
                         __import__("hashlib").sha256(before).hexdigest())
        self.assertEqual(video.read_bytes(), before, "the original upload must be untouched")

        document = load_document(folder / "scene_objects.json")
        self.assertIsInstance(document, dict)
        self.assertEqual(validate_document(document), [])
        # Captions generated on the un-animated scene list still end up unique.
        ids = [o["id"] for s in document["scenes"] for o in s["objects"]]
        self.assertEqual(len(ids), len(set(ids)))
        timing = payload["timing"]
        self.assertTrue(timing["complete"], timing)
        with open(folder / "motionforge.json", encoding="utf-8") as handle:
            config = json.load(handle)
        self.assertTrue((folder / config["entry"]).is_file())
        media = config.get("media") or {}
        self.assertTrue(media.get("narration_audio"))
        self.assertTrue((folder / media["narration_audio"]).is_file())
        self.assertTrue(media.get("source_video"))
        # Captions are real turns of the transcript.
        captions = [o for s in document["scenes"] for o in s["objects"] if o.get("caption")]
        self.assertTrue(captions)

    @unittest.skipUnless(HAS_FFMPEG, "FFmpeg required")
    def test_transcription_failure_is_reported_with_a_hint(self):
        video = make_media(self.tmp, "input.mp4", 4.0)
        from workers.voiceover_motion_worker import VoiceoverMotionWorker

        worker = VoiceoverMotionWorker(
            None, TaskProviders(), str(video), "", GenerationOptions(), self.tmp,
            ffmpeg=FF, width=320, height=180, fps=25,
            transcribe_fn=lambda *_a: (_ for _ in ()).throw(RuntimeError("provider down")))
        errors = []
        worker.error.connect(lambda *args: errors.append(args))
        worker.run()
        self.assertTrue(errors)
        self.assertEqual(errors[0][0], "transcribing")
        self.assertIn("provider down", errors[0][1])

    @unittest.skipUnless(HAS_FFMPEG, "FFmpeg required")
    def test_empty_transcript_is_an_error(self):
        video = make_media(self.tmp, "input.mp4", 4.0)
        from workers.voiceover_motion_worker import VoiceoverMotionWorker

        worker = VoiceoverMotionWorker(
            None, TaskProviders(), str(video), "", GenerationOptions(), self.tmp,
            ffmpeg=FF, width=320, height=180, fps=25,
            transcribe_fn=lambda *_a: {"transcript": "", "segments": [], "language": "en"})
        errors = []
        worker.error.connect(lambda *args: errors.append(args))
        worker.run()
        self.assertTrue(errors)
        self.assertIn("empty transcript", errors[0][1].lower())

    def test_review_code_reply_accepts_a_matching_project(self):
        from workers.voiceover_motion_worker import review_code_reply

        document = {"canvas": {"width": 320, "height": 180}, "duration": 5.0, "fps": 25}
        html = json.dumps({"files": {"index.html": "<html><body>ok</body></html>"},
                           "summary": "x", "duration": 5, "width": 320, "height": 180, "fps": 25})
        review = review_code_reply(html, document)
        self.assertTrue(review["applied"])
        wrong = json.dumps({"files": {"index.html": "<html></html>"}, "duration": 90,
                            "width": 320, "height": 180, "fps": 25})
        self.assertFalse(review_code_reply(wrong, document)["applied"])
        self.assertFalse(review_code_reply("", document)["applied"])

    def test_segments_expose_the_required_transcript_fields(self):
        from core.media_analysis import normalized_segments
        from core.ai.local_whisper_provider import parse_whisper_result

        parsed = parse_whisper_result({
            "language": "hi", "text": "x",
            "segments": [{"start": 0.0, "end": 3.4, "text": "Today I will explain AI."},
                         {"start": 3.4, "end": 7.8, "text": "AI automates tasks."}],
        }, 8.0)
        rows = normalized_segments(dict(parsed, duration=8.0))
        self.assertEqual([row["segment_id"] for row in rows], [1, 2])
        self.assertEqual(rows[0]["original_text"], "Today I will explain AI.")
        self.assertEqual(rows[0]["detected_language"], "hi")
        self.assertAlmostEqual(rows[1]["start"], 3.4, places=3)
        self.assertAlmostEqual(rows[1]["end"], 7.8, places=3)

    @unittest.skipUnless(HAS_FFMPEG, "FFmpeg required")
    def test_two_stage_prompt_execution_and_workspace_layout(self):
        video = make_media(self.tmp, "hindi_clip.mp4", 6.0)
        from workers.voiceover_motion_worker import VoiceoverMotionWorker

        providers = TaskProviders()
        options = GenerationOptions()
        hindi_text = "आज हम एआई के बारे में सीखेंगे। यह बहुत उपयोगी है।"

        def transcribe_fn(_audio, _duration):
            return transcript("hi", hindi_text, 6.0)

        def plan_fn(_system, _user):
            windows = plan_windows(segments(hindi_text, 6.0), 6.0, [], [], [])
            return plan_reply(windows, options)

        seen_prompts = []

        def generate_fn(_system, user_prompt):
            seen_prompts.append(user_prompt)
            return json.dumps({
                "summary": "Animated Hindi explainer",
                "duration": 6.0,
                "width": 320,
                "height": 180,
                "fps": 25,
                "files": {
                    "index.html": (
                        "<!DOCTYPE html><html><head><link rel=\"stylesheet\" href=\"style.css\"></head>"
                        "<body><div id=\"stage\"></div><script src=\"app.js\"></script></body></html>"
                    ),
                    "style.css": "#stage { width: 320px; height: 180px; background: #101420; }",
                    "app.js": "window.MotionForge = { duration: 6, fps: 25, renderFrame(t) { return t; } };",
                },
            })

        worker = VoiceoverMotionWorker(
            None, providers, str(video), "", options, self.tmp,
            project_name="Hindi One Click", ffmpeg=FF, width=320, height=180, fps=25,
            transcribe_fn=transcribe_fn, plan_fn=plan_fn, generate_fn=generate_fn,
            run_generation=True, join_sequences=True,
        )
        results, errors = [], []
        worker.result.connect(results.append)
        worker.error.connect(lambda *args: errors.append(args))
        worker.run()
        self.assertEqual(errors, [])
        self.assertTrue(results)
        self.assertEqual(len(seen_prompts), 1)
        self.assertIn("आज हम एआई", seen_prompts[0])
        payload = results[0]
        gen_dir = Path(payload["generation_dir"])
        self.assertTrue(gen_dir.is_dir())
        for rel in (
            "transcript.json",
            "video_analysis.json",
            "scene_plan.json",
            "generation_prompt.md",
            "generation_metadata.json",
            "logs/generation.log",
            "animation/index.html",
            "animation/style.css",
            "animation/app.js",
        ):
            self.assertTrue((gen_dir / rel).is_file(), f"Missing workspace artifact {rel}")
        self.assertTrue((gen_dir / "output").is_dir())
        tjson = json.loads((gen_dir / "transcript.json").read_text(encoding="utf-8"))
        self.assertEqual(tjson["language"], "hi")
        self.assertEqual(tjson["segments"][0]["id"], 1)
        self.assertEqual(tjson["segments"][0]["language"], "hi")
        self.assertIn("आज हम एआई", tjson["segments"][0]["text"])

    @unittest.skipUnless(HAS_FFMPEG, "FFmpeg required")
    def test_separate_voiceover_preserves_original_video_background(self):
        video = make_media(self.tmp, "bg_video.mp4", 6.0)
        voiceover = make_media(self.tmp, "narration_only.wav", 6.0)
        worker = self._worker(video=str(video), voiceover=str(voiceover))
        results, errors = [], []
        worker.result.connect(results.append)
        worker.error.connect(lambda *args: errors.append(args))
        worker.run()
        self.assertEqual(errors, [])
        folder = Path(results[0]["folder"])
        self.assertTrue((folder / "assets" / "media" / "source.mp4").is_file())
        self.assertTrue((folder / "assets" / "media" / "narration.m4a").is_file())
        doc = load_document(folder / "scene_objects.json")
        self.assertEqual((doc.get("source") or {}).get("src"), "assets/media/source.mp4")

    def test_bounded_ai_repair_recovers_from_invalid_js(self):
        from workers.voiceover_motion_worker import VoiceoverMotionWorker
        from core.ai.task_providers import StageProvider

        providers = TaskProviders()
        providers.set("code", StageProvider(provider="Gemini", model="gemini-2.5-flash"))

        prompts = []

        class _FakeManager:
            settings = None
            custom = None

            def has_api_key(self, _p):
                return True

            def resolve_api_key(self, _p):
                return "test-key"

            def generate(self, _p, _m, _sys, user, **_kw):
                prompts.append(user)
                if len(prompts) == 1:
                    return json.dumps({
                        "summary": "Broken JS",
                        "duration": 5.0,
                        "width": 320,
                        "height": 180,
                        "fps": 25,
                        "files": {
                            "index.html": "<!DOCTYPE html><html><body><script src=\"app.js\"></script></body></html>",
                            "app.js": "function broken( {",
                        },
                    })
                return json.dumps({
                    "summary": "Repaired JS",
                    "duration": 5.0,
                    "width": 320,
                    "height": 180,
                    "fps": 25,
                    "files": {
                        "index.html": "<!DOCTYPE html><html><head><link rel=\"stylesheet\" href=\"style.css\"></head><body><script src=\"app.js\"></script></body></html>",
                        "style.css": "body { margin: 0; }",
                        "app.js": "window.MotionForge = { duration: 5, renderFrame(t) { return t; } };",
                    },
                })

        worker = VoiceoverMotionWorker(
            _FakeManager(), providers, "", "", GenerationOptions(), self.tmp,
            ffmpeg=FF, width=320, height=180, fps=25,
        )
        worker.media = {"duration": 5.0, "is_video": False, "has_audio": True}
        worker.prompt = "Animate key concepts"
        worker._resolve = lambda stage: {"provider": "Gemini", "model": "gemini-2.5-flash", "base_url": "", "options": {}}
        worker._key = lambda _cfg: "test-key"
        doc = {"duration": 5.0, "fps": 25, "canvas": {"width": 320, "height": 180}}
        worker._generate_code(doc)
        self.assertEqual(len(prompts), 2)
        self.assertIn("REPAIR REQUIRED", prompts[1])
        self.assertIsNotNone(worker.generated_code_project)
        self.assertIn("app.js", worker.generated_code_project.files)


# ---------------------------------------------------------------------------
# J. UI: the dedicated panel and the prompt-based panel stay separate
# ---------------------------------------------------------------------------
class TestVoiceoverPanelUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def test_panel_has_the_required_workspace(self):
        from ui.voiceover_motion_panel import VoiceoverMotionPanel

        panel = VoiceoverMotionPanel()
        self.assertTrue(hasattr(panel, "video_slot") and hasattr(panel, "audio_slot"))
        self.assertEqual(panel.options_box._checks.__len__(), 7)
        self.assertEqual(panel.caption_combo.count(), len(CAPTION_PRESET_NAMES))
        self.assertGreater(panel.motion_style_combo.count(), 0)
        self.assertFalse(hasattr(panel, "analyze_button"))
        self.assertFalse(hasattr(panel, "providers_button"))
        self.assertFalse(hasattr(panel, "speech_provider_label"))
        self.assertTrue(hasattr(panel, "generate_button"))
        self.assertTrue(hasattr(panel, "plan_table"))
        self.assertTrue(hasattr(panel, "prompt_box"))
        self.assertTrue(hasattr(panel, "stepper"))

    def test_generate_enabled_immediately_on_video_upload(self):
        from ui.voiceover_motion_panel import VoiceoverMotionPanel

        panel = VoiceoverMotionPanel()
        self.assertFalse(panel.generate_button.isEnabled())
        emitted = []
        panel.generate_requested.connect(lambda n, p: emitted.append((n, p)))
        panel.set_media(video="C:/media/sample.mp4")
        self.assertTrue(panel.generate_button.isEnabled())
        panel.generate_button.click()
        self.assertEqual(len(emitted), 1)
        self.assertTrue(hasattr(panel, "preview_button"))
        self.assertTrue(hasattr(panel, "render_video_button"))
        self.assertEqual(
            panel.options_box._checks["original_video_background"].text(),
            "Show Original Video as Background",
        )
        self.assertEqual(
            panel.options_box._checks["generate_motion_graphics"].text(),
            "Enable Motion Graphics",
        )
        self.assertEqual(
            panel.options_box._checks["generate_captions"].text(),
            "Enable Hinglish Captions",
        )

    def test_generate_requires_media_dependencies_and_options(self):
        from ui.voiceover_motion_panel import VoiceoverMotionPanel

        panel = VoiceoverMotionPanel()
        panel.set_generation_ready(True)
        panel.set_media(video="C:/media/clip.mp4")
        self.assertTrue(panel.generate_button.isEnabled())
        panel.set_generation_ready(False, "Global AI provider not configured")
        self.assertFalse(panel.generate_button.isEnabled())
        panel.set_generation_ready(True)
        panel.set_options(GenerationOptions(generate_captions=False,
                                            generate_motion_graphics=False))
        self.assertFalse(panel.generate_button.isEnabled())
        panel.set_options(GenerationOptions())
        panel.set_media(video="")
        self.assertFalse(panel.generate_button.isEnabled())

    def test_prompt_based_panel_keeps_only_the_prompt_workflow(self):
        from ui.ai_assistant_panel import AIAssistantPanel

        panel = AIAssistantPanel()
        self.assertTrue(hasattr(panel, "prompt"))
        self.assertFalse(hasattr(panel, "media_button"))
        self.assertFalse(hasattr(panel, "generate_captions"))

    def test_workspace_layout_has_the_voiceover_dock(self):
        from ui.workspace_layout import DEFAULT_AREAS

        self.assertIn("voiceover", DEFAULT_AREAS)

    def test_aimanager_retains_settings_and_task_providers_fallback(self):
        from types import SimpleNamespace
        from core.ai_manager import AIManager

        cfg = SimpleNamespace(ai_provider="Gemini", ai_model="gemini-2.5-flash",
                              ai_base_url="", custom_providers=[], use_custom_provider=False)
        mgr = AIManager(cfg)
        self.assertIs(mgr.settings, cfg)

        tp = TaskProviders(fallback_provider="Gemini", fallback_model="gemini-2.5-flash")
        resolved = tp.resolve("planning", lambda: ("", "", ""))
        self.assertEqual(resolved["provider"], "Gemini")
        self.assertEqual(resolved["model"], "gemini-2.5-flash")

    def test_captions_from_segments_keeps_hinglish_over_devanagari_words(self):
        from core.voiceover_motion import captions_from_segments

        segs = [{"start": 0.0, "end": 3.0, "text": "Bhai AI tool dekho", "language": "hi-Latn"}]
        raw_words = [
            {"text": "भाई", "start": 0.0, "end": 0.5},
            {"text": "तूल", "start": 0.5, "end": 1.0},
            {"text": "देखो", "start": 1.0, "end": 1.5},
        ]
        caps = captions_from_segments(segs, 3.0, "hi", words=raw_words)
        self.assertEqual(len(caps), 1)
        self.assertEqual(caps[0].text, "Bhai AI tool dekho")

    def test_vo2m_dimensions_preserves_portrait_video_aspect(self):
        from types import SimpleNamespace
        from ui.main_window import MainWindow

        settings = SimpleNamespace(motion_rules_enabled=True, active_style_preset="builtin_premium_gold",
                                   style_presets=[], style_presets_deleted=[])
        fake_win = SimpleNamespace(settings=settings)
        info = {"width": 720, "height": 1280, "fps": 60.063}
        self.assertEqual(MainWindow._vo2m_dimensions(fake_win, info, True), (720, 1280, 60))
        self.assertEqual(MainWindow._vo2m_dimensions(fake_win, info, False)[:2], (1920, 1080))


if __name__ == "__main__":
    unittest.main(verbosity=2)
