'''AI Repair Project / AI Edit Project panels.

Both use the shared project modification engine; this panel only handles UI,
progress display and undo confirmation. Wired into the bottom AI dock area.
'''
from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QPlainTextEdit, QPushButton,
                               QTabWidget, QVBoxLayout, QWidget)

from ui.generation_progress import GenerationProgress
from ui.settings_layout import fit_buttons
from ui.settings_layout import install_wheel_guard


class AIRepairEditPanel(QWidget):
    """Two-tab panel: AI Repair Project and AI Edit Project."""

    repair_requested = Signal()
    edit_requested = Signal(str)
    scan_requested = Signal()
    undo_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 6, 10, 6)
        layout.setSpacing(6)

        header = QHBoxLayout()
        self.project_label = QLabel("No project open")
        self.project_label.setObjectName("Muted")
        header.addWidget(self.project_label, 1)
        self.scan_button = QPushButton("Scan Project")
        self.scan_button.setEnabled(False)
        self.scan_button.clicked.connect(self.scan_requested.emit)
        header.addWidget(self.scan_button)
        layout.addLayout(header)

        self.tabs = QTabWidget()

        # --- Repair tab -------------------------------------------------
        repair_tab = QWidget()
        repair_layout = QVBoxLayout(repair_tab)
        repair_layout.setContentsMargins(4, 4, 4, 4)
        self.repair_errors_label = QLabel("Run “Scan Project” to detect errors.")
        self.repair_errors_label.setWordWrap(True)
        repair_layout.addWidget(self.repair_errors_label)
        repair_controls = QHBoxLayout()
        self.repair_button = QPushButton("Repair Errors")
        self.repair_button.setObjectName("PrimaryButton")
        self.repair_button.setEnabled(False)
        self.repair_button.clicked.connect(self.repair_requested.emit)
        repair_controls.addWidget(self.repair_button)
        self.repair_undo_button = QPushButton("Undo Repair")
        self.repair_undo_button.setEnabled(False)
        self.repair_undo_button.clicked.connect(self.undo_requested.emit)
        repair_controls.addWidget(self.repair_undo_button)
        repair_controls.addStretch(1)
        repair_layout.addLayout(repair_controls)
        self.repair_progress = GenerationProgress()
        repair_layout.addWidget(self.repair_progress)
        self.repair_output = QPlainTextEdit()
        self.repair_output.setReadOnly(True)
        self.repair_output.setPlaceholderText(
            "Detected errors, repair steps, validation results and the final "
            "AI Repair Report appear here.")
        self.repair_output.setMinimumHeight(120)
        repair_layout.addWidget(self.repair_output, 1)
        self.tabs.addTab(repair_tab, "AI Repair Project")

        # --- Edit tab ---------------------------------------------------
        edit_tab = QWidget()
        edit_layout = QVBoxLayout(edit_tab)
        edit_layout.setContentsMargins(4, 4, 4, 4)
        edit_layout.addWidget(QLabel("Describe the change (natural language):"))
        self.edit_input = QPlainTextEdit()
        self.edit_input.setPlaceholderText(
            "e.g. “Remove the extra text in the final scene and centre the main title.” "
            "Only the affected files are modified; everything else is preserved.")
        self.edit_input.setMinimumHeight(60)
        edit_layout.addWidget(self.edit_input)
        edit_controls = QHBoxLayout()
        self.edit_button = QPushButton("Apply Changes")
        self.edit_button.setObjectName("PrimaryButton")
        self.edit_button.setEnabled(False)
        self.edit_button.clicked.connect(self._emit_edit)
        edit_controls.addWidget(self.edit_button)
        self.edit_undo_button = QPushButton("Undo Changes")
        self.edit_undo_button.setEnabled(False)
        self.edit_undo_button.clicked.connect(self.undo_requested.emit)
        edit_controls.addWidget(self.edit_undo_button)
        edit_controls.addStretch(1)
        edit_layout.addLayout(edit_controls)
        self.edit_progress = GenerationProgress()
        edit_layout.addWidget(self.edit_progress)
        self.edit_output = QPlainTextEdit()
        self.edit_output.setReadOnly(True)
        self.edit_output.setPlaceholderText(
            "Planned changes, modified files, validation results and the change "
            "summary appear here.")
        self.edit_output.setMinimumHeight(120)
        edit_layout.addWidget(self.edit_output, 1)
        self.tabs.addTab(edit_tab, "AI Edit Project")

        layout.addWidget(self.tabs, 1)
        fit_buttons(self)
        install_wheel_guard(self)

    # ------------------------------------------------------------------
    def _emit_edit(self):
        instruction = self.edit_input.toPlainText().strip()
        if instruction:
            self.edit_requested.emit(instruction)

    def set_project(self, project):
        active = bool(project)
        self.scan_button.setEnabled(active)
        self.repair_button.setEnabled(active)
        self.edit_button.setEnabled(active)
        self.project_label.setText(
            f"Project: {project.name}  ·  {project.root}" if active else "No project open")

    def set_running(self, mode: str):
        if mode == "edit":
            self.edit_button.setEnabled(False)
            self.edit_progress.set_running("Connecting to the AI provider…")
            self.edit_output.clear()
        else:
            self.repair_button.setEnabled(False)
            self.repair_progress.set_running("Scanning project and connecting…")
            self.repair_output.clear()

    def set_progress(self, message: str, mode: str = "repair"):
        (self.edit_progress if mode == "edit" else self.repair_progress).set_status(message)
        output = self.edit_output if mode == "edit" else self.repair_output
        output.appendPlainText(message)

    def set_error(self, message: str, mode: str = "repair"):
        (self.edit_progress if mode == "edit" else self.repair_progress).set_error(message)
        output = self.edit_output if mode == "edit" else self.repair_output
        output.appendPlainText("\nError: " + message)
        self.set_finished_buttons(mode)

    def set_cancelled(self, mode: str = "repair"):
        (self.edit_progress if mode == "edit" else self.repair_progress).set_finished("Cancelled")
        self.set_finished_buttons(mode)

    def set_finished_buttons(self, mode: str):
        self.edit_button.setEnabled(True)
        self.repair_button.setEnabled(True)

    def show_result(self, mode: str, ok: bool, engine_result):
        progress = self.edit_progress if mode == "edit" else self.repair_progress
        output = self.edit_output if mode == "edit" else self.repair_output
        status = "Completed" if ok else "Completed with remaining errors"
        progress.set_finished(status)
        output.appendPlainText("\n" + (engine_result.report or ""))
        self.set_finished_buttons(mode)

    def set_undo_available(self, available: bool):
        self.repair_undo_button.setEnabled(available)
        self.edit_undo_button.setEnabled(available)
