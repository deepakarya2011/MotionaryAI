'''Secure provider credentials, provider/model selection, discovery and connection testing.'''
from __future__ import annotations
from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QInputDialog,
    QGroupBox, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
    QPushButton, QSizePolicy, QVBoxLayout, QWidget)
from typing import Optional
from config.settings import AppSettings
from core.ai.effort import EFFORT_PROFILES
from core.ai.custom_provider_config import CustomProviderError
from core.ai.local_whisper_provider import WhisperSettings
from core.ai.task_providers import (
    AUTO,
    SPEECH_PROVIDERS,
    StageProvider,
    TaskProviders,
    is_local_provider,
)
from core.ai_manager import AIManager, DEFAULT_MODELS, CUSTOM_BASE_URLS
from core.ai.base_provider import AIProviderError
from core.ai.saved_configurations import (
    SavedConfigurations,
    normalize_bool,
    normalize_endpoint,
    normalize_text,
)
from ui.settings_layout import FlowLayout, configure_combobox_popups, install_wheel_guard, make_scrollable
from ui.custom_provider_dialog import CustomProviderDialog
from ui.whisper_settings_widget import LocalWhisperWidget
from utils.logger import get_logger
log = get_logger("ai-settings")
_BUILTIN_HINT = "Configure the API key, base URL and model for this built-in provider. "
_CUSTOM_HINT = "Select, edit, test or delete user-defined providers in the Custom API Providers section below."
class _SettingsRequest(QThread):
    finished_result = Signal(str, object, bool)
    def __init__(self, manager, provider, model, key, action, free_only=False, parent=None, base_url=""):
        super().__init__(parent)
        self.manager, self.provider, self.model, self.key = manager, provider, model, key
        self.action, self.free_only = action, free_only
        self.base_url = base_url
    def run(self):
        try:
            api = self.manager.create_provider(self.provider, self.model, self.key, self.base_url)
            result = api.list_models(self.free_only) if self.action == "models" else api.test_connection()
            self.finished_result.emit(self.action, result, True)
        except Exception as exc:
            self.finished_result.emit(self.action, str(exc), False)
class _CustomRequest(QThread):
    '''Model discovery / connection test for one custom provider.'''

    finished_result = Signal(str, object, bool)

    def __init__(self, manager, config, action: str, parent=None):
        super().__init__(parent)
        self.manager, self.config, self.action = manager, config, action

    def run(self):
        try:
            client = self.manager.client(self.config)   # stored key only
            result = client.list_models() if self.action == "models" else client.test_connection()
            self.finished_result.emit(self.action, result, True)
        except Exception as exc:
            self.finished_result.emit(self.action, str(exc), False)


class AISettingsDialog(QDialog):
    def __init__(self, settings: AppSettings, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.manager = AIManager(settings)
        self.saved_configs = SavedConfigurations(settings)
        self._requests = []
        self._custom_requests = []
        self._editing_config_id: Optional[str] = None
        self._editing_config_name: str = ""
        self.setWindowTitle("motionaryAI · AI Settings")
        self.setMinimumWidth(820)
        self._build()
        self._load()
    def _build(self):
        content = QWidget()
        root = QVBoxLayout(content)
        root.setContentsMargins(20, 18, 20, 8)
        title = QLabel("AI Provider Settings")
        title.setObjectName("DialogTitle")
        root.addWidget(title)
        box = QGroupBox("Provider and credentials")
        form = QFormLayout(box)
        form.setFieldGrowthPolicy(QFormLayout.ExpandingFieldsGrow)
        self.provider = QComboBox()
        self.provider.setToolTip("Built-in providers are configured here; custom providers below.")
        self._internal_change = False
        form.addRow("Provider", self.provider)
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.Password)
        self.key.setPlaceholderText("API key (stored in Windows Credential Manager)")
        self.key.setMinimumWidth(140)
        self.key.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.show_key = QCheckBox("Show key")
        key_row = QHBoxLayout()
        key_row.addWidget(self.key, 1)
        key_row.addWidget(self.show_key)
        form.addRow("API key", key_row)
        self.save_key = QCheckBox("Save API key securely in Windows Credential Manager")
        self.save_key.setChecked(True)
        form.addRow(self.save_key)
        self.model = QComboBox()
        self.model.setEditable(True)
        self.model.setInsertPolicy(QComboBox.NoInsert)
        form.addRow("Model / custom model ID", self.model)
        self.base_url = QLineEdit()
        self.base_url.setPlaceholderText("https://api.bluesminds.com/v1")
        self.base_url.setToolTip("Endpoint used for this provider's API calls and model discovery.")
        form.addRow("Base URL", self.base_url)
        self.free_only = QCheckBox("Show free models only")
        self.free_only.setVisible(False)
        form.addRow(self.free_only)
        self.stream_check = QCheckBox("Stream responses (Server-Sent Events)")
        self.stream_check.setChecked(True)
        form.addRow("Response mode", self.stream_check)
        self.effort = QComboBox()
        self.effort.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.effort.setMinimumContentsLength(16)
        for key, cfg in EFFORT_PROFILES.items():
            short_desc = cfg.description.split("—", 1)[-1].strip().split(".")[0].strip()
            if len(short_desc) > 54:
                short_desc = short_desc[:51] + "…"
            self.effort.addItem(f"{cfg.label} — {short_desc}", key)
            self.effort.setItemData(self.effort.count() - 1, cfg.description, Qt.ToolTipRole)
        self.effort.setToolTip("How much planning and detail the AI spends. Applies to the next generation.")
        form.addRow("AI Effort", self.effort)
        self.status = QLabel("Credentials are never written to project or settings JSON files.")
        self.status.setObjectName("Muted")
        self.status.setWordWrap(True)
        self.status.setMinimumHeight(28)
        form.addRow("Connection / usage", self.status)
        self.editing_banner = QLabel("")
        self.editing_banner.setObjectName("ChipWarn")
        self.editing_banner.setWordWrap(True)
        self.editing_banner.setVisible(False)
        form.addRow(self.editing_banner)

        row = FlowLayout(hspacing=8, vspacing=6)
        self.test_button = QPushButton("Test Connection")
        self.test_button.clicked.connect(lambda _checked=False: self._request("test"))
        self.models_button = QPushButton("Refresh Models")
        self.models_button.clicked.connect(lambda _checked=False: self._request("models"))
        self.save_config_button = QPushButton("Save Configuration")
        self.save_config_button.setObjectName("PrimaryButton")
        self.save_config_button.setToolTip("Validate and save the current provider/model/endpoint settings as a saved configuration")
        self.save_config_button.clicked.connect(lambda _checked=False: self._on_save_configuration_clicked())
        self.update_config_button = QPushButton("Update Existing")
        self.update_config_button.setObjectName("PrimaryButton")
        self.update_config_button.setVisible(False)
        self.update_config_button.clicked.connect(lambda _checked=False: self._on_update_existing_clicked())
        self.save_as_new_button = QPushButton("Save as New")
        self.save_as_new_button.setVisible(False)
        self.save_as_new_button.clicked.connect(lambda _checked=False: self._on_save_as_new_clicked())
        self.cancel_edit_button = QPushButton("Cancel Edit")
        self.cancel_edit_button.setVisible(False)
        self.cancel_edit_button.clicked.connect(lambda _checked=False: self._cancel_editing_configuration())
        for btn in (
            self.test_button,
            self.models_button,
            self.save_config_button,
            self.update_config_button,
            self.save_as_new_button,
            self.cancel_edit_button,
        ):
            row.addWidget(btn)
        form.addRow(row)
        self.section_hint = QLabel(_BUILTIN_HINT)
        self.section_hint.setObjectName("Muted")
        self.section_hint.setWordWrap(True)
        form.addRow(self.section_hint)
        root.addWidget(box)
        root.addWidget(self._build_saved_configurations())
        root.addWidget(self._build_speech_section())
        root.addWidget(self._build_custom_section())
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Save).setObjectName("PrimaryButton")
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        footer = QWidget()
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(20, 6, 20, 14)
        footer_layout.addStretch(1)
        footer_layout.addWidget(buttons)
        make_scrollable(self, content, footer, minimum_width=820)
        configure_combobox_popups(self)
        install_wheel_guard(self)
        self.provider.currentTextChanged.connect(self._provider_changed)
        self.show_key.toggled.connect(lambda visible: self.key.setEchoMode(QLineEdit.Normal if visible else QLineEdit.Password))
        self.free_only.toggled.connect(lambda: self._request("models") if self._supports_free_models() else None)

    def _build_saved_configurations(self):
        box = QGroupBox("Saved Configurations")
        layout = QVBoxLayout(box)
        info = QLabel(
            "Saved presets are independent records stored with secure credential references. "
            "Editing fields above never alters saved configurations until you save."
        )
        info.setObjectName("Muted")
        info.setWordWrap(True)
        layout.addWidget(info)
        self.saved_config_list = QListWidget()
        self.saved_config_list.setMinimumHeight(130)
        self.saved_config_list.setWordWrap(True)
        self.saved_config_list.itemDoubleClicked.connect(lambda _item: self._config_action("edit"))
        layout.addWidget(self.saved_config_list)
        actions = FlowLayout(hspacing=6, vspacing=6)
        self.saved_action_buttons = {}
        for key_id, label, callback in (
            ("save", "+ Save Configuration", lambda _checked=False: self._on_save_configuration_clicked()),
            ("activate", "Activate", lambda _checked=False: self._config_action("activate")),
            ("default", "Set Default", lambda _checked=False: self._config_action("default")),
            ("edit", "Edit", lambda _checked=False: self._config_action("edit")),
            ("duplicate", "Duplicate", lambda _checked=False: self._config_action("duplicate")),
            ("delete", "Delete", lambda _checked=False: self._config_action("delete")),
        ):
            button = QPushButton(label)
            button.clicked.connect(callback)
            actions.addWidget(button)
            self.saved_action_buttons[key_id] = button
        layout.addLayout(actions)
        self._refresh_saved_configs()
        return box

    def _set_editing_mode(self, uid: Optional[str], name: str = "") -> None:
        self._editing_config_id = uid
        self._editing_config_name = name
        editing = bool(uid)
        self.editing_banner.setVisible(editing)
        if editing:
            self.editing_banner.setText(
                f"Editing copy of '{name}' — changes remain temporary until you click Update Existing or Save as New."
            )
        self.save_config_button.setVisible(not editing)
        self.update_config_button.setVisible(editing)
        self.save_as_new_button.setVisible(editing)
        self.cancel_edit_button.setVisible(editing)

    def _refresh_saved_configs(self, select: str = "") -> None:
        current_id = select or (
            self.saved_config_list.currentItem().data(Qt.UserRole)
            if self.saved_config_list.currentItem() is not None
            else ""
        )
        self.saved_config_list.clear()
        for item in self.saved_configs.all():
            marks = []
            if item["id"] == getattr(self.settings, "ai_default_configuration_id", ""):
                marks.append("DEFAULT")
            if item["id"] == getattr(self.settings, "ai_active_configuration_id", ""):
                marks.append("ACTIVE")
            badge_str = f"  [{', '.join(marks)}]" if marks else ""
            has_key = self.saved_configs.has_stored_key(item)
            key_status = "Saved · Key stored" if has_key else (
                "Saved · Local / no key" if (not item.get("credential_ref")) else "Saved · Key missing"
            )
            endpoint_part = f" · Endpoint: {item['base_url']}" if item.get("base_url") else ""
            stream_part = "Streaming: On" if item.get("streaming", True) else "Streaming: Off"
            label = (
                f"{item['name']}{badge_str}\n"
                f"   Provider: {item['provider']}  ·  Model: {item['model']}{endpoint_part}  ·  "
                f"{stream_part}  ·  {key_status}"
            )
            row = QListWidgetItem(label)
            row.setData(Qt.UserRole, item["id"])
            row.setToolTip(label)
            self.saved_config_list.addItem(row)
            if current_id == item["id"]:
                self.saved_config_list.setCurrentItem(row)
        if self.saved_config_list.currentItem() is None and self.saved_config_list.count() > 0:
            self.saved_config_list.setCurrentRow(0)

    def _resolved_editor_model(self) -> str:
        custom_cfg = self.manager.custom.get_by_label(self.provider.currentText())
        if custom_cfg is not None:
            text = normalize_text(self.custom_model.currentData() or self.custom_model.currentText(), default="", field_name="model")
            return text or normalize_text(custom_cfg.model, default="", field_name="model")
        data_val = self.model.currentData()
        if data_val is not None and not isinstance(data_val, bool):
            cand = normalize_text(data_val, default="", field_name="model")
            if cand:
                return cand
        model = normalize_text(self.model.currentText(), default="", field_name="model")
        if " (" in model and model.endswith(")"):
            model = model.rsplit(" (", 1)[1][:-1].strip()
        if model.startswith("—"):
            return ""
        return model

    def _collect_editor_state(self) -> dict:
        """Read current temporary upper-form editor values safely without mutating stored data."""
        provider = normalize_text(self.provider.currentText(), field_name="provider", required=True)
        custom_cfg = self.manager.custom.get_by_label(provider)
        if custom_cfg is not None:
            model = self._resolved_editor_model()
            base_url = normalize_endpoint(getattr(custom_cfg, "base_url", "") or self.base_url.text())
            key = self.manager.custom.get_api_key(custom_cfg.uid) or ""
            streaming = normalize_bool(self.custom_test_check.isChecked(), default=True, field_name="streaming")
            require_key = False
            require_endpoint = True
        else:
            model = self._resolved_editor_model()
            base_raw = self.base_url.text() if (provider in CUSTOM_BASE_URLS or self.base_url.isVisible()) else ""
            base_url = normalize_endpoint(base_raw, required=(provider in CUSTOM_BASE_URLS))
            key = normalize_text(self.key.text(), default="", field_name="api_key")
            streaming = normalize_bool(self.stream_check.isChecked(), default=True, field_name="streaming")
            require_key = provider in {"Gemini", "OpenRouter", "BluesMinds"}
            require_endpoint = provider in CUSTOM_BASE_URLS
        if not model:
            raise ValueError("Select or enter a valid model ID first.")
        if require_endpoint and not base_url:
            raise ValueError("Enter a valid http:// or https:// endpoint / Base URL first.")
        return {
            "provider": provider,
            "model": model,
            "base_url": base_url,
            "api_key": key,
            "streaming": streaming,
            "require_key": require_key,
        }

    def _on_save_configuration_clicked(self) -> None:
        self._save_configuration(name=None, uid=self._editing_config_id)

    def _on_update_existing_clicked(self) -> None:
        if not self._editing_config_id:
            self._on_save_configuration_clicked()
            return
        self._save_configuration(name=self._editing_config_name or None, uid=self._editing_config_id, prompt_if_missing=False)

    def _on_save_as_new_clicked(self) -> None:
        suggested = (self._editing_config_name + " Copy") if self._editing_config_name else None
        self._save_configuration(name=None, uid=None, suggested_name=suggested)

    def _cancel_editing_configuration(self) -> None:
        self._set_editing_mode(None, "")
        self._sync_editor_from_settings()
        self.status.setText("Cancelled editing; saved configuration remains unchanged.")

    def _save_configuration(self, name=None, uid=None, *, suggested_name: Optional[str] = None,
                            prompt_if_missing: bool = True):
        # Guard against Qt clicked(bool) forwarding a boolean into `name`.
        if isinstance(name, bool):
            name = None
        if isinstance(uid, bool):
            uid = None
        try:
            snap = self._collect_editor_state()
        except ValueError as exc:
            QMessageBox.warning(self, "Save Configuration", str(exc))
            return None

        if name is None and prompt_if_missing:
            default_label = suggested_name or f"{snap['provider']} - {snap['model']}"
            entered, ok = QInputDialog.getText(self, "Save Configuration", "Configuration name:", text=default_label)
            if not ok:
                return None
            name = entered
        try:
            clean_name = normalize_text(name, field_name="name", required=True)
        except ValueError as exc:
            QMessageBox.warning(self, "Save Configuration", str(exc))
            return None

        existing = next(
            (x for x in self.saved_configs.all() if x["name"].casefold() == clean_name.casefold() and x["id"] != uid),
            None,
        )
        if existing:
            box = QMessageBox(self)
            box.setWindowTitle("Configuration already exists")
            box.setText(f"A configuration named '{clean_name}' already exists.")
            update = box.addButton("Update Existing", QMessageBox.AcceptRole)
            save_new = box.addButton("Save as New", QMessageBox.ActionRole)
            box.addButton("Cancel", QMessageBox.RejectRole)
            box.exec()
            if box.clickedButton() == update:
                uid = existing["id"]
            elif box.clickedButton() == save_new:
                entered, ok = QInputDialog.getText(
                    self, "Save as New", "Configuration name:", text=f"{clean_name} Copy"
                )
                if not ok:
                    return None
                try:
                    clean_name = normalize_text(entered, field_name="name", required=True)
                except ValueError as exc:
                    QMessageBox.warning(self, "Save Configuration", str(exc))
                    return None
                uid = None
            else:
                return None

        existing_record = self.saved_configs.get(uid) if uid else None
        has_existing_ref = bool(existing_record and existing_record.get("credential_ref"))
        if snap["require_key"] and not snap["api_key"] and not has_existing_ref:
            QMessageBox.warning(self, "Save Configuration", "Enter an API key before saving this configuration.")
            return None

        try:
            item = self.saved_configs.save(
                name=clean_name,
                provider=snap["provider"],
                model=snap["model"],
                model_name=snap["model"],
                base_url=snap["base_url"],
                api_key=snap["api_key"] or None,
                options={"stream": snap["streaming"]},
                uid=uid,
                streaming=snap["streaming"],
                require_credential=snap["require_key"],
            )
        except (ValueError, RuntimeError) as exc:
            QMessageBox.warning(self, "Save Configuration", str(exc))
            return None

        if self._editing_config_id == item["id"]:
            self._set_editing_mode(None, "")
        self._refresh_saved_configs(item["id"])
        self.status.setText(f"Configuration '{item['name']}' saved cleanly.")
        return item

    def _load_record_into_editor(self, item: dict, *, keep_key: str = "") -> None:
        """Populate the upper editor from a copied record without mutating saved records."""
        self._select_provider(item["provider"])
        model_id = item.get("model") or item.get("model_id") or ""
        custom_cfg = self.manager.custom.get_by_label(item["provider"])
        if custom_cfg is not None:
            self.custom_model.setEditText(model_id)
            self.custom_test_check.setChecked(bool(item.get("streaming", True)))
        else:
            self.model.setCurrentText(model_id)
            self.stream_check.setChecked(bool(item.get("streaming", True)))
        self.base_url.setText(item.get("base_url", ""))
        if keep_key:
            self.key.setText(keep_key)
        elif item.get("credential_ref"):
            try:
                import keyring

                secret = keyring.get_password("MotionForgeStudio", item.get("credential_ref", "")) or ""
                if custom_cfg is None:
                    self.key.setText(secret)
            except Exception:
                pass
        elif custom_cfg is None:
            self.key.clear()

    def _sync_editor_from_settings(self) -> None:
        self.stream_check.setChecked(bool(getattr(self.settings, "ai_streaming", True)))
        effort_index = self.effort.findData(str(getattr(self.settings, "ai_effort", "Medium") or "Medium"))
        self.effort.setCurrentIndex(effort_index if effort_index >= 0 else 1)
        provider = self.settings.ai_provider if (
            self.settings.ai_provider in AIManager.providers
            or self.manager.custom.get_by_label(self.settings.ai_provider) is not None
        ) else "Gemini"
        self._select_provider(provider)
        if not self.settings.ai_model and provider in DEFAULT_MODELS:
            self.model.setCurrentText(DEFAULT_MODELS[provider])

    def _config_action(self, action):
        row = self.saved_config_list.currentItem()
        if not row:
            return
        uid = row.data(Qt.UserRole)
        item = self.saved_configs.get(uid)
        if not item:
            return
        if action == "activate":
            try:
                key = self.saved_configs.activate(uid, default=False)
            except (ValueError, RuntimeError) as exc:
                QMessageBox.warning(self, "Activate Configuration", str(exc))
                return
            self._set_editing_mode(None, "")
            self._load_record_into_editor(item, keep_key=key)
            self._refresh_saved_configs(uid)
            self.status.setText(f"'{item['name']}' is now the active configuration.")
        elif action == "default":
            try:
                self.saved_configs.set_default(uid)
            except (ValueError, RuntimeError) as exc:
                QMessageBox.warning(self, "Set Default", str(exc))
                return
            self._refresh_saved_configs(uid)
            self.status.setText(f"'{item['name']}' set as the default startup configuration.")
        elif action == "edit":
            self._set_editing_mode(uid, item["name"])
            self._load_record_into_editor(item)
            self.status.setText(
                f"Editing a copy of '{item['name']}' — click Update Existing, Save as New, or Cancel Edit."
            )
        elif action == "duplicate":
            name, ok = QInputDialog.getText(
                self, "Duplicate Configuration", "New configuration name:", text=f"{item['name']} Copy"
            )
            if ok:
                try:
                    saved = self.saved_configs.duplicate(uid, name)
                except (ValueError, RuntimeError) as exc:
                    QMessageBox.warning(self, "Duplicate Configuration", str(exc))
                    return
                self._refresh_saved_configs(saved["id"])
                self.status.setText(f"Duplicated configuration as '{saved['name']}'.")
        elif action == "delete":
            is_default = (uid == getattr(self.settings, "ai_default_configuration_id", ""))
            is_active = (uid == getattr(self.settings, "ai_active_configuration_id", ""))
            if is_default or is_active:
                confirm = QMessageBox.question(
                    self,
                    "Delete Configuration",
                    f"Delete '{item['name']}'? "
                    "It is currently selected as active/default; other configurations will remain intact.",
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No,
                )
                if confirm != QMessageBox.Yes:
                    return
            self.saved_configs.delete(uid)
            if self._editing_config_id == uid:
                self._set_editing_mode(None, "")
            self._refresh_saved_configs()
            self.status.setText(f"Deleted configuration '{item['name']}'.")

    def _load(self):
        self.saved_configs.migrate_legacy_records()
        self._set_editing_mode(None, "")
        self._rebuild_provider_options()
        self._sync_editor_from_settings()
        self._refresh_custom_list(
            select_uid=(self.manager.custom.default_uid if self.manager.custom.default_config() else ""))
        self._refresh_saved_configs(getattr(self.settings, "ai_active_configuration_id", ""))
        self._load_speech_section()

    def _build_speech_section(self) -> QGroupBox:
        """Local Speech-to-Text category (OpenAI Whisper — Local vs Cloud STT)."""
        box = QGroupBox("Local Speech-to-Text")
        layout = QVBoxLayout(box)
        layout.setSpacing(8)
        form = QFormLayout()
        self.speech_provider = QComboBox()
        self.speech_provider.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.speech_provider.setMinimumContentsLength(16)
        for label in SPEECH_PROVIDERS:
            if is_local_provider(label):
                self.speech_provider.addItem("OpenAI Whisper — Local (Audio stays on this computer)", label)
            else:
                self.speech_provider.addItem(f"Cloud Speech-to-Text — {label}", label)
        self.speech_provider.addItem("Cloud STT — Use AI Settings default", AUTO)
        self.speech_provider.currentIndexChanged.connect(self._on_speech_provider_changed)
        form.addRow("Speech provider", self.speech_provider)
        self.speech_type_label = QLabel("Local Model (no API key required)")
        self.speech_type_label.setObjectName("Muted")
        form.addRow("Provider type", self.speech_type_label)
        layout.addLayout(form)

        self.speech_cloud_note = QLabel(
            "Cloud Speech-to-Text uploads audio to the selected cloud provider configured above "
            "or in Voiceover to Motion → Provider Settings."
        )
        self.speech_cloud_note.setObjectName("Muted")
        self.speech_cloud_note.setWordWrap(True)
        layout.addWidget(self.speech_cloud_note)

        self.whisper_widget = LocalWhisperWidget(
            WhisperSettings.from_dict(getattr(self.settings, "whisper", None) or {}),
            ffmpeg=getattr(self.settings, "ffmpeg_path", ""),
            parent=self,
        )
        layout.addWidget(self.whisper_widget)
        return box

    def _load_speech_section(self) -> None:
        providers = TaskProviders.from_dict(getattr(self.settings, "task_providers", None) or {})
        speech_cfg = providers.get("speech")
        selected = speech_cfg.provider if speech_cfg.enabled else AUTO
        idx = self.speech_provider.findData(selected)
        if idx < 0 and is_local_provider(selected):
            idx = 0
        self.speech_provider.blockSignals(True)
        self.speech_provider.setCurrentIndex(max(0, idx))
        self.speech_provider.blockSignals(False)
        self.whisper_widget.load_settings(
            WhisperSettings.from_dict(getattr(self.settings, "whisper", None) or {}))
        self._on_speech_provider_changed()

    def _on_speech_provider_changed(self, *_args) -> None:
        selected = str(self.speech_provider.currentData() or AUTO)
        local = is_local_provider(selected)
        self.speech_type_label.setText(
            "Local Model — Audio stays on this computer (no API key required)"
            if local else f"Cloud API ({selected if selected != AUTO else 'AI Settings default'})"
        )
        self.whisper_widget.setVisible(local)
        self.speech_cloud_note.setVisible(not local)

    def _save_speech_section(self) -> None:
        self.settings.whisper = self.whisper_widget.collect_settings().to_dict()
        providers = TaskProviders.from_dict(getattr(self.settings, "task_providers", None) or {})
        current = providers.get("speech")
        selected = str(self.speech_provider.currentData() or AUTO)
        if is_local_provider(selected):
            providers.set("speech", StageProvider(
                provider=selected,
                model=self.settings.whisper.get("model", "small"),
                base_url="",
                enabled=True,
                options=dict(current.options),
            ))
        elif selected != current.provider:
            providers.set("speech", StageProvider(
                provider=selected,
                model=current.model,
                base_url=current.base_url,
                enabled=True,
                options=dict(current.options),
            ))
        self.settings.task_providers = providers.to_dict()

    def _rebuild_provider_options(self) -> None:
        current = self.provider.currentText()
        self._internal_change = True
        self.provider.blockSignals(True)
        self.provider.clear()
        self.provider.addItems(list(AIManager.providers))
        labels = self.manager.custom_labels()
        if labels:
            self.provider.insertSeparator(self.provider.count())
            self.provider.addItems(labels)
        self.provider.blockSignals(False)
        self._internal_change = False
        if current and self.provider.findText(current) >= 0:
            self._select_provider(current)

    def _select_provider(self, label: str) -> None:
        """Select a provider in the dropdown and show its matching fields."""
        index = self.provider.findText(label)
        if index < 0:
            return
        self.provider.setCurrentIndex(index)
        self._provider_changed(self.provider.currentText())
    def _build_custom_section(self) -> QGroupBox:
        '''Custom API Providers: list, add/edit/delete, test, default, model.'''
        box = QGroupBox("Custom API Providers")
        layout = QVBoxLayout(box)
        layout.setSpacing(8)
        intro = QLabel("Add any API by URL, key and model. Changes are stored in settings; the API keys "
                       "are stored in Windows Credential Manager only.")
        intro.setObjectName("Muted")
        intro.setWordWrap(True)
        layout.addWidget(intro)
        self.custom_list = QListWidget()
        self.custom_list.setMinimumHeight(110)
        self.custom_list.setToolTip("Double-click to edit a provider.")
        self.custom_list.itemDoubleClicked.connect(lambda _item: self._edit_custom_provider())
        layout.addWidget(self.custom_list)
        self.custom_detail = QLabel("No custom providers yet.")
        self.custom_detail.setObjectName("Muted")
        self.custom_detail.setWordWrap(True)
        layout.addWidget(self.custom_detail)
        row1 = QHBoxLayout()
        self.add_provider_button = QPushButton("Add Provider")
        self.add_provider_button.clicked.connect(self._add_custom_provider)
        self.edit_provider_button = QPushButton("Edit Provider")
        self.edit_provider_button.clicked.connect(self._edit_custom_provider)
        self.delete_provider_button = QPushButton("Delete Provider")
        self.delete_provider_button.clicked.connect(self._delete_custom_provider)
        for button in (self.add_provider_button, self.edit_provider_button, self.delete_provider_button):
            row1.addWidget(button)
        row1.addStretch(1)
        layout.addLayout(row1)
        row2 = QHBoxLayout()
        self.test_provider_button = QPushButton("Test Connection")
        self.test_provider_button.clicked.connect(lambda: self._test_custom_provider())
        self.default_provider_button = QPushButton("Set as Default")
        self.default_provider_button.clicked.connect(self._set_default_custom_provider)
        row2.addWidget(self.test_provider_button)
        row2.addWidget(self.default_provider_button)
        row2.addStretch(1)
        layout.addLayout(row2)
        model_row = QHBoxLayout()
        model_row.addWidget(QLabel("Selected model:"))
        self.custom_model = QComboBox()
        self.custom_model.setEditable(True)
        self.custom_model.setInsertPolicy(QComboBox.NoInsert)
        self.custom_model.setToolTip("Models from discovery, or type any model ID.")
        self.custom_model.currentTextChanged.connect(self._on_custom_model_changed)
        model_row.addWidget(self.custom_model, 1)
        self.custom_refresh_button = QPushButton("Refresh Models")
        self.custom_refresh_button.clicked.connect(lambda: self._test_custom_provider(action="models"))
        model_row.addWidget(self.custom_refresh_button)
        layout.addLayout(model_row)
        self.custom_status = QLabel("")
        self.custom_status.setObjectName("Muted")
        self.custom_status.setWordWrap(True)
        layout.addWidget(self.custom_status)
        self.custom_test_check = QCheckBox("Stream responses (Server-Sent Events)")
        self.custom_test_check.setChecked(True)
        layout.addWidget(self.custom_test_check)
        return box

    # ------------------------------------------------------------------ custom
    def _supports_free_models(self) -> bool:
        provider = self.provider.currentText()
        if provider == "OpenRouter":
            # OpenRouter's catalogue always carries pricing (original behaviour).
            return True
        provider_class = AIManager.providers.get(provider)
        return bool(getattr(provider_class, "supports_free_models", False))

    def _selected_custom(self) -> Optional[object]:
        item = self.custom_list.currentItem()
        if item is None:
            return None
        return self.manager.custom.get(item.data(Qt.UserRole))

    def _refresh_custom_list(self, select_uid: str = "") -> None:
        self.custom_list.clear()
        for config in self.manager.custom.all():
            item = QListWidgetItem(config.name)
            item.setData(Qt.UserRole, config.uid)
            flags = []
            if config.uid == self.manager.custom.default_uid:
                flags.append("default")
            if self.manager.custom.has_api_key(config.uid):
                flags.append("key stored: " + self.manager.custom.masked_key(config.uid))
            else:
                flags.append("no API key")
            item.setText(f"{config.name} — {config.model}  ·  {' · '.join(flags)}")
            item.setToolTip(f"{config.chat_url}\n{config.api_format} · timeout {config.timeout}s")
            self.custom_list.addItem(item)
            if select_uid and config.uid == select_uid:
                self.custom_list.setCurrentItem(item)
        if self.custom_list.currentItem() is None and self.custom_list.count():
            self.custom_list.setCurrentRow(0)
        self._update_custom_controls()

    def _update_custom_controls(self) -> None:
        config = self._selected_custom()
        has_any = self.custom_list.count() > 0
        for button in (self.edit_provider_button, self.delete_provider_button,
                       self.test_provider_button, self.default_provider_button):
            button.setEnabled(config is not None)
        self.custom_model.setEnabled(config is not None)
        self.custom_refresh_button.setEnabled(config is not None)
        if config is None:
            self.custom_detail.setText("No custom providers yet. Use Add Provider to create one."
                                       if not has_any else "Select a provider to edit it.")
            self.custom_model.clear()
            return
        source = "default" if config.uid == self.manager.custom.default_uid else "not default"
        self.custom_detail.setText(
            f"{config.name} · {config.chat_url}\n{config.api_format} · {source} · "
            f"temperature {config.temperature:g} · {config.max_tokens} tokens · {config.timeout}s timeout")
        self.default_provider_button.setText(
            "Default provider" if config.uid == self.manager.custom.default_uid else "Set as Default")
        self.default_provider_button.setEnabled(config.uid != self.manager.custom.default_uid)
        self.custom_model.blockSignals(True)
        self.custom_model.clear()
        for model_id in config.models:
            self.custom_model.addItem(model_id, model_id)
        self.custom_model.setEditText(config.model)
        self.custom_model.blockSignals(False)

    def _add_custom_provider(self) -> None:
        dialog = CustomProviderDialog(self.manager.custom, None, self)
        if dialog.exec() != CustomProviderDialog.Accepted or dialog.result_config is None:
            return
        config = dialog.result_config
        try:
            saved = self.manager.custom.upsert(config)
            if dialog.result_api_key is not None:
                self.manager.custom.save_api_key(saved.uid, dialog.result_api_key)
        except (AIProviderError, CustomProviderError) as exc:
            QMessageBox.critical(self, "Could not save provider", str(exc))
            return
        self._refresh_all_providers(select_uid=saved.uid)

    def _edit_custom_provider(self) -> None:
        current = self._selected_custom()
        if current is None:
            return
        dialog = CustomProviderDialog(self.manager.custom, current, self)
        if dialog.exec() != CustomProviderDialog.Accepted:
            return
        if dialog.deleted:
            self._refresh_all_providers()
            return
        config = dialog.result_config
        if config is None:
            return
        try:
            config.uid = current.uid
            config.order = current.order
            saved = self.manager.custom.upsert(config)
            if dialog.result_api_key is not None:
                self.manager.custom.save_api_key(saved.uid, dialog.result_api_key)
        except (AIProviderError, CustomProviderError) as exc:
            QMessageBox.critical(self, "Could not save provider", str(exc))
            return
        self._refresh_all_providers(select_uid=saved.uid)

    def _delete_custom_provider(self) -> None:
        current = self._selected_custom()
        if current is None:
            return
        confirm = QMessageBox.question(
            self, "Delete provider",
            f"Delete '{current.name}' and its stored API key?\n\nThis cannot be undone.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if confirm != QMessageBox.Yes:
            return
        self.manager.custom.remove(current.uid)
        self._refresh_all_providers()

    def _set_default_custom_provider(self) -> None:
        current = self._selected_custom()
        if current is None:
            return
        try:
            self.manager.custom.set_default(current.uid)
        except AIProviderError as exc:
            QMessageBox.warning(self, "Default provider", str(exc))
            return
        self.settings.use_custom_provider = True
        self._refresh_all_providers(select_uid=current.uid)
        self._select_provider(current.display_name())
        self.custom_status.setText(f"'{current.name}' is now the default provider.")

    def _test_custom_provider(self, action: str = "test") -> None:
        current = self._selected_custom()
        if current is None:
            return
        if not self.manager.custom.has_api_key(current.uid):
            self.custom_status.setText("Save the provider's API key first (Edit Provider).")
            return
        self.custom_status.setText("Testing connection…" if action == "test" else "Discovering models…")
        self.test_provider_button.setEnabled(False)
        self.custom_refresh_button.setEnabled(False)
        worker = _CustomRequest(self.manager.custom, current, action, self)
        worker.finished_result.connect(self._custom_request_finished)
        worker.finished.connect(lambda w=worker: self._custom_requests.remove(w) if w in self._custom_requests else None)
        self._custom_requests.append(worker)
        worker.start()

    def _custom_request_finished(self, action: str, result, ok: bool) -> None:
        self._update_custom_controls()
        current = self._selected_custom()
        if not ok:
            self.custom_status.setText(f"{'Test failed' if action == 'test' else 'Discovery failed'}: {result}")
            return
        if action == "test":
            self.custom_status.setText(str(result))
            return
        if current is None:
            return
        ids = [info.id for info in result]
        self.manager.custom.store_models(current.uid, ids)
        self._update_custom_controls()
        self.custom_status.setText(
            f"Discovered {len(ids)} model(s). You can still type any Model ID.")

    def _on_custom_model_changed(self, text: str) -> None:
        current = self._selected_custom()
        if current is None or not text.strip():
            return
        model = current.model
        if self.custom_model.currentData():
            model = self.custom_model.currentData()
        if model != current.model or text.strip() != current.model:
            self.manager.custom.set_selected_model(current.uid, text.strip())
            if self.settings.ai_provider == current.display_name():
                self.settings.ai_model = current.model

    def _refresh_all_providers(self, select_uid: str = "") -> None:
        """Rebuild the provider dropdown (built-in + custom) and the custom list."""
        self._rebuild_provider_options()
        self._refresh_custom_list(select_uid=select_uid)
    def _provider_changed(self, provider):
        custom = self.manager.custom.get_by_label(provider)
        if custom is not None:
            self._show_custom_provider(custom)
            return
        previous = self.settings.ai_model if provider == self.settings.ai_provider else ""
        self.model.clear()
        self.model.addItem(DEFAULT_MODELS.get(provider, ""))
        for item in self.settings.ai_models:
            if isinstance(item, str) and item and item != DEFAULT_MODELS.get(provider):
                self.model.addItem(item)
        self.model.setCurrentText(previous or DEFAULT_MODELS.get(provider, ""))
        self.free_only.setVisible(self._supports_free_models())
        custom_url = provider in CUSTOM_BASE_URLS
        self.base_url.setVisible(custom_url)
        if custom_url:
            saved = self.settings.ai_base_url if provider == self.settings.ai_provider else ""
            self.base_url.setText(saved or CUSTOM_BASE_URLS[provider])
        else:
            self.base_url.clear()
        self.key.setText(AIManager.get_api_key(provider))
        self.status.setText("Credential saved securely." if self.key.text() else "No saved key. Enter a key to continue.")
        self._set_builtin_visibility(True)

    def _set_builtin_visibility(self, builtin: bool) -> None:
        """Built-in fields are disabled (not duplicated) when a custom provider is selected."""
        for widget in (self.key, self.show_key, self.save_key, self.model, self.free_only,
                       self.test_button, self.models_button, self.stream_check):
            widget.setEnabled(builtin)
        self.base_url.setEnabled(builtin)
        self.section_hint.setText(_BUILTIN_HINT if builtin else _CUSTOM_HINT)

    def _show_custom_provider(self, config) -> None:
        """Mirror the selected custom provider in the read-only summary rows."""
        self._set_builtin_visibility(False)
        self.model.clear()
        self.model.addItem(config.model)
        self.model.setCurrentText(config.model)
        self.base_url.setText(config.base_url)
        self.key.setText(self.manager.custom.masked_key(config.uid) or "")
        self.status.setText(
            ("API key stored securely." if self.manager.custom.has_api_key(config.uid)
             else "No API key stored for this provider.")
            + " Edit it in the Custom API Providers section below.")
    def _request(self, action):
        if self.manager.custom.get_by_label(self.provider.currentText()) is not None:
            self._test_custom_provider(action=action)
            return
        provider, model, key = self.provider.currentText(), self.model.currentText().strip(), self.key.text().strip()
        if not key:
            self.status.setText("Enter an API key first.")
            return
        if not model:
            model = DEFAULT_MODELS[provider]
        base_url = self.base_url.text().strip() if provider in CUSTOM_BASE_URLS else ""
        if provider in CUSTOM_BASE_URLS and not base_url:
            self.status.setText("Enter the provider base URL first.")
            return
        self.test_button.setEnabled(False)
        self.models_button.setEnabled(False)
        self.status.setText("Testing provider…" if action == "test" else "Discovering supported models…")
        worker = _SettingsRequest(self.manager, provider, model, key, action,
                                  self.free_only.isChecked(), self, base_url)
        worker.finished_result.connect(self._request_finished)
        worker.finished.connect(lambda w=worker: self._requests.remove(w) if w in self._requests else None)
        self._requests.append(worker)
        worker.start()
    def _request_finished(self, action, result, ok):
        self.test_button.setEnabled(True)
        self.models_button.setEnabled(True)
        if not ok:
            self.status.setText(str(result))
            return
        if action == "test":
            self.status.setText(str(result))
            return
        previous = self.model.currentText().strip()
        self.model.clear()
        for item in result:
            label = f"{item.name} ({item.id})" + (" · free" if item.free else "")
            self.model.addItem(label, item.id)
        idx = self.model.findData(previous)
        if idx >= 0:
            self.model.setCurrentIndex(idx)
        else:
            self.model.setCurrentText(previous)
        self.status.setText(f"Discovered {len(result)} model(s). You can also enter any custom model ID.")
        if action == "models" and self.provider.currentText() == "Gemini":
            self._warn_unknown_gemini_model(result, previous)

    def _warn_unknown_gemini_model(self, result, selected: str) -> None:
        '''Flag a model ID the key cannot use (the usual cause of a 404/503 on generate).'''
        if not selected:
            return
        ids = {item.id for item in result}
        if selected in ids:
            return
        default_id = DEFAULT_MODELS.get("Gemini", "")
        if default_id in ids and selected != default_id:
            self.status.setText(
                f"'{selected}' is not in this key's Gemini model list. Generation will fail until you "
                f"pick a supported model (for example '{default_id}').")
        else:
            self.status.setText(f"'{selected}' is not in this key's Gemini model list. Verify the exact model ID.")
    def _save(self):
        if self.manager.custom.get_by_label(self.provider.currentText()) is not None:
            self._save_custom_selection()
            return
        provider = self.provider.currentText()
        key = self.key.text().strip()
        try:
            if self.save_key.isChecked():
                AIManager.save_api_key(provider, key)
            elif key:
                QMessageBox.warning(self, "Secure storage required", "For safety, API keys can only be used when saved in Windows Credential Manager. Enable secure saving.")
                return
        except AIProviderError as exc:
            QMessageBox.critical(self, "Credential storage error", str(exc))
            return
        model = self._resolved_editor_model() or DEFAULT_MODELS[provider]
        if provider == "Gemini" and (self.settings.ai_provider != "Gemini" or model != self.settings.ai_model):
            # A custom Gemini model ID that this key cannot use makes every
            # generation fail with the provider's own 404/503. Confirm it once
            # instead of only discovering it at render time.
            if not self._confirm_gemini_model(key, model):
                return
            model = self._resolved_editor_model() or DEFAULT_MODELS[provider]
        self.settings.ai_provider = provider
        self.settings.ai_model = model or DEFAULT_MODELS[provider]
        self.settings.ai_models = list(dict.fromkeys([self.settings.ai_model] + [m for m in self.settings.ai_models if isinstance(m, str) and m != self.settings.ai_model]))[:30]
        if provider in CUSTOM_BASE_URLS:
            entered = self.base_url.text().strip().rstrip("/")
            if not entered.lower().startswith(("https://", "http://")):
                QMessageBox.warning(self, "Invalid base URL",
                                    "Enter the provider base URL, for example " + CUSTOM_BASE_URLS[provider])
                return
            self.settings.ai_base_url = entered
        else:
            self.settings.ai_base_url = ""
        self.settings.ai_streaming = self.stream_check.isChecked()
        self.settings.ai_effort = str(self.effort.currentData() or "Medium")
        self.settings.use_custom_provider = False
        active_id = getattr(self.settings, "ai_active_configuration_id", "")
        if active_id:
            active_rec = self.saved_configs.get(active_id)
            if not active_rec or (
                active_rec.get("provider") != self.settings.ai_provider
                or active_rec.get("model") != self.settings.ai_model
                or active_rec.get("base_url", "") != self.settings.ai_base_url
                or bool(active_rec.get("streaming", True)) != bool(self.settings.ai_streaming)
            ):
                self.settings.ai_active_configuration_id = ""
                if hasattr(self.settings, "ai_active_credential_ref"):
                    self.settings.ai_active_credential_ref = ""
        self._save_speech_section()
        self.manager.custom.sync_to_settings()
        super().accept()

    def _save_custom_selection(self) -> None:
        '''Save when the dropdown points at a custom provider (no built-in edits).'''
        config = self.manager.custom.get_by_label(self.provider.currentText())
        if config is None:
            return
        typed = self.custom_model.currentText().strip()
        if typed:
            config.model = typed
        self.manager.custom.set_default(config.uid)
        self.settings.ai_provider = config.display_name()
        self.settings.ai_model = config.model
        self.settings.ai_base_url = config.base_url
        self.settings.ai_streaming = self.custom_test_check.isChecked()
        self.settings.ai_effort = str(self.effort.currentData() or "Medium")
        self.settings.use_custom_provider = True
        self._save_speech_section()
        self.manager.custom.sync_to_settings()
        super().accept()

    def _confirm_gemini_model(self, key: str, model: str) -> bool:
        '''True when it is fine to continue saving the selected Gemini model.

        Returns False after switching the picker to a supported model, so the
        user simply presses Save again.
        '''
        if not key:
            return False
        try:
            available = {item.id for item in AIManager().list_models("Gemini", model, key)}
        except Exception:
            # Discovery can fail (network/quota). Saving must not depend on it;
            # generation itself reports the real provider error.
            return True
        if not available or model in available:
            return True
        default_id = DEFAULT_MODELS.get("Gemini", "")
        choice = QMessageBox.question(
            self, "Unsupported Gemini model",
            f"'{model}' is not in this API key's model list, so generation will fail.\n\n"
            f"Switch to '{default_id}'? Choose No to keep '{model}' anyway.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes,
        )
        if choice == QMessageBox.Yes and default_id:
            self.model.clear()
            self.model.addItem(default_id, default_id)
            self.model.setCurrentIndex(0)
            self.model.setEditText(default_id)
            self.status.setText(f"Selected supported model '{default_id}'.")
            return False
        return True
