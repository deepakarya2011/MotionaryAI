"""GUI smoke test: open the demo, play, scrub, jump scenes, render a still."""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

QApplication.setAttribute(Qt.AA_ShareOpenGLContexts, True)
app = QApplication([])

from config.settings import AppSettings  # noqa: E402
from ui.main_window import MainWindow  # noqa: E402
from ui.styles import STYLESHEET  # noqa: E402

app.setStyleSheet(STYLESHEET)
settings = AppSettings()
window = MainWindow(settings)
window._install_log_bridge()
window.show()
app.processEvents()
window.open_demo()
for _ in range(120):
    app.processEvents()
    time.sleep(0.05)
print("project", window.project.name if window.project else None,
      "mode", window.preview_mode, "ready", window.page_ready,
      "playing", window.playing, flush=True)
print("log:", [text for _level, text in window.bottom.logs.lines()][-8:], flush=True)
app.processEvents()
Path("scratch").mkdir(exist_ok=True)
QApplication.primaryScreen().grabWindow(0).save("scratch/gui_screen.png")
window.set_playing(False)
window.scrub_to(8.6)
for _ in range(20):
    app.processEvents()
    time.sleep(0.03)
print("scrub t", window.preview.current_time, flush=True)
window.goto_scene(2)
for _ in range(15):
    app.processEvents()
    time.sleep(0.03)
print("scene t", round(window.preview.current_time, 2), flush=True)
messages = []
QMessageBox.warning = staticmethod(lambda *a, **k: messages.append(a[1:3]))
QMessageBox.critical = staticmethod(lambda *a, **k: messages.append(a[1:3]))
QMessageBox.information = staticmethod(lambda *a, **k: messages.append(a[1:3]))
window.render_still()
for _ in range(30):
    app.processEvents()
    time.sleep(0.03)
window.save_project()
print("messages", messages, flush=True)
QApplication.primaryScreen().grabWindow(0).save("scratch/gui_screen2.png")
window.close()
app.processEvents()
print("closed", flush=True)
