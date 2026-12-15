'''Shared provider interfaces and safe, user-facing API errors.'''
from __future__ import annotations
import os
import random
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional, TypeVar

from config.settings import settings_dir
from utils.logger import get_logger

log = get_logger("ai")
_T = TypeVar("_T")


class AIProviderError(RuntimeError):
    '''Provider failure with a non-secret, user-facing explanation.'''

    def __init__(
        self,
        message: str,
        *,
        http_status: Optional[int] = None,
        retry_after: Optional[float] = None,
        retryable: bool = False,
        truncated: bool = False,
    ):
        super().__init__(message)
        self.http_status = http_status
        self.retry_after = retry_after
        self.retryable = bool(retryable)
        self.truncated = bool(truncated)


class GenerationCancelled(AIProviderError):
    pass
@dataclass(frozen=True)
class ModelInfo:
    id: str
    name: str
    free: bool = False
    context_length: Optional[int] = None
StreamCallback = Optional[Callable[[str], None]]

class BaseProvider:
    name = "base"

    #: True when the provider can list which of its models are free to use.
    supports_free_models = False

    def __init__(self, api_key: str, model: str, base_url: str = ""):
        if not api_key or not api_key.strip():
            raise AIProviderError(f"Enter your {self.name} API key in AI Settings.")
        if not model or not model.strip():
            raise AIProviderError("Select or enter a model in AI Settings.")
        self.api_key = api_key.strip()
        self.model = model.strip()
        # Only used by providers that accept a user-supplied endpoint
        # (BluesMinds). Empty means "use the provider's built-in URL".
        self.base_url = (base_url or "").strip().rstrip("/")

    def generate(self, system_prompt: str, user_prompt: str,
                 on_chunk: StreamCallback = None,
                 cancel_event: Optional[threading.Event] = None,
                 images: Optional[list] = None,
                 max_output_tokens: Optional[int] = None,
                 effort: str = "") -> str:
        raise NotImplementedError
    #: True when the provider can read images (reference style analysis).
    supports_images = False
    def list_models(self, free_only: bool = False) -> list[ModelInfo]:
        raise NotImplementedError
    def test_connection(self) -> str:
        raise NotImplementedError
    @staticmethod
    def check_cancel(cancel_event: Optional[threading.Event]) -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise GenerationCancelled("Generation cancelled.")


def explain_http_error(
    status: int,
    detail: str,
    label: str = "provider",
    retry_after: Optional[float] = None,
) -> AIProviderError:
    '''Map common API statuses while avoiding disclosure of request credentials.

    ``detail`` is the provider's own error message and is always appended so the
    original reason (invalid key, permission, quota, model unavailable) survives.
    ``label`` names the provider that actually failed; a fallback message must
    never claim an unrelated service or an exhausted model pool.'''
    messages = {
        400: f"The {label} rejected the request. Check the selected model and prompt.",
        401: f"Invalid or expired {label} API key. Check the key in AI Settings.",
        402: f"The {label} account has insufficient credits. Check your billing balance.",
        403: f"The {label} request is forbidden. Check the key's permissions and quota project.",
        404: f"The selected {label} model or endpoint was not found. Verify the exact model ID in AI Settings.",
        408: f"The {label} request timed out. Retry when the service is available.",
        413: f"The request is too large for this {label} model. Reduce project context and retry.",
        429: f"Rate limit or quota reached at {label}. Wait before retrying.",
        502: f"{label} could not complete the request (bad gateway). This is a temporary {label} service error — retry later.",
        503: f"The {label} model is temporarily unavailable (service busy or overloaded). Retry later or choose another model.",
        504: f"{label} gateway timed out (HTTP 504). Retry later.",
    }
    message = messages.get(status, f"{label} request failed (HTTP {status}).")
    if status >= 500 and status not in (502, 503, 504):
        message = f"{label} server error (HTTP {status}). Retry later."
    suffix = f" Details: {detail[:300]}" if detail else ""
    retryable = status in (408, 429, 500, 502, 503, 504)
    return AIProviderError(
        message + suffix,
        http_status=status,
        retry_after=retry_after,
        retryable=retryable,
    )


def parse_retry_after(headers) -> Optional[float]:
    """Parse numeric ``Retry-After`` seconds from an HTTP header mapping."""
    if not headers:
        return None
    raw = headers.get("Retry-After") if hasattr(headers, "get") else None
    if not raw:
        return None
    try:
        seconds = float(str(raw).strip())
        if 0.0 <= seconds <= 120.0:
            return seconds
    except (TypeError, ValueError):
        return None
    return None


def _sleep_cancelable(seconds: float, cancel_event: Optional[threading.Event]) -> None:
    if seconds <= 0:
        return
    if cancel_event is not None:
        if cancel_event.wait(seconds):
            raise GenerationCancelled("Generation cancelled.")
    else:
        time.sleep(seconds)


def call_with_retry(
    fn: Callable[[], _T],
    *,
    max_retries: int = 2,
    cancel_event: Optional[threading.Event] = None,
    base_delay: float = 1.5,
    max_delay: float = 18.0,
    provider_label: str = "provider",
    model: str = "",
) -> _T:
    """Invoke ``fn`` with bounded retries for transient/rate-limit errors only.

    Never retries user cancellation or permanent auth/billing/bad-request errors
    (400/401/402/403/404/413).
    """
    attempts = max(1, int(max_retries) + 1)
    last_exc: Optional[AIProviderError] = None
    for attempt in range(attempts):
        BaseProvider.check_cancel(cancel_event)
        started = time.perf_counter()
        try:
            result = fn()
            elapsed_ms = int(round((time.perf_counter() - started) * 1000))
            log.info("AI %s (%s) succeeded in %dms (attempt %d/%d)",
                     provider_label, model or "-", elapsed_ms, attempt + 1, attempts)
            return result
        except GenerationCancelled:
            raise
        except AIProviderError as exc:
            elapsed_ms = int(round((time.perf_counter() - started) * 1000))
            last_exc = exc
            if not getattr(exc, "retryable", False) or attempt + 1 >= attempts:
                log.warning(
                    "AI %s (%s) failed after %dms (attempt %d/%d, retryable=%s, status=%s): %s",
                    provider_label, model or "-", elapsed_ms, attempt + 1, attempts,
                    getattr(exc, "retryable", False), getattr(exc, "http_status", None), exc,
                )
                raise
            delay = exc.retry_after if isinstance(exc.retry_after, (int, float)) else (base_delay * (2 ** attempt))
            delay = min(max_delay, max(0.35, float(delay)) + random.uniform(0.05, 0.45))
            log.warning(
                "AI %s (%s) transient failure (status=%s) after %dms; retrying in %.2fs (%d/%d): %s",
                provider_label, model or "-", getattr(exc, "http_status", None),
                elapsed_ms, delay, attempt + 2, attempts, exc,
            )
            _sleep_cancelable(delay, cancel_event)
    assert last_exc is not None
    raise last_exc


def save_raw_diagnostic(
    provider: str,
    model: str,
    stage: str,
    raw_text: str,
    error_detail: str = "",
    max_files: int = 30,
) -> Optional[Path]:
    """Persist raw AI response in UTF-8 diagnostics dir without stripping Unicode."""
    try:
        diag_dir = settings_dir() / "diagnostics"
        diag_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        safe_stage = re.sub(r"[^\w\-]+", "_", stage or "ai")[:32]
        path = diag_dir / f"{stamp}_{safe_stage}.txt"
        header = (
            f"provider: {provider}\n"
            f"model: {model}\n"
            f"stage: {stage}\n"
            f"pid: {os.getpid()}\n"
            f"error: {error_detail}\n"
            f"raw_length: {len(raw_text or '')}\n"
            f"{'=' * 60}\n"
        )
        path.write_text(header + (raw_text or ""), encoding="utf-8", newline="\n")
        existing = sorted(diag_dir.glob("*.txt"))
        for old in existing[:-max_files]:
            old.unlink(missing_ok=True)
        return path
    except Exception:
        return None
