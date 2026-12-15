# MotionForge Studio — Permanent Coding, Validation & Rendering Rules

These rules are acceptance criteria for application changes and generated projects. A green static
check is not proof that untrusted browser code is safe.

## Required validation workflow

Before accepting AI-generated or manually changed code:

1. Normalize and review the complete generated files; never silently truncate or accept malformed output.
2. Run `python tools/validate_release.py --skip-tests` (install `requirements-dev.txt` first).
3. Run the relevant automated tests; run the full release gate before release.
4. For browser-facing changes, open the affected project in Chromium, inspect diagnostics and verify
   actual playback. For export changes, produce and probe an output. Report anything not exercised.
5. On failure, stop acceptance, report category, operation, path and line when available, repair
   deliberately, then rerun the failed checks and relevant regression tests.

The reusable release command is `python tools/validate_release.py`. It checks Python syntax and Ruff
(run through the interpreter that starts the gate, so the app's venv is what lints; `pyflakes` is used
when Ruff is missing), `node --check` plus ESLint (`no-undef`, `no-redeclare`) on every runtime script,
HTML structure, SVG/XML namespace and well-formedness, project JSON, and then the full unittest suite.
Without Node.js or ESLint the gate reports `SKIP` and the summary reads `RELEASE VALIDATION INCOMPLETE` —
never a pass. `--skip-tests` is for fast pre-acceptance checks only, not release sign-off. Install
Node.js LTS plus `requirements-dev.txt` (Ruff, ESLint 9) to enable the complete gate.

## JavaScript, HTML, SVG and JSON

- Every changed JavaScript file must pass `node --check` and ESLint (`no-undef`, `no-redeclare` at
  minimum). Fix syntax, scope, declaration, import/export and reference errors before acceptance.
- Validate generated HTML structure and SVG as well-formed XML with the SVG namespace. Check duplicate
  IDs and broken IDs/references where the scene/project validator supports it. A parser pass does not
  replace runtime validation.
- Parse every project JSON file before use. Do not accept parser errors without a file and line report.

## AI code and rendering pipeline

AI Generation → Normalization → Syntax Validation → Static Analysis → Dependency/Asset Validation
→ Runtime Validation → Preview Validation → Export Validation → Final Acceptance.

Fail closed at each critical stage. Do not claim acceptance based solely on a model assertion. Avoid
silent exception handlers and fallbacks that mask missing dependencies, broken assets, runtime errors,
or render failures. A repair must be bounded and all affected checks rerun.

## Preview initialization and animation safety

Before declaring a preview ready, verify the project/entry file, required scripts, canvas or SVG root,
initialized renderer, valid non-empty scene, positive canvas dimensions, usable timeline and absence of
fatal JavaScript errors. An intentional black background is valid; a missing or failed render is not.
On failure, show an actionable error and diagnostic details, including file and line when available;
never represent a failed initialization as a successful black preview.

Validate scene objects and animation references, finite coordinates/transforms/opacity, dimensions,
timeline bounds and keyframes, callback behavior, and asset paths before rendering/export. Prevent
unbounded work from blocking rendering. Preview and export must consume the same validated scene data
and rendering logic; quality changes may not alter composition or positioning.

Check required modules, dependencies, media, fonts and model assets before render/export. Verify
FFmpeg/ffprobe capabilities before video encoding; missing requirements must be surfaced before a long
render begins.

## Diagnostics and changes

Every critical failure should identify its category, file, line if available, message, failed operation,
and a suggested repair. Preserve exception details in centralized logs/UI; no empty `catch` blocks.
Inspect relevant code and call paths before edits, make the smallest safe change, and review the final
diff. Prefer parsers/AST-aware operations for structured source; never use broad replacements that can
join identifiers or corrupt markup.

## Encoder selection

A hardware encoder (NVENC / AMF / Quick Sync / MediaFoundation) is selected only when `utils/hardware.py`
has verified it by encoding real frames on this machine. An encoder that FFmpeg merely lists but cannot
open falls back to `libx264`/`libx265`, and a verified encoder that fails at runtime is retried once with
the CPU encoder. Tests must inject a verified hardware report rather than assume one exists.

## Tests and truthful verification

Add regression tests for discovered bugs. Cover JS syntax, markup/SVG and JSON, scene/timeline/assets,
preview/export initialization, and project save/reload as applicable. Before release, run the release
gate, relevant automated tests, launch the app and inspect actual preview playback; verify an export
when rendering is affected. State what passed, what was actually exercised, and what could not be
verified. Never claim a preview, animation, or export works without testing it.
