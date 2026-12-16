"""Shared, screen-aware layout helpers for settings dialogs.

Two independent problems solved here:

1. **Wheel-over-control value changes.**  Qt's stock ``QComboBox`` and
   ``QAbstractSpinBox`` handle ``wheelEvent`` themselves even when they are not
   focused, so scrolling a settings panel over a dropdown or a spin box silently
   changed the value (verified: combo 1 -> 2, spin 50 -> 49).  :class:`WheelGuard`
   swallows that wheel event, scrolls the enclosing ``QScrollArea`` instead, and
   leaves the value untouched.  Values still change by click, keyboard, or the
   spin arrows, which are the intentional paths.

2. **Dialogs taller than the screen.**  :func:`make_scrollable` moves the content
   into a vertical scroll area capped to the usable screen height, while the
   bottom button row stays outside it and remains visible.
"""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QSize, Qt
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QDialog,
    QFrame,
    QLayout,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

# Keeps guards alive for the lifetime of the widgets they guard.
_LIVE_GUARDS: list = []

# Qt modifier that makes wheel input deliberate: with Ctrl held the value still
# changes, which is the standard "I really mean it" path.
_INTENT_MODIFIER = Qt.ControlModifier


class WheelGuard(QObject):
    """Make one value control ignore wheel scrolling.

    Qt delivers a spin box's wheel event to its internal line edit, so the guard
    is installed on both the control and that child.
    """

    def __init__(self, control: QWidget, parent: QObject | None = None):
        super().__init__(parent if parent is not None else control)
        self._control = control
        control.installEventFilter(self)
        line_edit = getattr(control, "lineEdit", lambda: None)()
        if line_edit is not None:
            line_edit.installEventFilter(self)

    def eventFilter(self, obj, event):  # noqa: N802 - Qt API
        del obj  # the guarded control is captured in self._control
        if event.type() != QEvent.Wheel:
            return False
        if event.modifiers() & _INTENT_MODIFIER:
            return False   # Ctrl+wheel is an explicit adjustment
        self._scroll_outer(event)
        return True   # never let the control act on a plain wheel event

    def _scroll_outer(self, event) -> None:
        scroll = enclosing_scroll_area(self._control)
        if scroll is None:
            return
        bar = scroll.verticalScrollBar()
        if bar.maximum() <= bar.minimum():
            return
        # angleDelta is in 1/8 degree; 120 units = one notch.
        delta = event.angleDelta().y() or event.pixelDelta().y()
        if not delta:
            return
        steps = int(round(delta / 120.0)) or (1 if delta > 0 else -1)
        bar.setValue(bar.value() - steps * max(1, bar.singleStep() * 3))


def enclosing_scroll_area(widget: QWidget) -> Optional[QScrollArea]:
    parent = widget.parentWidget() if widget is not None else None
    while parent is not None:
        if isinstance(parent, QScrollArea):
            return parent
        parent = parent.parentWidget()
    return None


class FlowLayout(QLayout):
    """Responsive wrapping layout that moves items onto the next row when narrow."""

    def __init__(self, parent: QWidget | None = None, margin: int = 0, hspacing: int = 6, vspacing: int = 6):
        super().__init__(parent)
        self._items: list = []
        self._hspacing = hspacing
        self._vspacing = vspacing
        self.setContentsMargins(margin, margin, margin, margin)

    def addItem(self, item) -> None:  # noqa: N802 - Qt API
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):  # noqa: N802 - Qt API
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int):  # noqa: N802 - Qt API
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):  # noqa: N802 - Qt API
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:  # noqa: N802 - Qt API
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802 - Qt API
        return self._do_layout(QRect(0, 0, max(1, width), 0), test_only=True)

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802 - Qt API
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt API
        return self.minimumSize()

    def minimumSize(self) -> QSize:  # noqa: N802 - Qt API
        size = QSize(0, 0)
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        left, top, right, bottom = self.getContentsMargins()
        size += QSize(left + right, top + bottom)
        return size

    def _do_layout(self, rect: QRect, test_only: bool) -> int:
        left, top, right, bottom = self.getContentsMargins()
        effective = rect.adjusted(left, top, -right, -bottom)
        x = effective.x()
        y = effective.y()
        line_height = 0
        for item in self._items:
            widget = item.widget()
            if widget is not None and not widget.isVisibleTo(widget.parentWidget()) and test_only:
                # Include hidden widgets consistently if layout isn't shown yet
                if not widget.isVisible() and widget.parentWidget() and widget.parentWidget().isVisible():
                    continue
            hint = item.sizeHint().expandedTo(item.minimumSize())
            next_x = x + hint.width()
            if x > effective.x() and next_x > effective.right():
                x = effective.x()
                y += line_height + self._vspacing
                next_x = x + hint.width()
                line_height = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x = next_x + self._hspacing
            line_height = max(line_height, hint.height())
        return y + line_height - rect.y() + bottom


class FlowWidget(QWidget):
    """Widget hosting a FlowLayout whose height-for-width is respected by QBoxLayout."""

    def __init__(self, parent: QWidget | None = None, margin: int = 0, hspacing: int = 6, vspacing: int = 6):
        super().__init__(parent)
        self._flow = FlowLayout(self, margin=margin, hspacing=hspacing, vspacing=vspacing)
        policy = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def addWidget(self, widget: QWidget) -> None:
        self._flow.addWidget(widget)

    def hasHeightForWidth(self) -> bool:  # noqa: N802 - Qt API
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802 - Qt API
        m = self.contentsMargins()
        inner_w = max(80, width - m.left() - m.right())
        return max(28, self._flow.heightForWidth(inner_w) + m.top() + m.bottom())

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt API
        w = max(120, self.width() or (self.parentWidget().width() if self.parentWidget() else 320))
        return QSize(120, self.heightForWidth(w))

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt API
        return self.minimumSizeHint()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        h = self.heightForWidth(max(120, self.width()))
        if self.height() != h or self.minimumHeight() != h or self.maximumHeight() != h:
            self.setFixedHeight(h)
        self.updateGeometry()


class _ComboPopupFitFilter(QObject):
    """Ensure QComboBox dropdown popups never elide or truncate item text."""

    def eventFilter(self, obj, event):  # noqa: N802 - Qt API
        if isinstance(obj, QComboBox) and event.type() in (QEvent.Show, QEvent.MouseButtonPress, QEvent.FocusIn):
            view = obj.view()
            if view is not None:
                view.setTextElideMode(Qt.ElideNone)
                popup_w = max(obj.width(), obj.sizeHint().width() + 28, view.sizeHintForColumn(0) + 32)
                view.setMinimumWidth(min(640, popup_w))
        return False


_COMBO_POPUP_FILTER: Optional[_ComboPopupFitFilter] = None


def configure_combobox_popups(root: QWidget) -> int:
    """Prevent combobox text/dropdown clipping across narrow panels and DPI scales."""
    global _COMBO_POPUP_FILTER
    if _COMBO_POPUP_FILTER is None:
        _COMBO_POPUP_FILTER = _ComboPopupFitFilter()
    count = 0
    for combo in root.findChildren(QComboBox):
        view = combo.view()
        if view is not None:
            view.setTextElideMode(Qt.ElideNone)
        if not combo.property("_mf_popup_configured"):
            combo.setProperty("_mf_popup_configured", True)
            combo.installEventFilter(_COMBO_POPUP_FILTER)
            if combo.minimumContentsLength() == 0:
                combo.setSizeAdjustPolicy(QComboBox.AdjustToContentsOnFirstShow)
            count += 1
    return count


class _ButtonFitFilter(QObject):
    """Recalculate safe minimum width on font/DPI changes so labels never clip."""

    def eventFilter(self, obj, event):  # noqa: N802 - Qt API
        if isinstance(obj, QPushButton) and event.type() in (QEvent.FontChange, QEvent.Show):
            ensure_button_width(obj, install_filter=False)
        return False


_BUTTON_FIT_FILTER: Optional[_ButtonFitFilter] = None


def ensure_button_width(
    button: QPushButton,
    extra: int = 26,
    *,
    install_filter: bool = True,
) -> None:
    """Prevent QPushButton text clipping by sizing minimum width from fontMetrics()."""
    if button is None:
        return
    if install_filter and not button.property("_mf_btn_fit"):
        global _BUTTON_FIT_FILTER
        if _BUTTON_FIT_FILTER is None:
            _BUTTON_FIT_FILTER = _ButtonFitFilter()
        button.setProperty("_mf_btn_fit", True)
        button.installEventFilter(_BUTTON_FIT_FILTER)

    text = button.text() or ""
    if not text:
        return
    # Skip circular/square icon-only buttons with fixed narrow geometry.
    if button.maximumWidth() <= 46 and len(text.strip()) <= 2:
        return

    visible_text = text.replace("&&", "\x00").replace("&", "").replace("\x00", "&")
    fm = button.fontMetrics()
    text_w = fm.horizontalAdvance(visible_text)
    menu_pad = 18 if button.menu() is not None else 0
    icon_pad = (button.iconSize().width() + 6) if not button.icon().isNull() else 0
    needed_w = text_w + extra + menu_pad + icon_pad
    needed_h = max(24, fm.height() + 10)
    if button.minimumWidth() < needed_w:
        button.setMinimumWidth(needed_w)
    if button.minimumHeight() < needed_h:
        button.setMinimumHeight(needed_h)
    policy = button.sizePolicy()
    if policy.horizontalPolicy() == QSizePolicy.Ignored:
        button.setSizePolicy(QSizePolicy.Minimum, policy.verticalPolicy())


def fit_buttons(root: QWidget, extra: int = 26) -> int:
    """Ensure every QPushButton under ``root`` never clips its label."""
    count = 0
    for btn in root.findChildren(QPushButton):
        ensure_button_width(btn, extra=extra)
        count += 1
    return count


def install_wheel_guard(root: QWidget) -> int:
    """Guard every combo box and spin box below ``root``.  Returns guard count."""
    existing = {g._control for g in _LIVE_GUARDS}
    count = 0
    for widget in root.findChildren(QWidget):
        if not isinstance(widget, (QComboBox, QAbstractSpinBox)):
            continue
        if widget in existing:
            continue
        _LIVE_GUARDS.append(WheelGuard(widget))
        count += 1
    configure_combobox_popups(root)
    fit_buttons(root)
    return count


# ---------------------------------------------------------------------------
# Screen-aware scrollable dialogs
# ---------------------------------------------------------------------------
def available_screen_rect(widget: QWidget):
    """Usable geometry (taskbar excluded) of the screen holding ``widget``."""
    screen = widget.screen() if widget is not None else None
    if screen is None:
        app = QApplication.instance()
        screen = app.primaryScreen() if app is not None else None
    return screen.availableGeometry() if screen is not None else None


def fit_dialog_to_screen(dialog: QDialog, margin: int = 48,
                         minimum_width: int = 360) -> None:
    """Cap the dialog so it can never exceed the usable screen area."""
    geometry = available_screen_rect(dialog)
    if geometry is None:
        return
    max_h = max(320, geometry.height() - margin)
    max_w = max(minimum_width, geometry.width() - margin)
    dialog.setMaximumHeight(max_h)
    dialog.setMaximumWidth(max_w)
    hint = dialog.sizeHint()
    width = min(max(dialog.minimumWidth(), min(hint.width(), max_w)), max_w)
    height = min(max(dialog.minimumHeight(), min(hint.height(), max_h)), max_h)
    dialog.resize(width, height)


def make_scrollable(dialog: QDialog, content: QWidget, footer: QWidget,
                    minimum_width: int = 560, margin: int = 48) -> QScrollArea:
    """Put ``content`` in a scroll area and keep ``footer`` always visible.

    ``dialog``'s existing layout is replaced; ``content`` and ``footer`` must not
    be parented to the dialog's old layout afterwards.  The scroll area is capped
    to the usable screen height, so Windows display scaling is respected (Qt
    reports logical pixels).
    """
    old_layout = dialog.layout()
    if old_layout is not None:
        while old_layout.count():
            item = old_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(dialog)   # detach from the old layout only
        QWidget().setLayout(old_layout)    # let Qt delete the old layout

    scroll = QScrollArea(dialog)
    scroll.setObjectName("DialogScroll")
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
    scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
    scroll.setWidget(content)

    footer.setObjectName("DialogFooter")
    root = QVBoxLayout(dialog)
    root.setContentsMargins(0, 0, 0, 0)
    root.setSpacing(0)
    root.addWidget(scroll, 1)
    root.addWidget(footer, 0)

    geometry = available_screen_rect(dialog)
    natural_w = max(minimum_width, content.sizeHint().width() + 28)
    width = natural_w
    max_height = 800
    if geometry is not None:
        width = max(360, min(natural_w, geometry.width() - margin))
        max_height = max(320, geometry.height() - margin)
    dialog.setMinimumWidth(min(minimum_width, width))
    dialog.setMaximumWidth(width)
    dialog.setMaximumHeight(max_height)
    dialog.adjustSize()
    # Keep the layout's natural height: the scroll area takes up any slack and
    # the footer stays visible; only an oversized dialog is capped to the screen.
    hint_h = max(dialog.sizeHint().height(),
                 content.sizeHint().height() + footer.sizeHint().height() + 24)
    # A QScrollArea's own sizeHint barely exceeds its minimum, so its height must
    # be set explicitly: full content when it fits, otherwise the screen cap.
    body_h = max(320, min(hint_h - footer.sizeHint().height() - 24,
                          max_height - footer.sizeHint().height() - 30))
    scroll.setMinimumHeight(body_h)
    dialog.resize(width, max(320, min(hint_h, max_height)))
    install_wheel_guard(dialog)
    return scroll
