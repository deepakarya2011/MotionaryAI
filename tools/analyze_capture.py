'''Quantify the real OpenRouter stream captured earlier (mf_sse2.log).

Answers, from the actual bytes: when did the stream start, how much of the
wall-clock went to content-free reasoning, and what happened to the answer.
'''
from __future__ import annotations
import json
import os
import sys
from pathlib import Path

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

LOG = Path(os.environ.get("TEMP", ".")) / "mf_sse2.log"
if not LOG.is_file():
    raise SystemExit(f"missing {LOG}")

rows = [line for line in LOG.read_text(encoding="utf-8", errors="replace").splitlines()
        if line.startswith("data:")]
reasoning = content = 0
reason_chunks = content_chunks = 0
first_reason = first_content = None
finish = ""
for index, line in enumerate(rows):
    body = line[5:].strip()
    if body == "[DONE]":
        break
    event = json.loads(body)
    choice = (event.get("choices") or [{}])[0]
    delta = choice.get("delta") or {}
    if delta.get("reasoning"):
        reason_chunks += 1
        reasoning += len(delta["reasoning"])
        first_reason = first_reason if first_reason is not None else index
    if delta.get("content"):
        content_chunks += 1
        content += len(delta["content"])
        first_content = first_content if first_content is not None else index
    finish = choice.get("finish_reason") or finish

print(f"captured SSE data events: {len(rows)}")
print(f"reasoning: {reason_chunks} chunks / {reasoning:,} chars (first at event #{first_reason})")
print(f"content  : {content_chunks} chunks / {content:,} chars (first at event #{first_content})")
print(f"finish_reason: {finish!r}")
print()
if first_content is None:
    print("=> No answer text was ever emitted: the model spent the whole budget")
    print("   thinking and the client received ONLY content-free reasoning chunks.")
    print("   MotionForge parsed that stream as text and produced no project.")
else:
    share = first_content / max(1, len(rows))
    print(f"=> The answer started only after {share:.0%} of the stream.")
