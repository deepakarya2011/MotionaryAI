"""Inspector panel: project properties, scene info, canvas and timing settings."""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from config.settings import COMPOSITION_MODES, FPS_PRESETS, QUALITY_LABELS
from core import aspect_ratio
from core.project_manager import MotionForgeProject
from ui.settings_layout import install_wheel_guard
from ui.widgets import HLine, LabeledValue, Panel


class InspectorPanel(QWidget):
    project_changed = Signal()          # canvas size / fps / duration / name / background changed
    manual_setting_changed = Signal(str)  # width|height|aspect_ratio|orientation|fps|duration
    scene_selected = Signal(int)        # scene index selected in the scene combo
    export_requested = Signal()
    quality_changed = Signal(str)
    autoplay_preview = Signal(bool)
    preview_scale_changed = Signal(str, int)   # mode ('fit'|'fill'|'100'|...|'custom'), zoom %
    composition_changed = Signal(str)          # fit | fill | stretch
    viewport_changed = Signal(str)             # responsive website viewport preset

    def __init__(self, parent=None):
        super().__init__(parent)
        self.project: Optional[MotionForgeProject] = None
        self._loading = False

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        panel = Panel("Inspector", margins=(0, 0, 0, 0))
        self.control_badge = QLabel("—")
        self.control_badge.setObjectName("Chip")
        panel.add_header_widget(self.control_badge)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._content_scroll = scroll
        content = QWidget()
        lay = QVBoxLayout(content)
        lay.setContentsMargins(12, 10, 12, 12)
        lay.setSpacing(10)

        # -- project ---------------------------------------------------
        lay.addWidget(self._section("Project"))
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("Project name")
        lay.addWidget(self.name_edit)

        self.lbl_root = LabeledValue("Project folder")
        self.lbl_entry = LabeledValue("Entry file")
        self.lbl_files = LabeledValue("Files / assets")
        self.lbl_control = LabeledValue("Animation control")
        lay.addWidget(self.lbl_root)
        lay.addWidget(self.lbl_entry)
        lay.addWidget(self.lbl_files)
        lay.addWidget(self.lbl_control)

        lay.addWidget(HLine())
        # -- output canvas and preview display -------------------------
        lay.addWidget(self._section("Preview & Canvas Settings"))
        canvas_form = QFormLayout()
        canvas_form.setContentsMargins(0, 0, 0, 0)
        canvas_form.setSpacing(6)
        canvas_form.setLabelAlignment(Qt.AlignLeft)
        self.aspect_combo = QComboBox()
        self._aspect_combo = self.aspect_combo
        for p in aspect_ratio.PRESETS:
            self.aspect_combo.addItem(p.label() if not p.is_custom else "Custom", p.key)
        self.aspect_combo.setToolTip(
            "Project canvas aspect ratio. The canvas keeps its proportions: animations are\n"
            "positioned inside it, never stretched or cropped."
        )
        canvas_form.addRow("Aspect ratio", self.aspect_combo)
        self.width_spin = QSpinBox()
        self.width_spin.setRange(16, 7680)
        self.height_spin = QSpinBox()
        self.height_spin.setRange(16, 4320)
        size_row = QWidget()
        size_lay = QHBoxLayout(size_row)
        size_lay.setContentsMargins(0, 0, 0, 0)
        size_lay.addWidget(self.width_spin, 1)
        size_lay.addWidget(QLabel("×"))
        size_lay.addWidget(self.height_spin, 1)
        canvas_form.addRow("Resolution", size_row)
        self.orient_combo = QComboBox()
        self.orient_combo.addItem("Landscape", "landscape")
        self.orient_combo.addItem("Portrait", "portrait")
        self.orient_combo.addItem("Square", "square")
        canvas_form.addRow("Orientation", self.orient_combo)
        self.bg_edit = QLineEdit()
        self.bg_edit.setPlaceholderText("#000000")
        canvas_form.addRow("Background", self.bg_edit)
        self.lbl_canvas_ratio = LabeledValue("Aspect")
        canvas_form.addRow(self.lbl_canvas_ratio)
        lay.addLayout(canvas_form)

        # Composition: how the authored composition is placed on this canvas.
        self.composition_combo = QComboBox()
        for mode in COMPOSITION_MODES:
            self.composition_combo.addItem(mode["name"], mode["key"])
            self.composition_combo.setItemData(self.composition_combo.count() - 1, mode["help"], Qt.ToolTipRole)
        self.composition_combo.setToolTip(
            "Fit keeps the project's proportions. Fill crops the overflow.\n"
            "Stretch distorts — only choose it deliberately.")
        self.lbl_composition_note = QLabel("")
        self.lbl_composition_note.setObjectName("Muted")
        self.lbl_composition_note.setWordWrap(True)
        lay.addWidget(self.composition_combo)
        lay.addWidget(self.lbl_composition_note)

        lay.addWidget(HLine())
        # -- preview ---------------------------------------------------
        lay.addWidget(self._section("Preview"))
        preview_form = QFormLayout()
        preview_form.setContentsMargins(0, 0, 0, 0)
        preview_form.setSpacing(6)
        self.preview_scale_combo = QComboBox()
        for label, mode in (("Fit — whole canvas", "fit"), ("Fill — crop viewport", "fill"),
                            ("100%", "100"), ("50%", "50"), ("25%", "25"), ("Custom zoom", "custom")):
            self.preview_scale_combo.addItem(label, mode)
        self.preview_scale_combo.setToolTip(
            "Fit shows the complete canvas. Fill crops only the preview viewport "
            "(the exported video is never cropped)."
        )
        preview_form.addRow("Scale", self.preview_scale_combo)
        self.preview_zoom_spin = QSpinBox()
        self.preview_zoom_spin.setRange(5, 400)
        self.preview_zoom_spin.setValue(60)
        self.preview_zoom_spin.setSuffix(" %")
        self.preview_zoom_spin.setToolTip("Zoom used by the Custom preview scale")
        preview_form.addRow("Custom zoom", self.preview_zoom_spin)
        lay.addLayout(preview_form)
        self.lbl_fit_info = QLabel("Fit keeps the complete output frame visible and centered.")
        self.lbl_fit_info.setObjectName("Muted")
        self.lbl_fit_info.setWordWrap(True)
        lay.addWidget(self.lbl_fit_info)

        self.viewport_combo = QComboBox()
        self._viewport_combo = self.viewport_combo
        self._viewport_presets = {
            "Output frame": ("output", 0, 0),
            "Desktop 1440 x 900": ("desktop", 1440, 900),
            "Laptop 1280 x 800": ("laptop", 1280, 800),
            "Tablet 834 x 1112": ("tablet", 834, 1112),
            "Mobile 390 x 844": ("mobile", 390, 844),
            "Custom viewport...": ("custom", 0, 0),
        }
        for name in self._viewport_presets:
            self.viewport_combo.addItem(name, name)
        self.viewport_combo.setToolTip("Responsive webpage viewport; independent of output resolution.")
        viewport_form = QFormLayout()
        viewport_form.setContentsMargins(0, 0, 0, 0)
        viewport_form.setSpacing(6)
        viewport_form.addRow("Website viewport", self.viewport_combo)
        self.viewport_custom_width = QSpinBox()
        self.viewport_custom_width.setRange(240, 3840)
        self.viewport_custom_width.setValue(1280)
        self.viewport_custom_height = QSpinBox()
        self.viewport_custom_height.setRange(240, 3840)
        self.viewport_custom_height.setValue(800)
        viewport_size = QWidget()
        viewport_size_lay = QHBoxLayout(viewport_size)
        viewport_size_lay.setContentsMargins(0, 0, 0, 0)
        viewport_size_lay.addWidget(self.viewport_custom_width, 1)
        viewport_size_lay.addWidget(QLabel("×"))
        viewport_size_lay.addWidget(self.viewport_custom_height, 1)
        viewport_form.addRow("Custom viewport size", viewport_size)
        self.lbl_viewport_mode = QLabel("Output frame")
        self.lbl_viewport_mode.setObjectName("Muted")
        viewport_form.addRow("Viewport mode", self.lbl_viewport_mode)
        lay.addLayout(viewport_form)
        self._sync_viewport_controls()

        lay.addWidget(HLine())
        # -- animation -------------------------------------------------
        lay.addWidget(self._section("Animation"))
        anim_form = QFormLayout()
        anim_form.setContentsMargins(0, 0, 0, 0)
        anim_form.setSpacing(6)
        self.fps_combo = QComboBox()
        for f in FPS_PRESETS:
            self.fps_combo.addItem(f"{f} fps", f)
        anim_form.addRow("Frame rate", self.fps_combo)
        self.duration_spin = QDoubleSpinBox()
        self.duration_spin.setRange(0.1, 3600.0)
        self.duration_spin.setDecimals(2)
        self.duration_spin.setSuffix(" s")
        anim_form.addRow("Duration", self.duration_spin)
        self.lbl_frames = LabeledValue("Total frames")
        anim_form.addRow(self.lbl_frames)
        self.lbl_dur_source = LabeledValue("Duration source")
        anim_form.addRow(self.lbl_dur_source)
        lay.addLayout(anim_form)
        self.autoplay_check = QCheckBox("Autoplay preview after load")
        self.autoplay_check.setChecked(True)
        lay.addWidget(self.autoplay_check)
        self.autoplay_check.toggled.connect(self.autoplay_preview.emit)

        lay.addWidget(HLine())
        # -- scenes ----------------------------------------------------
        lay.addWidget(self._section("Scene"))
        self.scene_combo = QComboBox()
        lay.addWidget(self.scene_combo)
        self.lbl_scene_range = LabeledValue("Scene range")
        self.lbl_scene_frames = LabeledValue("Scene frames")
        lay.addWidget(self.lbl_scene_range)
        lay.addWidget(self.lbl_scene_frames)
        self.goto_scene_btn = QLabel("Double-click the timeline to jump to a scene")
        self.goto_scene_btn.setObjectName("Muted")
        self.goto_scene_btn.setWordWrap(True)
        lay.addWidget(self.goto_scene_btn)

        lay.addWidget(HLine())
        # -- export ----------------------------------------------------
        lay.addWidget(self._section("Export"))
        export_form = QFormLayout()
        export_form.setContentsMargins(0, 0, 0, 0)
        export_form.setSpacing(6)
        self.quality_combo = QComboBox()
        for q in QUALITY_LABELS:
            self.quality_combo.addItem(q, q)
        export_form.addRow("Quality preset", self.quality_combo)
        self.render_mode_combo = QComboBox()
        self.render_mode_combo.addItem("Draft — fast iteration", "Draft")
        self.render_mode_combo.addItem("Balanced — standard", "Balanced")
        self.render_mode_combo.addItem("High Quality — final export", "High Quality")
        self.render_mode_combo.setToolTip(
            "Rendering mode affects preview size and encoder quality only — "
            "frame timing and frame accuracy never change."
        )
        export_form.addRow("Render mode", self.render_mode_combo)
        lay.addLayout(export_form)
        self.lbl_last_render = LabeledValue("Last render")
        lay.addWidget(self.lbl_last_render)
        lay.addStretch(1)

        scroll.setWidget(content)
        panel.add_widget(scroll, 1)
        root.addWidget(panel, 1)
        # Wheel over the inspector must scroll the panel, never edit a value:
        # Qt's combo/spin boxes otherwise change on hover-wheel.
        install_wheel_guard(self)

        # wiring
        self.name_edit.editingFinished.connect(self._emit_changed)
        self.width_spin.valueChanged.connect(lambda _v: (self._notify_manual("width"), self._canvas_dimensions_changed(_v)))
        self.height_spin.valueChanged.connect(lambda _v: (self._notify_manual("height"), self._canvas_dimensions_changed(_v)))
        self.bg_edit.editingFinished.connect(self._emit_changed)
        self.fps_combo.currentIndexChanged.connect(lambda _i: (self._notify_manual("fps"), self._emit_changed()))
        self.duration_spin.valueChanged.connect(lambda _v: (self._notify_manual("duration"), self._emit_changed()))
        self.orient_combo.currentIndexChanged.connect(lambda _i: (self._notify_manual("aspect_ratio"), self._apply_orientation()))
        self.aspect_combo.currentIndexChanged.connect(lambda _i: (self._notify_manual("aspect_ratio"), self._apply_aspect()))
        self.composition_combo.currentIndexChanged.connect(self._composition_changed)
        self.preview_scale_combo.currentIndexChanged.connect(self._emit_preview_scale)
        self.preview_zoom_spin.valueChanged.connect(self._emit_preview_scale)
        self.viewport_combo.currentIndexChanged.connect(self._viewport_selected)
        self.viewport_custom_width.valueChanged.connect(self._custom_viewport_changed)
        self.viewport_custom_height.valueChanged.connect(self._custom_viewport_changed)
        self.scene_combo.currentIndexChanged.connect(self._scene_changed)
        self.quality_combo.currentIndexChanged.connect(
            lambda: self.quality_changed.emit(self.quality_combo.currentData() or "High")
        )
        self.lbl_fit_info.setToolTip("Preview fit uses contain; the complete selected output frame remains visible.")
        self.set_enabled(False)

    # ------------------------------------------------------------------
    @staticmethod
    def _section(title: str) -> QLabel:
        lbl = QLabel(title.upper())
        lbl.setObjectName("SectionTitle")
        return lbl

    def set_enabled(self, enabled: bool) -> None:
        for w in (self.name_edit, self.width_spin, self.height_spin, self.bg_edit, self.fps_combo,
                  self.duration_spin, self.orient_combo, self.scene_combo, self.quality_combo,
                  self.aspect_combo, self.composition_combo):
            w.setEnabled(enabled)

    def set_control_badge(self, text: str, kind: str) -> None:
        self.control_badge.setText(text)
        self.control_badge.setObjectName({"ok": "ChipOk", "warn": "ChipWarn"}.get(kind, "Chip"))
        self.control_badge.setToolTip(text)
        self.control_badge.style().unpolish(self.control_badge)
        self.control_badge.style().polish(self.control_badge)

    # ------------------------------------------------------------------
    def set_project(self, project: Optional[MotionForgeProject], file_count: int = 0,
                    control_text: str = "") -> None:
        self.project = project
        self._loading = True
        try:
            if project is None:
                self.name_edit.clear()
                self.lbl_root.set_value("—")
                self.lbl_entry.set_value("—")
                self.lbl_files.set_value("—")
                self.lbl_control.set_value("—")
                self.lbl_frames.set_value("—")
                self.lbl_dur_source.set_value("—")
                self.lbl_scene_range.set_value("—")
                self.lbl_scene_frames.set_value("—")
                self.scene_combo.clear()
                self.set_enabled(False)
                self.set_control_badge("—", "neutral")
                return
            self.set_enabled(True)
            self.name_edit.setText(project.name)
            self.lbl_root.set_value(self._short(project.root))
            self.lbl_root.setToolTip(str(project.root))
            self.lbl_entry.set_value(project.entry)
            self.lbl_files.set_value(str(file_count) if file_count else "—")
            self.lbl_control.set_value(control_text or "—")
            self.width_spin.setValue(project.width)
            self.height_spin.setValue(project.height)
            key = getattr(project, "aspect_key", "") or aspect_ratio.match_preset(project.width, project.height)
            idx = self.aspect_combo.findData(key)
            self.aspect_combo.blockSignals(True)
            self.aspect_combo.setCurrentIndex(idx if idx >= 0 else self.aspect_combo.count() - 1)
            self.aspect_combo.blockSignals(False)
            self.orient_combo.blockSignals(True)
            orientation = "square" if project.width == project.height else ("portrait" if project.height > project.width else "landscape")
            self.orient_combo.setCurrentIndex(max(0, self.orient_combo.findData(orientation)))
            self.orient_combo.blockSignals(False)
            self._update_canvas_ratio()
            if hasattr(project, "composition"):
                self.set_composition(project.composition)
            self._update_composition_note_for(project)
            self.bg_edit.setText(project.background)
            idx = self.fps_combo.findData(project.fps)
            if idx < 0:
                self.fps_combo.addItem(f"{project.fps} fps", project.fps)
                idx = self.fps_combo.count() - 1
            self.fps_combo.setCurrentIndex(idx)
            self.duration_spin.setValue(project.duration)
            self._update_frames()
            self.lbl_dur_source.set_value(project.duration_source)
            self.scene_combo.blockSignals(True)
            self.scene_combo.clear()
            for s in project.scenes:
                self.scene_combo.addItem(f"{s.name}  ({s.start:.2f}s)", None)
            self.scene_combo.blockSignals(False)
            if project.scenes:
                self.scene_combo.setCurrentIndex(0)
                self._update_scene_info(0)
        finally:
            self._loading = False

    def set_last_render(self, text: str) -> None:
        self.lbl_last_render.set_value(text)
        self.lbl_last_render.setToolTip(text)

    def _update_composition_note_for(self, project) -> None:
        """Show the source-vs-canvas warning for the loaded project."""
        src_w = getattr(project, "source_width", 0) or project.width
        src_h = getattr(project, "source_height", 0) or project.height
        mode = self.composition_combo.currentData() or "fit"
        warning = aspect_ratio.composition_warning(src_w, src_h, project.width, project.height, mode)
        self.lbl_composition_note.setText(warning)

    def set_quality(self, quality: str) -> None:
        idx = self.quality_combo.findData(quality)
        if idx >= 0:
            self.quality_combo.blockSignals(True)
            self.quality_combo.setCurrentIndex(idx)
            self.quality_combo.blockSignals(False)

    def set_preview_scale(self, mode: str, custom_zoom: int = 60) -> None:
        idx = self.preview_scale_combo.findData(mode)
        if idx < 0:
            idx = 0
        self.preview_scale_combo.blockSignals(True)
        self.preview_scale_combo.setCurrentIndex(idx)
        self.preview_scale_combo.blockSignals(False)
        if custom_zoom:
            self.preview_zoom_spin.blockSignals(True)
            self.preview_zoom_spin.setValue(int(custom_zoom))
            self.preview_zoom_spin.blockSignals(False)

    def set_render_mode(self, mode: str) -> None:
        idx = self.render_mode_combo.findData(mode)
        if idx >= 0:
            self.render_mode_combo.blockSignals(True)
            self.render_mode_combo.setCurrentIndex(idx)
            self.render_mode_combo.blockSignals(False)

    def preview_scale(self) -> tuple:
        return self.preview_scale_combo.currentData() or "fit", int(self.preview_zoom_spin.value())

    def _emit_preview_scale(self) -> None:
        mode, zoom = self.preview_scale()
        self.preview_scale_changed.emit(mode, zoom)

    # ------------------------------------------------------------------
    @staticmethod
    def _short(path: Path) -> str:
        s = str(path)
        return s if len(s) <= 46 else "…" + s[-45:]

    def _update_frames(self) -> None:
        if not self.project:
            return
        fps = self.fps_combo.currentData() or self.project.fps
        self.lbl_frames.set_value(f"{int(round(self.duration_spin.value() * fps))} frames @ {fps} fps")

    def _sync_orientation(self) -> None:
        w, h = self.width_spin.value(), self.height_spin.value()
        mode = "square" if w == h else ("portrait" if h > w else "landscape")
        idx = self.orient_combo.findData(mode)
        self.orient_combo.blockSignals(True)
        self.orient_combo.setCurrentIndex(idx)
        self.orient_combo.blockSignals(False)
        key = aspect_ratio.match_preset(w, h)
        idx = self.aspect_combo.findData(key)
        self.aspect_combo.blockSignals(True)
        self.aspect_combo.setCurrentIndex(idx if idx >= 0 else self.aspect_combo.count() - 1)
        self.aspect_combo.blockSignals(False)

    def _update_canvas_ratio(self) -> None:
        w, h = self.width_spin.value(), self.height_spin.value()
        self.lbl_canvas_ratio.set_value(f"{aspect_ratio.ratio_label(w, h)}  ·  {w} × {h}")

    def _composition_changed(self) -> None:
        if self._loading:
            return
        mode = self.composition_combo.currentData() or "fit"
        if self.project is not None:
            src_w, src_h = getattr(self.project, "source_width", 0), getattr(self.project, "source_height", 0)
            warning = aspect_ratio.composition_warning(
                src_w or self.project.width, src_h or self.project.height,
                self.width_spin.value(), self.height_spin.value(), mode)
        else:
            warning = ""
        self.lbl_composition_note.setText(warning)
        self.composition_changed.emit(mode)

    def composition(self) -> str:
        return self.composition_combo.currentData() or "fit"

    def set_composition(self, mode: str) -> None:
        idx = self.composition_combo.findData(mode)
        if idx >= 0:
            self.composition_combo.blockSignals(True)
            self.composition_combo.setCurrentIndex(idx)
            self.composition_combo.blockSignals(False)

    def _canvas_dimensions_changed(self, _value: int) -> None:
        self._sync_orientation()
        self._update_canvas_ratio()
        self._emit_changed()

    def _sync_viewport_controls(self) -> None:
        name = str(self.viewport_combo.currentData() or "Output frame")
        kind = self._viewport_presets.get(name, ("output", 0, 0))[0]
        self.viewport_custom_width.setVisible(kind == "custom")
        self.viewport_custom_height.setVisible(kind == "custom")
        self.lbl_viewport_mode.setText(name)

    def _viewport_selected(self, _index: int) -> None:
        name = str(self.viewport_combo.currentData() or "Output frame")
        kind = self._viewport_presets.get(name, ("output", 0, 0))[0]
        self.viewport_custom_width.setVisible(kind == "custom")
        self.viewport_custom_height.setVisible(kind == "custom")
        self.lbl_viewport_mode.setText(name)
        if kind == "custom":
            self._custom_viewport_changed()
        else:
            self.viewport_changed.emit(name)

    def _custom_viewport_changed(self, _value: int = 0) -> None:
        if str(self.viewport_combo.currentData()) != "Custom viewport...":
            return
        self.lbl_viewport_mode.setText(
            f"{self.viewport_custom_width.value()} × {self.viewport_custom_height.value()}"
        )
        self.viewport_changed.emit("custom")

    def set_viewport_preset(self, preset: str) -> None:
        index = self.viewport_combo.findData(preset)
        self.viewport_combo.blockSignals(True)
        self.viewport_combo.setCurrentIndex(index if index >= 0 else 0)
        self.viewport_combo.blockSignals(False)
        self._viewport_selected(self.viewport_combo.currentIndex())

    def viewport_size(self) -> tuple:
        name = str(self.viewport_combo.currentData() or "Output frame")
        kind, width, height = self._viewport_presets.get(name, ("output", 0, 0))
        if kind == "custom":
            return self.viewport_custom_width.value(), self.viewport_custom_height.value()
        if kind == "output":
            return self.width_spin.value(), self.height_spin.value()
        return int(width), int(height)

    def set_fit_info(self, text: str) -> None:
        self.lbl_fit_info.setText(text)

    def _apply_aspect(self) -> None:
        """Aspect preset chosen: adopt its exact resolution for the project canvas."""
        if self._loading:
            return
        preset = aspect_ratio.preset(self.aspect_combo.currentData() or "")
        if preset is None or preset.is_custom:
            # Custom keeps the current numbers; the user types the resolution.
            self._update_canvas_ratio()
            return
        self.width_spin.blockSignals(True)
        self.height_spin.blockSignals(True)
        self.width_spin.setValue(preset.width)
        self.height_spin.setValue(preset.height)
        self.width_spin.blockSignals(False)
        self.height_spin.blockSignals(False)
        self._sync_orientation()
        self._update_canvas_ratio()
        self._emit_changed()

    def _apply_orientation(self) -> None:
        if self._loading:
            return
        mode = self.orient_combo.currentData()
        w, h = self.width_spin.value(), self.height_spin.value()
        if mode == "portrait" and w > h:
            self.width_spin.setValue(h)
            self.height_spin.setValue(w)
        elif mode == "landscape" and h > w:
            self.width_spin.setValue(h)
            self.height_spin.setValue(w)
        elif mode == "square" and w != h:
            self.height_spin.setValue(w)
        key = aspect_ratio.match_preset(self.width_spin.value(), self.height_spin.value())
        self.aspect_combo.blockSignals(True)
        self.aspect_combo.setCurrentIndex(max(0, self.aspect_combo.findData(key)))
        self.aspect_combo.blockSignals(False)
        self._update_canvas_ratio()
        self._emit_changed()

    def _scene_changed(self, index: int) -> None:
        if self._loading or index < 0:
            return
        self._update_scene_info(index)
        self.scene_selected.emit(index)

    def _update_scene_info(self, index: int) -> None:
        if not self.project or index >= len(self.project.scenes):
            self.lbl_scene_range.set_value("—")
            self.lbl_scene_frames.set_value("—")
            return
        s = self.project.scenes[index]
        self.lbl_scene_range.set_value(f"{s.start:.2f}s → {s.start + s.duration:.2f}s")
        frames = int(round(s.duration * self.project.fps))
        self.lbl_scene_frames.set_value(f"{frames} frames")

    def select_scene(self, index: int) -> None:
        if 0 <= index < self.scene_combo.count():
            self.scene_combo.setCurrentIndex(index)

    # ------------------------------------------------------------------
    def _notify_manual(self, field_name: str) -> None:
        if not self._loading:
            self.manual_setting_changed.emit(field_name)

    def current_settings_dict(self, default_duration: float = 15.0) -> dict:
        """Read current Inspector UI settings as plain values for prompt resolution."""
        w = int(self.width_spin.value() or 1920)
        h = int(self.height_spin.value() or 1080)
        fps = int(self.fps_combo.currentData() or 30)
        dur = float(self.duration_spin.value() or default_duration)
        if self.fps_combo.currentIndex() < 0:
            fps = 30
        return {
            "width": w,
            "height": h,
            "aspect_ratio": aspect_ratio.ratio_label(w, h),
            "fps": fps,
            "duration": dur if dur > 0 else float(default_duration),
        }

    def apply_canvas_timing(self, width: int, height: int, fps: int, duration: float,
                            *, emit: bool = False) -> None:
        """Synchronize Inspector controls without triggering manual-override tracking."""
        was_loading = self._loading
        self._loading = True
        try:
            self.width_spin.setValue(int(width))
            self.height_spin.setValue(int(height))
            key = aspect_ratio.match_preset(int(width), int(height))
            self.aspect_combo.setCurrentIndex(max(0, self.aspect_combo.findData(key)))
            idx = self.fps_combo.findData(int(fps))
            if idx < 0:
                self.fps_combo.addItem(f"{int(fps)} fps", int(fps))
                idx = self.fps_combo.count() - 1
            self.fps_combo.setCurrentIndex(max(0, idx))
            self.duration_spin.setValue(float(duration))
            self._sync_orientation()
            self._update_canvas_ratio()
            self._update_frames()
        finally:
            self._loading = was_loading
        if emit:
            self._emit_changed()

    def _emit_changed(self) -> None:
        if self._loading or self.project is None:
            return
        p = self.project
        p.name = self.name_edit.text().strip() or p.name
        p.set_canvas(self.width_spin.value(), self.height_spin.value(), self.aspect_combo.currentData())
        bg = self.bg_edit.text().strip()
        p.background = bg or "#000000"
        p.fps = int(self.fps_combo.currentData() or p.fps)
        if abs(self.duration_spin.value() - p.duration) > 1e-6:
            p.set_duration(self.duration_spin.value(), "user")
            p.scenes = []
            p.ensure_scenes()
            self.scene_combo.blockSignals(True)
            self.scene_combo.clear()
            for s in p.scenes:
                self.scene_combo.addItem(f"{s.name}  ({s.start:.2f}s)", None)
            self.scene_combo.blockSignals(False)
            self.scene_combo.blockSignals(False)
        self._sync_orientation()
        self._update_frames()
        self._update_canvas_ratio()
        self._update_scene_info(self.scene_combo.currentIndex())
        self._update_composition_note_for(p)
        self.project_changed.emit()
