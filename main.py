"""motionaryAI — application entry point.

Import existing AI-generated HTML/CSS/JS motion projects, preview them live inside
Chromium and render them to video with Playwright + FFmpeg.

Usage:
    python main.py                # launch the GUI
    python main.py --project DIR  # launch and open a project folder
"""
from __future__ import annotations

import argparse
import os
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Chromium/WebEngine flags must be set before Qt is imported.  The preview must
# never be throttled while a render runs in the background.
os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS",
                      "--enable-webgl --ignore-gpu-blocklist --autoplay-policy=no-user-gesture-required "
                      "--disable-renderer-backgrounding --disable-background-timer-throttling")
os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "1")

from config.settings import APP_NAME, APP_VERSION, AppSettings, asset_path  # noqa: E402
from utils.logger import configure_utf8_streams, setup_logging  # noqa: E402

configure_utf8_streams()


def _excepthook(exc_type, exc_value, exc_tb):  # pragma: no cover - GUI safety net
    from utils.logger import get_logger

    log = get_logger("fatal")
    log.error("Unhandled exception:\n%s", "".join(traceback.format_exception(exc_type, exc_value, exc_tb)))
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox

        if QApplication.instance() is not None:
            QMessageBox.critical(
                None, f"{APP_NAME} — unexpected error",
                f"{exc_type.__name__}: {exc_value}\n\nDetails were written to the application log.",
            )
    except Exception:
        pass


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="motionaryAI")
    parser.add_argument("--project", help="Project folder to open on startup")
    parser.add_argument("--demo", action="store_true", help="Open the bundled demo project")
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {APP_VERSION}")
    args = parser.parse_args(argv)

    setup_logging()
    sys.excepthook = _excepthook

    try:
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QIcon
        from PySide6.QtWidgets import QApplication
    except ImportError:
        print(
            "PySide6 is not installed.\n\n"
            "Run the setup script:\n  powershell -ExecutionPolicy Bypass -File setup.ps1\n"
            "or:\n  python -m pip install -r requirements.txt\n  python -m playwright install chromium"
        )
        return 2

    QApplication.setAttribute(Qt.AA_ShareOpenGLContexts, True)
    app = QApplication(sys.argv[:1])
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    app.setOrganizationName("MotionForge")
    logo = asset_path("logo.webp")
    if logo.is_file():
        app.setWindowIcon(QIcon(str(logo)))
    app.setApplicationVersion(APP_VERSION)

    from ui.styles import STYLESHEET

    app.setStyleSheet(STYLESHEET)

    settings = AppSettings.load()
    from utils.ffmpeg_utils import detect_ffmpeg

    ff = detect_ffmpeg(settings.ffmpeg_path, settings.ffprobe_path)
    if ff.available:
        settings.ffmpeg_path = settings.ffmpeg_path or (ff.ffmpeg or "")
        settings.ffprobe_path = settings.ffprobe_path or (ff.ffprobe or "")

    from ui.main_window import MainWindow

    window = MainWindow(settings)
    window._install_log_bridge()
    icon_path = ROOT / "assets" / "icon.ico"
    if icon_path.exists():
        window.setWindowIcon(QIcon(str(icon_path)))
    window.show()

    if args.demo:
        from PySide6.QtCore import QTimer

        QTimer.singleShot(300, window.open_demo)
    elif args.project:
        from PySide6.QtCore import QTimer

        QTimer.singleShot(300, lambda: window.open_project(Path(args.project)))

    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
