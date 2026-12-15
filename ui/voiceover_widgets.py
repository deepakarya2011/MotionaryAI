"""Voiceover to Motion panel widgets: uploads, options, plan editor, prompt.

This module is a bundle of small, independently testable Qt widgets.  The panel
that puts them together lives in :mod:`ui.voiceover_motion_panel`.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.voiceover_options import (
    BACKGROUND_MODES,
    OPTION_SPECS,
    GenerationOptions,
)
from ui.settings_layout import FlowLayout

VIDEO_FILTER = "Video (*.mp4 *.mov *.mkv *.webm *.m4v)"
AUDIO_FILTER = "Audio (*.mp3 *.wav *.m4a *.aac *.flac *.ogg *.opus)"
MEDIA_FILTER = ("Supported media (*.mp4 *.mov *.mkv *.webm *.m4v *.mp3 *.wav *.m4a *.aac "
                "*.flac *.ogg *.opus)")


class MediaSlot(QFrame):
    """One upload slot (video or voiceover) with drag & drop and file info."""

    dropped = Signal(str)
    browse_requested = Signal()

    def __init__(self, title: str, hint: str, extensions, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setObjectName("MediaDropZone")
        self._extensions = set(extensions)
        self.title = title
        self.path = ""
        box = QVBoxLayout(self)
        box.setContentsMargins(10, 8, 10, 8)
        box.setSpacing(4)
        header = QHBoxLayout()
        label = QLabel(title)
        label.setObjectName("PanelTitle")
        header.addWidget(label)
        header.addStretch(1)
        self.browse_button = QPushButton("Browse…")
        self.browse_button.clicked.connect(self.browse_requested.emit)
        header.addWidget(self.browse_button)
        self.clear_button = QPushButton("Remove")
        self.clear_button.setEnabled(False)
        self.clear_button.clicked.connect(lambda: self.set_file(""))
        header.addWidget(self.clear_button)
        box.addLayout(header)
        body = QHBoxLayout()
        self.thumb = QLabel("")
        self.thumb.setFixedSize(112, 63)
        self.thumb.setObjectName("MediaThumb")
        self.thumb.setAlignment(Qt.AlignCenter)
        self.thumb.setVisible(False)
        body.addWidget(self.thumb)
        text = QVBoxLayout()
        self.name = QLabel(hint)
        self.name.setObjectName("Muted")
        self.name.setWordWrap(True)
        self.detail = QLabel("")
        self.detail.setObjectName("Muted")
        self.detail.setWordWrap(True)
        text.addWidget(self.name)
        text.addWidget(self.detail)
        body.addLayout(text, 1)
        box.addLayout(body)
        self._hint = hint

    # -- drag & drop ---------------------------------------------------
    def _accept(self, event) -> str:
        if not event.mimeData().hasUrls():
            return ""
        for url in event.mimeData().urls():
            path = url.toLocalFile()
            if path and Path(path).suffix.lower() in self._extensions:
                return path
        return ""

    def dragEnterEvent(self, event):  # noqa: N802 - Qt API
        if self._accept(event):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):  # noqa: N802 - Qt API
        if self._accept(event):
            event.acceptProposedAction()

    def dropEvent(self, event):  # noqa: N802 - Qt API
        path = self._accept(event)
        if path:
            event.acceptProposedAction()
            self.dropped.emit(path)

    # -- state ---------------------------------------------------------
    def set_file(self, path: str, detail: str = "") -> None:
        self.path = str(path or "")
        self.clear_button.setEnabled(bool(self.path))
        if not self.path:
            self.name.setText(self._hint)
            self.detail.setText("")
            self.thumb.clear()
            self.thumb.setVisible(False)
            return
        self.name.setText(Path(self.path).name)
        self.name.setToolTip(self.path)
        self.detail.setText(detail)

    def set_thumbnail(self, pixmap: Optional[QPixmap]) -> None:
        if pixmap is not None and not pixmap.isNull():
            self.thumb.setPixmap(pixmap.scaled(112, 63, Qt.KeepAspectRatio,
                                               Qt.SmoothTransformation))
            self.thumb.setVisible(True)
        else:
            self.thumb.clear()
            self.thumb.setVisible(False)


class GenerationOptionsBox(QWidget):
    """The seven independent generation options + background mode."""

    changed = Signal(object)          # GenerationOptions

    def __init__(self, options: Optional[GenerationOptions] = None, parent=None):
        super().__init__(parent)
        self._checks: Dict[str, QCheckBox] = {}
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(4)
        options = options or GenerationOptions()
        for index, spec in enumerate(OPTION_SPECS):
            check = QCheckBox(spec["label"])
            check.setToolTip(spec["help"])
            check.setChecked(bool(getattr(options, spec["key"])))
            check.toggled.connect(lambda _state: self.emit_change())
            self._checks[spec["key"]] = check
            grid.addWidget(check, index // 2, index % 2)
        row = index // 2 + 1
        background_label = QLabel("Background")
        background_label.setObjectName("Muted")
        self.background_combo = QComboBox()
        self.background_combo.addItem("Solid background", "solid")
        self.background_combo.addItem("Transparent background", "transparent")
        self.background_combo.setToolTip(
            "Used by Motion Graphics Only: a solid colour, or a transparent background "
            "(PNG sequence/WebM exports keep the alpha).")
        self.background_combo.currentIndexChanged.connect(lambda _i: self.emit_change())
        grid.addWidget(background_label, row, 0)
        grid.addWidget(self.background_combo, row, 1)
        self.set_options(options)

    # ------------------------------------------------------------------
    def options(self) -> GenerationOptions:
        values = {key: check.isChecked() for key, check in self._checks.items()}
        values["background_mode"] = str(self.background_combo.currentData() or "solid")
        return GenerationOptions(**values)

    def set_options(self, options: GenerationOptions) -> None:
        for key, check in self._checks.items():
            check.blockSignals(True)
            check.setChecked(bool(getattr(options, key)))
            check.blockSignals(False)
        mode = options.background_mode if options.background_mode in BACKGROUND_MODES else "solid"
        self.background_combo.blockSignals(True)
        self.background_combo.setCurrentIndex(max(0, self.background_combo.findData(mode)))
        self.background_combo.blockSignals(False)

    def emit_change(self) -> None:
        options = self.options()
        self.background_combo.setEnabled(options.motion_only)
        self.changed.emit(options)


class PlanTable(QWidget):
    """Editable scene plan (one row per scene) - the AI plan is a starting point."""

    edited = Signal(dict)             # {scene_id: {field: value}}

    COLUMNS = ("Scene", "Start - End", "Narration", "Visual concept", "Graphic",
               "Animation", "Transition", "Caption")

    def __init__(self, parent=None):
        super().__init__(parent)
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setEditTriggers(QTableWidget.DoubleClicked | QTableWidget.EditKeyPressed)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.Stretch)
        header.setSectionResizeMode(3, QHeaderView.Stretch)
        box.addWidget(self.table)
        self._rows: List[Dict] = []
        self._loading = False
        self._captions_edited = False
        self.table.itemChanged.connect(self._on_item_changed)

    # ------------------------------------------------------------------
    def set_plan(self, rows: List[Dict]) -> None:
        self._loading = True
        self._captions_edited = False
        self._rows = list(rows or [])
        self.table.setRowCount(len(self._rows))
        for index, row in enumerate(self._rows):
            caption = row.get("caption") or {}
            values = [
                str(row.get("name") or row.get("id") or ""),
                f"{float(row.get('start') or 0):.2f} - {float(row.get('end') or 0):.2f}s",
                str(row.get("narration") or ""),
                str(row.get("concept") or ""),
                str(row.get("graphic_type") or ""),
                str(row.get("animation_style") or ""),
                str(row.get("transition") or ""),
                str(caption.get("text") or ""),
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if column in (0, 1):
                    item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                item.setData(Qt.UserRole, str(row.get("id") or ""))
                self.table.setItem(index, column, item)
        self._loading = False

    def rows(self) -> List[Dict]:
        return list(self._rows)

    def plan_json(self) -> str:
        return json.dumps({"scenes": self._rows}, indent=2, ensure_ascii=False)

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if self._loading:
            return
        scene_id = str(item.data(Qt.UserRole) or "")
        field = {3: "concept", 4: "graphic_type", 5: "animation_style", 6: "transition",
                 7: "caption"}.get(item.column())
        if not field or not scene_id:
            return
        for row in self._rows:
            if str(row.get("id")) != scene_id:
                continue
            if field == "caption":
                caption = row.setdefault("caption", {})
                caption["text"] = item.text()
                self._captions_edited = True
            else:
                row[field] = item.text()
            break
        self.edited.emit({scene_id: {field: item.text()}})

    def captions_edited(self) -> bool:
        return bool(self._captions_edited)

    def caption_rows(self) -> List[Dict]:
        out: List[Dict] = []
        for row in self._rows:
            cap = row.get("caption") or {}
            text = str(cap.get("text") or "").strip()
            if not text:
                continue
            start = cap.get("start") if cap.get("start") is not None else row.get("start", 0.0)
            end = cap.get("end") if cap.get("end") is not None else row.get("end", 0.0)
            out.append({"text": text, "start": float(start or 0.0), "end": float(end or 0.0)})
        return out

    def clear(self) -> None:
        self._loading = True
        self._captions_edited = False
        self.table.setRowCount(0)
        self._rows = []
        self._loading = False


class CollapsiblePrompt(QWidget):
    """The professional prompt preview: collapsible, editable, regenerable."""

    def __init__(self, parent=None):
        super().__init__(parent)
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        header = QHBoxLayout()
        self.toggle = QPushButton("▸ Professional Motion Prompt")
        self.toggle.setCheckable(True)
        self.toggle.setToolTip("Show or hide the automatically generated prompt")
        self.toggle.toggled.connect(self._set_expanded)
        header.addWidget(self.toggle)
        header.addStretch(1)
        self.copy_button = QPushButton("Copy")
        self.copy_button.clicked.connect(self.copy)
        self.reset_button = QPushButton("Regenerate from plan")
        header.addWidget(self.copy_button)
        header.addWidget(self.reset_button)
        box.addLayout(header)
        self.editor = QPlainTextEdit()
        self.editor.setPlaceholderText(
            "The professional prompt is generated automatically from the approved scene plan "
            "(Analyze & Create Plan). Editing it is optional.")
        self.editor.setMinimumHeight(140)
        self.editor.setVisible(False)
        box.addWidget(self.editor)
        self.detected_settings_label = QLabel("")
        self.detected_settings_label.setObjectName("Muted")
        self.detected_settings_label.setWordWrap(True)
        self.detected_settings_label.setVisible(False)
        box.addWidget(self.detected_settings_label)
        self.editor.textChanged.connect(self._update_detected_banner)

    def _update_detected_banner(self) -> None:
        from core.prompt_settings import format_detected_banner, parse_prompt_settings

        detection = parse_prompt_settings(self.editor.toPlainText())
        banner = format_detected_banner(detection)
        self.detected_settings_label.setText(banner)
        self.detected_settings_label.setVisible(bool(banner))

    def _set_expanded(self, expanded: bool) -> None:
        self.editor.setVisible(expanded)
        self.toggle.setText(("▾ " if expanded else "▸ ") + "Professional Motion Prompt")

    def set_text(self, text: str) -> None:
        self.editor.setPlainText(text or "")
        self.toggle.setText(f"{'▾' if self.editor.isVisible() else '▸'} "
                            f"Professional Motion Prompt ({len(text or '')} chars)")

    def text(self) -> str:
        return self.editor.toPlainText()

    def copy(self) -> None:
        from PySide6.QtWidgets import QApplication

        QApplication.clipboard().setText(self.editor.toPlainText())


class TranscriptEditor(QWidget):
    """Transcript + editable segments (text and timing correction before generation)."""

    corrected = Signal(dict)          # {segment index: {"text": ..., "start": ..., "end": ...}}
    export_captions_requested = Signal(str)  # "srt" | "vtt" | "txt"

    def __init__(self, parent=None):
        super().__init__(parent)
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        self.language = QLabel("Language: -")
        self.language.setObjectName("Muted")
        self.transcript = QPlainTextEdit()
        self.transcript.setReadOnly(True)
        self.transcript.setMinimumHeight(70)
        self.transcript.setMaximumHeight(110)
        self.segments = QPlainTextEdit()
        self.segments.setPlaceholderText(
            "Segments (one per line: start-end | text). You can edit both timestamps and text; "
            "the spoken language and script stay as transcribed unless you change them.")
        self.segments.setMinimumHeight(90)
        self.export_srt_button = QPushButton("Export SRT…")
        self.export_srt_button.setEnabled(False)
        self.export_srt_button.setToolTip("Export editable captions as a SubRip (.srt) subtitle file")
        self.export_srt_button.clicked.connect(lambda: self.export_captions_requested.emit("srt"))
        self.export_vtt_button = QPushButton("Export VTT…")
        self.export_vtt_button.setEnabled(False)
        self.export_vtt_button.setToolTip("Export editable captions as a WebVTT (.vtt) subtitle file")
        self.export_vtt_button.clicked.connect(lambda: self.export_captions_requested.emit("vtt"))
        self.export_txt_button = QPushButton("Export TXT…")
        self.export_txt_button.setEnabled(False)
        self.export_txt_button.setToolTip("Export editable captions as plain text (.txt)")
        self.export_txt_button.clicked.connect(lambda: self.export_captions_requested.emit("txt"))
        self.apply_button = QPushButton("Apply transcript corrections")
        self.apply_button.setEnabled(False)
        self.export_status = QLabel("")
        self.export_status.setObjectName("Muted")
        self.export_status.setWordWrap(True)
        self._segments: List[Dict] = []
        self._captions: List[Dict] = []
        self._loading = False
        self._dirty = False
        self.segments.textChanged.connect(self._on_segments_changed)
        self.apply_button.clicked.connect(self._apply)
        box.addWidget(self.language)
        box.addWidget(self.transcript)
        box.addWidget(self.segments)
        row = FlowLayout(hspacing=6, vspacing=6)
        row.addWidget(self.export_srt_button)
        row.addWidget(self.export_vtt_button)
        row.addWidget(self.export_txt_button)
        row.addWidget(self.apply_button)
        box.addLayout(row)
        box.addWidget(self.export_status)

    def _on_segments_changed(self) -> None:
        if not self._loading:
            self._dirty = True
        has_rows = bool(self.parse_segments() or self._captions)
        self.apply_button.setEnabled(bool(self._segments or self.parse_segments()))
        for btn in (self.export_srt_button, self.export_vtt_button, self.export_txt_button):
            btn.setEnabled(has_rows)

    def is_dirty(self) -> bool:
        return bool(self._dirty)

    def set_export_status(self, message: str) -> None:
        self.export_status.setText(str(message or ""))

    def parse_segments(self) -> List[Dict]:
        """Parse lines currently displayed in the segment editor without altering text/timing."""
        rows: List[Dict] = []
        for line in self.segments.toPlainText().splitlines():
            if "|" not in line:
                continue
            timing_part, text_part = line.split("|", 1)
            text = text_part.strip()
            if not text:
                continue
            start, end = 0.0, 0.05
            if "-" in timing_part:
                s_raw, e_raw = timing_part.split("-", 1)
                try:
                    start = max(0.0, float(s_raw.strip()))
                    end = max(start + 0.05, float(e_raw.strip()))
                except ValueError:
                    start, end = 0.0, 0.05
            rows.append({"text": text, "start": round(start, 3), "end": round(end, 3)})
        return rows

    def export_rows(self) -> List[Dict]:
        """Current edited caption rows as displayed in the editor."""
        parsed = self.parse_segments()
        if parsed:
            return parsed
        return list(self._captions)

    def set_transcription(self, transcription: Dict, captions: List[Dict] = ()) -> None:
        self._loading = True
        try:
            self._segments = list((transcription or {}).get("segments") or [])
            self._captions = list(captions or [])
            language = (transcription or {}).get("language_name") or (transcription or {}).get("language")
            self.language.setText(
                f"Language: {language or '-'} · "
                f"{len(self._segments)} segment(s) · {len(self._captions)} caption line(s)"
            )
            self.transcript.setPlainText(str((transcription or {}).get("transcript") or ""))
            self.segments.setPlainText("\n".join(
                f"{float(s.get('start', 0)):.2f}-{float(s.get('end', 0)):.2f} | {s.get('text', '')}"
                for s in self._segments
            ))
            self._dirty = False
            self.export_status.setText("")
            has_rows = bool(self._captions or self._segments)
            self.apply_button.setEnabled(bool(self._segments))
            for btn in (self.export_srt_button, self.export_vtt_button, self.export_txt_button):
                btn.setEnabled(has_rows)
        finally:
            self._loading = False

    def _apply(self) -> None:
        corrections: Dict[str, Dict] = {}
        lines = self.segments.toPlainText().splitlines()
        for index, line in enumerate(lines):
            if "|" not in line:
                continue
            timing_part, text_part = line.split("|", 1)
            text = text_part.strip()
            if not text:
                continue
            entry: Dict[str, object] = {"text": text}
            if "-" in timing_part:
                s_raw, e_raw = timing_part.split("-", 1)
                try:
                    start = max(0.0, float(s_raw.strip()))
                    end = max(start + 0.05, float(e_raw.strip()))
                    entry["start"] = round(start, 3)
                    entry["end"] = round(end, 3)
                except ValueError:
                    pass
            corrections[str(index)] = entry
        self.corrected.emit(corrections)


class StageStepper(QWidget):
    """Stage-by-stage progress with percent and message."""

    STAGES = (("preparing", "Media"), ("transcribing", "Speech"), ("understanding", "Video"),
              ("planning", "Plan"), ("prompt", "Prompt"), ("generating", "Generate"),
              ("validating", "Validate"), ("ready", "Ready"))

    def __init__(self, parent=None):
        super().__init__(parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(4)
        chips = FlowLayout(hspacing=6, vspacing=6)
        self._labels: Dict[str, QLabel] = {}
        for stage, label in self.STAGES:
            widget = QLabel(label)
            widget.setObjectName("Chip")
            widget.setAlignment(Qt.AlignCenter)
            widget.setToolTip(f"Stage: {stage}")
            self._labels[stage] = widget
            chips.addWidget(widget)
        outer.addLayout(chips)
        self.message = QLabel("No run yet")
        self.message.setObjectName("Muted")
        self.message.setWordWrap(True)
        outer.addWidget(self.message)

    def set_stage(self, stage: str, message: str = "", percent: int = 0) -> None:
        order = [s for s, _label in self.STAGES]
        current = order.index(stage) if stage in order else -1
        for index, (key, _label) in enumerate(self.STAGES):
            widget = self._labels[key]
            state = "done" if index < current else ("active" if index == current else "idle")
            widget.setProperty("stage_state", state)
            if key == "planning" and stage == "generating" and current >= 0:
                widget.setProperty("stage_state", "done")
            widget.style().unpolish(widget)
            widget.style().polish(widget)
        text = stage.replace("_", " ").title()
        self.message.setText(f"{text} · {percent}% · {message}" if message else f"{text} · {percent}%")

    def reset(self) -> None:
        for widget in self._labels.values():
            widget.setProperty("stage_state", "idle")
            widget.style().unpolish(widget)
            widget.style().polish(widget)
        self.message.setText("No run yet")


class PlanSummary(QWidget):
    """Compact text summary of the analysis (media, language, faces, prompt)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        self.text = QLabel("Analyze the upload to see the media details and the scene plan.")
        self.text.setObjectName("Muted")
        self.text.setWordWrap(True)
        box.addWidget(self.text)

    def set_lines(self, lines: List[str]) -> None:
        self.text.setText("\n".join(lines) if lines else "")
