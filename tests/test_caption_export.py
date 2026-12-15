"""Tests for core/caption_export.py."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.caption_export import (  # noqa: E402
    FORMATS,
    FORMAT_SRT,
    FORMAT_TXT,
    FORMAT_VTT,
    caption_export_available,
    caption_rows,
    caption_rows_from_document,
    default_subtitle_name,
    export_summary,
    parse_srt,
    to_srt,
    to_text,
    to_vtt,
    write_all,
    write_subtitles,
)


class TestCaptionExport(unittest.TestCase):
    def test_caption_rows_dict_and_objects(self):
        items = [
            {"text": "Hello world", "start": 1.0, "end": 2.5},
            SimpleNamespace(text="Second cue", start=2.5, end=4.0),
            {"text": "", "start": 4.0, "end": 5.0},  # should be ignored
        ]
        rows = caption_rows(items)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["text"], "Hello world")
        self.assertEqual(rows[0]["start"], 1.0)
        self.assertEqual(rows[0]["end"], 2.5)
        self.assertEqual(rows[1]["text"], "Second cue")
        self.assertEqual(rows[1]["start"], 2.5)
        self.assertEqual(rows[1]["end"], 4.0)

    def test_caption_rows_overlap_adjustment(self):
        items = [
            {"text": "First", "start": 1.0, "end": 3.0},
            {"text": "Second", "start": 2.0, "end": 4.0},
        ]
        rows = caption_rows(items)
        self.assertEqual(rows[0]["start"], 1.0)
        self.assertEqual(rows[0]["end"], 3.0)
        self.assertEqual(rows[1]["start"], 3.0)
        self.assertEqual(rows[1]["end"], 4.0)

    def test_caption_rows_from_document(self):
        doc = {
            "scenes": [
                {
                    "start": 5.0,
                    "objects": [
                        {"caption": True, "text": "Scene 1 caption", "start": 0.5, "end": 2.0},
                        {"caption": False, "text": "Ignored text", "start": 1.0, "end": 2.0},
                    ],
                },
                {
                    "start": 10.0,
                    "objects": [
                        {"caption": True, "text": "Scene 2 caption", "start": 0.0, "end": 1.5},
                    ],
                },
            ]
        }
        rows = caption_rows_from_document(doc)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["text"], "Scene 1 caption")
        self.assertEqual(rows[0]["start"], 5.5)
        self.assertEqual(rows[0]["end"], 7.0)
        self.assertEqual(rows[1]["text"], "Scene 2 caption")
        self.assertEqual(rows[1]["start"], 10.0)
        self.assertEqual(rows[1]["end"], 11.5)
        self.assertTrue(caption_export_available(doc))
        self.assertFalse(caption_export_available({}))

    def test_to_srt_and_parse_srt(self):
        captions = [
            {"text": "Line 1", "start": 0.0, "end": 1.5},
            {"text": "Line 2", "start": 1.5, "end": 3.0},
        ]
        srt_text = to_srt(captions)
        self.assertIn("1\n00:00:00,000 --> 00:00:01,500\nLine 1", srt_text)
        self.assertIn("2\n00:00:01,500 --> 00:00:03,000\nLine 2", srt_text)

        parsed = parse_srt(srt_text)
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0]["text"], "Line 1")
        self.assertEqual(parsed[0]["start"], 0.0)
        self.assertEqual(parsed[0]["end"], 1.5)
        self.assertEqual(parsed[1]["text"], "Line 2")
        self.assertEqual(parsed[1]["start"], 1.5)
        self.assertEqual(parsed[1]["end"], 3.0)

    def test_to_vtt(self):
        captions = [
            {"text": "Line 1", "start": 0.0, "end": 1.5},
        ]
        vtt_text = to_vtt(captions)
        self.assertTrue(vtt_text.startswith("WEBVTT\n"))
        self.assertIn("00:00:00.000 --> 00:00:01.500", vtt_text)
        self.assertIn("Line 1", vtt_text)

    def test_to_text(self):
        captions = [
            {"text": "First line", "start": 0.0, "end": 1.0},
            {"text": "Second line", "start": 1.0, "end": 2.0},
        ]
        text = to_text(captions)
        self.assertEqual(text, "First line\nSecond line")

    def test_write_subtitles_and_write_all(self):
        captions = [
            {"text": "Test cue", "start": 0.5, "end": 2.0},
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            out_srt = Path(tmpdir) / "test"
            written_srt = write_subtitles(captions, out_srt, FORMAT_SRT)
            self.assertEqual(written_srt.suffix, ".srt")
            self.assertTrue(written_srt.exists())
            self.assertIn("Test cue", written_srt.read_text(encoding="utf-8"))

            out_vtt = Path(tmpdir) / "test"
            written_vtt = write_subtitles(captions, out_vtt, FORMAT_VTT)
            self.assertEqual(written_vtt.suffix, ".vtt")
            self.assertTrue(written_vtt.exists())
            self.assertIn("WEBVTT", written_vtt.read_text(encoding="utf-8"))

            with self.assertRaises(ValueError):
                write_subtitles(captions, out_srt, "unknown")

            both = write_all(captions, tmpdir, "bundle")
            self.assertEqual(len(both), 2)
            self.assertTrue(both[0].exists())
            self.assertTrue(both[1].exists())

    def test_default_subtitle_name(self):
        self.assertEqual(default_subtitle_name("My Project!"), "My Project.srt")
        self.assertEqual(default_subtitle_name("", FORMAT_VTT), "captions.vtt")

    def test_export_summary(self):
        self.assertEqual(export_summary([]), "No caption lines to export.")
        rows = [{"text": "a", "start": 1.0, "end": 3.5}]
        self.assertIn("1 caption line(s) over 2.5s", export_summary(rows))

    def test_txt_format_and_hindi_hinglish_unicode_utf8(self):
        self.assertIn(FORMAT_TXT, FORMATS)
        captions = [
            {"text": "आज हम MotionForge सीखेंगे ✨", "start": 0.25, "end": 2.75},
            {"text": "Aaj hum Hinglish captions export करेंगे", "start": 3.0, "end": 5.5},
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            for fmt in (FORMAT_SRT, FORMAT_VTT, FORMAT_TXT):
                out = write_subtitles(captions, Path(tmpdir) / "hindi_captions", fmt)
                self.assertEqual(out.suffix, f".{fmt}")
                content = out.read_text(encoding="utf-8")
                self.assertIn("आज हम MotionForge सीखेंगे ✨", content)
                self.assertIn("Aaj hum Hinglish captions export करेंगे", content)
            txt_content = (Path(tmpdir) / "hindi_captions.txt").read_text(encoding="utf-8")
            self.assertEqual(
                txt_content,
                "आज हम MotionForge सीखेंगे ✨\nAaj hum Hinglish captions export करेंगे\n",
            )

    def test_nested_group_scene_offsets(self):
        doc = {
            "scenes": [
                {
                    "start": 12.5,
                    "objects": [
                        {
                            "id": "grp_1",
                            "type": "group",
                            "children": [
                                {"id": "cap_nested", "caption": True,
                                 "text": "समूह कैप्शन", "start": 1.25, "end": 3.5}
                            ],
                        }
                    ],
                }
            ]
        }
        rows = caption_rows_from_document(doc)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["text"], "समूह कैप्शन")
        self.assertAlmostEqual(rows[0]["start"], 13.75, places=3)
        self.assertAlmostEqual(rows[0]["end"], 16.0, places=3)


class TestCaptionExportUIIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def test_voiceover_panel_and_transcript_editor_export_edited_hindi_captions(self):
        from ui.voiceover_motion_panel import VoiceoverMotionPanel

        panel = VoiceoverMotionPanel()
        self.assertFalse(panel.export_captions_button.isEnabled())
        self.assertFalse(panel.transcript.export_txt_button.isEnabled())

        panel.set_transcription(
            {
                "language": "hi",
                "language_name": "Hindi",
                "transcript": "Original unedited text",
                "segments": [{"start": 0.0, "end": 2.0, "text": "Original unedited text"}],
            },
            [{"text": "Original unedited text", "start": 0.0, "end": 2.0}],
        )
        self.assertTrue(panel.export_captions_button.isEnabled())
        self.assertTrue(panel.transcript.export_srt_button.isEnabled())
        self.assertTrue(panel.transcript.export_vtt_button.isEnabled())
        self.assertTrue(panel.transcript.export_txt_button.isEnabled())

        # Edit timing and text directly in the editor without altering text/timing on export.
        long_hindi = (
            "आज हम एक बहुत ही महत्वपूर्ण और विस्तृत मोशन ग्राफिक्स कैप्शन उदाहरण देख रहे हैं"
        )
        panel.transcript.segments.setPlainText(
            f"0.35-2.85 | {long_hindi}\n3.10-5.40 | Second edited Hinglish line"
        )
        self.assertTrue(panel.transcript.is_dirty())
        rows = panel.transcript.export_rows()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["text"], long_hindi)
        self.assertEqual(rows[0]["start"], 0.35)
        self.assertEqual(rows[0]["end"], 2.85)
        self.assertEqual(rows[1]["text"], "Second edited Hinglish line")
        self.assertEqual(rows[1]["start"], 3.10)
        self.assertEqual(rows[1]["end"], 5.40)

        emitted = []
        panel.export_captions_requested.connect(emitted.append)
        panel.transcript.export_srt_button.click()
        panel.transcript.export_vtt_button.click()
        panel.transcript.export_txt_button.click()
        for act in panel.export_captions_button.menu().actions():
            act.trigger()
        self.assertEqual(emitted, ["srt", "vtt", "txt", "srt", "vtt", "txt"])

    def test_plan_table_edited_caption_and_control_panel_scene_offsets(self):
        from ui.control_panel import ControlPanel
        from ui.voiceover_widgets import PlanTable

        table = PlanTable()
        table.set_plan([
            {
                "id": "scene_1",
                "name": "Scene 1",
                "start": 0.0,
                "end": 3.0,
                "narration": "Raw",
                "caption": {"text": "Initial caption", "start": 0.2, "end": 2.4},
            }
        ])
        table.table.item(0, 7).setText("Edited Plan Caption · हिंदी")
        self.assertTrue(table.captions_edited())
        self.assertEqual(
            table.caption_rows(),
            [{"text": "Edited Plan Caption · हिंदी", "start": 0.2, "end": 2.4}],
        )

        cp = ControlPanel()
        self.assertFalse(cp.export_captions_btn.isEnabled())
        cp.set_scene_objects(
            [
                {"id": "caption_1", "type": "text", "name": "Caption 1", "caption": True,
                 "text": "Scene 1 original", "start": 0.5, "end": 2.0, "scene": 0},
                {"id": "caption_2", "type": "text", "name": "Caption 2", "caption": True,
                 "text": "दूसरा दृश्य", "start": 0.25, "end": 1.75, "scene": 1},
            ],
            scenes=[
                {"id": "scene_1", "name": "Scene 1", "start": 0.0, "duration": 4.0},
                {"id": "scene_2", "name": "Scene 2", "start": 4.0, "duration": 4.0},
            ],
        )
        self.assertTrue(cp.export_captions_btn.isEnabled())
        cp.select_object("caption_1")
        cp.obj_text_edit.setPlainText("Scene 1 edited live")
        rows = caption_rows_from_document(cp.caption_document())
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["text"], "Scene 1 edited live")
        self.assertAlmostEqual(rows[0]["start"], 0.5, places=3)
        self.assertAlmostEqual(rows[0]["end"], 2.0, places=3)
        self.assertEqual(rows[1]["text"], "दूसरा दृश्य")
        self.assertAlmostEqual(rows[1]["start"], 4.25, places=3)
        self.assertAlmostEqual(rows[1]["end"], 5.75, places=3)

    def test_main_window_caption_export_preserves_project_and_reports_status(self):
        from config.settings import AppSettings
        from ui.control_panel import ControlPanel
        from ui.voiceover_motion_panel import VoiceoverMotionPanel

        # Exercise MainWindow export methods with a lightweight MainWindow-like harness
        # to verify directory/filename selection, edited export, untouched project files,
        # and clear success/failure reporting without launching WebEngine.
        from ui.main_window import MainWindow

        with tempfile.TemporaryDirectory() as tmpdir:
            proj_dir = Path(tmpdir) / "proj"
            proj_dir.mkdir()
            scene_doc_path = proj_dir / "scene_objects.json"
            doc_payload = {
                "version": 1,
                "kind": "editable_scene_objects",
                "duration": 8.0,
                "fps": 30,
                "scenes": [
                    {"id": "s1", "start": 0.0, "duration": 4.0, "objects": [
                        {"id": "caption_1", "type": "text", "caption": True,
                         "text": "पहला वाक्य", "start": 0.4, "end": 2.2}
                    ]},
                    {"id": "s2", "start": 4.0, "duration": 4.0, "objects": [
                        {"id": "caption_2", "type": "text", "caption": True,
                         "text": "Second scene cue", "start": 0.5, "end": 2.5}
                    ]},
                ],
            }
            scene_bytes = json.dumps(doc_payload, ensure_ascii=False).encode("utf-8")
            scene_doc_path.write_bytes(scene_bytes)
            fake_video = proj_dir / "source.mp4"
            fake_video.write_bytes(b"ORIGINAL_VIDEO_BYTES")

            export_dir = Path(tmpdir) / "chosen_exports"
            export_dir.mkdir()

            win = mock.MagicMock(spec=MainWindow)
            win.settings = AppSettings()
            win.project = SimpleNamespace(
                name="Hindi Demo", root=proj_dir, scene_doc_path=scene_doc_path
            )
            win.voiceover_panel = VoiceoverMotionPanel()
            win.control_panel = ControlPanel()
            win.status_label = mock.MagicMock()
            win._vo2m_state = {
                "transcription": {
                    "language": "hi",
                    "segments": [{"start": 0.0, "end": 2.0, "text": "Original Whisper"}],
                },
                "captions": [{"start": 0.0, "end": 2.0, "text": "Original Whisper"}],
            }
            win.voiceover_panel.set_transcription(
                win._vo2m_state["transcription"], win._vo2m_state["captions"]
            )
            # User edits both timing and text in TranscriptEditor.
            win.voiceover_panel.transcript.segments.setPlainText(
                "0.40-2.20 | संपादित हिंदी कैप्शन"
            )

            win._resolve_caption_rows = lambda source="voiceover": MainWindow._resolve_caption_rows(
                win, source=source
            )
            win._vo2m_export_captions = (
                lambda fmt, source="voiceover", target_path="": MainWindow._vo2m_export_captions(
                    win, fmt, source=source, target_path=target_path
                )
            )

            # 1. Export edited Voiceover transcript as SRT via file dialog choice.
            target_srt = str(export_dir / "custom_name.srt")
            with mock.patch("ui.main_window.QFileDialog.getSaveFileName",
                            return_value=(target_srt, "SubRip (*.srt)")):
                written_srt = MainWindow._vo2m_export_captions(win, "srt", source="voiceover")
            self.assertEqual(written_srt, Path(target_srt))
            srt_text = Path(target_srt).read_text(encoding="utf-8")
            self.assertIn("00:00:00,400 --> 00:00:02,200", srt_text)
            self.assertIn("संपादित हिंदी कैप्शन", srt_text)
            self.assertNotIn("Original Whisper", srt_text)
            self.assertEqual(win.settings.caption_export_dir, str(export_dir))
            self.assertIn("Exported SRT captions", win.voiceover_panel.transcript.export_status.text())

            # 2. Export scene-based project captions as VTT and TXT with parent scene offsets.
            target_vtt = str(export_dir / "scene_subs.vtt")
            written_vtt = MainWindow._vo2m_export_captions(
                win, "vtt", source="project", target_path=target_vtt
            )
            vtt_text = written_vtt.read_text(encoding="utf-8")
            self.assertIn("00:00:00.400 --> 00:00:02.200", vtt_text)
            self.assertIn("00:00:04.500 --> 00:00:06.500", vtt_text)
            self.assertIn("पहला वाक्य", vtt_text)

            target_txt = str(export_dir / "scene_subs.txt")
            written_txt = MainWindow._vo2m_export_captions(
                win, "txt", source="project", target_path=target_txt
            )
            self.assertEqual(
                written_txt.read_text(encoding="utf-8"),
                "पहला वाक्य\nSecond scene cue\n",
            )

            # Original video and scene_objects.json are never modified.
            self.assertEqual(fake_video.read_bytes(), b"ORIGINAL_VIDEO_BYTES")
            self.assertEqual(scene_doc_path.read_bytes(), scene_bytes)

            # 3. Failure reporting surfaces error clearly without crashing.
            with mock.patch("core.caption_export.write_subtitles",
                            side_effect=OSError("Permission denied")), \
                 mock.patch("ui.main_window.QMessageBox.critical") as mock_crit:
                failed = MainWindow._vo2m_export_captions(
                    win, "srt", source="voiceover", target_path=target_srt
                )
            self.assertIsNone(failed)
            mock_crit.assert_called_once()
            self.assertIn("Permission denied", win.voiceover_panel.transcript.export_status.text())


if __name__ == "__main__":
    unittest.main()
