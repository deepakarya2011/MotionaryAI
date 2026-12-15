"""Export dialog — full video export settings panel.

The dialog is settings-only: it returns an :class:`ExportSettings` instance,
which the main window uses to enqueue a render job.  Nothing here talks to
FFmpeg or Chromium directly.
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from config.settings import (
    COMPOSITION_MODES,
    FORMAT_PRESETS,
    FPS_PRESETS,
    QUALITY_LABELS,
    QUALITY_CRF,
    RENDER_MODE_NAMES,
)
from core import aspect_ratio
from core.export_settings import ExportSettings, make_even
from core.project_manager import MotionForgeProject
from ui.settings_layout import make_scrollable
from utils.ffmpeg_utils import FfmpegInfo
from utils.hardware import cached_hardware


class ExportDialog(QDialog):
    def __init__(self, project: MotionForgeProject, settings: ExportSettings,
                 ff: FfmpegInfo, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Export Settings")
        self.setModal(True)
        self.setMinimumWidth(720)
        self.project = project
        self.ff = ff
        self._base = settings.clone()
        self._build_ui()
        self._load(settings)
        self._connect()

    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        # Everything except the action row goes into a scrollable body so the
        # dialog can never grow past the usable screen height (laptop screens and
        # Windows display scaling).  The buttons stay in a fixed footer.
        body = QWidget()
        root = QVBoxLayout(body)
        root.setContentsMargins(22, 20, 22, 14)
        root.setSpacing(14)

        title = QLabel("Export Settings")
        title.setObjectName("DialogTitle")
        subtitle = QLabel(f"Project: {self.project.name} · {self.project.width}×{self.project.height} · "
                          f"{self.project.duration:.2f}s · {self.project.fps} fps")
        subtitle.setObjectName("DialogSubtitle")
        root.addWidget(title)
        root.addWidget(subtitle)

        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(14)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)

        # ----- Video ---------------------------------------------------
        video_box = QGroupBox("Video")
        video_form = QFormLayout(video_box)
        # Part 4: where do the output dimensions come from?
        self.size_mode_combo = QComboBox()
        self.size_mode_combo.addItem(
            f"Original project dimensions ({self.project.width}×{self.project.height})", "project")
        self.size_mode_combo.addItem("Selected aspect ratio", "aspect")
        self.size_mode_combo.addItem("Custom dimensions", "custom")
        self.size_mode_combo.setToolTip(
            "'Original project' never touches the project canvas. 'Selected aspect ratio' and\n"
            "'Custom dimensions' only change this export.")
        video_form.addRow("Output size", self.size_mode_combo)

        self.aspect_combo = QComboBox()
        for p in aspect_ratio.PRESETS:
            if p.is_custom:
                continue
            self.aspect_combo.addItem(p.label(), p.key)
        video_form.addRow("Aspect ratio", self.aspect_combo)

        # Composition: what happens when the project's authored ratio differs.
        self.composition_combo = QComboBox()
        for mode in COMPOSITION_MODES:
            self.composition_combo.addItem(mode["name"], mode["key"])
            self.composition_combo.setItemData(self.composition_combo.count() - 1, mode["help"], Qt.ToolTipRole)
        video_form.addRow("Composition", self.composition_combo)
        self.composition_note = QLabel("")
        self.composition_note.setObjectName("Muted")
        self.composition_note.setWordWrap(True)
        video_form.addRow("", self.composition_note)

        self.resolution_combo = QComboBox()
        for name in ["1280x720", "1920x1080", "1080x1920", "2560x1440", "3840x2160", "Custom"]:
            self.resolution_combo.addItem(name)
        self.width_spin = QSpinBox()
        self.width_spin.setRange(16, 7680)
        self.width_spin.setSingleStep(2)
        self.height_spin = QSpinBox()
        self.height_spin.setRange(16, 4320)
        self.height_spin.setSingleStep(2)
        size_row = QWidget()
        size_layout = QHBoxLayout(size_row)
        size_layout.setContentsMargins(0, 0, 0, 0)
        size_layout.setSpacing(6)
        size_layout.addWidget(self.width_spin)
        size_layout.addWidget(QLabel("×"))
        size_layout.addWidget(self.height_spin)
        video_form.addRow("Resolution", self.resolution_combo)
        video_form.addRow("Size (px)", size_row)
        self.even_label = QLabel("")
        self.even_label.setObjectName("Muted")
        self.even_label.setWordWrap(True)
        video_form.addRow("Encoder size", self.even_label)

        self.fps_combo = QComboBox()
        for f in FPS_PRESETS:
            self.fps_combo.addItem(f"{f} fps", f)
        video_form.addRow("Frame rate", self.fps_combo)

        self.format_combo = QComboBox()
        for fmt in FORMAT_PRESETS:
            self.format_combo.addItem(fmt)
        video_form.addRow("Format", self.format_combo)

        self.codec_combo = QComboBox()
        self.codec_combo.addItem("Auto (from format)", "")
        self.codec_combo.addItem("H.264", "h264")
        self.codec_combo.addItem("H.265 / HEVC", "hevc")
        self.codec_combo.addItem("VP9", "vp9")
        video_form.addRow("Codec", self.codec_combo)

        self.quality_combo = QComboBox()
        for q in QUALITY_LABELS:
            self.quality_combo.addItem(f"{q} (CRF {QUALITY_CRF[q]})", q)
        video_form.addRow("Quality", self.quality_combo)

        self.mode_combo = QComboBox()
        for m in RENDER_MODE_NAMES:
            self.mode_combo.addItem(m, m)
        self.mode_combo.setToolTip(
            "Draft: faster capture/encode for iteration · Balanced: standard ·\n"
            "High Quality: full resolution and best encoder quality.\n"
            "Frame timing and frame accuracy are identical in every mode.")
        video_form.addRow("Render mode", self.mode_combo)

        self.crf_spin = QSpinBox()
        self.crf_spin.setRange(0, 51)
        self.crf_spin.setSpecialValueText("Auto")
        video_form.addRow("CRF override", self.crf_spin)

        self.bitrate_edit = QLineEdit()
        self.bitrate_edit.setPlaceholderText("Auto (e.g. 20M)")
        video_form.addRow("Video bitrate", self.bitrate_edit)

        self.nvenc_check = QCheckBox("Auto: use a hardware encoder when verified (AMF / NVENC / Quick Sync)")
        report = cached_hardware(ffmpeg=self.ff.ffmpeg, encoders=list(self.ff.encoders))
        hw_encoders = [p.name for p in report.verified()]
        has_nvenc = bool(hw_encoders)
        self.nvenc_check.setEnabled(has_nvenc)
        self._hw_verified = list(hw_encoders)
        if not has_nvenc:
            listed = [p.name for p in report.probes if p.listed]
            self.nvenc_check.setToolTip(
                "No hardware encoder verified on this machine — CPU libx264 will be used."
                + (f" (Listed but unusable: {', '.join(listed)})" if listed else ""))
        else:
            self.nvenc_check.setToolTip("Verified: " + ", ".join(hw_encoders))
        video_form.addRow(self.nvenc_check)

        # Encoder selection: automatic, forced CPU, or a specific verified encoder.
        self.encoder_combo = QComboBox()
        self.encoder_combo.addItem("Automatic (hardware when verified)", "auto")
        self.encoder_combo.addItem("CPU only (libx264 / libx265)", "cpu")
        for name in ("h264_amf", "hevc_amf", "h264_nvenc", "hevc_nvenc", "h264_qsv", "hevc_qsv"):
            if self.ff.has_encoder(name):
                ok = name in self._hw_verified
                label = name + ("" if ok else "  — listed, not usable here")
                self.encoder_combo.addItem(label, name)
                if not ok:
                    self.encoder_combo.setItemData(self.encoder_combo.count() - 1,
                                                   "This encoder failed the test encode; "
                                                   "it will fall back to CPU.", Qt.ToolTipRole)
        if not has_nvenc:
            for i in range(self.encoder_combo.count()):
                if self.encoder_combo.itemData(i) not in ("auto", "cpu"):
                    item = self.encoder_combo.model().item(i)
                    if item is not None:
                        item.setEnabled(False)
        video_form.addRow("Encoder", self.encoder_combo)
        self.threads_spin = QSpinBox()
        self.threads_spin.setRange(0, 64)
        self.threads_spin.setSpecialValueText("Auto")
        self.threads_spin.setToolTip("libx264/libx265 encoder threads (Auto = all cores minus one)")
        video_form.addRow("CPU threads", self.threads_spin)

        self.supersample_check = QCheckBox("2× supersampling (sharper, slower)")
        video_form.addRow(self.supersample_check)
        grid.addWidget(video_box, 0, 0, 2, 1)

        # ----- Range / duration ---------------------------------------
        range_box = QGroupBox("Duration && range")
        range_form = QFormLayout(range_box)
        self.duration_spin = QDoubleSpinBox()
        self.duration_spin.setRange(0.1, 3600.0)
        self.duration_spin.setDecimals(2)
        self.duration_spin.setSuffix(" s")
        range_form.addRow("End time", self.duration_spin)
        self.start_spin = QDoubleSpinBox()
        self.start_spin.setRange(0.0, 3600.0)
        self.start_spin.setDecimals(3)
        self.start_spin.setSuffix(" s")
        range_form.addRow("Start time", self.start_spin)
        self.frames_label = QLabel("—")
        self.frames_label.setObjectName("Muted")
        range_form.addRow("Frames", self.frames_label)
        grid.addWidget(range_box, 0, 1)

        # ----- Audio / transparency -----------------------------------
        extra_box = QGroupBox("Audio && background")
        extra_form = QFormLayout(extra_box)
        self.audio_check = QCheckBox("Enable audio track")
        self.audio_check.setToolTip(
            "HTML motion projects are silent. Audio is only embedded when the project "
            "plays audio and is enabled here (AAC)."
        )
        extra_form.addRow(self.audio_check)
        self.audio_bitrate_combo = QComboBox()
        for br in ["128k", "192k", "256k", "320k"]:
            self.audio_bitrate_combo.addItem(br, br)
        extra_form.addRow("Audio bitrate", self.audio_bitrate_combo)
        self.transparent_check = QCheckBox("Transparent PNG sequence")
        extra_form.addRow(self.transparent_check)
        self.export_srt_check = QCheckBox("Export SubRip (.srt) sidecar")
        self.export_vtt_check = QCheckBox("Export WebVTT (.vtt) sidecar")
        self.burn_captions_check = QCheckBox("Burn captions into video (opt-in)")
        self.burn_captions_check.setToolTip(
            "Captions remain editable in the project by default. Enable only to burn subtitles "
            "into the exported file; the source video is never modified."
        )
        extra_form.addRow(self.export_srt_check)
        extra_form.addRow(self.export_vtt_check)
        extra_form.addRow(self.burn_captions_check)
        grid.addWidget(extra_box, 1, 1)

        # ----- Output --------------------------------------------------
        out_box = QGroupBox("Output")
        out_form = QFormLayout(out_box)
        self.dir_edit = QLineEdit()
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse_dir)
        dir_row = QWidget()
        dir_layout = QHBoxLayout(dir_row)
        dir_layout.setContentsMargins(0, 0, 0, 0)
        dir_layout.setSpacing(6)
        dir_layout.addWidget(self.dir_edit, 1)
        dir_layout.addWidget(browse)
        out_form.addRow("Folder", dir_row)
        self.name_edit = QLineEdit()
        out_form.addRow("Filename", self.name_edit)
        self.output_label = QLabel("—")
        self.output_label.setObjectName("Muted")
        self.output_label.setWordWrap(True)
        out_form.addRow("Output file", self.output_label)
        grid.addWidget(out_box, 2, 0, 1, 2)

        root.addLayout(grid)

        hint = QLabel(
            "Rendering captures every frame in a real Chromium instance, then encodes with FFmpeg. "
            "GPU encoding (NVENC) only accelerates the encode step — browser frames are captured on the CPU."
        )
        hint.setObjectName("Muted")
        hint.setWordWrap(True)
        root.addWidget(hint)

        # Clear summary of the exact export settings.
        self.export_summary = QLabel("")
        self.export_summary.setObjectName("Chip")
        self.export_summary.setWordWrap(True)
        root.addWidget(self.export_summary)

        buttons = QDialogButtonBox()
        self.estimate_btn = QPushButton("Estimate")
        self.estimate_btn.setObjectName("GhostButton")
        buttons.addButton(self.estimate_btn, QDialogButtonBox.ActionRole)
        self.render_btn = buttons.addButton("Add to Render Queue", QDialogButtonBox.AcceptRole)
        self.render_btn.setObjectName("PrimaryButton")
        cancel_btn = buttons.addButton("Cancel", QDialogButtonBox.RejectRole)
        cancel_btn.setObjectName("GhostButton")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.estimate_btn.clicked.connect(self._estimate)

        footer = QWidget()
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(22, 10, 22, 14)
        footer_layout.addStretch(1)
        footer_layout.addWidget(buttons)

        make_scrollable(self, body, footer, minimum_width=820)

    # ------------------------------------------------------------------
    def _connect(self) -> None:
        self.size_mode_combo.currentIndexChanged.connect(self._size_mode_changed)
        self.aspect_combo.currentIndexChanged.connect(self._aspect_changed)
        self.nvenc_check.toggled.connect(self._update_summary)
        self.encoder_combo.currentIndexChanged.connect(self._update_summary)
        self.composition_combo.currentIndexChanged.connect(self._update_summary)
        self.resolution_combo.currentTextChanged.connect(self._resolution_changed)
        self.width_spin.valueChanged.connect(self._size_edited)
        self.height_spin.valueChanged.connect(self._size_edited)
        self.fps_combo.currentIndexChanged.connect(self._update_summary)
        self.format_combo.currentTextChanged.connect(self._format_changed)
        self.quality_combo.currentTextChanged.connect(self._update_summary)
        self.mode_combo.currentIndexChanged.connect(self._update_summary)
        self.crf_spin.valueChanged.connect(self._update_summary)
        self.start_spin.valueChanged.connect(self._update_summary)
        self.duration_spin.valueChanged.connect(self._update_summary)
        self.name_edit.textChanged.connect(self._update_summary)
        self.dir_edit.textChanged.connect(self._update_summary)
        self.transparent_check.toggled.connect(self._format_changed)

    def _load(self, settings: ExportSettings) -> None:
        s = settings
        # Size mode + aspect preset
        mode = s.size_mode or "custom"
        if mode == "project" and (s.width, s.height) != (self.project.width, self.project.height):
            mode = "custom"
        idx = self.size_mode_combo.findData(mode)
        self.size_mode_combo.blockSignals(True)
        self.size_mode_combo.setCurrentIndex(max(0, idx))
        self.size_mode_combo.blockSignals(False)
        key = s.aspect_key or aspect_ratio.match_preset(s.width, s.height)
        aidx = self.aspect_combo.findData(key)
        self.aspect_combo.blockSignals(True)
        self.aspect_combo.setCurrentIndex(aidx if aidx >= 0 else 0)
        self.aspect_combo.blockSignals(False)
        preset = f"{s.width}x{s.height}"
        self.resolution_combo.blockSignals(True)
        ridx = self.resolution_combo.findText(preset)
        self.resolution_combo.setCurrentIndex(ridx if ridx >= 0 else self.resolution_combo.count() - 1)
        self.resolution_combo.blockSignals(False)
        self.width_spin.setValue(s.width)
        self.height_spin.setValue(s.height)
        fidx = self.fps_combo.findData(s.fps)
        self.fps_combo.setCurrentIndex(fidx if fidx >= 0 else self.fps_combo.findData(60))
        fmt = s.format if s.format in FORMAT_PRESETS else "MP4 H.264"
        self.format_combo.setCurrentText(fmt)
        cidx = self.codec_combo.findData(s.codec or "")
        self.codec_combo.setCurrentIndex(cidx if cidx >= 0 else 0)
        qidx = self.quality_combo.findData(s.quality if s.quality in QUALITY_LABELS else "High")
        self.quality_combo.setCurrentIndex(max(0, qidx))
        midx = self.mode_combo.findData(getattr(s, "perf_mode", "Balanced"))
        self.mode_combo.setCurrentIndex(max(0, midx))
        cidx_comp = self.composition_combo.findData(getattr(s, "composition", "fit") or "fit")
        self.composition_combo.blockSignals(True)
        self.composition_combo.setCurrentIndex(max(0, cidx_comp))
        self.composition_combo.blockSignals(False)
        self.crf_spin.setValue(int(s.crf) if s.crf is not None else 0)
        self.bitrate_edit.setText(s.bitrate)
        self.nvenc_check.setChecked(bool(s.use_nvenc) and self.nvenc_check.isEnabled())
        eidx = self.encoder_combo.findData(getattr(s, "encoder", "auto") or "auto")
        if eidx < 0 and getattr(s, "encoder", "") == "cpu":
            eidx = self.encoder_combo.findData("cpu")
        self.encoder_combo.setCurrentIndex(max(0, eidx))
        self.threads_spin.setValue(int(getattr(s, "threads", 0) or 0))
        self.supersample_check.setChecked(s.render_scale > 1)
        self.duration_spin.setValue(max(0.1, s.duration))
        self.start_spin.setValue(max(0.0, min(s.start_time, s.duration - 0.1)))
        self.audio_check.setChecked(s.audio_enabled)
        aidx = self.audio_bitrate_combo.findData(s.audio_bitrate)
        if aidx >= 0:
            self.audio_bitrate_combo.setCurrentIndex(aidx)
        self.transparent_check.setChecked(s.transparent)
        has_captions = False
        try:
            from core.caption_export import caption_export_available  # noqa: PLC0415
            from core.scene_objects import load_document  # noqa: PLC0415

            if self.project.scene_doc_path.is_file():
                has_captions = caption_export_available(load_document(self.project.scene_doc_path))
        except Exception:  # noqa: BLE001
            has_captions = False
        for cb in (self.export_srt_check, self.export_vtt_check, self.burn_captions_check):
            cb.setEnabled(has_captions)
        self.export_srt_check.setChecked(bool(getattr(s, "export_srt", False)) and has_captions)
        self.export_vtt_check.setChecked(bool(getattr(s, "export_vtt", False)) and has_captions)
        self.burn_captions_check.setChecked(bool(getattr(s, "burn_captions", False)) and has_captions)
        self.dir_edit.setText(s.output_dir)
        self.name_edit.setText(s.filename)
        self._format_changed()
        self._size_mode_changed()
        self._update_summary()

    # ------------------------------------------------------------------
    def _size_mode_changed(self) -> None:
        mode = self.size_mode_combo.currentData()
        editable = mode != "project"
        self.width_spin.setEnabled(editable)
        self.height_spin.setEnabled(editable)
        self.resolution_combo.setEnabled(editable)
        self.aspect_combo.setEnabled(mode == "aspect")
        if mode == "project":
            self.width_spin.blockSignals(True)
            self.height_spin.blockSignals(True)
            self.width_spin.setValue(make_even(self.project.width))
            self.height_spin.setValue(make_even(self.project.height))
            self.width_spin.blockSignals(False)
            self.height_spin.blockSignals(False)
        elif mode == "aspect":
            self._aspect_changed()
        self._update_summary()

    def _aspect_changed(self) -> None:
        preset = aspect_ratio.preset(self.aspect_combo.currentData() or "")
        if preset is None or preset.is_custom:
            return
        self.width_spin.blockSignals(True)
        self.height_spin.blockSignals(True)
        self.width_spin.setValue(preset.width)
        self.height_spin.setValue(preset.height)
        self.width_spin.blockSignals(False)
        self.height_spin.blockSignals(False)
        self._sync_resolution_combo()
        self._update_summary()

    def _composition_changed(self) -> None:
        """Warn when the authored ratio differs from the chosen export canvas."""
        if not hasattr(self, "composition_note"):
            return
        mode = self.composition_combo.currentData() or "fit"
        w, h = make_even(self.width_spin.value()), make_even(self.height_spin.value())
        warning = aspect_ratio.composition_warning(
            self.project.width, self.project.height, w, h, mode)
        if warning:
            if mode == "stretch":
                self.composition_note.setText("⚠ " + warning)
            else:
                self.composition_note.setText(warning)
        else:
            src_ratio = aspect_ratio.ratio_label(self.project.width, self.project.height)
            self.composition_note.setText(
                f"Source and canvas share the {src_ratio} ratio — no letterbox or crop needed.")

    def _sync_resolution_combo(self) -> None:
        preset = f"{self.width_spin.value()}x{self.height_spin.value()}"
        idx = self.resolution_combo.findText(preset)
        self.resolution_combo.blockSignals(True)
        self.resolution_combo.setCurrentIndex(idx if idx >= 0 else self.resolution_combo.count() - 1)
        self.resolution_combo.blockSignals(False)

    def _resolution_changed(self, text: str) -> None:
        if text == "Custom":
            self.width_spin.setEnabled(True)
            self.height_spin.setEnabled(True)
            return
        try:
            w, h = (int(v) for v in text.split("x"))
        except ValueError:
            return
        self.width_spin.blockSignals(True)
        self.height_spin.blockSignals(True)
        self.width_spin.setValue(w)
        self.height_spin.setValue(h)
        self.width_spin.blockSignals(False)
        self.height_spin.blockSignals(False)
        self._update_summary()

    def _size_edited(self) -> None:
        self._sync_resolution_combo()
        self._update_summary()

    def _format_changed(self) -> None:
        fmt = self.format_combo.currentText()
        is_png = fmt == "PNG Sequence"
        self.transparent_check.setEnabled(is_png)
        if not is_png:
            self.transparent_check.setChecked(False)
        self.audio_check.setEnabled(not is_png)
        self.codec_combo.setEnabled(not is_png)
        if fmt == "WebM" and self.codec_combo.currentData() not in ("", "vp9"):
            self.codec_combo.setCurrentIndex(self.codec_combo.findData("vp9"))
        self._update_summary()

    def _update_summary(self) -> None:
        fps = self.fps_combo.currentData() or 60
        start = self.start_spin.value()
        end = self.duration_spin.value()
        frames = max(1, int(round(max(0.1, end - start) * fps)))
        w, h = make_even(self.width_spin.value()), make_even(self.height_spin.value())
        note = f"Encoder writes {w}×{h} ({aspect_ratio.ratio_label(w, h)}) @ {fps} fps"
        if (w, h) != (self.width_spin.value(), self.height_spin.value()):
            note += " — odd dimensions rounded up for H.264"
        if self.size_mode_combo.currentData() == "project":
            note += " · project canvas unchanged"
        self.even_label.setText(note)
        self._composition_changed()
        self.frames_label.setText(f"{frames} frames @ {fps} fps")
        s = self.settings()
        path = s.output_path()
        text = str(path)
        if s.format == "PNG Sequence":
            text += "\\  (frame_%06d.png)"
        self.output_label.setText(text)
        if hasattr(self, "export_summary"):
            self.export_summary.setText(self._summary_text(s, frames))

    def _summary_text(self, s: ExportSettings, frames: int) -> str:
        """One-line export summary shown above the buttons."""
        mode_name = {"fit": "Fit", "fill": "Fill/Crop", "stretch": "Stretch"}.get(s.composition, s.composition)
        source = s.source_canvas or f"{self.project.width}x{self.project.height}"
        encoder = s.encoder if s.encoder and s.encoder != "auto" else (
            "auto (hardware if verified)" if s.use_nvenc else "auto (CPU libx264)")
        return (f"{s.width}×{s.height} · {s.fps} fps · {s.range_duration:.2f}s ({frames} frames) · "
                f"{s.format} · {s.quality} · {s.perf_mode} · {mode_name} from {source} · encoder: {encoder}")

    def _estimate(self) -> None:
        s = self.settings()
        frames = max(1, int(round(s.range_duration * s.fps)))
        pixels = s.width * s.height * max(1, s.render_scale) ** 2
        # Rough throughput figure for a mid-range machine (frames per second).
        capture_fps = max(2.0, 60_000_000 / max(1, pixels))
        if s.perf_mode == "Draft":
            capture_fps *= 1.4
        capture_s = frames / capture_fps
        encode_s = frames / max(8.0, 40_000_000 / max(1, s.width * s.height))
        total = capture_s + encode_s
        est_size = 0.0
        if s.format != "PNG Sequence":
            kbps = 8000.0 * (pixels / (1920 * 1080)) * (1.0 if s.quality == "Draft" else 2.0 if s.quality == "Medium" else 3.5 if s.quality == "High" else 6.0)
            est_size = kbps * 1000 / 8 * s.range_duration / (1024 * 1024)
        else:
            est_size = frames * pixels * 0.35 / (1024 * 1024)
        QMessageBox.information(
            self, "Render estimate",
            f"{frames} frames\n"
            f"Estimated time ≈ {int(total // 60)}m {int(total % 60):02d}s (rough)\n"
            f"Estimated size ≈ {est_size:.1f} MB",
        )

    def _browse_dir(self) -> None:
        start = self.dir_edit.text() or str(Path.home())
        folder = QFileDialog.getExistingDirectory(self, "Select output folder", start)
        if folder:
            self.dir_edit.setText(folder)

    # ------------------------------------------------------------------
    def settings(self) -> ExportSettings:
        s = self._base.clone()
        mode = self.size_mode_combo.currentData() or "custom"
        if mode == "project":
            s.width, s.height = make_even(self.project.width), make_even(self.project.height)
        else:
            s.width = make_even(self.width_spin.value())
            s.height = make_even(self.height_spin.value())
        s.size_mode = mode
        s.aspect_key = (self.aspect_combo.currentData() or "") if mode == "aspect" else \
            aspect_ratio.match_preset(s.width, s.height)
        s.fps = int(self.fps_combo.currentData() or 60)
        s.format = self.format_combo.currentText()
        s.codec = self.codec_combo.currentData() or ""
        s.quality = self.quality_combo.currentData() or "High"
        s.perf_mode = self.mode_combo.currentData() or "Balanced"
        s.composition = self.composition_combo.currentData() or "fit"
        s.source_canvas = f"{self.project.width}x{self.project.height}"
        s.crf = self.crf_spin.value() if self.crf_spin.value() > 0 else None
        s.bitrate = self.bitrate_edit.text().strip()
        s.use_nvenc = self.nvenc_check.isChecked()
        s.encoder = self.encoder_combo.currentData() or "auto"
        s.threads = int(self.threads_spin.value())
        s.render_scale = 2 if self.supersample_check.isChecked() else 1
        s.duration = self.duration_spin.value()
        s.start_time = min(self.start_spin.value(), s.duration - 0.1)
        s.audio_enabled = self.audio_check.isChecked() and s.format != "PNG Sequence"
        s.audio_bitrate = self.audio_bitrate_combo.currentData() or "192k"
        s.transparent = self.transparent_check.isChecked() and s.format == "PNG Sequence"
        s.export_srt = self.export_srt_check.isChecked() and self.export_srt_check.isEnabled()
        s.export_vtt = self.export_vtt_check.isChecked() and self.export_vtt_check.isEnabled()
        s.burn_captions = (
            self.burn_captions_check.isChecked()
            and self.burn_captions_check.isEnabled()
            and s.format != "PNG Sequence"
        )
        s.output_dir = self.dir_edit.text().strip()
        s.filename = self.name_edit.text().strip() or "render"
        return s
