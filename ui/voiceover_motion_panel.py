"""Dedicated Voiceover to Motion workspace panel.

The panel owns the whole video + voiceover workflow so the prompt-based AI
Assistant stays a separate feature:

    uploads (video / voiceover) → audits → Analyze & Create Plan
        → editable scene plan + transcript + professional prompt
        → generation options → Generate Motion → pipeline progress

The panel is UI only: media inspection, transcription, planning and generation
run in :class:`workers.voiceover_motion_worker.VoiceoverMotionWorker` so the
window stays responsive.  All file access is delegated to the main window.
"""
from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtWidgets import (
    QBoxLayout,
    QComboBox,
    QFileDialog,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from config.settings import SUPPORTED_AUDIO_EXTENSIONS, SUPPORTED_VIDEO_EXTENSIONS
from core.voiceover_options import (
    CAPTION_PRESET_NAMES,
    GenerationOptions,
    caption_preset,
    default_options,
)
from ui.generation_progress import GenerationProgress
from ui.settings_layout import FlowLayout, install_wheel_guard
from ui.voiceover_widgets import (
    AUDIO_FILTER,
    MEDIA_FILTER,
    VIDEO_FILTER,
    CollapsiblePrompt,
    GenerationOptionsBox,
    MediaSlot,
    PlanSummary,
    PlanTable,
    StageStepper,
    TranscriptEditor,
)


class VoiceoverMotionPanel(QWidget):
    """Voiceover / video → editable plan → animated motion graphics."""

    #: (video path, voiceover path) changed by the user
    media_changed = Signal(str, str)
    generate_requested = Signal(str, str)     # project name, prompt override ("" = automatic)
    cancel_requested = Signal()
    retry_requested = Signal()
    settings_requested = Signal()             # AI (fallback) settings
    transcript_corrected = Signal(dict)
    options_changed = Signal(object)          # GenerationOptions
    open_output_requested = Signal()
    preview_requested = Signal()
    render_video_requested = Signal()
    assets_requested = Signal()
    export_captions_requested = Signal(str)   # "srt" | "vtt" | "txt"

    def __init__(self, parent=None):
        super().__init__(parent)
        from core.ai.style_presets import BUILTIN_PRESETS
        self.video_path = ""
        self.voiceover_path = ""
        self._plan_rows: List[Dict] = []
        self._project_captions_available: bool = False
        self._builder = None          # kept so the prompt can be regenerated from the plan
        self._run_started_at: float = 0.0
        self._elapsed_timer = QTimer(self)
        self._elapsed_timer.setInterval(500)
        self._elapsed_timer.timeout.connect(self._tick_elapsed)
        self._generation_ready = True
        self._generation_block_reason = ""

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        body = QWidget()
        root = QVBoxLayout(body)
        root.setContentsMargins(12, 8, 12, 8)
        root.setSpacing(8)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

        header = FlowLayout(hspacing=8, vspacing=4)
        title = QLabel("V&M")
        title.setObjectName("DialogTitle")
        header.addWidget(title)
        self.ai_settings_button = QPushButton("Global AI Settings…")
        self.ai_settings_button.setObjectName("GhostButton")
        self.ai_settings_button.setCursor(Qt.PointingHandCursor)
        self.ai_settings_button.setToolTip("Configure the global AI provider and Local Whisper")
        self.ai_settings_button.clicked.connect(self.settings_requested.emit)
        header.addWidget(self.ai_settings_button)
        root.addLayout(header)
        subtitle = QLabel("Voiceover & video to motion graphics · no prompt required")
        subtitle.setObjectName("Muted")
        subtitle.setWordWrap(True)
        root.addWidget(subtitle)



        # -- uploads ---------------------------------------------------
        self._uploads_layout = QBoxLayout(QBoxLayout.TopToBottom)
        self._uploads_layout.setSpacing(6)
        self.video_slot = MediaSlot("Video", "Drop the video here (or browse). It may contain its "
                                    "own narration, or pair it with a separate voiceover.", 
                                    SUPPORTED_VIDEO_EXTENSIONS)
        self.video_slot.dropped.connect(lambda path: self.set_media(video=path))
        self.video_slot.browse_requested.connect(lambda: self._browse("video"))
        self.audio_slot = MediaSlot("Voiceover", "Drop the voiceover audio here. Optional when the "
                                   "video already contains the narration.",
                                   SUPPORTED_AUDIO_EXTENSIONS)
        self.audio_slot.dropped.connect(lambda path: self.set_media(voiceover=path))
        self.audio_slot.browse_requested.connect(lambda: self._browse("voiceover"))
        self._uploads_layout.addWidget(self.video_slot, 1)
        self._uploads_layout.addWidget(self.audio_slot, 1)
        root.addLayout(self._uploads_layout)

        self.media_summary = PlanSummary()
        root.addWidget(self.media_summary)

        actions = QHBoxLayout()
        self.output_dir = QLineEdit()
        self.output_dir.setPlaceholderText("Output folder for the generated project…")
        self.output_dir.setMinimumWidth(180)
        self.choose_output = QPushButton("Choose…")
        self.choose_output.clicked.connect(self._choose_output)
        actions.addWidget(self.output_dir, 1)
        actions.addWidget(self.choose_output)
        root.addLayout(actions)

        # -- options ---------------------------------------------------
        options_box = QGroupBox("Generation Options (independent)")
        options_layout = QVBoxLayout(options_box)
        self.options_box = GenerationOptionsBox(default_options())
        self.options_box.changed.connect(self._on_options_changed)
        options_layout.addWidget(self.options_box)
        caption_row = FlowLayout(hspacing=8, vspacing=6)
        caption_row.addWidget(QLabel("Caption design"))
        self.caption_combo = QComboBox()
        self.caption_combo.addItems(CAPTION_PRESET_NAMES)
        self.caption_combo.currentTextChanged.connect(self._on_caption_changed)
        caption_row.addWidget(self.caption_combo)
        caption_row.addWidget(QLabel("Motion graphics style"))
        self.motion_style_combo = QComboBox()
        self.motion_style_combo.addItems([preset.name for preset in BUILTIN_PRESETS])
        self.motion_style_combo.currentTextChanged.connect(self._on_caption_changed)
        caption_row.addWidget(self.motion_style_combo)
        self.assets_button = QPushButton("Assets…")
        self.assets_button.setToolTip("Uploaded assets used when 'Use Uploaded Assets' is on")
        self.assets_button.clicked.connect(self.assets_requested.emit)
        caption_row.addWidget(self.assets_button)
        self.export_captions_button = QPushButton("Export Captions ▾")
        self.export_captions_button.setToolTip("Export edited captions as SRT, VTT, or TXT (UTF-8)")
        self.export_captions_button.setEnabled(False)
        export_menu = QMenu(self.export_captions_button)
        export_menu.addAction("SubRip (.srt)…", lambda: self.export_captions_requested.emit("srt"))
        export_menu.addAction("WebVTT (.vtt)…", lambda: self.export_captions_requested.emit("vtt"))
        export_menu.addAction("Plain Text (.txt)…", lambda: self.export_captions_requested.emit("txt"))
        self.export_captions_button.setMenu(export_menu)
        caption_row.addWidget(self.export_captions_button)
        options_layout.addLayout(caption_row)
        root.addWidget(options_box)

        # -- analysis results ------------------------------------------
        self.transcript = TranscriptEditor()
        self.transcript.corrected.connect(self.transcript_corrected.emit)
        self.transcript.export_captions_requested.connect(self.export_captions_requested.emit)
        self.transcript.segments.textChanged.connect(self._sync_buttons)
        root.addWidget(self.transcript)

        plan_box = QGroupBox("Scene Plan (editable)")
        plan_layout = QVBoxLayout(plan_box)
        self.plan_table = PlanTable()
        self.plan_table.setMinimumHeight(130)
        self.plan_table.edited.connect(lambda _e: self._sync_buttons())
        plan_layout.addWidget(self.plan_table)
        root.addWidget(plan_box)

        self.prompt_box = CollapsiblePrompt()
        self.prompt_box.reset_button.clicked.connect(self._regenerate_prompt)
        root.addWidget(self.prompt_box)

        # -- generation ------------------------------------------------
        controls = FlowLayout(hspacing=6, vspacing=6)
        self.name = QLineEdit("Voiceover Motion")
        self.name.setPlaceholderText("New project name")
        self.name.setMinimumWidth(140)
        self.name.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.generate_button = QPushButton("Generate")
        self.generate_button.setObjectName("PrimaryButton")
        self.generate_button.setToolTip("Automatically transcribe, analyze, plan, generate and compose the video")
        self.generate_button.clicked.connect(self._emit_generate)
        self.retry_button = QPushButton("Retry")
        self.retry_button.setEnabled(False)
        self.retry_button.clicked.connect(self.retry_requested.emit)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self.cancel_requested.emit)
        self.open_button = QPushButton("Open output")
        self.open_button.setEnabled(False)
        self.open_button.clicked.connect(self.open_output_requested.emit)
        self.preview_button = QPushButton("Preview")
        self.preview_button.setToolTip("Show and play the layered composition in Preview")
        self.preview_button.setEnabled(False)
        self.preview_button.clicked.connect(self.preview_requested.emit)
        self.render_video_button = QPushButton("Render MP4…")
        self.render_video_button.setToolTip("Render the generated composition with final audio to MP4")
        self.render_video_button.setEnabled(False)
        self.render_video_button.clicked.connect(self.render_video_requested.emit)
        controls.addWidget(QLabel("Project name:"))
        controls.addWidget(self.name)
        controls.addWidget(self.generate_button)
        controls.addWidget(self.retry_button)
        controls.addWidget(self.cancel_button)
        controls.addWidget(self.open_button)
        controls.addWidget(self.preview_button)
        controls.addWidget(self.render_video_button)
        root.addLayout(controls)

        self.stepper = StageStepper()
        root.addWidget(self.stepper)
        self.progress = GenerationProgress()
        self.progress.cancel_button.clicked.connect(self.cancel_requested.emit)
        self.progress.retry_button.clicked.connect(self.retry_requested.emit)
        root.addWidget(self.progress)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setPlaceholderText("Pipeline stages, warnings and errors appear here.")
        self.log.setMinimumHeight(80)
        self.log.setMaximumHeight(200)
        root.addWidget(self.log)

        install_wheel_guard(self)
        self._sync_buttons()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        direction = QBoxLayout.LeftToRight if self.width() >= 580 else QBoxLayout.TopToBottom
        if self._uploads_layout.direction() != direction:
            self._uploads_layout.setDirection(direction)

    # ------------------------------------------------------------------
    # Media
    # ------------------------------------------------------------------
    def _browse(self, kind: str) -> None:
        title = "Select video" if kind == "video" else "Select voiceover audio"
        media_filter = VIDEO_FILTER if kind == "video" else AUDIO_FILTER
        path, _ = QFileDialog.getOpenFileName(self, title, "", media_filter)
        if path:
            self.set_media(video=path) if kind == "video" else self.set_media(voiceover=path)

    def _choose_output(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Choose the output folder",
                                                  str(Path.home()))
        if folder:
            self.output_dir.setText(folder)

    def set_media(self, video: Optional[str] = None, voiceover: Optional[str] = None) -> None:
        if video is not None:
            self.video_path = str(video or "")
            self.video_slot.set_file(self.video_path)
        if voiceover is not None:
            self.voiceover_path = str(voiceover or "")
            self.audio_slot.set_file(self.voiceover_path)
        self._sync_buttons()
        self.media_changed.emit(self.video_path, self.voiceover_path)

    def set_media_details(self, video: Dict = None, voiceover: Dict = None) -> None:
        video = video or {}
        voiceover = voiceover or {}
        if video:
            self.video_slot.set_file(video.get("path", self.video_path), video.get("detail", ""))
        if voiceover:
            self.audio_slot.set_file(voiceover.get("path", self.voiceover_path),
                                     voiceover.get("detail", ""))
        lines = []
        if video.get("detail"):
            lines.append("Video · " + video["detail"])
        if voiceover.get("detail"):
            lines.append("Voiceover · " + voiceover["detail"])
        if not lines:
            lines = ["Upload a video, add a voiceover if needed, then press Generate."]
        self.media_summary.set_lines(lines)

    def set_video_thumbnail(self, pixmap) -> None:
        self.video_slot.set_thumbnail(pixmap)

    def media_paths(self) -> tuple:
        return self.video_path, self.voiceover_path

    # ------------------------------------------------------------------
    # Options
    # ------------------------------------------------------------------
    def options(self) -> GenerationOptions:
        return self.options_box.options()

    def set_options(self, options: GenerationOptions) -> None:
        """Apply options programmatically (no change signal, buttons still update)."""
        self.options_box.set_options(options)
        self.options_box.emit_change()
        self._sync_buttons()

    def caption_design(self) -> str:
        return self.caption_combo.currentText() or CAPTION_PRESET_NAMES[0]

    def motion_style(self) -> str:
        return self.motion_style_combo.currentText()

    def set_caption_design(self, name: str) -> None:
        index = self.caption_combo.findText(name)
        if index >= 0:
            self.caption_combo.blockSignals(True)
            self.caption_combo.setCurrentIndex(index)
            self.caption_combo.blockSignals(False)

    def _on_options_changed(self, options: GenerationOptions) -> None:
        self._sync_buttons()
        self.options_changed.emit(options)

    def _on_caption_changed(self, _name: str = "") -> None:
        self._sync_buttons()
        self.options_changed.emit(self.options())

    def output_folder(self) -> str:
        return self.output_dir.text().strip()

    def set_output_folder(self, folder: str) -> None:
        self.output_dir.setText(str(folder or ""))

    # ------------------------------------------------------------------
    # Analysis results
    # ------------------------------------------------------------------
    def set_transcription(self, transcription: Dict, captions: List[Dict] = ()) -> None:
        self.transcript.set_transcription(transcription, captions)
        self._sync_buttons()

    def set_project_captions_available(self, available: bool) -> None:
        self._project_captions_available = bool(available)
        self._sync_buttons()

    def set_plan(self, rows: List[Dict], builder=None) -> None:
        self._plan_rows = list(rows or [])
        self._builder = builder
        self.plan_table.set_plan(self._plan_rows)
        if self._plan_rows:
            lines = [f"Plan · {len(self._plan_rows)} scene(s) · captions "
                     f"{sum(1 for r in self._plan_rows if (r.get('caption') or {}).get('text'))}"
                     " line(s)"]
            if builder is not None:
                lines.extend(getattr(builder, "summary_lines", lambda: [])())
            current = self.media_summary.text.text().splitlines()
            self.media_summary.set_lines(list(dict.fromkeys(lines + current)))
        self._sync_buttons()

    def set_prompt(self, prompt: str) -> None:
        self.prompt_box.set_text(prompt)
        self._sync_buttons()

    def prompt_text(self) -> str:
        return self.prompt_box.text()

    def plan_edits(self) -> Dict[str, Dict]:
        """Non-destructive edits made in the plan table (concept/graphic/etc.)."""
        return {}

    def _regenerate_prompt(self) -> None:
        builder = self._builder
        if builder is None:
            self.append_log("The prompt is generated automatically by Analyze & Create Plan.")
            return
        try:
            self.prompt_box.set_text(builder())
            self.append_log("Professional prompt regenerated from the current plan.")
        except Exception as exc:  # noqa: BLE001 - reported, not hidden
            self.append_log(f"Prompt could not be regenerated: {exc}")

    # ------------------------------------------------------------------
    def _emit_generate(self) -> None:
        self.generate_requested.emit(self.name.text().strip() or "Voiceover Motion",
                                     self.prompt_box.text())

    # ------------------------------------------------------------------
    # Run state
    # ------------------------------------------------------------------
    def _sync_buttons(self) -> None:
        busy = self.cancel_button.isEnabled()
        has_media = bool(self.video_path or self.voiceover_path)
        options = self.options()
        has_video = bool(self.video_path)
        self.generate_button.setEnabled(has_video and self._generation_ready and
                                       options.any_output() and not busy)
        self.retry_button.setEnabled(has_media and not busy and
                                     self.retry_button.property("can_retry") is True)
        has_captions = bool(
            self.transcript.export_rows()
            or self.plan_table.caption_rows()
            or self._project_captions_available
        )
        self.export_captions_button.setEnabled(has_captions and not busy)
        self.generate_button.setToolTip(
            options.blocked() or self._generation_block_reason or
            "Automatically generate the motion-graphics video")

    def set_generation_ready(self, ready: bool, reason: str = "") -> None:
        self._generation_ready = bool(ready)
        self._generation_block_reason = str(reason or "")
        self._sync_buttons()

    def _tick_elapsed(self) -> None:
        if self._run_started_at <= 0:
            return
        import time as _time

        elapsed = _time.perf_counter() - self._run_started_at
        current = self.progress.label.text().split(" · Elapsed:", 1)[0]
        self.progress.set_status(f"{current} · Elapsed: {elapsed:.1f}s")

    def set_running(self, stage: str = "preparing", message: str = "Starting…") -> None:
        import time as _time

        self._run_started_at = _time.perf_counter()
        self.cancel_button.setEnabled(True)
        self.retry_button.setProperty("can_retry", False)
        self.progress.bar.setRange(0, 0)
        self.progress.set_running(message)
        self.progress.cancel_button.setVisible(False)
        self._elapsed_timer.start()
        self.stepper.set_stage(stage, message, 0)
        self._sync_buttons()
        self.append_log(f"[{stage}] {message}")

    def set_stage(self, stage: str, message: str, percent: int) -> None:
        import time as _time

        if 0 < percent <= 100:
            self.progress.bar.setRange(0, 100)
            self.progress.bar.setValue(int(percent))
        else:
            self.progress.bar.setRange(0, 0)
        elapsed_suffix = ""
        if self._run_started_at > 0:
            elapsed_suffix = f" · Elapsed: {_time.perf_counter() - self._run_started_at:.1f}s"
        self.progress.set_status(f"{message}{elapsed_suffix}")
        self.stepper.set_stage(stage, message, percent)
        self.append_log(f"[{stage}] {message}")

    def set_error(self, stage: str, message: str, hint: str = "") -> None:
        self._elapsed_timer.stop()
        self.cancel_button.setEnabled(False)
        self.progress.set_error(f"{stage.replace('_', ' ').title()} failed · {message}")
        self.progress.retry_button.setVisible(False)
        self.stepper.set_stage(stage, message, 0)
        self.append_log(f"ERROR [{stage}] {message}")
        if hint:
            self.append_log(f"  → {hint}")
        self.retry_button.setProperty("can_retry", True)
        self._sync_buttons()

    def set_cancelled(self) -> None:
        self._elapsed_timer.stop()
        self.cancel_button.setEnabled(False)
        self.progress.set_finished("Cancelled · completed stages are kept")
        self.stepper.set_stage("planning", "Cancelled", 0)
        self.append_log("Cancelled.")
        self._sync_buttons()

    def set_finished(self, message: str = "Ready for preview") -> None:
        self._elapsed_timer.stop()
        self.cancel_button.setEnabled(False)
        self.progress.set_finished(message)
        self.open_button.setEnabled(True)
        self.preview_button.setEnabled(True)
        self.render_video_button.setEnabled(True)
        self._sync_buttons()

    def set_result(self, lines: List[str], warnings: List[str] = ()) -> None:
        for line in lines:
            self.append_log(line)
        for warning in warnings:
            self.append_log(f"Note: {warning}")

    def append_log(self, message: str) -> None:
        self.log.appendPlainText(message)

    def clear_log(self) -> None:
        self.log.clear()

    # ------------------------------------------------------------------
    def restore(self, state: Dict) -> None:
        """Restore persisted options / caption design / output folder."""
        if not isinstance(state, dict):
            return
        if isinstance(state.get("options"), dict):
            self.set_options(GenerationOptions.from_dict(state["options"]))
        if state.get("caption_design"):
            self.set_caption_design(str(state["caption_design"]))
        if state.get("output_dir"):
            self.set_output_folder(str(state["output_dir"]))


def describe_options(options: GenerationOptions, preset_name: str = "") -> List[str]:
    """Short, user-facing status of the option set (used by tests and logs)."""
    lines = list(options.summary_lines())
    if preset_name:
        preset = caption_preset(preset_name)
        lines.append(f"Caption design: {preset.name} · {preset.description}")
    return lines


__all__ = ["VoiceoverMotionPanel", "describe_options", "MEDIA_FILTER"]
