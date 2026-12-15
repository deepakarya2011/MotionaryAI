"""Top navigation bar: logo, file actions and status chips."""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy,
                               QVBoxLayout, QWidget)

from ui.settings_layout import FlowLayout
from config.settings import asset_path


class TopBar(QFrame):
    new_project = Signal()
    open_project = Signal()
    open_recent = Signal()
    save_project = Signal()
    settings_requested = Signal()
    help_requested = Signal()
    render_requested = Signal()

    #: Below this width the bar switches to compact labels instead of letting
    #: buttons overlap (the header lives in the central column, which the side
    #: docks narrow on smaller windows).
    COMPACT_BELOW = 1060
    #: Width at which every label is shown in full again.
    FULL_ABOVE = 1180
    #: Width below which the project/FFmpeg status chips are hidden.
    CHIPS_BELOW = 900

    _FULL_LABELS = {
        "btn_new": "New Project",
        "btn_open": "Open Project",
        "btn_recent": "Recent ▾",
        "btn_save": "Save Project",
        "btn_render": "Render Video",
        "btn_help": "Help",
        "btn_settings": "Settings",
    }
    _COMPACT_LABELS = {
        "btn_new": "New",
        "btn_open": "Open",
        "btn_recent": "Recent ▾",
        "btn_save": "Save",
        "btn_render": "Render",
        "btn_help": "Help",
        "btn_settings": "⚙",
    }

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("TopBar")
        self.setMinimumHeight(44)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        lay = FlowLayout(margin=0, hspacing=6, vspacing=6)
        lay.setContentsMargins(12, 6, 12, 6)
        self.setLayout(lay)

        brand_host = QWidget()
        brand_row = QHBoxLayout(brand_host)
        brand_row.setContentsMargins(0, 0, 8, 0)
        brand_row.setSpacing(8)
        badge = QLabel()
        badge.setObjectName("LogoBadge")
        badge.setAlignment(Qt.AlignCenter)
        logo = QPixmap(str(asset_path("logo.webp")))
        if not logo.isNull():
            badge.setPixmap(logo.scaled(34, 34, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            badge.setFixedSize(38, 38)
        else:
            badge.setText("m")
        brand_row.addWidget(badge)

        names = QVBoxLayout()
        names.setSpacing(0)
        name = QLabel("motionaryAI")
        name.setObjectName("AppName")
        tag = QLabel("AI motion graphics → video")
        tag.setObjectName("AppTag")
        names.addWidget(name)
        names.addWidget(tag)
        brand_row.addLayout(names)
        self._brand_badge = badge
        self._brand_labels = (name, tag)
        self._brand = names
        self._brand_host = brand_host
        lay.addWidget(brand_host)

        def button(text: str, tooltip: str, primary: bool = False) -> QPushButton:
            btn = QPushButton(text)
            btn.setObjectName("PrimaryButton" if primary else "GhostButton")
            btn.setToolTip(tooltip)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setMinimumHeight(28)
            width_hint = max(btn.sizeHint().width(), btn.fontMetrics().horizontalAdvance(text) + 28)
            btn.setMinimumWidth(width_hint)
            btn.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
            return btn

        self.btn_new = button("New Project", "Create a new motion project folder (Ctrl+N)")
        self.btn_open = button("Open Project", "Import a project folder (Ctrl+O)", primary=True)
        self.btn_recent = button("Recent ▾", "Open a recent project")
        self.btn_save = button("Save Project", "Save project settings to motionforge.json (Ctrl+S)")
        self.btn_settings = button("Settings", "FFmpeg paths, encoder and system info")
        self.btn_help = button("Help", "Workflow, MotionForge API docs and shortcuts (F1)")
        for b in (self.btn_new, self.btn_open, self.btn_recent, self.btn_save):
            lay.addWidget(b)
        self.status_chip = QLabel("No project")
        self.status_chip.setObjectName("Chip")
        lay.addWidget(self.status_chip)
        self.ffmpeg_chip = QLabel("FFmpeg: …")
        self.ffmpeg_chip.setObjectName("Chip")
        lay.addWidget(self.ffmpeg_chip)



        self.btn_render = button("Render Video", "Open export settings and queue a render (Ctrl+R)", primary=True)
        self.btn_render.setObjectName("RecordButton")
        lay.addWidget(self.btn_render)
        lay.addWidget(self.btn_settings)
        lay.addWidget(self.btn_help)

        self.btn_new.clicked.connect(self.new_project.emit)
        self.btn_open.clicked.connect(self.open_project.emit)
        self.btn_recent.clicked.connect(self.open_recent.emit)
        self.btn_save.clicked.connect(self.save_project.emit)
        self.btn_settings.clicked.connect(self.settings_requested.emit)
        self.btn_help.clicked.connect(self.help_requested.emit)
        self.btn_render.clicked.connect(self.render_requested.emit)

        # Preserve natural button widths so important labels never clip. Status
        # chips stay compact when space is constrained.
        for chip in (self.status_chip, self.ffmpeg_chip):
            chip.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Preferred)

    def minimumSizeHint(self):  # noqa: N802 - Qt API
        hint = super().minimumSizeHint()
        return QSize(min(hint.width(), 480), hint.height())

    def resizeEvent(self, event):  # noqa: N802 - Qt API
        super().resizeEvent(event)
        width = self.width()
        self._brand_badge.setVisible(width >= 680)
        for label in self._brand_labels:
            label.setVisible(width >= self.FULL_ABOVE)
        self._brand_host.setVisible(width >= 680)
        self.status_chip.setVisible(width >= self.CHIPS_BELOW)
        self.ffmpeg_chip.setVisible(width >= self.FULL_ABOVE)
        compact = width < self.COMPACT_BELOW
        if compact != getattr(self, "_compact", None):
            self._compact = compact
            labels = self._COMPACT_LABELS if compact else self._FULL_LABELS
            for name, text in labels.items():
                button = getattr(self, name, None)
                if button is None:
                    continue
                button.setText(text)
                width_hint = max(button.sizeHint().width(), button.fontMetrics().horizontalAdvance(text) + 28)
                button.setMinimumWidth(width_hint)
        self.updateGeometry()

    # ------------------------------------------------------------------
    def set_project_status(self, text: str, kind: str = "neutral") -> None:
        self.status_chip.setText(text)
        self.status_chip.setObjectName({"ok": "ChipOk", "warn": "ChipWarn"}.get(kind, "Chip"))
        self.status_chip.style().unpolish(self.status_chip)
        self.status_chip.style().polish(self.status_chip)

    def set_ffmpeg_status(self, text: str, kind: str = "neutral") -> None:
        self.ffmpeg_chip.setText(text)
        self.ffmpeg_chip.setObjectName({"ok": "ChipOk", "warn": "ChipWarn"}.get(kind, "Chip"))
        self.ffmpeg_chip.style().unpolish(self.ffmpeg_chip)
        self.ffmpeg_chip.style().polish(self.ffmpeg_chip)

    def set_render_enabled(self, enabled: bool) -> None:
        self.btn_render.setEnabled(enabled)
        self.btn_save.setEnabled(enabled)
