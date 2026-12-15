"""Voiceover to Motion provider settings: four independent AI stages.

Every stage (speech-to-text, video/vision, scene planning, code generation) has
its own provider, model, base URL, provider-specific settings and enabled state.
API keys are written to Windows Credential Manager through the existing
:class:`core.ai.ai_manager.AIManager` / custom provider store - never into the
settings file, the project or the logs.

"Test Connection" performs one tiny request through the same provider layer the
pipeline uses, so a passing test means the stage can actually be called.
"""
from __future__ import annotations

from typing import Dict, Optional

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from core.ai.ai_manager import AIManager
from core.ai.custom_provider_manager import CustomProviderManager
from core.ai.local_whisper_provider import WhisperSettings
from core.ai.task_providers import (
    AUTO,
    STAGE_HELP,
    STAGE_IDS,
    STAGE_LABELS,
    StageProvider,
    TaskProviderError,
    TaskProviders,
    available_providers,
    default_options,
    is_local_provider,
    resolve_key,
)
from ui.settings_layout import make_scrollable
from ui.whisper_settings_widget import LocalWhisperWidget


class _TestWorker(QThread):
    """Runs one provider call off the GUI thread."""

    finished_ok = Signal(str)
    failed = Signal(str)

    def __init__(self, manager, config: Dict, api_key: str, parent=None):
        super().__init__(parent)
        self.manager = manager
        self.config = config
        self.api_key = api_key

    def run(self) -> None:
        try:
            # The same provider layer the pipeline uses: an explicit, cheap
            # connectivity check that needs no streamed generation.
            reply = self.manager.create_provider(
                self.config["provider"], self.config["model"], self.api_key or None,
                self.config.get("base_url", "")).test_connection()
            text = str(reply or "").strip()
            if not text:
                self.failed.emit("The provider returned an empty response. Check the Model ID and "
                                 "that the model accepts chat completions.")
                return
            self.finished_ok.emit(f"Connection OK · {self.config['provider']} · "
                                  f"{self.config['model']} replied ({len(text)} chars)")
        except Exception as exc:  # noqa: BLE001 - reported to the user
            self.failed.emit(str(exc))


class StageForm(QWidget):
    """One stage's provider form."""

    changed = Signal()

    def __init__(self, stage: str, manager, providers: TaskProviders, settings=None, parent=None):
        super().__init__(parent)
        self.stage = stage
        self.manager = manager
        self.providers = providers
        self.app_settings = settings
        self._test: Optional[_TestWorker] = None
        form = QFormLayout(self)
        help_label = QLabel(STAGE_HELP[stage])
        help_label.setObjectName("Muted")
        help_label.setWordWrap(True)
        form.addRow(help_label)

        self.enabled = QCheckBox("Enabled")
        self.enabled.setToolTip("Disable a stage to skip it (the pipeline reports what was skipped)")
        self.enabled.toggled.connect(self._on_enabled)
        form.addRow("", self.enabled)

        self.provider = QComboBox()
        self.provider.addItem("Use AI Settings default", AUTO)
        for label in available_providers(manager, stage=stage):
            if label != AUTO:
                self.provider.addItem(label, label)
        self.provider.currentIndexChanged.connect(self._on_provider)
        form.addRow("Provider", self.provider)

        self.provider_type = QLabel("Cloud API")
        self.provider_type.setObjectName("Muted")
        form.addRow("Provider type", self.provider_type)

        self.model = QLineEdit()
        self.model.setPlaceholderText("Model ID (never hard-coded - enter or discover one)")
        self.model.textChanged.connect(self._on_text)
        self._model_label = QLabel("Model ID")
        form.addRow(self._model_label, self.model)

        self.base_url = QLineEdit()
        self.base_url.setPlaceholderText("Base URL (optional; required for a custom endpoint)")
        self.base_url.textChanged.connect(self._on_text)
        self._base_url_label = QLabel("Base URL")
        form.addRow(self._base_url_label, self.base_url)

        self.api_key = QLineEdit()
        self.api_key.setEchoMode(QLineEdit.Password)
        self.api_key.setPlaceholderText("API key (stored in Windows Credential Manager)")
        self._api_key_label = QLabel("API key")
        form.addRow(self._api_key_label, self.api_key)

        self.status = QLabel("")
        self.status.setObjectName("Muted")
        self.status.setWordWrap(True)
        form.addRow(self.status)

        self.options_row = QHBoxLayout()
        self.temperature = QDoubleSpinBox()
        self.temperature.setRange(0.0, 2.0)
        self.temperature.setSingleStep(0.1)
        self.temperature.valueChanged.connect(self._on_text)
        self.max_tokens = QSpinBox()
        self.max_tokens.setRange(256, 1_000_000)
        self.max_tokens.setSingleStep(1024)
        self.max_tokens.valueChanged.connect(self._on_text)
        self._temp_label = QLabel("Temperature")
        self._tokens_label = QLabel("Max tokens")
        self.options_row.addWidget(self._temp_label)
        self.options_row.addWidget(self.temperature)
        self.options_row.addWidget(self._tokens_label)
        self.options_row.addWidget(self.max_tokens)
        self.extra = QLineEdit()
        self.extra.setPlaceholderText("Language hint / frames per scene / provider options")
        self.extra.textChanged.connect(self._on_text)
        self.options_row.addWidget(self.extra, 1)
        self._settings_label = QLabel("Settings")
        form.addRow(self._settings_label, self.options_row)

        buttons = QHBoxLayout()
        self.test_button = QPushButton("Test Connection")
        self.test_button.clicked.connect(self.test_connection)
        buttons.addWidget(self.test_button)
        buttons.addStretch(1)
        self._cloud_test_row = QWidget()
        self._cloud_test_row.setLayout(buttons)
        form.addRow("", self._cloud_test_row)

        self.whisper_widget: Optional[LocalWhisperWidget] = None
        if stage == "speech":
            whisper_cfg = WhisperSettings.from_dict(
                getattr(settings, "whisper", None) or {} if settings is not None else {}
            )
            ff = str(getattr(settings, "ffmpeg_path", "") or "") if settings is not None else ""
            self.whisper_widget = LocalWhisperWidget(whisper_cfg, ffmpeg=ff, parent=self)
            self.whisper_widget.changed.connect(self._on_text)
            form.addRow(self.whisper_widget)

        self._load()

    # ------------------------------------------------------------------
    def _config(self) -> StageProvider:
        options = default_options(self.stage)
        options["temperature"] = float(self.temperature.value())
        options["max_tokens"] = int(self.max_tokens.value())
        if self.extra.text().strip():
            options["extra"] = self.extra.text().strip()
        provider = str(self.provider.currentData() or AUTO)
        model = self.model.text().strip()
        base_url = self.base_url.text().strip()
        if is_local_provider(provider) and self.whisper_widget is not None:
            model = self.whisper_widget.collect_settings().model
            base_url = ""
        return StageProvider(
            provider=provider,
            model=model,
            base_url=base_url,
            enabled=self.enabled.isChecked(),
            options=options)

    def _load(self) -> None:
        config = self.providers.get(self.stage)
        self.enabled.setChecked(config.enabled)
        index = self.provider.findData(config.provider or AUTO)
        self.provider.setCurrentIndex(max(0, index))
        self.model.setText(config.model)
        self.base_url.setText(config.base_url)
        options = dict(default_options(self.stage))
        options.update(config.options or {})
        self.temperature.setValue(float(options.get("temperature") or 0.0))
        self.max_tokens.setValue(int(options.get("max_tokens") or 4096))
        self.extra.setText(str(options.get("extra") or options.get("language_hint") or ""))
        key = resolve_key(self.manager, config.provider)
        if key:
            self.api_key.setPlaceholderText("API key saved in Credential Manager")
        self._sync_local_mode()
        self.status.setText(f"Current: {config.display()}")

    def _sync_local_mode(self) -> None:
        provider = str(self.provider.currentData() or AUTO)
        local = is_local_provider(provider)
        self.provider_type.setText(
            "Local Model · Audio stays on this computer (no API key required)"
            if local else "Cloud API"
        )
        for widget in (self._model_label, self.model, self._base_url_label, self.base_url,
                       self._api_key_label, self.api_key, self._settings_label,
                       self._temp_label, self.temperature, self._tokens_label,
                       self.max_tokens, self.extra, self._cloud_test_row):
            widget.setVisible(not local)
        if self.whisper_widget is not None:
            self.whisper_widget.setVisible(local)

    def _on_enabled(self, enabled: bool) -> None:
        for widget in (self.provider, self.model, self.base_url, self.api_key,
                       self.temperature, self.max_tokens, self.extra, self.test_button):
            widget.setEnabled(enabled)
        if self.whisper_widget is not None:
            self.whisper_widget.setEnabled(enabled)
        self.changed.emit()

    def _on_provider(self, _index: int) -> None:
        provider = str(self.provider.currentData() or AUTO)
        self._sync_local_mode()
        if is_local_provider(provider):
            self.status.setText("Local Whisper selected · no API key required.")
        else:
            key = resolve_key(self.manager, provider)
            if key:
                self.status.setText(f"A key is saved for {provider}.")
            elif provider not in (AUTO,):
                self.status.setText(f"No key saved for {provider} yet.")
        self.changed.emit()

    def _on_text(self, *_args) -> None:
        self.changed.emit()

    # ------------------------------------------------------------------
    def collect(self) -> StageProvider:
        config = self._config()
        config.validate()
        return config

    def save_key(self) -> None:
        """Persist the typed key (Credential Manager only)."""
        provider = str(self.provider.currentData() or AUTO)
        if is_local_provider(provider):
            return
        key = self.api_key.text().strip()
        if not key:
            return
        if provider.startswith("Custom: "):
            config = self.manager.custom.get_by_label(provider)
            if config is not None:
                CustomProviderManager.save_api_key(config.uid, key)
        elif provider and provider != AUTO:
            AIManager.save_api_key(provider, key)
        self.api_key.clear()
        self.api_key.setPlaceholderText("API key saved in Credential Manager")

    def test_connection(self) -> None:
        provider = str(self.provider.currentData() or AUTO)
        if is_local_provider(provider) and self.whisper_widget is not None:
            self.whisper_widget.run_test_transcription()
            return
        self.save_key()
        try:
            self.providers.set(self.stage, self.collect())   # validates the form
        except TaskProviderError as exc:
            self.status.setText(str(exc))
            return
        resolved = self.providers.resolve(
            self.stage, lambda: (getattr(self.manager.settings, "ai_provider", "") or "",
                                 getattr(self.manager.settings, "ai_model", "") or "",
                                 getattr(self.manager.settings, "ai_base_url", "") or ""))
        key = resolve_key(self.manager, resolved["provider"])
        if not key:
            self.status.setText(f"Save an API key for {resolved['provider']} first.")
            return
        self.status.setText("Testing connection…")
        self.test_button.setEnabled(False)
        self._test = _TestWorker(self.manager, resolved, key, self)
        self._test.finished_ok.connect(self._on_test_ok)
        self._test.failed.connect(self._on_test_failed)
        self._test.finished.connect(lambda: self.test_button.setEnabled(True))
        self._test.start()

    def _on_test_ok(self, message: str) -> None:
        self.status.setText(message)

    def _on_test_failed(self, message: str) -> None:
        self.status.setText("Test failed: " + message)


class VoiceoverProviderDialog(QDialog):
    """Provider configuration for the four Voiceover to Motion stages."""

    def __init__(self, settings, manager, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Voiceover to Motion · Provider Settings")
        self.setMinimumWidth(720)
        self.settings = settings
        self.manager = manager
        self.providers = TaskProviders.from_dict(getattr(settings, "task_providers", None) or {})
        body = QWidget()
        layout = QVBoxLayout(body)
        intro = QLabel(
            "Each pipeline stage can use its own provider, model and endpoint. Local Whisper runs "
            "offline with no API key; cloud keys stay in Windows Credential Manager.")
        intro.setObjectName("Muted")
        intro.setWordWrap(True)
        layout.addWidget(intro)
        self.tabs = QTabWidget()
        self.forms: Dict[str, StageForm] = {}
        for stage in STAGE_IDS:
            form = StageForm(stage, manager, self.providers, settings=settings)
            form.changed.connect(self._mark_dirty)
            self.forms[stage] = form
            self.tabs.addTab(form, STAGE_LABELS[stage])
        layout.addWidget(self.tabs, 1)
        self.feedback = QLabel("")
        self.feedback.setObjectName("Muted")
        self.feedback.setWordWrap(True)
        layout.addWidget(self.feedback)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        footer = QWidget()
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(16, 6, 16, 12)
        footer_layout.addStretch(1)
        footer_layout.addWidget(buttons)
        make_scrollable(self, body, footer, minimum_width=720)
        self._dirty = False

    def _mark_dirty(self) -> None:
        self._dirty = True

    def accept(self) -> None:
        try:
            for stage, form in self.forms.items():
                self.providers.set(stage, form.collect())
                form.save_key()
        except TaskProviderError as exc:
            self.feedback.setText(f"Fix this first: {exc}")
            return
        speech_form = self.forms.get("speech")
        if speech_form is not None and speech_form.whisper_widget is not None:
            self.settings.whisper = speech_form.whisper_widget.collect_settings().to_dict()
        self.settings.task_providers = self.providers.to_dict()
        self.settings.save()
        self.feedback.setText("Saved.")
        super().accept()

    def stage_summary(self) -> Dict[str, str]:
        """Current "provider · model" of every stage (shown after saving)."""
        return {stage: self.providers.get(stage).display() for stage in STAGE_IDS}


__all__ = ["VoiceoverProviderDialog", "StageForm"]
