'''End-to-end latency of the REAL MotionForge generation path (OpenRouter).

Runs the actual AIGenerationWorker.eventLoop-equivalent stages in-process:
prompt build -> worker._generate (real provider, real streaming) -> parse ->
validate -> write.  Timings are the worker's own marks.  Writes one throwaway
project folder (deleted afterwards).
'''
from __future__ import annotations
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config.settings import AppSettings
from core.ai_manager import AIManager, DEFAULT_MODELS
from tools.latency_probe import build_prompts
from workers.ai_generation_worker import AIGenerationWorker


def main() -> int:
    settings = AppSettings.load()
    provider = settings.ai_provider or "Gemini"
    model = settings.ai_model or DEFAULT_MODELS[provider]
    spec, system_prompt, user_prompt = build_prompts(settings)

    phases, chunks, progress = [], [], []
    tmp = Path(tempfile.mkdtemp(prefix="mf_latency_"))
    worker = AIGenerationWorker(
        AIManager(), provider, model, system_prompt, user_prompt,
        parent_folder=tmp, project_name="LatencyProbe", api_key=AIManager.get_api_key(provider),
        stream=True, rules_spec=spec, rules_enabled=bool(settings.motion_rules_enabled))
    worker.phase.connect(lambda *a: phases.append((a[0], time.perf_counter() - worker._started_at)))
    worker.chunk.connect(chunks.append)
    worker.progress.connect(progress.append)
    errors = []
    worker.error.connect(errors.append)

    print(f"provider={provider} model={model} effort={settings.ai_effort}", flush=True)
    worker.phase.connect(lambda name, *rest: print(
        f"  [live] phase={name} +{(time.perf_counter() - worker._started_at) * 1000:.0f}ms", flush=True))
    worker.progress.connect(lambda message: print(
        f"  [live] status +{(time.perf_counter() - worker._started_at) * 1000:.0f}ms: {message}",
        flush=True))
    try:
        worker.run()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if errors:
        print("ERROR:", *errors, sep="\n  ", flush=True)
    print("phases:", ", ".join(f"{name}@+{offset*1000:.0f}ms" for name, offset in phases), flush=True)
    print(f"chunks={len(chunks)} streamed chars={sum(len(c) for c in chunks)}", flush=True)
    print(worker.timing_report(), flush=True)
    print("scene parse:", worker._elapsed_ms("scene_parsed", "scene_parsing"), "ms |",
          "validation:", worker._elapsed_ms("scene_validated", "scene_validation"), "ms", flush=True)
    for line in progress:
        print("  progress:", line, flush=True)
    return 0


if __name__ == "__main__":
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
