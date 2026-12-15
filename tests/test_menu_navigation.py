"""Main menu ordering and independent navigation action checks."""
from __future__ import annotations

import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMainWindow
from ui.main_window import MainWindow


class TestMainMenuNavigation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_top_level_order_and_independent_actions(self):
        window = QMainWindow()
        opened_support = []
        window.open_motion_rules = lambda: None
        window.open_ai_settings = lambda: None
        window.show_help = lambda: None
        window.show_editable_objects = lambda: None
        window.show_voiceover_motion = lambda: None
        window.restore_workspace = lambda: None
        window.open_support = lambda: opened_support.append(True)
        window.docks = SimpleNamespace(get=lambda _key: None, _docks={})
        MainWindow._install_workspace_menu(window)
        actions = window.menuBar().actions()
        self.assertEqual([a.text().replace("&", "") for a in actions[:6]],
                         ["Rules", "Help", "View", "GitHub", "LinkedIn", "Support"])
        self.assertEqual(window.menuBar().cornerWidget(Qt.TopRightCorner).text(), "by Deepak Arya")
        github, linkedin, support = actions[3:6]
        self.assertIsNone(github.menu())
        self.assertIsNone(linkedin.menu())
        self.assertIsNone(support.menu())
        with patch("ui.main_window.QDesktopServices.openUrl") as open_url:
            github.trigger()
            linkedin.trigger()
        self.assertEqual([call.args[0].toString() for call in open_url.call_args_list], [
            "https://github.com/deepakarya2011",
            "https://www.linkedin.com/in/deepak-arya-860881276/",
        ])
        support.trigger()
        self.assertEqual(opened_support, [True])
        window.close()


if __name__ == "__main__":
    unittest.main()
