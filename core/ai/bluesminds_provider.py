'''BluesMinds provider — OpenAI-compatible Chat Completions over HTTP/SSE.

Endpoint contract (see the provider documentation):
    POST {base}/chat/completions   Authorization: Bearer KEY
    GET  {base}/models             Authorization: Bearer KEY

The implementation reuses the transport/streaming shape of the existing
OpenRouter provider but keeps its own error mapping, its own credential entry
and a configurable base URL.  Nothing here touches Gemini or OpenRouter.
'''
from __future__ import annotations
import json
import threading
import urllib.error
import urllib.request
from .base_provider import (
    AIProviderError,
    BaseProvider,
    GenerationCancelled,
    ModelInfo,
    StreamCallback,
    call_with_retry,
    explain_http_error,
    parse_retry_after,
)
BASE_URL = "https://api.bluesminds.com/v1"
DEFAULT_MODEL = "deepseek-ai/deepseek-v4.1-flash"


class BluesMindsProvider(BaseProvider):
    name = "BluesMinds"
    #: Documented default endpoint (a user-supplied base URL overrides it).
    BASE_URL = BASE_URL
    #: The catalogue carries pricing, so the "free models only" filter applies.
    supports_free_models = True

    def __init__(self, api_key: str, model: str = DEFAULT_MODEL, base_url: str = ""):
        super().__init__(api_key, model, base_url)
        self.base_url = self.base_url or BASE_URL

    # ------------------------------------------------------------------
    # Errors — always keep the provider's own message (never the key).
    # ------------------------------------------------------------------
    @staticmethod
    def _provider_detail(body) -> str:
        '''Extract the provider message from an OpenAI-compatible error body.'''
        if not isinstance(body, dict):
            return ""
        error = body.get("error")
        if isinstance(error, dict):
            detail = str(error.get("message") or "")
            kind = error.get("type") or error.get("code")
            if kind and str(kind) not in detail:
                detail = f"{detail} ({kind})".strip()
            return detail
        if isinstance(error, str):
            return error
        return str(body.get("message") or "")

    @classmethod
    def _explain(cls, status: int, body, raw_text: str = "") -> AIProviderError:
        detail = cls._provider_detail(body) or (raw_text or "")[:300]
        lowered = detail.lower()
        if status == 400:
            if any(token in lowered for token in ("model", "unknown model", "does not exist", "not found")):
                return AIProviderError(
                    "BluesMinds does not recognise the selected model. Check the exact model ID "
                    "(Refresh Models lists the IDs this key may use)."
                    + (f" Details: {detail}" if detail else ""))
            if any(token in lowered for token in ("context", "token", "too long")):
                return AIProviderError(
                    "The prompt exceeds this model's context length. Reduce inspected project files "
                    "or select a model with a larger context."
                    + (f" Details: {detail}" if detail else ""))
        if status == 401:
            return AIProviderError(
                "BluesMinds rejected the API key (HTTP 401). Verify the key saved in AI Settings."
                + (f" Details: {detail}" if detail else ""))
        if status == 403:
            return AIProviderError(
                "BluesMinds refused the request (HTTP 403): the key is valid but lacks permission for this model."
                + (f" Details: {detail}" if detail else ""))
        if status == 402:
            return AIProviderError(
                "The BluesMinds account has insufficient credits. Top up the balance or use a cheaper model."
                + (f" Details: {detail}" if detail else ""))
        if status == 404:
            return AIProviderError(
                "BluesMinds endpoint or model not found (HTTP 404). Verify the base URL "
                f"({cls.BASE_URL}) and the model ID."
                + (f" Details: {detail}" if detail else ""))
        return explain_http_error(status, detail, label="BluesMinds")

    def _request(self, path: str, method: str = "GET", payload: dict | None = None):
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "application/json, text/event-stream",
            "User-Agent": "MotionForge-Studio/1.0",
        }
        data = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload).encode("utf-8")
        url = self.base_url + path
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            return urllib.request.urlopen(request, timeout=90)
        except urllib.error.HTTPError as exc:
            retry_after = parse_retry_after(getattr(exc, "headers", None))
            try:
                raw = exc.read().decode("utf-8", "replace")
            except Exception:
                raw = ""
            try:
                body = json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                body = {}
            err = self._explain(exc.code, body, raw)
            err.http_status = exc.code
            err.retry_after = retry_after
            err.retryable = exc.code in (408, 429, 500, 502, 503, 504)
            raise err from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise AIProviderError(
                f"{self.label if hasattr(self, 'label') else 'BluesMinds'} network error: "
                f"could not reach {self.base_url}. Check the connection or proxy. Details: {str(reason)[:250]}",
                retryable=True,
            ) from exc

    # ------------------------------------------------------------------
    # Model discovery (falls back to manual entry when it fails)
    # ------------------------------------------------------------------
    @staticmethod
    def _zero_price(value) -> bool:
        try:
            return float(value) == 0.0
        except (TypeError, ValueError):
            return False

    def list_models(self, free_only: bool = False) -> list[ModelInfo]:
        try:
            with self._request("/models") as response:
                data = json.load(response)
            entries = data.get("data") if isinstance(data, dict) else data
            models = []
            for model in entries or []:
                if not isinstance(model, dict):
                    continue
                model_id = str(model.get("id") or model.get("name") or "").strip()
                if not model_id:
                    continue
                pricing = model.get("pricing") or {}
                is_free = model_id.endswith(":free") or (
                    bool(pricing) and all(
                        self._zero_price(pricing.get(key)) for key in ("prompt", "completion")
                    )
                )
                if free_only and not is_free:
                    continue
                context = model.get("context_length") or model.get("context_window") or (
                    model.get("top_provider") or {}
                ).get("context_length")
                models.append(ModelInfo(model_id, str(model.get("name") or model_id), is_free, context))
            return sorted(models, key=lambda item: item.id.lower())
        except AIProviderError:
            raise
        except Exception as exc:
            raise AIProviderError(
                f"Could not discover BluesMinds models: {str(exc)[:250]}. "
                "You can still type a model ID manually."
            ) from exc

    def test_connection(self) -> str:
        try:
            models = self.list_models()
            available = {item.id for item in models}
            note = "" if self.model in available else f" · WARNING: '{self.model}' is not in this key's model list"
            return f"Connected to BluesMinds · {len(models)} model(s) available{note}"
        except AIProviderError:
            raise
        except Exception as exc:
            raise AIProviderError(f"BluesMinds connection test failed: {str(exc)[:250]}") from exc

    # ------------------------------------------------------------------
    # Streaming generation (OpenAI-compatible SSE)
    # ------------------------------------------------------------------
    def generate(self, system_prompt: str, user_prompt: str, on_chunk: StreamCallback = None,
                 cancel_event: threading.Event | None = None,
                 max_output_tokens: int | None = None, json_mode: bool = False) -> str:
        payload = {
            "model": self.model,
            "stream": True,
            "temperature": 0.35,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if max_output_tokens:
            payload["max_tokens"] = int(max_output_tokens)
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        def _once(current_payload: dict) -> str:
            parts: list[str] = []
            try:
                with self._request("/chat/completions", "POST", current_payload) as response:
                    for raw in response:
                        self.check_cancel(cancel_event)
                        line = raw.decode("utf-8", "replace").strip()
                        if not line or line.startswith(":") or not line.startswith("data:"):
                            continue
                        chunk = line[5:].strip()
                        if chunk == "[DONE]":
                            break
                        try:
                            event = json.loads(chunk)
                        except json.JSONDecodeError as exc:
                            raise AIProviderError(
                                "BluesMinds returned malformed streaming data (invalid JSON). "
                                f"Details: {chunk[:200]}",
                                retryable=not parts,
                            ) from exc
                        if not isinstance(event, dict):
                            continue
                        if event.get("error"):
                            error = event["error"] if isinstance(event["error"], dict) else {}
                            try:
                                code = int(error.get("code") or 500)
                            except (TypeError, ValueError):
                                code = 500
                            err = self._explain(code, event)
                            err.http_status = code
                            err.retryable = (not parts) and (code in (408, 429, 500, 502, 503, 504))
                            raise err
                        choices = event.get("choices") or []
                        if not choices or not isinstance(choices[0], dict):
                            continue
                        delta = choices[0].get("delta") or {}
                        text = delta.get("content")
                        if isinstance(text, list):
                            text = "".join(
                                part.get("text", "") for part in text if isinstance(part, dict)
                            )
                        if text:
                            parts.append(text)
                            if on_chunk:
                                on_chunk(text)
            except (AIProviderError, GenerationCancelled):
                raise
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                raise AIProviderError(
                    f"BluesMinds stream interrupted: {str(exc)[:250]}",
                    retryable=not parts,
                ) from exc
            result = "".join(parts).strip()
            if not result:
                raise AIProviderError(
                    "BluesMinds returned an empty response. Check the model ID, account credits "
                    "and whether the model supports chat completions.",
                    retryable=True,
                )
            return result

        def _with_fallback() -> str:
            try:
                return _once(payload)
            except AIProviderError as exc:
                if "response_format" in payload and exc.http_status == 400 and "response_format" in str(exc).lower():
                    fallback = dict(payload)
                    fallback.pop("response_format", None)
                    return _once(fallback)
                raise

        return call_with_retry(
            _with_fallback,
            max_retries=2,
            cancel_event=cancel_event,
            provider_label="BluesMinds",
            model=self.model,
        )
