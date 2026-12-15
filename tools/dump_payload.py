'''Write the exact JSON body MotionForge sends for a probe (for curl-based tracing).'''
from __future__ import annotations
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config.settings import AppSettings
from core.ai.effort import profile as effort_profile
from tools.latency_probe import build_prompts

settings = AppSettings.load()
spec, system_prompt, user_prompt = build_prompts(settings)
cfg = effort_profile(settings.ai_effort)
payload = {"model": settings.ai_model, "stream": True, "temperature": 0.35,
           "messages": [{"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt}],
           "provider": {"sort": "latency", "preferred_max_latency": 2},
           "max_tokens": cfg.max_output_tokens}
out = Path(sys.argv[1] if len(sys.argv) > 1 else "payload.json")
out.write_text(json.dumps(payload), encoding="utf-8")
print(f"wrote {out} ({out.stat().st_size} bytes, max_tokens={cfg.max_output_tokens})")
