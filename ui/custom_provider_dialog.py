'''Add / edit one custom API provider.

The dialog is pure configuration plus two explicit actions (Discover Models and
Test Connection).  It never runs a network request on open, never displays a
stored key, and never writes the key anywhere except through
``CustomProviderManager.save_api_key`` (Windows Credential Manager).
'''
from __future__ import annotations

from typing import List, Optional

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from core.ai.custom_provider_config import (
    API_FORMATS,
    DEFAULT_CHAT_PATH,
    DEFAULT_MAX_TOKENS,
    DEFAULT_TEMPERATURE,
    DEFAULT_TIMEOUT,
    CustomProviderConfig,
    CustomProviderError,
)
from core.ai.custom_provider_manager import CustomProviderManager
from ui.settings_layout import make_scrollable


class _DiscoveryRequest(QThread):
    '''Runs a model discovery / connection test off the UI thread.'''

    finished_result = Signal(str, object, bool)

    def __init__(self, manager: CustomProviderManager, config: CustomProviderConfig,
                 api_key: str, action: str, parent=None):
        super().__init__(parent)
        self.manager, self.config, self.api_key, self.action = manager, config, api_key, action

    def run(self):
        try:
            client = self.manager.client(self.config, self.api_key)
            result = client.list_models() if self.action == "models" else client.test_connection()
            self.finished_result.emit(self.action, result, True)
        except Exception as exc:   # provider text already user-safe
            self.finished_result.emit(self.action, str(exc), False)


class CustomProviderDialog(QDialog):
    '''One provider's settings.  ``config`` None = Add, otherwise Edit.'''

    def __init__(self, manager: CustomProviderManager, config: Optional[CustomProviderConfig] = None,
                 parent=None):
        super().__init__(parent)
        self.manager = manager
        self.original = config
        self._requests: List[_DiscoveryRequest] = []
        self.result_config: Optional[CustomProviderConfig] = None
        self.result_api_key: Optional[str] = None   # None = leave the stored key untouched
        self.deleted = False
        self.setWindowTitle("motionaryAI · Custom API Provider")
        self.setMinimumWidth(620)
        self._build()
        self._load()
        if config is not None:
            self.delete_button.show()
        else:
            self.delete_button.hide()

    # ------------------------------------------------------------------
    def _build(self) -> None:
        content = QWidget()
        root = QVBoxLayout(content)
        root.setContentsMargins(20, 18, 20, 8)
        root.setSpacing(10)
        title = QLabel("Add Custom API Provider" if self.original is None else "Edit Custom API Provider")
        title.setObjectName("DialogTitle")
        root.addWidget(title)
        hint = QLabel("Any OpenAI-compatible endpoint works. The API key is stored in Windows "
                      "Credential Manager, never in settings files or logs.")
        hint.setObjectName("Muted")
        hint.setWordWrap(True)
        root.addWidget(hint)

        box = QGroupBox("Connection")
        form = QFormLayout(box)
        self.name = QLineEdit()
        self.name.setPlaceholderText("BluesMinds")
        self.name.setMaxLength(60)
        form.addRow("Provider Name *", self.name)

        self.base_url = QLineEdit()
        self.base_url.setPlaceholderText("https://api.bluesminds.com/v1")
        form.addRow("API Base URL *", self.base_url)

        self.endpoint = QLineEdit()
        self.endpoint.setPlaceholderText(DEFAULT_CHAT_PATH)
        self.endpoint.setToolTip("Optional. Appended to the base URL; leave empty for /chat/completions.")
        form.addRow("Custom Endpoint Path", self.endpoint)

        self.api_format = QComboBox()
        for key, label in API_FORMATS.items():
            self.api_format.addItem(label, key)
        form.addRow("API Format *", self.api_format)

        self.api_key = QLineEdit()
        self.api_key.setEchoMode(QLineEdit.Password)
        self.api_key.setPlaceholderText("API key (leave empty to keep the stored key)")
        self.show_key = QCheckBox("Show")
        key_row = QHBoxLayout()
        key_row.addWidget(self.api_key, 1)
        key_row.addWidget(self.show_key)
        form.addRow("API Key *", key_row)
        self.key_hint = QLabel("No key stored yet.")
        self.key_hint.setObjectName("Muted")
        self.key_hint.setWordWrap(True)
        form.addRow("", self.key_hint)
        self.clear_key = QCheckBox("Remove the stored API key for this provider")
        form.addRow("", self.clear_key)
        root.addWidget(box)

        model_box = QGroupBox("Model")
        model_form = QFormLayout(model_box)
        self.model = QComboBox()
        self.model.setEditable(True)
        self.model.setInsertPolicy(QComboBox.NoInsert)
        self.model.setToolTip("Pick a discovered model or type any model ID.")
        model_form.addRow("Model ID *", self.model)
        row = QHBoxLayout()
        self.models_button = QPushButton("Discover Models")
        self.models_button.clicked.connect(lambda: self._request("models"))
        self.test_button = QPushButton("Test Connection")
        self.test_button.clicked.connect(lambda: self._request("test"))
        row.addWidget(self.models_button)
        row.addWidget(self.test_button)
        row.addStretch(1)
        model_form.addRow(row)
        self.status = QLabel("Model discovery is optional — a manual Model ID always works.")
        self.status.setObjectName("Muted")
        self.status.setWordWrap(True)
        model_form.addRow("Status", self.status)
        root.addWidget(model_box)

        adv = QGroupBox("Advanced (optional)")
        adv_form = QFormLayout(adv)
        self.temperature = QDoubleSpinBox()
        self.temperature.setRange(0.0, 2.0)
        self.temperature.setSingleStep(0.1)
        self.temperature.setDecimals(2)
        self.temperature.setValue(DEFAULT_TEMPERATURE)
        adv_form.addRow("Temperature", self.temperature)
        self.max_tokens = QSpinBox()
        self.max_tokens.setRange(1, 1_000_000)
        self.max_tokens.setSingleStep(512)
        self.max_tokens.setValue(DEFAULT_MAX_TOKENS)
        adv_form.addRow("Maximum Output Tokens", self.max_tokens)
        self.timeout = QSpinBox()
        self.timeout.setRange(5, 1800)
        self.timeout.setSingleStep(5)
        self.timeout.setValue(DEFAULT_TIMEOUT)
        self.timeout.setSuffix(" s")
        adv_form.addRow("Request Timeout", self.timeout)
        root.addWidget(adv)

        # Footer: delete on the left, Save/Cancel on the right.
        footer = QWidget()
        footer_row = QHBoxLayout(footer)
        footer_row.setContentsMargins(20, 6, 20, 14)
        self.delete_button = QPushButton("Delete Provider")
        self.delete_button.clicked.connect(self._delete)
        footer_row.addWidget(self.delete_button)
        footer_row.addStretch(1)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self.buttons.button(QDialogButtonBox.Save).setObjectName("PrimaryButton")
        self.buttons.button(QDialogButtonBox.Save).setText("Save Provider")
        self.buttons.accepted.connect(self._save)
        self.buttons.rejected.connect(self.reject)
        footer_row.addWidget(self.buttons)

        make_scrollable(self, content, footer, minimum_width=620)
        self.show_key.toggled.connect(
            lambda visible: self.api_key.setEchoMode(QLineEdit.Normal if visible else QLineEdit.Password))

    # ------------------------------------------------------------------
    def _load(self) -> None:
        config = self.original
        if config is None:
            self.endpoint.setText(DEFAULT_CHAT_PATH)
            self._refresh_key_hint("")
            return
        self.name.setText(config.name)
        self.base_url.setText(config.base_url)
        self.endpoint.setText(config.endpoint)
        index = self.api_format.findData(config.api_format)
        self.api_format.setCurrentIndex(index if index >= 0 else 0)
        self.temperature.setValue(config.temperature)
        self.max_tokens.setValue(config.max_tokens)
        self.timeout.setValue(config.timeout)
        self.model.clear()
        for model_id in config.models:
            self.model.addItem(model_id, model_id)
        self.model.setEditText(config.model)
        self._refresh_key_hint(self.manager.masked_key(config.uid))

    def _refresh_key_hint(self, masked: str) -> None:
        if masked:
            self.key_hint.setText(f"A key is stored securely ({masked}). Leave the field empty to keep it.")
        else:
            self.key_hint.setText("No key stored yet — enter the provider's API key.")

    # ------------------------------------------------------------------
    def _collect(self, require_key: bool) -> Optional[CustomProviderConfig]:
        '''Build and validate a config from the fields (None = already reported).'''
        uid = self.original.uid if self.original is not None else ""
        config = CustomProviderConfig(
            name=self.name.text(),
            base_url=self.base_url.text(),
            model=self.model.currentData() or self.model.currentText(),
            api_format=self.api_format.currentData() or "openai",
            endpoint=self.endpoint.text(),
            temperature=self.temperature.value(),
            max_tokens=self.max_tokens.value(),
            timeout=self.timeout.value(),
            models=[self.model.itemData(i) for i in range(self.model.count())
                    if self.model.itemData(i)],
            uid=uid,
        )
        try:
            config.validate()
        except CustomProviderError as exc:
            QMessageBox.warning(self, "Invalid provider configuration", str(exc))
            return None
        if self.manager.name_taken(config.name, exclude_uid=config.uid):
            QMessageBox.warning(self, "Provider name already used",
                                f"A provider named '{config.name}' already exists. Choose another name.")
            return None
        stored = self.manager.get_api_key(config.uid) if config.uid else ""
        typed = self.api_key.text().strip()
        if require_key and not typed and not stored and not self.clear_key.isChecked():
            QMessageBox.warning(self, "API key required",
                                "Enter the provider's API key before testing or saving.")
            return None
        return config

    def _effective_key(self, config: CustomProviderConfig) -> str:
        if self.clear_key.isChecked():
            return ""
        return self.api_key.text().strip() or (self.manager.get_api_key(config.uid) if config.uid else "")

    # ------------------------------------------------------------------
    def _request(self, action: str) -> None:
        config = self._collect(require_key=True)
        if config is None:
            return
        key = self._effective_key(config)
        if not key:
            self.status.setText("Enter an API key first.")
            return
        self.models_button.setEnabled(False)
        self.test_button.setEnabled(False)
        self.status.setText("Testing connection…" if action == "test" else "Discovering models…")
        worker = _DiscoveryRequest(self.manager, config, key, action, self)
        worker.finished_result.connect(self._request_finished)
        worker.finished.connect(lambda w=worker: self._requests.remove(w) if w in self._requests else None)
        self._requests.append(worker)
        worker.start()

    def _request_finished(self, action: str, result, ok: bool) -> None:
        self.models_button.setEnabled(True)
        self.test_button.setEnabled(True)
        if not ok:
            self.status.setText(f"{'Test failed' if action == 'test' else 'Discovery failed'}: {result}")
            return
        if action == "test":
            self.status.setText(str(result))
            return
        previous = self.model.currentText().strip()
        self.model.clear()
        for info in result:
            self.model.addItem(info.id, info.id)
        index = self.model.findData(previous)
        if index >= 0:
            self.model.setCurrentIndex(index)
        else:
            self.model.setEditText(previous)
        self.status.setText(f"Discovered {len(result)} model(s). You can still type any Model ID.")

    # ------------------------------------------------------------------
    def _delete(self) -> None:
        if self.original is None:
            return
        confirm = QMessageBox.question(
            self, "Delete provider",
            f"Delete '{self.original.name}' and its stored API key?\n\nThis cannot be undone.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if confirm != QMessageBox.Yes:
            return
        self.manager.remove(self.original.uid)
        self.result_config = None
        self.deleted = True
        super().accept()

    def _save(self) -> None:
        config = self._collect(require_key=False)
        if config is None:
            return
        typed = self.api_key.text().strip()
        if typed:
            self.result_api_key = typed
        elif self.clear_key.isChecked():
            self.result_api_key = ""
        else:
            self.result_api_key = None   # keep whatever is stored
        self.result_config = config
        super().accept()
