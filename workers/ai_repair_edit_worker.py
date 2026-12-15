'''Background QThread workers for AI Repair Project and AI Edit Project.

Both use the shared core.ai.repair_engine (one Project Modification Engine) and
run fully off the GUI thread; the UI stays responsive via signals.
'''
from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from core.ai.repair_engine import RepairEditEngine


class AIRepairEditWorker(QThread):
    progress = Signal(str)
    #: folder, ok, EngineResult
    result = Signal(str, bool, object)
    error = Signal(str)
    cancelled = Signal()

    def __init__(self, root: Path, manager, provider: str, model: str, api_key: str,
                 base_url: str = "", stream: bool = True, instruction: str = "",
                 mode: str = "repair", parent=None):
        super().__init__(parent)
        self.root = Path(root)
        self.manager, self.provider, self.model, self.api_key = manager, provider, model, api_key
        self.base_url, self.stream = base_url, stream
        self.instruction = instruction
        self.mode = mode                      # "repair" | "edit"
        self._cancel = threading.Event()
        self.engine: RepairEditEngine | None = None

    def cancel(self):
        self._cancel.set()

    def run(self):
        try:
            engine = RepairEditEngine(
                self.root, self.manager, self.provider, self.model, self.api_key,
                base_url=self.base_url, stream=self.stream,
                cancel_event=self._cancel,
                on_progress=lambda message: self.progress.emit(message))
            self.engine = engine
            if self.mode == "edit":
                result = engine.edit(self.instruction)
            else:
                result = engine.repair()
            if self._cancel.is_set():
                self.cancelled.emit()
                return
            self.result.emit(str(self.root), result.ok, result)
        except Exception as exc:   # noqa: BLE001
            if self._cancel.is_set():
                self.cancelled.emit()
            else:
                self.error.emit(str(exc))
