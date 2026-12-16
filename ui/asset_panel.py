"""Asset panel: project explorer tree + typed asset browsers with preview."""
from __future__ import annotations

from pathlib import Path
from typing import List, Optional

from PySide6.QtCore import QSize, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFrame,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QStackedWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.asset_manager import AssetManager
from core.project_manager import MotionForgeProject
from ui.settings_layout import FlowLayout, ensure_button_width, install_wheel_guard
from ui.widgets import HLine, Panel
from utils.logger import get_logger

log = get_logger("assets")

KIND_LABELS = {
    "all": "All assets",
    "image": "Images",
    "video": "Videos",
    "audio": "Audio",
    "font": "Fonts",
    "script": "Scripts",
    "style": "Styles",
}

KIND_GLYPH = {
    "image": "▣",
    "video": "►",
    "audio": "♪",
    "font": "A",
    "script": "⚙",
    "style": "#",
    "other": "•",
}


class AssetPanel(QWidget):
    """Combined explorer (tree) and asset browser (list)."""

    files_dropped = Signal(list)
    import_requested = Signal()
    asset_activated = Signal(object)   # AssetItem
    scene_activated = Signal(int)      # scene index
    open_folder_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.project: Optional[MotionForgeProject] = None
        self.manager = AssetManager()
        self.current_kind = "all"

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        panel = Panel("Project & Assets", margins=(8, 8, 8, 8), spacing=8)
        self.btn_open_folder = QPushButton("Open Folder")
        self.btn_open_folder.setObjectName("GhostButton")
        self.btn_open_folder.setMinimumHeight(26)
        self.btn_open_folder.setCursor(Qt.PointingHandCursor)
        ensure_button_width(self.btn_open_folder, extra=16)
        panel.add_widget(self.btn_open_folder)

        self.content_stack = QStackedWidget()

        # -- empty state (shown when no project is loaded) ------------
        empty_wrap = QWidget()
        empty_lay = QVBoxLayout(empty_wrap)
        empty_lay.setContentsMargins(2, 6, 2, 6)
        drop_card = QFrame()
        drop_card.setObjectName("DropZoneCard")
        drop_lay = QVBoxLayout(drop_card)
        drop_lay.setContentsMargins(14, 18, 14, 18)
        drop_lay.setSpacing(8)
        drop_title = QLabel("Project & Assets")
        drop_title.setObjectName("SectionTitle")
        drop_title.setAlignment(Qt.AlignCenter)
        drop_desc = QLabel(
            "No project loaded yet.\n\n"
            "Open or create a project to browse scenes, styles, scripts, "
            "and drag-and-drop media assets here."
        )
        drop_desc.setObjectName("Muted")
        drop_desc.setWordWrap(True)
        drop_desc.setAlignment(Qt.AlignCenter)
        drop_formats = QLabel("PNG · SVG · MP4 · WebM · MP3 · WAV · Fonts")
        drop_formats.setObjectName("Muted")
        drop_formats.setWordWrap(True)
        drop_formats.setAlignment(Qt.AlignCenter)
        drop_lay.addWidget(drop_title)
        drop_lay.addWidget(drop_desc)
        drop_lay.addWidget(drop_formats)
        empty_lay.addWidget(drop_card)
        empty_lay.addStretch(1)
        self.content_stack.addWidget(empty_wrap)

        # -- loaded project explorer + asset browser ------------------
        loaded_wrap = QWidget()
        loaded_lay = QVBoxLayout(loaded_wrap)
        loaded_lay.setContentsMargins(0, 0, 0, 0)
        loaded_lay.setSpacing(8)

        self.tree = QTreeWidget()
        self.tree.setObjectName("ExplorerTree")
        self.tree.setHeaderHidden(True)
        self.tree.setIndentation(14)
        self.tree.setAnimated(True)
        self.tree.setRootIsDecorated(True)
        self.tree.itemClicked.connect(self._tree_clicked)
        self.tree.itemDoubleClicked.connect(self._tree_double_clicked)
        loaded_lay.addWidget(self.tree, 3)

        hint = QLabel("Drop files here to import images, videos, audio or fonts.")
        hint.setObjectName("Muted")
        hint.setWordWrap(True)
        loaded_lay.addWidget(hint)
        loaded_lay.addWidget(HLine())

        filter_row = FlowLayout(hspacing=6, vspacing=6)
        filter_row.addWidget(QLabel("Assets"))
        self.kind_combo = QComboBox()
        for key, label in KIND_LABELS.items():
            self.kind_combo.addItem(label, key)
        self.kind_combo.setMinimumWidth(96)
        filter_row.addWidget(self.kind_combo)
        self.btn_import = QPushButton("+ Import")
        self.btn_import.setObjectName("GhostButton")
        self.btn_import.setMinimumHeight(24)
        self.btn_import.setCursor(Qt.PointingHandCursor)
        ensure_button_width(self.btn_import, extra=22)
        filter_row.addWidget(self.btn_import)
        loaded_lay.addLayout(filter_row)

        self.list = QListWidget()
        self.list.setIconSize(QSize(40, 40))
        self.list.setAlternatingRowColors(True)
        self.list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.list.setDragEnabled(False)
        self.list.itemDoubleClicked.connect(self._asset_activated)
        self.list.itemClicked.connect(self._asset_selected)
        loaded_lay.addWidget(self.list, 4)

        self.asset_info = QLabel("Select an asset to see its details")
        self.asset_info.setObjectName("Muted")
        self.asset_info.setWordWrap(True)
        loaded_lay.addWidget(self.asset_info)

        self.content_stack.addWidget(loaded_wrap)
        self.content_stack.setCurrentIndex(0)
        panel.add_widget(self.content_stack, 1)

        root.addWidget(panel, 1)

        # wiring
        self.kind_combo.currentIndexChanged.connect(self._kind_changed)
        self.btn_import.clicked.connect(self.import_requested.emit)
        self.btn_open_folder.clicked.connect(self.open_folder_requested.emit)
        self.setAcceptDrops(True)
        install_wheel_guard(self)

    # ------------------------------------------------------------------
    def load_project(self, project: Optional[MotionForgeProject], warnings: Optional[List[str]] = None) -> None:
        self.project = project
        self.content_stack.setCurrentIndex(0 if project is None else 1)
        self._rebuild_tree(warnings or [])
        if project is not None:
            self.manager.refresh(project.root, project.entry_path)
        else:
            self.manager = AssetManager()
        self._rebuild_assets()

    def refresh_assets(self) -> None:
        if self.project is not None:
            self.manager.refresh(self.project.root, self.project.entry_path)
        self._rebuild_assets()

    # ------------------------------------------------------------------
    def _rebuild_tree(self, warnings: List[str]) -> None:
        self.tree.clear()
        if self.project is None:
            item = QTreeWidgetItem(["No project loaded"])
            item.setForeground(0, Qt.gray)
            self.tree.addTopLevelItem(item)
            return
        root_item = QTreeWidgetItem([f"{self.project.name}", ])
        root_item.setForeground(0, Qt.white)
        self.tree.addTopLevelItem(root_item)

        scenes_item = QTreeWidgetItem(["Scenes"])
        for i, s in enumerate(self.project.scenes):
            child = QTreeWidgetItem([f"{s.name}  ({s.start:.2f}s → {s.start + s.duration:.2f}s)"])
            child.setData(0, Qt.UserRole, ("scene", i))
            scenes_item.addChild(child)
        root_item.addChild(scenes_item)

        files_item = QTreeWidgetItem([f"Files ({len(self.manager.assets)})"])
        for kind in ("image", "video", "audio", "font", "script", "style"):
            items = self.manager.by_kind(kind)
            if not items:
                continue
            group = QTreeWidgetItem([f"{KIND_GLYPH[kind]}  {KIND_LABELS[kind]} ({len(items)})"])
            for a in items:
                child = QTreeWidgetItem([a.name])
                child.setToolTip(0, a.rel)
                child.setData(0, Qt.UserRole, ("asset", a.rel))
                group.addChild(child)
            files_item.addChild(group)
        root_item.addChild(files_item)

        issues_item = QTreeWidgetItem(["Validation"])
        if not warnings:
            ok = QTreeWidgetItem(["✓ All references resolved"])
            ok.setForeground(0, Qt.green)
            issues_item.addChild(ok)
        else:
            for w in warnings:
                child = QTreeWidgetItem([w])
                child.setForeground(0, QColor("#f0b34a"))
                child.setToolTip(0, w)
                issues_item.addChild(child)
        root_item.addChild(issues_item)

        root_item.setExpanded(True)
        scenes_item.setExpanded(True)
        issues_item.setExpanded(bool(warnings))

    # ------------------------------------------------------------------
    def _tree_clicked(self, item: QTreeWidgetItem, _column: int) -> None:
        data = item.data(0, Qt.UserRole)
        if not data:
            return
        kind, value = data
        if kind == "scene":
            self.scene_activated.emit(int(value))
        elif kind == "asset":
            self.kind_combo.setCurrentIndex(self.kind_combo.findData("all"))
            self._select_asset_by_rel(value)

    def _tree_double_clicked(self, item: QTreeWidgetItem, _column: int) -> None:
        data = item.data(0, Qt.UserRole)
        if data and data[0] == "asset":
            asset = self.manager.find_by_rel(data[1])
            if asset:
                self.asset_activated.emit(asset)

    # ------------------------------------------------------------------
    def _kind_changed(self) -> None:
        self.current_kind = self.kind_combo.currentData() or "all"
        self._rebuild_assets()

    def _rebuild_assets(self) -> None:
        self.list.clear()
        items = self.manager.assets if self.current_kind == "all" else self.manager.by_kind(self.current_kind)
        if self.project is None:
            self.asset_info.setText("Load a project to browse its assets")
            return
        if not items:
            self.asset_info.setText("No " + KIND_LABELS.get(self.current_kind, "").lower() + " in this project")
            return
        for a in items:
            item = QListWidgetItem(f"{KIND_GLYPH.get(a.kind, '•')}  {a.name}")
            item.setToolTip(f"{a.rel}\n{a.size_text}")
            item.setData(Qt.UserRole, a.rel)
            if a.kind == "image":
                pix = QPixmap(str(a.path))
                if not pix.isNull():
                    item.setIcon(QIcon(pix.scaled(40, 40, Qt.KeepAspectRatio, Qt.SmoothTransformation)))
            self.list.addItem(item)
        self.asset_info.setText(f"{len(items)} item(s) · missing references: {len(self.manager.missing)}")

    def _select_asset_by_rel(self, rel: str) -> None:
        for i in range(self.list.count()):
            item = self.list.item(i)
            if item.data(Qt.UserRole) == rel:
                self.list.setCurrentItem(item)
                self._asset_selected(item)
                return

    def _asset_selected(self, item: QListWidgetItem) -> None:
        rel = item.data(Qt.UserRole)
        asset = self.manager.find_by_rel(rel)
        if not asset:
            return
        info = [f"{asset.rel}", f"{asset.kind.upper()} · {asset.size_text}"]
        if asset.kind in ("video", "audio"):
            info.append("Double-click to preview in the system player")
        self.asset_info.setText("\n".join(info))

    def _asset_activated(self, item: QListWidgetItem) -> None:
        rel = item.data(Qt.UserRole)
        asset = self.manager.find_by_rel(rel)
        if not asset:
            return
        if asset.kind in ("video", "audio", "font"):
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(asset.path)))
        self.asset_activated.emit(asset)

    # ------------------------------------------------------------------
    def dragEnterEvent(self, event):  # noqa: N802
        if self.project is None:
            return
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):  # noqa: N802
        if self.project is None:
            return
        paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
        paths = [p for p in paths if Path(p).is_file()]
        if paths:
            self.files_dropped.emit(paths)
            event.acceptProposedAction()

    def update_scene_list(self, project: MotionForgeProject) -> None:
        self.project = project
        self._rebuild_tree([])
