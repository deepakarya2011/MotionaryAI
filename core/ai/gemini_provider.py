'''Google Gemini provider implemented with the official Google Gen AI SDK.

Generation uses the SDK's Interactions API (``client.interactions.create``),
which is the surface the installed ``google-genai`` release exposes for the
selected Gemini models.  ``streamGenerateContent`` (GenerateContent) is kept as
a transparent fallback for models that do not answer on the Interactions
endpoint, so existing projects and model IDs keep working.
'''
from __future__ import annotations

import base64
import threading
from typing import Optional

from google import genai
from google.genai import types

from .base_provider import (
    AIProviderError,
    BaseProvider,
    GenerationCancelled,
    ModelInfo,
    StreamCallback,
    call_with_retry,
    explain_http_error,
)

DEFAULT_MODEL = "gemini-2.5-flash"

# Backends that do not implement the Interactions endpoint answer one of these
# statuses.  For them the request is retried with GenerateContent instead; any
# other status (503 busy, 401 key, 403 quota project, 404 model) is reported as
# the real provider error.
_INTERACTIONS_UNSUPPORTED = (404, 405, 501)

# Error codes carried inside an SSE ``error`` event, which have no HTTP status.
_EVENT_ERROR_STATUS = {
    "INVALID_ARGUMENT": 400,
    "UNAUTHENTICATED": 401,
    "PERMISSION_DENIED": 403,
    "NOT_FOUND": 404,
    "RESOURCE_EXHAUSTED": 429,
    "FAILED_PRECONDITION": 400,
    "UNAVAILABLE": 503,
    "INTERNAL": 500,
}


def _status_of(exc: Exception) -> Optional[int]:
    '''Extract the HTTP status from any SDK error surface, without guessing.

    ``genai.errors.ClientError``/``ServerError`` expose the status as ``code``
    (they have no ``status_code``), while the Interactions (httpx) errors expose
    ``status_code``; both are checked.
    '''
    for attr in ("status_code", "code", "http_status"):
        value = getattr(exc, attr, None)
        if isinstance(value, int) and 100 <= value <= 599:
            return value
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    return status if isinstance(status, int) and 100 <= status <= 599 else None


def _provider_detail(exc: Exception) -> str:
    '''The provider's own message (e.g. "model overloaded"), never the key.'''
    for attr in ("message", "details", "response_json", "body"):
        value = getattr(exc, attr, None)
        if isinstance(value, dict):
            error = value.get("error", value)
            text = error.get("message") if isinstance(error, dict) else None
            if text:
                return str(text)[:300]
        elif isinstance(value, str) and value.strip():
            return value.strip()[:300]
    return str(exc)[:300]


class GeminiProvider(BaseProvider):
    name = "Gemini"
    #: Gemini models accept inline image input, so reference analysis can use them.
    supports_images = True
    def __init__(self, api_key: str, model: str = DEFAULT_MODEL):
        super().__init__(api_key, model)
        self.client = genai.Client(api_key=self.api_key, http_options=types.HttpOptions(timeout=90000))

    @staticmethod
    def _error(exc: Exception, model: str = DEFAULT_MODEL) -> AIProviderError:
        code = _status_of(exc)
        detail = _provider_detail(exc)
        if code is not None:
            if code == 400 and any(token in detail.lower() for token in ("context", "token limit", "input too long")):
                return AIProviderError("The prompt or inspected project exceeds this model's context window. Use fewer/smaller source files or choose a model with a larger context.")
            if code == 401:
                return AIProviderError("Gemini rejected the API key (HTTP 401). Verify the key belongs to the Google AI Studio project enabled for this endpoint."
                                       + (f" Details: {detail}" if detail else ""))
            if code == 404:
                return AIProviderError(
                    f"Gemini model '{model}' is not available to this API key or endpoint. "
                    "Verify the exact model ID in AI Settings; no model was substituted."
                    + (f" Details: {detail}" if detail else ""))
            return explain_http_error(code, detail, label="Gemini")
        lowered = detail.lower()
        if any(token in lowered for token in ("timeout", "timed out")):
            return AIProviderError(f"Gemini request timed out. Retry later. Details: {detail}")
        if any(token in lowered for token in ("connection", "network", "dns", "ssl", "connect")):
            return AIProviderError(f"Gemini network error: check your internet connection or proxy. Details: {detail}")
        return AIProviderError(f"Gemini request failed: {detail}")

    # ------------------------------------------------------------------
    def generate(self, system_prompt: str, user_prompt: str, on_chunk: StreamCallback = None,
                 cancel_event: threading.Event | None = None, images=None,
                 max_output_tokens: int | None = None, effort: str = "",
                 json_mode: bool = False) -> str:
        """Generate a reply.  ``images`` are ``[{"base64": ..., "mime": ...}]`` parts."""
        if images:
            # Image analysis is a single short reply; streaming adds no value.
            return call_with_retry(
                lambda: self._generate_with_images(
                    system_prompt, user_prompt, images, max_output_tokens or 4096, effort),
                max_retries=2,
                cancel_event=cancel_event,
                provider_label="Gemini",
                model=self.model,
            )

        def builder() -> str:
            try:
                return self._generate_interactions(
                    system_prompt, user_prompt, on_chunk, cancel_event, max_output_tokens, effort)
            except GenerationCancelled:
                raise
            except AIProviderError as exc:
                if getattr(exc, "interactions_unsupported", False):
                    # The model does not answer on /interactions: use GenerateContent.
                    return self._generate_content(
                        system_prompt, user_prompt, on_chunk, cancel_event,
                        max_output_tokens, effort, images, json_mode=json_mode)
                raise

        return call_with_retry(
            builder,
            max_retries=2,
            cancel_event=cancel_event,
            provider_label="Gemini",
            model=self.model,
        )

    def _thinking_config(self, effort: str):
        from core.ai.effort import gemini_thinking_budget
        budget = gemini_thinking_budget(effort, self.model)
        if budget is None:
            return None
        try:
            return types.ThinkingConfig(thinking_budget=int(budget))
        except Exception:
            return None   # older SDK without thinking config: simply not sent

    def _generate_with_images(self, system_prompt: str, user_prompt: str, images,
                              max_output_tokens: int, effort: str) -> str:
        parts = [types.Part.from_text(text=user_prompt)]
        for item in images:
            data = item.get("base64") if isinstance(item, dict) else None
            if not data:
                continue
            mime = str(item.get("mime") or "image/png")
            try:
                parts.append(types.Part.from_bytes(data=base64.b64decode(data), mime_type=mime))
            except Exception:
                continue
        if len(parts) == 1:
            raise AIProviderError("The reference frames could not be encoded for Gemini.")
        config = types.GenerateContentConfig(
            system_instruction=system_prompt, temperature=0.2,
            max_output_tokens=max_output_tokens,
            thinking_config=self._thinking_config(effort),
        )
        try:
            response = self.client.models.generate_content(
                model=self.model, contents=parts, config=config)
        except Exception as exc:
            raise self._error(exc, self.model) from exc
        text = getattr(response, "text", None) or ""
        if not text.strip():
            raise AIProviderError("Gemini returned an empty analysis response. Retry or choose another model.")
        return text.strip()

    def _generate_interactions(self, system_prompt: str, user_prompt: str, on_chunk: StreamCallback,
                               cancel_event: threading.Event | None,
                               max_output_tokens: int | None = None, effort: str = "") -> str:
        '''Stream one Interaction. ``store=False`` keeps the request stateless.

        This application sends a single self-contained prompt per generation
        (no prior turns are kept), so the whole conversation is the user prompt
        plus the system instruction: nothing is stored and nothing must be
        replayed into later calls.
        '''
        parts: list[str] = []
        completed_text: Optional[str] = None
        try:
            stream = self.client.interactions.create(
                model=self.model,
                input=user_prompt,
                system_instruction=system_prompt,
                store=False,
                stream=True,
                generation_config={"temperature": 0.35,
                                   "max_output_tokens": int(max_output_tokens or 16000)},
            )
            for event in stream:
                self.check_cancel(cancel_event)
                kind = getattr(event, "event_type", "")
                if kind == "step.delta":
                    delta = getattr(event, "delta", None)
                    if getattr(delta, "type", "") == "text":
                        text = getattr(delta, "text", "") or ""
                        if text:
                            parts.append(text)
                            if on_chunk:
                                on_chunk(text)
                elif kind == "error":
                    error = getattr(event, "error", None)
                    message = str(getattr(error, "message", "") or "Gemini stream error")
                    code = _EVENT_ERROR_STATUS.get(str(getattr(error, "code", "")).upper(), 500)
                    raise explain_http_error(code, message, label="Gemini")
                elif kind == "interaction.completed":
                    # The SDK can split one logical reply into several continuation
                    # hops; each hop ends with interaction.completed, and only the
                    # last one carries the complete output. A hop is final when its
                    # status has no pending continuation (and no resume token).
                    # Streamed lifecycle payloads may omit fields, so a missing
                    # status counts as final and a missing output_text as empty.
                    interaction = getattr(event, "interaction", None)
                    status = str(getattr(interaction, "status", "") or "")
                    token = getattr(interaction, "continuation_token", None)
                    if "continuation" not in status.lower() and not token:
                        text = getattr(interaction, "output_text", None)
                        completed_text = text if isinstance(text, str) and text else None
        except AIProviderError:
            raise
        except Exception as exc:
            code = _status_of(exc)
            if code is None and isinstance(exc, ConnectionError):
                raise AIProviderError(
                    f"Gemini network error: check your internet connection or proxy. Details: {_provider_detail(exc)}",
                    retryable=not parts,
                ) from exc
            if code is None:
                raise AIProviderError(f"Gemini request failed: {_provider_detail(exc)}") from exc
            mapped = self._error(exc, self.model)
            err = AIProviderError(
                str(mapped),
                http_status=code,
                retryable=(not parts) and (code in (408, 429, 500, 502, 503, 504)),
            )
            if code in _INTERACTIONS_UNSUPPORTED:
                err.interactions_unsupported = True  # type: ignore[attr-defined]
            raise err from exc
        result = "".join(parts).strip()
        if not result and completed_text:
            result = completed_text.strip()
            if result and on_chunk:
                on_chunk(result)  # never fake streaming: this really is the whole reply as delivered
        if not result:
            raise AIProviderError(
                f"Gemini returned an empty response for model '{self.model}'. Retry, or pick another model in AI Settings.",
                retryable=True,
            )
        return result

    def _generate_content(self, system_prompt: str, user_prompt: str, on_chunk: StreamCallback,
                          cancel_event: threading.Event | None,
                          max_output_tokens: int | None = None, effort: str = "",
                          images=None, json_mode: bool = False) -> str:
        parts: list[str] = []
        contents = user_prompt
        if images:
            contents = [types.Part.from_text(text=user_prompt)]
            for item in images:
                data = item.get("base64") if isinstance(item, dict) else None
                if data:
                    try:
                        contents.append(types.Part.from_bytes(
                            data=base64.b64decode(data),
                            mime_type=str(item.get("mime") or "image/png")))
                    except Exception:
                        continue
        config_kwargs = {
            "system_instruction": system_prompt,
            "temperature": 0.35,
            "max_output_tokens": int(max_output_tokens or 16000),
            "thinking_config": self._thinking_config(effort),
        }
        if json_mode:
            config_kwargs["response_mime_type"] = "application/json"
        try:
            stream = self.client.models.generate_content_stream(
                model=self.model, contents=contents,
                config=types.GenerateContentConfig(**config_kwargs),
            )
            for chunk in stream:
                self.check_cancel(cancel_event)
                text = chunk.text or ""
                if text:
                    parts.append(text)
                    if on_chunk:
                        on_chunk(text)
        except GenerationCancelled:
            raise
        except Exception as exc:
            code = _status_of(exc)
            if json_mode and code == 400 and "mime" in _provider_detail(exc).lower():
                return self._generate_content(
                    system_prompt, user_prompt, on_chunk, cancel_event,
                    max_output_tokens, effort, images, json_mode=False)
            mapped = self._error(exc, self.model)
            mapped.http_status = code
            mapped.retryable = (not parts) and (code in (408, 429, 500, 502, 503, 504))
            raise mapped from exc
        result = "".join(parts).strip()
        if not result:
            raise AIProviderError("Gemini returned an empty response. Retry or choose another model.", retryable=True)
        return result

    # ------------------------------------------------------------------
    def list_models(self, free_only: bool = False) -> list[ModelInfo]:
        try:
            models = []
            for model in self.client.models.list():
                model_id = str(model.name or "").removeprefix("models/")
                actions = model.supported_actions or []
                if model_id and (not actions or "generateContent" in actions):
                    models.append(ModelInfo(model_id, model.display_name or model_id,
                                             context_length=model.input_token_limit))
            return sorted(models, key=lambda m: m.name.lower())
        except Exception as exc:
            raise self._error(exc, self.model) from exc

    def test_connection(self) -> str:
        try:
            models = self.list_models()
            available = {m.id for m in models}
            note = "" if self.model in available else f" · WARNING: '{self.model}' is not in this key's model list"
            return f"Connected to Gemini · {len(models)} model(s) available{note}"
        except Exception as exc:
            if isinstance(exc, AIProviderError):
                raise
            raise self._error(exc) from exc
