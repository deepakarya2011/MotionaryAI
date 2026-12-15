"""Logging setup for motionaryAI (file + console + Qt-friendly handlers)."""
from __future__ import annotations

import logging
import logging.handlers
import sys
from pathlib import Path
from typing import Callable, List, Optional

from config.settings import settings_dir

LOG_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
_DATE_FORMAT = "%H:%M:%S"

_configured = False


def configure_utf8_streams() -> None:
    """Configure stdout/stderr to UTF-8 on Windows without breaking dummy streams."""
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if stream is None:
            continue
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


class _Utf8SafeStreamHandler(logging.StreamHandler):
    """Console handler that never crashes on cp1252 handles when printing Unicode."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
            stream = self.stream
            if stream is None:
                return
            try:
                stream.write(msg + self.terminator)
            except UnicodeEncodeError:
                target_enc = getattr(stream, "encoding", None) or "utf-8"
                safe = msg.encode(target_enc, errors="replace").decode(target_enc, errors="replace")
                stream.write(safe + self.terminator)
            self.flush()
        except RecursionError:
            raise
        except Exception:
            self.handleError(record)


class CallbackHandler(logging.Handler):
    """Forwards formatted log records to a callback (used to feed the GUI log panel)."""

    def __init__(self, callback: Callable[[str, str], None]):
        super().__init__()
        self._callback = callback
        self.setFormatter(logging.Formatter("%(asctime)s  %(name)s  %(message)s", _DATE_FORMAT))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._callback(record.levelname, self.format(record))
        except Exception:
            pass


def log_file_path() -> Path:
    return settings_dir() / "motionforge.log"


def setup_logging(level: int = logging.INFO) -> None:
    """Configure the root logger once. Safe to call multiple times."""
    global _configured
    configure_utf8_streams()
    if _configured:
        return
    root = logging.getLogger()
    root.setLevel(level)

    console = _Utf8SafeStreamHandler(sys.stdout)
    console.setFormatter(logging.Formatter(LOG_FORMAT, _DATE_FORMAT))
    root.addHandler(console)

    try:
        log_file_path().parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.handlers.RotatingFileHandler(
            log_file_path(), maxBytes=2_000_000, backupCount=3, encoding="utf-8"
        )
        file_handler.setFormatter(logging.Formatter(LOG_FORMAT, _DATE_FORMAT))
        root.addHandler(file_handler)
    except Exception:
        pass

    # Playwright / asyncio internals are noisy at DEBUG.
    logging.getLogger("asyncio").setLevel(logging.WARNING)
    _configured = True


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)


class GuiLogBridge:
    """Thread-safe collector of log lines for the UI log panel."""

    def __init__(self) -> None:
        self._handler: Optional[CallbackHandler] = None
        self._lines: List[tuple] = []

    def attach(self, callback: Callable[[str, str], None]) -> None:
        if self._handler is None:
            self._handler = CallbackHandler(lambda lvl, msg: (self._lines.append((lvl, msg)), callback(lvl, msg)))
            self._handler.setLevel(logging.INFO)
            logging.getLogger().addHandler(self._handler)
            for lvl, msg in self._lines[-500:]:
                callback(lvl, msg)
