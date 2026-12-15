"""Dockable workspace for motionaryAI.

Uses Qt's native ``QDockWidget`` system (dock areas, tabification, floating
windows) instead of a custom drag-and-drop implementation.  The preview stays the
central widget, which is how Qt expects an IDE-style workspace to be arranged.

Floating panels are made *tool* windows so they always stay above the main
window and cannot be hidden behind it; when they are restored, their geometry is
re-fitted to the screen they land on, which keeps them usable across monitors
with different resolutions or Windows display scaling.
"""
from __future__ import annotations

from typing import Dict, Optional

from PySide6.QtCore import QByteArray, QEvent, QObject, QRect, QSize, Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QDockWidget,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QScrollArea,
    QTabWidget,
    QWidget,
)

from utils.logger import get_logger

log = get_logger("workspace")


class _DockBody(QScrollArea):
    """Thin scroll host that keeps a dock usable at any size.

    A QDockWidget clamps itself to its content's *minimum* size hint, so a panel
    holding tall, wide content (a timeline, a queue table, a log view) refuses to
    shrink and pushes every other pane out of the workspace.  Wrapping the panel
    in a borderless scroll area makes the dock honour the requested size and
    shows scroll bars only when the content genuinely does not fit.
    """

    def __init__(self, content: QWidget, parent=None):
        super().__init__(parent)
        self.setObjectName("DockBody")
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        # The dock must be able to shrink; the content's own minimum width would
        # otherwise be forwarded through the scroll area to the dock and make the
        # whole window refuse to resize (or leave the dock permanently too wide).
        self.setMinimumSize(120, 80)
        self.setWidget(content)

    def setScrollBarPolicy(self, orientation, policy) -> None:  # helper for callers
        if orientation == Qt.Horizontal:
            self.setHorizontalScrollBarPolicy(policy)
        else:
            self.setVerticalScrollBarPolicy(policy)

    def sizeHint(self):  # noqa: N802 - Qt API
        hint = super().sizeHint()
        inner = self.widget().minimumSizeHint() if self.widget() else None
        if inner is None:
            return hint
        # Keep the hint inside the screen: a hint taller than the display makes
        # Qt open the whole window larger than the monitor.
        screen = self.screen() or QGuiApplication.primaryScreen()
        geo = screen.availableGeometry() if screen is not None else None
        max_h = int((geo.height() if geo else 900) * 0.55)
        max_w = int((geo.width() if geo else 1600) * 0.45)
        hint.setWidth(min(hint.width(), max_w))
        hint.setHeight(min(hint.height(), max_h))
        return hint

    def minimumSizeHint(self):  # noqa: N802 - Qt API
        # A wide table (Render Queue) reports a tall minimum; honouring it would let
        # the bottom dock starve the right-hand column (Control Panel / Inspector).
        return QSize(120, 80)


class DockTitleBar(QWidget):
    """Compact title bar that uses the app's flat dark chrome.

    The native bar draws a grip of dots and a frame; the CSS theme styles
    ``QDockWidget::title`` but the default title bar sits inside it, so the two
    fight and leave gaps.  A plain widget paints cleanly on every platform and
    keeps the float/close buttons native, so Qt still handles undocking.
    """

    def __init__(self, title: str, parent=None):
        super().__init__(parent)
        self.setObjectName("DockTitleBar")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 0, 2, 0)
        layout.setSpacing(4)
        label = QLabel(title.upper())
        label.setObjectName("PanelTitle")
        layout.addWidget(label)
        layout.addStretch(1)


class DockScrollBar(QScrollArea):
    """Alias kept for readability in the dock construction code."""


def screen_available(widget) -> Optional[QRect]:
    screen = (widget.screen() if widget is not None else None) or QGuiApplication.primaryScreen()
    return screen.availableGeometry() if screen is not None else None

#: Stable ids, also used for the persisted layout and per-dock visibility.
DEFAULT_AREAS: Dict[str, Qt.DockWidgetArea] = {
    "assets": Qt.LeftDockWidgetArea,
    "ai": Qt.RightDockWidgetArea,
    "voiceover": Qt.RightDockWidgetArea,
    "repair": Qt.RightDockWidgetArea,
    "inspector": Qt.RightDockWidgetArea,
    "control": Qt.RightDockWidgetArea,
    "scenes": Qt.BottomDockWidgetArea,
    "queue": Qt.BottomDockWidgetArea,
    "logs": Qt.BottomDockWidgetArea,
}


class _FloatWatcher(QObject):
    """Re-fits a floating dock when it is moved to a different screen."""

    def __init__(self, host: "DockHost", dock: QDockWidget):
        super().__init__(dock)
        self._host = host
        self._dock = dock

    def eventFilter(self, obj, event):  # noqa: N802 - Qt API
        del obj  # the dock is captured in self._dock
        if event.type() in (QEvent.Move, QEvent.Show) and self._dock.isFloating():
            self._host.schedule_keep_visible(self._dock)
        return False


class DockHost(QMainWindow):
    """Mixin-style helper installed on the main window via :func:`install_docks`."""

    def __init__(self, window: QMainWindow, settings=None):
        self._window = window
        self._settings = settings
        self._docks: Dict[str, QDockWidget] = {}
        self._bodies: Dict[str, _DockBody] = {}
        self._watchers: list = []
        self._idle = True

    def schedule_keep_visible(self, dock: QDockWidget) -> None:
        """Coalesce move events into one geometry check per event-loop turn."""
        if getattr(dock, "_mf_visibility_check", False):
            return
        dock._mf_visibility_check = True
        QTimer.singleShot(0, lambda: self._run_keep_visible(dock))

    def _run_keep_visible(self, dock: QDockWidget) -> None:
        dock._mf_visibility_check = False
        self._keep_inside_screen(dock)

    # -- creation -----------------------------------------------------
    #: Initial sizes so a fresh workspace is usable without dragging splitters.
    DEFAULT_SIZES = {
        "assets": (280, 0),
        "inspector": (330, 0),
        "control": (330, 0),
        "ai": (300, 0),
        "voiceover": (380, 0),
        "repair": (300, 0),
        "scenes": (0, 150),
    }

    def add(self, key: str, title: str, widget: QWidget, area: Qt.DockWidgetArea,
            tab_with: Optional[str] = None, minimum: tuple = (160, 80)) -> QDockWidget:
        dock = QDockWidget(title, self._window)
        dock.setObjectName(f"dock_{key}")
        dock.setAllowedAreas(Qt.AllDockWidgetAreas)
        dock.setFeatures(QDockWidget.DockWidgetMovable | QDockWidget.DockWidgetFloatable
                         | QDockWidget.DockWidgetClosable)
        # Keep the panel able to shrink: a hard minimum per dock would make the
        # whole window refuse to resize on smaller screens.
        widget.setMinimumSize(minimum[0], minimum[1])
        # Wrap the panel in a scroll host: the dock then honours the requested
        # size instead of clamping itself to the content's minimum, and nothing
        # gets clipped when the panel is made smaller than its content.
        self._bodies[key] = _DockBody(widget)
        dock.setWidget(self._bodies[key])
        self._window.addDockWidget(area, dock)
        dock.resize(180, 160)  # keeps Qt's default dock size hint out of the layout
        if tab_with and tab_with in self._docks:
            self._window.tabifyDockWidget(self._docks[tab_with], dock)
            self._docks[tab_with].raise_()
        self._docks[key] = dock
        dock.topLevelChanged.connect(lambda floating, d=dock: self._on_float(d, floating))
        # Autosave the arrangement whenever the user shows/hides a panel.
        dock.visibilityChanged.connect(self._on_visibility_changed)
        # Keep floating panels on-screen: refit when the panel is moved to another
        # monitor, because monitors may differ in resolution and scaling.
        watcher = _FloatWatcher(self, dock)
        dock.installEventFilter(watcher)
        self._watchers.append(watcher)
        return dock

    def get(self, key: str) -> Optional[QDockWidget]:
        return self._docks.get(key)

    # -- floating safety ----------------------------------------------
    def _on_float(self, dock: QDockWidget, floating: bool) -> None:
        if floating:
            # Tool window: stays above the main window and never vanishes behind it.
            dock.setWindowFlag(Qt.Tool, True)
            dock.setWindowFlag(Qt.WindowStaysOnTopHint, True)
            dock.show()
            dock.raise_()
            self._fit_to_screen(dock, center=True)
        else:
            # Back inside the main window: drop the always-on-top tool flags.
            dock.setWindowFlag(Qt.WindowStaysOnTopHint, False)
            dock.setWindowFlag(Qt.Tool, False)
        self._schedule_save()

    def _screen_for(self, dock: QDockWidget):
        screen = dock.screen() or QGuiApplication.primaryScreen()
        return screen.availableGeometry() if screen is not None else None

    def _fit_to_screen(self, dock: QDockWidget, center: bool = False) -> None:
        geo = self._screen_for(dock)
        # While floating, Qt stacks the other tabbed docks at saved off-screen
        # positions; touching what is not visible would corrupt the layout.
        if geo is None or not dock.isFloating() or not dock.isVisible():
            return
        frame = dock.frameGeometry()
        width = min(max(260, frame.width()), max(260, geo.width() - 40))
        height = min(max(160, frame.height()), max(160, geo.height() - 40))
        if center:
            x = geo.x() + (geo.width() - width) // 2
            y = geo.y() + (geo.height() - height) // 2
        else:
            x = min(max(frame.x(), geo.x() + 8), geo.x() + geo.width() - width - 8)
            y = min(max(frame.y(), geo.y() + 8), geo.y() + geo.height() - height - 8)
        dock.setGeometry(QRect(x, y, width, height))

    def _keep_inside_screen(self, dock: QDockWidget) -> None:
        """Dragging a floating panel onto another monitor must never lose it."""
        if not dock.isFloating():
            return
        geo = self._screen_for(dock)
        if geo is None:
            return
        rect = dock.frameGeometry()
        title_h = dock.titleBarWidget().height() if dock.titleBarWidget() else 30
        visible_title = QRect(rect.x(), rect.y(), rect.width(), max(24, title_h))
        if not geo.intersects(visible_title):
            self._fit_to_screen(dock, center=True)

    # -- persistence ---------------------------------------------------
    def _on_visibility_changed(self, visible: bool) -> None:
        del visible  # the dock's own state is read in save_state()
        self._schedule_save()

    def _schedule_save(self) -> None:
        if self._settings is None:
            return
        from PySide6.QtCore import QTimer

        QTimer.singleShot(0, self.save_state)

    def save_state(self) -> None:
        if self._settings is None or self._window is None:
            return
        try:
            data = {
                "saved": True,
                "geometry": bytes(self._window.saveState().toBase64()).decode("ascii"),
                "window": bytes(self._window.saveGeometry().toBase64()).decode("ascii"),
                "floating": {k: d.isFloating() for k, d in self._docks.items()},
                "visible": {k: d.isVisible() for k, d in self._docks.items()},
            }
            setattr(self._settings, "workspace_layout", data)
            self._settings.save()
        except Exception as exc:  # a broken layout must never block anything
            log.debug("Workspace layout not saved: %s", exc)

    def restore_state(self) -> bool:
        if self._settings is None:
            return False
        data = getattr(self._settings, "workspace_layout", None)
        if not isinstance(data, dict) or not data.get("geometry"):
            return False
        if not data.get("saved"):
            # A layout is only saved by the user's own arrangement (see save_state);
            # anything else must fall back to the shipped default.
            return False
        try:
            import base64

            self._window.restoreState(QByteArray(base64.b64decode(data["geometry"])))
            if data.get("window"):
                self._window.restoreGeometry(QByteArray(base64.b64decode(data["window"])))
            for key, dock in self._docks.items():
                if data.get("floating", {}).get(key):
                    dock.setFloating(True)
                if not data.get("visible", {}).get(key, True):
                    dock.setVisible(False)
            return True
        except Exception as exc:
            log.warning("Workspace layout could not be restored: %s", exc)
            return False

    # -- defaults ------------------------------------------------------
    def apply_default_layout(self) -> None:
        """Reset to the shipped arrangement (also used by View > Restore)."""
        for key, dock in self._docks.items():
            # A redeclared area resets a dock that was moved to another area, so
            # "restore" always returns to the shipped arrangement.
            self._window.addDockWidget(DEFAULT_AREAS[key], dock)
        # A dock that was a separate window keeps its own (possibly huge) size when
        # it comes back; re-adding it with a sane size keeps the workspace tidy.
        for key, dock in self._docks.items():
            if dock.isFloating():
                dock.resize(*self._natural_size(key))
            dock.setFloating(False)
            dock.setVisible(True)
        # Scenes / Render queue / Logs tabified at the bottom, Scenes in front;
        # the Control Panel, Inspector and AI assistant share the right column.
        for group in (("scenes", "queue", "logs"), ("voiceover", "control", "inspector", "ai", "repair")):
            ordered = [k for k in group if k in self._docks]
            for first, other in zip(ordered, ordered[1:]):
                self._window.tabifyDockWidget(self._docks[first], self._docks[other])
            if ordered:
                self._docks[ordered[0]].raise_()
        # resizeDocks only takes effect once the window has a real geometry, so
        # during startup (before show()) it is silently ignored.  Apply the sizes
        # on the next event-loop turn instead.
        self._apply_default_sizes()
        QTimer.singleShot(0, self._settle_default_layout)
        QTimer.singleShot(0, self._apply_default_sizes)
        QTimer.singleShot(150, self._apply_default_sizes)
        QTimer.singleShot(150, self._rear_scenes_tab)
        # The Render Queue table reports a large minimum height only after it has
        # laid out, which grows the bottom dock back and squeezes the right column
        # (Control Panel / Inspector). Re-apply the intended height once the
        # window and its tables are fully laid out.
        for delay in (400, 900, 1600):
            QTimer.singleShot(delay, self.fit_bottom_docks)

    def _settle_default_layout(self) -> None:
        """Re-tab the groups once the window has a real geometry."""
        for group in (("scenes", "queue", "logs"), ("voiceover", "control", "inspector", "ai", "repair")):
            ordered = [k for k in group if k in self._docks]
            for first, other in zip(ordered, ordered[1:]):
                self._window.tabifyDockWidget(self._docks[first], self._docks[other])
            if ordered:
                self._docks[ordered[0]].raise_()

    def _rear_scenes_tab(self) -> None:
        """Make the Scenes page the front tab of the bottom group (after show)."""
        scenes = self._docks.get("scenes")
        if scenes is not None and scenes.isVisible() and not scenes.isFloating():
            scenes.raise_()

    def _natural_size(self, key: str) -> tuple:
        """Sensible width/height for a panel, capped to the workspace."""
        body = self._bodies.get(key)
        hint = body.widget().sizeHint() if body is not None and body.widget() else None
        width = hint.width() if hint is not None and hint.isValid() else 320
        height = hint.height() if hint is not None and hint.isValid() else 400
        width = min(max(240, width), max(240, self._window.width() // 2))
        height = min(max(200, height), max(200, self._window.height() - 80))
        return width, height

    def _area_size(self, area: Qt.DockWidgetArea) -> tuple:
        """Real pixel width/height of a dock area (not of a single dock).

        Tabified docks that are not the front tab keep stale (often negative)
        geometry, so only docks whose geometry actually lies inside the window are
        measured; otherwise the min/max span of the group would be meaningless and
        every size calculation would diverge.
        """
        window = self._window
        rect = window.rect()
        docks = [d for d in self._docks.values()
                 if d.isVisible() and not d.isFloating()
                 and window.dockWidgetArea(d) == area
                 and rect.intersects(d.geometry())]
        if not docks:
            return 0, 0
        left = min(d.geometry().left() for d in docks)
        top = min(d.geometry().top() for d in docks)
        right = max(d.geometry().right() for d in docks)
        bottom = max(d.geometry().bottom() for d in docks)
        return max(0, right - left + 1), max(0, bottom - top + 1)

    def _apply_default_sizes(self) -> None:
        """Give each dock area its default size in pixels.

        ``resizeDocks`` works in *area* units, so asking for the dock's pixel width
        adds the dock's current width on top of the area instead of setting it.
        Each side is therefore resized by the difference between the wanted size
        and what the area really occupies right now; that also nudges the central
        widget (the preview) to fill everything left over.
        """
        window = self._window
        for key in ("assets", "inspector", "control", "voiceover", "ai"):
            dock = self._docks.get(key)
            if dock is None or dock.isFloating() or not dock.isVisible():
                continue
            wanted = self.DEFAULT_SIZES.get(key, (0, 0))[0]
            if not wanted:
                continue
            area_w, _ = self._area_size(window.dockWidgetArea(dock))
            delta = wanted - area_w
            if abs(delta) > 2:
                window.resizeDocks([dock], [max(dock.minimumWidth(), dock.width() + delta)],
                                   Qt.Horizontal)
        for key in ("scenes", "queue", "logs"):
            dock = self._docks.get(key)
            if dock is not None and dock.isVisible() and not dock.isFloating():
                wanted = self.DEFAULT_SIZES.get("scenes", (0, 240))[1]
                _, area_h = self._area_size(window.dockWidgetArea(dock))
                delta = wanted - area_h
                if abs(delta) > 2:
                    window.resizeDocks([dock], [max(dock.minimumHeight(), dock.height() + delta)],
                                       Qt.Vertical)
                break

    def fit_bottom_docks(self) -> None:
        """Re-apply the bottom height once the panels have laid out their content.

        A wide table (Render Queue) reports a large minimum size hint and Qt grows
        the bottom dock back after the first layout pass, which would squeeze the
        right-hand column (Control Panel / Inspector).
        """
        window = self._window
        docks = [d for key, d in self._docks.items()
                 if key in ("scenes", "queue", "logs")
                 and d.isVisible() and not d.isFloating()]
        if not docks:
            return
        wanted = self.DEFAULT_SIZES.get("scenes", (0, 170))[1]
        _, area_h = self._area_size(window.dockWidgetArea(docks[0]))
        if abs(wanted - area_h) <= 2:
            return
        window.resizeDocks([docks[0]], [wanted], Qt.Vertical)


def install_docks(window: QMainWindow, settings=None) -> DockHost:
    window.setDockNestingEnabled(True)
    window.setDockOptions(QMainWindow.AnimatedDocks | QMainWindow.AllowTabbedDocks
                          | QMainWindow.AllowNestedDocks | QMainWindow.GroupedDragging)
    window.setTabPosition(Qt.AllDockWidgetAreas, QTabWidget.North)
    return DockHost(window, settings)
