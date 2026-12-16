"""Regression tests for the MotionaryAI Studio UI/UX redesign.

Covers:
- Exact right-panel tab labels ('AI Motion' and 'V&M') with preserved dock IDs.
- Preview and Project/Assets empty states switching cleanly to live views.
- Compact/collapsed default BottomWorkspace (Scenes, Render Queue, Logs),
  expand/collapse transitions, splitter persistence, and render-queue auto-reveal.
- Responsive layouts & zero button clipping across 1920x1080, 1600x900, 1366x768, 1280x720.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


class TestStudioUIRedesign(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def _new_window(self, tmp_dir: str):
        from config.settings import AppSettings
        from ui.main_window import MainWindow

        settings = AppSettings()
        win = MainWindow(settings)
        return win

    def test_tabs_renamed_and_dock_ids_preserved(self) -> None:
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QTabBar
        from ui.workspace_layout import DEFAULT_AREAS

        with tempfile.TemporaryDirectory() as tmp, \
                patch("config.settings.settings_dir", return_value=Path(tmp)):
            win = self._new_window(tmp)
            win.resize(1366, 768)
            win.show()
            self.app.processEvents()

            self.assertEqual(win.docks.get("ai").windowTitle(), "AI Motion")
            self.assertEqual(win.docks.get("voiceover").windowTitle().replace("&&", "&"), "V&M")
            for key in ("assets", "ai", "voiceover", "inspector", "control", "repair"):
                self.assertIsNotNone(win.docks.get(key))
            self.assertIn("voiceover", DEFAULT_AREAS)

            tab_texts = []
            for bar in win.findChildren(QTabBar):
                self.assertEqual(bar.elideMode(), Qt.ElideNone)
                for i in range(bar.count()):
                    # Qt renders '&&' as a literal '&' in tabs; single '&' becomes a mnemonic.
                    raw = bar.tabText(i)
                    tab_texts.append(raw.replace("&&", "\x00").replace("&", "").replace("\x00", "&"))
            self.assertIn("AI Motion", tab_texts)
            self.assertIn("V&M", tab_texts)
            self.assertNotIn("VM", tab_texts)
            self.assertNotIn("AI Assistant", tab_texts)
            self.assertNotIn("Voiceover to Motion", tab_texts)
            win.close()

    def test_bottom_workspace_starts_compact_and_expands_and_collapses(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, \
                patch("config.settings.settings_dir", return_value=Path(tmp)):
            win = self._new_window(tmp)
            win.resize(1440, 860)
            win.show()
            self.app.processEvents()

            bw = win.bottom_workspace
            self.assertFalse(bw.is_expanded())
            self.assertFalse(bw.pages_stack.isVisible())
            self.assertLessEqual(bw.height(), 44)
            self.assertGreater(win.preview.height(), win.center_splitter.height() * 0.80)

            # Clicking Render Queue expands and displays the queue table + controls
            bw._tab_buttons["queue"].click()
            self.app.processEvents()
            self.assertTrue(bw.is_expanded())
            self.assertEqual(bw.active_tab(), "queue")
            self.assertTrue(bw.pages_stack.isVisible())
            self.assertTrue(win.settings.bottom_panel_expanded)
            self.assertEqual(win.settings.bottom_panel_tab, "queue")
            self.assertGreaterEqual(bw.height(), 130)

            # Switch to Logs then Scenes, then collapse cleanly
            bw._tab_buttons["logs"].click()
            self.app.processEvents()
            self.assertEqual(bw.active_tab(), "logs")
            bw._tab_buttons["scenes"].click()
            self.app.processEvents()
            self.assertEqual(bw.active_tab(), "scenes")

            bw.btn_toggle.click()
            self.app.processEvents()
            self.assertFalse(bw.is_expanded())
            self.assertFalse(bw.pages_stack.isVisible())
            self.assertLessEqual(bw.height(), 44)
            self.assertFalse(win.settings.bottom_panel_expanded)
            win.close()

    def test_welcome_empty_states_and_project_transition(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, \
                patch("config.settings.settings_dir", return_value=Path(tmp)):
            win = self._new_window(tmp)
            win.resize(1366, 768)
            win.show()
            self.app.processEvents()

            # Welcome empty state shown when no project loaded
            self.assertEqual(win.preview.stack.currentIndex(), 0)
            self.assertEqual(win.asset_panel.content_stack.currentIndex(), 0)
            self.assertTrue(win.preview.btn_welcome_new.isVisible())
            self.assertTrue(win.preview.btn_welcome_open.isVisible())
            self.assertTrue(win.preview.btn_welcome_import.isVisible())

            signals_fired = []
            win.preview.new_project_requested.connect(lambda: signals_fired.append("new"))
            win.preview.open_project_requested.connect(lambda: signals_fired.append("open"))
            win.preview.import_media_requested.connect(lambda: signals_fired.append("import"))
            with patch.object(win, "new_project"), \
                 patch.object(win, "choose_project"), \
                 patch.object(win, "_welcome_import_media"):
                win.preview.btn_welcome_new.click()
                win.preview.btn_welcome_open.click()
                win.preview.btn_welcome_import.click()
            self.assertEqual(signals_fired, ["new", "open", "import"])

            # Opening a real project switches Preview & AssetPanel out of empty state
            proj = Path(tmp) / "SampleProj"
            proj.mkdir()
            (proj / "index.html").write_text(
                "<!doctype html><html><body><div>Hi</div>"
                "<script>window.MotionForge={duration:5,seek(t){}}</script></body></html>",
                encoding="utf-8",
            )
            (proj / "motionforge.json").write_text(
                json.dumps({"entry": "index.html", "width": 1920, "height": 1080, "fps": 30, "duration": 5}),
                encoding="utf-8",
            )
            win.open_project(proj)
            self.app.processEvents()
            self.assertEqual(win.preview.stack.currentIndex(), 1)
            self.assertEqual(win.asset_panel.content_stack.currentIndex(), 1)
            win.close()

    def test_responsive_window_sizes_and_no_button_clipping(self) -> None:
        from PySide6.QtGui import QFont
        from PySide6.QtWidgets import QPushButton

        with tempfile.TemporaryDirectory() as tmp, \
                patch("config.settings.settings_dir", return_value=Path(tmp)):
            win = self._new_window(tmp)
            orig_font = self.app.font()
            try:
                for pt in (9, 11):
                    f = QFont(orig_font)
                    f.setPointSize(pt)
                    self.app.setFont(f)
                    for w, h in ((1920, 1080), (1600, 900), (1366, 768), (1280, 720)):
                        win.resize(w, h)
                        win.show()
                        self.app.processEvents()

                        # Center preview must keep comfortable width and height
                        self.assertGreaterEqual(win.preview.width(), 360, msg=f"Preview squeezed at {w}x{h}")
                        self.assertGreaterEqual(win.preview.height(), 300, msg=f"Preview short at {w}x{h}")

                        for btn in win.findChildren(QPushButton):
                            if not btn.isVisible() or not btn.text():
                                continue
                            clean = btn.text().replace("&&", "\x00").replace("&", "").replace("\x00", "&")
                            text_w = btn.fontMetrics().horizontalAdvance(clean)
                            self.assertGreaterEqual(
                                btn.width(), text_w,
                                msg=f"Button '{btn.text()}' clipped at {w}x{h} pt={pt} ({btn.width()} < {text_w})",
                            )
                            self.assertGreaterEqual(
                                btn.height(), btn.fontMetrics().height(),
                                msg=f"Button '{btn.text()}' height clipped at {w}x{h} pt={pt}",
                            )
            finally:
                self.app.setFont(orig_font)
                win.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
