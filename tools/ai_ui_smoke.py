"""Headless-ish Qt smoke test for AI tab and credential/model settings UI."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QLineEdit  # noqa: E402

# Widgets must be imported only after QApplication exists.
QApplication.setAttribute(Qt.AA_ShareOpenGLContexts, True)
app = QApplication([])

from config.settings import AppSettings  # noqa: E402
from ui.ai_assistant_panel import AIAssistantPanel  # noqa: E402
from ui.ai_settings_dialog import AISettingsDialog  # noqa: E402
from ui.styles import STYLESHEET  # noqa: E402

app.setStyleSheet(STYLESHEET)
panel = AIAssistantPanel()
panel.set_project(None)
panel.set_provider("OpenRouter", "openai/gpt-4o-mini")
assert panel.generate_button.text() == "Generate Motion Graphics"
assert "OpenRouter" in panel.provider_label.text()
settings = AppSettings()
dialog = AISettingsDialog(settings)
assert dialog.key.echoMode() == QLineEdit.Password
providers = [dialog.provider.itemText(i) for i in range(dialog.provider.count())]
assert "Gemini" in providers and "OpenRouter" in providers, providers
assert dialog.model.currentText() == "gemini-2.5-flash"
print("AI settings and assistant UI smoke checks passed")
dialog.close()
panel.close()
