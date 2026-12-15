"""Per-stage AI provider configuration for the Voiceover to Motion pipeline.

The Voiceover to Motion workspace uses four independent AI stages:

1. ``speech``   - speech-to-text (transcription, language detection, timestamps)
2. ``vision``   - frame / video understanding (subject, background, faces)
3. ``planning`` - scene plan + professional prompt composition
4. ``code``     - HTML/CSS/JavaScript motion graphics generation

Each stage has its own provider configuration (provider name, API key, base URL,
model ID, provider specific settings, enabled state).  Keys are **never** stored
in the configuration or the settings JSON: they live in Windows Credential
Manager through :mod:`core.ai.ai_manager` / the custom provider manager, exactly
like the existing AI Assistant keys.

No model ID is hard-coded here: a stage without a configured model is reported
as "not configured" and the caller asks the user, it never silently substitutes
another model or provider.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List

#: Ordered stage ids, human labels and what the stage is used for.
STAGE_IDS: tuple = ("speech", "vision", "planning", "code")

STAGE_LABELS: Dict[str, str] = {
    "speech": "Speech-to-Text",
    "vision": "Video / Vision Analysis",
    "planning": "Scene Plan & Prompt",
    "code": "Motion Graphics Generation",
}

STAGE_HELP: Dict[str, str] = {
    "speech": "Transcribes the narration verbatim (original language and script) with word "
              "timestamps. Choose the local Whisper model (offline, audio stays on this "
              "computer) or a cloud model with audio input.",
    "vision": "Looks at representative frames to describe the subject, background, movement and "
              "face positions. Needs an image-capable model.",
    "planning": "Turns the transcript + observations into the editable scene plan and the "
                "professional motion prompt. A strong text model works best.",
    "code": "Generates the animated HTML/CSS/JavaScript project. A strong text model works best.",
}

#: Built-in providers and whether they can answer a stage of a given kind.
#: ``text`` = chat completions, ``audio`` = audio input, ``image`` = image input.
#: The local Whisper provider answers ``audio`` on this machine only.
BUILTIN_PROVIDERS: Dict[str, Dict[str, Any]] = {
    "Gemini": {"text": True, "image": True, "audio": True},
    "OpenRouter": {"text": True, "image": True, "audio": False},
    "BluesMinds": {"text": True, "image": True, "audio": False},
}

#: Local speech-to-text provider (official ``openai-whisper`` package). It needs no
#: API key and never sends audio anywhere; its label is used verbatim in the UI.
WHISPER = "Whisper Local — Audio stays on this computer"
WHISPER_LEGACY = "Whisper Local (offline · audio stays on this computer)"
WHISPER_CATEGORY = "Local Speech-to-Text"
LOCAL_PROVIDERS: Dict[str, Dict[str, Any]] = {
    WHISPER: {"text": False, "image": False, "audio": True, "local": True},
    WHISPER_LEGACY: {"text": False, "image": False, "audio": True, "local": True},
    "OpenAI Whisper — Local": {"text": False, "image": False, "audio": True, "local": True},
}
#: Providers that may be selected for the transcription (speech) stage.
SPEECH_PROVIDERS: List[str] = [WHISPER, "Gemini", "OpenRouter", "BluesMinds"]

CUSTOM_LABEL_PREFIX = "Custom: "
#: Value meaning "use the stage's configured provider" (never the same as a provider label).
AUTO = "auto"
DISABLED = "disabled"


class TaskProviderError(ValueError):
    """A stage configuration that cannot be used (never contains a secret)."""


@dataclass
class StageProvider:
    """One stage's provider choice (persisted; contains no API key)."""

    provider: str = AUTO
    model: str = ""
    base_url: str = ""
    enabled: bool = True
    #: Provider specific settings, e.g. ``{"temperature": 0, "max_tokens": 4096,
    #: "audio_model": "...", "language_hint": ""}``.
    options: Dict[str, Any] = field(default_factory=dict)

    # ------------------------------------------------------------------
    def label(self) -> str:
        if not self.enabled:
            return DISABLED
        return self.provider or AUTO

    def is_auto(self) -> bool:
        return (not self.enabled) or (self.provider or AUTO) in (AUTO, "")

    def display(self) -> str:
        """Human readable "provider · model" used by the UI and reports."""
        if not self.enabled:
            return "disabled"
        provider = self.provider if self.provider and self.provider != AUTO else "AI Settings default"
        model = self.model or "model not set"
        return f"{provider} · {model}"

    def validate(self) -> None:
        if self.model and len(self.model) > 200:
            raise TaskProviderError("Model ID is too long (maximum 200 characters).")
        if self.base_url and not self.base_url.lower().startswith(("http://", "https://")):
            raise TaskProviderError("Base URL must start with http:// or https://")
        if not isinstance(self.options, dict):
            raise TaskProviderError("Provider settings must be a JSON object.")

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Any) -> "StageProvider":
        if not isinstance(data, dict):
            return cls()
        options = data.get("options")
        provider = str(data.get("provider") or AUTO)
        if provider in (WHISPER_LEGACY, "OpenAI Whisper — Local"):
            provider = WHISPER
        return cls(
            provider=provider,
            model=str(data.get("model") or "").strip(),
            base_url=str(data.get("base_url") or "").strip(),
            enabled=bool(data.get("enabled", True)),
            options=dict(options) if isinstance(options, dict) else {},
        )


def default_stages() -> Dict[str, StageProvider]:
    return {stage: StageProvider() for stage in STAGE_IDS}


@dataclass
class TaskProviders:
    """The four stage configurations (persisted in ``AppSettings.task_providers``)."""

    stages: Dict[str, StageProvider] = field(default_factory=default_stages)

    #: Compatibility: existing single-provider preference (AI Settings). Used by a
    #: stage left on "auto", never to overwrite an explicit choice.
    fallback_provider: str = ""
    fallback_model: str = ""
    fallback_base_url: str = ""

    # ------------------------------------------------------------------
    def get(self, stage: str) -> StageProvider:
        if stage not in STAGE_IDS:
            raise TaskProviderError(f"Unknown pipeline stage '{stage}'.")
        current = self.stages.get(stage)
        if not isinstance(current, StageProvider):
            current = StageProvider.from_dict(current)
            self.stages[stage] = current
        return current

    def set(self, stage: str, provider: StageProvider) -> StageProvider:
        if stage not in STAGE_IDS:
            raise TaskProviderError(f"Unknown pipeline stage '{stage}'.")
        provider.validate()
        self.stages[stage] = provider
        return provider

    # ------------------------------------------------------------------
    def resolve(self, stage: str, fallback) -> Dict[str, Any]:
        """Resolve a stage to ``{provider, model, base_url, enabled, options}``.

        ``fallback`` is a callable returning ``(provider, model, base_url)`` of the
        AI Settings preference; it is only consulted for stages left on ``auto``.
        An explicitly configured stage is never replaced by another provider, and
        a local stage (Whisper) needs no model to be resolved - its model lives in
        its own settings.
        """
        config = self.get(stage)
        if not config.enabled:
            return {"provider": DISABLED, "model": "", "base_url": "", "enabled": False,
                    "options": dict(config.options)}
        provider = config.provider if config.provider and config.provider != AUTO else ""
        model = config.model
        base_url = config.base_url
        if not provider:
            fb_provider, fb_model, fb_base = fallback() if fallback else ("", "", "")
            provider = fb_provider or self.fallback_provider or ""
            model = model or fb_model or self.fallback_model or ""
            base_url = base_url or fb_base or self.fallback_base_url or ""
        if not provider:
            raise TaskProviderError(
                f"The {STAGE_LABELS[stage]} stage has no global AI provider configured. Open "
                "Global AI Settings and choose the provider, model and credentials.")
        if is_local_provider(provider):
            return {"provider": provider, "model": model or provider, "base_url": "",
                    "enabled": True, "options": dict(config.options), "local": True}
        if not model:
            raise TaskProviderError(
                f"The {STAGE_LABELS[stage]} stage has no model configured ({provider}). Choose a "
                "model in Global AI Settings.")
        return {"provider": provider, "model": model, "base_url": base_url or "",
                "enabled": True, "options": dict(config.options)}

    def supports(self, stage: str, capability: str, custom_configs=()) -> bool:
        """Whether the stage's provider can do ``text``/``image``/``audio``.

        ``custom_configs`` are the user's custom provider configs
        (:class:`core.ai.custom_provider_config.CustomProviderConfig`); nothing is
        guessed about a provider that is not known.
        """
        provider = self.get(stage).provider
        if is_local_provider(provider):
            return bool(LOCAL_PROVIDERS.get(provider, {}).get(capability, False))
        if provider.startswith(CUSTOM_LABEL_PREFIX):
            name = provider[len(CUSTOM_LABEL_PREFIX):]
            for config in custom_configs or ():
                if getattr(config, "name", "") == name or getattr(config, "display_name", "") == provider:
                    if capability == "image":
                        return bool(getattr(config, "supports_images", True))
                    if capability == "audio":
                        return bool((getattr(config, "options", None) or {}).get("supports_audio"))
                    return True
            return False
        return bool(BUILTIN_PROVIDERS.get(provider, {}).get(capability, False))

    # ------------------------------------------------------------------
    def describe(self) -> List[str]:
        lines = []
        for stage in STAGE_IDS:
            lines.append(f"{STAGE_LABELS[stage]}: {self.get(stage).display()}")
        return lines

    def to_dict(self) -> Dict[str, Any]:
        return {
            "stages": {stage: self.get(stage).to_dict() for stage in STAGE_IDS},
            "fallback_provider": self.fallback_provider,
            "fallback_model": self.fallback_model,
            "fallback_base_url": self.fallback_base_url,
        }

    @classmethod
    def from_dict(cls, data: Any) -> "TaskProviders":
        if not isinstance(data, dict):
            return cls()
        raw_stages = data.get("stages") if isinstance(data.get("stages"), dict) else data
        stages = default_stages()
        for stage in STAGE_IDS:
            if isinstance(raw_stages, dict) and stage in raw_stages:
                stages[stage] = StageProvider.from_dict(raw_stages[stage])
        return cls(
            stages=stages,
            fallback_provider=str(data.get("fallback_provider") or ""),
            fallback_model=str(data.get("fallback_model") or ""),
            fallback_base_url=str(data.get("fallback_base_url") or ""),
        )


def default_options(stage: str) -> Dict[str, Any]:
    """Provider specific defaults shown in the settings dialog."""
    if stage == "speech":
        return {"language_hint": "", "temperature": 0, "max_tokens": 8192}
    if stage == "vision":
        return {"frames_per_scene": 3, "max_frames": 24, "detail": "per_scene", "face_tracking": True}
    if stage == "planning":
        return {"temperature": 0.4, "max_tokens": 8192}
    return {"temperature": 0.5, "max_tokens": 16000}


def available_providers(manager=None, stage: str = "") -> List[str]:
    """Provider labels offered in the stage dropdowns (built-in + custom + auto)."""
    if stage == "speech":
        labels = [AUTO] + list(SPEECH_PROVIDERS)
    else:
        labels = [AUTO] + list(BUILTIN_PROVIDERS)
    if manager is not None:
        try:
            labels.extend(label for label in manager.custom_labels() if label not in labels)
        except Exception:  # noqa: BLE001 - a broken registry must not break the dialog
            pass
    return labels


def is_local_provider(provider: str) -> bool:
    """True for providers that run on this machine and need no API key."""
    return str(provider or "") in LOCAL_PROVIDERS


def resolve_key(manager, provider: str) -> str:
    """API key for a provider label (Credential Manager only). Local needs none."""
    if not provider or provider in (AUTO, DISABLED) or is_local_provider(provider):
        return ""
    if provider.startswith(CUSTOM_LABEL_PREFIX):

        config = manager.custom.get_by_label(provider) if manager is not None else None
        return manager.custom.get_api_key(config.uid) if config is not None else ""
    from core.ai.ai_manager import AIManager

    return AIManager.get_api_key(provider)
