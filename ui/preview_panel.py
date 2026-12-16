"""Preview panel: embedded Chromium (Qt WebEngine) + playback transport."""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, QSignalBlocker, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QPushButton,
    QSpinBox,
    QSlider,
    QSplitter,
    QStackedWidget,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from config.settings import PREVIEW_QUALITY_LABELS, PREVIEW_RESOLUTIONS, asset_path
from core.project_manager import MotionForgeProject
from ui.settings_layout import (
    FlowWidget,
    configure_combobox_popups,
    ensure_button_width,
    install_wheel_guard,
)
from ui.widgets import IconButton, Panel
from utils.ffmpeg_utils import timecode_string
from utils.logger import get_logger

log = get_logger("preview")


def create_web_view(parent=None):
    """Lazy import of QtWebEngine (it must be imported after QApplication exists)."""
    from PySide6.QtWebEngineWidgets import QWebEngineView

    view = QWebEngineView(parent)
    view.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
    view.setMinimumSize(120, 100)
    return view


class PreviewPanel(QWidget):
    """Live animation preview with transport controls and timeline scrubbing."""

    play_toggled = Signal(bool)      # True = playing
    restart_requested = Signal()
    seek_requested = Signal(float)   # seconds
    fullscreen_toggled = Signal(bool)
    inspect_requested = Signal()
    stage_selected = Signal(str)     # "preview" | "inspect"
    zoom_changed = Signal(int)       # percent, 0 = fit
    quality_changed = Signal(str)    # preview quality label (preview rendering only)
    output_format_changed = Signal(int, int)  # compatibility; output is project canvas
    viewport_changed = Signal(str)   # responsive browser viewport preset
    preview_panel_resized = Signal(int)  # splitter size changed
    display_resized = Signal()           # available preview display size changed
    new_project_requested = Signal()
    open_project_requested = Signal()
    import_media_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.project: Optional[MotionForgeProject] = None
        self.duration = 10.0
        self.fps = 60
        self.current_time = 0.0
        self.playing = False
        self.zoom = 0
        self._stage = "preview"
        self._last_scrub_range = None
        self._viewport_presets = {
            "Output frame": ("output", 0, 0),
            "Desktop 1440 x 900": ("desktop", 1440, 900),
            "Laptop 1280 x 800": ("laptop", 1280, 800),
            "Tablet 834 x 1112": ("tablet", 834, 1112),
            "Mobile 390 x 844": ("mobile", 390, 844),
            "Custom viewport...": ("custom", 0, 0),
        }
        self._viewport_preset = "Output frame"
        self._custom_viewport = (1280, 800)
        self._preview_width, self._preview_height = 1920, 1080
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        panel = Panel("Preview", margins=(0, 0, 0, 8))
        self.tab_preview = IconButton("Live", "Live preview stage", checkable=True, width=66)
        self.tab_preview.setChecked(True)
        self.tab_inspect = IconButton("Inspect", "Inspect a rendered frame", checkable=True, width=78)
        self.tab_preview.clicked.connect(lambda: self.set_stage("preview"))
        self.tab_inspect.clicked.connect(lambda: self.set_stage("inspect"))
        panel.add_header_widget(self.tab_inspect)
        panel.add_header_widget(self.tab_preview)
        self.status_chip = QLabel("No project")
        self.status_chip.setObjectName("Chip")
        panel.add_header_widget(self.status_chip)
        self.control_chip = QLabel("—")
        self.control_chip.setObjectName("Chip")

        # Output frame, responsive viewport and scaling settings live in the
        # Inspector so the live canvas gets the full vertical preview area.

        # -- stage -----------------------------------------------------
        self.stack = QStackedWidget()
        self.welcome_page = self._build_welcome_page()
        self.stack.addWidget(self.welcome_page)

        self.preview_splitter = QSplitter(Qt.Horizontal)
        self.preview_splitter.setChildrenCollapsible(False)
        self.preview_splitter.setHandleWidth(5)
        self.view = create_web_view()
        self.view.setMinimumSize(120, 100)
        self.preview_splitter.addWidget(self.view)

        self.inspect_page = QWidget()
        inspect_layout = QVBoxLayout(self.inspect_page)
        inspect_layout.setContentsMargins(12, 12, 12, 12)
        self.inspect_label = QLabel("Inspect: load a project, then render a still frame at the playhead.")
        self.inspect_label.setAlignment(Qt.AlignCenter)
        self.inspect_label.setObjectName("Muted")

        self._pixmap: Optional[QPixmap] = None
        # A long placeholder sentence would otherwise force the whole preview
        # panel (and the main window) to stay ~800 px wide.
        self.inspect_label.setWordWrap(True)
        self.inspect_label.setMinimumSize(120, 100)
        inspect_layout.addWidget(self.inspect_label, 1)
        self.preview_splitter.addWidget(self.inspect_page)
        self.preview_splitter.setStretchFactor(0, 1)
        self.preview_splitter.setStretchFactor(1, 0)
        self.preview_splitter.setSizes([900, 0])
        # Both panes must collapse freely; otherwise the hidden Inspect pane keeps
        # demanding space and the preview cannot use the whole area.
        self.preview_splitter.setChildrenCollapsible(True)
        self.preview_splitter.splitterMoved.connect(self._on_preview_splitter_moved)
        self.stack.addWidget(self.preview_splitter)
        self.stack.setCurrentIndex(0)
        panel.add_widget(self.stack, 1)

        # -- transport -------------------------------------------------
        transport = FlowWidget(hspacing=6, vspacing=6)
        transport.setContentsMargins(10, 4, 10, 2)

        self.btn_restart = IconButton("⟲", "Restart animation (Home)")
        self.btn_play = IconButton("▶", "Play / Pause (Space)", width=32, object_name="PlayButton")
        self.btn_inspect = IconButton("◉", "Render current frame as a still (Inspect)")
        transport.addWidget(self.btn_restart)
        transport.addWidget(self.btn_play)
        transport.addWidget(self.btn_inspect)

        transport.addWidget(QLabel("Zoom"))
        self.zoom_combo = QComboBox()
        for name, pct in PREVIEW_RESOLUTIONS.items():
            self.zoom_combo.addItem(name, pct)
        self.zoom_combo.addItem("Custom…", ("custom", 0))
        self.zoom_combo.setMinimumWidth(92)
        transport.addWidget(self.zoom_combo)
        self.custom_zoom_spin = QSpinBox()
        self.custom_zoom_spin.setRange(5, 400)
        self.custom_zoom_spin.setValue(60)
        self.custom_zoom_spin.setSuffix(" %")
        self.custom_zoom_spin.setMinimumWidth(72)
        self.custom_zoom_spin.setToolTip("Custom preview zoom (only used by the Custom zoom entry)")
        self.custom_zoom_spin.valueChanged.connect(self._custom_zoom_changed)
        transport.addWidget(self.custom_zoom_spin)

        transport.addWidget(QLabel("Quality"))
        self.quality_combo = QComboBox()
        for name in PREVIEW_QUALITY_LABELS:
            self.quality_combo.addItem(name, name)
        self.quality_combo.setMinimumWidth(116)
        self.quality_combo.setToolTip(
            "Preview render resolution only. The exported video always uses the "
            "full project resolution from Render Settings."
        )
        transport.addWidget(self.quality_combo)

        self.btn_fullscreen = IconButton("⛶", "Toggle fullscreen preview (F11)", checkable=True)
        transport.addWidget(self.btn_fullscreen)

        self.time_label = QLabel("00:00:00")
        self.time_label.setObjectName("TimeLabel")
        self.time_label.setAlignment(Qt.AlignCenter)
        transport.addWidget(self.time_label)
        self.frame_label = QLabel("Frame 0 / 0")
        self.frame_label.setObjectName("TimeSub")
        transport.addWidget(self.frame_label)
        transport.addWidget(self.control_chip)
        panel.add_widget(transport)

        # -- scrubber --------------------------------------------------
        scrub_row = QHBoxLayout()
        scrub_row.setContentsMargins(10, 2, 10, 0)
        scrub_row.setSpacing(8)
        self.slider_start = QLabel("00:00:00")
        self.slider_start.setObjectName("TimeSub")
        self.slider_end = QLabel("00:00:00")
        self.slider_end.setObjectName("TimeSub")
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, 600)
        self.slider.setSingleStep(1)
        self.slider.setPageStep(30)
        self.slider.setTracking(True)
        scrub_row.addWidget(self.slider_start)
        scrub_row.addWidget(self.slider, 1)
        scrub_row.addWidget(self.slider_end)
        panel.add_layout(scrub_row)

        root.addWidget(panel, 1)

        # wiring
        self.btn_play.clicked.connect(lambda: self.play_toggled.emit(not self.playing))
        self.btn_restart.clicked.connect(self.restart_requested.emit)
        self.btn_fullscreen.clicked.connect(
            lambda checked: (self.btn_fullscreen.setChecked(checked), self.fullscreen_toggled.emit(checked))
        )
        self.btn_inspect.clicked.connect(self.inspect_requested.emit)
        self.quality_combo.currentIndexChanged.connect(
            lambda _: self.quality_changed.emit(str(self.quality_combo.currentData()))
        )
        self.zoom_combo.currentIndexChanged.connect(
            lambda _: self.zoom_changed.emit(self.custom_zoom_spin.value() if self.zoom_mode() == "custom"
                                             else 0)
        )

        self._scrubbing = False
        # Qt sliders jump by PageStep on a plain click and only report movement
        # once a thumb exists; take over the mouse so a click seeks to the exact
        # clicked position and dragging tracks the cursor.  The slider value is
        # the playhead mirror (milliseconds), so the mapping stays 1:1.
        self.slider.mousePressEvent = self._slider_press
        self.slider.mouseMoveEvent = self._slider_move
        self.slider.mouseReleaseEvent = self._slider_release
        self.slider.sliderMoved.connect(self._on_scrub)
        # Preview transport must not change zoom/quality/template on hover-wheel.
        install_wheel_guard(self)
        configure_combobox_popups(self)



    def _build_welcome_page(self) -> QFrame:
        stage = QFrame()
        stage.setObjectName("WelcomeStage")
        stage_lay = QVBoxLayout(stage)
        stage_lay.setContentsMargins(24, 24, 24, 24)
        stage_lay.addStretch(1)

        card = QFrame()
        card.setObjectName("WelcomeCard")
        card.setMinimumWidth(420)
        card.setMaximumWidth(640)
        card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        card_lay = QVBoxLayout(card)
        card_lay.setContentsMargins(24, 22, 24, 20)
        card_lay.setSpacing(12)

        logo_lbl = QLabel()
        logo_lbl.setAlignment(Qt.AlignCenter)
        pix = QPixmap(str(asset_path("logo.webp")))
        if not pix.isNull():
            logo_lbl.setPixmap(pix.scaled(52, 52, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            card_lay.addWidget(logo_lbl)

        title = QLabel("MotionaryAI Studio")
        title.setObjectName("WelcomeTitle")
        title.setAlignment(Qt.AlignCenter)
        card_lay.addWidget(title)

        sub = QLabel(
            "Open an existing HTML/CSS/JS motion project, create a new composition, "
            "or bring in video and voiceover media with AI Motion or V&M."
        )
        sub.setObjectName("WelcomeSubtitle")
        sub.setWordWrap(True)
        sub.setAlignment(Qt.AlignCenter)
        card_lay.addWidget(sub)

        actions_col = QVBoxLayout()
        actions_col.setContentsMargins(24, 6, 24, 4)
        actions_col.setSpacing(8)
        self.btn_welcome_new = QPushButton("Create New Project")
        self.btn_welcome_new.setObjectName("PrimaryButton")
        self.btn_welcome_new.setCursor(Qt.PointingHandCursor)
        self.btn_welcome_new.clicked.connect(self.new_project_requested.emit)
        self.btn_welcome_open = QPushButton("Open Existing Project")
        self.btn_welcome_open.setObjectName("GhostButton")
        self.btn_welcome_open.setCursor(Qt.PointingHandCursor)
        self.btn_welcome_open.clicked.connect(self.open_project_requested.emit)
        self.btn_welcome_import = QPushButton("Import Media")
        self.btn_welcome_import.setObjectName("GhostButton")
        self.btn_welcome_import.setCursor(Qt.PointingHandCursor)
        self.btn_welcome_import.clicked.connect(self.import_media_requested.emit)
        for btn in (self.btn_welcome_new, self.btn_welcome_open, self.btn_welcome_import):
            ensure_button_width(btn, extra=24)
            btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            actions_col.addWidget(btn)
        card_lay.addLayout(actions_col)

        tips = QLabel("Ctrl+N New Project  ·  Ctrl+O Open  ·  Space Play / Pause  ·  Ctrl+R Render")
        tips.setObjectName("Muted")
        tips.setWordWrap(True)
        tips.setAlignment(Qt.AlignCenter)
        card_lay.addWidget(tips)

        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(card, 1)
        row.addStretch(1)
        stage_lay.addLayout(row)
        stage_lay.addStretch(1)
        return stage

    def _on_preview_splitter_moved(self, position: int, _index: int) -> None:
        self.preview_panel_resized.emit(position)

    def output_frame(self) -> tuple:
        if self.project is not None:
            return int(self.project.width), int(self.project.height)
        return self._preview_width, self._preview_height
    def viewport_size(self) -> tuple:
        kind, width, height = self._viewport_presets.get(self._viewport_preset, ("output", 0, 0))
        if kind == "custom":
            return self._custom_viewport
        if kind == "output":
            return self.output_frame()
        return int(width), int(height)

    def set_preview_settings(self, template: str, width: int, height: int, viewport: str) -> None:
        # Restore the independent website viewport only. Output resolution is
        # authoritative on MotionForgeProject, not a persisted preview duplicate.
        self._viewport_preset = viewport if viewport in self._viewport_presets else "Output frame"
        self.viewport_changed.emit(self._viewport_preset)

    def _set_output_frame(self, width: int, height: int) -> None:
        self._preview_width, self._preview_height = max(2, int(width)), max(2, int(height))
        self.output_format_changed.emit(self._preview_width, self._preview_height)

    # ------------------------------------------------------------------
    def set_stage(self, stage: str) -> None:
        self._stage = stage
        self.tab_preview.setChecked(stage == "preview")
        self.tab_inspect.setChecked(stage == "inspect")
        self.preview_splitter.setSizes([900, 0] if stage == "preview" else [0, 900])
        self.stage_selected.emit(stage)

    # ------------------------------------------------------------------
    def set_project(self, project: Optional[MotionForgeProject]) -> None:
        self.project = project
        if project is None:
            self.stack.setCurrentIndex(0)
            self.duration, self.fps = 10.0, 60
            self.set_status("No project", "neutral")
            self.set_control("—", "neutral")
        else:
            self.stack.setCurrentIndex(1)
            self._preview_width, self._preview_height = int(project.width), int(project.height)
            self.set_timing(project.duration, project.fps)
            self.set_status(project.name, "neutral")
        self.update_time(0.0)

    def set_timing(self, duration: float, fps: int) -> None:
        self.duration = max(0.1, float(duration))
        self.fps = max(1, int(fps))
        self.slider.setRange(0, int(round(self.duration * 1000)))
        self.slider_end.setText(timecode_string(self.duration, self.fps))
        self.update_time(self.current_time)

    def set_status(self, text: str, kind: str = "neutral") -> None:
        self.status_chip.setText(text)
        self.status_chip.setObjectName({"ok": "ChipOk", "warn": "ChipWarn"}.get(kind, "Chip"))
        self.status_chip.style().unpolish(self.status_chip)
        self.status_chip.style().polish(self.status_chip)

    def set_control(self, text: str, kind: str = "neutral") -> None:
        self.control_chip.setText(text)
        self.control_chip.setObjectName({"ok": "ChipOk", "warn": "ChipWarn"}.get(kind, "Chip"))
        self.control_chip.setToolTip(text)
        self.control_chip.style().unpolish(self.control_chip)
        self.control_chip.style().polish(self.control_chip)

    def set_playing(self, playing: bool) -> None:
        self.playing = playing
        self.btn_play.setText("❚❚" if playing else "▶")
        self.btn_play.setToolTip("Pause (Space)" if playing else "Play (Space)")

    def update_time(self, seconds: float) -> None:
        self.current_time = max(0.0, min(seconds, self.duration))
        # Programmatic updates must never emit slider signals that could
        # trigger a new seek request.  QSignalBlocker is used unconditionally
        # so that playback clock updates and seek-settled updates never leak
        # into the user-interaction path.
        with QSignalBlocker(self.slider):
            self.slider.setValue(int(round(self.current_time * 1000)))
        self.time_label.setText(timecode_string(self.current_time, self.fps))
        frame = int(round(self.current_time * self.fps))
        total = max(1, int(round(self.duration * self.fps)))
        self.frame_label.setText(f"Frame {min(frame, total)} / {total}")

    # ------------------------------------------------------------------
    # Scrubber: click = seek, drag = continuous seek, release = commit
    # ------------------------------------------------------------------
    def _slider_time(self, x: float) -> float:
        from PySide6.QtWidgets import QStyle

        opt = self._slider_style_option()
        pos = QStyle.sliderValueFromPosition(
            self.slider.minimum(), self.slider.maximum(), int(x), max(1, opt.rect.width()),
        )
        return pos / 1000.0

    def _slider_style_option(self):
        from PySide6.QtWidgets import QStyleOptionSlider

        opt = QStyleOptionSlider()
        self.slider.initStyleOption(opt)
        return opt

    def _slider_press(self, event):
        if event.button() != Qt.LeftButton or self.project is None:
            return
        self._scrubbing = True
        self.slider.setSliderDown(True)
        t = max(0.0, min(self._slider_time(event.position().x()), self.duration))
        self.update_time(t)
        self.seek_requested.emit(t)
        event.accept()

    def _slider_move(self, event):
        if not self._scrubbing:
            return
        t = max(0.0, min(self._slider_time(event.position().x()), self.duration))
        self.update_time(t)
        self.seek_requested.emit(t)
        event.accept()

    def _slider_release(self, event):
        if not self._scrubbing:
            return
        self._scrubbing = False
        self.slider.setSliderDown(False)
        t = max(0.0, min(self._slider_time(event.position().x()), self.duration))
        self.update_time(t)
        self.seek_requested.emit(t)
        event.accept()

    # ------------------------------------------------------------------
    def _on_scrub(self, value: int) -> None:
        self.update_time(value / 1000.0)
        self.seek_requested.emit(self.current_time)

    def _on_scrub_released(self) -> None:
        self._scrubbing = False
        self.seek_requested.emit(self.current_time)

    def _custom_zoom_changed(self, value: int) -> None:
        if self.zoom_mode() == "custom":
            self.zoom_changed.emit(int(value))

    # ------------------------------------------------------------------
    # Aspect-ratio aware preview scaling (Fit / Fill / 100% / Custom)
    # ------------------------------------------------------------------
    def set_preview_mode(self, mode: str, custom_zoom: int = 0) -> None:
        """Pick a zoom combo entry programmatically (no signal loop)."""
        target = None
        for i in range(self.zoom_combo.count()):
            data = self.zoom_combo.itemData(i)
            if mode == "custom" and isinstance(data, tuple):
                target = i
                break
            if mode != "custom" and data == mode:
                target = i
                break
        if target is None:
            return
        self.zoom_combo.blockSignals(True)
        self.zoom_combo.setCurrentIndex(target)
        self.zoom_combo.blockSignals(False)
        self.zoom_changed.emit(int(custom_zoom) if mode == "custom" and custom_zoom else 0)

    def zoom_mode(self) -> str:
        data = self.zoom_combo.currentData()
        return data if isinstance(data, str) else "fit"

    def custom_zoom(self) -> int:
        data = self.zoom_combo.currentData()
        return int(data[1]) if isinstance(data, tuple) else 0

    def set_preview_quality(self, label: str) -> None:
        """Select a preview quality entry without emitting the change signal."""
        index = self.quality_combo.findData(label)
        if index < 0:
            index = 0
        self.quality_combo.blockSignals(True)
        self.quality_combo.setCurrentIndex(index)
        self.quality_combo.blockSignals(False)

    def preview_quality(self) -> str:
        return str(self.quality_combo.currentData() or PREVIEW_QUALITY_LABELS[0])

    # ------------------------------------------------------------------
    def show_inspect_image(self, path: Path, caption: str = "") -> None:
        from PySide6.QtGui import QPixmap

        pix = QPixmap(str(path))
        if pix.isNull():
            self.inspect_label.setText("Could not load captured frame.")
            return
        self._pixmap = pix
        self._render_pixmap()
        self.inspect_label.setToolTip(caption)
        self.set_stage("inspect")

    def _render_pixmap(self) -> None:
        if self._pixmap is None:
            return
        available = self.inspect_page.size()
        scaled = self._pixmap.scaled(
            max(100, available.width() - 24), max(100, available.height() - 24),
            Qt.KeepAspectRatio, Qt.SmoothTransformation,
        )
        self.inspect_label.setPixmap(scaled)
        self.inspect_label.setText("")

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self.display_resized.emit()
        if self._stage == "inspect":
            self._render_pixmap()
