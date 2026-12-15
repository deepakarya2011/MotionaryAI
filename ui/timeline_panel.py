"""Timeline widget: ruler, scene blocks, playhead, frame ticks and markers.

Interaction model
-----------------
* The whole widget is a scrub surface — the ruler, the scene blocks and the
  frame strip all seek to the clicked time (a click on a scene block seeks
  *and* selects the scene, it never swallows the seek).
* The press moves the playhead synchronously (paint + signal in the same event),
  a drag keeps updating it, and the release commits the final position.
* A release outside the widget, a lost mouse grab or a window deactivate ends
  the drag instead of leaving it stuck ("glitchy dragging").
* Coordinates come from :class:`core.timeline_interaction.TimelineGeometry`, the
  same mapping used for painting, so the playhead lands exactly where clicked.
"""
from __future__ import annotations

from typing import List, Optional

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from core.project_manager import MotionForgeProject, Scene
from core.timeline_interaction import TimelineGeometry
from ui.styles import COLORS

SCENE_COLORS = ["#3f6fd1", "#7a4fd1", "#2f9e8f", "#b4762f", "#c14f6d", "#4f8cff", "#a06bff"]


class TimelineTrack(QWidget):
    """Scene timeline with click / drag scrubbing."""

    scrub = Signal(float)           # seconds — every committed position (press / drag)
    scrub_finished = Signal(float)  # seconds — drag / click released
    scene_clicked = Signal(int)     # scene index selected by a click (does NOT seek)
    scene_selected = Signal(int)    # scene index chosen by double-click (jump to start)

    RULER_H = 20
    TRACK_TOP = 26
    TRACK_H = 34
    TRACKS_H = 52
    MARGIN = 8

    def __init__(self, parent=None):
        super().__init__(parent)
        self.project: Optional[MotionForgeProject] = None
        self.duration = 10.0
        self.fps = 60
        self.current_time = 0.0
        self._dragging = False
        self._press_pos = QPointF()
        self._last_emitted: float = -1.0
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMinimumHeight(self.TRACK_TOP + self.TRACKS_H)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        # A pure custom-painted widget reports (-1, -1) for its hint; without a
        # real hint its parent layout reports 0 and a dock collapses to a sliver.
        self.setMinimumSize(160, self.TRACK_TOP + self.TRACKS_H)

    def sizeHint(self):  # noqa: N802 - Qt API
        return QSize(480, self.TRACK_TOP + self.TRACKS_H)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("Click or drag to seek")

    # ------------------------------------------------------------------
    def set_project(self, project: Optional[MotionForgeProject]) -> None:
        self.project = project
        self.duration = project.duration if project else 10.0
        self.fps = project.fps if project else 60
        self.current_time = 0.0
        self._dragging = False
        self.update()

    def set_time(self, seconds: float) -> None:
        # Assignment (not setValue on a slider): no notify-on-assignment quirk,
        # no rounding — the playhead is drawn from the exact float.
        self.current_time = max(0.0, min(float(seconds), self.duration))
        self.update()

    def set_duration(self, duration: float, fps: Optional[int] = None) -> None:
        self.duration = max(0.1, duration)
        if fps:
            self.fps = fps
        self.current_time = min(self.current_time, self.duration)
        self.update()

    # ------------------------------------------------------------------
    def geometry_(self) -> TimelineGeometry:
        return TimelineGeometry(self.width(), self.duration, self.MARGIN)

    def _x_for(self, seconds: float) -> float:
        return self.geometry_().x_for(seconds)

    def _time_for(self, x: float) -> float:
        """Pixel -> seconds using the exact same mapping as painting."""
        return self.geometry_().time_for(x)

    def _scenes(self) -> List[Scene]:
        if self.project is None:
            return []
        return self.project.scenes

    def _scene_index_at(self, seconds: float) -> int:
        for i, scene in enumerate(self._scenes()):
            if scene.start - 1e-9 <= seconds < scene.start + scene.duration - 1e-9:
                return i
        return -1

    # ------------------------------------------------------------------
    def paintEvent(self, event):  # noqa: N802 - Qt API
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        w = self.width()

        p.fillRect(self.rect(), QColor(COLORS["panel"]))
        # empty state
        if self.project is None or not self.project.scenes:
            p.setPen(QColor(COLORS["text_faint"]))
            p.drawText(self.rect(), Qt.AlignCenter, "Timeline — scenes appear here after a project is loaded")
            return

        geo = self.geometry_()

        # ruler background
        ruler_rect = QRectF(0, 0, w, self.RULER_H)
        p.fillRect(ruler_rect, QColor("#191c22"))
        p.setPen(QPen(QColor(COLORS["border"]), 1))
        p.drawLine(0, self.RULER_H, w, self.RULER_H)

        # tick spacing: aim for ~80px between labeled ticks
        px_per_sec = geo.usable / max(1e-6, self.duration)
        target = 80 / max(1e-6, px_per_sec)
        steps = [0.1, 0.2, 0.25, 0.5, 1, 2, 5, 10, 15, 30, 60]
        step = next((s for s in steps if s >= target), 60)
        font = QFont(self.font())
        font.setPointSizeF(7.6)
        p.setFont(font)
        t = 0.0
        while t <= self.duration + 1e-6:
            x = geo.x_for(t)
            p.setPen(QPen(QColor("#3a4150"), 1))
            p.drawLine(QPointF(x, 12), QPointF(x, self.RULER_H))
            p.setPen(QColor(COLORS["text_dim"]))
            label = f"{t:.1f}s" if step < 1 else f"{int(t)}s"
            p.drawText(QPointF(x + 3, 10), label)
            t = round(t + step, 6)

        # scene blocks
        top = self.TRACK_TOP
        for i, scene in enumerate(self._scenes()):
            x0 = geo.x_for(scene.start)
            x1 = geo.x_for(scene.start + scene.duration)
            rect = QRectF(x0 + 1, top, max(2.0, x1 - x0 - 2), self.TRACK_H)
            base = QColor(scene.color if scene.color and scene.color.startswith("#") else SCENE_COLORS[i % len(SCENE_COLORS)])
            if not base.isValid():
                base = QColor(SCENE_COLORS[i % len(SCENE_COLORS)])
            edge = base.lighter(135)
            p.setPen(QPen(edge, 1))
            from PySide6.QtGui import QLinearGradient

            grad = QLinearGradient(rect.topLeft(), rect.bottomLeft())
            grad.setColorAt(0, base.lighter(118))
            grad.setColorAt(1, base.darker(135))
            path = QPainterPath()
            path.addRoundedRect(rect, 3, 3)
            p.fillPath(path, grad)
            if rect.width() > 44:
                p.save()
                p.setClipRect(rect.adjusted(4, 0, -2, 0))
                p.setPen(QColor("#ffffff"))
                p.drawText(rect.adjusted(6, 0, -6, 0), Qt.AlignVCenter | Qt.AlignLeft, scene.name)
                p.restore()
            else:
                p.save()
                p.setClipRect(rect)
                p.setPen(QColor("#ffffff"))
                p.drawText(rect, Qt.AlignCenter, str(i + 1))
                p.restore()

        # highlight the scene under the playhead
        active = self._scene_index_at(self.current_time)
        if active >= 0:
            scene = self._scenes()[active]
            x0 = geo.x_for(scene.start)
            x1 = geo.x_for(scene.start + scene.duration)
            p.setPen(QPen(QColor("#ffffff"), 1.4))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(QRectF(x0 + 1, top, max(2.0, x1 - x0 - 2), self.TRACK_H), 3, 3)

        # second track (frame markers hint)
        y2 = top + self.TRACK_H + 4
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#1f232b"))
        p.drawRoundedRect(QRectF(self.MARGIN, y2, max(1, w - self.MARGIN * 2), 10), 3, 3)
        own_px = geo.x_for(self.current_time)
        p.setPen(QPen(QColor("#8fb7ff"), 1))
        p.drawLine(QPointF(own_px, 0), QPointF(own_px, y2 + 12))
        p.setBrush(QColor("#ffffff"))
        p.drawEllipse(QPointF(own_px, 0), 4.0, 4.0)

    # ------------------------------------------------------------------
    # Mouse interaction
    # ------------------------------------------------------------------
    def mousePressEvent(self, event):  # noqa: N802
        if event.button() != Qt.LeftButton or self.project is None:
            event.ignore()
            return
        self._press_pos = event.position()
        self._dragging = True
        # Grab the mouse so the drag keeps arriving even outside the widget.
        self.grabMouse()
        t = self._time_for(event.position().x())
        self.set_time(t)          # playhead moves in this same event
        self._emit_scrub(t)       # immediate seek request (coalesced downstream)
        event.accept()

    def mouseMoveEvent(self, event):  # noqa: N802
        if self.project is None:
            return
        t = self._time_for(event.position().x())
        if self._dragging:
            self.set_time(t)
            self._emit_scrub(t)
            event.accept()
            return
        self.setToolTip(f"{t:.3f}s · frame {int(round(t * self.fps))}")
        # keep the pressed-look only while a button is really held
        if not (event.buttons() & Qt.LeftButton):
            self._dragging = False

    def mouseReleaseEvent(self, event):  # noqa: N802
        if event.button() != Qt.LeftButton:
            return
        if self._dragging:
            self._dragging = False
            try:
                self.releaseMouse()
            except RuntimeError:
                pass
            # Commit the exact release position (wins over any in-flight seek).
            t = self._time_for(event.position().x())
            self.set_time(t)
            self._emit_scrub(t)
            self.scrub_finished.emit(t)
            # A press without motion on a scene block also selects it.
            # Selection only — the playhead stays exactly where the user clicked
            # (jumping to the scene start here was what made clicks "seek wrongly").
            if (event.position() - self._press_pos).manhattanLength() <= 3:
                index = self._scene_index_at(t)
                if index >= 0:
                    self.scene_clicked.emit(index)
            event.accept()

    def leaveEvent(self, event):  # noqa: N802
        # A release that happens outside the window never reaches us: finish.
        if self._dragging:
            self._dragging = False
            try:
                self.releaseMouse()
            except RuntimeError:
                pass
            self.scrub_finished.emit(self.current_time)
        super().leaveEvent(event)

    def mouseDoubleClickEvent(self, event):  # noqa: N802
        # Double-click keeps the "jump to scene" shortcut (explicit user intent).
        if self.project is None or event.button() != Qt.LeftButton:
            return
        self._dragging = False
        try:
            self.releaseMouse()
        except RuntimeError:
            pass
        t = self._time_for(event.position().x())
        index = self._scene_index_at(t)
        if index >= 0:
            self.scene_selected.emit(index)
        event.accept()

    # Keyboard seeks keep exact frame steps.
    def keyPressEvent(self, event):  # noqa: N802
        if self.project is None:
            return super().keyPressEvent(event)
        step = 1.0 / max(1, self.fps)
        if event.key() == Qt.Key_Right:
            t = self.geometry_().clamp(self.current_time + step)
        elif event.key() == Qt.Key_Left:
            t = self.geometry_().clamp(self.current_time - step)
        elif event.key() == Qt.Key_Home:
            t = 0.0
        elif event.key() == Qt.Key_End:
            t = self.duration
        else:
            return super().keyPressEvent(event)
        self.set_time(t)
        self._emit_scrub(t)
        self.scrub_finished.emit(t)
        event.accept()

    def _emit_scrub(self, seconds: float) -> None:
        """Emit only real position changes (drops press/release duplicates)."""
        if abs(seconds - self._last_emitted) < 1e-9:
            return
        self._last_emitted = seconds
        self.scrub.emit(seconds)
