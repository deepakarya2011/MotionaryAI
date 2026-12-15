'''Trace the raw OpenRouter SSE timeline for the configured model (diagnostic).

Prints, with millisecond offsets from the request, every SSE line class:
comment/heartbeat (``:``), role-only chunk, reasoning delta, content delta,
finish.  Nothing is generated on disk.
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
system_prompt = "You are a helpful assistant. Answer in one short sentence."
user_prompt = "Say hello."


def trace(label: str, extra: dict) -> None:
    payload = {"model": settings.ai_model, "stream": True,
               "messages": [{"role": "system", "content": system_prompt},
                            {"role": "user", "content": user_prompt}]}
    payload.update(extra)
    request = urllib.request.Request(
        "https://openrouter.ai/api/v1/chat/completions",
        data=json.dumps(payload).encode(), method="POST",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                 "Accept": "text/event-stream", "User-Agent": "MotionForge-Studio/1.0"})
    t0 = time.perf_counter()
    print(f"[{label}] payload={ {k: v for k, v in extra.items()} }", flush=True)
    try:
        with urllib.request.urlopen(request, timeout=90) as response:
            print(f"[{label}] HTTP {response.status} +{(time.perf_counter()-t0)*1000:.0f}ms "
                  f"gen={response.headers.get('X-Generation-Id')}", flush=True)
            for raw in response:
                ms = (time.perf_counter() - t0) * 1000
                line = raw.decode("utf-8", "replace").rstrip()
                if not line:
                    continue
                if not line.startswith("data:"):
                    print(f"[{label}] +{ms:.0f}ms FRAME {line[:80]!r}", flush=True)
                    continue
                body = line[5:].strip()
                if body == "[DONE]":
                    print(f"[{label}] +{ms:.0f}ms [DONE]", flush=True)
                    break
                event = json.loads(body)
                choice = (event.get("choices") or [{}])[0]
                delta = choice.get("delta") or {}
                reasoning = delta.get("reasoning") or delta.get("reasoning_content") or ""
                content = delta.get("content") or ""
                detail = []
                if delta.get("role"):
                    detail.append(f"role={delta['role']}")
                if reasoning:
                    detail.append(f"reasoning+{len(reasoning)}")
                if content:
                    detail.append(f"content+{len(content)}")
                if choice.get("finish_reason"):
                    detail.append(f"finish={choice['finish_reason']}")
                if event.get("usage"):
                    detail.append(f"usage={event['usage']}")
                print(f"[{label}] +{ms:.0f}ms {', '.join(detail) or 'empty chunk'}", flush=True)
    except Exception as exc:
        print(f"[{label}] +{(time.perf_counter()-t0)*1000:.0f}ms FAILED {type(exc).__name__}: {exc}", flush=True)
    print("", flush=True)


if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
trace("plain", {})
trace("latency+low reasoning", {"provider": {"sort": "latency"}, "reasoning_effort": "low"})
