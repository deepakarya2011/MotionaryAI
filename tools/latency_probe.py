'''Measure provider start-up latency stage by stage (read-only diagnostic).

Runs the *real* MotionForge prompt pipeline for the saved provider/model and
prints the wall-clock time of each stage:

    prompt build -> API request opened -> first token -> full response

Nothing is written to disk and no project is generated, so it is safe to run
repeatedly.  Usage:

    python tools/latency_probe.py [--provider OpenRouter] [--runs 1]
'''
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config.settings import AppSettings                       # noqa: E402
from core.ai_manager import AIManager, DEFAULT_MODELS          # noqa: E402
from core.ai.prompt_manager import build_system_prompt, build_user_prompt  # noqa: E402
from core.ai.style_presets import build_generation_spec        # noqa: E402
from core.ai.effort import profile as effort_profile           # noqa: E402

PROMPT = ("Create a premium cinematic product launch with glowing particles, camera movement "
          "and typography. Duration 15 seconds.")


def build_prompts(settings):
    rules_spec = build_generation_spec(settings)
    system_prompt = build_system_prompt(rules_spec, rules_enabled=bool(settings.motion_rules_enabled))
    user_prompt = build_user_prompt(PROMPT, "", [], mode="generate", rules_spec=rules_spec,
                                    rules_enabled=bool(settings.motion_rules_enabled),
                                    technical_output={"width": 1920, "height": 1080,
                                                      "duration": 15.0, "fps": 30})
    return rules_spec, system_prompt, user_prompt


def run_once(provider: str, model: str, settings) -> dict:
    t0 = time.perf_counter()
    rules_spec, system_prompt, user_prompt = build_prompts(settings)
    t_prompt = time.perf_counter()
    api = AIManager().create_provider(provider, model)
    t_provider = time.perf_counter()

    marks = {"first_token": None, "chars": 0, "events": 0, "reasoning": 0}

    def on_chunk(text):
        marks["chars"] += len(text)
        if marks["first_token"] is None:
            marks["first_token"] = time.perf_counter()

    original_request = getattr(api, "_request", None)
    t_open = {}

    if original_request is not None:
        def timed_request(*args, **kwargs):
            t_open["request"] = time.perf_counter()
            response = original_request(*args, **kwargs)
            t_open["opened"] = time.perf_counter()
            return response
        api._request = timed_request

    cfg = effort_profile(getattr(settings, "ai_effort", "Medium"))
    try:
        raw = api.generate(system_prompt, user_prompt, on_chunk=on_chunk,
                           max_output_tokens=cfg.max_output_tokens, effort=cfg.label)
    except Exception as exc:
        elapsed = (time.perf_counter() - t_open.get("request", t0)) * 1000
        print(f"  FAILED after {elapsed:.0f}ms after request: {type(exc).__name__}: {exc}", flush=True)
        raise
    t_done = time.perf_counter()

    def ms(a, b):
        return None if a is None or b is None else round((b - a) * 1000)

    return {
        "provider": provider,
        "model": model,
        "prompt_chars": len(system_prompt) + len(user_prompt),
        "prompt_build_ms": ms(t0, t_prompt),
        "provider_construct_ms": ms(t_prompt, t_provider),
        "api_request_open_ms": ms(t_open.get("request", t_provider), t_open.get("opened")),
        "first_token_after_request_ms": ms(t_open.get("opened"), marks["first_token"]),
        "total_to_first_token_ms": ms(t0, marks["first_token"]),
        "stream_duration_ms": ms(marks["first_token"], t_done),
        "total_ms": ms(t0, t_done),
        "response_chars": len(raw),
        "response_tokens_est": marks["chars"],
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--provider", default="")
    parser.add_argument("--model", default="")
    parser.add_argument("--runs", type=int, default=1)
    args = parser.parse_args()
    settings = AppSettings.load()
    provider = args.provider or settings.ai_provider or "Gemini"
    model = args.model or settings.ai_model or DEFAULT_MODELS[provider]
    print(f"provider={provider} model={model} effort={settings.ai_effort} "
          f"streaming={settings.ai_streaming}")
    for index in range(max(1, args.runs)):
        try:
            result = run_once(provider, model, settings)
        except Exception as exc:
            print(f"run {index + 1}: FAILED after measurement start: {type(exc).__name__}: {exc}")
            continue
        print(f"run {index + 1}: " + "  ".join(f"{k}={v}" for k, v in result.items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
