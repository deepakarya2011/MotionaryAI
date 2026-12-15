'''Provider selection, secure credentials, model discovery and generation facade.'''
from __future__ import annotations
import keyring
from .base_provider import AIProviderError
from .gemini_provider import GeminiProvider
from .openrouter_provider import OpenRouterProvider
SERVICE_NAME = "MotionForgeStudio"
DEFAULT_MODELS = {"Gemini": "gemini-2.5-flash", "OpenRouter": "openai/gpt-4o-mini"}
class AIManager:
    providers = {"Gemini": GeminiProvider, "OpenRouter": OpenRouterProvider}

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
        if provider not in AIManager.providers:
            raise AIProviderError("Unknown AI provider.")
        try:
            if api_key.strip():
                # Protect against users pasting a provider-prefixed model id into the key field.
                lowered = api_key.strip().lower()
                if lowered.startswith(("gemini-", "google/", "openai/", "anthropic/", "meta-llama/", "deepseek/", "qwen/")) and "/" in api_key.strip():
                    raise AIProviderError("The entered value looks like a model ID, not an API key.")
                keyring.set_password(SERVICE_NAME, provider, api_key.strip())
            else:
                try:
                    keyring.delete_password(SERVICE_NAME, provider)
                except keyring.errors.PasswordDeleteError:
                    pass
        except AIProviderError:
            raise
        except Exception as exc:
            raise AIProviderError(f"Could not save credentials in Windows Credential Manager: {exc}") from exc
    @classmethod
    def create_provider(cls, provider: str, model: str, api_key: str | None = None):
        provider_class = cls.providers.get(provider)
        if provider_class is None:
            raise AIProviderError("Choose Gemini or OpenRouter.")
        return provider_class(api_key if api_key is not None else cls.get_api_key(provider), model)
    def list_models(self, provider: str, model: str, api_key: str | None = None, free_only: bool = False):
        return self.create_provider(provider, model or DEFAULT_MODELS[provider], api_key).list_models(free_only)
    def generate(self, provider: str, model: str, system_prompt: str, user_prompt: str,
                 on_chunk=None, cancel_event=None, api_key: str | None = None) -> str:
        return self.create_provider(provider, model, api_key).generate(system_prompt, user_prompt, on_chunk, cancel_event)
