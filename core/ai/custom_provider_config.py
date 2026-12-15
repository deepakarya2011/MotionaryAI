'''Custom provider configuration: pure data + URL assembly.

A custom provider is described by :class:`CustomProviderConfig` (no secrets in
it — the API key lives in Windows Credential Manager, see
``custom_provider_manager``).  Configuration is provider-agnostic: the actual
HTTP work is done by a reusable connector (``OpenAICompatibleClient``) selected
from ``api_format``, so adding another wire format never touches the UI.
'''
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

#: Wire formats the connector layer understands.  The UI shows the labels.
API_FORMATS = {
    "openai": "OpenAI Compatible",
}

#: Endpoint appended to the base URL for OpenAI-compatible chat completions.
DEFAULT_CHAT_PATH = "/chat/completions"
#: Endpoint appended to the base URL for OpenAI-compatible model discovery.
DEFAULT_MODELS_PATH = "/models"

DEFAULT_TEMPERATURE = 0.7
DEFAULT_MAX_TOKENS = 16000
DEFAULT_TIMEOUT = 90


class CustomProviderError(ValueError):
    '''A configuration value that cannot be used (never contains a secret).'''


def normalise_base_url(raw: str) -> str:
    '''Validate and canonicalise a base URL.

    Trailing slashes are removed; a bare ``/v1`` is accepted.  Only http/https
    URLs with a host are allowed, which keeps file:// and similar schemes out of
    the request layer.
    '''
    value = (raw or "").strip()
    if not value:
        raise CustomProviderError("API Base URL is required.")
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", value):
        # Bare hosts such as "api.example.com/v1" get https, the common case.
        value = "https://" + value
    parts = urlsplit(value)
    if parts.scheme.lower() not in ("http", "https"):
        raise CustomProviderError("API Base URL must start with http:// or https://")
    if not parts.hostname:
        raise CustomProviderError("API Base URL must include a host name.")
    path = parts.path.rstrip("/")
    rebuilt = f"{parts.scheme.lower()}://{parts.netloc}{path}"
    if parts.query or parts.fragment:
        rebuilt += ("?" + parts.query if parts.query else "") + ("#" + parts.fragment if parts.fragment else "")
    return rebuilt


def normalise_endpoint_path(raw: str, default_path: str) -> str:
    '''Return an endpoint path that can be appended to a base URL exactly once.

    The user may type ``chat/completions``, ``/chat/completions`` or paste a full
    URL; only the path part is kept so ``/v1`` is never duplicated.
    '''
    value = (raw or "").strip()
    if not value:
        return default_path
    if "://" in value:
        value = urlsplit(value).path
    value = value.split("?", 1)[0].split("#", 1)[0].strip()
    if value.startswith(("http://", "https://")):
        value = value.split("://", 1)[1]
        value = "/" + value.split("/", 1)[1] if "/" in value else ""
    if value and not value.startswith("/"):
        value = "/" + value
    value = value.rstrip("/")
    return value or default_path


def join_url(base_url: str, path: str) -> str:
    '''Combine a normalised base URL with an endpoint path without duplicates.

    ``base`` already carries ``/v1``, so ``join_url("https://x/v1", "/chat/completions")``
    is ``https://x/v1/chat/completions`` and never ``…/v1/v1/chat/completions``.
    A path that already ends with the base path is left untouched.
    '''
    base = (base_url or "").rstrip("/")
    if not path:
        return base
    endpoint = path if path.startswith("/") else "/" + path
    if base.lower().endswith(endpoint.lower()):
        return base
    return base + endpoint


@dataclass
class CustomProviderConfig:
    '''A user-defined provider (persisted; contains no API key).'''

    name: str
    base_url: str
    model: str
    api_format: str = "openai"
    endpoint: str = DEFAULT_CHAT_PATH
    temperature: float = DEFAULT_TEMPERATURE
    max_tokens: int = DEFAULT_MAX_TOKENS
    timeout: int = DEFAULT_TIMEOUT
    models: List[str] = field(default_factory=list)   # discovered, for the dropdown
    allow_reasoning_effort: bool = False               # opt-in native effort parameter
    supports_images: bool = True                       # opt-out for text-only models
    uid: str = ""
    order: int = 0

    # ------------------------------------------------------------------
    def __post_init__(self) -> None:
        self.name = (self.name or "").strip()
        self.model = (self.model or "").strip()
        self.api_format = (self.api_format or "openai").strip().lower()
        if not self.uid:
            self.uid = uuid.uuid4().hex[:12]

    # ------------------------------------------------------------------
    def display_name(self) -> str:
        '''Stable label used in the provider dropdown (must be unique).'''
        return f"Custom: {self.name}"

    @property
    def chat_url(self) -> str:
        return join_url(self.base_url, normalise_endpoint_path(self.endpoint, DEFAULT_CHAT_PATH))

    @property
    def models_url(self) -> str:
        return join_url(self.base_url, DEFAULT_MODELS_PATH)

    def validate(self) -> None:
        '''Raise :class:`CustomProviderError` for anything the request layer cannot use.'''
        if not self.name:
            raise CustomProviderError("Provider Name is required.")
        if len(self.name) > 60:
            raise CustomProviderError("Provider Name is too long (maximum 60 characters).")
        if self.api_format not in API_FORMATS:
            raise CustomProviderError("Choose a supported API Format (OpenAI Compatible).")
        try:
            self.base_url = normalise_base_url(self.base_url)
        except CustomProviderError as exc:
            raise CustomProviderError(f"API Base URL: {exc}") from exc
        self.endpoint = normalise_endpoint_path(self.endpoint, DEFAULT_CHAT_PATH)
        if not self.model:
            raise CustomProviderError("Model ID is required.")
        try:
            self.temperature = max(0.0, min(2.0, float(self.temperature)))
        except (TypeError, ValueError):
            raise CustomProviderError("Temperature must be a number between 0 and 2.") from None
        try:
            self.max_tokens = int(self.max_tokens)
            self.timeout = int(self.timeout)
        except (TypeError, ValueError):
            raise CustomProviderError("Maximum Output Tokens and Request Timeout must be whole numbers.") from None
        if self.max_tokens <= 0 or self.max_tokens > 1_000_000:
            raise CustomProviderError("Maximum Output Tokens must be between 1 and 1,000,000.")
        if self.timeout < 5 or self.timeout > 1800:
            raise CustomProviderError("Request Timeout must be between 5 and 1800 seconds.")

    # ------------------------------------------------------------------
    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["models"] = [str(m) for m in (self.models or [])][:500]
        return data

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> Optional["CustomProviderConfig"]:
        '''Build a config defensively; unknown/invalid entries are ignored.'''
        if not isinstance(data, dict):
            return None
        try:
            config = cls(
                name=str(data.get("name") or ""),
                base_url=str(data.get("base_url") or ""),
                model=str(data.get("model") or ""),
                api_format=str(data.get("api_format") or "openai"),
                endpoint=str(data.get("endpoint") or DEFAULT_CHAT_PATH),
                temperature=float(data.get("temperature", DEFAULT_TEMPERATURE)),
                max_tokens=int(data.get("max_tokens", DEFAULT_MAX_TOKENS)),
                timeout=int(data.get("timeout", DEFAULT_TIMEOUT)),
                models=[str(m) for m in data.get("models") or [] if isinstance(m, str)],
                allow_reasoning_effort=bool(data.get("allow_reasoning_effort", False)),
                supports_images=bool(data.get("supports_images", True)),
                uid=str(data.get("uid") or ""),
                order=int(data.get("order", 0)),
            )
            config.validate()
            return config
        except (CustomProviderError, TypeError, ValueError):
            return None


def mask_key(api_key: str) -> str:
    '''A display-safe hint of a stored key (never the key itself).'''
    key = (api_key or "").strip()
    if not key:
        return ""
    if len(key) <= 8:
        return "•" * len(key)
    return f"{key[:4]}{'•' * max(4, min(16, len(key) - 8))}{key[-4:]}"
