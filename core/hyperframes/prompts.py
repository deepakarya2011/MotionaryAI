"""HyperFrames-targeted AI planning and coding prompts for Voiceover to Motion.

Isolated to Voiceover to Motion. Reuses MotionForge's globally configured
AI provider, model, and credentials.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Dict, Optional, Sequence

from core.hyperframes.registry import search_motion_registry
from core.video_understanding import VideoUnderstanding
from core.voiceover_options import CaptionPreset, GenerationOptions, composition_plan

if TYPE_CHECKING:
    from core.voiceover_motion import PlanEntry


def hyperframes_system_prompt() -> str:
    """System prompt teaching the globally configured coding AI HyperFrames' contract."""
    return (
        "You are an expert HyperFrames (Apache-2.0) motion-graphics engineer and designer. "
        "Generate sub-composition HTML files for MotionForge's Voiceover to Motion pipeline.\n"
        "Respond ONLY with ONE JSON object:\n"
        '{"summary": "...", "duration": <float>, "width": <int>, "height": <int>, '
        '"fps": <int>, "files": {"compositions/scene_1.html": "<template>...</template>", ...}}\n\n'
        "STRICT HYPERFRAMES CONTRACT:\n"
        "1. Every sub-composition file in `compositions/<id>.html` MUST wrap everything inside ONE "
        "`<template>` tag containing `<style>...</style>`, `<div id=\"root\" data-composition-id=\"<id>\" "
        "data-width=\"W\" data-height=\"H\">...</div>`, and `<script>...</script>`.\n"
        "2. Style `#root { position: absolute; inset: 0; background: transparent !important; overflow: hidden; }` "
        "in video-background mode (NO opaque full-screen background hiding Layer 1 footage).\n"
        "3. Every timed visual element inside `#root` uses `class=\"clip\" data-start=\"0.00\" data-duration=\"...\"` "
        "in LOCAL scene seconds (always `0.00` for scene start, NEVER the global timeline timestamp!). NEVER animate `display`, `visibility`, or `transform` directly "
        "on `.clip`; animate a child element inside the `.clip` wrapper instead.\n"
        "4. Build ONE paused GSAP timeline inside an IIFE wrapper `(function () { var tl = gsap.timeline({ paused: true }); ... })();` using `gsap.fromTo(...)` (never `gsap.from(...)`), NEVER putting CSS `transform:` (such as `transform: scale(...) translateY(...)`) on an element that GSAP animates (GSAP `fromTo` sets the start & end transform cleanly), include a clean fade/slide exit near `sceneDuration - 0.25s`, and register LAST:\n"
        "   `window.__timelines = window.__timelines || {}; window.__timelines[\"<id>\"] = tl;`\n"
        "5. DO NOT emit `<script src=\"https://...\">` CDN tags (GSAP is bundled locally). Never use `requestAnimationFrame`, `Date.now()`, `setTimeout`, `repeat: -1`, network fetches, `eval()`, or emojis as icons.\n"
        "6. NEVER invent stats, percentages, counts (`99.8%`, `2 Bugs`), CLI syntax, or prompts not literally spoken by the speaker.\n"
        "7. Keep cards content-sized (`height: auto; max-width: ...`) with crisp inline SVGs, strong typography, and subtle glass scrims inside safe zones outside faces, top hook banners, and Layer 3 captions."
    )


def hyperframes_user_prompt(
    plan: Sequence[PlanEntry],
    media: Dict,
    options: GenerationOptions,
    preset: CaptionPreset,
    palette: Dict[str, str],
    understanding: Optional[VideoUnderstanding] = None,
    semantic_segments: Optional[Sequence[Dict]] = None,
    hinglish_segments: Optional[Sequence[Dict]] = None,
    assets: Sequence[str] = (),
) -> str:
    """Automatic coding prompt combining video context, English semantics, and HyperFrames scenes."""
    from core.voiceover_motion import design_system_for  # noqa: PLC0415

    comp = composition_plan(options, bool(media.get("is_video")))
    width = int(media.get("width") or 1920)
    height = int(media.get("height") or 1080)
    fps = int(round(media.get("fps") or 30)) or 30
    duration = float(media.get("duration") or 0.0)
    system = design_system_for(preset, options)

    lines = [
        "GENERATE HYPERFRAMES SUB-COMPOSITIONS FOR VOICEOVER TO MOTION.",
        "",
        "CANVAS & LAYER ARCHITECTURE",
        f"- Dimensions: {width}x{height} px ({'portrait 9:16' if height > width else 'landscape/square'}), {fps} fps, total duration: {duration:.3f}s.",
        (
            "- PORTRAIT LAYOUT GUIDANCE: Place compact cards in clear corner bands (`left: 5%; top: 22%..38%; width: 42%..48%` "
            "or lower-mid `top: 58%..72%`), keeping top header strip (`y < 0.21`) clear of burned-in banners, NEVER "
            "centering large cards at `top: 30%..45%` over a speaker's face, and leaving bottom `0.78..0.95` clear for Layer 3 captions."
            if height > width
            else "- LANDSCAPE LAYOUT GUIDANCE: Keep cards balanced along negative space away from face boxes and above bottom caption strip."
        ),
        f"- Design style: {system['name']} ({system['typography']}).",
        f"- Palette: primary={palette.get('primary', '#3b82f6')}, accent={palette.get('accent', '#f59e0b')}, "
        f"surface={palette.get('surface', '#0f172a')}, text={palette.get('text', '#ffffff')}.",
        (
            "- LAYERED VIDEO MODE (Show Original Video as Background = ON): `#root` and `body` MUST stay "
            "transparent (`background: transparent !important`) so Layer 1 video shines through."
            if comp["include_video"]
            else f"- MOTION GRAPHICS ONLY MODE: original video is excluded ({comp['background_mode']} canvas)."
        ),
        (
            "- Layer 3 Captions are rendered independently in `compositions/captions.html` (Roman Hinglish). "
            "Do NOT duplicate full subtitle sentences inside Layer 2 scene graphics, and leave the caption band clear."
            if comp["captions"]
            else "- Layer 3 Captions are OFF."
        ),
        "",
        "VISUAL QUALITY RULES",
        "- Choose rich vector visuals strictly matching the English semantic meaning: inline SVG pipeline nodes/connectors, "
        "prompt-to-video schematic icons, code/branch/GitHub icons, step flows, or bold kinetic typography — "
        "sized to fit their content (`height: auto`, zero hollow half-empty cards).",
        "- Animate both crisp entrance (`power4.out` / SVG `strokeDashoffset` draw / stagger) AND clean exit (~0.25s before local duration ends).",
        "- NEVER fabricate numbers, metrics, percentages, CLI flags, or quotes not actually spoken.",
        "- Add dark translucent glass cards (`rgba(12, 16, 28, 0.78)`) with crisp borders when placing text over video for high legibility.",
        "",
        "SCENE SUB-COMPOSITIONS TO CREATE (return one compositions/<id>.html per scene):",
    ]
    for entry in plan:
        dur = max(0.2, float(entry.end) - float(entry.start))
        lines.append(
            f"- compositions/{entry.scene_id}.html (`data-composition-id=\"{entry.scene_id}\"`, "
            f"global {entry.start:.2f}s-{entry.end:.2f}s, local duration={dur:.2f}s): "
            f"concept=\"{entry.concept}\", style={entry.animation_style}, "
            f"safe_box=({entry.placement.get('x', 0.06):.2f}, {entry.placement.get('y', 0.10):.2f}, "
            f"{entry.placement.get('w', 0.42):.2f}, {entry.placement.get('h', 0.22):.2f})"
        )
        if entry.face_safe:
            lines.append(f"  face_safe_note: keep clear of face ({entry.face_safe})")
    if semantic_segments:
        lines.append("")
        lines.append("ENGLISH SEMANTIC TRANSCRIPT (for visual meaning & diagrams):")
        for seg in semantic_segments:
            lines.append(
                f"  {float(seg.get('start') or 0):.2f}s-{float(seg.get('end') or 0):.2f}s: "
                f"{seg.get('text', '')}"
            )
    if hinglish_segments:
        lines.append("")
        lines.append("HINGLISH CAPTIONS (handled separately in Layer 3):")
        for seg in hinglish_segments:
            lines.append(
                f"  {float(seg.get('start') or 0):.2f}s-{float(seg.get('end') or 0):.2f}s: "
                f"{seg.get('text', '')}"
            )
    if understanding is not None and understanding.observations:
        lines.append("")
        lines.append(f"VIDEO ANALYSIS SUMMARY: {understanding.summary()}")
    ar = "9:16" if height > width else ("1:1" if abs(width - height) <= 2 else "16:9")
    reg_hits = []
    seen_ids = set()
    for entry in plan:
        q = f"{entry.concept} {entry.graphic_type}"
        for item in search_motion_registry(q, aspect_ratio=ar, has_assets=bool(assets), limit=2):
            if item["id"] not in seen_ids:
                seen_ids.add(item["id"])
                reg_hits.append(item)
    if reg_hits:
        lines.append("")
        lines.append("RECOMMENDED MOTION REGISTRY CONCEPTS (adapt design patterns into HyperFrames GSAP/SVG):")
        for item in reg_hits[:10]:
            lines.append(f"  - [{item['id']}] ({item['category']}, {item['license']}): {item['description'][:130]}")
    if assets:
        img_assets = [a for a in assets if str(a).lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".svg"))]
        lines.append("")
        lines.append("UPLOADED USER ASSETS (project-relative): " + ", ".join(assets[:12]))
        if img_assets:
            lines.append(
                f"ASSET REQUIREMENT: Embed actual uploaded user asset(s) ({', '.join(img_assets[:4])}) "
                'directly in matching scene compositions using <img src="assets/..."> instead of drawing fake placeholders.'
            )
    return "\n".join(lines)
