'''Built-in prompt-based generation, progress and results panel.

The media-driven workflow (voiceover / video → motion graphics) lives in its own
dedicated workspace: :mod:`ui.voiceover_motion_panel` ("Voiceover to Motion").
'''
from __future__ import annotations

import time

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy, QSpinBox, QVBoxLayout, QWidget)

from core import aspect_ratio as ar
from core.prompt_settings import format_detected_banner, parse_prompt_settings
from ui.generation_progress import GenerationProgress
from ui.settings_layout import FlowLayout, configure_combobox_popups, install_wheel_guard


class AIAssistantPanel(QWidget):
    generate_requested = Signal(str, str, str, bool, str)  # prompt, parent, name, modify, asset paths JSON
    settings_requested = Signal()
    rules_requested = Signal()
    assets_requested = Signal()   # open the project Assets dialog
    prompt_settings_detected = Signal(object)
    generation_settings_changed = Signal(object)  # {"aspect_ratio", "resolution", "width", "height", "fps", ...}

    def __init__(self, parent=None):
        super().__init__(parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        body = QWidget()
        body.setMinimumWidth(0)
        root = QVBoxLayout(body)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(6)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)
        self.media_path = ""
        self.media_info = {}
        self._waveform = ""
        header = FlowLayout(hspacing=6, vspacing=6)
        title = QLabel("AI Motion")
        title.setObjectName("DialogTitle")
        header.addWidget(title)
        self.settings_button = QPushButton("AI Settings…")
        self.settings_button.setObjectName("GhostButton")
        self.settings_button.setCursor(Qt.PointingHandCursor)
        self.settings_button.clicked.connect(self.settings_requested.emit)
        header.addWidget(self.settings_button)
        self.rules_button = QPushButton("Motion Graphics Rules…")
        self.rules_button.setObjectName("GhostButton")
        self.rules_button.setCursor(Qt.PointingHandCursor)
        self.rules_button.setToolTip("Reference videos, palette, style presets and applied rules")
        self.rules_button.clicked.connect(self.rules_requested.emit)
        header.addWidget(self.rules_button)
        root.addLayout(header)
        self.provider_label = QLabel("Provider: not configured")
        self.provider_label.setObjectName("Chip")
        self.provider_label.setWordWrap(True)
        root.addWidget(self.provider_label)
        self.modify_check = QCheckBox("Modify open project")
        self.modify_check.setToolTip("Creates a new sibling version based on the currently open project")
        self.modify_check.setEnabled(False)
        root.addWidget(self.modify_check)
        self.mode_label = QLabel("No project loaded · a new project will be generated")
        self.mode_label.setObjectName("Muted")
        self.mode_label.setWordWrap(True)
        root.addWidget(self.mode_label)
        hint = QLabel("Voiceover / video → motion graphics? Switch to the \"V&M\" tab.")
        hint.setObjectName("Muted")
        hint.setWordWrap(True)
        root.addWidget(hint)
        self.assets_hint = QLabel("User assets are included automatically when a project is open. "
                                  "No remote asset downloads.")
        self.assets_hint.setObjectName("Muted")
        self.assets_hint.setWordWrap(True)
        root.addWidget(self.assets_hint)
        self._explicit_fields: set[str] = set()
        self._loading_gen_settings = False
        self._build_generation_settings(root)
        prompt_lbl = QLabel("CREATIVE PROMPT")
        prompt_lbl.setObjectName("SectionTitle")
        root.addWidget(prompt_lbl)
        self.prompt = QPlainTextEdit()
        self.prompt.setPlaceholderText(
            'Describe the animation… e.g. "Create a premium cinematic 3D product launch, dark '
            'background, glowing particles, camera movement and typography. Duration 15 seconds."')
        self.prompt.setMinimumHeight(106)
        root.addWidget(self.prompt)
        self.detected_settings_label = QLabel("")
        self.detected_settings_label.setObjectName("Muted")
        self.detected_settings_label.setWordWrap(True)
        self.detected_settings_label.setVisible(False)
        self.detected_settings_label.setToolTip(
            "Automatically detected technical settings from your prompt (manual Inspector edits override them until the prompt changes)."
        )
        root.addWidget(self.detected_settings_label)
        self._prompt_detect_timer = QTimer(self)
        self._prompt_detect_timer.setSingleShot(True)
        self._prompt_detect_timer.setInterval(180)
        self._prompt_detect_timer.timeout.connect(self.refresh_detected_settings)
        self.prompt.textChanged.connect(self._prompt_detect_timer.start)
        self._last_prompt_sig = None
        name_row = QHBoxLayout()
        name_row.setContentsMargins(0, 0, 0, 0)
        name_row.setSpacing(6)
        self.name = QLineEdit("AI Motion")
        self.name.setPlaceholderText("New project name")
        self.name.setMinimumWidth(110)
        self.name.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        name_row.addWidget(QLabel("Project name:"))
        name_row.addWidget(self.name, 1)
        root.addLayout(name_row)

        self.generate_button = QPushButton("Generate Motion Graphics")
        self.generate_button.setObjectName("PrimaryButton")
        self.generate_button.clicked.connect(self._emit_request)
        btn_pair = QWidget()
        btn_row = QHBoxLayout(btn_pair)
        btn_row.setContentsMargins(0, 0, 0, 0)
        btn_row.setSpacing(6)
        btn_row.addWidget(self.generate_button, 1)
        #: Assets button sits directly beside Generate (AI asset-aware generation).
        self.assets_button = QPushButton("Assets")
        self.assets_button.setObjectName("GhostButton")
        self.assets_button.setToolTip("Upload logos, images and videos; analyze them and use them in the next generation")
        self.assets_button.clicked.connect(self.assets_requested.emit)
        btn_row.addWidget(self.assets_button)
        root.addWidget(btn_pair)
        self.progress = GenerationProgress()
        root.addWidget(self.progress)
        self.rules_label = QLabel("")
        self.rules_label.setObjectName("Muted")
        self.rules_label.setWordWrap(True)
        self.rules_label.setVisible(True)
        self.rules_label.setToolTip("Shows whether generation follows saved creative rules or uses independent AI creative mode.")
        root.addWidget(self.rules_label)
        self.progress.retry_button.clicked.connect(self._emit_request)
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setMinimumHeight(65)
        self.output.setMaximumHeight(130)
        self.output.setPlaceholderText(
            "Generation steps, streamed response preview, generated file list, validation notes "
            "and API errors appear here.")
        root.addWidget(self.output)
        self._last_assets = []
        # The prompt-based generator has no retry-failed-scenes action any more: the
        # media workflow (with its per-batch retry) lives in Voiceover to Motion.
        self.retry_failed_button = None
        configure_combobox_popups(self)
        install_wheel_guard(self)

    def _build_generation_settings(self, parent_layout: QVBoxLayout) -> None:
        """Compact responsive Generation Settings section above the prompt input."""
        card = QFrame()
        card.setObjectName("Panel")
        card_lay = QVBoxLayout(card)
        card_lay.setContentsMargins(10, 8, 10, 8)
        card_lay.setSpacing(6)

        hdr_title = QLabel("GENERATION SETTINGS")
        hdr_title.setObjectName("SectionTitle")
        card_lay.addWidget(hdr_title)
        self.gen_settings_summary = QLabel("16:9 Landscape · 1920×1080 · 30 FPS")
        self.gen_settings_summary.setObjectName("Muted")
        self.gen_settings_summary.setWordWrap(True)
        card_lay.addWidget(self.gen_settings_summary)

        row = FlowLayout(hspacing=10, vspacing=6)

        def _make_field(label_text: str, widget: QWidget) -> QWidget:
            box = QWidget()
            v = QVBoxLayout(box)
            v.setContentsMargins(0, 0, 0, 0)
            v.setSpacing(2)
            lbl = QLabel(label_text)
            lbl.setObjectName("Muted")
            v.addWidget(lbl)
            v.addWidget(widget)
            return box

        self.aspect_ratio_combo = QComboBox()
        self.aspect_ratio_combo.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.aspect_ratio_combo.setMinimumWidth(148)
        for key, label in ar.AI_ASPECT_OPTIONS:
            self.aspect_ratio_combo.addItem(label, key)
        self.aspect_ratio_combo.setToolTip("Output aspect ratio for generated motion graphics")
        row.addWidget(_make_field("Aspect Ratio", self.aspect_ratio_combo))

        self.resolution_combo = QComboBox()
        self.resolution_combo.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.resolution_combo.setMinimumWidth(124)
        for key, label in ar.RESOLUTION_TIERS:
            self.resolution_combo.addItem(label, key)
        self.resolution_combo.setCurrentIndex(max(0, self.resolution_combo.findData("1080p")))
        self.resolution_combo.setToolTip("Target resolution tier (exact width × height computed with aspect ratio)")
        row.addWidget(_make_field("Resolution", self.resolution_combo))

        self.fps_combo = QComboBox()
        self.fps_combo.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.fps_combo.setMinimumWidth(92)
        for fps_val in ar.AI_FPS_OPTIONS:
            self.fps_combo.addItem(f"{fps_val} FPS", fps_val)
        self.fps_combo.setCurrentIndex(max(0, self.fps_combo.findData(30)))
        self.fps_combo.setToolTip("Output frame rate for generated timeline, preview, and final render")
        row.addWidget(_make_field("FPS", self.fps_combo))

        self.duration_combo = QComboBox()
        self.duration_combo.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.duration_combo.setMinimumWidth(122)
        for val, label in ar.AI_DURATION_OPTIONS:
            self.duration_combo.addItem(label, val)
        self.duration_combo.setCurrentIndex(max(0, self.duration_combo.findData(ar.DEFAULT_AI_DURATION)))
        self.duration_combo.setToolTip("Target video duration in seconds for animation timeline, preview, and export")
        row.addWidget(_make_field("Video Duration", self.duration_combo))

        card_lay.addLayout(row)

        self.custom_size_row = QWidget()
        custom_lay = QHBoxLayout(self.custom_size_row)
        custom_lay.setContentsMargins(0, 2, 0, 0)
        custom_lay.setSpacing(6)
        self.custom_size_label = QLabel("Custom size:")
        self.custom_width_spin = QSpinBox()
        self.custom_width_spin.setRange(64, 7680)
        self.custom_width_spin.setSingleStep(2)
        self.custom_width_spin.setValue(1920)
        self.custom_x_label = QLabel("×")
        self.custom_height_spin = QSpinBox()
        self.custom_height_spin.setRange(64, 4320)
        self.custom_height_spin.setSingleStep(2)
        self.custom_height_spin.setValue(1080)
        self.custom_duration_label = QLabel("Custom duration:")
        self.custom_duration_spin = QDoubleSpinBox()
        self.custom_duration_spin.setRange(0.5, 3600.0)
        self.custom_duration_spin.setDecimals(1)
        self.custom_duration_spin.setSingleStep(1.0)
        self.custom_duration_spin.setSuffix(" s")
        self.custom_duration_spin.setValue(ar.DEFAULT_AI_DURATION)
        custom_lay.addWidget(self.custom_size_label)
        custom_lay.addWidget(self.custom_width_spin)
        custom_lay.addWidget(self.custom_x_label)
        custom_lay.addWidget(self.custom_height_spin)
        custom_lay.addWidget(self.custom_duration_label)
        custom_lay.addWidget(self.custom_duration_spin)
        custom_lay.addStretch(1)
        self.custom_size_row.setVisible(False)
        card_lay.addWidget(self.custom_size_row)

        parent_layout.addWidget(card)

        self.aspect_ratio_combo.currentIndexChanged.connect(lambda _i: self._on_selector_changed("aspect_ratio"))
        self.aspect_ratio_combo.activated.connect(lambda _i: self._on_selector_changed("aspect_ratio", explicit=True))
        self.resolution_combo.currentIndexChanged.connect(lambda _i: self._on_selector_changed("resolution"))
        self.resolution_combo.activated.connect(lambda _i: self._on_selector_changed("resolution", explicit=True))
        self.fps_combo.currentIndexChanged.connect(lambda _i: self._on_selector_changed("fps"))
        self.fps_combo.activated.connect(lambda _i: self._on_selector_changed("fps", explicit=True))
        self.duration_combo.currentIndexChanged.connect(lambda _i: self._on_selector_changed("duration"))
        self.duration_combo.activated.connect(lambda _i: self._on_selector_changed("duration", explicit=True))
        self.custom_width_spin.valueChanged.connect(lambda _v: self._on_selector_changed("resolution"))
        self.custom_height_spin.valueChanged.connect(lambda _v: self._on_selector_changed("resolution"))
        self.custom_duration_spin.valueChanged.connect(lambda _v: self._on_selector_changed("duration"))
        self._update_custom_row_visibility()
        self._update_generation_summary()

    def _update_custom_row_visibility(self) -> None:
        is_custom_ratio = str(self.aspect_ratio_combo.currentData() or "16:9") == ar.CUSTOM_KEY
        is_custom_dur = str(self.duration_combo.currentData() or "") == ar.CUSTOM_KEY
        self.custom_size_label.setVisible(is_custom_ratio)
        self.custom_width_spin.setVisible(is_custom_ratio)
        self.custom_x_label.setVisible(is_custom_ratio)
        self.custom_height_spin.setVisible(is_custom_ratio)
        self.custom_duration_label.setVisible(is_custom_dur)
        self.custom_duration_spin.setVisible(is_custom_dur)
        self.custom_size_row.setVisible(is_custom_ratio or is_custom_dur)
        self.resolution_combo.setEnabled(not is_custom_ratio)

    def _on_selector_changed(self, field_name: str, explicit: bool = False) -> None:
        self._update_custom_row_visibility()
        self._update_generation_summary()
        if self._loading_gen_settings and not explicit:
            return
        if field_name == "fps":
            self._explicit_fields.add("fps")
        elif field_name == "duration":
            self._explicit_fields.add("duration")
        else:
            self._explicit_fields.update({"aspect_ratio", "resolution", "width", "height"})
        self.refresh_detected_settings()
        self.generation_settings_changed.emit(self.generation_settings())

    def _update_generation_summary(self) -> None:
        cfg = self.generation_settings()
        ratio_text = self.aspect_ratio_combo.currentText().replace(" — ", " ")
        res_text = self.resolution_combo.currentText() if cfg["aspect_ratio"] != ar.CUSTOM_KEY else "Custom"
        dur = cfg["duration_seconds"]
        self.gen_settings_summary.setText(
            f"{ratio_text} · {cfg['width']}×{cfg['height']} ({res_text}) · {cfg['fps']} FPS · "
            f"{dur:g}s ({cfg['total_frames']} frames)"
        )

    def generation_settings(self) -> dict:
        """Return resolved generation settings currently configured in the AI panel."""
        ratio = str(self.aspect_ratio_combo.currentData() or "16:9")
        tier = str(self.resolution_combo.currentData() or "1080p")
        fps = int(self.fps_combo.currentData() or 30)
        dur_data = self.duration_combo.currentData()
        is_custom_dur = str(dur_data or "") == ar.CUSTOM_KEY
        duration_sec = float(self.custom_duration_spin.value()) if is_custom_dur else float(dur_data or ar.DEFAULT_AI_DURATION)
        duration_sec = max(0.5, round(duration_sec, 3))
        custom_dims = (int(self.custom_width_spin.value()), int(self.custom_height_spin.value()))
        width, height = ar.calculate_resolution(ratio, tier, custom_size=custom_dims)
        eff_ratio = ar.ratio_label(width, height) if ratio == ar.CUSTOM_KEY else ratio
        total_frames = ar.calculate_total_frames(duration_sec, fps)
        return {
            "aspect_ratio": eff_ratio,
            "aspect_choice": ratio,
            "resolution": tier,
            "width": int(width),
            "height": int(height),
            "fps": int(fps),
            "duration": float(duration_sec),
            "duration_seconds": float(duration_sec),
            "duration_is_custom": is_custom_dur,
            "total_frames": int(total_frames),
            "explicit_fields": sorted(self._explicit_fields),
        }

    def explicit_fields(self) -> set[str]:
        return set(self._explicit_fields)

    def clear_explicit_overrides(self) -> None:
        self._explicit_fields.clear()

    def set_generation_settings(
        self,
        *,
        aspect_ratio: str = "16:9",
        resolution: str = "1080p",
        fps: int = 30,
        duration: float = 10.0,
        duration_custom: bool = False,
        width: int | None = None,
        height: int | None = None,
        mark_explicit: bool = False,
    ) -> None:
        """Programmatically set selectors (used when restoring app/project settings)."""
        was = self._loading_gen_settings
        self._loading_gen_settings = True
        try:
            ratio_key = ar.normalize_ai_aspect(aspect_ratio)
            idx_r = self.aspect_ratio_combo.findData(ratio_key)
            self.aspect_ratio_combo.setCurrentIndex(max(0, idx_r))
            tier = ar.normalize_resolution_tier(resolution)
            idx_res = self.resolution_combo.findData(tier)
            self.resolution_combo.setCurrentIndex(max(0, idx_res))
            fps_int = int(fps or 30)
            idx_fps = self.fps_combo.findData(fps_int)
            if idx_fps < 0:
                self.fps_combo.addItem(f"{fps_int} FPS", fps_int)
                idx_fps = self.fps_combo.count() - 1
            self.fps_combo.setCurrentIndex(max(0, idx_fps))
            dur_val = max(0.5, float(duration or ar.DEFAULT_AI_DURATION))
            idx_dur = -1 if duration_custom else next(
                (i for i in range(self.duration_combo.count())
                 if isinstance(self.duration_combo.itemData(i), (int, float))
                 and abs(float(self.duration_combo.itemData(i)) - dur_val) < 1e-3),
                -1,
            )
            if idx_dur >= 0:
                self.duration_combo.setCurrentIndex(idx_dur)
                self.custom_duration_spin.setValue(dur_val)
            else:
                idx_cust = self.duration_combo.findData(ar.CUSTOM_KEY)
                self.duration_combo.setCurrentIndex(max(0, idx_cust))
                self.custom_duration_spin.setValue(dur_val)
            if width and height:
                self.custom_width_spin.setValue(int(width))
                self.custom_height_spin.setValue(int(height))
            if mark_explicit:
                self._explicit_fields.update({"aspect_ratio", "resolution", "width", "height", "fps", "duration"})
            self._update_custom_row_visibility()
            self._update_generation_summary()
        finally:
            self._loading_gen_settings = was

    def sync_from_project(self, project) -> None:
        """Restore generation settings stored with an opened project without marking explicit lock."""
        if project is None:
            return
        saved = getattr(project, "generation_settings", None)
        if not isinstance(saved, dict) or not saved:
            saved = (getattr(project, "extra", None) or {}).get("generation_settings")
        if isinstance(saved, dict) and saved:
            ratio = str(saved.get("aspect_ratio") or ar.ratio_label(project.width, project.height))
            res = str(saved.get("resolution") or ar.detect_resolution_tier(project.width, project.height))
            fps = int(saved.get("fps") or project.fps or 30)
            dur = float(saved.get("duration_seconds") or saved.get("duration") or project.duration or ar.DEFAULT_AI_DURATION)
            dur_custom = bool(saved.get("duration_is_custom", False))
            w = int(saved.get("width") or project.width)
            h = int(saved.get("height") or project.height)
        else:
            ratio = ar.ratio_label(project.width, project.height)
            res = ar.detect_resolution_tier(project.width, project.height)
            fps = int(project.fps or 30)
            dur = float(project.duration or ar.DEFAULT_AI_DURATION)
            dur_custom = False
            w, h = int(project.width), int(project.height)
            # Only switch to custom when standard (ratio, tier) cannot represent w x h cleanly
            calc_w, calc_h = ar.calculate_resolution(ar.normalize_ai_aspect(ratio), res)
            if (calc_w, calc_h) != (w, h):
                ratio = ar.CUSTOM_KEY
        self.clear_explicit_overrides()
        self.set_generation_settings(
            aspect_ratio=ratio,
            resolution=res,
            fps=fps,
            duration=dur,
            duration_custom=dur_custom,
            width=w,
            height=h,
            mark_explicit=False,
        )

    def _scrub_mode(self) -> None:
        """No media state here: voiceover/video generation has its own workspace."""

    # ------------------------------------------------------------------
    # Compatibility shims (media workflow moved to the Voiceover to Motion panel)
    # ------------------------------------------------------------------
    def set_media_thumbnail(self, pixmap) -> None:
        del pixmap

    def media_state(self) -> dict:
        return {}

    # ------------------------------------------------------------------
    def refresh_detected_settings(self):
        """Parse prompt technical settings and emit when tokens or explicit locks change."""
        if self._prompt_detect_timer.isActive():
            self._prompt_detect_timer.stop()
        detection = parse_prompt_settings(self.prompt.toPlainText())
        sig = detection.signature()
        if not self._explicit_fields:
            self.set_detected_banner(format_detected_banner(detection))
        if sig != self._last_prompt_sig or self._explicit_fields:
            self._last_prompt_sig = sig
            self.prompt_settings_detected.emit(detection)
        return detection

    def set_detected_banner(self, text: str) -> None:
        clean = (text or "").strip()
        self.detected_settings_label.setText(clean)
        self.detected_settings_label.setVisible(bool(clean))

    def _emit_request(self) -> None:
        prompt = self.prompt.toPlainText().strip()
        self.generate_requested.emit(prompt, "", self.name.text().strip(),
                                     self.modify_check.isChecked(), "")

    def set_provider(self, provider, model):
        self.provider_label.setText(f"Provider: {provider} · {model}")

    def set_project(self, project, assets=None):
        active = bool(project)
        self.modify_check.setEnabled(active)
        if active:
            rules_enabled = bool(getattr(project, "motion_rules_enabled", True))
            editable = bool(getattr(project, "editable_scene_objects", False))
            self.mode_label.setText(
                f"Open project: {project.name} · edits are saved to a new sibling version · "
                f"Motion Graphics Rules {'ON' if rules_enabled else 'OFF'}"
                + (" · editable scene objects" if editable else "")
            )
        else:
            self.mode_label.setText("No project loaded · a new project will be generated")
        self._last_assets = list(assets or [])

    def set_assets_label(self, text: str) -> None:
        self.assets_hint.setText(text)

    def set_running(self, provider, model):
        self.generate_button.setEnabled(False)
        self.output.clear()
        self.output.appendPlainText(f"Provider: {provider} · model: {model}")
        self._started_at = time.perf_counter()
        self.progress.set_running(f"Connecting to provider · {provider} · {model}")

    def set_progress(self, message):
        self.progress.set_status(message)
        self.output.appendPlainText(message)

    def set_phase(self, phase, elapsed=0.0, chars=0):
        '''Request latency shown as it happens (text derived here, not in the worker).'''
        elapsed = float(elapsed or 0.0)
        if elapsed <= 0 and getattr(self, "_started_at", None) is not None:
            elapsed = time.perf_counter() - self._started_at
        if phase == "request":
            self.progress.set_status("Connecting to provider · request sent, waiting for model response…")
        elif phase == "thinking":
            self.progress.set_status(
                "Receiving AI response · model is still reasoning (no project text yet) — streaming stays open")
        elif phase == "first_token":
            self.progress.set_status(
                f"Receiving AI response · first token after {elapsed:.1f}s (same model, streaming live)")
        elif phase == "complete":
            self.progress.set_status(
                f"Receiving AI response · complete ({chars:,} characters in {elapsed:.1f}s) · building editable scene")

    def append_chunk(self, text):
        self.output.moveCursor(QTextCursor.End)
        self.output.insertPlainText(text)

    def set_error(self, message):
        self.generate_button.setEnabled(True)
        self.progress.set_error(message)
        self.output.appendPlainText("\nAPI error: " + message)

    def set_editable_objects(self, enabled=True):
        """Show the separate Editable Scene Objects state for this generation."""
        suffix = " · Editable Scene Objects ON"
        editable_tip = (
            "Editable Scene Objects is enabled in Settings: the AI returns a structured scene "
            "document and every element becomes an individually editable object."
        )
        current = self.mode_label.text()
        if enabled:
            if suffix not in current:
                self.mode_label.setText(current + suffix)
            self.mode_label.setToolTip(editable_tip)
            self.assets_hint.setToolTip(editable_tip)
        else:
            if suffix in current:
                self.mode_label.setText(current.replace(suffix, ""))
            self.mode_label.setToolTip("")
            self.assets_hint.setToolTip("")

    def set_rules_applied(self, lines):
        '''"Rules Applied" summary shown above the streamed output.'''
        self.rules_label.setVisible(True)
        if lines:
            self.rules_label.setText("Motion Graphics Rules: ON\n" + "\n".join("• " + str(line) for line in lines))
        else:
            self.rules_label.setText(
                "Motion Graphics Rules: OFF · Independent AI creative mode. "
                "Saved palettes, presets and creative rules are ignored for this generation."
            )

    def set_cancelled(self):
        self.generate_button.setEnabled(True)
        self.progress.set_finished("Generation cancelled")
        self.output.appendPlainText("\nGeneration cancelled.")

    def set_result(self, folder, warnings, summary, files):
        self.generate_button.setEnabled(True)
        self.progress.set_finished(f"Generated: {folder}")
        self.output.setPlainText(f"{summary}\n\nFiles:\n" + "\n".join(files) + ("\n\nValidation:\n" + "\n".join(warnings) if warnings else "\n\nStatic checks passed."))

    def disconnect_worker(self):
        self.generate_button.setEnabled(True)

    # ------------------------------------------------------------------
    # Auto Motion Graphics status
    # ------------------------------------------------------------------
    def set_auto_stage(self, stage: str, message: str, percent: int = 0):
        """Show a named workflow stage (analysis → planning → ready)."""
        labels = {
            "analyzing": "Analyzing media",
            "transcribing": "Transcribing narration",
            "planning": "Planning scenes",
            "generating": "Generating motion graphics",
            "captions": "Generating captions",
            "building": "Building project",
            "validating": "Validating scenes",
            "ready": "Ready for preview",
        }
        label = labels.get(stage, stage.title())
        self._auto_stage = stage
        self.progress.label.setText(f"{label} · {message}" if message else label)
        self.output.appendPlainText(f"[{label}] {message}")

    def set_auto_error(self, stage: str, message: str) -> None:
        """Report a failed stage; the run can be retried from the failed point."""
        self.generate_button.setEnabled(True)
        self.progress.set_error(f"{stage.title()} failed · {message}")
        self.output.appendPlainText(f"\n[{stage}] {message}\n"
                                    "Retry can reuse the completed stages (analysis, "
                                    "transcription, successful scenes).")

    def set_auto_result(self, summary: str, details: list, failures: list = None):
        """Result of an automatic generation (scene plan, captions, timing)."""
        self.generate_button.setEnabled(True)
        self.progress.set_finished("Ready for preview")
        lines = [summary, ""] + list(details)
        if failures:
            lines += ["", f"{len(failures)} scene batch(es) could not be generated automatically "
                          "and used a typography fallback scene. Retry them without regenerating "
                          "the other scenes."]
        self.output.setPlainText("\n".join(lines))
