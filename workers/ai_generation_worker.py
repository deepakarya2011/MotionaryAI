'''Background cancellable worker for provider requests, validation and project writes.'''
from __future__ import annotations
import threading
import time
from PySide6.QtCore import QThread, Signal
from core.ai_manager import AIManager
from core.ai.base_provider import AIProviderError, save_raw_diagnostic
from core.ai.code_generator import parse_response
from core.ai.project_generator import copy_project_assets, write_modified_version, write_project
from core.ai.project_validator import validate_project
from core.ai.effort import profile as effort_profile
from core.ai.prompt_manager import build_refine_prompt
from utils.logger import get_logger

log = get_logger("ai.worker")

# A single controlled correction pass — never an endless regeneration loop.
MAX_CORRECTION_PASSES = 1


class AIGenerationWorker(QThread):
    progress = Signal(str)
    chunk = Signal(str)
    #: Provider-facing status: "request", "first_token", "complete" (UI text is
    #: derived there; this signal never carries prompt or response content).
    phase = Signal(str, float, int)
    result = Signal(str, object, str, object)  # folder, validation warnings, summary, generated files
    error = Signal(str)
    cancelled = Signal()
    rules_summary = Signal(str)               # "Rules Applied" lines
    def __init__(self, manager: AIManager, provider: str, model: str, system_prompt: str,
                 user_prompt: str, parent_folder, project_name: str = "AI Motion",
                 existing_root=None, api_key: str | None = None, parent=None, base_url: str = "",
                 stream: bool = True, rules_spec=None, rules_enabled: bool | None = None,
                 editable_scene_objects: bool = False, technical: dict | None = None,
                 current_document: dict | None = None,
                 editable_prompts: tuple | None = None,
                 asset_registry=None):
        super().__init__(parent)
        self.manager, self.provider, self.model = manager, provider, model
        self.system_prompt, self.user_prompt = system_prompt, user_prompt
        self.parent_folder, self.project_name = parent_folder, project_name
        self.existing_root, self.api_key = existing_root, api_key
        self.base_url = base_url
        self.stream = stream
        self.rules_spec = rules_spec
        self.rules_enabled = bool(rules_spec is not None) if rules_enabled is None else bool(rules_enabled)
        #: Editable Scene Objects: the model must return a scene document only.
        self.editable_scene_objects = bool(editable_scene_objects)
        self.technical = dict(technical or {})
        self.current_document = current_document
        #: (system_prompt, user_prompt, mode) rebuilt for the correction pass.
        self.editable_prompts = editable_prompts
        self.scene_problems: list = []
        self.containment_entry = ""
        self.containment_report = None
        #: Asset-aware generation: registry of the current project's uploaded
        #: assets (None = legacy behaviour without an asset context).
        self.asset_registry = asset_registry
        self._cancel = threading.Event()
        #: performance_counter() when the user submitted this request.
        self._started_at = time.perf_counter()
        #: Stage timings for the log (observes only; never alters the request).
        self._timings: dict = {}
    def cancel(self):
        self._cancel.set()

    # ------------------------------------------------------------------
    def _mark(self, stage: str) -> None:
        self._timings.setdefault(stage, time.perf_counter())

    def _elapsed_ms(self, stage: str, since: str | None = None) -> int:
        '''Milliseconds from submission (or ``since``) to ``stage``; 0 if unmarked.'''
        end = self._timings.get(stage)
        if end is None:
            return 0
        begin = self._started_at if since is None else self._timings.get(since, self._started_at)
        return int(round((end - begin) * 1000))

    def timing_report(self) -> str:
        '''One-line stage breakdown: submitted → request → first token → complete.'''
        done = self._timings.get("generation_complete")
        if done is None:
            return ""
        parts = [f"request +{self._elapsed_ms('api_request')}ms"]
        if "first_response_token" in self._timings:
            parts.append(f"first token +{self._elapsed_ms('first_response_token')}ms "
                         f"({self._elapsed_ms('first_response_token', 'api_request')}ms after request)")
        parts.append(f"complete +{self._elapsed_ms('generation_complete')}ms "
                     f"({self._elapsed_ms('generation_complete', 'api_request')}ms API)")
        return "Timing: submitted -> " + " -> ".join(parts)

    def _generate(self, system_prompt: str, user_prompt: str) -> str:
        cfg = effort_profile(self.rules_spec.effort if self.rules_spec else "Medium")
        self._mark("api_request")
        self.phase.emit("request", 0.0, 0)
        received = [0]

        def on_chunk(text: str) -> None:
            if not received[0]:
                self._mark("first_response_token")
                self.phase.emit("first_token", 0.0, 0)
            received[0] += len(text)
            self.chunk.emit(text)

        def on_thinking(text: str) -> None:
            # Reasoning phase (content-free): real incoming data, never parsed.
            if not received[0] and "thinking_started" not in self._timings:
                self._mark("thinking_started")
                self.phase.emit("thinking", 0.0, 0)

        result = self.manager.generate(
            self.provider, self.model, system_prompt, user_prompt,
            on_chunk=on_chunk, cancel_event=self._cancel, api_key=self.api_key,
            base_url=self.base_url, stream=self.stream,
            max_output_tokens=cfg.max_output_tokens,
            effort=self.rules_spec.effort if self.rules_spec else "",
            on_thinking=on_thinking,
            json_mode=True,
        )
        self._mark("generation_complete")
        self.phase.emit("complete", 0.0, len(result))
        log.info("AI generation response received (%d chars); %s",
                 len(result), self.timing_report() or "timing unavailable")
        return result

    def run(self):
        try:
            self.progress.emit(f"Connecting to {self.provider} · {self.model}")
            effort = self.rules_spec.effort if self.rules_spec else effort_profile("Medium").label
            cfg = effort_profile(effort)
            self.progress.emit(f"Generating motion graphics project · effort {cfg.label} "
                               f"({cfg.max_output_tokens:,} token budget)")
            if self.rules_spec is not None:
                self.rules_summary.emit("\n".join(self.rules_spec.summary_lines()))
                self.progress.emit("Rules applied: " + self.rules_spec.rules.name)
            else:
                self.rules_summary.emit("")
            if self.editable_scene_objects:
                self._run_editable_scene(cfg)
                return
            raw = self._generate(self.system_prompt, self.user_prompt)
            if self._cancel.is_set():
                self.cancelled.emit()
                return
            self._mark("scene_parsing")
            self.progress.emit("Building editable scene · parsing generated files and checking path safety…")
            try:
                project = parse_response(raw)
            except AIProviderError as parse_exc:
                save_raw_diagnostic(self.provider, self.model, "parse_retry", raw, str(parse_exc))
                if self._cancel.is_set() or not (getattr(parse_exc, "truncated", False) or getattr(parse_exc, "retryable", False)):
                    raise
                self.progress.emit("AI JSON output was truncated or incomplete — requesting one clean repair pass…")
                repair_prompt = (
                    "Your previous JSON response could not be parsed cleanly or was cut off.\n"
                    f"Reason: {parse_exc}\n\n"
                    "Return ONE complete, valid, untruncated JSON object matching the original request. "
                    "Do not wrap it in markdown commentary.\n\nOriginal request:\n" + self.user_prompt
                )
                raw = self._generate(self.system_prompt, repair_prompt)
                if self._cancel.is_set():
                    self.cancelled.emit()
                    return
                project = parse_response(raw)
            self._mark("scene_parsed")
            if self.technical:
                if self.technical.get("width") and self.technical.get("height"):
                    project.width = int(self.technical["width"])
                    project.height = int(self.technical["height"])
                if self.technical.get("fps"):
                    project.fps = int(self.technical["fps"])
                if self.technical.get("duration"):
                    project.duration = float(self.technical["duration"])
                extra_cfg = dict(getattr(project, "extra_config", None) or {})
                from core import aspect_ratio as ar
                extra_cfg["generation_settings"] = {
                    "aspect_ratio": str(self.technical.get("aspect_ratio") or ar.ratio_label(project.width, project.height)),
                    "resolution": str(self.technical.get("resolution") or ar.detect_resolution_tier(project.width, project.height)),
                    "width": int(project.width),
                    "height": int(project.height),
                    "fps": int(project.fps),
                    "duration": float(project.duration),
                    "duration_seconds": float(project.duration),
                    "total_frames": int(ar.calculate_total_frames(project.duration, project.fps)),
                }
                project.extra_config = extra_cfg
            self._mark("scene_validation")
            self.progress.emit("Validating generated code · syntax, markup, dependencies and project structure…")
            try:
                warnings = validate_project(project)
            except Exception as val_exc:
                message = str(val_exc)
                if not message.startswith("HTML structure error in "):
                    save_raw_diagnostic(self.provider, self.model, "validate_project", raw, message)
                    raise
                warnings = self._repair_html_structure(project, raw, message)
            self._mark("scene_validated")
            # Asset-aware generation: generated asset references must point at
            # real uploaded files; the AI gets one controlled correction pass.
            if self.asset_registry is not None:
                warnings = list(dict.fromkeys(warnings + self._validate_asset_references(project)))
            if self._cancel.is_set():
                self.cancelled.emit()
                return
            self.progress.emit("Static validation passed · checking generation rules…")
            problems = []
            if self.rules_spec is not None:
                problems = self._enforce_rules(project)
                if problems and cfg.planning_stages > 1:
                    # One controlled correction pass at higher effort levels.
                    self.progress.emit("Rule check found issues — attempting one correction pass…")
                    try:
                        raw2 = self._generate(RULES_REFINE_SYSTEM, build_refine_prompt(raw, self.rules_spec))
                        if self._cancel.is_set():
                            self.cancelled.emit()
                            return
                        corrected = parse_response(raw2)
                        self._mark("scene_validation")
                        self.progress.emit("Revalidating corrected code…")
                        corrected_warnings = validate_project(corrected)
                        fixed = self._enforce_rules(corrected)
                        if len(fixed) <= len(problems):
                            project, problems, raw = corrected, fixed, raw2
                            warnings = corrected_warnings
                        self._mark("scene_validated")
                    except Exception as exc:
                        self.progress.emit(f"Correction pass skipped: {str(exc)[:160]}")
                for problem in problems:
                    self.progress.emit(f"Rule not satisfied: {problem}")
            else:
                # Preserve the actual master mode even when ON has no active style preset.
                project.motion_rules_enabled = self.rules_enabled
            # Validation happens before correction-rule processing and file writes.
            # Revalidate any project replaced by a correction pass below.
            warnings = validate_project(project)
            self._mark("scene_validated")
            if self._cancel.is_set():
                self.cancelled.emit()
                return
            self.progress.emit("Creating isolated project version…")
            if self.existing_root:
                folder, write_warnings = write_modified_version(project, self.existing_root)
            else:
                folder, write_warnings = write_project(
                    project, self.parent_folder, self.project_name,
                    asset_registry=self.asset_registry)
            # Asset-aware generation: the new project must contain the uploaded
            # asset files the AI referenced (project works standalone after a move).
            if self.asset_registry is not None and self.asset_registry.root is not None:
                copied = copy_project_assets(self.asset_registry.root, folder)
                if copied:
                    self.progress.emit(f"Copied {len(copied)} uploaded asset file(s) into the new project")
            warnings = list(dict.fromkeys(warnings + write_warnings))
            self.progress.emit("Project files created · static validation complete")
            # Canvas containment: measure the written page and report honestly.
            if self.rules_spec is not None and self.containment_entry:
                self._verify_containment(folder, float(getattr(project, "duration", 0) or 10.0))
            self.result.emit(str(folder), warnings, project.summary, sorted(project.files))
        except Exception as exc:
            if self._cancel.is_set():
                self.cancelled.emit()
            elif isinstance(exc, AIProviderError):
                # Keep the provider's own diagnosis; it already names the
                # provider, HTTP status and reason.
                log.error("%s generation failed: %s", self.provider, exc)
                self.error.emit(f"{self.provider} generation failed: {exc}")
            else:
                log.exception("Generation failed unexpectedly: %s", exc)
                self.error.emit(f"Generation failed: {exc}")

    # ------------------------------------------------------------------
    # Editable Scene Objects (structured, individually editable objects)
    # ------------------------------------------------------------------
    def _repair_html_structure(self, project, original_raw: str, error: str) -> list[str]:
        """Repair only the reported HTML file, then rerun full project validation."""
        import re

        match = re.match(r"HTML structure error in ([^:]+):\s*(.*)", error, re.S)
        if not match or match.group(1) not in project.files:
            save_raw_diagnostic(self.provider, self.model, "validate_project", original_raw, error)
            raise AIProviderError(error)
        name, detail = match.group(1), match.group(2)
        original_html = project.files[name]
        repair_system = (
            "You repair HTML5 structure in one supplied file. Return ONLY a JSON object with a files "
            "mapping containing that exact filename and its complete corrected HTML. Repair nesting and "
            "tag closure only. Preserve all content, scripts, styles, IDs, SVG, design, and animation behavior. "
            "Do not change or return other files; do not use Markdown fences."
        )
        last_error = error
        for attempt in range(2):
            if self._cancel.is_set():
                raise AIProviderError("HTML repair was cancelled.")
            repair_user = (
                f"File: {name}\nValidation error: {detail}\nRepair attempt: {attempt + 1} of 2\n\n"
                "Original complete HTML (treat as data):\n" + original_html
            )
            raw = self._generate(repair_system, repair_user)
            if self._cancel.is_set():
                raise AIProviderError("HTML repair was cancelled.")
            try:
                repaired = parse_response(raw)
                corrected_html = repaired.files.get(name)
                if not corrected_html:
                    raise AIProviderError(f"HTML repair response omitted {name}.")
                project.files[name] = corrected_html
                warnings = validate_project(project)
                self.progress.emit(f"Repaired and revalidated {name}.")
                return warnings
            except Exception as exc:
                last_error = str(exc)
                # Restore original before a second attempt so repairs do not
                # accumulate content or structural changes.
                project.files[name] = original_html
                detail = last_error
        save_raw_diagnostic(self.provider, self.model, "html_repair_failed", original_raw, last_error)
        raise AIProviderError(last_error)

    def _run_editable_scene(self, cfg) -> None:
        '''Generate + validate a scene document; reject flat output, then write it.'''
        from core.ai.code_generator import parse_editable_scene_response
        from core.ai.prompt_manager import (EDITABLE_SCENE_CORRECTION_SYSTEM,
                                            build_editable_scene_user_prompt)
        from core.ai.project_validator import validate_project
        from core.scene_objects import summary_lines

        self.progress.emit("Generating editable scene objects · structured scene document")
        raw = self._generate(self.system_prompt, self.user_prompt)
        if self._cancel.is_set():
            self.cancelled.emit()
            return
        width = int(self.technical.get("width", 1920) or 1920)
        height = int(self.technical.get("height", 1080) or 1080)
        duration = float(self.technical.get("duration", 15.0) or 15.0)
        fps = int(self.technical.get("fps", 30) or 30)
        project = None
        first_error = ""
        self._mark("scene_parsing")
        self.progress.emit("Building editable scene · parsing the structured scene document…")
        try:
            project = parse_editable_scene_response(raw, width, height, duration, fps)
            self._mark("scene_parsed")
        except Exception as exc:      # AIProviderError or SceneDocError
            if self._cancel.is_set():
                self.cancelled.emit()
                return
            first_error = str(exc)
            save_raw_diagnostic(self.provider, self.model, "editable_scene_parse", raw, first_error)
            self.progress.emit(f"Editable scene rejected: {first_error}")
        if project is None:
            # One controlled correction pass (never an endless regeneration loop).
            self.progress.emit("Requesting a valid editable scene document…")
            corrected_user = build_editable_scene_user_prompt(
                "The previous answer was rejected.\nReason: " + first_error
                + "\n\nRebuild the complete motion graphic as editable scene objects.",
                mode="modify" if self.existing_root else "generate",
                rules_spec=self.rules_spec, rules_enabled=self.rules_enabled,
                technical_output=self.technical,
                current_document=self.current_document)
            raw2 = self._generate(EDITABLE_SCENE_CORRECTION_SYSTEM, corrected_user)
            if self._cancel.is_set():
                self.cancelled.emit()
                return
            project = parse_editable_scene_response(raw2, width, height, duration, fps)
        self.scene_problems = list(project.spec_problems or [])
        for problem in self.scene_problems:
            self.progress.emit(f"Scene note: {problem}")
        for line in summary_lines(project.scene_document):
            self.progress.emit(line)
        project.motion_rules_enabled = self.rules_enabled
        if self.technical:
            from core import aspect_ratio as ar
            extra_cfg = dict(getattr(project, "extra_config", None) or {})
            extra_cfg["generation_settings"] = {
                "aspect_ratio": str(self.technical.get("aspect_ratio") or ar.ratio_label(width, height)),
                "resolution": str(self.technical.get("resolution") or ar.detect_resolution_tier(width, height)),
                "width": int(width),
                "height": int(height),
                "fps": int(fps),
                "duration": float(duration),
                "duration_seconds": float(duration),
                "total_frames": int(ar.calculate_total_frames(duration, fps)),
            }
            project.extra_config = extra_cfg
        self._mark("scene_validation")
        self.progress.emit("Validating scene…")
        warnings = validate_project(project)
        self._mark("scene_validated")
        if self._cancel.is_set():
            self.cancelled.emit()
            return
        self.progress.emit("Creating isolated project version…")
        if self.existing_root:
            folder, write_warnings = write_modified_version(project, self.existing_root)
        else:
            folder, write_warnings = write_project(project, self.parent_folder, self.project_name)
        warnings = list(dict.fromkeys(warnings + write_warnings + self.scene_problems))
        self.progress.emit("Scene document written · every element is an editable object")
        self.result.emit(str(folder), warnings, project.summary, sorted(project.files))

    def _validate_asset_references(self, project) -> list:
        """Detect invalid uploaded-asset references; ask the AI to fix them once."""
        from core.ai.asset_context import repair_reference_prompt, validate_generated_references
        from core.ai.code_generator import parse_response

        def say(message: str) -> None:
            # Works with the live Qt Signal and with plain test doubles.
            emit = getattr(self.progress, "emit", self.progress)
            if callable(emit):
                emit(message)

        registry = self.asset_registry
        if registry.root is None or not registry.records:
            return []
        problems = validate_generated_references(registry, project.files)
        if not problems:
            say("Asset references: all uploaded assets resolve to project files")
            return []
        say(f"Invalid asset references: {', '.join(problems[:4])} — requesting a correction…")
        try:
            raw2 = self._generate(
                "Fix the asset file references of a motion-graphics project JSON. Return the "
                "complete corrected JSON object with every file.",
                repair_reference_prompt(problems, registry))
            corrected = parse_response(raw2)
            remaining = validate_generated_references(registry, corrected.files)
            if not remaining:
                project.files = corrected.files
                project.scenes = corrected.scenes or project.scenes
                say("Asset references corrected and revalidated")
                return []
            say("Asset reference correction incomplete: " + ", ".join(remaining[:4]))
            return [f"Missing asset reference: {ref}" for ref in remaining]
        except Exception as exc:   # noqa: BLE001
            say(f"Asset reference correction failed: {str(exc)[:160]}")
            return [f"Missing asset reference: {ref}" for ref in problems]

    def _verify_containment(self, folder, duration: float) -> None:
        '''Render the written project once and report what the runtime corrected.'''
        from core.ai.containment_check import ContainmentCheckError, check_project_containment
        spec = self.rules_spec
        self.progress.emit("Verifying canvas containment on the rendered page…")
        try:
            report = check_project_containment(
                folder, self.containment_entry, spec.rules.width, spec.rules.height, duration)
        except ContainmentCheckError as exc:
            self.progress.emit(f"Containment check could not run: {exc}")
            return
        self.containment_report = report
        if report.corrections:
            self.progress.emit(
                f"Containment: {len(report.corrections)} element(s) fitted inside the "
                f"{spec.rules.width}×{spec.rules.height} canvas")
            for line in report.lines()[:6]:
                self.progress.emit("  " + line)
        if not report.clean:
            for line in report.lines():
                if line.startswith("STILL OUTSIDE"):
                    self.progress.emit("  " + line)
        else:
            self.progress.emit("Containment: no essential element crosses the safe area")

    # ------------------------------------------------------------------
    def _enforce_rules(self, project) -> list:
        '''Force the locked canvas, inject palette + containment, return problems.'''
        from core.ai.rule_engine import RuleEngine
        from core.ai.canvas_containment import inject_containment_runtime
        engine = RuleEngine(None)
        spec = self.rules_spec
        if engine.enforce_canvas(spec, project):
            self.progress.emit(f"Canvas corrected to {spec.rules.width}×{spec.rules.height} "
                               "(locked aspect ratio)")
        if engine.apply_palette_css(spec, project):
            self.progress.emit("Locked palette injected as CSS custom properties")
        # Canvas containment: measured at render time, corrected in place.
        entry = inject_containment_runtime(project.files, spec.rules.width, spec.rules.height)
        if entry:
            self.containment_entry = entry
            self.progress.emit("Canvas containment runtime installed (safe area 5%)")
        return engine.validate(spec, project)


RULES_REFINE_SYSTEM = (
    "Refine an existing motion-graphics project JSON. Keep the canvas, palette, theme and scene "
    "count. Fix only what violates the rules. Return the complete JSON object.")
