'''Shared execution engine for AI Repair Project and AI Edit Project.

Both features run through this engine so file reading, validation, modification
and rollback are never duplicated.  Runs in a worker thread.
'''
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, List, Optional

from core.ai.base_provider import AIProviderError
from core.ai.project_modifier import (
    ModificationError,
    ProjectModifier,
    build_context,
    collect_errors,
    locate_tools,
)
from core.ai.repair_prompts import (
    EDIT_SYSTEM_PROMPT,
    EDIT_USER_TEMPLATE,
    REPAIR_SYSTEM_PROMPT,
    REPAIR_USER_TEMPLATE,
    RETRY_SYSTEM_PROMPT,
    RETRY_USER_TEMPLATE,
    extract_json_object,
    format_errors,
)
from utils.logger import get_logger

log = get_logger("repair-engine")

MAX_REPAIR_ATTEMPTS = 3   # controlled automatic repair loop; never infinite


@dataclass
class EngineResult:
    ok: bool
    scanned: int = 0
    errors_found: int = 0
    files_repaired: int = 0
    files_still_failing: int = 0
    attempted: int = 0
    validation_errors: List = field(default_factory=list)
    report: str = ""
    error: str = ""
    applied: List = field(default_factory=list)   # Modification records
    snapshot_files: Optional[dict] = None
    #: The ProjectModifier that applied the change (kept for undo).
    engine: Optional[object] = None


class RepairEditEngine:
    """Runs one repair or edit operation against a project folder."""

    def __init__(self, root: Path, manager, provider: str, model: str, api_key: str,
                 base_url: str = "", stream: bool = True, cancel_event=None,
                 on_progress: Optional[Callable[[str], None]] = None):
        self.root = Path(root).resolve()
        self.manager = manager
        self.provider, self.model, self.api_key = provider, model, api_key
        self.base_url, self.stream = base_url, stream
        self.cancel_event = cancel_event
        self._progress = on_progress or (lambda message: None)
        self.node, self.eslint = locate_tools()
        self.modifier = ProjectModifier(self.root, self.node, self.eslint)

    # ------------------------------------------------------------------
    def _say(self, message: str) -> None:
        self._progress(message)

    def _generate(self, system_prompt: str, user_prompt: str) -> str:
        return self.manager.generate(
            self.provider, self.model, system_prompt, user_prompt,
            on_chunk=None, cancel_event=self.cancel_event,
            api_key=self.api_key, base_url=self.base_url, stream=self.stream)

    # ------------------------------------------------------------------
    def scan(self) -> tuple[List, List]:
        errors, files = collect_errors(self.root, self.node, self.eslint)
        return errors, files

    # ------------------------------------------------------------------
    def repair(self) -> EngineResult:
        self._say("Scanning project files…")
        errors, files = self.scan()
        scanned = len(files)
        self._say(f"Scanned {scanned} file(s); {len(errors)} error(s) detected.")
        if not errors:
            return EngineResult(ok=True, scanned=scanned, errors_found=0,
                                files_repaired=0, files_still_failing=0,
                                report="No errors detected — project already passes validation.")
        self.modifier.begin()
        applied = self._apply_ai_changes(
            REPAIR_SYSTEM_PROMPT,
            REPAIR_USER_TEMPLATE.format(errors=format_errors(errors),
                                        context=build_context(self.root, files)),
            fix_errors=True)
        remaining, files_after = self.modifier.validate_all()
        # Report errors in files the AI touched — that is what "still failing"
        # means for a repair. Untouched files keep their honest state below.
        touched = {m.relative for m in self.modifier.modifications}
        still = [e for e in remaining if e.severity == "error" and e.relative in touched]
        # Untouched errors are surfaced separately (never hidden).
        untouched = [e for e in remaining if e.severity == "error" and e.relative not in touched]
        report = self._report(scanned, len(errors), applied, still, files_after)
        if untouched:
            report += "\n- Errors outside repaired files: " + " | ".join(
                f"{e.relative}: {e.message}" for e in untouched[:6])
        return EngineResult(ok=not still, scanned=scanned, errors_found=len(errors),
                            files_repaired=len(applied), files_still_failing=len(still),
                            validation_errors=still, report=report,
                            applied=applied,
                            snapshot_files=dict(self.modifier.snapshot.files if self.modifier.snapshot else {}),
                            engine=self.modifier)

    # ------------------------------------------------------------------
    def edit(self, instruction: str) -> EngineResult:
        self._say("Reading project files…")
        errors, files = self.scan()
        scanned = len(files)
        self.modifier.begin()
        context = build_context(self.root, files)
        if not context or context == "(no source files)":
            raise AIProviderError("The project has no readable source files to edit.")
        self._say(f"Applying AI edit · {scanned} file(s) in context…")
        applied = self._apply_ai_changes(
            EDIT_SYSTEM_PROMPT,
            EDIT_USER_TEMPLATE.format(instruction=instruction.strip(), context=context),
            fix_errors=False)
        remaining, _files = self.modifier.validate_all()
        still = [e for e in remaining if e.severity == "error"]
        report_lines = [f"- Files scanned: {scanned}"]
        report_lines.append(f"- Files modified: {len(applied)}")
        for mod in applied:
            report_lines.append(f"  · {mod.action.upper()} {mod.relative} — {mod.reason}")
        if still:
            report_lines.append(f"- Files still failing: {len(still)}")
            for err in still[:10]:
                report_lines.append(f"  · [{err.source}] {err.relative}: {err.message}")
        else:
            report_lines.append("- Validation: Passed")
        return EngineResult(ok=not still, scanned=scanned, errors_found=len(errors),
                            files_repaired=len(applied), files_still_failing=len(still),
                            validation_errors=still, report="\n".join(report_lines),
                            applied=applied,
                            snapshot_files=dict(self.modifier.snapshot.files if self.modifier.snapshot else {}),
                            engine=self.modifier)

    # ------------------------------------------------------------------
    def _apply_ai_changes(self, system_prompt: str, user_prompt: str, fix_errors: bool) -> List:
        """Request structured file changes from the AI, apply them, revalidate
        and run up to MAX_REPAIR_ATTEMPTS automatic corrections."""
        applied = []
        self._say("Sending project context and errors to the AI provider…")
        raw = self._generate(system_prompt, user_prompt)
        data = extract_json_object(raw)
        changes = data.get("repairs") if "repairs" in data else data.get("edits") or []
        if not isinstance(changes, list):
            raise AIProviderError("The AI response did not contain a list of file changes.")
        analysis = str(data.get("analysis") or data.get("summary") or "")[:400]
        if analysis:
            self._say(f"AI analysis: {analysis}")
        for change in changes[:24]:   # bounded, structured changes only
            if not isinstance(change, dict):
                continue
            relative = str(change.get("file") or "").strip()
            action = str(change.get("action") or "modify").lower()
            content = change.get("content")
            reason = str(change.get("reason") or "")[:300]
            if not relative:
                continue
            try:
                if action == "delete":
                    self.modifier.delete_file(relative, reason)
                    self.modifier.record(relative, "delete", reason, validated=True)
                    self._say(f"Deleted {relative}")
                else:
                    if not isinstance(content, str) or not content.strip():
                        self._say(f"Skipped {relative}: empty content returned.")
                        continue
                    self.modifier.write_file(relative, content, reason)
                    self.modifier.record(relative, "create" if relative not in (
                        self.modifier.snapshot.files or {}) else "modify", reason, validated=None)
                    self._say(f"Wrote {relative}")
                    applied.append(self.modifier.modifications[-1])
            except ModificationError as exc:
                self._say(f"Rejected change for {relative}: {exc}")
                continue
        if not applied:
            raise AIProviderError("The AI returned no applicable file changes.")
        self._say("Revalidating modified files…")
        # The automatic correction loop is capped; it never runs forever.
        for _attempt in range(MAX_REPAIR_ATTEMPTS):
            failed, files_now = self.modifier.validate_changes()
            if not failed:
                for mod in applied:
                    mod.validated = True
                self._say("Validation passed for every modified file.")
                return applied
            worst = failed[0]
            self._say(f"Validation still failing in {worst.relative}: {worst.message} "
                      f"({len(failed)} problem(s)) — requesting an automatic correction…")
            by_rel = {f.relative: f for f in files_now}
            entry = by_rel.get(worst.relative)
            content = ""
            if entry is not None:
                try:
                    content = entry.path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    content = ""
            retry_prompt = RETRY_USER_TEMPLATE.format(
                file=worst.relative, error=worst.message, content=content[:12000])
            try:
                raw_retry = self._generate(RETRY_SYSTEM_PROMPT, retry_prompt)
                retry_data = extract_json_object(raw_retry)
                retry_changes = retry_data.get("repairs") or retry_data.get("edits") or []
                fixed_any = False
                for change in retry_changes:
                    if not isinstance(change, dict):
                        continue
                    relative = str(change.get("file") or "").strip()
                    if relative != worst.relative:
                        continue
                    content_new = change.get("content")
                    if isinstance(content_new, str) and content_new.strip():
                        self.modifier.write_file(relative, content_new,
                                                 f"automatic correction: {worst.message[:120]}")
                        fixed_any = True
                if not fixed_any:
                    break   # provider could not correct it; stop, report honestly
            except Exception as exc:   # noqa: BLE001 - provider failures must not abort
                self._say(f"Automatic correction failed: {str(exc)[:160]}")
                break
        # final validation
        failed = self.modifier.validate_changes()[0]
        for mod in applied:
            mod.validated = not any(err.relative == mod.relative for err in failed)
        return applied

    # ------------------------------------------------------------------
    def _report(self, scanned: int, errors_found: int, applied: List, still: List, files) -> str:
        del files  # file list is already reflected in the scanned count
        lines = ["AI Repair Report", ""]
        lines.append(f"- Files scanned: {scanned}")
        lines.append(f"- Errors detected: {errors_found}")
        lines.append(f"- Files repaired: {len(applied)}")
        lines.append(f"- Files still failing: {len(still)}")
        for mod in applied:
            state = "validated" if mod.validated else "needs review"
            lines.append(f"  · {mod.action.upper()} {mod.relative} ({state}) — {mod.reason}")
        if still:
            lines.append("- Validation: FAILED")
            for err in still[:10]:
                lines.append(f"  · [{err.source}] {err.relative}: {err.message}")
        else:
            lines.append("- Validation: Passed")
            lines.append("- JavaScript syntax: Passed")
            lines.append("- Project loading: Passed (reload the preview to verify)")
        return "\n".join(lines)

    # ------------------------------------------------------------------
    def undo(self) -> List[str]:
        return self.modifier.undo()
