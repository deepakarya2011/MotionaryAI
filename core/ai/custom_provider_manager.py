'''Custom provider registry, secure credentials and persistence.

Custom providers are stored in the application settings file (``providers``);
their **API keys live only in Windows Credential Manager**, exactly like the
built-in providers, under one keyring entry per provider ``uid``.

The manager owns the list, the default provider, and produces a
:class:`CustomProvider` adapter so a custom provider behaves like any other
entry in :class:`core.ai_manager.AIManager` (same generate/list/test contract).
'''
from __future__ import annotations

import threading
from typing import Dict, List, Optional

import keyring

from .base_provider import AIProviderError, BaseProvider, ModelInfo, StreamCallback
from .custom_provider_config import (
    CustomProviderConfig,
    CustomProviderError,
    mask_key,
)
from .openai_compatible_client import OpenAICompatibleClient

SERVICE_NAME = "MotionForgeStudio"
CREDENTIAL_PREFIX = "custom:"
LABEL_PREFIX = "Custom: "


class CustomProviderManager:
    '''Registry + credential store for user-defined providers.'''

    def __init__(self, settings=None):
        self.settings = settings
        self._providers: Dict[str, CustomProviderConfig] = {}
        self._default_uid: str = ""
        self._lock = threading.Lock()
        self._key_removal: str = ""
        if settings is not None:
            self.reload(settings)

    # ------------------------------------------------------------------
    # Loading / saving
    # ------------------------------------------------------------------
    def reload(self, settings) -> None:
        self.settings = settings
        raw = getattr(settings, "custom_providers", None) or []
        providers: Dict[str, CustomProviderConfig] = {}
        for item in raw:
            config = CustomProviderConfig.from_dict(item)
            if config is not None:
                providers[config.uid] = config
        self._providers = providers
        default = str(getattr(settings, "custom_provider_default", "") or "")
        self._default_uid = default if default in providers else ""

    def sync_to_settings(self) -> None:
        '''Write the provider list back into the settings object (call before save()).'''
        if self.settings is None:
            return
        ordered = sorted(self._providers.values(), key=lambda item: (item.order, item.name.lower()))
        for index, config in enumerate(ordered):
            config.order = index
        self.settings.custom_providers = [config.to_dict() for config in ordered]
        self.settings.custom_provider_default = self._default_uid

    # ------------------------------------------------------------------
    # Accessors
    # ------------------------------------------------------------------
    def all(self) -> List[CustomProviderConfig]:
        return sorted(self._providers.values(), key=lambda item: (item.order, item.name.lower()))

    def get(self, uid: str) -> Optional[CustomProviderConfig]:
        return self._providers.get(uid)

    def get_by_label(self, label: str) -> Optional[CustomProviderConfig]:
        '''Resolve a dropdown label ("Custom: Name") — back-compatible with a uid.'''
        uid = label[len(LABEL_PREFIX):] if label.startswith(LABEL_PREFIX) else label
        config = self._providers.get(uid)
        if config is not None:
            return config
        for item in self._providers.values():
            if item.name == uid or item.display_name() == label:
                return item
        return None

    def labels(self) -> List[str]:
        return [item.display_name() for item in self.all()]

    @property
    def default_uid(self) -> str:
        return self._default_uid

    def default_config(self) -> Optional[CustomProviderConfig]:
        return self._providers.get(self._default_uid)

    def name_taken(self, name: str, exclude_uid: str = "") -> bool:
        lowered = (name or "").strip().lower()
        return any(item.name.lower() == lowered and item.uid != exclude_uid
                   for item in self._providers.values())

    # ------------------------------------------------------------------
    # Mutation
    # ------------------------------------------------------------------
    def upsert(self, config: CustomProviderConfig) -> CustomProviderConfig:
        with self._lock:
            config.validate()
            if self.name_taken(config.name, exclude_uid=config.uid):
                raise CustomProviderError(f"A provider named '{config.name}' already exists.")
            existing = self._providers.get(config.uid)
            if existing is not None:
                # Preserve the order and previously discovered models unless replaced.
                if config.order in (None, 0):
                    config.order = existing.order
                if not config.models and existing.models:
                    config.models = list(existing.models)
            elif not self._providers:
                config.order = 0
            else:
                config.order = max(item.order for item in self._providers.values()) + 1
            self._providers[config.uid] = config
            if not self._default_uid:
                self._default_uid = config.uid
            return config

    def remove(self, uid: str) -> None:
        with self._lock:
            config = self._providers.pop(uid, None)
            if config is None:
                return
            if self._default_uid == uid:
                self._default_uid = next(
                    (item.uid for item in sorted(self._providers.values(),
                                                 key=lambda c: (c.order, c.name.lower()))), "")
            try:
                keyring.delete_password(SERVICE_NAME, CREDENTIAL_PREFIX + uid)
                self._key_removal = "ok"
            except Exception as exc:
                self._key_removal = repr(exc)   # credential may never have been saved
        self.sync_to_settings()

    def set_default(self, uid: str) -> None:
        with self._lock:
            if uid and uid not in self._providers:
                raise AIProviderError("Provider not found.")
            self._default_uid = uid
        self.sync_to_settings()

    def store_models(self, uid: str, models: List[str]) -> None:
        config = self._providers.get(uid)
        if config is None:
            return
        config.models = list(dict.fromkeys(str(m) for m in models))[:500]
        self.sync_to_settings()

    def set_selected_model(self, uid: str, model: str) -> None:
        config = self._providers.get(uid)
        if config is not None and model:
            config.model = model.strip()
            self.sync_to_settings()

    # ------------------------------------------------------------------
    # Secure credentials (Windows Credential Manager)
    # ------------------------------------------------------------------
    def get_api_key(self, uid: str) -> str:
        try:
            return keyring.get_password(SERVICE_NAME, CREDENTIAL_PREFIX + uid) or ""
        except Exception:
            return ""

    def masked_key(self, uid: str) -> str:
        return mask_key(self.get_api_key(uid))

    def has_api_key(self, uid: str) -> bool:
        return bool(self.get_api_key(uid))

    @staticmethod
    def save_api_key(uid: str, api_key: str) -> None:
        '''Store or delete the key for a custom provider (never written to JSON).'''
        if not uid:
            raise AIProviderError("The provider must be saved before its key can be stored.")
        try:
            value = (api_key or "").strip()
            if value:
                keyring.set_password(SERVICE_NAME, CREDENTIAL_PREFIX + uid, value)
            else:
                try:
                    keyring.delete_password(SERVICE_NAME, CREDENTIAL_PREFIX + uid)
                except keyring.errors.PasswordDeleteError:
                    pass
        except Exception as exc:
            raise AIProviderError(f"Could not save credentials in Windows Credential Manager: {exc}") from exc

    # ------------------------------------------------------------------
    # Request layer
    # ------------------------------------------------------------------
    def client(self, config: CustomProviderConfig, api_key: Optional[str] = None) -> OpenAICompatibleClient:
        key = self.get_api_key(config.uid) if api_key is None else api_key
        return OpenAICompatibleClient(config, key)

    def is_custom_label(self, label: str) -> bool:
        return self.get_by_label(label) is not None


class CustomProvider(BaseProvider):
    '''Adapter so a custom provider plugs into AIManager like a built-in one.'''

    supports_images = True   # image_url parts; the config can opt out

    def __init__(self, config: CustomProviderConfig, api_key: str, manager: CustomProviderManager):
        super().__init__(api_key, config.model)
        self.config = config
        self.manager = manager
        self.name = config.display_name()
        self.supports_images = bool(getattr(config, "supports_images", True))
        self.client = OpenAICompatibleClient(config, self.api_key)
        self.client.supports_images = self.supports_images

    def generate(self, system_prompt: str, user_prompt: str, on_chunk: StreamCallback = None,
                 cancel_event: threading.Event | None = None, stream: bool = True,
                 images=None, max_output_tokens: int | None = None, effort: str = "",
                 json_mode: bool = False) -> str:
        return self.client.generate(system_prompt, user_prompt, on_chunk, cancel_event,
                                    stream=stream, images=images,
                                    max_output_tokens=max_output_tokens, effort=effort,
                                    json_mode=json_mode)

    def list_models(self, free_only: bool = False) -> list[ModelInfo]:
        return self.client.list_models(free_only)

    def test_connection(self) -> str:
        return self.client.test_connection()
