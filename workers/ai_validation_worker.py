'''Separate static validation worker for externally generated/imported projects.'''
from __future__ import annotations
from PySide6.QtCore import QThread, Signal
from pathlib import Path
from core.ai.prompt_manager import inspect_project
from core.project_loader import ProjectImportError, import_project, validate_project
class AIValidationWorker(QThread):
    finished_validation = Signal(str, object, object)
    failed = Signal(str)
    def __init__(self, root: str | Path, parent=None):
        super().__init__(parent)
        self.root = Path(root)
    def run(self):
        try:
            project = import_project(self.root)
            warnings = validate_project(project)
            context = inspect_project(project.root)
            self.finished_validation.emit(str(project.root), warnings, context)
        except Exception as exc:
            self.failed.emit(str(exc) if isinstance(exc, ProjectImportError) else f"Validation failed: {exc}")
