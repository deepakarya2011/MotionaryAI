'''OpenRouter Chat Completions provider using authenticated HTTP/SSE.'''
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
BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_MODEL = "openai/gpt-4o-mini"
#: Kept deliberately low (not removed): enough for scene planning, but it stops a
#: reasoning model from consuming the entire output budget before writing the JSON.
REASONING_EFFORT = "low"
class OpenRouterProvider(BaseProvider):
    name = "OpenRouter"
    #: None = not looked up yet; [] = unknown/single provider.
    _endpoint_cache: list | None = None
    def _request(self, path: str, method: str = "GET", payload: dict | None = None):
        headers = {"Authorization": f"Bearer {self.api_key}", "Accept": "application/json, text/event-stream",
                   "User-Agent": "MotionForge-Studio/1.0"}
        data = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(BASE_URL + path, data=data, headers=headers, method=method)
        try:
            return urllib.request.urlopen(request, timeout=90)
        except urllib.error.HTTPError as exc:
            retry_after = parse_retry_after(getattr(exc, "headers", None))
            try:
                body = json.loads(exc.read().decode("utf-8", "replace"))
                error = body.get("error") or {}
                detail = error.get("message", "")
                metadata = error.get("metadata") or {}
                if metadata.get("error_type"):
                    detail += f" ({metadata['error_type']})"
                if exc.code == 400 and any(token in detail.lower() for token in ("context", "token", "too long")):
                    raise AIProviderError("The prompt exceeds this model's context length. Reduce inspected project files or select a model with a larger context.") from exc
                if exc.code == 404:
                    raise AIProviderError("OpenRouter model unavailable. Check the exact model ID; no model was substituted.") from exc
            except AIProviderError:
                raise
            except Exception:
                detail = ""
            raise explain_http_error(exc.code, detail, label="OpenRouter", retry_after=retry_after) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise AIProviderError(f"OpenRouter network error: {str(exc)[:250]}", retryable=True) from exc
    def test_connection(self) -> str:
        try:
            with self._request("/key") as response:
                data = json.load(response).get("data", {})
            limit = data.get("limit")
            usage = data.get("usage")
            detail = f" · usage ${usage:.4f}" if isinstance(usage, (int, float)) else ""
            if isinstance(limit, (int, float)):
                detail += f" / limit ${limit:.2f}"
            return f"Connected to OpenRouter{detail}"
        except AIProviderError:
            raise
        except Exception as exc:
            raise AIProviderError(f"Could not read OpenRouter key status: {str(exc)[:250]}") from exc
    @staticmethod
    def _zero_price(value) -> bool:
        try:
            return float(value) == 0.0
        except (TypeError, ValueError):
            return False
    def list_models(self, free_only: bool = False) -> list[ModelInfo]:
        try:
            request = urllib.request.Request(BASE_URL + "/models", headers={"User-Agent": "MotionForge-Studio/1.0"})
            with urllib.request.urlopen(request, timeout=40) as response:
                data = json.load(response).get("data", [])
            models = []
            for model in data:
                model_id = str(model.get("id", ""))
                pricing = model.get("pricing") or {}
                is_free = model_id.endswith(":free") or all(
                    self._zero_price(pricing.get(key)) for key in ("prompt", "completion")
                )
                if model_id and (not free_only or is_free):
                    models.append(ModelInfo(model_id, str(model.get("name") or model_id),
                                            is_free, model.get("context_length")))
            return sorted(models, key=lambda model: (not model.free, model.name.lower()))
        except urllib.error.HTTPError as exc:
            raise explain_http_error(exc.code, "Could not load the public model catalogue.") from exc
        except Exception as exc:
            raise AIProviderError(f"Could not discover OpenRouter models: {str(exc)[:250]}") from exc
    def generate(self, system_prompt: str, user_prompt: str, on_chunk: StreamCallback = None,
                 cancel_event: threading.Event | None = None,
                 max_output_tokens: int | None = None, effort: str = "",
                 on_thinking: StreamCallback = None, json_mode: bool = False) -> str:
        # The effort profile's output budget was previously dropped (the manager
        # only forwards arguments the signature declares), so the request ran with
        # no max_tokens at all.
        supported = self._supported_parameters()
        payload = {"model": self.model, "stream": True, "temperature": 0.35,
                   "messages": [{"role": "system", "content": system_prompt},
                                {"role": "user", "content": user_prompt}]}
        if self._has_multiple_endpoints():
            payload["provider"] = {"sort": "latency"}
        if "reasoning_effort" in supported:
            payload["reasoning_effort"] = REASONING_EFFORT
        if json_mode and "response_format" in supported:
            payload["response_format"] = {"type": "json_object"}
        if max_output_tokens:
            payload["max_tokens"] = int(max_output_tokens)

        def _once() -> str:
            parts = []
            try:
                with self._request("/chat/completions", "POST", payload) as response:
                    for raw in response:
                        self.check_cancel(cancel_event)
                        line = raw.decode("utf-8", "replace").strip()
                        if not line or line.startswith(":") or not line.startswith("data:"):
                            continue
                        content = line[5:].strip()
                        if content == "[DONE]":
                            break
                        try:
                            event = json.loads(content)
                        except json.JSONDecodeError as exc:
                            raise AIProviderError(
                                "OpenRouter returned malformed streaming data.",
                                retryable=not parts,
                            ) from exc
                        if event.get("error"):
                            error = event["error"]
                            metadata = error.get("metadata") or {}
                            err = explain_http_error(
                                int(error.get("code", 500)),
                                str(error.get("message") or metadata.get("error_type") or ""),
                                label="OpenRouter",
                            )
                            if parts:
                                err.retryable = False
                            raise err
                        choices = event.get("choices") or []
                        if choices:
                            delta = choices[0].get("delta") or {}
                            thinking = delta.get("reasoning") or delta.get("reasoning_content") or ""
                            if thinking and on_thinking:
                                on_thinking(thinking)
                            text = delta.get("content") or ""
                            if isinstance(text, list):
                                text = "".join(p.get("text", "") for p in text if isinstance(p, dict))
                            if text:
                                parts.append(text)
                                if on_chunk:
                                    on_chunk(text)
            except (AIProviderError, GenerationCancelled):
                raise
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                raise AIProviderError(
                    f"OpenRouter stream interrupted: {str(exc)[:250]}",
                    retryable=not parts,
                ) from exc
            result = "".join(parts).strip()
            if not result:
                raise AIProviderError(
                    "OpenRouter returned an empty response. Check the model and credits.",
                    retryable=True,
                )
            return result

        return call_with_retry(
            _once,
            max_retries=2,
            cancel_event=cancel_event,
            provider_label="OpenRouter",
            model=self.model,
        )

    def _has_multiple_endpoints(self) -> bool:
        '''True when this model is served by 2+ providers (latency sort applies).

        An unknown answer is treated as "single" so the request stays exactly as it
        was for every model whose routing cannot be improved by a preference.  Only a
        definitive answer is cached, so a transient network failure never disables
        routing for the rest of the session.
        '''
        return len(self._endpoints() or []) > 1

    def _supported_parameters(self) -> set:
        '''Model parameters OpenRouter reports as supported (empty when unknown).'''
        params = set()
        for endpoint in self._endpoints() or []:
            params.update(endpoint.get("supported_parameters") or [])
        return params

    def _endpoints(self) -> list | None:
        '''``/models/{id}/endpoints`` list, or None when it could not be read.'''
        if self._endpoint_cache is None:
            import urllib.parse
            try:
                path = "/models/" + urllib.parse.quote(self.model, safe="/:@")
                request = urllib.request.Request(
                    BASE_URL + path + "/endpoints", headers={"User-Agent": "MotionForge-Studio/1.0"})
                with urllib.request.urlopen(request, timeout=15) as response:
                    data = (json.load(response).get("data") or {}).get("endpoints")
                self._endpoint_cache = data if isinstance(data, list) else None
            except Exception:
                return None      # unknown: behave exactly like the previous request
        return self._endpoint_cache
