"""Assets dialog: upload, gallery, preview, analysis, selection and usage hints.

Invoked from the new Assets button beside Generate in the AI Assistant panel.
Assets are copied into the open project (never temporary), analysed (local +
vision) and then injected into the generation context.
"""
from __future__ import annotations

from pathlib import Path
from typing import List, Optional

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout,
    QLabel, QListWidget, QListWidgetItem, QMessageBox, QPushButton,
    QVBoxLayout, QWidget,
)

from core.ai.asset_analysis import analyze_asset
from core.ai.asset_registry import (
    AssetError, AssetRecord, AssetRegistry,
)
from ui.settings_layout import fit_dialog_to_screen
from utils.logger import get_logger

log = get_logger("assets-dialog")

USAGE_LABELS = {
    "ai-decide": "Let AI decide",
    "background": "Background",
    "foreground": "Foreground",
    "logo": "Logo branding",
    "main-subject": "Main subject",
    "reference-only": "Reference only",
}


class AssetCard(QWidget):
    """One asset in the gallery: thumbnail, meta, selection and actions."""

    toggled = Signal(str, bool)          # asset_id, selected
    replaced = Signal(str)
    removed = Signal(str)
    analysed = Signal(str)

    def __init__(self, record: AssetRecord, root: Path, parent=None):
        super().__init__(parent)
        self.record = record
        self.root = root
        self.setObjectName("AssetCard")
        self.setFrameShape(QFrame.NoFrame)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        self.thumb = QLabel()
        self.thumb.setFixedSize(150, 90)
        self.thumb.setAlignment(Qt.AlignCenter)
        self.thumb.setStyleSheet("background:#14181f; border-radius:4px;")
        layout.addWidget(self.thumb)
        self._load_thumbnail()

        name = QLabel(record.original_name)
        name.setWordWrap(True)
        name.setToolTip(record.filename)
        layout.addWidget(name)

        meta_bits = [record.kind]
        if record.width and record.height:
            meta_bits.append(f"{record.width}×{record.height}")
        if record.duration:
            meta_bits.append(f"{record.duration:.1f}s")
        if record.transparent:
            meta_bits.append("transparent")
        meta = QLabel(" · ".join(meta_bits))
        meta.setObjectName("Muted")
        meta.setWordWrap(True)
        layout.addWidget(meta)

        status = record.analysis_status
        if status == "analyzed" and record.description:
            desc = QLabel(record.description[:120])
        elif status == "failed":
            desc = QLabel(f"⚠ {record.analysis_message or 'analysis failed'}")
        elif status == "pending":
            desc = QLabel("Not analysed yet")
        else:
            desc = QLabel("")
        desc.setObjectName("Muted")
        desc.setWordWrap(True)
        desc.setToolTip(record.analysis_message or record.description)
        layout.addWidget(desc)

        self.select_box = QCheckBox("Include in next generation")
        self.select_box.setChecked(record.selected)
        self.select_box.toggled.connect(lambda checked: self.toggled.emit(self.record.asset_id, checked))
        layout.addWidget(self.select_box)

        self.usage_combo = QComboBox()
        for value, label in USAGE_LABELS.items():
            self.usage_combo.addItem(label, value)
        index = self.usage_combo.findData(record.usage_hint)
        self.usage_combo.setCurrentIndex(max(0, index))
        self.usage_combo.currentIndexChanged.connect(
            lambda _i: self._usage_changed())
        layout.addWidget(self.usage_combo)

        buttons = QHBoxLayout()
        replace_btn = QPushButton("Replace")
        replace_btn.setObjectName("GhostButton")
        replace_btn.clicked.connect(lambda: self.replaced.emit(self.record.asset_id))
        remove_btn = QPushButton("Remove")
        remove_btn.setObjectName("GhostButton")
        remove_btn.clicked.connect(lambda: self.removed.emit(self.record.asset_id))
        buttons.addWidget(replace_btn)
        buttons.addWidget(remove_btn)
        layout.addLayout(buttons)

    def _usage_changed(self):
        self.record.usage_hint = self.usage_combo.currentData() or "ai-decide"
        self.analysed.emit(self.record.asset_id)

    def _load_thumbnail(self):
        path = self.root / self.record.filename
        pixmap: Optional[QPixmap] = None
        if self.record.kind in ("image", "logo"):
            pixmap = QPixmap(str(path))
        elif self.record.kind == "video" and self.record.frames:
            candidate = QPixmap(str(self.root / self.record.frames[0]))
            if not candidate.isNull():
                pixmap = candidate
        if pixmap is None or pixmap.isNull():
            self.thumb.setText({"video": "▶", "audio": "♪", "font": "A"}.get(self.record.kind, "▤"))
            self.thumb.setStyleSheet("background:#14181f; border-radius:4px; color:#9aa3b2; font-size:28px;")
        else:
            self.thumb.setPixmap(pixmap.scaled(
                self.thumb.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))


class AssetsDialog(QDialog):
    """Asset management panel: upload, drop, analyse, select and manage."""

    def __init__(self, registry: AssetRegistry, manager, provider: str, model: str,
                 api_key: str, base_url: str = "", parent=None):
        super().__init__(parent)
        self.registry = registry
        self.manager = manager
        self.provider, self.model, self.api_key = provider, model, api_key
        self.base_url = base_url
        self.setWindowTitle("Project Assets")
        self.setModal(True)
        self.setMinimumSize(660, 560)

        layout = QVBoxLayout(self)
        header = QHBoxLayout()
        title = QLabel("Project Assets")
        title.setObjectName("DialogTitle")
        header.addWidget(title)
        header.addStretch(1)
        self.provider_label = QLabel(f"Vision analysis: {provider} · {model}" if provider else "No provider")
        self.provider_label.setObjectName("Muted")
        header.addWidget(self.provider_label)
        layout.addLayout(header)

        self.status = QLabel("Drag & drop files here, or use Upload. Assets are copied into the project.")
        self.status.setObjectName("Muted")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        buttons = QHBoxLayout()
        self.btn_upload = QPushButton("Upload assets…")
        self.btn_upload.setObjectName("PrimaryButton")
        self.btn_upload.clicked.connect(self._upload_dialog)
        buttons.addWidget(self.btn_upload)
        self.btn_analyze = QPushButton("Analyze selected")
        self.btn_analyze.clicked.connect(self._analyze_selected)
        buttons.addWidget(self.btn_analyze)
        self.btn_reload = QPushButton("Reload from project")
        self.btn_reload.setObjectName("GhostButton")
        self.btn_reload.clicked.connect(self._reload)
        buttons.addWidget(self.btn_reload)
        buttons.addStretch(1)
        layout.addLayout(buttons)

        # Gallery (drop target)
        self.gallery = QListWidget()
        self.gallery.setViewMode(QListWidget.IconMode)
        self.gallery.setResizeMode(QListWidget.Adjust)
        self.gallery.setIconSize(QSize(96, 64))
        self.gallery.setSpacing(8)
        self.gallery.setAcceptDrops(True)
        self.gallery.setDragDropMode(QListWidget.DropOnly)
        self.gallery.setWordWrap(True)
        layout.addWidget(self.gallery, 1)

        summary = QLabel("")
        summary.setObjectName("Muted")
        summary.setWordWrap(True)
        self.summary_label = summary
        layout.addWidget(summary)

        self.setAcceptDrops(True)
        self._refresh()
        from ui.settings_layout import install_wheel_guard
        install_wheel_guard(self)
        fit_dialog_to_screen(self)

    # ------------------------------------------------------------------
    def _refresh(self):
        self.gallery.clear()
        for record in self.registry.records:
            item = QListWidgetItem(record.original_name)
            item.setData(Qt.UserRole, record.asset_id)
            check_state = Qt.Checked if record.selected else Qt.Unchecked
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(check_state)
            icon = self._icon_for(record)
            if not icon.isNull():
                item.setIcon(icon)
            tooltip_bits = [record.filename, f"type: {record.kind}"]
            if record.description:
                tooltip_bits.append(record.description)
            if record.analysis_message:
                tooltip_bits.append(record.analysis_message)
            item.setToolTip("\n".join(tooltip_bits))
            self.gallery.addItem(item)
        self._update_summary()

    def _icon_for(self, record: AssetRecord) -> QIcon:
        path = self.registry.absolute_path(record)
        if record.kind in ("image", "logo"):
            pixmap = QPixmap(str(path))
            if not pixmap.isNull():
                return QIcon(pixmap.scaled(128, 128, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        if record.kind == "video" and record.frames:
            frame = self.registry.root / record.frames[0]
            if frame.is_file():
                pixmap = QPixmap(str(frame))
                if not pixmap.isNull():
                    return QIcon(pixmap.scaled(128, 128, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        return QIcon()

    def _update_summary(self):
        records = self.registry.records
        selected = [r for r in records if r.selected]
        if not records:
            self.summary_label.setText("No assets yet. Upload a logo, product image or video.")
            return
        missing = self.registry.missing_files()
        bits = [f"{len(records)} asset(s), {len(selected)} selected for generation"]
        analyzed = sum(1 for r in records if r.analysis_status == "analyzed")
        bits.append(f"{analyzed} analyzed")
        if missing:
            bits.append("⚠ missing files: " + ", ".join(missing))
        self.summary_label.setText(" · ".join(bits))

    # ------------------------------------------------------------------
    # upload
    # ------------------------------------------------------------------
    def _upload_dialog(self):
        files, _filter = QFileDialog.getOpenFileNames(
            self, "Upload assets",
            "", "Creative assets (*.png *.jpg *.jpeg *.webp *.gif *.svg *.bmp *.avif "
                "*.mp4 *.mov *.webm *.mkv *.m4v *.avi *.ogv *.mp3 *.wav *.ogg *.m4a "
                "*.aac *.flac *.opus *.woff *.woff2 *.ttf *.otf);;All files (*)")
        if files:
            self._upload_paths([Path(f) for f in files])

    def _upload_paths(self, paths: List[Path]):
        uploaded = []
        for path in paths:
            try:
                record = self.registry.upload(path)
            except AssetError as exc:
                QMessageBox.warning(self, "Asset rejected", f"{path.name}: {exc}")
                continue
            uploaded.append(record)
        if uploaded:
            self._refresh()
            self.status.setText(f"Uploaded {len(uploaded)} asset(s). Click “Analyze selected” to analyze them.")
            self._analyze(uploaded)

    # ------------------------------------------------------------------
    # analysis
    # ------------------------------------------------------------------
    def _analyze_selected(self):
        targets = [r for r in self.registry.records if r.selected]
        if not targets:
            self.status.setText("Select at least one asset to analyze.")
            return
        self._analyze(targets)

    def _analyze(self, records: List[AssetRecord]):
        self.btn_analyze.setEnabled(False)
        self.btn_upload.setEnabled(False)
        try:
            for record in records:
                self.status.setText(f"Analyzing {record.original_name}…")
                analyze_asset(
                    record, self.registry, manager=self.manager,
                    provider=self.provider, model=self.model, api_key=self.api_key,
                    base_url=self.base_url)
        finally:
            self.btn_analyze.setEnabled(True)
            self.btn_upload.setEnabled(True)
            self._refresh()

    # ------------------------------------------------------------------
    def _reload(self):
        self.registry.load()
        self._refresh()
        self.status.setText("Reloaded asset registry from project metadata.")

    # ------------------------------------------------------------------
    # Qt drag & drop
    # ------------------------------------------------------------------
    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        paths = [Path(url.toLocalFile()) for url in event.mimeData().urls() if url.toLocalFile()]
        if paths:
            self._upload_paths(paths)

    # ------------------------------------------------------------------
    def apply_selection(self):
        """Persist the checkbox/usage state shown in the gallery."""
        for index in range(self.gallery.count()):
            item = self.gallery.item(index)
            record = self.registry.get(item.data(Qt.UserRole))
            if record is not None:
                record.selected = item.checkState() == Qt.Checked
        self.registry.save()

    def selected_records(self) -> List[AssetRecord]:
        return self.registry.selected()
