"""Support panel QR asset and developer link regression checks."""
from __future__ import annotations

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QLabel, QPushButton
from ui.support_dialog import SupportDialog


class TestSupportPanel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_existing_qr_asset_is_loaded(self):
        dialog = SupportDialog()
        try:
            self.assertFalse(dialog.qr_image.source.isNull())
            self.assertEqual(dialog._find_qr().name.casefold(), "qr.png")
            labels = {label.text() for label in dialog.findChildren(QLabel)}
            self.assertIn("Support motionaryAI", labels)
            self.assertIn("Enjoying motionaryAI? Your support helps me continue building, improving and maintaining this project.", labels)
            self.assertIn("Scan using any UPI app to contribute.", labels)
            self.assertTrue(any("completely optional" in label for label in labels))
        finally:
            dialog.close()

    def test_social_targets(self):
        self.assertEqual(SupportDialog.GITHUB, "https://github.com/deepakarya2011")
        self.assertEqual(SupportDialog.LINKEDIN,
                         "https://www.linkedin.com/in/deepak-arya-860881276/")

    def test_panel_opens_and_buttons_open_requested_urls(self):
        dialog = SupportDialog()
        try:
            dialog.show()
            self.app.processEvents()
            self.assertTrue(dialog.isVisible())
            buttons = {button.text(): button for button in dialog.findChildren(QPushButton)}
            with patch("ui.support_dialog.QDesktopServices.openUrl") as open_url:
                buttons["Explore on GitHub"].click()
                buttons["Connect on LinkedIn"].click()
            self.assertEqual([call.args[0].toString() for call in open_url.call_args_list],
                             [SupportDialog.GITHUB, SupportDialog.LINKEDIN])
        finally:
            dialog.close()


if __name__ == "__main__":
    unittest.main()
