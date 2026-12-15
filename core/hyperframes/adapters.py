"""Native HyperFrames rendering adapters for Unified Motion Registry items.

Adapts catalog entries (``opus:*``, ``hf:*``, ``anve:*``, ``hfm:*``, ``tscaps:*``,
``amicro:*``, ``rendercomp:*``, ``mapmotion:*``) into deterministic GSAP + SVG
``<template>`` sub-compositions that pass ``hyperframes check``, preserve alpha
transparency over Layer 1 video, and render user-uploaded image/logo assets.
"""
from __future__ import annotations

import html as html_lib
import re
from typing import Dict, Optional, Sequence


def _safe_id(raw: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", str(raw or "scene")) or "scene"


def _resolve_archetype(entry_meta: Optional[Dict], concept: str, has_asset: bool) -> str:
    meta = entry_meta or {}
    cat = str(meta.get("category") or "").lower()
    tags = " ".join(str(t).lower() for t in (meta.get("tags") or ()))
    text = f"{concept} {meta.get('name', '')} {meta.get('description', '')} {tags}".lower()

    if cat == "transition":
        return "transition_wipe"
    if has_asset and (cat in ("product", "image") or meta.get("image_fields") or any(k in text for k in ("logo", "product", "screenshot", "mockup", "image"))):
        return "asset_showcase"
    if any(k in text for k in ("agent", "orchestr", "mcp", "llm", "multi-agent", "node", "tool")):
        return "agent_architecture"
    if any(k in text for k in ("api", "request", "response", "webhook", "endpoint", "prompt")):
        return "api_flow"
    if any(k in text for k in ("code", "github", "git", "bug", "diff", "terminal", "repo", "commit")):
        return "code_release"
    if cat == "map" or any(k in text for k in ("map", "route", "flight", "travel")):
        return "map_route"
    if cat == "data" or re.search(r"\bchart\b|\bgraph\b|\bmetric\b|\bbar\b|\bdashboard\b", text):
        return "data_chart"
    if any(k in text for k in ("follow", "comment", "subscribe", "social", "profile", "link", "cta")):
        return "social_cta"
    if cat in ("hud", "3d", "camera"):
        return "hud_badge"
    return "kinetic_card"


def render_registry_composition(
    comp_id: str,
    title: str,
    subtitle: str,
    *,
    entry_meta: Optional[Dict] = None,
    placement: Optional[Dict[str, float]] = None,
    width: int = 1920,
    height: int = 1080,
    duration: float = 4.0,
    palette: Optional[Dict[str, str]] = None,
    asset_src: str = "",
    data_points: Optional[Sequence[tuple[str, int]]] = None,
) -> str:
    """Render any catalog entry into a HyperFrames-compliant GSAP ``<template>``."""
    cid = _safe_id(comp_id)
    dur = max(0.4, round(float(duration), 3))
    exit_at = max(0.3, round(dur - 0.28, 3))
    pal = palette or {}
    primary = pal.get("primary") or "#4f8cff"
    accent = pal.get("accent") or "#ffd166"
    text_col = pal.get("text") or "#f5f7ff"
    kicker = html_lib.escape(str((entry_meta or {}).get("name") or (entry_meta or {}).get("category") or "MOTION").upper()[:34])
    safe_title = html_lib.escape(str(title or "Highlight").strip()[:88])
    safe_sub = html_lib.escape(str(subtitle or "").strip()[:120])

    is_portrait = height > width
    p = placement or {}
    if is_portrait:
        w = max(0.52, min(0.84, float(p.get("w") or 0.68)))
        x = max(0.05, min(0.92 - w, float(p.get("x") or 0.06)))
        y = max(0.22, min(0.56, float(p.get("y") or 0.24)))
    else:
        w = max(0.30, min(0.62, float(p.get("w") or 0.40)))
        x = max(0.04, min(0.92 - w, float(p.get("x") or 0.06)))
        y = max(0.08, min(0.62, float(p.get("y") or 0.12)))

    left_pct = round(x * 100.0, 2)
    top_pct = round(y * 100.0, 2)
    width_pct = round(w * 100.0, 2)
    short_side = min(width, height)
    scale = max(0.6, min(1.3, short_side / 720.0))
    title_px = max(16, int(round(19 * scale)))
    kicker_px = max(10, int(round(11.5 * scale)))
    sub_px = max(12, int(round(13.5 * scale)))

    arch = _resolve_archetype(entry_meta, f"{title} {subtitle}", bool(asset_src))
    body_html = ""
    extra_tweens = ""

    if arch == "transition_wipe":
        return f"""<template>
  <style>
    #root {{ position: absolute; inset: 0; background: transparent !important; overflow: hidden; pointer-events: none; }}
    #{cid}-clip {{ position: absolute; inset: 0; pointer-events: none; }}
    #{cid}-wipe {{ position: absolute; inset: 0; background: linear-gradient(120deg, {primary}, {accent}); opacity: 0; }}
  </style>
  <div id="root" data-composition-id="{cid}" data-width="{width}" data-height="{height}">
    <div id="{cid}-clip" class="clip" data-start="0.00" data-duration="{dur:.2f}">
      <div id="{cid}-wipe"></div>
    </div>
  </div>
  <script>
    (function () {{
      var tl = gsap.timeline({{ paused: true }});
      tl.fromTo("#{cid}-wipe", {{ opacity: 0, clipPath: "inset(0 100% 0 0)" }}, {{ opacity: 0.85, clipPath: "inset(0 0% 0 0)", duration: 0.25, ease: "power4.out" }}, 0)
        .to("#{cid}-wipe", {{ opacity: 0, clipPath: "inset(0 0 0 100%)", duration: 0.25, ease: "power2.in" }}, {max(0.25, dur * 0.5):.3f});
      window.__timelines = window.__timelines || {{}};
      window.__timelines["{cid}"] = tl;
    }})();
  </script>
</template>"""

    if arch == "asset_showcase" and asset_src:
        esc_src = html_lib.escape(asset_src)
        body_html = f"""
        <div id="{cid}-img-wrap" style="margin-top:8px;border-radius:10px;overflow:hidden;background:rgba(255,255,255,0.06);border:1px solid rgba(255,255,255,0.14);padding:8px;display:flex;justify-content:center;align-items:center;">
          <img id="{cid}-img" src="{esc_src}" alt="{safe_title}" style="max-width:100%;max-height:{int(round(135 * scale))}px;object-fit:contain;display:block;" />
        </div>"""
        extra_tweens = f"""
      tl.fromTo("#{cid}-img-wrap", {{ opacity: 0, scale: 0.88 }}, {{ opacity: 1, scale: 1, duration: 0.36, ease: "back.out(1.4)" }}, 0.14);"""

    elif arch == "agent_architecture":
        body_html = f"""
      <svg viewBox="0 0 320 74" style="width:100%;height:auto;margin-top:8px;overflow:visible;">
        <line id="{cid}-e1" x1="66" y1="37" x2="128" y2="37" stroke="{primary}" stroke-width="2.2" stroke-dasharray="62" stroke-dashoffset="62" />
        <line id="{cid}-e2" x1="192" y1="37" x2="254" y2="37" stroke="{accent}" stroke-width="2.2" stroke-dasharray="62" stroke-dashoffset="62" />
        <rect id="{cid}-n1" x="6" y="15" width="60" height="44" rx="9" fill="rgba(79,140,255,0.22)" stroke="{primary}" stroke-width="1.6" />
        <rect id="{cid}-n2" x="128" y="10" width="64" height="54" rx="11" fill="rgba(255,209,102,0.20)" stroke="{accent}" stroke-width="1.6" />
        <rect id="{cid}-n3" x="254" y="15" width="60" height="44" rx="9" fill="rgba(16,185,129,0.22)" stroke="#10b981" stroke-width="1.6" />
        <text x="36" y="41" text-anchor="middle" fill="{text_col}" font-size="11" font-family="Inter,sans-serif" font-weight="600">Agent</text>
        <text x="160" y="41" text-anchor="middle" fill="{text_col}" font-size="11" font-family="Inter,sans-serif" font-weight="600">Tools</text>
        <text x="284" y="41" text-anchor="middle" fill="{text_col}" font-size="11" font-family="Inter,sans-serif" font-weight="600">Output</text>
      </svg>"""
        extra_tweens = f"""
      tl.fromTo("#{cid}-n1", {{ opacity: 0, scale: 0.85 }}, {{ opacity: 1, scale: 1, duration: 0.25 }}, 0.10)
        .fromTo("#{cid}-e1", {{ strokeDashoffset: 62 }}, {{ strokeDashoffset: 0, duration: 0.28 }}, 0.20)
        .fromTo("#{cid}-n2", {{ opacity: 0, scale: 0.85 }}, {{ opacity: 1, scale: 1, duration: 0.25 }}, 0.30)
        .fromTo("#{cid}-e2", {{ strokeDashoffset: 62 }}, {{ strokeDashoffset: 0, duration: 0.28 }}, 0.40)
        .fromTo("#{cid}-n3", {{ opacity: 0, scale: 0.85 }}, {{ opacity: 1, scale: 1, duration: 0.25 }}, 0.50);"""

    elif arch == "api_flow":
        body_html = f"""
      <svg viewBox="0 0 320 66" style="width:100%;height:auto;margin-top:8px;">
        <rect x="6" y="13" width="76" height="40" rx="8" fill="rgba(79,140,255,0.2)" stroke="{primary}" stroke-width="1.6" />
        <rect x="238" y="13" width="76" height="40" rx="8" fill="rgba(255,209,102,0.2)" stroke="{accent}" stroke-width="1.6" />
        <line x1="86" y1="26" x2="234" y2="26" stroke="{primary}" stroke-width="1.8" />
        <line x1="234" y1="40" x2="86" y2="40" stroke="{accent}" stroke-width="1.8" />
        <circle id="{cid}-req" cx="90" cy="26" r="4.5" fill="{primary}" />
        <circle id="{cid}-res" cx="230" cy="40" r="4.5" fill="{accent}" />
        <text x="44" y="37" text-anchor="middle" fill="{text_col}" font-size="11" font-weight="600">Prompt</text>
        <text x="276" y="37" text-anchor="middle" fill="{text_col}" font-size="11" font-weight="600">Engine</text>
      </svg>"""
        extra_tweens = f"""
      tl.fromTo("#{cid}-req", {{ x: 0, opacity: 0 }}, {{ x: 140, opacity: 1, duration: 0.45, ease: "power2.inOut" }}, 0.16)
        .fromTo("#{cid}-res", {{ x: 0, opacity: 0 }}, {{ x: -140, opacity: 1, duration: 0.45, ease: "power2.inOut" }}, 0.42);"""

    elif arch == "code_release":
        body_html = f"""
      <div style="margin-top:8px;padding:8px 10px;border-radius:8px;background:rgba(0,0,0,0.42);border-left:3px solid {accent};font-family:Consolas,monospace;font-size:{max(10, sub_px - 2)}px;color:{text_col};line-height:1.45;">
        <div id="{cid}-ln1"><span style="color:{primary};">git</span> commit -m <span style="color:{accent};">"fix &amp; polish"</span></div>
        <div id="{cid}-ln2" style="color:#34d399;">+ ready for GitHub release</div>
      </div>"""
        extra_tweens = f"""
      tl.fromTo("#{cid}-ln1", {{ opacity: 0, x: -10 }}, {{ opacity: 1, x: 0, duration: 0.28 }}, 0.16)
        .fromTo("#{cid}-ln2", {{ opacity: 0, x: -10 }}, {{ opacity: 1, x: 0, duration: 0.28 }}, 0.34);"""

    elif arch == "data_chart":
        pts = list(data_points or [("Speed", 84), ("Clarity", 76)])[:3]
        bars = []
        btweens = []
        for idx, (lbl, val) in enumerate(pts):
            yy = 8 + idx * 22
            bw = max(20, int(round(min(100, val) * 1.65)))
            bars.append(
                f'<text x="2" y="{yy + 11}" fill="{text_col}" font-size="10" font-family="Inter,sans-serif">{html_lib.escape(lbl)}</text>'
                f'<rect id="{cid}-b{idx}" x="72" y="{yy}" width="{bw}" height="13" rx="4" fill="{primary if idx % 2 == 0 else accent}" />'
            )
            btweens.append(f'tl.fromTo("#{cid}-b{idx}", {{ scaleX: 0.05, opacity: 0, transformOrigin: "left center" }}, {{ scaleX: 1, opacity: 1, duration: 0.38 }}, {0.14 + idx * 0.1:.2f});')
        body_html = f'<svg viewBox="0 0 280 {12 + len(pts) * 22}" style="width:100%;height:auto;margin-top:6px;">{"".join(bars)}</svg>'
        extra_tweens = "\n      ".join(btweens)

    elif arch == "map_route":
        body_html = f"""
      <svg viewBox="0 0 280 64" style="width:100%;height:auto;margin-top:6px;">
        <path id="{cid}-route" d="M 24 46 Q 140 8 256 38" fill="none" stroke="{accent}" stroke-width="2.5" stroke-dasharray="260" stroke-dashoffset="260" />
        <circle cx="24" cy="46" r="5" fill="{primary}" />
        <circle cx="256" cy="38" r="5" fill="{accent}" />
      </svg>"""
        extra_tweens = f"""
      tl.fromTo("#{cid}-route", {{ strokeDashoffset: 260 }}, {{ strokeDashoffset: 0, duration: 0.55, ease: "power2.out" }}, 0.16);"""

    elif arch == "social_cta":
        body_html = f"""
      <div id="{cid}-cta" style="margin-top:6px;display:inline-flex;align-items:center;gap:6px;padding:4px 10px;border-radius:999px;background:rgba(79,140,255,0.22);border:1px solid {primary};font-size:{max(10, sub_px - 1)}px;font-weight:600;color:{text_col};">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="{accent}" stroke-width="2.2"><polyline points="20 6 9 17 4 12"/></svg>
        <span>Follow &amp; Explore</span>
      </div>"""
        extra_tweens = f"""
      tl.fromTo("#{cid}-cta", {{ opacity: 0, scale: 0.85 }}, {{ opacity: 1, scale: 1, duration: 0.3, ease: "back.out(1.6)" }}, 0.18);"""

    sub_div = (
        f'<div style="color:rgba(245,247,255,0.82);font-size:{sub_px}px;line-height:1.35;">{safe_sub}</div>'
        if safe_sub else ""
    )
    return f"""<template>
  <style>
    #root {{ position: absolute; inset: 0; background: transparent !important; overflow: hidden; pointer-events: none; }}
    #{cid}-clip {{ position: absolute; left: {left_pct}%; top: {top_pct}%; width: {width_pct}%; height: auto; pointer-events: none; }}
    #{cid}-card {{
      width: 100%; height: auto; box-sizing: border-box; padding: 14px 16px; border-radius: 12px;
      background: rgba(12, 16, 28, 0.82); border: 1px solid rgba(79, 140, 255, 0.32);
      box-shadow: 0 12px 30px rgba(0, 0, 0, 0.42); font-family: Inter, system-ui, sans-serif;
      display: flex; flex-direction: column; gap: 6px;
    }}
  </style>
  <div id="root" data-composition-id="{cid}" data-width="{width}" data-height="{height}">
    <div id="{cid}-clip" class="clip" data-start="0.00" data-duration="{dur:.2f}">
      <div id="{cid}-card">
        <div style="color:{accent};font-size:{kicker_px}px;font-weight:700;letter-spacing:0.08em;text-transform:uppercase;">{kicker}</div>
        <div style="color:{text_col};font-size:{title_px}px;font-weight:700;line-height:1.25;">{safe_title}</div>
        {sub_div}{body_html}
      </div>
    </div>
  </div>
  <script>
    (function () {{
      var tl = gsap.timeline({{ paused: true }});
      tl.fromTo("#{cid}-card", {{ opacity: 0, y: 16 }}, {{ opacity: 1, y: 0, duration: 0.34, ease: "power4.out" }}, 0);{extra_tweens}
      if ({dur:.2f} > 0.7) {{
        tl.to("#{cid}-card", {{ opacity: 0, y: -10, duration: 0.24, ease: "power2.in" }}, {exit_at:.3f});
      }}
      window.__timelines = window.__timelines || {{}};
      window.__timelines["{cid}"] = tl;
    }})();
  </script>
</template>"""
