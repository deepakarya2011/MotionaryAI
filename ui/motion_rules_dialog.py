'''Motion Graphics Rules settings: references → analysis → rules → preset → apply.

Workflow (requirement 11):
    Upload Reference → Analyze Style → Edit Rules → Save Preset → Generate

Design notes
------------
* Reference analysis is two-stage and honest: local measurement always runs
  (FFprobe/FFmpeg + frame statistics), then the *vision model* adds the design
  and motion language.  If the configured provider cannot read images, the
  dialog says so and keeps the measured facts.
* Reference colours are only ever a *suggestion*: the palette is the user's.
* Nothing is applied to generation until the user presses **Apply Rules**.
'''
from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from core.ai.motion_rules import (
    ANIMATION_RULES,
    ASPECT_OPTIONS,
    COMPOSITION_RULES,
    EFFECT_RULES,
    PALETTE_LABELS,
    PALETTE_ROLES,
    THEMES,
    TYPOGRAPHY_RULES,
    ColorPalette,
    MotionRules,
    RuleError,
    StyleProfile,
    reference_ratio,
)
from core.ai.reference_analysis import (
    SUPPORTED_EXTENSIONS,
    ReferenceError,
    analyse_visually,
    extract_frames,
)
from core.ai.reference_style_analysis import (
    AnalysisFailed,
    AnalysisUnsupported,
    analyse_references,
    measured_evidence,
)
from core.ai.rule_engine import RuleEngine, StylePresetStore
from core.ai.style_presets import BUILTIN_PRESETS
from ui.settings_layout import make_scrollable
from utils.ffmpeg_utils import detect_ffmpeg
from utils.logger import get_logger

log = get_logger("rules-ui")

MAX_REFERENCES = 3


class _AnalyseRequest(QThread):
    '''Runs the whole analysis off the UI thread and reports real progress.'''

    progress = Signal(str)
    finished_result = Signal(object, object, str)   # facts(list), profile|None, error text

    def __init__(self, manager, provider: str, model: str, paths: List[str], parent=None):
        super().__init__(parent)
        self.manager, self.provider, self.model, self.paths = manager, provider, model, paths

    def run(self):
        ff = detect_ffmpeg()
        facts: List[dict] = []
        frame_groups: List[List[Path]] = []
        try:
            for index, path in enumerate(self.paths, 1):
                self.progress.emit(f"Measuring reference {index}/{len(self.paths)}: {Path(path).name}")
                analysis = analyse_visually(ff.ffmpeg, ff.ffprobe, path)
                facts.append(analysis.to_dict())
                frame_groups.append([Path(p) for p in analysis.samples])
        except ReferenceError as exc:
            self.finished_result.emit(facts, None, str(exc))
            return
        except Exception as exc:      # never claim success on an unexpected failure
            self.finished_result.emit(facts, None, f"Reference analysis failed: {exc}")
            return
        if not self.manager.supports_images(self.provider):
            self.finished_result.emit(
                facts, None,
                f"{self.provider} cannot analyse images, so no design/motion profile was created. "
                "The measured facts below are real. Choose a vision-capable model in AI Settings "
                "(for example a Gemini model) and analyse again.")
            return
        self.progress.emit("Asking the vision model for the design and motion language…")
        try:
            api = self.manager.create_custom_provider(self.provider, self.model) \
                if self.manager.is_custom(self.provider) else \
                self.manager.create_provider(self.provider, self.model)
            result = analyse_references(api, facts, frame_groups)
            self.finished_result.emit(facts, result, "")
        except AnalysisUnsupported as exc:
            self.finished_result.emit(facts, None, str(exc))
        except AnalysisFailed as exc:
            self.finished_result.emit(facts, None, str(exc))
        except Exception as exc:
            self.finished_result.emit(facts, None, f"Vision analysis failed: {exc}")


class MotionRulesDialog(QDialog):
    '''The "Motion Graphics Rules" settings section.'''

    def __init__(self, settings, manager, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.manager = manager
        self.store = StylePresetStore(settings, builtin_presets=BUILTIN_PRESETS)
        self.engine = RuleEngine(self.store)
        self.references: List[Dict] = []
        self.measured_facts: List[Dict] = []
        self.current: Optional[MotionRules] = None
        self._swatches: Dict[str, QPushButton] = {}
        self._requests: List[_AnalyseRequest] = []
        self._loading = False
        self.setWindowTitle("motionaryAI · Motion Graphics Rules")
        self.setMinimumWidth(760)
        self._loading = True
        self._build()
        self._load_presets()
        self._select_initial()
        self._loading = False
        self._master_toggled(bool(getattr(self.settings, "motion_rules_enabled", True)))
        self.apply_button.setEnabled(bool(self.settings.motion_rules_enabled))

    # ------------------------------------------------------------------ build
    def _master_toggled(self, enabled: bool) -> None:
        self.settings.motion_rules_enabled = bool(enabled)
        if self._loading:
            return
        self.settings.save()
        if self.parent() is not None and getattr(self.parent(), "project", None) is not None:
            self.parent().project.motion_rules_enabled = bool(enabled)
        self.master_toggle.setText(f"Motion Graphics Rules: {'ON' if enabled else 'OFF'}")
        self.master_status.setText(
            "AI generation follows the selected palette, style preset, animation and other creative rules."
            if enabled else
            "Independent AI creative mode is active. Saved creative settings are preserved but ignored for generation."
        )
        for control in self.creative_controls:
            control.setEnabled(enabled)
        self.apply_button.setEnabled(enabled)

    def _build(self) -> None:
        content = QWidget()
        root = QVBoxLayout(content)
        root.setContentsMargins(20, 18, 20, 8)
        root.setSpacing(10)
        title = QLabel("Motion Graphics Rules")
        title.setObjectName("DialogTitle")
        root.addWidget(title)
        master_box = QGroupBox("Master creative rules")
        master_layout = QVBoxLayout(master_box)
        self.master_toggle = QCheckBox("Motion Graphics Rules: ON")
        self.master_toggle.setChecked(bool(getattr(self.settings, "motion_rules_enabled", True)))
        self.master_toggle.setStyleSheet("font-weight: 700; font-size: 14px;")
        self.master_toggle.setToolTip("When OFF, saved creative rules are preserved but excluded from AI generation.")
        self.master_toggle.toggled.connect(self._master_toggled)
        self.master_status = QLabel()
        self.master_status.setObjectName("Muted")
        self.master_status.setWordWrap(True)
        master_layout.addWidget(self.master_toggle)
        master_layout.addWidget(self.master_status)
        root.addWidget(master_box)
        intro = QLabel("Upload 2–3 reference videos to learn their design and motion language. "
                       "Colours are yours to choose — references never set the palette. "
                       "Nothing affects generation until you press Apply Rules.")
        intro.setObjectName("Muted")
        intro.setWordWrap(True)
        root.addWidget(intro)
        self.creative_controls = [self._build_presets_box(), self._build_reference_box(),
                                  self._build_palette_box(), self._build_rules_box()]
        for control in self.creative_controls:
            root.addWidget(control)

        footer = QWidget()
        footer_row = QHBoxLayout(footer)
        footer_row.setContentsMargins(20, 6, 20, 14)
        self.apply_button = QPushButton("Apply Rules")
        self.apply_button.setObjectName("PrimaryButton")
        self.apply_button.clicked.connect(self._apply)
        self.save_button = QPushButton("Save Preset")
        self.save_button.clicked.connect(self._save_preset)
        self.duplicate_button = QPushButton("Duplicate")
        self.duplicate_button.clicked.connect(self._duplicate_preset)
        self.delete_button = QPushButton("Delete")
        self.delete_button.clicked.connect(self._delete_preset)
        self.default_button = QPushButton("Set as Default")
        self.default_button.clicked.connect(self._set_default)
        for button in (self.apply_button, self.save_button, self.duplicate_button,
                       self.delete_button, self.default_button):
            footer_row.addWidget(button)
        footer_row.addStretch(1)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Close)
        self.buttons.rejected.connect(self.reject)
        footer_row.addWidget(self.buttons)
        make_scrollable(self, content, footer, minimum_width=760)
        self.status = QLabel("")
        self.status.setObjectName("Muted")
        self.status.setWordWrap(True)
        footer_row.insertWidget(0, self.status, 1)

    # -- presets ---------------------------------------------------------
    def _build_presets_box(self) -> QGroupBox:
        box = QGroupBox("Style preset")
        row = QHBoxLayout(box)
        self.preset_combo = QComboBox()
        self.preset_combo.setMinimumWidth(280)
        self.preset_combo.currentIndexChanged.connect(self._preset_selected)
        row.addWidget(QLabel("Preset"))
        row.addWidget(self.preset_combo, 1)
        self.active_chip = QLabel("Not applied")
        self.active_chip.setObjectName("Chip")
        row.addWidget(self.active_chip)
        return box

    # -- references ------------------------------------------------------
    def _build_reference_box(self) -> QGroupBox:
        box = QGroupBox("Reference videos (design + motion only)")
        layout = QVBoxLayout(box)
        self.ref_list = QListWidget()
        self.ref_list.setMinimumHeight(96)
        self.ref_list.currentRowChanged.connect(self._reference_selected)
        layout.addWidget(self.ref_list)
        row = QHBoxLayout()
        self.add_ref_button = QPushButton("Add Reference…")
        self.add_ref_button.clicked.connect(self._add_references)
        self.remove_ref_button = QPushButton("Remove")
        self.remove_ref_button.clicked.connect(self._remove_reference)
        self.replace_ref_button = QPushButton("Replace…")
        self.replace_ref_button.clicked.connect(self._replace_reference)
        self.analyse_button = QPushButton("Analyze Reference")
        self.analyse_button.setObjectName("PrimaryButton")
        self.analyse_button.clicked.connect(self._analyse)
        for button in (self.add_ref_button, self.remove_ref_button, self.replace_ref_button,
                       self.analyse_button):
            row.addWidget(button)
        row.addStretch(1)
        layout.addLayout(row)
        preview_row = QHBoxLayout()
        self.ref_preview = QLabel("No reference selected")
        self.ref_preview.setObjectName("Muted")
        self.ref_preview.setAlignment(Qt.AlignCenter)
        self.ref_preview.setMinimumHeight(120)
        self.ref_preview.setStyleSheet("border:1px solid #2f3540; border-radius:4px;")
        preview_row.addWidget(self.ref_preview, 1)
        self.ref_meta = QLabel("")
        self.ref_meta.setObjectName("Muted")
        self.ref_meta.setWordWrap(True)
        self.ref_meta.setMinimumWidth(220)
        preview_row.addWidget(self.ref_meta, 1)
        layout.addLayout(preview_row)
        self.analysis_status = QLabel("No analysis yet.")
        self.analysis_status.setObjectName("Muted")
        self.analysis_status.setWordWrap(True)
        layout.addWidget(self.analysis_status)
        self.analysis_text = QLabel("")
        self.analysis_text.setWordWrap(True)
        layout.addWidget(self.analysis_text)
        return box

    # -- palette ---------------------------------------------------------
    def _build_palette_box(self) -> QGroupBox:
        box = QGroupBox("Color palette (yours — never taken from the reference)")
        layout = QVBoxLayout(box)
        grid = QGridLayout()
        for index, role in enumerate(PALETTE_ROLES):
            label = QLabel(PALETTE_LABELS[role])
            swatch = QPushButton("")
            swatch.setFixedSize(64, 26)
            swatch.setToolTip(f"Choose the {PALETTE_LABELS[role].lower()} colour")
            swatch.clicked.connect(lambda _=False, r=role: self._pick_colour(r))
            self._swatches[role] = swatch
            grid.addWidget(label, index // 3, (index % 3) * 2)
            grid.addWidget(swatch, index // 3, (index % 3) * 2 + 1)
        layout.addLayout(grid)
        row = QHBoxLayout()
        self.lock_palette = QCheckBox("Lock palette (no variation allowed)")
        self.lock_palette.toggled.connect(self._palette_edited)
        self.variation = QDoubleSpinBox()
        self.variation.setRange(0.0, 1.0)
        self.variation.setSingleStep(0.05)
        self.variation.setDecimals(2)
        self.variation.setToolTip("How much controlled variation the generator may apply")
        self.variation.valueChanged.connect(self._palette_edited)
        row.addWidget(self.lock_palette)
        row.addWidget(QLabel("Allowed variation"))
        row.addWidget(self.variation)
        row.addStretch(1)
        self.palette_source = QLabel("")
        self.palette_source.setObjectName("Muted")
        row.addWidget(self.palette_source)
        layout.addLayout(row)
        return box

    # -- rules -----------------------------------------------------------
    def _build_rules_box(self) -> QGroupBox:
        box = QGroupBox("Rules")
        layout = QVBoxLayout(box)
        form = QFormLayout()
        self.aspect_combo = QComboBox()
        for key, label, _w, _h in ASPECT_OPTIONS:
            self.aspect_combo.addItem(label, key)
        self.aspect_combo.currentIndexChanged.connect(self._aspect_changed)
        form.addRow("Aspect ratio", self.aspect_combo)
        size_row = QHBoxLayout()
        self.width_spin = QSpinBox()
        self.width_spin.setRange(16, 8192)
        self.width_spin.setSingleStep(2)
        self.height_spin = QSpinBox()
        self.height_spin.setRange(16, 8192)
        self.height_spin.setSingleStep(2)
        self.width_spin.valueChanged.connect(self._size_changed)
        self.height_spin.valueChanged.connect(self._size_changed)
        size_row.addWidget(self.width_spin)
        size_row.addWidget(QLabel("×"))
        size_row.addWidget(self.height_spin)
        self.use_ref_ratio = QCheckBox("Use the reference video's ratio")
        self.use_ref_ratio.toggled.connect(self._aspect_changed)
        size_row.addWidget(self.use_ref_ratio)
        size_row.addStretch(1)
        form.addRow("Canvas", size_row)

        self.theme_combo = QComboBox()
        for key, label in THEMES.items():
            self.theme_combo.addItem(label, key)
        self.theme_combo.currentIndexChanged.connect(self._rules_edited)
        form.addRow("Theme", self.theme_combo)
        self.custom_theme = QLineEdit()
        self.custom_theme.setPlaceholderText("Describe the custom theme (used when Theme = Custom)")
        self.custom_theme.editingFinished.connect(self._rules_edited)
        form.addRow("Custom theme", self.custom_theme)

        self.animation_combo = QComboBox()
        for key, label in ANIMATION_RULES.items():
            self.animation_combo.addItem(label, key)
        self.animation_combo.currentIndexChanged.connect(self._rules_edited)
        form.addRow("Animation", self.animation_combo)

        self.typography_combo = QComboBox()
        for key, label in TYPOGRAPHY_RULES.items():
            self.typography_combo.addItem(label, key)
        self.typography_combo.currentIndexChanged.connect(self._rules_edited)
        form.addRow("Typography", self.typography_combo)

        self.composition_combo = QComboBox()
        for key, label in COMPOSITION_RULES.items():
            self.composition_combo.addItem(label, key)
        self.composition_combo.currentIndexChanged.connect(self._rules_edited)
        form.addRow("Composition", self.composition_combo)

        effects_host = QWidget()
        effects_layout = QGridLayout(effects_host)
        effects_layout.setContentsMargins(0, 0, 0, 0)
        self.effect_checks: Dict[str, QCheckBox] = {}
        for index, (key, label) in enumerate(EFFECT_RULES.items()):
            check = QCheckBox(label)
            check.toggled.connect(self._rules_edited)
            self.effect_checks[key] = check
            effects_layout.addWidget(check, index // 4, index % 4)
        form.addRow("Effects", effects_host)
        layout.addLayout(form)
        return box

    # ------------------------------------------------------------------ load
    def _load_presets(self) -> None:
        self._loading = True
        self.preset_combo.clear()
        for rules in self.store.all():
            self.preset_combo.addItem(rules.name, rules.uid)
        self._loading = False

    def _select_initial(self) -> None:
        target = (self.store.active() or self.store.default()
                  or (self.store.all()[0] if self.store.all() else None))
        if target is None:
            return
        index = self.preset_combo.findData(target.uid)
        if index >= 0:
            self.preset_combo.setCurrentIndex(index)
            self._preset_selected(index)

    def _preset_selected(self, _index: int) -> None:
        if self._loading:
            return
        uid = str(self.preset_combo.currentData() or "")
        rules = self.store.get(uid)
        if rules is None:
            return
        # Editing a preset must not mutate the stored object.
        self.current = MotionRules.from_dict(rules.to_dict()) or MotionRules()
        self.references = [dict(item) for item in rules.references]
        self.measured_facts = []
        self._fill_widgets(self.current)
        self._refresh_reference_list()
        active = self.store.active()
        if active is not None and active.uid == rules.uid:
            self.active_chip.setText("Applied to generation")
            self.active_chip.setObjectName("ChipOk")
        else:
            self.active_chip.setText("Not applied")
            self.active_chip.setObjectName("Chip")
        self.active_chip.style().unpolish(self.active_chip)
        self.active_chip.style().polish(self.active_chip)
        self._set_status(f"Editing '{rules.name}'.")

    def _fill_widgets(self, rules: MotionRules) -> None:
        self._loading = True
        try:
            index = self.aspect_combo.findData(rules.aspect_ratio)
            self.aspect_combo.setCurrentIndex(index if index >= 0 else self.aspect_combo.count() - 1)
            self.width_spin.setValue(rules.width)
            self.height_spin.setValue(rules.height)
            self.use_ref_ratio.setChecked(rules.use_reference_ratio)
            self._set_combo(self.theme_combo, rules.theme)
            self.custom_theme.setText(rules.custom_theme)
            self._set_combo(self.animation_combo, rules.animation)
            self._set_combo(self.typography_combo, rules.typography)
            self._set_combo(self.composition_combo, rules.composition)
            for key, check in self.effect_checks.items():
                check.setChecked(key in rules.effects)
            self.lock_palette.setChecked(rules.palette.locked)
            self.variation.setValue(float(rules.palette.variation))
            self._refresh_swatches(rules.palette)
        finally:
            self._loading = False

    @staticmethod
    def _set_combo(combo: QComboBox, value: str) -> None:
        index = combo.findData(value)
        if index >= 0:
            combo.setCurrentIndex(index)

    def _refresh_swatches(self, palette: ColorPalette) -> None:
        for role, button in self._swatches.items():
            colour = palette.colors.get(role, "#000000")
            text_colour = "#101010" if QColor(colour).lightness() > 140 else "#ffffff"
            button.setText(colour.upper())
            button.setStyleSheet(
                f"background:{colour}; color:{text_colour}; border:1px solid #2f3540; "
                "border-radius:4px; font-size:10px;")
        self.palette_source.setText("Reference suggestion (edit freely)" if palette.source == "reference"
                                    else "User palette")

    # ------------------------------------------------------------------ edits
    def _aspect_changed(self, _value=None) -> None:
        if self._loading or self.current is None:
            return
        key = str(self.aspect_combo.currentData() or "9:16")
        if self.use_ref_ratio.isChecked():
            ratio_source = next((r for r in self.references if r.get("width") and r.get("height")), None)
            if ratio_source:
                self.current.apply_aspect("custom", int(ratio_source["width"]),
                                          int(ratio_source["height"]), from_reference=True)
            else:
                self._set_status("No analysed reference yet — analyse a reference to use its ratio.")
                self.use_ref_ratio.setChecked(False)
                return
        elif key == "custom":
            self.current.apply_aspect("custom", self.width_spin.value(), self.height_spin.value())
        else:
            self.current.apply_aspect(key)
        self._loading = True
        self.width_spin.setValue(self.current.width)
        self.height_spin.setValue(self.current.height)
        self._loading = False
        self.current.modified = True

    def _size_changed(self, _value=None) -> None:
        if self._loading or self.current is None:
            return
        try:
            self.current.apply_aspect("custom", self.width_spin.value(), self.height_spin.value())
            self.current.modified = True
            index = self.aspect_combo.findData(self.current.aspect_ratio)
            self._loading = True
            self.aspect_combo.setCurrentIndex(index if index >= 0 else self.aspect_combo.count() - 1)
            self._loading = False
        except RuleError as exc:
            self._set_status(str(exc))

    def _rules_edited(self, _value=None) -> None:
        if self._loading or self.current is None:
            return
        self.current.theme = str(self.theme_combo.currentData() or "reference")
        self.current.custom_theme = self.custom_theme.text().strip()
        self.current.animation = str(self.animation_combo.currentData() or "smooth")
        self.current.typography = str(self.typography_combo.currentData() or "reference")
        self.current.composition = str(self.composition_combo.currentData() or "reference")
        self.current.effects = [key for key, check in self.effect_checks.items() if check.isChecked()]
        self.current.modified = True

    def _palette_edited(self, _value=None) -> None:
        if self._loading or self.current is None:
            return
        self.current.palette.locked = self.lock_palette.isChecked()
        self.current.palette.variation = float(self.variation.value())
        self.current.modified = True

    def _pick_colour(self, role: str) -> None:
        if self.current is None:
            return
        current = QColor(self.current.palette.colors.get(role, "#000000"))
        chosen = QColorDialog.getColor(current, self, f"{PALETTE_LABELS[role]} colour")
        if not chosen.isValid():
            return
        self.current.palette.colors[role] = chosen.name()
        self.current.palette.source = "user"
        self.current.modified = True
        self._refresh_swatches(self.current.palette)

    # ------------------------------------------------------------------ references
    def _refresh_reference_list(self) -> None:
        self.ref_list.clear()
        for item in self.references:
            label = Path(str(item.get("path", ""))).name
            if item.get("width"):
                label += f" · {item['width']}×{item['height']} · {item.get('aspect_ratio', '')}"
            if item.get("duration"):
                label += f" · {float(item['duration']):.1f}s"
            if not item.get("analysed"):
                label += " · not analysed"
            self.ref_list.addItem(QListWidgetItem(label))
        if self.ref_list.count() and self.ref_list.currentRow() < 0:
            self.ref_list.setCurrentRow(0)
        self.add_ref_button.setEnabled(len(self.references) < MAX_REFERENCES)
        self._reference_selected(self.ref_list.currentRow())

    def _reference_selected(self, row: int) -> None:
        valid = 0 <= row < len(self.references)
        self.remove_ref_button.setEnabled(valid)
        self.replace_ref_button.setEnabled(valid)
        self.analyse_button.setEnabled(bool(self.references))
        if not valid:
            self.ref_preview.setText("No reference selected")
            self.ref_preview.setPixmap(QPixmap())
            self.ref_meta.setText("")
            return
        item = self.references[row]
        facts = item
        self.ref_meta.setText(
            f"{Path(str(item.get('path', ''))).name}\n"
            f"{facts.get('width', '?')}×{facts.get('height', '?')} · {facts.get('aspect_ratio', '')}\n"
            f"{float(facts.get('duration') or 0):.1f}s · {facts.get('frame_count_sampled', 0)} frames measured\n"
            + ("Analysed" if item.get("analysed") else "Not analysed yet"))
        thumb = self._thumbnail(Path(str(item.get("path", ""))))
        if thumb is not None:
            self.ref_preview.setPixmap(thumb)
            self.ref_preview.setText("")
        else:
            self.ref_preview.setPixmap(QPixmap())
            self.ref_preview.setText("Preview unavailable")

    def _thumbnail(self, path: Path) -> Optional[QPixmap]:
        '''One frame via FFmpeg (temp), scaled to the preview box.'''
        ff = detect_ffmpeg()
        if not ff.ffmpeg or not path.is_file():
            return None
        import tempfile
        try:
            workdir = Path(tempfile.mkdtemp(prefix="mf_thumb_"))
            frames = extract_frames(ff.ffmpeg, path, [0.2], workdir)
        except ReferenceError:
            return None
        if not frames:
            return None
        pix = QPixmap(str(frames[0][1]))
        if pix.isNull():
            return None
        return pix.scaled(280, 200, Qt.KeepAspectRatio, Qt.SmoothTransformation)

    def _add_references(self) -> None:
        if len(self.references) >= MAX_REFERENCES:
            self._set_status(f"Up to {MAX_REFERENCES} reference videos are supported.")
            return
        patterns = " ".join(f"*{ext}" for ext in sorted(SUPPORTED_EXTENSIONS))
        paths, _ = QFileDialog.getOpenFileNames(self, "Add reference videos", "",
                                                f"Video files ({patterns})")
        for path in paths:
            if len(self.references) >= MAX_REFERENCES:
                self._set_status(f"Up to {MAX_REFERENCES} reference videos are supported.")
                break
            if any(item.get("path") == path for item in self.references):
                continue
            self.references.append({"path": path, "analysed": False})
        self._refresh_reference_list()

    def _remove_reference(self) -> None:
        row = self.ref_list.currentRow()
        if 0 <= row < len(self.references):
            del self.references[row]
            self._refresh_reference_list()

    def _replace_reference(self) -> None:
        row = self.ref_list.currentRow()
        if not (0 <= row < len(self.references)):
            return
        patterns = " ".join(f"*{ext}" for ext in sorted(SUPPORTED_EXTENSIONS))
        path, _ = QFileDialog.getOpenFileName(self, "Replace reference video", "",
                                              f"Video files ({patterns})")
        if path:
            self.references[row] = {"path": path, "analysed": False}
            self._refresh_reference_list()

    # ------------------------------------------------------------------ analysis
    def _analyse(self) -> None:
        if not self.settings.motion_rules_enabled:
            self._set_status("Turn Motion Graphics Rules ON to analyze and edit a creative reference profile.")
            return
        if self.current is None:
            self._set_status("Select a style preset first.")
            return
        paths = [str(item.get("path")) for item in self.references if item.get("path")]
        if not paths:
            self._set_status("Add at least one reference video first.")
            return
        provider = str(getattr(self.settings, "ai_provider", "") or "")
        model = str(getattr(self.settings, "ai_model", "") or "")
        self.analyse_button.setEnabled(False)
        self.analysis_status.setText("Analysing… extracting frames and measuring them.")
        request = _AnalyseRequest(self.manager, provider, model, paths, self)
        request.progress.connect(self.analysis_status.setText)
        request.finished_result.connect(self._analysis_finished)
        request.finished.connect(lambda r=request: self._requests.remove(r) if r in self._requests else None)
        self._requests.append(request)
        request.start()

    def _analysis_finished(self, facts, result, error: str) -> None:
        self.analyse_button.setEnabled(True)
        self.measured_facts = list(facts or [])
        # Persist the measured metadata (never the temp frames).
        for index, fact in enumerate(self.measured_facts):
            if index < len(self.references):
                merged = dict(self.references[index])
                merged.update({key: fact.get(key) for key in (
                    "width", "height", "aspect_ratio", "duration", "frame_count_sampled")})
                merged["analysed"] = bool(result) or bool(fact)
                self.references[index] = merged
        self._refresh_reference_list()
        evidence = "\n".join("• " + line for line in measured_evidence(self.measured_facts))
        if error:
            # Requirement: never pretend the analysis succeeded.
            self.analysis_status.setText("Measured only — no style profile created.")
            self.analysis_text.setText(error + ("\n\nMeasured facts:\n" + evidence if evidence else ""))
            self._set_status("Analysis incomplete — see the reference section for the reason.")
            return
        profile: StyleProfile = result.profile
        self.current.style = profile
        self.current.modified = True
        if reference_ratio(self.current) and not self.current.use_reference_ratio:
            pass   # the user keeps their chosen canvas; the reference ratio is only offered
        summary = [
            f"Provider: {result.provider} · {result.model} · {result.frames_sent} frames sent",
            f"Visual identity: {profile.visual_identity or '—'}",
            f"Design language: {', '.join(profile.design_language) or '—'}",
            f"Background: {profile.background_style or '—'} · Lighting: {profile.lighting or '—'}",
            f"Glow/blur: {profile.glow_blur or '—'} · Depth: {profile.depth or '—'}",
            f"Typography: {', '.join(f'{k}={v}' for k, v in profile.typography.items()) or '—'}",
            f"Animation: {', '.join(f'{k}={v}' for k, v in profile.animation.items()) or '—'}",
            f"Composition: {', '.join(f'{k}={v}' for k, v in profile.composition.items()) or '—'}",
            f"Transitions: {profile.transitions or '—'} · Pacing: {profile.pacing or '—'}",
            "Confidence: " + ", ".join(f"{k} {v}" for k, v in (profile.confidence or {}).items()),
        ]
        self.analysis_status.setText("Style profile created from the reference frames.")
        self.analysis_text.setText("\n".join(summary) + ("\n\nMeasured facts:\n" + evidence if evidence else ""))
        self._set_status("Analysis complete. Colours were intentionally not taken from the reference.")

    # ------------------------------------------------------------------ actions
    def _collect(self) -> Optional[MotionRules]:
        if self.current is None:
            return None
        self._rules_edited()
        self._palette_edited()
        self.current.references = [dict(item) for item in self.references]
        try:
            self.current.validate()
        except RuleError as exc:
            QMessageBox.warning(self, "Invalid rules", str(exc))
            return None
        return self.current

    def _save_preset(self) -> None:
        rules = self._collect()
        if rules is None:
            return
        name, ok = self._ask_name("Preset name", rules.name)
        if not ok:
            return
        # Renaming keeps the preset identity; a new name on a built-in preset
        # creates a user copy so built-ins are never silently replaced.
        base = next((b for b in BUILTIN_PRESETS if b.uid == rules.uid), None)
        if base is not None and name.strip() != base.name:
            rules = rules.with_new_uid()
        rules.name = name
        try:
            saved = self.store.save(rules)
        except RuleError as exc:
            QMessageBox.warning(self, "Could not save preset", str(exc))
            return
        self.current = MotionRules.from_dict(saved.to_dict())
        self._load_presets()
        index = self.preset_combo.findData(saved.uid)
        if index >= 0:
            self._loading = True
            self.preset_combo.setCurrentIndex(index)
            self._loading = False
        self._set_status(f"Saved preset '{saved.name}'.")

    def _duplicate_preset(self) -> None:
        rules = self._collect()
        if rules is None:
            return
        name, ok = self._ask_name("Duplicate as", f"{rules.name} copy")
        if not ok:
            return
        try:
            if self.store.get(rules.uid) is not None:
                self.store.save(rules)          # make sure the source exists
            copy = self.store.duplicate(rules.uid, name)
        except RuleError as exc:
            QMessageBox.warning(self, "Could not duplicate", str(exc))
            return
        self._load_presets()
        index = self.preset_combo.findData(copy.uid)
        if index >= 0:
            self.preset_combo.setCurrentIndex(index)
            self._preset_selected(index)
        self._set_status(f"Duplicated as '{copy.name}'.")

    def _delete_preset(self) -> None:
        uid = str(self.preset_combo.currentData() or "")
        if not uid:
            return
        rules = self.store.get(uid)
        if rules is None:
            return
        if QMessageBox.question(self, "Delete preset", f"Delete the style preset '{rules.name}'?",
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        self.store.delete(uid)
        self._load_presets()
        self.current = None
        self._select_initial()
        self._set_status("Preset deleted.")

    def _set_default(self) -> None:
        uid = str(self.preset_combo.currentData() or "")
        if not uid:
            return
        try:
            self.store.set_default(uid)
        except RuleError as exc:
            QMessageBox.warning(self, "Default preset", str(exc))
            return
        self._preset_selected(self.preset_combo.currentIndex())
        self._set_status("Default preset set and applied.")

    def _apply(self) -> None:
        rules = self._collect()
        if rules is None:
            return
        try:
            saved = self.store.save(rules)
            self.store.set_active(saved.uid)
        except RuleError as exc:
            QMessageBox.warning(self, "Could not apply rules", str(exc))
            return
        self.current = MotionRules.from_dict(saved.to_dict())
        self._load_presets()
        self._preset_selected(self.preset_combo.findData(saved.uid))
        self._set_status(
            f"Applied '{saved.name}': {saved.ratio_label} locked · {saved.theme_label()} · "
            f"{saved.palette_summary()}. The next generation will follow these rules.")
        QMessageBox.information(
            self, "Rules applied",
            f"'{saved.name}' now applies to every generation.\n\n"
            f"Aspect ratio: {saved.ratio_label} ({saved.width}×{saved.height}) — locked\n"
            f"Theme: {saved.theme_label()}\n"
            f"Palette: {saved.palette_summary()}\n\n"
            "Close this dialog and generate motion graphics from the AI Assistant.")

    def _ask_name(self, title: str, default: str):
        from PySide6.QtWidgets import QInputDialog
        name, ok = QInputDialog.getText(self, title, "Preset name:", text=default)
        return (name or "").strip(), ok and bool((name or "").strip())

    def _set_status(self, text: str) -> None:
        self.status.setText(text)
