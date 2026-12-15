"""Navigation, search, copy, and large-window tests for the Help Center."""
from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QPushButton, QTextBrowser
from ui.help_center import HELP_SECTIONS, HelpCenterWidget


class TestHelpCenter(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_all_sections_navigate_and_search(self):
        help_center = HelpCenterWidget(None, None)
        try:
            self.assertEqual(help_center.nav.count(), 15)
            row = next(i for i, (title, _body) in enumerate(HELP_SECTIONS)
                       if title == "Project API")
            help_center.nav.setCurrentRow(row)
            self.app.processEvents()
            self.assertIn("window.MotionForge", help_center.content.toPlainText())
            help_center.search.setText("2160p")
            self.app.processEvents()
            self.assertEqual(help_center.nav.currentItem().text(), "AI Generation Settings")
        finally:
            help_center.close()

    def test_copy_section_and_large_help_dialog(self):
        from ui.dialogs import HelpDialog
        dialog = HelpDialog(None, None)
        try:
            self.assertGreaterEqual(dialog.minimumWidth(), 960)
            browser = dialog.findChild(QTextBrowser)
            self.assertIsNotNone(browser)
            browser.setPlainText("copyable example")
            copy = dialog.findChild(QPushButton)
            copy.click()
            self.assertEqual(QApplication.clipboard().text(), "copyable example")
        finally:
            dialog.close()


if __name__ == "__main__":
    unittest.main()
