'''Measure time-to-completion for the SAME model with different reasoning settings.

This is diagnostic: it sends a 2-sentence prompt and asks for one short answer,
so it does NOT generate a project.  It shows whether the model's private
"reasoning" phase is what delays the user-visible answer.
'''
from __future__ import annotations
import json
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config.settings import AppSettings
from core.ai_manager import AIManager

settings = AppSettings.load()
key = AIManager.get_api_key("OpenRouter")
messages = [{"role": "system", "content": "Answer with one short sentence."},
            {"role": "user", "content": "Name the primary colour in a rainbow."}]


def run(label: str, extra: dict) -> None:
    payload = {"model": settings.ai_model, "stream": True, "messages": messages,
               "max_tokens": 100, "provider": {"sort": "latency", "preferred_max_latency": 2}}
    payload.update(extra)
    request = urllib.request.Request(
        "https://openrouter.ai/api/v1/chat/completions",
        data=json.dumps(payload).encode(), method="POST",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                 "Accept": "text/event-stream"})
    t0 = time.perf_counter()
    first_any = first_content = None
    reasoning = content = 0
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            for raw in response:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                body = line[5:].strip()
                if body == "[DONE]":
                    break
                event = json.loads(body)
                if event.get("error"):
                    print(f"{label}: HTTP error event {event['error'].get('code')}", flush=True)
                    return
                delta = ((event.get("choices") or [{}])[0].get("delta")) or {}
                if first_any is None and (delta.get("reasoning") or delta.get("content")):
                    first_any = time.perf_counter()
                reasoning += len(delta.get("reasoning") or "")
                text = delta.get("content") or ""
                content += len(text)
                if text and first_content is None:
                    first_content = time.perf_counter()
        end = time.perf_counter()

        def stamp(t):
            return "n/a" if t is None else f"{(t - t0):.1f}s"

        print(f"{label}: first_any={stamp(first_any)} first_content={stamp(first_content)} "
              f"total={end - t0:.1f}s reasoning_chars={reasoning} content_chars={content}", flush=True)
    except Exception as exc:
        print(f"{label}: FAILED after {time.perf_counter() - t0:.1f}s {type(exc).__name__}: {str(exc)[:160]}",
              flush=True)


run("default                ", {})
run("reasoning_effort=low   ", {"reasoning_effort": "low"})
run("reasoning exclude      ", {"reasoning": {"exclude": True}})
