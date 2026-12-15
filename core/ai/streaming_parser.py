'''SSE streaming parser for OpenAI-compatible chat completion streams.

Separated from the transport so the parsing rules (``data:`` lines, comments,
``[DONE]``, split chunks, malformed JSON) live in one testable place.

The parser is a pull-based state machine:

    parser = StreamingParser()
    for chunk in parser.iter_events(sse_event_lines):
        if chunk.error: ...
        if chunk.text: on_chunk(chunk.text)
'''
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Iterable, Iterator, List


class StreamingParseError(ValueError):
    '''The stream was not valid SSE / chat-completion JSON.'''


@dataclass(frozen=True)
class StreamEvent:
    text: str = ""
    done: bool = False
    error: dict | None = None
    finish_reason: str = ""


def iter_sse_data(lines: Iterable[bytes | str]) -> Iterator[str]:
    '''Yield one payload per SSE *event*.

    An event ends at a blank line (the SSE separator) or when the next
    ``data:`` line starts; ``[DONE]`` is always its own event, so a stream that
    omits the blank line between chunks is still parsed correctly.  Comments
    (``:``), ``event:``/``id:`` frames and blank lines are ignored.
    '''
    buffer: List[str] = []

    def flush() -> Iterator[str]:
        if buffer:
            payload = "\n".join(buffer)
            buffer.clear()
            yield payload

    for raw in lines:
        line = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
        line = line.rstrip("\r\n")
        if not line.strip():
            yield from flush()
            continue
        if line.startswith(":") or line.startswith("event:"):
            continue
        if line.startswith("id:") or line.startswith("retry:"):
            continue
        if line.startswith("data:"):
            value = line[5:].lstrip(" ")
            if value.strip() == "[DONE]":
                yield from flush()
                yield "[DONE]"
                continue
            if buffer:
                yield from flush()
            buffer.append(value)
            continue
        # Not SSE framing (providers streaming raw JSON lines): keep it.
        buffer.append(line)
    yield from flush()


class StreamingParser:
    '''Turn ``data:`` payloads into :class:`StreamEvent` values.'''

    def __init__(self, text_key: str = "content"):
        self.text_key = text_key

    # ------------------------------------------------------------------
    def parse_payload(self, payload: str) -> StreamEvent:
        payload = (payload or "").strip()
        if not payload:
            return StreamEvent()
        if payload == "[DONE]":
            return StreamEvent(done=True)
        try:
            event = json.loads(payload)
        except json.JSONDecodeError as exc:
            raise StreamingParseError(
                f"malformed streaming data (invalid JSON): {payload[:160]}"
            ) from exc
        if not isinstance(event, dict):
            return StreamEvent()
        if event.get("error"):
            error = event["error"]
            return StreamEvent(error=error if isinstance(error, dict) else {"message": str(error)})
        choices = event.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            return StreamEvent()
        choice = choices[0]
        delta = choice.get("delta")
        if not isinstance(delta, dict):
            delta = choice.get("message") if isinstance(choice.get("message"), dict) else {}
        text = delta.get(self.text_key, delta.get("content"))
        if isinstance(text, list):   # content-part arrays: [{"type":"text","text":...}]
            text = "".join(
                part.get("text", "") for part in text if isinstance(part, dict)
            )
        return StreamEvent(
            text=str(text or ""),
            finish_reason=str(choice.get("finish_reason") or ""),
        )

    def iter_events(self, lines: Iterable[bytes | str]) -> Iterator[StreamEvent]:
        for payload in iter_sse_data(lines):
            if payload.strip() == "[DONE]":
                yield StreamEvent(done=True)
                return
            yield self.parse_payload(payload)
