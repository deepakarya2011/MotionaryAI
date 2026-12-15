"""Bottom panel: scene timeline, render queue table and log console."""
from __future__ import annotations

import time
from typing import Dict, Optional

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from core.render_queue import JobStatus, RenderJob
from ui.settings_layout import FlowLayout, install_wheel_guard
from ui.timeline_panel import TimelineTrack

LEVEL_COLORS = {
    "ERROR": "#ff7b7b",
    "CRITICAL": "#ff7b7b",
    "WARNING": "#f0b34a",
    "INFO": "#c9d1dd",
    "DEBUG": "#7f8899",
}


class RenderQueuePanel(QWidget):
    """Table of render jobs with progress, ETA, cancel and open-output actions."""

    cancel_job = Signal(str)
    cancel_all = Signal()
    clear_finished = Signal()
    open_output = Signal(str)
    render_clicked = Signal()

    COLUMNS = ["Job", "Output", "Status", "Progress", "Frame", "Speed", "ETA", "Elapsed"]

    def __init__(self, parent=None):
        super().__init__(parent)
        self._jobs: Dict[str, RenderJob] = {}
        self._rows: Dict[str, int] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        lay = QVBoxLayout()
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)

        bar = FlowLayout(hspacing=6, vspacing=6)
        self.summary = QLabel("Queue empty")
        self.summary.setObjectName("Muted")
        self.summary.setMinimumWidth(110)
        bar.addWidget(self.summary)
        self.btn_render = QPushButton("Render…")
        self.btn_render.setObjectName("RecordButton")
        self.btn_cancel = QPushButton("Cancel job")
        self.btn_cancel.setObjectName("GhostButton")
        self.btn_cancel_all = QPushButton("Cancel all")
        self.btn_cancel_all.setObjectName("GhostButton")
        self.btn_clear = QPushButton("Clear finished")
        self.btn_clear.setObjectName("GhostButton")
        self.btn_open = QPushButton("Open output")
        self.btn_open.setObjectName("GhostButton")
        for b in (self.btn_render, self.btn_cancel, self.btn_cancel_all, self.btn_clear, self.btn_open):
            b.setMinimumHeight(26)
            b.setCursor(Qt.PointingHandCursor)
            bar.addWidget(b)
        lay.addLayout(bar)

        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        for i in range(2, len(self.COLUMNS)):
            header.setSectionResizeMode(i, QHeaderView.ResizeToContents)
        lay.addWidget(self.table, 1)
        root.addLayout(lay, 1)

        self.btn_cancel.clicked.connect(self._cancel_selected)
        self.btn_cancel_all.clicked.connect(self.cancel_all.emit)
        self.btn_clear.clicked.connect(self.clear_finished.emit)
        self.btn_render.clicked.connect(self.render_clicked.emit)
        self.btn_open.clicked.connect(self._open_selected)

    # ------------------------------------------------------------------
    def add_job(self, job: RenderJob) -> None:
        self._jobs[job.id] = job
        row = self.table.rowCount()
        self.table.insertRow(row)
        self._rows[job.id] = row
        self._fill_row(job)
        self.table.selectRow(row)
        self._update_summary()

    def update_job(self, job: RenderJob) -> None:
        row = self._rows.get(job.id)
        if row is None or row >= self.table.rowCount():
            return
        self._fill_row(job)
        self._update_summary()

    def job_id_for_row(self, row: int) -> Optional[str]:
        for job_id, r in self._rows.items():
            if r == row:
                return job_id
        return None

    def remove_job(self, job_id: str) -> None:
        row = self._rows.pop(job_id, None)
        if row is not None and row < self.table.rowCount():
            self.table.removeRow(row)
            self._rows = {jid: (r if r < row else r - 1) for jid, r in self._rows.items()}
        self._jobs.pop(job_id, None)
        self._update_summary()

    def reset(self) -> None:
        self.table.setRowCount(0)
        self._jobs.clear()
        self._rows.clear()
        self._update_summary()

    # ------------------------------------------------------------------
    def _fill_row(self, job: RenderJob) -> None:
        row = self._rows[job.id]
        settings = job.settings
        name = f"{job.name}"
        self._set(row, 0, name, tooltip=f"{job.id} · {settings.summary()}")
        self._set(row, 1, job.output_path.name if job.output_path.name else str(job.output_path),
                  tooltip=str(job.output_path))
        status_item = self.table.item(row, 2)
        if status_item is None:
            status_item = QTableWidgetItem()
            self.table.setItem(row, 2, status_item)
        status_item.setText(job.status.value)
        color = {
            JobStatus.COMPLETED: "#6fe0ac",
            JobStatus.FAILED: "#ff7b7b",
            JobStatus.CANCELLED: "#f0b34a",
            JobStatus.QUEUED: "#9aa3b2",
        }.get(job.status, "#6aa1ff")
        status_item.setForeground(QColor(color))

        if job.status == JobStatus.QUEUED:
            progress_text = "—"
        else:
            progress_text = f"{job.progress * 100:.1f}%"
        self._set(row, 3, progress_text)
        frame_text = f"{job.current_frame}/{job.total_frames}" if job.total_frames else "—"
        self._set(row, 4, frame_text)
        self._set(row, 5, f"{job.speed_fps:.1f} fps" if job.speed_fps else "—")
        self._set(row, 6, job.eta_text)
        self._set(row, 7, f"{job.elapsed:.1f}s" if job.started else "—",
                  tooltip=job.message or job.error)

        bar = self.table.cellWidget(row, 3)
        if bar is None:
            bar = QProgressBar()
            bar.setTextVisible(False)
            bar.setRange(0, 1000)
            bar.setFixedHeight(8)
            self.table.setCellWidget(row, 3, bar)
        bar.setValue(int(job.progress * 1000))

    def _set(self, row: int, col: int, text: str, tooltip: str = "") -> None:
        item = self.table.item(row, col)
        if item is None:
            item = QTableWidgetItem()
            self.table.setItem(row, col, item)
        item.setText(text)
        if tooltip:
            item.setToolTip(tooltip)

    def _update_summary(self) -> None:
        if not self._jobs:
            self.summary.setText("Queue empty")
            return
        active = [j for j in self._jobs.values() if not j.status.finished]
        done = sum(1 for j in self._jobs.values() if j.status == JobStatus.COMPLETED)
        failed = sum(1 for j in self._jobs.values() if j.status == JobStatus.FAILED)
        text = f"{len(self._jobs)} job(s) · {done} completed"
        if failed:
            text += f" · {failed} failed"
        if active:
            cur = active[0]
            text += f" · {cur.status.value}: {cur.name} {cur.progress * 100:.0f}%"
        self.summary.setText(text)

    # ------------------------------------------------------------------
    def _cancel_selected(self) -> None:
        row = self.table.currentRow()
        job_id = self.job_id_for_row(row)
        if job_id:
            self.cancel_job.emit(job_id)

    def _open_selected(self) -> None:
        row = self.table.currentRow()
        job_id = self.job_id_for_row(row)
        if not job_id:
            return
        job = self._jobs.get(job_id)
        if job and job.output_path:
            self.open_output.emit(str(job.output_path))


class LogConsole(QWidget):
    """Plain-text log console with level filter (buffered to avoid UI spam)."""

    LEVELS = {
        "All": None,
        "Info": {"INFO", "WARNING", "ERROR", "CRITICAL"},
        "Warnings": {"WARNING", "ERROR", "CRITICAL"},
        "Errors": {"ERROR", "CRITICAL"},
    }

    def __init__(self, parent=None):
        super().__init__(parent)
        self._buffer: list = []
        self._last_flush = time.time()
        self._all_lines: list = []

        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)
        bar = QHBoxLayout()
        bar.setSpacing(6)
        bar.addWidget(QLabel("Application log"))
        bar.addStretch(1)
        self.level_combo = QComboBox()
        for lvl in self.LEVELS:
            self.level_combo.addItem(lvl, lvl)
        bar.addWidget(self.level_combo)
        self.btn_clear = QPushButton("Clear")
        self.btn_clear.setObjectName("GhostButton")
        self.btn_clear.setMinimumHeight(24)
        bar.addWidget(self.btn_clear)
        lay.addLayout(bar)
        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        self.view.setMaximumBlockCount(6000)
        self.view.setObjectName("Mono")
        lay.addWidget(self.view, 1)
        self.btn_clear.clicked.connect(self.clear)
        self.level_combo.currentIndexChanged.connect(lambda _: self.rebuild())
        # Log level filter must only change by an explicit click.
        install_wheel_guard(self)

    def append(self, level: str, message: str) -> None:
        self._all_lines.append((level, message))
        if len(self._all_lines) > 4000:
            self._all_lines = self._all_lines[-2000:]
        self._buffer.append((level, message))
        if time.time() - self._last_flush > 0.12:
            self.flush()

    def flush(self) -> None:
        if not self._buffer:
            return
        allowed = self.LEVELS.get(self.level_combo.currentData(), None)
        lines = [msg for lvl, msg in self._buffer if allowed is None or lvl in allowed]
        self._buffer.clear()
        self._last_flush = time.time()
        if lines:
            self.view.appendPlainText("\n".join(lines))
            sb = self.view.verticalScrollBar()
            sb.setValue(sb.maximum())

    def rebuild(self) -> None:
        allowed = self.LEVELS.get(self.level_combo.currentData(), None)
        self.view.setPlainText("\n".join(
            msg for lvl, msg in self._all_lines if allowed is None or lvl in allowed
        ))
        sb = self.view.verticalScrollBar()
        sb.setValue(sb.maximum())

    def clear(self) -> None:
        self._all_lines.clear()
        self._buffer.clear()
        self.view.clear()

    def lines(self) -> list:
        return list(self._all_lines)


class SingleTabPanel(QWidget):
    """One bottom-panel page as its own widget, for a separate dock.

    Qt tabifies docks by *hiding* one of them, so a shared multi-page tab widget
    cannot be used here: each page needs its own dock.  The page object is simply
    reparented, and because it is the same object, ``select_scene`` and the
    timeline keep working wherever it currently sits.
    """

    def __init__(self, title: str, page: QWidget, parent=None, preferred_height: int = 0):
        super().__init__(parent)
        self.title = str(title)
        self.page = page
        self._preferred_height = int(preferred_height)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        if page is not None:
            layout.addWidget(page)
            # Detaching from the old QTabWidget leaves the Qt "hidden" flag set;
            # without this the page stays hidden even when its dock is raised.
            page.show()

    def sizeHint(self):  # noqa: N802 - Qt API
        hint = super().sizeHint()
        if self._preferred_height:
            return QSize(hint.width(), max(hint.height(), self._preferred_height))
        return hint


class BottomPanel(QWidget):
    """Tabbed bottom dock: Scenes timeline + Render queue + Logs."""

    scrub = Signal(float)
    scrub_finished = Signal(float)
    scene_clicked = Signal(int)       # click on a scene block — selection only
    scene_jump = Signal(int)          # double-click on a scene block — jump to start
    scene_double_clicked = Signal(int)
    render_requested = Signal()
    cancel_job = Signal(str)
    cancel_all = Signal()
    clear_finished = Signal()
    open_output = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._logs_pending: list = []
        self._last_flush = time.time()
        self._standalone = False

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)

        # Each page is an independent widget so every one can live in its own
        # dock and be tabified by Qt.  (Tabifying hides a dock, so pages must not
        # share one tab widget.)
        from ui.ai_assistant_panel import AIAssistantPanel
        from ui.ai_repair_edit_panel import AIRepairEditPanel

        self.ai_panel = AIAssistantPanel()
        #: AI Repair Project / AI Edit Project (shared modification engine).
        self.repair_panel = AIRepairEditPanel()

        # scenes page: timeline + live readout + resources
        self.scenes_page = QWidget()
        tl_layout = QVBoxLayout(self.scenes_page)
        tl_layout.setContentsMargins(0, 0, 0, 0)
        tl_layout.setSpacing(0)
        self.timeline = TimelineTrack()
        tl_layout.addWidget(self.timeline)
        # Faint live readout so the timeline itself shows where the playhead is.
        self.timeline_readout = QLabel("  0 / 0 · frame 0")
        self.timeline_readout.setObjectName("Muted")
        self.timeline_readout.setMinimumHeight(18)
        tl_layout.addWidget(self.timeline_readout)
        self.scene_hint = QLabel("  Click or drag anywhere to seek · double-click a scene to jump to its start")
        self.scene_hint.setObjectName("Muted")
        self.scene_hint.setMinimumHeight(18)
        self.scene_hint.setWordWrap(True)
        # Unwrapped, this sentence alone would demand a ~900 px wide dock.
        self.scene_hint.setMinimumWidth(80)
        self.scene_hint.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        tl_layout.addWidget(self.scene_hint)
        from ui.resource_monitor import ResourceMonitor

        self.resource_monitor = ResourceMonitor()
        self.resource_monitor.setMaximumHeight(
            self.resource_monitor.sizeHint().height() or 120)
        tl_layout.addWidget(self.resource_monitor)

        self.queue_panel = RenderQueuePanel()
        self.logs = LogConsole()

        # Standalone fallback (tests / no docking): an ordinary tab widget.
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.addTab(self.ai_panel, "AI Assistant")
        self.tabs.addTab(self.repair_panel, "Project Actions")
        self.tabs.addTab(self.scenes_page, "Scenes")
        self.tabs.addTab(self.queue_panel, "Render Queue")
        self.tabs.addTab(self.logs, "Logs")
        root.addWidget(self.tabs)

        # wiring (the readout is updated here so it can never miss a commit)
        self.timeline.scrub.connect(self._timeline_readout_update)
        self.timeline.scrub.connect(self.scrub.emit)
        self.timeline.scrub_finished.connect(self.scrub_finished.emit)
        self.timeline.scene_clicked.connect(self.scene_clicked.emit)
        self.timeline.scene_selected.connect(self.scene_jump.emit)
        self.timeline.scene_selected.connect(self.scene_double_clicked.emit)
        self.queue_panel.render_clicked.connect(self.render_requested.emit)
        self.queue_panel.cancel_job.connect(self.cancel_job.emit)
        self.queue_panel.cancel_all.connect(self.cancel_all.emit)
        self.queue_panel.clear_finished.connect(self.clear_finished.emit)
        self.queue_panel.open_output.connect(self.open_output.emit)

    # ------------------------------------------------------------------
    def append_log(self, level: str, message: str) -> None:
        self.logs.append(level, message)

    def flush_logs(self) -> None:
        self.logs.flush()

    def set_project(self, project) -> None:
        self.timeline.set_project(project)
        self._timeline_readout_update(0.0)
        if project is not None:
            self.resource_monitor.set_idle()
            self.resource_monitor.lbl_fps.setToolTip(
                f"Canvas {project.width}×{project.height} · {project.fps} fps")

    def set_time(self, seconds: float) -> None:
        self.timeline.set_time(seconds)
        self._timeline_readout_update(seconds)

    def set_timing(self, duration: float, fps: int) -> None:
        self.timeline.set_duration(duration, fps)
        self._timeline_readout_update(self.timeline.current_time)

    def _timeline_readout_update(self, seconds: float) -> None:
        tl = self.timeline
        fps = max(1, int(tl.fps))
        frame = int(round(max(0.0, seconds) * fps))
        total = max(1, int(round(tl.duration * fps)))
        self.timeline_readout.setText(
            f"  {seconds:.2f}s / {tl.duration:.2f}s · frame {min(frame, total)} / {total}")

    def take_pages(self) -> dict:
        """Detach the four pages so each can be hosted by its own dock.

        The page objects stay identical (same timeline, queue, logs, AI panel),
        so every public method and signal keeps working.
        """
        pages = {
            "ai": self.ai_panel,
            "repair": self.repair_panel,
            "scenes": self.scenes_page,
            "queue": self.queue_panel,
            "logs": self.logs,
        }
        self.tabs.setParent(None)
        self.tabs.deleteLater()
        self.tabs = None      # torn down: docked pages own the content now
        for page in pages.values():
            page.setParent(None)
        return pages

    def select_scene(self, index: int) -> None:
        # After take_pages() the tab widget is gone and each page lives in its own
        # dock, so there is nothing to switch here (the dock is already visible).
        if self.tabs is not None:
            self.tabs.setCurrentIndex(1)
