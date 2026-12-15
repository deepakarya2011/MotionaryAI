'''AI generation effort profiles — one central configuration, no scattered numbers.

The effort level is a *real* generation parameter: it sizes the output budget,
the planning stages, how detailed the rules specification is, and (when the
selected model exposes a native reasoning-effort control) maps to that control.

Native reasoning effort
-----------------------
* Gemini — ``ThinkingConfig(thinking_budget=<tokens>)`` is sent only when the
  selected model is a thinking model (``gemini-2.5-pro``); other models reject
  thinking config, so nothing is sent for them.
* OpenAI-compatible providers — ``reasoning_effort`` ("low"|"medium"|"high") is
  only sent when the provider config enables it *and* the model name suggests a
  reasoning family (o1/o3/o4/gpt-5/reasoner/deepseek-r1).  "Max" maps to "high",
  the top of the documented scale.
* Providers without native support get the internal strategy: budget + stages.
'''
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional

EFFORT_ORDER = ("Low", "Medium", "High", "Max")

#: Model name fragments that indicate a reasoning-capable model.
REASONING_MODEL_HINTS = ("gemini-2.5-pro", "gemini-3", "o1", "o3", "o4", "gpt-5",
                         "reasoner", "deepseek-r1", "thinking", "qwq")


@dataclass(frozen=True)
class EffortProfile:
    key: str
    label: str
    description: str
    max_output_tokens: int      # provider output budget
    planning_stages: int        # how many refinement stages are allowed
    spec_detail: str            # "concise" | "standard" | "detailed" | "exhaustive"
    scene_limit_hint: int       # how many scenes a plan may treat individually
    validation_depth: str       # "basic" | "rules" | "rules+palette" | "full"
    temperature: float
    native_reasoning: Optional[str]   # low/medium/high for OpenAI-style, None = no parameter
    gemini_thinking_budget: Optional[int]

    def summary(self) -> str:
        return (f"{self.label}: {self.planning_stages} planning stage(s), "
                f"{self.spec_detail} specification, {self.max_output_tokens:,} output tokens")


EFFORT_PROFILES: Dict[str, EffortProfile] = {
    "Low": EffortProfile(
        key="Low", label="Low",
        description="Fastest draft — simple scene plan, basic animation detail, fewer decorative elements.",
        max_output_tokens=8000, planning_stages=1, spec_detail="concise", scene_limit_hint=5,
        validation_depth="basic", temperature=0.45, native_reasoning="low", gemini_thinking_budget=None),
    "Medium": EffortProfile(
        key="Medium", label="Medium",
        description="Balanced — better scene structure, more detailed animation planning, improved transitions.",
        max_output_tokens=16000, planning_stages=2, spec_detail="standard", scene_limit_hint=8,
        validation_depth="rules", temperature=0.35, native_reasoning="medium", gemini_thinking_budget=None),
    "High": EffortProfile(
        key="High", label="High",
        description="Polished — detailed timing, easing, transitions, stronger reference-style consistency.",
        max_output_tokens=24000, planning_stages=3, spec_detail="detailed", scene_limit_hint=12,
        validation_depth="rules+palette", temperature=0.3, native_reasoning="high",
        gemini_thinking_budget=4096),
    "Max": EffortProfile(
        key="Max", label="Max",
        description="Highest effort the model supports — scene-by-scene composition and motion sequencing "
                    "with one controlled correction pass. Never unlimited retries.",
        max_output_tokens=32000, planning_stages=4, spec_detail="exhaustive", scene_limit_hint=16,
        validation_depth="full", temperature=0.25, native_reasoning="high",
        gemini_thinking_budget=8192),
}

DEFAULT_EFFORT = "Medium"


def profile(name: str) -> EffortProfile:
    '''Profile for a stored effort name (unknown values fall back to Medium).'''
    return EFFORT_PROFILES.get(str(name or "").strip(), EFFORT_PROFILES[DEFAULT_EFFORT])


def is_reasoning_model(model: str) -> bool:
    lowered = (model or "").lower()
    return any(hint in lowered for hint in REASONING_MODEL_HINTS)


def native_reasoning_effort(effort: str, model: str, provider_allows: bool) -> Optional[str]:
    '''OpenAI-style ``reasoning_effort`` only when it is genuinely supported.'''
    if not provider_allows or not is_reasoning_model(model):
        return None
    return profile(effort).native_reasoning


def gemini_thinking_budget(effort: str, model: str) -> Optional[int]:
    '''Gemini thinking budget only for thinking-capable models.'''
    if not is_reasoning_model(model):
        return None
    return profile(effort).gemini_thinking_budget


def planning_script(effort: str, scene_count: int = 6) -> List[str]:
    '''The concrete stages a generation runs at this effort level.

    Stage 0 always delivers the finished project.  Extra stages are the
    controlled refinement stages: the same prompt plus a strict instruction to
    refine without changing the canvas or the palette, capped by
    ``planning_stages`` (Max = 4 stages total, i.e. 3 refinements).
    '''
    profile_ = profile(effort)
    stages = ["outline"]
    if profile_.planning_stages >= 2:
        stages.append("structure")
    if profile_.planning_stages >= 3 and scene_count > 1:
        stages.append("timing")
    if profile_.planning_stages >= 4:
        stages.append("polish")
    return stages[: profile_.planning_stages]
