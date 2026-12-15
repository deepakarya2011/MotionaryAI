"""Small reusable widgets: panel frames, chips, switch buttons, ghost buttons."""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)


class Panel(QFrame):
    """Panel with a compact header bar and a content layout."""

    def __init__(self, title: str, parent=None, margins=(10, 8, 10, 10), spacing: int = 8):
        super().__init__(parent)
        self.setObjectName("Panel")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.header = QFrame()
        self.header.setObjectName("PanelHeader")
        self.header.setMinimumHeight(28)
        self.header.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        header_layout = QHBoxLayout(self.header)
        header_layout.setContentsMargins(10, 0, 6, 0)
        header_layout.setSpacing(6)
        self.title_label = QLabel(title.upper())
        self.title_label.setObjectName("PanelTitle")
        header_layout.addWidget(self.title_label)
        header_layout.addStretch(1)
        self.header_layout = header_layout
        outer.addWidget(self.header)

        self.body = QWidget()
        self.layout_ = QVBoxLayout(self.body)
        self.layout_.setContentsMargins(*margins)
        self.layout_.setSpacing(spacing)
        outer.addWidget(self.body, 1)

    def add_widget(self, widget: QWidget, stretch: int = 0):
        self.layout_.addWidget(widget, stretch)
        return widget

    def add_layout(self, layout, stretch: int = 0):
        self.layout_.addLayout(layout, stretch)
        return layout

    def add_header_widget(self, widget: QWidget) -> QWidget:
        self.header_layout.addWidget(widget)
        return widget


class Chip(QLabel):
    def __init__(self, text: str = "", kind: str = "neutral", parent=None):
        super().__init__(text, parent)
        self._kind = kind
        self.set_kind(kind)
        self.setAlignment(Qt.AlignCenter)

    def set_kind(self, kind: str) -> None:
        self._kind = kind
        self.setObjectName({"ok": "ChipOk", "warn": "ChipWarn"}.get(kind, "Chip"))
        self.style().unpolish(self)
        self.style().polish(self)


class IconButton(QPushButton):
    """Square or compact pill button used for playback / preview toolbar controls."""

    def __init__(self, text: str, tooltip: str = "", checkable: bool = False, width: int = 30,
                 object_name: str = "IconButton", parent=None):
        super().__init__(text, parent)
        self._base_width = int(width)
        self.setObjectName(object_name)
        self.setToolTip(tooltip)
        self.setCheckable(checkable)
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Minimum)
        self.setMinimumSize(self.minimumSizeHint())

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt API
        hint = super().sizeHint()
        fm = self.fontMetrics()
        text = self.text() or ""
        text_w = fm.horizontalAdvance(text) + (18 if len(text) > 2 else 8)
        w = max(hint.width(), self._base_width, text_w)
        h = max(hint.height(), 28, fm.height() + 10)
        return QSize(w, h)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt API
        return self.sizeHint()


class ToolbarRow(QWidget):
    def __init__(self, parent=None, spacing: int = 4):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(spacing)
        self.layout_ = lay


class LabeledValue(QWidget):
    """'LABEL / value' stack used in the inspector."""

    def __init__(self, label: str, value: str = "—", parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(1)
        self.caption = QLabel(label.upper())
        self.caption.setObjectName("Muted")
        self.value = QLabel(value)
        self.value.setObjectName("Mono")
        self.value.setWordWrap(True)
        lay.addWidget(self.caption)
        lay.addWidget(self.value)

    def set_value(self, text: str) -> None:
        self.value.setText(text or "—")


class HLine(QFrame):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("HSep")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)


class ClickableLabel(QLabel):
    clicked = Signal()

    def mousePressEvent(self, event):  # noqa: N802 - Qt API
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)
