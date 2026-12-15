'''Reusable OpenAI-compatible HTTP connector.

Shared request logic only: URL assembly comes from ``CustomProviderConfig``,
SSE parsing from ``StreamingParser``.  The connector knows how to

* POST an OpenAI-compatible ``chat/completions`` request (streaming or not),
* GET ``/models`` for discovery,
* map HTTP/network/stream failures to :class:`AIProviderError` with the
  provider's own message preserved and the API key never included.

It contains no provider-specific names or models.
'''
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from typing import Dict, List, Optional

from .base_provider import (
    AIProviderError,
    GenerationCancelled,
    ModelInfo,
    StreamCallback,
    call_with_retry,
    parse_retry_after,
)
from .custom_provider_config import (
    CustomProviderConfig,
    DEFAULT_MODELS_PATH,
    join_url,
    normalise_endpoint_path,
)
from .streaming_parser import StreamingParser, StreamingParseError

USER_AGENT = "MotionForge-Studio/1.0"


def _scrub(text: str, secret: str) -> str:
    '''Remove the API key from any text that may be shown or logged.'''
    if secret and secret in text:
        return text.replace(secret, "***")
    return text


def build_messages(system_prompt: str, user_prompt: str,
                   history: Optional[List[Dict[str, str]]] = None) -> List[Dict[str, str]]:
    '''Convert the application's prompts into OpenAI-compatible messages.

    Roles are restricted to system/user/assistant; empty entries are dropped so
    the request never contains invalid history objects.
    '''
    messages: List[Dict[str, str]] = []
    if system_prompt and str(system_prompt).strip():
        messages.append({"role": "system", "content": str(system_prompt).strip()})
    for turn in history or []:
        if not isinstance(turn, dict):
            continue
        role = str(turn.get("role") or "").strip().lower()
        content = str(turn.get("content") or "").strip()
        if role in ("system", "user", "assistant") and content:
            messages.append({"role": role, "content": content})
    if user_prompt and str(user_prompt).strip():
        messages.append({"role": "user", "content": str(user_prompt).strip()})
    return messages


def explain_status(
    status: int,
    detail: str,
    label: str,
    model: str = "",
    retry_after: Optional[float] = None,
) -> AIProviderError:
    '''Map an HTTP status to a precise, provider-labelled error.

    ``detail`` is the provider's message and is always kept; the messages below
    only add the actionable meaning.
    '''
    text = _scrub((detail or "").strip(), "")
    suffix = f" Details: {text[:300]}" if text else ""
    lowered = text.lower()
    if status == 400:
        if any(token in lowered for token in ("model", "unknown", "not found", "does not exist")):
            return AIProviderError(
                f"{label} rejected the request: model '{model}' was not recognised. "
                "Refresh Models or correct the Model ID." + suffix, http_status=status)
        if any(token in lowered for token in ("context", "too long", "token limit", "max_tokens")):
            return AIProviderError(
                f"{label} rejected the request: the prompt or Maximum Output Tokens exceed the "
                "model's limits." + suffix, http_status=status)
        return AIProviderError(f"{label} rejected the request (HTTP 400): invalid JSON body, "
                               "parameters or messages." + suffix, http_status=status)
    if status == 401:
        return AIProviderError(f"{label} rejected the API key (HTTP 401). The key is missing or invalid." + suffix, http_status=status)
    if status == 402:
        return AIProviderError(f"{label} account has insufficient credits (HTTP 402)." + suffix, http_status=status)
    if status == 403:
        return AIProviderError(f"{label} denied access (HTTP 403): the key lacks permission for this model or endpoint." + suffix, http_status=status)
    if status == 404:
        return AIProviderError(f"{label} could not find the model or endpoint (HTTP 404). "
                               f"Verify the Base URL, endpoint path and Model ID." + suffix, http_status=status)
    if status == 408:
        return AIProviderError(f"{label} request timed out (HTTP 408)." + suffix, http_status=status, retry_after=retry_after, retryable=True)
    if status == 413:
        return AIProviderError(f"{label} request too large (HTTP 413). Reduce the prompt size." + suffix, http_status=status)
    if status == 429:
        return AIProviderError(f"{label} rate limit or quota exceeded (HTTP 429). Wait and retry." + suffix, http_status=status, retry_after=retry_after, retryable=True)
    if status == 502:
        return AIProviderError(f"{label} returned a bad gateway (HTTP 502) — the service upstream failed." + suffix, http_status=status, retry_after=retry_after, retryable=True)
    if status == 503:
        return AIProviderError(f"{label} is temporarily unavailable or overloaded (HTTP 503). Retry later." + suffix, http_status=status, retry_after=retry_after, retryable=True)
    if status >= 500:
        return AIProviderError(f"{label} server error (HTTP {status}). Retry later." + suffix, http_status=status, retry_after=retry_after, retryable=True)
    return AIProviderError(f"{label} request failed (HTTP {status})." + suffix, http_status=status)


class OpenAICompatibleClient:
    '''OpenAI-compatible Chat Completions connector.'''

    #: True when the provider accepts OpenAI-style image_url parts.
    supports_images = True

    def __init__(self, config: CustomProviderConfig, api_key: str):
        self.config = config
        self.api_key = (api_key or "").strip()
        self.label = f"Custom provider '{config.name}'" if config.name else "Custom provider"

    # ------------------------------------------------------------------
    @property
    def chat_url(self) -> str:
        return join_url(self.config.base_url, normalise_endpoint_path(self.config.endpoint, "/chat/completions"))

    @property
    def models_url(self) -> str:
        return join_url(self.config.base_url, DEFAULT_MODELS_PATH)

    def _headers(self, accept: str) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "Accept": accept,
            "User-Agent": USER_AGENT,
        }

    def _open(self, url: str, method: str, payload: Optional[dict], accept: str):
        if not self.api_key:
            raise AIProviderError(f"Enter an API key for {self.label} in AI Settings.")
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(url, data=data, headers=self._headers(accept), method=method)
        try:
            return urllib.request.urlopen(request, timeout=int(self.config.timeout or 90))
        except urllib.error.HTTPError as exc:
            retry_after = parse_retry_after(getattr(exc, "headers", None))
            raw = ""
            try:
                raw = exc.read().decode("utf-8", "replace")
            except Exception:
                pass
            detail = self._extract_detail(raw)
            raise explain_status(exc.code, _scrub(detail, self.api_key), self.label, self.config.model, retry_after=retry_after) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(exc, (TimeoutError,)) or "timed out" in str(reason).lower():
                raise AIProviderError(
                    f"{self.label} request timed out after {self.config.timeout}s. "
                    f"Increase Request Timeout or retry. Details: {str(reason)[:200]}",
                    retryable=True,
                ) from exc
            raise AIProviderError(
                f"{self.label} connection failed ({self.config.base_url}): "
                f"{_scrub(str(reason)[:250], self.api_key)}",
                retryable=True,
            ) from exc

    @staticmethod
    def _extract_detail(raw: str) -> str:
        '''Provider message from an OpenAI-style error body, or the raw text.'''
        if not raw:
            return ""
        try:
            body = json.loads(raw)
        except json.JSONDecodeError:
            return raw[:300]
        if isinstance(body, dict):
            error = body.get("error")
            if isinstance(error, dict):
                message = str(error.get("message") or "")
                kind = error.get("type") or error.get("code")
                if kind and str(kind) not in message:
                    message = f"{message} ({kind})".strip()
                return message
            if isinstance(error, str):
                return error
            if body.get("message"):
                return str(body["message"])
        return ""

    # ------------------------------------------------------------------
    def list_models(self, free_only: bool = False) -> List[ModelInfo]:
        '''GET {base}/models.  Raises :class:`AIProviderError` on failure.'''
        try:
            with self._open(self.models_url, "GET", None, "application/json") as response:
                raw = response.read().decode("utf-8", "replace")
        except AIProviderError:
            raise
        except Exception as exc:
            raise AIProviderError(f"{self.label} model discovery failed: {str(exc)[:250]}") from exc
        try:
            body = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise AIProviderError(
                f"{self.label} returned an invalid /models response (not JSON). "
                "Enter the Model ID manually."
            ) from exc
        entries = body.get("data") if isinstance(body, dict) else body
        if not isinstance(entries, list):
            raise AIProviderError(f"{self.label} /models response had no 'data' list. "
                                  "Enter the Model ID manually.")
        models: List[ModelInfo] = []
        for entry in entries:
            if isinstance(entry, str):
                entry = {"id": entry}
            if not isinstance(entry, dict):
                continue
            model_id = str(entry.get("id") or entry.get("name") or "").strip()
            if not model_id:
                continue
            pricing = entry.get("pricing") if isinstance(entry.get("pricing"), dict) else {}
            is_free = model_id.endswith(":free") or (
                bool(pricing) and all(_zero(pricing.get(k)) for k in ("prompt", "completion"))
            )
            if free_only and not is_free:
                continue
            context = entry.get("context_length") or entry.get("context_window") or (
                entry.get("top_provider") or {}
            ).get("context_length")
            models.append(ModelInfo(model_id, str(entry.get("name") or model_id), is_free, context))
        return sorted(models, key=lambda item: item.id.lower())

    # ------------------------------------------------------------------
    def generate(self, system_prompt: str, user_prompt: str,
                 on_chunk: StreamCallback = None,
                 cancel_event: Optional[threading.Event] = None,
                 history: Optional[List[Dict[str, str]]] = None,
                 stream: bool = True, images: Optional[List[Dict[str, str]]] = None,
                 max_output_tokens: int | None = None, effort: str = "",
                 json_mode: bool = False) -> str:
        messages = build_messages(system_prompt, user_prompt, history)
        if images:
            # Image parts go into the final user message (OpenAI vision format).
            content: List[dict] = [{"type": "text", "text": user_prompt or ""}]
            for item in images:
                data = item.get("base64") if isinstance(item, dict) else None
                if data:
                    content.append({"type": "image_url",
                                    "image_url": {"url": "data:image/png;base64," + data}})
            if len(content) > 1:
                messages[-1] = {"role": "user", "content": content}
                stream = False   # a single short answer; no SSE needed
        if not messages:
            raise AIProviderError("Nothing to send: the prompt is empty.")
        payload = {
            "model": self.config.model,
            "messages": messages,
            "temperature": self.config.temperature,
            "max_tokens": int(max_output_tokens or self.config.max_tokens),
            "stream": bool(stream),
        }
        # Native reasoning effort is sent only where it is genuinely supported.
        from core.ai.effort import native_reasoning_effort
        reasoning = native_reasoning_effort(effort, self.config.model, self.config.allow_reasoning_effort)
        if reasoning:
            payload["reasoning_effort"] = reasoning
        if json_mode and not images:
            payload["response_format"] = {"type": "json_object"}

        def _invoke() -> str:
            try:
                if stream:
                    return self._stream(payload, on_chunk, cancel_event)
                return self._complete(payload, on_chunk, cancel_event)
            except AIProviderError as exc:
                if "response_format" in payload and exc.http_status == 400 and "response_format" in str(exc).lower():
                    fallback = dict(payload)
                    fallback.pop("response_format", None)
                    if stream:
                        return self._stream(fallback, on_chunk, cancel_event)
                    return self._complete(fallback, on_chunk, cancel_event)
                raise

        return call_with_retry(
            _invoke,
            max_retries=2,
            cancel_event=cancel_event,
            provider_label=self.label,
            model=self.config.model,
        )

    # ------------------------------------------------------------------
    def _stream(self, payload: dict, on_chunk: StreamCallback,
                cancel_event: Optional[threading.Event]) -> str:
        parser = StreamingParser()
        parts: List[str] = []
        try:
            with self._open(self.chat_url, "POST", payload, "text/event-stream") as response:
                for event in parser.iter_events(response):
                    if cancel_event is not None and cancel_event.is_set():
                        raise GenerationCancelled("Generation cancelled.")
                    if event.error:
                        raise self._stream_error(event.error)
                    if event.text:
                        parts.append(event.text)
                        if on_chunk:
                            on_chunk(event.text)
                    if event.done:
                        break
        except (AIProviderError, GenerationCancelled):
            raise
        except StreamingParseError as exc:
            raise AIProviderError(
                f"{self.label} returned a malformed streaming response: {exc}. "
                "Try again, or switch the provider to non-streaming in AI Settings."
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise AIProviderError(
                f"{self.label} stream interrupted after {len(''.join(parts))} characters: "
                f"{_scrub(str(reason)[:250], self.api_key)}"
            ) from exc
        result = "".join(parts).strip()
        if not result:
            raise AIProviderError(
                f"{self.label} returned an empty response. Check the Model ID, credits and that "
                "the model supports chat completions.")
        return result

    def _stream_error(self, error: dict) -> AIProviderError:
        try:
            code = int(error.get("code") or error.get("status") or 500)
        except (TypeError, ValueError):
            code = 500
        message = str(error.get("message") or error.get("type") or "")
        return explain_status(code, _scrub(message, self.api_key), self.label, self.config.model)

    # ------------------------------------------------------------------
    def _complete(self, payload: dict, on_chunk: StreamCallback,
                  cancel_event: Optional[threading.Event]) -> str:
        try:
            with self._open(self.chat_url, "POST", payload, "application/json") as response:
                raw = response.read().decode("utf-8", "replace")
        except AIProviderError:
            raise
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise AIProviderError(
                f"{self.label} request failed: {_scrub(str(reason)[:250], self.api_key)}") from exc
        if cancel_event is not None and cancel_event.is_set():
            raise GenerationCancelled("Generation cancelled.")
        try:
            body = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise AIProviderError(
                f"{self.label} returned an invalid JSON response. "
                f"Details: {_scrub(raw[:200], self.api_key)}") from exc
        if isinstance(body, dict) and body.get("error"):
            raise self._stream_error(body["error"] if isinstance(body["error"], dict) else
                                     {"message": str(body["error"])})
        choices = body.get("choices") if isinstance(body, dict) else None
        text = ""
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            message = choices[0].get("message") or {}
            content = message.get("content") if isinstance(message, dict) else ""
            if isinstance(content, list):
                content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
            text = str(content or "")
        text = text.strip()
        if not text:
            raise AIProviderError(
                f"{self.label} returned an empty response. Check the Model ID, credits and that "
                "the model supports chat completions.")
        if on_chunk:
            on_chunk(text)   # single delivery — this really is the whole reply
        return text

    # ------------------------------------------------------------------
    def test_connection(self) -> str:
        '''Cheap, explicit connectivity check (never called automatically).'''
        from urllib.parse import urlsplit
        parts = urlsplit(self.config.base_url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise AIProviderError(f"Invalid API Base URL: {self.config.base_url}")
        if not self.api_key:
            raise AIProviderError(f"An API key is required for {self.label}.")
        try:
            self._open(self.models_url, "GET", None, "application/json").close()
            return f"Connected to {self.label} · {self.config.base_url}"
        except AIProviderError as exc:
            message = str(exc)
            if "(HTTP 404)" in message:
                # A provider may implement chat completions without /models.
                return self._test_chat()
            raise AIProviderError(message) from exc

    def _test_chat(self) -> str:
        try:
            self._complete({
                "model": self.config.model,
                "messages": [{"role": "user", "content": "Reply with the single word: ok"}],
                "temperature": 0.0,
                "max_tokens": 8,
                "stream": False,
            }, None, None)
        except AIProviderError as exc:
            raise AIProviderError(
                f"{self.label} is reachable but the test request failed: {exc}") from exc
        return f"Connected to {self.label} · model '{self.config.model}' responded"


def _zero(value) -> bool:
    try:
        return float(value) == 0.0
    except (TypeError, ValueError):
        return False
