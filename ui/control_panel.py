"""Control Panel: the editable scene objects of an Editable Scene Objects project.

This is the *same* control surface that used to live inside the Inspector panel,
extracted into its own dockable panel. The widgets, signal names and methods are
unchanged, so the existing wiring in ``ui/main_window.py`` keeps working:

    object_selected           (object id  -> inspector/preview selection)
    object_property_changed   (object id, property, value)
    object_delete_requested   (object id)
    object_visibility_toggled (object id, visible)
    background_property_changed (property, value)
"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ui.settings_layout import FlowLayout, configure_combobox_popups, install_wheel_guard


class ControlPanel(QWidget):
    """Object list + property editor for the live scene document."""

    # Editable Scene Objects (Control Panel <-> scene document)
    object_selected = Signal(str)              # object id ("/" = scene background)
    object_property_changed = Signal(str, str, object)   # object id, property, value
    object_delete_requested = Signal(str)      # object id
    object_visibility_toggled = Signal(str, bool)  # object id, visible
    background_property_changed = Signal(str, object)  # property, value
    export_captions_requested = Signal(str)      # "srt" | "vtt" | "txt"

    BACKGROUND_ID = "/"

    def __init__(self, parent=None):
        super().__init__(parent)
        self._objects: list = []
        self._background = None
        self._background_scene = 0
        self._objects_visible = True
        self._loading_objects = False

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        content = QWidget()
        lay = QVBoxLayout(content)
        lay.setContentsMargins(12, 10, 12, 12)
        lay.setSpacing(8)

        self.objects_hint = QLabel(
            "This project is a structured scene: select an object on the canvas or in the list, "
            "then edit its properties here.")
        self.objects_hint.setObjectName("Muted")
        self.objects_hint.setWordWrap(True)
        lay.addWidget(self.objects_hint)

        self.object_list = QListWidget()
        self.object_list.setMinimumHeight(118)
        self.object_list.setToolTip("Scene objects (top = front layer). Click to select.")
        lay.addWidget(self.object_list)

        obj_actions = FlowLayout(hspacing=6, vspacing=6)
        self.obj_visible_btn = QPushButton("Hide / Show")
        self.obj_delete_btn = QPushButton("Delete")
        self.export_captions_btn = QPushButton("Export Captions ▾")
        self.export_captions_btn.setToolTip("Export editable scene captions as SRT, VTT, or TXT (UTF-8)")
        self.export_captions_btn.setEnabled(False)
        cap_menu = QMenu(self.export_captions_btn)
        cap_menu.addAction("SubRip (.srt)…", lambda: self.export_captions_requested.emit("srt"))
        cap_menu.addAction("WebVTT (.vtt)…", lambda: self.export_captions_requested.emit("vtt"))
        cap_menu.addAction("Plain Text (.txt)…", lambda: self.export_captions_requested.emit("txt"))
        self.export_captions_btn.setMenu(cap_menu)
        for btn in (self.obj_visible_btn, self.obj_delete_btn, self.export_captions_btn):
            btn.setObjectName("GhostButton")
            obj_actions.addWidget(btn)
        lay.addLayout(obj_actions)

        self.export_status = QLabel("")
        self.export_status.setObjectName("Muted")
        self.export_status.setWordWrap(True)
        lay.addWidget(self.export_status)

        self.object_form = QFormLayout()
        self.object_form.setContentsMargins(0, 0, 0, 0)
        self.object_form.setSpacing(4)
        self.obj_name_edit = QLineEdit()
        self.obj_text_edit = QPlainTextEdit()
        self.obj_text_edit.setFixedHeight(46)
        self.obj_color_edit = QLineEdit()
        self.obj_color_edit.setPlaceholderText("#ffffff")
        self.obj_stroke_edit = QLineEdit()
        self.obj_stroke_edit.setPlaceholderText("#00000000")
        self.obj_opacity_spin = QDoubleSpinBox()
        self.obj_opacity_spin.setRange(0.0, 1.0)
        self.obj_opacity_spin.setSingleStep(0.05)
        self.obj_opacity_spin.setDecimals(2)
        self.obj_x_spin = QDoubleSpinBox()
        self.obj_y_spin = QDoubleSpinBox()
        self.obj_w_spin = QDoubleSpinBox()
        self.obj_h_spin = QDoubleSpinBox()
        for spin in (self.obj_x_spin, self.obj_y_spin, self.obj_w_spin, self.obj_h_spin):
            spin.setRange(-2.0, 3.0)
            spin.setDecimals(3)
            spin.setSingleStep(0.01)
        self.obj_rotation_spin = QDoubleSpinBox()
        self.obj_rotation_spin.setRange(-3600.0, 3600.0)
        self.obj_rotation_spin.setSuffix(" °")
        self.obj_scale_spin = QDoubleSpinBox()
        self.obj_scale_spin.setRange(0.0, 100.0)
        self.obj_scale_spin.setDecimals(2)
        self.obj_scale_spin.setSingleStep(0.05)
        self.obj_font_combo = QComboBox()
        for label, key in (("Geometric", "geometric"), ("Condensed", "condensed"),
                           ("Serif", "serif"), ("Monospace", "mono")):
            self.obj_font_combo.addItem(label, key)
        self.obj_size_spin = QDoubleSpinBox()
        self.obj_size_spin.setRange(0.005, 0.6)
        self.obj_size_spin.setDecimals(3)
        self.obj_size_spin.setSingleStep(0.005)
        self.obj_size_spin.setToolTip("Font size as a fraction of the canvas height")
        self.obj_weight_combo = QComboBox()
        for weight in ("300", "400", "500", "600", "700", "800", "900"):
            self.obj_weight_combo.addItem(weight, weight)
        self.obj_align_combo = QComboBox()
        for label, key in (("Left", "left"), ("Center", "center"), ("Right", "right")):
            self.obj_align_combo.addItem(label, key)
        self.obj_animation_edit = QPlainTextEdit()
        self.obj_animation_edit.setFixedHeight(58)
        self.obj_animation_edit.setObjectName("Mono")
        self.obj_animation_edit.setPlaceholderText(
            'opacity 0→1 @0s 0.6s  ·  or  JSON: [{"property":"y","from":0.4,"to":0.3}]')
        self.object_form.addRow("Name", self.obj_name_edit)
        self.object_form.addRow("Text", self.obj_text_edit)
        self.object_form.addRow("Colour", self.obj_color_edit)
        self.object_form.addRow("Stroke", self.obj_stroke_edit)
        self.object_form.addRow("Opacity", self.obj_opacity_spin)
        self.object_form.addRow("Position X", self.obj_x_spin)
        self.object_form.addRow("Position Y", self.obj_y_spin)
        self.object_form.addRow("Width", self.obj_w_spin)
        self.object_form.addRow("Height", self.obj_h_spin)
        self.object_form.addRow("Rotation", self.obj_rotation_spin)
        self.object_form.addRow("Scale", self.obj_scale_spin)
        self.object_form.addRow("Font", self.obj_font_combo)
        self.object_form.addRow("Font size", self.obj_size_spin)
        self.object_form.addRow("Weight", self.obj_weight_combo)
        self.object_form.addRow("Alignment", self.obj_align_combo)
        self.object_form.addRow("Animation", self.obj_animation_edit)
        lay.addLayout(self.object_form)
        lay.addStretch(1)

        scroll.setWidget(content)
        root.addWidget(scroll, 1)
        self._content_scroll = scroll
        install_wheel_guard(self)
        configure_combobox_popups(self)

        # wiring (unchanged behaviour)
        self.object_list.currentItemChanged.connect(self._object_row_changed)
        self.obj_name_edit.editingFinished.connect(self._object_name_changed)
        self.obj_text_edit.textChanged.connect(self._object_text_changed)
        self.obj_color_edit.editingFinished.connect(self._object_colour_changed)
        self.obj_stroke_edit.editingFinished.connect(self._object_stroke_changed)
        self.obj_opacity_spin.valueChanged.connect(
            lambda v: self._emit_object_property("opacity", float(v)))
        self.obj_x_spin.valueChanged.connect(lambda v: self._emit_object_property("x", float(v)))
        self.obj_y_spin.valueChanged.connect(lambda v: self._emit_object_property("y", float(v)))
        self.obj_w_spin.valueChanged.connect(lambda v: self._emit_object_property("w", float(v)))
        self.obj_h_spin.valueChanged.connect(lambda v: self._emit_object_property("h", float(v)))
        self.obj_rotation_spin.valueChanged.connect(
            lambda v: self._emit_object_property("rotation", float(v)))
        self.obj_scale_spin.valueChanged.connect(
            lambda v: self._emit_object_property("scale", float(v)))
        self.obj_font_combo.currentIndexChanged.connect(
            lambda: self._emit_object_property("font", self.obj_font_combo.currentData()))
        self.obj_size_spin.valueChanged.connect(
            lambda v: self._emit_object_property("fontSize", float(v)))
        self.obj_weight_combo.currentIndexChanged.connect(
            lambda: self._emit_object_property("weight", self.obj_weight_combo.currentData()))
        self.obj_align_combo.currentIndexChanged.connect(
            lambda: self._emit_object_property("align", self.obj_align_combo.currentData()))
        self.obj_animation_edit.textChanged.connect(self._object_animation_changed)
        self.obj_visible_btn.clicked.connect(self._object_visibility_toggled)
        self.obj_delete_btn.clicked.connect(self._object_delete_clicked)
        self._update_object_form_enabled()

    # ------------------------------------------------------------------
    def reveal_objects(self) -> None:
        """Bring the object list into view and give it focus."""
        scroll = getattr(self, "_content_scroll", None)
        if scroll is not None:
            scroll.verticalScrollBar().setValue(0)
        self.object_list.setFocus(Qt.OtherFocusReason)

    def _content_scroll_to_objects(self) -> None:
        scroll = getattr(self, "_content_scroll", None)
        if scroll is not None:
            scroll.verticalScrollBar().setValue(0)

    def background_scene(self) -> int:
        """Scene index the Background row currently edits."""
        return int(getattr(self, "_background_scene", 0) or 0)

    def set_scene_objects(self, objects: list, selected_id: str | None = None,
                          background=None, scenes=None, scene_index: int = 0) -> None:
        """Populate the object list from the live scene document.

        ``objects`` is the runtime's flat list; the scene background is offered
        as a separate, always-editable row so its colour/gradient is one click
        away (it is a real scene object in the document).
        """
        self._loaded_scene = int(scene_index or 0)
        self._objects = list(objects or [])
        self._scene_objects_meta = list(scenes or [])
        self.object_scene = {obj.get("id"): obj.get("scene")
                             for obj in self._objects if obj.get("id")}
        self._background = background or None
        # The background row always targets the scene it was loaded from, so an
        # edit cannot land in a different scene after the playhead moved.
        self._background_scene = getattr(self, "_loaded_scene", 0)
        self._loading_objects = True
        try:
            self.object_list.clear()
            bg_item = QListWidgetItem("Background")
            bg_item.setData(Qt.UserRole, self.BACKGROUND_ID)
            self.object_list.addItem(bg_item)
            ordered = sorted(self._objects, key=lambda o: -(o.get("layer") or 0))
            for obj in ordered:
                label = obj.get("name") or obj.get("id") or "Object"
                kind = obj.get("type") or "object"
                icon = {"text": "T", "shape": "▭", "graphic": "✦", "group": "▣"}.get(kind, "•")
                item = QListWidgetItem(f"{icon}  {label}   ·  {kind}")
                item.setData(Qt.UserRole, obj.get("id"))
                if obj.get("visible") is False:
                    item.setForeground(Qt.gray)
                self.object_list.addItem(item)
            if selected_id:
                self.select_object(selected_id)
            else:
                self._show_background()
            self.export_captions_btn.setEnabled(any(o.get("caption") for o in self._objects))
        finally:
            self._loading_objects = False

    def _object_row_changed(self, current, _previous) -> None:
        if getattr(self, "_loading_objects", False) or current is None:
            return
        object_id = current.data(Qt.UserRole)
        if object_id == self.BACKGROUND_ID:
            self._show_background()
        else:
            obj = self._find_object(object_id)
            if obj is not None:
                self._show_object(obj)
        self.object_selected.emit(str(object_id))

    def current_object_id(self) -> str | None:
        item = self.object_list.currentItem()
        return item.data(Qt.UserRole) if item is not None else None

    def select_object(self, object_id: str | None) -> None:
        """Select an object programmatically (panel -> preview stays in sync)."""
        if not object_id:
            return
        already = self.current_object_id() == object_id
        for row in range(self.object_list.count()):
            item = self.object_list.item(row)
            if item.data(Qt.UserRole) == object_id:
                was = self._loading_objects
                self._loading_objects = True
                self.object_list.setCurrentItem(item)
                self._loading_objects = was
                break
        if object_id == self.BACKGROUND_ID:
            self._show_background()
        else:
            obj = self._find_object(object_id)
            if obj is not None:
                self._show_object(obj)
        if not already:
            # A scripted selection is a real selection: report it so the preview
            # highlights the object and (for another scene) the playhead follows.
            self.object_selected.emit(str(object_id))

    def _find_object(self, object_id: str):
        for obj in getattr(self, "_objects", []):
            if obj.get("id") == object_id:
                return obj
        return None

    def _update_object_form_enabled(self) -> None:
        current = self.current_object_id()
        is_text = False
        if current and current != self.BACKGROUND_ID:
            obj = self._find_object(current) or {}
            is_text = obj.get("type") == "text"
        for widget in (self.obj_text_edit, self.obj_font_combo, self.obj_size_spin,
                       self.obj_weight_combo, self.obj_align_combo):
            widget.setEnabled(is_text)
        has_selection = current is not None
        for widget in (self.obj_name_edit, self.obj_color_edit, self.obj_stroke_edit,
                       self.obj_opacity_spin, self.obj_x_spin, self.obj_y_spin,
                       self.obj_w_spin, self.obj_h_spin, self.obj_rotation_spin,
                       self.obj_scale_spin, self.obj_animation_edit):
            widget.setEnabled(has_selection)
        self.obj_visible_btn.setEnabled(has_selection)
        self.obj_delete_btn.setEnabled(has_selection and current != self.BACKGROUND_ID)

    def _show_background(self) -> None:
        bg = self._background or {}
        self._loading_objects = True
        try:
            self.obj_name_edit.setText("Background")
            self.obj_text_edit.setPlainText("")
            colour = bg.get("from") or bg.get("color") or "#0b0f16"
            self.obj_color_edit.setText(str(colour))
            self.obj_stroke_edit.setText(str(bg.get("to") or ""))
            self.obj_opacity_spin.setValue(1.0)
            for spin, value in ((self.obj_x_spin, 0.0), (self.obj_y_spin, 0.0),
                                (self.obj_w_spin, 1.0), (self.obj_h_spin, 1.0),
                                (self.obj_rotation_spin, 0.0), (self.obj_scale_spin, 1.0)):
                spin.setValue(value)
            self.obj_animation_edit.setPlainText("")
            self.obj_visible_btn.setText("Hide / Show")
            self.obj_opacity_spin.setToolTip("Background opacity is not animatable here")
            self.objects_hint.setText(
                f"Selected: the background of the scene at the playhead. Colour edits a "
                f"solid fill, Stroke sets the gradient end colour ({bg.get('backgroundKind', 'gradient')}).")
        finally:
            self._loading_objects = False
        self._update_object_form_enabled()

    def _show_object(self, obj: dict) -> None:
        self._loading_objects = True
        try:
            self.objects_hint.setText(
                "This project is a structured scene: select an object on the canvas or in the "
                "list, then edit its properties here. Selecting an object from another scene "
                "jumps to that scene.")
            self.obj_name_edit.setText(str(obj.get("name") or ""))
            self.obj_text_edit.setPlainText(str(obj.get("text") or ""))
            self.obj_color_edit.setText(str(obj.get("color") or obj.get("fill") or ""))
            self.obj_stroke_edit.setText(str(obj.get("stroke") or ""))
            self.obj_opacity_spin.setValue(float(obj.get("opacity", 1.0) or 0.0))
            self.obj_x_spin.setValue(float(obj.get("x", 0.0) or 0.0))
            self.obj_y_spin.setValue(float(obj.get("y", 0.0) or 0.0))
            self.obj_w_spin.setValue(float(obj.get("w", 0.0) or 0.0))
            self.obj_h_spin.setValue(float(obj.get("h", 0.0) or 0.0))
            self.obj_rotation_spin.setValue(float(obj.get("rotation", 0.0) or 0.0))
            self.obj_scale_spin.setValue(float(obj.get("scale", 1.0) or 1.0))
            font = self.obj_font_combo.findData(obj.get("font") or "geometric")
            self.obj_font_combo.setCurrentIndex(max(0, font))
            self.obj_size_spin.setValue(float(obj.get("fontSize", 0.05) or 0.05))
            weight = self.obj_weight_combo.findData(str(obj.get("weight") or "600"))
            self.obj_weight_combo.setCurrentIndex(max(0, weight))
            align = self.obj_align_combo.findData(obj.get("align") or "left")
            self.obj_align_combo.setCurrentIndex(max(0, align))
            self.obj_animation_edit.setPlainText(self._animation_text(obj))
            self.obj_visible_btn.setText("Show" if obj.get("visible") is False else "Hide")
        finally:
            self._loading_objects = False
        self._update_object_form_enabled()

    @staticmethod
    def _animation_text(obj: dict) -> str:
        import json as _json
        tracks = obj.get("animation") or []
        if not tracks:
            return ""
        return _json.dumps(tracks, ensure_ascii=False)

    def _emit_object_property(self, prop: str, value) -> None:
        if getattr(self, "_loading_objects", False):
            return
        object_id = self.current_object_id()
        if not object_id:
            return
        if object_id == self.BACKGROUND_ID:
            self.background_property_changed.emit(prop, value)
        else:
            obj = self._find_object(object_id)
            if obj is not None:
                obj[prop] = value
            self.object_property_changed.emit(object_id, prop, value)

    def set_export_status(self, message: str) -> None:
        self.export_status.setText(str(message or ""))

    def caption_document(self) -> dict:
        """Build a scene-document view of the loaded objects preserving parent scene offsets."""
        scenes_meta = list(getattr(self, "_scene_objects_meta", []) or [])
        if not scenes_meta and not self._objects:
            return {}
        if not scenes_meta:
            max_idx = max((int(o.get("scene") or 0) for o in self._objects), default=0)
            scenes_meta = [{"start": 0.0} for _ in range(max_idx + 1)]
        scenes = []
        for idx, meta in enumerate(scenes_meta):
            scenes.append({
                "id": meta.get("id", f"scene_{idx + 1}"),
                "name": meta.get("name", f"Scene {idx + 1}"),
                "start": float(meta.get("start") or 0.0),
                "duration": float(meta.get("duration") or 0.0),
                "objects": [dict(o) for o in self._objects if int(o.get("scene") or 0) == idx],
            })
        return {"scenes": scenes}

    def _object_name_changed(self) -> None:
        self._emit_object_property("name", self.obj_name_edit.text().strip())

    def _object_text_changed(self) -> None:
        self._emit_object_property("text", self.obj_text_edit.toPlainText())

    def _object_colour_changed(self) -> None:
        # Text is coloured with ``color``; vector objects are filled with ``fill``.
        object_id = self.current_object_id() or ""
        obj = self._find_object(object_id) or {}
        prop = "color" if (object_id == self.BACKGROUND_ID or obj.get("type") == "text") else "fill"
        self._emit_object_property(prop, self.obj_color_edit.text().strip())

    def _object_stroke_changed(self) -> None:
        prop = "to" if self.current_object_id() == self.BACKGROUND_ID else "stroke"
        self._emit_object_property(prop, self.obj_stroke_edit.text().strip())

    def _object_animation_changed(self) -> None:
        """Parse the animation editor: JSON tracks, or 'prop from→to @at dur ease'."""
        import json as _json
        import re
        text = self.obj_animation_edit.toPlainText().strip()
        if not text:
            self._emit_object_property("animation", [])
            return
        tracks = None
        try:
            data = _json.loads(text)
            if isinstance(data, dict):
                data = [data]
            if isinstance(data, list):
                tracks = data
        except ValueError:
            tracks = None
        if tracks is None:
            tracks = []
            for line in text.splitlines():
                line = line.strip()
                if not line:
                    continue
                match = re.match(
                    r"^([A-Za-z]+)\s+(.+?)\s*(?:→|->|=>|to)\s*(.+?)(?:\s*@\s*([\d.]+))?"
                    r"(?:\s+([\d.]+)s?)?(?:\s+(\w+(?:\.\w+)?))?$", line)
                if not match:
                    continue
                prop, start, end, at, duration, ease = match.groups()
                track = {"property": prop, "to": self._coerce_track_value(end)}
                if start and start != "_":
                    track["from"] = self._coerce_track_value(start)
                if at:
                    track["start"] = float(at)
                if duration:
                    track["duration"] = float(duration)
                if ease:
                    track["ease"] = ease
                tracks.append(track)
        self._emit_object_property("animation", tracks)

    @staticmethod
    def _coerce_track_value(text: str):
        text = str(text).strip()
        if text.startswith("#"):
            return text
        try:
            return float(text)
        except ValueError:
            return text

    def _object_visibility_toggled(self) -> None:
        object_id = self.current_object_id()
        if not object_id or object_id == self.BACKGROUND_ID:
            return
        obj = self._find_object(object_id) or {}
        self.object_visibility_toggled.emit(object_id, obj.get("visible") is False)

    def _object_delete_clicked(self) -> None:
        object_id = self.current_object_id()
        if object_id and object_id != self.BACKGROUND_ID:
            self.object_delete_requested.emit(object_id)

    # ------------------------------------------------------------------
    def set_panel_visible(self, visible: bool) -> None:
        """Accepted for compatibility; visibility is owned by the dock."""
        self._objects_visible = bool(visible)
