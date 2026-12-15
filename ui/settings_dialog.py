"""Settings dialog: FFmpeg paths, encoder capabilities, output defaults, system info."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from config.settings import PREVIEW_QUALITY_LABELS, AppSettings
from ui.settings_layout import install_wheel_guard, make_scrollable
from utils.ffmpeg_utils import FfmpegInfo, detect_ffmpeg
from utils.logger import log_file_path
from utils.system_info import collect_system_info


class SettingsDialog(QDialog):
    def __init__(self, settings: AppSettings, ffmpeg_info: FfmpegInfo, parent=None, hardware=None):
        super().__init__(parent)
        self.setWindowTitle("motionaryAI Settings")
        self.setMinimumWidth(880)
        self.settings = settings
        self.ff = ffmpeg_info
        self._hardware = hardware
        self._build()
        self._load()
        self._show_capabilities()
        self._show_hardware()

    # ------------------------------------------------------------------
    def _build(self) -> None:
        # Scrollable body + fixed footer: a small screen or 150% display scaling
        # must never push the Save/Cancel row off-screen.
        body = QWidget()
        root = QVBoxLayout(body)
        root.setContentsMargins(22, 20, 22, 10)
        root.setSpacing(12)
        title = QLabel("Settings")
        title.setObjectName("DialogTitle")
        root.addWidget(title)

        # -- settings navigation ---------------------------------------
        # Each entry is one settings section; the pages are stacked below.
        self.section_list = QListWidget()
        self.section_list = QListWidget()
        self.section_list.setMinimumWidth(160)
        self.section_list.setMaximumWidth(230)
        self.section_list.setFocusPolicy(Qt.NoFocus)
        self.section_list.setToolTip("Settings sections")
        self.pages = QStackedWidget()
        # Pages must be able to shrink: long help text wraps instead of forcing a
        # horizontal scrollbar across the whole dialog.
        self.pages.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.pages.setMinimumWidth(420)

        def add_section(title: str, widget: QWidget) -> None:
            self.section_list.addItem(title)
            page = QWidget()
            page.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
            page_layout = QVBoxLayout(page)
            page_layout.setContentsMargins(0, 0, 0, 0)
            page_layout.setSpacing(12)
            page_layout.addWidget(widget)
            self.pages.addWidget(page)

        def section_box(title: str) -> tuple:
            box = QGroupBox(title)
            holder = QWidget()
            holder_layout = QVBoxLayout(holder)
            holder_layout.setContentsMargins(0, 0, 0, 0)
            holder_layout.addWidget(box)
            add_section(title, holder)
            return box, QFormLayout(box)

        ff_box, ff_form = section_box("FFmpeg")
        self.ffmpeg_edit = QLineEdit()
        self.ffprobe_edit = QLineEdit()
        ff_form.addRow("ffmpeg.exe", self._path_row(self.ffmpeg_edit, "ffmpeg"))
        ff_form.addRow("ffprobe.exe", self._path_row(self.ffprobe_edit, "ffprobe"))
        row = QHBoxLayout()
        self.detect_btn = QPushButton("Auto-detect")
        self.detect_btn.clicked.connect(self._redetect)
        row.addWidget(self.detect_btn)
        row.addStretch(1)
        self.caps_label = QLabel()
        self.caps_label.setObjectName("Muted")
        self.caps_label.setWordWrap(True)
        row.addWidget(self.caps_label, 3)
        ff_form.addRow(row)

        render_box, render_form = section_box("Rendering")
        self.output_edit = QLineEdit()
        render_form.addRow("Default output folder", self._path_row(self.output_edit, "dir"))
        self.nvenc_check = QCheckBox("Prefer NVIDIA NVENC for encoding when available")
        render_form.addRow(self.nvenc_check)
        self.channel_combo = QComboBox()
        self.channel_combo.addItem("Bundled Playwright Chromium", "")
        self.channel_combo.addItem("Installed Google Chrome", "chrome")
        self.channel_combo.addItem("Installed Microsoft Edge", "msedge")
        render_form.addRow("Browser for rendering", self.channel_combo)
        self.mode_combo = QComboBox()
        for m in ("Draft", "Balanced", "High Quality"):
            self.mode_combo.addItem(m, m)
        render_form.addRow("Performance mode", self.mode_combo)
        self.hw_encoder_check = QCheckBox("Use a verified hardware encoder (AMF / NVENC / Quick Sync)")
        self.hw_encoder_check.setToolTip(
            "Only encoders that passed a real test encode are used; otherwise libx264.")
        render_form.addRow(self.hw_encoder_check)
        self.encoder_combo = QComboBox()
        self.encoder_combo.addItem("Automatic", "auto")
        self.encoder_combo.addItem("CPU only (libx264 / libx265)", "cpu")
        for name in ("h264_amf", "hevc_amf", "h264_nvenc", "hevc_nvenc", "h264_qsv", "hevc_qsv"):
            self.encoder_combo.addItem(name, name)
        self.encoder_combo.setToolTip("Manual override; unusable encoders fall back to CPU.")
        render_form.addRow("Encoder override", self.encoder_combo)
        import os as _os

        self.threads_spin = QSpinBox()
        self.threads_spin.setRange(0, 64)
        self.threads_spin.setSpecialValueText("Auto")
        self.threads_spin.setToolTip(
            f"libx264/libx265 threads (Auto = cores − 1 = {max(1, (_os.cpu_count() or 1) - 1)})")
        render_form.addRow("CPU encoder threads", self.threads_spin)
        self.gpu_check = QCheckBox("Let Chromium use the GPU for rendering (only when verified)")
        self.gpu_check.setToolTip(
            "Off by default on integrated graphics: software compositing is usually faster "
            "for deterministic frame capture. Enable only if the probe reports a working GPU.")
        render_form.addRow(self.gpu_check)

        # -- Preview ---------------------------------------------------
        preview_box, preview_form = section_box("Preview")
        self.preview_zoom_combo = QComboBox()
        for label, mode in (("Fit — whole canvas", "fit"), ("Fill — crop viewport", "fill"),
                            ("100%", "100"), ("50%", "50"), ("25%", "25"),
                            ("Custom zoom", "custom")):
            self.preview_zoom_combo.addItem(label, mode)
        preview_form.addRow("Preview scale", self.preview_zoom_combo)
        self.preview_quality_combo = QComboBox()
        for label in PREVIEW_QUALITY_LABELS:
            self.preview_quality_combo.addItem(label, label)
        self.preview_quality_combo.setToolTip(
            "Preview render quality only. The project canvas and the export never change.")
        preview_form.addRow("Preview quality", self.preview_quality_combo)
        self.preview_info = QLabel(
            "The live preview uses the project canvas as its coordinate system. Preview "
            "quality only changes the raster; frame timing stays exact.")
        self.preview_info.setObjectName("Muted")
        self.preview_info.setWordWrap(True)
        preview_box.layout().addWidget(self.preview_info)

        # -- Motion Graphics Rules -------------------------------------
        rules_box = QGroupBox("Motion Graphics Rules")
        rules_layout = QVBoxLayout(rules_box)
        self.rules_state = QLabel()
        self.rules_state.setWordWrap(True)
        rules_layout.addWidget(self.rules_state)
        rules_help = QLabel(
            "Creative rules control the style, palette, references and presets of generated "
            "motion graphics. They are edited in AI Assistant → Motion Graphics Rules…")
        rules_help.setObjectName("Muted")
        rules_help.setWordWrap(True)
        rules_layout.addWidget(rules_help)
        self.rules_open_btn = QPushButton("Open Motion Graphics Rules…")
        self.rules_open_btn.setObjectName("GhostButton")
        self.rules_open_btn.clicked.connect(self._open_motion_rules)
        rules_row = QHBoxLayout()
        rules_row.addWidget(self.rules_open_btn)
        rules_row.addStretch(1)
        rules_layout.addLayout(rules_row)
        add_section("Motion Graphics Rules", rules_box)

        # -- Editable Scene Objects (separate setting) -----------------
        editable_box = QGroupBox("Editable Scene Objects")
        editable_layout = QVBoxLayout(editable_box)
        self.editable_objects_check = QCheckBox(
            "Generate motion graphics as individually editable scene objects")
        self.editable_objects_check.setStyleSheet("font-weight: 700; font-size: 14px;")
        self.editable_objects_check.toggled.connect(self._editable_objects_toggled)
        editable_layout.addWidget(self.editable_objects_check)
        self.editable_objects_state = QLabel()
        self.editable_objects_state.setObjectName("Muted")
        self.editable_objects_state.setWordWrap(True)
        editable_layout.addWidget(self.editable_objects_state)
        editable_help = QLabel(
            "When enabled, the AI returns a structured scene document (text, shapes, backgrounds, "
            "graphics and their animations) and the bundled engine renders it. Every element can "
            "be selected and edited in the editor, and preview and export use the same scene. "
            "No flattened image, rasterised composition or pre-rendered video is accepted.\n\n"
            "This setting is independent of Motion Graphics Rules: rules still control the "
            "creative style, this setting only controls how a graphic is represented.")
        editable_help.setObjectName("Muted")
        editable_help.setWordWrap(True)
        editable_layout.addWidget(editable_help)
        add_section("Editable Scene Objects", editable_box)

        # -- Other existing settings -----------------------------------
        hw_box = QGroupBox("Detected hardware")
        hw_lay = QVBoxLayout(hw_box)
        self.hardware_view = QPlainTextEdit()
        self.hardware_view.setReadOnly(True)
        self.hardware_view.setObjectName("Mono")
        self.hardware_view.setFixedHeight(110)
        hw_lay.addWidget(self.hardware_view)
        hw_row = QHBoxLayout()
        self.reprobe_btn = QPushButton("Re-detect hardware")
        self.reprobe_btn.setObjectName("GhostButton")
        self.reprobe_btn.clicked.connect(self._reprobe_hardware)
        hw_row.addWidget(self.reprobe_btn)
        hw_row.addStretch(1)
        hw_lay.addLayout(hw_row)
        add_section("Hardware", hw_box)

        sys_box = QGroupBox("System")
        sys_lay = QVBoxLayout(sys_box)
        self.system_view = QPlainTextEdit()
        self.system_view.setReadOnly(True)
        self.system_view.setObjectName("Mono")
        self.system_view.setFixedHeight(118)
        sys_lay.addWidget(self.system_view)
        link_row = QHBoxLayout()
        self.log_label = QLabel(f"Log file: {log_file_path()}")
        self.log_label.setObjectName("Muted")
        self.log_label.setWordWrap(True)
        link_row.addWidget(self.log_label, 1)
        copy_btn = QPushButton("Copy system info")
        copy_btn.setObjectName("GhostButton")
        copy_btn.clicked.connect(self._copy_system)
        link_row.addWidget(copy_btn)
        sys_lay.addLayout(link_row)
        add_section("System", sys_box)

        sections_row = QHBoxLayout()
        sections_row.setSpacing(14)
        sections_row.addWidget(self.section_list)
        sections_row.addWidget(self.pages, 1)
        root.addLayout(sections_row)
        self.section_list.currentRowChanged.connect(self.pages.setCurrentIndex)
        self.section_list.setCurrentRow(0)

        idx = self.channel_combo.findData(self.settings.chromium_channel)
        self.channel_combo.setCurrentIndex(max(0, idx))

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Save).setObjectName("PrimaryButton")
        buttons.button(QDialogButtonBox.Cancel).setObjectName("GhostButton")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        footer = QWidget()
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(22, 8, 22, 14)
        footer_layout.addStretch(1)
        footer_layout.addWidget(buttons)

        make_scrollable(self, body, footer, minimum_width=880)
        # The FFmpeg section is rebuilt by _redetect; guard stays global by widget.
        install_wheel_guard(self)

    def _path_row(self, edit: QLineEdit, mode: str) -> QWidget:
        w = QWidget()
        lay = QHBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        lay.addWidget(edit, 1)
        btn = QPushButton("Browse…")
        btn.clicked.connect(lambda: self._browse(edit, mode))
        lay.addWidget(btn)
        return w

    # ------------------------------------------------------------------
    def _browse(self, edit: QLineEdit, mode: str) -> None:
        if mode == "dir":
            path = QFileDialog.getExistingDirectory(self, "Select output folder", edit.text() or str(Path.home()))
        else:
            path, _ = QFileDialog.getOpenFileName(
                self, f"Select {mode}", str(Path(edit.text()).parent) if edit.text() else "",
                "Executables (*.exe);;All files (*)",
            )
        if path:
            edit.setText(path)

    def _editable_objects_toggled(self, enabled: bool) -> None:
        self.editable_objects_state.setText(
            "ON — every generated motion graphic is a structured scene of separate editable "
            "objects; flattened AI output is rejected and regenerated." if enabled else
            "OFF — the existing generation behaviour is unchanged.")

    def _open_motion_rules(self) -> None:
        """Open the dedicated Motion Graphics Rules editor from this dialog."""
        parent = self.parent()
        opener = getattr(parent, "open_motion_rules", None)
        if callable(opener):
            self.accept()
            opener()
            return
        from ui.motion_rules_dialog import MotionRulesDialog

        MotionRulesDialog(self.settings, None, self).exec()

    def _redetect(self) -> None:
        info = detect_ffmpeg()
        self.ffmpeg_edit.setText(info.ffmpeg or "")
        self.ffprobe_edit.setText(info.ffprobe or "")
        self.ff = info
        self._show_capabilities()

    def _show_capabilities(self) -> None:
        if self.ff.available:
            verified = list(self.ff.hardware_encoders)
            self.caps_label.setText(
                f"{self.ff.summary()}\nVerified hardware encoders: "
                f"{', '.join(verified) if verified else 'none (CPU libx264)'}\n"
                f"libx264: {'yes' if self.ff.has_encoder('libx264') else 'no'} · "
                f"libx265: {'yes' if self.ff.has_encoder('libx265') else 'no'} · "
                f"vp9: {'yes' if self.ff.has_encoder('libvpx-vp9') else 'no'}"
            )
            self.hw_encoder_check.setEnabled(bool(verified))
        else:
            self.caps_label.setText("FFmpeg not found. Install it and press Auto-detect.")
            self.hw_encoder_check.setEnabled(False)

    def _show_hardware(self) -> None:
        report = self._hardware
        if report is None:
            try:
                from utils.hardware import cached_hardware

                report = cached_hardware(ffmpeg=self.ff.ffmpeg, encoders=list(self.ff.encoders))
            except Exception as exc:  # pragma: no cover
                self.hardware_view.setPlainText(f"Hardware detection unavailable: {exc}")
                return
        self._hardware = report
        gpu_ok = any(g.vendor in ("NVIDIA", "AMD", "Intel") for g in report.gpus)
        self.gpu_check.setEnabled(bool(report.chromium_gpu_accel))
        if not report.chromium_gpu_accel:
            self.gpu_check.setToolTip(
                "Chromium reported no working GPU renderer — software rendering is used.")
        self.hardware_view.setPlainText(report.formatted())
        self.hw_encoder_check.setChecked(bool(report.first_encoder()) and self.hw_encoder_check.isEnabled())
        if not gpu_ok:
            self.gpu_check.setChecked(False)

    def _reprobe_hardware(self) -> None:
        try:
            from utils import hardware as hw

            hw.reset_cache()
            accel, detail = hw.chromium_gpu_probe(self.channel_combo.currentData() or "")
            hw.set_chromium_result(accel, detail)
            self._hardware = hw.cached_hardware(force=True, ffmpeg=self.ff.ffmpeg,
                                                encoders=list(self.ff.encoders))
            self.ff.hardware_encoders = [p.name for p in self._hardware.verified()]
            self._show_capabilities()
            self._show_hardware()
        except Exception as exc:  # pragma: no cover
            self.hardware_view.setPlainText(f"Re-detection failed: {exc}")

    def _load(self) -> None:
        self.ffmpeg_edit.setText(self.settings.ffmpeg_path or (self.ff.ffmpeg or ""))
        self.ffprobe_edit.setText(self.settings.ffprobe_path or (self.ff.ffprobe or ""))
        self.output_edit.setText(self.settings.default_output_dir)
        self.mode_combo.setCurrentIndex(max(0, self.mode_combo.findData(self.settings.render_mode)))
        self.preview_zoom_combo.setCurrentIndex(max(0, self.preview_zoom_combo.findData(
            self.settings.preview_zoom_mode or "fit")))
        self.preview_quality_combo.setCurrentIndex(max(0, self.preview_quality_combo.findData(
            self.settings.preview_quality or "Auto")))
        self.editable_objects_check.setChecked(
            bool(getattr(self.settings, "editable_scene_objects_enabled", False)))
        self._editable_objects_toggled(self.editable_objects_check.isChecked())
        self._load_rules_state()
        self.hw_encoder_check.setChecked(bool(self.settings.auto_hardware_encoder))
        self.encoder_combo.setCurrentIndex(max(0, self.encoder_combo.findData(
            self.settings.encoder_preference or "auto")))
        self.threads_spin.setValue(int(self.settings.render_threads or 0))
        self.gpu_check.setChecked(bool(self.settings.hardware_accel))
        try:
            info = collect_system_info()
            self.system_view.setPlainText(info.formatted())
        except Exception as exc:  # pragma: no cover
            self.system_view.setPlainText(f"System info unavailable: {exc}")

    def _load_rules_state(self) -> None:
        """Read-only summary of the separate Motion Graphics Rules toggle."""
        enabled = bool(getattr(self.settings, "motion_rules_enabled", True))
        preset = getattr(self.settings, "active_style_preset", "") or ""
        self.rules_state.setText(
            f"Motion Graphics Rules: {'ON' if enabled else 'OFF'}"
            + (f" · active preset: {preset}" if enabled and preset else ""))

    def _copy_system(self) -> None:
        from PySide6.QtWidgets import QApplication

        QApplication.clipboard().setText(self.system_view.toPlainText())

    # ------------------------------------------------------------------
    def apply(self) -> AppSettings:
        s = self.settings
        s.ffmpeg_path = self.ffmpeg_edit.text().strip()
        s.ffprobe_path = self.ffprobe_edit.text().strip()
        s.default_output_dir = self.output_edit.text().strip() or s.default_output_dir
        s.render_mode = self.mode_combo.currentData() or "Balanced"
        s.auto_hardware_encoder = self.hw_encoder_check.isChecked()
        s.use_nvenc_when_available = s.auto_hardware_encoder
        s.hardware_accel = self.gpu_check.isChecked() and self.gpu_check.isEnabled()
        s.encoder_preference = self.encoder_combo.currentData() or "auto"
        s.render_threads = int(self.threads_spin.value())
        s.chromium_channel = self.channel_combo.currentData() or ""
        s.preview_zoom_mode = self.preview_zoom_combo.currentData() or s.preview_zoom_mode
        s.preview_quality = self.preview_quality_combo.currentData() or s.preview_quality
        # Only this dedicated toggle is written: Motion Graphics Rules state is
        # owned by its own dialog and is never touched here.
        s.editable_scene_objects_enabled = bool(self.editable_objects_check.isChecked())
        return s

    def accept(self) -> None:
        self.apply()
        super().accept()
