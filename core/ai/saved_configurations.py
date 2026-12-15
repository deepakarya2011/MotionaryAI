"""Persistent, isolated AI provider/model configurations with OS keyring credentials.

Each saved configuration has its own unique ``id`` (never keyed by provider name),
isolated metadata, type-validated fields, and a secure ``credential_ref`` pointing
into Windows Credential Manager (never storing raw API keys in JSON).
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from uuid import uuid4

import keyring

SERVICE = "MotionForgeStudio"
PREFIX = "ai-config:"


def normalize_text(
    value: Any,
    default: str = "",
    *,
    field_name: str = "value",
    required: bool = False,
) -> str:
    """Validate and trim a text field, rejecting booleans and non-scalar containers."""
    if value is None:
        if required:
            raise ValueError(f"Invalid {field_name}: value is required (expected text).")
        return default
    if isinstance(value, bool):
        raise ValueError(f"Invalid {field_name}: expected text but received boolean.")
    if isinstance(value, (dict, list, tuple, set)):
        raise ValueError(
            f"Invalid {field_name}: expected text but received {type(value).__name__}."
        )
    text = value.strip() if isinstance(value, str) else str(value).strip()
    if required and not text:
        raise ValueError(f"Invalid {field_name}: must not be empty.")
    return text


def normalize_bool(
    value: Any,
    default: bool = True,
    *,
    field_name: str = "streaming",
) -> bool:
    """Strictly validate a boolean flag without silently coercing invalid strings/objects."""
    if value is None:
        return bool(default)
    if isinstance(value, bool):
        return value
    raise ValueError(
        f"Invalid {field_name}: expected boolean but received {type(value).__name__}."
    )


def normalize_endpoint(value: Any, *, required: bool = False) -> str:
    """Validate an HTTP(S) endpoint string (blank allowed unless ``required``)."""
    url = normalize_text(value, default="", field_name="base_url", required=required)
    url = url.rstrip("/")
    if url and not url.lower().startswith(("http://", "https://")):
        raise ValueError("Invalid base_url: endpoint must start with http:// or https://.")
    return url


def _is_custom_or_local_endpoint(provider: str, base_url: str) -> bool:
    low_p = provider.lower()
    low_u = base_url.lower()
    if provider.startswith("Custom: ") or "ollama" in low_p or "local" in low_p:
        return True
    return any(host in low_u for host in ("127.0.0.1", "localhost", "::1"))


def _canonical_record(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Return a clean, deep-copied normalized configuration dict."""
    if not isinstance(raw, dict):
        raise ValueError(f"Invalid configuration record: expected dict, got {type(raw).__name__}.")
    uid = normalize_text(raw.get("id"), field_name="id", required=True)
    name = normalize_text(raw.get("name"), field_name="name", required=True)
    provider = normalize_text(raw.get("provider"), field_name="provider", required=True)
    raw_model = raw.get("model") if raw.get("model") is not None else raw.get("model_id")
    model = normalize_text(raw_model, field_name="model", required=True)
    raw_model_name = raw.get("model_name") if raw.get("model_name") is not None else model
    model_name = normalize_text(raw_model_name, default=model, field_name="model_name") or model
    base_url = normalize_endpoint(raw.get("base_url") if raw.get("base_url") is not None else raw.get("endpoint", ""))
    raw_ref = raw.get("credential_ref")
    if raw_ref is None:
        raw_ref = raw.get("credential_reference", "")
    ref = normalize_text(raw_ref, default="", field_name="credential_ref")

    raw_opts = raw.get("provider_options")
    opts: Dict[str, Any] = copy.deepcopy(raw_opts) if isinstance(raw_opts, dict) else {}
    if raw.get("streaming") is not None:
        streaming = normalize_bool(raw.get("streaming"), default=True, field_name="streaming")
    elif "stream" in opts:
        streaming = normalize_bool(opts.get("stream"), default=True, field_name="streaming")
    else:
        streaming = True
    opts["stream"] = streaming

    now = datetime.now(timezone.utc).isoformat()
    created_at = normalize_text(raw.get("created_at"), default=now, field_name="created_at") or now
    updated_at = normalize_text(raw.get("updated_at"), default=now, field_name="updated_at") or now
    last_used = normalize_text(raw.get("last_used_at"), default="", field_name="last_used_at")

    return {
        "id": uid,
        "name": name,
        "provider": provider,
        "model": model,
        "model_id": model,
        "model_name": model_name,
        "base_url": base_url,
        "credential_ref": ref,
        "credential_reference": ref,
        "streaming": streaming,
        "provider_options": opts,
        "created_at": created_at,
        "updated_at": updated_at,
        "last_used_at": last_used,
    }


def _read_keyring_secret(ref: str) -> str:
    if not ref:
        return ""
    try:
        return keyring.get_password(SERVICE, ref) or ""
    except Exception as exc:
        raise RuntimeError("Secure credential storage is unavailable.") from exc


def _write_keyring_secret(ref: str, secret: str) -> None:
    try:
        keyring.set_password(SERVICE, ref, secret)
    except Exception as exc:
        raise RuntimeError("Could not securely save the API key in Windows Credential Manager.") from exc


class SavedConfigurations:
    """Manages independent saved AI provider/model presets."""

    def __init__(self, settings):
        self.settings = settings
        if not isinstance(getattr(settings, "ai_configurations", None), list):
            settings.ai_configurations = []

    def _raw_list(self) -> List[Dict[str, Any]]:
        if not isinstance(getattr(self.settings, "ai_configurations", None), list):
            self.settings.ai_configurations = []
        return self.settings.ai_configurations

    def _find_index(self, uid: str) -> int:
        target = normalize_text(uid, default="", field_name="id")
        for idx, item in enumerate(self._raw_list()):
            if isinstance(item, dict) and item.get("id") == target:
                return idx
        return -1

    def all(self) -> List[Dict[str, Any]]:
        """Return isolated deep copies of all valid saved configurations."""
        out: List[Dict[str, Any]] = []
        for raw in self._raw_list():
            if not isinstance(raw, dict):
                continue
            try:
                out.append(_canonical_record(raw))
            except ValueError:
                continue
        return copy.deepcopy(out)

    def get(self, uid: str) -> Optional[Dict[str, Any]]:
        """Return an isolated deep copy of one saved configuration by ``uid``."""
        if uid is None:
            return None
        target = normalize_text(uid, default="", field_name="id")
        if not target:
            return None
        idx = self._find_index(target)
        if idx < 0:
            return None
        return copy.deepcopy(_canonical_record(self._raw_list()[idx]))

    def has_stored_key(self, item: Dict[str, Any]) -> bool:
        ref = normalize_text(
            item.get("credential_ref") or item.get("credential_reference"),
            default="",
            field_name="credential_ref",
        )
        if not ref:
            return False
        try:
            return bool(_read_keyring_secret(ref))
        except RuntimeError:
            return False

    def migrate_legacy_records(self) -> bool:
        """Normalize existing records in place without touching keys or overwriting active settings."""
        changed = False
        normalized_list: List[Dict[str, Any]] = []
        seen_ids: set[str] = set()
        for raw in self._raw_list():
            if not isinstance(raw, dict):
                changed = True
                continue
            working = copy.deepcopy(raw)
            if not working.get("id"):
                working["id"] = uuid4().hex
                changed = True
            try:
                rec = _canonical_record(working)
            except ValueError:
                changed = True
                continue
            if rec["id"] in seen_ids:
                rec["id"] = uuid4().hex
                changed = True
            seen_ids.add(rec["id"])
            if working != rec:
                changed = True
            normalized_list.append(rec)
        if changed:
            self.settings.ai_configurations = normalized_list
        valid_ids = {r["id"] for r in normalized_list}
        if getattr(self.settings, "ai_default_configuration_id", "") and self.settings.ai_default_configuration_id not in valid_ids:
            self.settings.ai_default_configuration_id = ""
            changed = True
        if getattr(self.settings, "ai_active_configuration_id", "") and self.settings.ai_active_configuration_id not in valid_ids:
            self.settings.ai_active_configuration_id = ""
            changed = True
        return changed

    def save(
        self,
        name: Any,
        provider: Any,
        model: Any,
        model_name: Any = "",
        base_url: Any = "",
        api_key: Any = None,
        options: Optional[Dict[str, Any]] = None,
        uid: Any = None,
        *,
        streaming: Any = None,
        credential_ref: Any = None,
        require_credential: Optional[bool] = None,
        persist: bool = True,
    ) -> Dict[str, Any]:
        """Validate, save, or update an independent configuration record."""
        clean_name = normalize_text(name, field_name="name", required=True)
        clean_provider = normalize_text(provider, field_name="provider", required=True)
        clean_model = normalize_text(model, field_name="model", required=True)
        clean_model_name = normalize_text(model_name, default=clean_model, field_name="model_name") or clean_model
        clean_url = normalize_endpoint(base_url, required=clean_provider.startswith("Custom: "))

        clean_uid = normalize_text(uid, default="", field_name="id") or uuid4().hex
        existing_idx = self._find_index(clean_uid)
        old = copy.deepcopy(self._raw_list()[existing_idx]) if existing_idx >= 0 else None

        for entry in self.all():
            if entry["name"].casefold() == clean_name.casefold() and entry["id"] != clean_uid:
                raise ValueError("A configuration with that name already exists.")

        opts: Dict[str, Any] = copy.deepcopy(options) if isinstance(options, dict) else {}
        if options is not None and not isinstance(options, dict):
            raise ValueError(f"Invalid provider_options: expected dict, got {type(options).__name__}.")
        if streaming is not None:
            streaming_bool = normalize_bool(streaming, default=True, field_name="streaming")
        elif "stream" in opts:
            streaming_bool = normalize_bool(opts.get("stream"), default=True, field_name="streaming")
        elif old is not None:
            streaming_bool = bool(old.get("streaming", old.get("provider_options", {}).get("stream", True)))
        else:
            streaming_bool = True
        opts["stream"] = streaming_bool

        clean_key = normalize_text(api_key, default="", field_name="api_key")
        explicit_ref = normalize_text(credential_ref, default="", field_name="credential_ref")
        old_ref = normalize_text(
            (old or {}).get("credential_ref") or (old or {}).get("credential_reference"),
            default="",
            field_name="credential_ref",
        )

        target_ref = ""
        if clean_key:
            target_ref = PREFIX + clean_uid
            _write_keyring_secret(target_ref, clean_key)
        elif explicit_ref:
            target_ref = explicit_ref
        elif old_ref:
            target_ref = old_ref

        must_have_key = require_credential
        if must_have_key is None:
            must_have_key = (clean_provider in {"Gemini", "OpenRouter", "BluesMinds"}) and not _is_custom_or_local_endpoint(
                clean_provider, clean_url
            )
        if must_have_key and not target_ref:
            raise ValueError(f"An API key is required for provider '{clean_provider}'.")

        now = datetime.now(timezone.utc).isoformat()
        item = _canonical_record({
            "id": clean_uid,
            "name": clean_name,
            "provider": clean_provider,
            "model": clean_model,
            "model_name": clean_model_name,
            "base_url": clean_url,
            "credential_ref": target_ref,
            "streaming": streaming_bool,
            "provider_options": opts,
            "created_at": (old or {}).get("created_at", now),
            "updated_at": now,
            "last_used_at": (old or {}).get("last_used_at", ""),
        })

        records = self._raw_list()
        if existing_idx >= 0:
            records[existing_idx] = copy.deepcopy(item)
        else:
            records.append(copy.deepcopy(item))
        if persist:
            self.settings.save()
        return copy.deepcopy(item)

    def duplicate(self, uid: str, new_name: Any = None, *, persist: bool = True) -> Dict[str, Any]:
        """Clone an existing configuration into a new independent record + keyring entry."""
        src = self.get(uid)
        if not src:
            raise ValueError("Saved configuration not found.")
        if new_name is None:
            existing_names = {x["name"].casefold() for x in self.all()}
            cand = f"{src['name']} Copy"
            n = 2
            while cand.casefold() in existing_names:
                cand = f"{src['name']} Copy {n}"
                n += 1
            clean_name = cand
        else:
            clean_name = normalize_text(new_name, field_name="name", required=True)

        src_ref = src.get("credential_ref") or ""
        copied_secret = _read_keyring_secret(src_ref) if src_ref else ""
        return self.save(
            name=clean_name,
            provider=src["provider"],
            model=src["model"],
            model_name=src.get("model_name", src["model"]),
            base_url=src.get("base_url", ""),
            api_key=copied_secret or None,
            options=copy.deepcopy(src.get("provider_options") or {}),
            streaming=src.get("streaming", True),
            require_credential=False,
            persist=persist,
        )

    def set_default(self, uid: str, *, persist: bool = True) -> Dict[str, Any]:
        """Mark one configuration as default without altering any other saved record."""
        item = self.get(uid)
        if not item:
            raise ValueError("Saved configuration not found.")
        self.settings.ai_default_configuration_id = item["id"]
        if persist:
            self.settings.save()
        return item

    def activate(self, uid: str, default: bool = False, *, persist: bool = True) -> str:
        """Apply a copy of a saved configuration into active AppSettings without mutating saved data."""
        idx = self._find_index(uid)
        if idx < 0:
            raise ValueError("Saved configuration not found.")
        item = copy.deepcopy(_canonical_record(self._raw_list()[idx]))
        ref = item.get("credential_ref") or ""
        key = _read_keyring_secret(ref) if ref else ""
        if ref and not key:
            raise RuntimeError(
                "The saved API key is unavailable. Edit this configuration or select another."
            )

        provider = item["provider"]
        # Mirror the activated secret into the active provider keyring slot when non-empty
        # without touching any other ai-config:<id> keyring secrets.
        if key:
            if provider.startswith("Custom: "):
                try:
                    from core.ai.custom_provider_manager import CustomProviderManager

                    cpm = CustomProviderManager(self.settings)
                    cfg = cpm.get_by_label(provider)
                    if cfg is not None:
                        cpm.save_api_key(cfg.uid, key)
                except Exception as exc:
                    raise RuntimeError("Could not activate the custom provider API key.") from exc
            else:
                _write_keyring_secret(provider, key)

        self.settings.ai_provider = provider
        self.settings.ai_model = item["model"]
        self.settings.ai_base_url = item.get("base_url", "")
        self.settings.ai_streaming = bool(item.get("streaming", True))
        self.settings.use_custom_provider = provider.startswith("Custom: ")
        self.settings.ai_active_configuration_id = item["id"]
        if hasattr(self.settings, "ai_active_credential_ref"):
            self.settings.ai_active_credential_ref = ref
        if default:
            self.settings.ai_default_configuration_id = item["id"]

        self._raw_list()[idx]["last_used_at"] = datetime.now(timezone.utc).isoformat()
        if persist:
            self.settings.save()
        return key

    def delete(self, uid: str, *, persist: bool = True) -> None:
        """Delete one configuration and clean up its credential only if no other config references it."""
        idx = self._find_index(uid)
        if idx < 0:
            return
        removed = _canonical_record(self._raw_list().pop(idx))
        ref = removed.get("credential_ref") or ""
        if getattr(self.settings, "ai_default_configuration_id", "") == removed["id"]:
            self.settings.ai_default_configuration_id = ""
        if getattr(self.settings, "ai_active_configuration_id", "") == removed["id"]:
            self.settings.ai_active_configuration_id = ""
            if hasattr(self.settings, "ai_active_credential_ref"):
                self.settings.ai_active_credential_ref = ""

        if ref and not self._is_credential_referenced(ref):
            try:
                keyring.delete_password(SERVICE, ref)
            except Exception:
                pass
        if persist:
            self.settings.save()

    def _is_credential_referenced(self, ref: str) -> bool:
        clean_ref = normalize_text(ref, default="", field_name="credential_ref")
        if not clean_ref:
            return False
        for item in self.all():
            if clean_ref in (item.get("credential_ref"), item.get("credential_reference")):
                return True
        return False
