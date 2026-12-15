'''Provider selection, secure credentials, model discovery and generation facade.'''
from __future__ import annotations
import keyring
from .ai.base_provider import AIProviderError
from .ai.bluesminds_provider import BluesMindsProvider
from .ai.custom_provider_manager import CustomProvider, CustomProviderManager
from .ai.custom_provider_config import CustomProviderConfig
from .ai.gemini_provider import GeminiProvider
from .ai.openrouter_provider import OpenRouterProvider
SERVICE_NAME = "MotionForgeStudio"
DEFAULT_MODELS = {"Gemini": "gemini-2.5-flash", "OpenRouter": "openai/gpt-4o-mini",
                  "BluesMinds": "deepseek-ai/deepseek-v4.1-flash"}
#: Providers whose endpoint can be changed by the user (name -> default URL).
CUSTOM_BASE_URLS = {"BluesMinds": "https://api.bluesminds.com/v1"}
class AIManager:
    providers = {"Gemini": GeminiProvider, "OpenRouter": OpenRouterProvider,
                 "BluesMinds": BluesMindsProvider}
    def __init__(self, settings=None):
        self.settings = settings
        self._model_cache = {}
        #: User-defined providers.  Reloaded from AppSettings by the UI.
        self.custom = CustomProviderManager(settings)

    # ------------------------------------------------------------------ custom
    def reload_custom(self, settings) -> None:
        self.custom.reload(settings)

    def custom_labels(self) -> list[str]:
        return self.custom.labels()

    def create_custom_provider(self, label: str, model: str = "", api_key: str | None = None,
                               stream: bool = True):
        config = self.custom.get_by_label(label)
        if config is None:
            raise AIProviderError("Custom provider not found. It may have been deleted.")
        config = CustomProviderConfig.from_dict(config.to_dict()) or config
        if model:
            config.model = model
        key = self.custom.get_api_key(config.uid) if api_key is None else api_key
        provider = CustomProvider(config, key, self.custom)
        provider.uses_streaming = stream
        return provider

    @staticmethod
    def is_custom(provider: str) -> bool:
        return str(provider or "").startswith("Custom: ")
    @staticmethod
    def get_api_key(provider: str) -> str:
        if provider not in AIManager.providers:
            return ""
        try:
            return keyring.get_password(SERVICE_NAME, provider) or ""
        except Exception:
            return ""
    @staticmethod
    def save_api_key(provider: str, api_key: str) -> None:
        from .ai.saved_configurations import normalize_text

        if provider not in AIManager.providers:
            raise AIProviderError("Unknown AI provider.")
        cleaned = normalize_text(api_key, default="", field_name="api_key")
        try:
            if cleaned:
                keyring.set_password(SERVICE_NAME, provider, cleaned)
            else:
                try:
                    keyring.delete_password(SERVICE_NAME, provider)
                except keyring.errors.PasswordDeleteError:
                    pass
        except Exception as exc:
            raise AIProviderError(f"Could not save credentials in Windows Credential Manager: {exc}") from exc
    @classmethod
    def create_provider(cls, provider: str, model: str, api_key: str | None = None,
                        base_url: str = ""):
        if cls.is_custom(provider):
            raise AIProviderError("Custom providers are created through CustomProviderManager.")
        provider_class = cls.providers.get(provider)
        if provider_class is None:
            raise AIProviderError("Choose a configured AI provider in AI Settings.")
        kwargs = {"api_key": api_key if api_key is not None else cls.get_api_key(provider),
                  "model": model}
        # Only providers that document a user-editable endpoint receive base_url;
        # Gemini's constructor does not accept it.
        if provider in CUSTOM_BASE_URLS:
            kwargs["base_url"] = base_url or CUSTOM_BASE_URLS[provider]
        return provider_class(**kwargs)
    def list_models(self, provider: str, model: str, api_key: str | None = None, free_only: bool = False):
        return self.create_provider(provider, model or DEFAULT_MODELS[provider], api_key).list_models(free_only)
    def generate(self, provider: str, model: str, system_prompt: str, user_prompt: str,
                 on_chunk=None, cancel_event=None, api_key: str | None = None,
                 base_url: str = "", stream: bool = True, images=None,
                 max_output_tokens: int | None = None, effort: str = "",
                 on_thinking=None, json_mode: bool = False) -> str:
        if self.is_custom(provider):
            return self.create_custom_provider(provider, model, api_key, stream).generate(
                system_prompt, user_prompt, on_chunk, cancel_event, stream=stream,
                images=images, max_output_tokens=max_output_tokens, effort=effort,
                json_mode=json_mode)
        api = self.create_provider(provider, model, api_key, base_url)
        if images or max_output_tokens or effort or on_thinking or json_mode:
            # Only pass the optional keyword arguments the provider really supports.
            import inspect
            params = inspect.signature(api.generate).parameters
            extra = {}
            if "images" in params:
                extra["images"] = images
            if "max_output_tokens" in params:
                extra["max_output_tokens"] = max_output_tokens
            if "effort" in params:
                extra["effort"] = effort
            if "on_thinking" in params:
                extra["on_thinking"] = on_thinking
            if "json_mode" in params:
                extra["json_mode"] = bool(json_mode)
            return api.generate(system_prompt, user_prompt, on_chunk, cancel_event, **extra)
        return api.generate(system_prompt, user_prompt, on_chunk, cancel_event)

    def supports_images(self, provider: str) -> bool:
        """Whether reference frames can be sent to this provider/model."""
        if self.is_custom(provider):
            config = self.custom.get_by_label(provider)
            return bool(config and getattr(config, "supports_images", True))
        provider_class = self.providers.get(provider)
        return bool(getattr(provider_class, "supports_images", False))
