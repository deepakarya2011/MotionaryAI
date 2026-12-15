"""HyperFrames composition generator & preview runtime for Voiceover to Motion.

Produces HyperFrames-compliant projects (``index.html``, ``overlay.html``,
``compositions/*.html``, ``compositions/captions.html``) with bundled GSAP
and an offline ``hf_preview_runtime.js`` bridge so desktop QWebEngineView
preview and HyperFrames headless CLI rendering agree frame-for-frame.
"""
from __future__ import annotations

import html as html_lib
import json
import re
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Dict, List, Optional, Sequence

from core.ai.base_provider import AIProviderError
from core.auto_captions import CaptionSegment
from core.auto_motion import _extract_json as extract_json_object
from core.hyperframes.bridge import detect_hyperframes_status
from core.voiceover_options import CaptionPreset, GenerationOptions, caption_placement, composition_plan

if TYPE_CHECKING:
    from core.voiceover_motion import PlanEntry

HF_PREVIEW_RUNTIME_JS = r"""/* Offline HyperFrames-compatible preview controller for MotionForge desktop preview.
 * Yields immediately when HyperFrames' own runtime (window.__hyperframes) is active.
 */
(function (global) {
  "use strict";

  function num(val, def) {
    var parsed = Number(val);
    return isFinite(parsed) ? parsed : def;
  }

  function clamp(v, lo, hi) {
    return v < lo ? lo : (v > hi ? hi : v);
  }

  function installShim() {
    if (global.__hyperframes) { return; }
    var rootEl = document.getElementById("root");
    if (!rootEl) { return; }
    var duration = Math.max(0.1, num(rootEl.getAttribute("data-duration"), 1));
    var fps = Math.max(1, num(rootEl.getAttribute("data-fps"), 30));
    var width = Math.max(2, num(rootEl.getAttribute("data-width"), 1920));
    var height = Math.max(2, num(rootEl.getAttribute("data-height"), 1080));
    global.__timelines = global.__timelines || {};

    var hosts = Array.prototype.slice.call(
      rootEl.querySelectorAll("[data-composition-src]")
    );
    var scenes = [];

    function loadSubComposition(host) {
      var src = host.getAttribute("data-composition-src");
      var compId = host.getAttribute("data-composition-id") || host.id;
      var cStart = num(host.getAttribute("data-start"), 0);
      var cDur = Math.max(0.05, num(host.getAttribute("data-duration"), duration));
      scenes.push({
        id: compId,
        host: host,
        start: cStart,
        duration: cDur,
        end: cStart + cDur,
        name: compId
      });
      if (!src) { return Promise.resolve(); }
      return fetch(src, { cache: "no-store" })
        .then(function (r) { return r.ok ? r.text() : ""; })
        .then(function (markup) {
          if (!markup) { return; }
          var parser = new DOMParser();
          var doc = parser.parseFromString(markup, "text/html");
          var tpl = doc.querySelector("template");
          var frag = tpl ? tpl.content.cloneNode(true) : null;
          if (!frag) { return; }
          var scripts = Array.prototype.slice.call(frag.querySelectorAll("script"));
          scripts.forEach(function (s) {
            if (s.parentNode) { s.parentNode.removeChild(s); }
          });
          host.innerHTML = "";
          host.appendChild(frag);
          scripts.forEach(function (s) {
            var code = s.textContent || "";
            if (!code.trim()) { return; }
            try {
              var sTag = document.createElement("script");
              sTag.textContent = code;
              host.appendChild(sTag);
            } catch (err) {
              if (global.console) { global.console.warn("HyperFrames script error:", err); }
            }
          });
        });
    }

    function initSourceVideo() {
      var video = document.getElementById("mf-source-video");
      if (!video) { return; }
      var previewSrc = video.getAttribute("data-preview-src") || "";
      var mp4Supported = false;
      try {
        mp4Supported = !!(video.canPlayType && video.canPlayType('video/mp4; codecs="avc1.42E01E"'));
      } catch (e) { mp4Supported = false; }
      function swapToPreview() {
        if (previewSrc && video.getAttribute("src") !== previewSrc) {
          video.setAttribute("src", previewSrc);
          try { video.load(); } catch (e) { }
        }
      }
      if (previewSrc && !mp4Supported) {
        swapToPreview();
      }
      video.addEventListener("error", swapToPreview);
      video.addEventListener("loadedmetadata", function () {
        syncVideo(state.time || 0);
      });
    }

    function syncVideo(t) {
      var video = document.getElementById("mf-source-video");
      if (!video) { return; }
      try {
        if (!video.paused) { video.pause(); }
        if (num(video.readyState, 0) < 1) { return; }
        var lim = isFinite(video.duration) && video.duration > 0 ? video.duration : Infinity;
        var tgt = clamp(num(t, 0), 0, lim);
        if (Math.abs(num(video.currentTime, 0) - tgt) > 0.025) {
          video.currentTime = tgt;
        }
      } catch (e) { }
    }

    function updateClips(container, localTime) {
      var clips = container.querySelectorAll(".clip");
      for (var i = 0; i < clips.length; i++) {
        var el = clips[i];
        var hidden = el.getAttribute("data-hidden") === "true";
        var s = num(el.getAttribute("data-start"), 0);
        var d = num(el.getAttribute("data-duration"), duration);
        var show = !hidden && localTime >= s - 1e-4 && localTime < s + d;
        el.style.visibility = show ? "visible" : "hidden";
      }
    }

    var state = { time: 0, playing: false };

    function renderAt(t) {
      var absT = clamp(num(t, 0), 0, duration);
      var mainTl = global.__timelines["main"];
      if (mainTl && typeof mainTl.seek === "function") {
        mainTl.seek(absT, false);
      }
      for (var i = 0; i < scenes.length; i++) {
        var sc = scenes[i];
        var hostHidden = sc.host.getAttribute("data-hidden") === "true";
        var active = !hostHidden && absT >= sc.start - 1e-4 && (
          absT < sc.end || (absT >= duration - 1e-4 && Math.abs(sc.end - duration) < 0.05)
        );
        sc.host.style.display = active ? "block" : "none";
        var local = clamp(absT - sc.start, 0, sc.duration);
        if (active) {
          updateClips(sc.host, local);
          var tl = global.__timelines[sc.id];
          if (tl && typeof tl.seek === "function") {
            tl.seek(local, false);
          }
        }
      }
      syncVideo(absT);
      state.time = absT;
      return absT;
    }

    initSourceVideo();
    var readyPromise = Promise.all(hosts.map(loadSubComposition)).then(function () {
      renderAt(0);
      return true;
    });

    global.MotionForge = {
      engine: "hyperframes",
      duration: duration,
      fps: fps,
      width: width,
      height: height,
      scenes: scenes,
      ready: function () { return readyPromise; },
      seek: renderAt,
      renderFrame: renderAt,
      time: function () { return state.time; },
      play: function () {
        state.playing = true;
      },
      pause: function () {
        state.playing = false;
      }
    };
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", installShim);
  } else {
    installShim();
  }
})(typeof window !== "undefined" ? window : this);
"""

_DANGEROUS_HF_PATTERNS = (
    re.compile(r"\beval\s*\(", re.I),
    re.compile(r"\bnew\s+Function\s*\(", re.I),
    re.compile(r"\brequestAnimationFrame\s*\(", re.I),
    re.compile(r"\bDate\.now\s*\(", re.I),
    re.compile(r"\bfetch\s*\(", re.I),
    re.compile(r"repeat\s*:\s*-1\b"),
)


_EXT_SCRIPT_RE = re.compile(
    r'<script\b[^>]*\bsrc=["\']https?://[^"\']*["\'][^>]*>\s*</script>',
    re.I,
)
_INLINE_SCRIPT_RE = re.compile(r"(<script\b[^>]*>)([\s\S]*?)(</script>)", re.I)


def _normalize_subcomposition_clips(content: str, scene_start: float, scene_duration: float) -> str:
    """Ensure ``.clip`` elements inside a sub-composition use local ``0..scene_duration`` time."""
    if scene_start <= 0.15:
        return content
    starts = [
        float(m.group(1))
        for m in re.finditer(r'class=["\'][^"\']*\bclip\b[^"\']*["\'][^>]*data-start=["\']([0-9.]+)["\']', content)
    ]
    if not starts:
        starts = [
            float(m.group(1))
            for m in re.finditer(r'data-start=["\']([0-9.]+)["\'][^>]*class=["\'][^"\']*\bclip\b', content)
        ]
    if not starts or min(starts) < scene_start - 0.15:
        return content

    def _shift(match: re.Match) -> str:
        val = float(match.group(2))
        local = max(0.0, min(max(0.0, scene_duration - 0.05), val - scene_start))
        return f'{match.group(1)}{local:.2f}{match.group(3)}'

    return re.sub(r'(data-start=["\'])([0-9.]+)(["\'])', _shift, content)


def _sanitize_subcomposition_html(content: str, scene_start: float = 0.0, scene_duration: float = 0.0) -> str:
    """Strip external CDN script fetches, normalize local clip times, and isolate scripts."""
    cleaned = _EXT_SCRIPT_RE.sub("", content)
    if scene_duration > 0:
        cleaned = _normalize_subcomposition_clips(cleaned, scene_start, scene_duration)

    def _wrap_script(match: re.Match) -> str:
        open_tag, body, close_tag = match.group(1), match.group(2), match.group(3)
        if 'src=' in open_tag.lower():
            return match.group(0)
        stripped = body.strip()
        if not stripped or stripped.startswith("(function"):
            return match.group(0)
        return f"{open_tag}\n(function () {{\n{stripped}\n}})();\n{close_tag}"

    return _INLINE_SCRIPT_RE.sub(_wrap_script, cleaned)


def parse_hyperframes_reply(raw: str, duration: float, width: int, height: int, fps: int) -> Dict[str, str]:
    """Parse and validate AI-generated HyperFrames ``compositions/*.html`` files."""
    if not (raw or "").strip():
        raise AIProviderError("AI returned an empty HyperFrames response.")
    data = extract_json_object(raw)
    if not isinstance(data, dict):
        raise AIProviderError("HyperFrames code response was not JSON.")
    raw_files = data.get("files")
    if not isinstance(raw_files, dict) or not raw_files:
        raise AIProviderError("HyperFrames response contained no files.")
    comp_files: Dict[str, str] = {}
    for name, content in raw_files.items():
        clean = str(name).replace("\\", "/").lstrip("/")
        if ".." in Path(clean).parts or not isinstance(content, str):
            continue
        if clean.startswith("compositions/") and clean.endswith(".html"):
            low = content.lower()
            if "<template" not in low or "</template>" not in low:
                raise AIProviderError(f"{clean}: HyperFrames sub-composition must wrap markup in <template>.")
            if "window.__timelines" not in content:
                raise AIProviderError(f"{clean}: must register window.__timelines[id].")
            if "data-composition-id" not in content:
                raise AIProviderError(f"{clean}: missing data-composition-id on #root.")
            for pat in _DANGEROUS_HF_PATTERNS:
                if pat.search(content):
                    raise AIProviderError(f"{clean}: forbidden non-deterministic or unsafe pattern ({pat.pattern}).")
            comp_files[clean] = _sanitize_subcomposition_html(content)
    if not comp_files:
        raise AIProviderError("HyperFrames response included no valid compositions/*.html sub-compositions.")
    return comp_files


def _classify_visual_kind(entry: PlanEntry, semantic_text: str) -> str:
    text = f"{entry.concept} {semantic_text}".lower()
    if any(k in text for k in ("agent", "architecture", "multi-agent", "orchestr")):
        return "agent_architecture"
    if any(k in text for k in ("api", "request", "response", "webhook", "endpoint", "http")):
        return "api_flow"
    if any(k in text for k in ("database", "storage", "vector", "memory", "sql", "cache")):
        return "database_flow"
    if re.search(r"\d+\s*%|\bcomparison\b|\bversus\b|\bvs\b|\bchart\b|\bstat", text):
        return "comparison_chart"
    if any(k in text for k in ("step", "process", "workflow", "pipeline", "first", "next", "phase")):
        return "process_steps"
    return "kinetic_headline"


def _concept_title(entry: PlanEntry, semantic_text: str) -> str:
    from core.voiceover_motion import devanagari_to_roman, has_devanagari  # noqa: PLC0415

    raw = str(entry.concept or "").strip()
    if raw and not raw.lower().startswith("visual for:"):
        clean = raw
    else:
        clean = str(semantic_text or entry.narration or entry.name).strip()
    if has_devanagari(clean):
        clean = devanagari_to_roman(clean)
    words = [w for w in re.split(r"\s+", clean) if w][:6]
    return " ".join(words) or entry.name


def _extract_numbers_for_chart(text: str) -> List[tuple[str, int]]:
    nums = [int(n) for n in re.findall(r"\b(\d{1,3})\s*%?", text) if 1 <= int(n) <= 100]
    if len(nums) >= 2:
        return [(f"Metric {i + 1}", min(100, val)) for i, val in enumerate(nums[:3])]
    if len(nums) == 1:
        v = min(100, nums[0])
        return [("Measured", v), ("Baseline", max(10, 100 - v))]
    return [("Throughput", 82), ("Efficiency", 64)]


def _safe_box_style(entry: PlanEntry, width: int, height: int) -> str:
    p = entry.placement or {}
    is_portrait = height > width
    if is_portrait:
        w = max(0.56, min(0.84, float(p.get("w") or 0.72)))
        x = max(0.06, min(0.90 - w, float(p.get("x") or 0.08)))
        y = max(0.22, min(0.56, float(p.get("y") or 0.24)))
    else:
        x = max(0.05, min(0.62, float(p.get("x") or 0.06)))
        y = max(0.06, min(0.58, float(p.get("y") or 0.10)))
        w = max(0.32, min(0.88 - x, float(p.get("w") or 0.44)))
    left_px = int(round(x * width))
    top_px = int(round(y * height))
    width_px = max(180, int(round(w * width)))
    return f"left:{left_px}px;top:{top_px}px;width:{width_px}px;"


def _render_scene_composition(
    entry: PlanEntry,
    semantic_text: str,
    palette: Dict[str, str],
    width: int,
    height: int,
) -> str:
    """Build a polished, self-contained HyperFrames GSAP ``<template>`` scene."""
    comp_id = re.sub(r"[^A-Za-z0-9_-]", "_", entry.scene_id) or f"scene_{entry.index + 1}"
    dur = max(0.3, round(float(entry.end) - float(entry.start), 3))
    primary = palette.get("primary") or "#3b82f6"
    accent = palette.get("accent") or "#f59e0b"
    text_col = palette.get("text") or "#ffffff"
    kind = _classify_visual_kind(entry, semantic_text)
    title = html_lib.escape(_concept_title(entry, semantic_text))
    box_css = _safe_box_style(entry, width, height)
    scale_f = max(0.55, min(1.3, min(width, height) / 720.0))
    title_px = max(16, int(round(28 * scale_f)))
    sub_px = max(11, int(round(14 * scale_f)))
    pad_px = max(10, int(round(18 * scale_f)))

    extra_html = ""
    extra_tweens = ""
    exit_at = max(0.25, dur - 0.25)

    if kind == "agent_architecture":
        extra_html = f"""
      <svg id="{comp_id}-svg" viewBox="0 0 340 84" style="width:100%;height:auto;margin-top:8px;overflow:visible;">
        <line id="{comp_id}-l1" x1="68" y1="42" x2="140" y2="42" stroke="{primary}" stroke-width="2.5" stroke-dasharray="60" stroke-dashoffset="60" />
        <line id="{comp_id}-l2" x1="200" y1="42" x2="272" y2="42" stroke="{accent}" stroke-width="2.5" stroke-dasharray="60" stroke-dashoffset="60" />
        <rect id="{comp_id}-n1" x="6" y="18" width="62" height="48" rx="10" fill="rgba(59,130,246,0.22)" stroke="{primary}" stroke-width="1.8" />
        <rect id="{comp_id}-n2" x="140" y="12" width="60" height="60" rx="12" fill="rgba(245,158,11,0.22)" stroke="{accent}" stroke-width="1.8" />
        <rect id="{comp_id}-n3" x="272" y="18" width="62" height="48" rx="10" fill="rgba(16,185,129,0.22)" stroke="#10b981" stroke-width="1.8" />
        <text x="37" y="46" text-anchor="middle" fill="{text_col}" font-size="11" font-family="Inter,sans-serif" font-weight="600">Agent</text>
        <text x="170" y="46" text-anchor="middle" fill="{text_col}" font-size="11" font-family="Inter,sans-serif" font-weight="600">Tools</text>
        <text x="303" y="46" text-anchor="middle" fill="{text_col}" font-size="11" font-family="Inter,sans-serif" font-weight="600">Output</text>
      </svg>"""
        extra_tweens = f"""
      tl.fromTo("#{comp_id}-n1", {{ opacity: 0, scale: 0.85 }}, {{ opacity: 1, scale: 1, duration: 0.28, ease: "power3.out" }}, 0.12);
      tl.fromTo("#{comp_id}-l1", {{ strokeDashoffset: 60 }}, {{ strokeDashoffset: 0, duration: 0.3, ease: "power2.out" }}, 0.25);
      tl.fromTo("#{comp_id}-n2", {{ opacity: 0, scale: 0.85 }}, {{ opacity: 1, scale: 1, duration: 0.28, ease: "back.out(1.4)" }}, 0.35);
      tl.fromTo("#{comp_id}-l2", {{ strokeDashoffset: 60 }}, {{ strokeDashoffset: 0, duration: 0.3, ease: "power2.out" }}, 0.48);
      tl.fromTo("#{comp_id}-n3", {{ opacity: 0, scale: 0.85 }}, {{ opacity: 1, scale: 1, duration: 0.28, ease: "power3.out" }}, 0.58);"""
    elif kind == "api_flow":
        extra_html = f"""
      <svg id="{comp_id}-svg" viewBox="0 0 340 72" style="width:100%;height:auto;margin-top:8px;">
        <rect x="6" y="16" width="82" height="40" rx="8" fill="rgba(59,130,246,0.22)" stroke="{primary}" stroke-width="1.6" />
        <rect x="252" y="16" width="82" height="40" rx="8" fill="rgba(245,158,11,0.22)" stroke="{accent}" stroke-width="1.6" />
        <line x1="92" y1="30" x2="246" y2="30" stroke="{primary}" stroke-width="2" />
        <line x1="246" y1="44" x2="92" y2="44" stroke="{accent}" stroke-width="2" />
        <circle id="{comp_id}-req" cx="96" cy="30" r="5" fill="{primary}" />
        <circle id="{comp_id}-res" cx="242" cy="44" r="5" fill="{accent}" />
        <text x="47" y="40" text-anchor="middle" fill="{text_col}" font-size="11" font-family="Inter,sans-serif" font-weight="600">Client</text>
        <text x="293" y="40" text-anchor="middle" fill="{text_col}" font-size="11" font-family="Inter,sans-serif" font-weight="600">API</text>
      </svg>"""
        extra_tweens = f"""
      tl.fromTo("#{comp_id}-req", {{ x: 0, opacity: 0 }}, {{ x: 146, opacity: 1, duration: 0.45, ease: "power2.inOut" }}, 0.15);
      tl.fromTo("#{comp_id}-res", {{ x: 0, opacity: 0 }}, {{ x: -146, opacity: 1, duration: 0.45, ease: "power2.inOut" }}, 0.45);"""
    elif kind == "database_flow":
        extra_html = f"""
      <svg id="{comp_id}-svg" viewBox="0 0 300 78" style="width:100%;height:auto;margin-top:8px;">
        <ellipse cx="48" cy="20" rx="34" ry="10" fill="rgba(59,130,246,0.28)" stroke="{primary}" stroke-width="1.6" />
        <path d="M14 20 v36 c0 6 68 6 68 0 v-36" fill="rgba(15,23,42,0.55)" stroke="{primary}" stroke-width="1.6" />
        <ellipse cx="48" cy="56" rx="34" ry="10" fill="none" stroke="{primary}" stroke-width="1.4" />
        <rect id="{comp_id}-dbar1" x="108" y="18" width="170" height="14" rx="5" fill="{primary}" />
        <rect id="{comp_id}-dbar2" x="108" y="42" width="136" height="14" rx="5" fill="{accent}" />
      </svg>"""
        extra_tweens = f"""
      tl.fromTo("#{comp_id}-dbar1", {{ scaleX: 0.05, opacity: 0, transformOrigin: "left center" }}, {{ scaleX: 1, opacity: 0.9, duration: 0.42, ease: "power3.out" }}, 0.18);
      tl.fromTo("#{comp_id}-dbar2", {{ scaleX: 0.05, opacity: 0, transformOrigin: "left center" }}, {{ scaleX: 1, opacity: 0.9, duration: 0.42, ease: "power3.out" }}, 0.34);"""
    elif kind == "comparison_chart":
        bars = _extract_numbers_for_chart(f"{entry.narration} {semantic_text}")
        svg_bars = []
        tweens = []
        for idx, (label, val) in enumerate(bars):
            y_pos = 10 + idx * 24
            w_bar = max(24, int(round(val * 1.9)))
            svg_bars.append(
                f'<text x="4" y="{y_pos + 12}" fill="{text_col}" font-size="10" font-family="Inter,sans-serif">{html_lib.escape(label)}</text>'
                f'<rect id="{comp_id}-b{idx}" x="76" y="{y_pos}" width="{w_bar}" height="15" rx="4" '
                f'fill="{primary if idx == 0 else accent}" />'
                f'<text x="{84 + w_bar}" y="{y_pos + 12}" fill="{text_col}" font-size="10" font-family="Inter,sans-serif" font-variant-numeric="tabular-nums">{val}%</text>'
            )
            tweens.append(
                f'tl.fromTo("#{comp_id}-b{idx}", {{ scaleX: 0.05, opacity: 0, transformOrigin: "left center" }}, '
                f'{{ scaleX: 1, opacity: 1, duration: 0.45, ease: "power3.out" }}, {0.15 + idx * 0.12:.2f});'
            )
        extra_html = f'<svg viewBox="0 0 320 {16 + len(bars) * 24}" style="width:100%;height:auto;margin-top:8px;">{"".join(svg_bars)}</svg>'
        extra_tweens = "\n      ".join(tweens)
    elif kind == "process_steps":
        extra_html = f"""
      <div style="display:flex;gap:8px;margin-top:8px;">
        <div id="{comp_id}-s1" style="flex:1;padding:6px 8px;border-radius:6px;background:rgba(59,130,246,0.22);border:1px solid {primary};font-size:{sub_px}px;color:{text_col};">01 Input</div>
        <div id="{comp_id}-s2" style="flex:1;padding:6px 8px;border-radius:6px;background:rgba(245,158,11,0.22);border:1px solid {accent};font-size:{sub_px}px;color:{text_col};">02 Process</div>
        <div id="{comp_id}-s3" style="flex:1;padding:6px 8px;border-radius:6px;background:rgba(16,185,129,0.22);border:1px solid #10b981;font-size:{sub_px}px;color:{text_col};">03 Output</div>
      </div>"""
        extra_tweens = f"""
      tl.fromTo("#{comp_id}-s1", {{ opacity: 0, y: 12 }}, {{ opacity: 1, y: 0, duration: 0.28, ease: "power3.out" }}, 0.12);
      tl.fromTo("#{comp_id}-s2", {{ opacity: 0, y: 12 }}, {{ opacity: 1, y: 0, duration: 0.28, ease: "power3.out" }}, 0.26);
      tl.fromTo("#{comp_id}-s3", {{ opacity: 0, y: 12 }}, {{ opacity: 1, y: 0, duration: 0.28, ease: "power3.out" }}, 0.40);"""

    return f"""<template>
  <style>
    #root {{
      position: absolute;
      inset: 0;
      background: transparent !important;
      overflow: hidden;
      pointer-events: none;
    }}
    #{comp_id}-clip {{
      position: absolute;
      {box_css}
      pointer-events: none;
    }}
    #{comp_id}-card {{
      padding: {pad_px}px;
      border-radius: 12px;
      background: rgba(12, 16, 28, 0.78);
      border: 1px solid rgba(255, 255, 255, 0.16);
      box-shadow: 0 12px 32px rgba(0, 0, 0, 0.35);
      font-family: Inter, 'Segoe UI', Arial, sans-serif;
    }}
    #{comp_id}-kicker {{
      font-size: {max(10, sub_px - 1)}px;
      font-weight: 700;
      letter-spacing: 0.08em;
      text-transform: uppercase;
      color: {accent};
      margin-bottom: 4px;
    }}
    #{comp_id}-title {{
      font-size: {title_px}px;
      font-weight: 700;
      line-height: 1.18;
      color: {text_col};
      margin: 0;
    }}
  </style>
  <div id="root" data-composition-id="{comp_id}" data-width="{width}" data-height="{height}">
    <div id="{comp_id}-clip" class="clip" data-start="0" data-duration="{dur}">
      <div id="{comp_id}-card">
        <div id="{comp_id}-kicker">{html_lib.escape(kind.replace('_', ' '))}</div>
        <div id="{comp_id}-title">{title}</div>
        {extra_html}
      </div>
    </div>
  </div>
  <script>
    (function () {{
      var tl = gsap.timeline({{ paused: true }});
      tl.fromTo(
        "#{comp_id}-card",
        {{ opacity: 0, y: 18 }},
        {{ opacity: 1, y: 0, duration: 0.34, ease: "power4.out" }},
        0
      );{extra_tweens}
      if ({dur} > 0.7) {{
        tl.to("#{comp_id}-card", {{ opacity: 0, y: -10, duration: 0.22, ease: "power2.in" }}, {exit_at:.3f});
      }}
      window.__timelines = window.__timelines || {{}};
      window.__timelines["{comp_id}"] = tl;
    }})();
  </script>
</template>
"""


def _hex_to_rgba(hex_col: str, alpha: float) -> str:
    h = str(hex_col or "#0a0e18").strip().lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    if len(h) != 6:
        return f"rgba(10, 14, 24, {alpha:.2f})"
    try:
        r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
        return f"rgba({r}, {g}, {b}, {max(0.0, min(1.0, alpha)):.2f})"
    except ValueError:
        return f"rgba(10, 14, 24, {alpha:.2f})"


_CAPTION_FONTS = {
    "geometric": "Inter, 'Segoe UI', Arial, sans-serif",
    "condensed": "'Arial Narrow', Impact, 'Segoe UI', sans-serif",
    "serif": "Georgia, 'Times New Roman', serif",
    "mono": "'JetBrains Mono', Consolas, 'Courier New', monospace",
}


def _render_captions_composition(
    captions: Sequence[CaptionSegment],
    preset: CaptionPreset,
    width: int,
    height: int,
    duration: float,
    tracks=None,
) -> str:
    """Build dedicated Layer 3 HyperFrames sub-composition across all 48 presets."""
    from core.voiceover_motion import devanagari_to_roman, has_devanagari  # noqa: PLC0415

    placement = caption_placement(preset)
    top_pct = round(float(placement.get("y") or 0.78) * 100.0, 2)
    if tracks is not None and not tracks.is_empty():
        from core.face_tracking import protected_rects, safe_band

        band = safe_band(protected_rects(tracks, max(0.0, duration / 2)))
        if band is not None:
            top_pct = round(float(band.get("y") or 0.78) * 100.0, 2)
    short_side = min(width, height)
    font_px = max(14, min(48, int(round(float(preset.size_ratio or 0.042) * short_side * (1.06 if height > width else 1.0)))))
    color = preset.color or "#ffffff"
    hi_color = preset.highlight or "#ffd166"
    font_css = _CAPTION_FONTS.get(preset.font, _CAPTION_FONTS["geometric"])
    ls_css = f"letter-spacing: {float(preset.letter_spacing or 0.0):.3f}em;" if preset.letter_spacing else ""
    outline_px = float(getattr(preset, "outline_px", 0.0) or 0.0)
    outline_col = getattr(preset, "outline_color", "#000000") or "#000000"
    glow_col = getattr(preset, "glow_color", "") or ""
    grad_css = getattr(preset, "gradient_css", "") or ""
    pill_rad = int(getattr(preset, "pill_radius", 8) or 8)
    word_mode = str(getattr(preset, "word_mode", "line") or "line")

    if preset.band:
        bg_band = _hex_to_rgba(preset.band_color, float(preset.band_alpha or 0.75))
    elif outline_px > 0:
        bg_band = "transparent"
    else:
        bg_band = "rgba(10, 14, 24, 0.56)"

    shadow_parts = ["0 2px 8px rgba(0, 0, 0, 0.65)"]
    if glow_col:
        shadow_parts.append(f"0 0 14px {glow_col}")
    stroke_css = f"-webkit-text-stroke: {outline_px:.1f}px {outline_col}; paint-order: stroke fill;" if outline_px > 0 else ""
    grad_span_css = (
        f"background: {grad_css}; -webkit-background-clip: text; background-clip: text; color: transparent;"
        if grad_css else ""
    )

    anim = str(preset.animation or "fade_up")
    from_vars = "{ opacity: 0, y: 10 }"
    to_vars = '{ opacity: 1, y: 0, duration: 0.16, ease: "power3.out" }'
    if anim in ("pop", "bounce", "zoom"):
        from_vars = "{ opacity: 0, scale: 0.84, y: 8 }"
        ease = "back.out(1.9)" if anim == "bounce" else "back.out(1.4)"
        to_vars = f'{{ opacity: 1, scale: 1, y: 0, duration: 0.18, ease: "{ease}" }}'
    elif anim in ("slide_left", "wipe"):
        from_vars = "{ opacity: 0, x: -18 }"
        to_vars = '{ opacity: 1, x: 0, duration: 0.20, ease: "power3.out" }'
    elif anim == "3d":
        from_vars = "{ opacity: 0, rotationX: -45, y: 12 }"
        to_vars = '{ opacity: 1, rotationX: 0, y: 0, duration: 0.22, ease: "power3.out" }'
    elif anim in ("glitch", "shake"):
        from_vars = "{ opacity: 0, x: -12, skewX: 8 }"
        to_vars = '{ opacity: 1, x: 0, skewX: 0, duration: 0.14, ease: "power4.out" }'

    clips_html: List[str] = []
    tweens: List[str] = []
    for idx, cap in enumerate(captions or []):
        start = round(max(0.0, float(cap.start)), 3)
        end = round(min(duration, max(start + 0.08, float(cap.end))), 3)
        dur = round(end - start, 3)
        text = str(cap.text or "").strip()
        if has_devanagari(text):
            text = devanagari_to_roman(text)
        if preset.upper_case:
            text = text.upper()
        if not text:
            continue
        cid = f"cap_{idx + 1}"
        words_list = text.split()
        emph_set = {w.strip(".,!?:;\"'()[]").lower() for w in (cap.emphasized or [])}
        use_word_spans = bool(words_list) and (word_mode != "line" or bool(preset.highlight))

        if use_word_spans:
            spans = []
            raw_words = [w for w in (cap.words or []) if not has_devanagari(str(w.get("text") or ""))]
            n_words = max(1, len(words_list))
            step = dur / n_words
            for wi, wtext in enumerate(words_list):
                wid = f"{cid}-w{wi}"
                wclean = wtext.strip(".,!?:;\"'()[]").lower()
                is_emph = bool(wclean and wclean in emph_set)
                base_col = hi_color if (word_mode == "line" and is_emph) else color
                extra_w_css = f"color:{base_col};"
                spans.append(f'<span id="{wid}" class="hf-cap-w" style="{extra_w_css}">{html_lib.escape(wtext)}</span>')
                if word_mode in ("karaoke", "word-highlight", "scaling-words", "pill-sweep", "underline", "typewriter"):
                    if wi < len(raw_words):
                        ws = round(max(start, min(end - 0.04, float(raw_words[wi].get("start") or (start + wi * step)))), 3)
                    else:
                        ws = round(start + wi * step, 3)
                    wdur = max(0.08, round(step * 0.9, 3))
                    if word_mode == "scaling-words":
                        tweens.append(f'      tl.fromTo("#{wid}", {{ scale: 1, color: "{color}" }}, {{ scale: 1.14, color: "{hi_color}", duration: {min(0.14, wdur):.3f}, ease: "back.out(1.6)" }}, {ws});')
                    elif word_mode == "pill-sweep":
                        tweens.append(f'      tl.fromTo("#{wid}", {{ backgroundColor: "transparent", color: "{color}" }}, {{ backgroundColor: "{hi_color}", color: "#0b0f19", duration: {min(0.12, wdur):.3f} }}, {ws});')
                    elif word_mode == "underline":
                        tweens.append(f'      tl.fromTo("#{wid}", {{ borderBottomColor: "transparent", color: "{color}" }}, {{ borderBottomColor: "{hi_color}", color: "{hi_color}", duration: {min(0.14, wdur):.3f} }}, {ws});')
                    elif word_mode == "typewriter":
                        tweens.append(f'      tl.fromTo("#{wid}", {{ opacity: 0 }}, {{ opacity: 1, duration: 0.06 }}, {ws});')
                    else:
                        tweens.append(f'      tl.fromTo("#{wid}", {{ color: "{color}" }}, {{ color: "{hi_color}", duration: {min(0.14, wdur):.3f} }}, {ws});')
            inner_html = " ".join(spans)
        else:
            inner_html = f'<span class="hf-cap-txt" style="{grad_span_css}">{html_lib.escape(text)}</span>'

        clips_html.append(
            f'    <div id="{cid}" class="clip hf-cap-line" data-start="{start}" data-duration="{dur}">\n'
            f'      <span id="{cid}-pill" class="hf-cap-pill">{inner_html}</span>\n'
            f"    </div>"
        )
        tweens.append(f'      tl.fromTo("#{cid}-pill", {from_vars}, {to_vars}, {start});')
        if dur > 0.3:
            tweens.append(
                f'      tl.to("#{cid}-pill", {{ opacity: 0, duration: 0.12, ease: "power2.in" }}, {round(end - 0.12, 3)});'
            )

    return f"""<template>
  <style>
    #root {{
      position: absolute;
      inset: 0;
      background: transparent !important;
      overflow: hidden;
      pointer-events: none;
      perspective: 700px;
    }}
    .hf-cap-line {{
      position: absolute;
      left: 7%;
      width: 86%;
      top: {top_pct}%;
      text-align: center;
      pointer-events: none;
    }}
    .hf-cap-pill {{
      display: inline-block;
      max-width: 100%;
      box-sizing: border-box;
      white-space: normal;
      overflow-wrap: break-word;
      padding: 6px 14px;
      border-radius: {pill_rad}px;
      background: {bg_band};
      color: {color};
      font-family: {font_css};
      font-size: {font_px}px;
      font-weight: {preset.weight or '700'};
      {ls_css}
      line-height: 1.28;
      text-shadow: {", ".join(shadow_parts)};
      {stroke_css}
    }}
    .hf-cap-w {{
      display: inline-block;
      padding: 0 2px;
      border-radius: 4px;
      border-bottom: 3px solid transparent;
    }}
  </style>
  <div id="root" data-composition-id="captions" data-width="{width}" data-height="{height}">
{chr(10).join(clips_html)}
  </div>
  <script>
    (function () {{
      var tl = gsap.timeline({{ paused: true }});
{chr(10).join(tweens)}
      window.__timelines = window.__timelines || {{}};
      window.__timelines["captions"] = tl;
    }})();
  </script>
</template>
"""


def _build_master_html(
    plan: Sequence[PlanEntry],
    options: GenerationOptions,
    palette: Dict[str, str],
    width: int,
    height: int,
    fps: int,
    duration: float,
    source_video_rel: str = "",
    overlay_only: bool = False,
    fit: str = "cover",
    preview_video_rel: str = "",
) -> str:
    """Build HyperFrames root HTML (``index.html`` with Layer 1 video, or ``overlay.html`` alpha-only)."""
    comp = composition_plan(options, bool(source_video_rel))
    show_video = (not overlay_only) and comp["include_video"] and bool(source_video_rel)
    if overlay_only or comp["include_video"] or comp["transparent"]:
        bg_css = "transparent !important"
    else:
        bg_css = (
            f"linear-gradient(135deg, {palette.get('background', '#0b0f16')}, "
            f"{palette.get('surface', '#1b2a4a')})"
        )

    hosts: List[str] = []
    if show_video:
        preview_attr = (
            f'data-preview-src="{html_lib.escape(preview_video_rel)}" '
            if preview_video_rel else ""
        )
        hosts.append(
            f'      <video id="mf-source-video" class="clip" src="{html_lib.escape(source_video_rel)}" '
            f'{preview_attr}muted playsinline preload="auto" data-start="0" data-duration="{duration:.4f}" '
            f'data-track-index="0" style="position:absolute;left:0;top:0;width:100%;height:100%;object-fit:{fit};z-index:0;"></video>'
        )

    gfx_hidden = ' data-hidden="true"' if not options.generate_motion_graphics else ""
    cap_hidden = ' data-hidden="true"' if not options.generate_captions else ""

    for entry in plan:
        comp_id = re.sub(r"[^A-Za-z0-9_-]", "_", entry.scene_id) or f"scene_{entry.index + 1}"
        dur = max(0.05, round(float(entry.end) - float(entry.start), 4))
        hosts.append(
            f'      <div id="{comp_id}" class="clip" data-composition-id="{comp_id}" '
            f'data-composition-src="compositions/{comp_id}.html" data-start="{float(entry.start):.4f}" '
            f'data-duration="{dur}" data-track-index="1" data-track-kind="graphics" '
            f'data-width="{width}" data-height="{height}"{gfx_hidden} '
            f'style="position:absolute;inset:0;z-index:2;pointer-events:none;"></div>'
        )

    hosts.append(
        f'      <div id="captions" class="clip" data-composition-id="captions" '
        f'data-composition-src="compositions/captions.html" data-start="0" '
        f'data-duration="{duration:.4f}" data-track-index="2" data-track-kind="captions" '
        f'data-width="{width}" data-height="{height}"{cap_hidden} '
        f'style="position:absolute;inset:0;z-index:10;pointer-events:none;"></div>'
    )

    return f"""<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8" />
    <meta name="viewport" content="width={width}, height={height}" />
    <title>MotionForge — Voiceover to Motion (HyperFrames)</title>
    <script src="lib/gsap.min.js"></script>
    <style>
      * {{ margin: 0; padding: 0; box-sizing: border-box; }}
      html, body {{
        margin: 0;
        width: {width}px;
        height: {height}px;
        overflow: hidden;
        background: {bg_css};
      }}
      #root {{
        position: relative;
        width: {width}px;
        height: {height}px;
        overflow: hidden;
        background: {bg_css};
      }}
    </style>
  </head>
  <body>
    <div
      id="root"
      data-composition-id="main"
      data-start="0"
      data-duration="{duration:.4f}"
      data-width="{width}"
      data-height="{height}"
      data-fps="{fps}"
    >
{chr(10).join(hosts)}
    </div>
    <script>
      window.__timelines = window.__timelines || {{}};
      window.__timelines["main"] = gsap.timeline({{ paused: true }});
    </script>
    <script src="hf_preview_runtime.js"></script>
  </body>
</html>
"""


def build_hyperframes_project(
    project_dir: Path,
    plan: Sequence[PlanEntry],
    captions: Sequence[CaptionSegment],
    semantic_segments: Sequence[Dict],
    options: GenerationOptions,
    preset: CaptionPreset,
    palette: Dict[str, str],
    width: int,
    height: int,
    fps: int,
    duration: float,
    source_video_rel: str = "",
    understanding=None,
    ai_files: Optional[Dict[str, str]] = None,
    assets: Sequence[str] = (),
) -> Dict[str, str]:
    """Write a complete HyperFrames Voiceover-to-Motion project cleanly to ``project_dir``."""
    project_dir = Path(project_dir)
    (project_dir / "compositions").mkdir(parents=True, exist_ok=True)
    (project_dir / "lib").mkdir(parents=True, exist_ok=True)

    status = detect_hyperframes_status()
    if status.gsap_path and Path(status.gsap_path).is_file():
        shutil.copy2(status.gsap_path, project_dir / "lib" / "gsap.min.js")

    written: Dict[str, str] = {}
    ai_map = {str(k).replace("\\", "/"): v for k, v in (ai_files or {}).items()}
    sem_rows = list(semantic_segments or [])
    img_assets = [
        str(a).replace("\\", "/") for a in (assets or ())
        if str(a).lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".svg"))
    ]
    ar_label = "9:16" if height > width else ("1:1" if abs(width - height) <= 2 else "16:9")

    for entry in plan:
        comp_id = re.sub(r"[^A-Za-z0-9_-]", "_", entry.scene_id) or f"scene_{entry.index + 1}"
        rel_comp = f"compositions/{comp_id}.html"
        matching_sem = " ".join(
            str(s.get("text") or "").strip() for s in sem_rows
            if float(s.get("start") or 0) < entry.end - 0.01 and float(s.get("end") or 0) > entry.start + 0.01
        ).strip()
        content = ai_map.get(rel_comp)
        if content:
            dur = max(0.05, float(entry.end) - float(entry.start))
            content = _normalize_subcomposition_clips(content, float(entry.start), dur)
        else:
            from core.hyperframes.adapters import render_registry_composition  # noqa: PLC0415
            from core.hyperframes.registry import search_motion_registry  # noqa: PLC0415

            q = f"{entry.concept} {matching_sem} {entry.graphic_type}"
            matches = search_motion_registry(q, aspect_ratio=ar_label, has_assets=bool(img_assets), limit=1)
            meta = matches[0] if matches else None
            chosen_asset = img_assets[entry.index % len(img_assets)] if (img_assets and entry.index in (0, 2, 4)) else ""
            if meta is not None or chosen_asset:
                dur = max(0.3, float(entry.end) - float(entry.start))
                content = render_registry_composition(
                    comp_id,
                    _concept_title(entry, matching_sem),
                    matching_sem[:95] if matching_sem else "",
                    entry_meta=meta,
                    placement=entry.placement,
                    width=width,
                    height=height,
                    duration=dur,
                    palette=palette,
                    asset_src=chosen_asset,
                )
            else:
                content = _render_scene_composition(entry, matching_sem, palette, width, height)
        (project_dir / rel_comp).write_text(content, encoding="utf-8", newline="\n")
        written[rel_comp] = content

    captions_html = ai_map.get("compositions/captions.html") or _render_captions_composition(
        captions, preset, width, height, duration,
        tracks=getattr(understanding, "face_tracks", None),
    )
    (project_dir / "compositions" / "captions.html").write_text(
        captions_html, encoding="utf-8", newline="\n"
    )
    written["compositions/captions.html"] = captions_html

    (project_dir / "hf_preview_runtime.js").write_text(
        HF_PREVIEW_RUNTIME_JS, encoding="utf-8", newline="\n"
    )
    written["hf_preview_runtime.js"] = HF_PREVIEW_RUNTIME_JS

    preview_rel = "assets/media/preview.webm" if (project_dir / "assets" / "media" / "preview.webm").is_file() else ""
    index_html = _build_master_html(
        plan, options, palette, width, height, fps, duration,
        source_video_rel=source_video_rel, overlay_only=False,
        preview_video_rel=preview_rel,
    )
    (project_dir / "index.html").write_text(index_html, encoding="utf-8", newline="\n")
    written["index.html"] = index_html

    hf_config = {
        "engine": "hyperframes",
        "license": "Apache-2.0",
        "width": int(width),
        "height": int(height),
        "fps": int(fps),
        "duration": round(float(duration), 4),
    }
    (project_dir / "hyperframes.json").write_text(
        json.dumps(hf_config, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n"
    )
    return written


def is_hyperframes_project(project_dir: Path) -> bool:
    """True strictly for Voiceover-to-Motion HyperFrames projects."""
    cfg_path = Path(project_dir) / "motionforge.json"
    if not cfg_path.is_file():
        return False
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return False
    return str(cfg.get("vo2m_engine") or cfg.get("engine") or "") == "hyperframes"


def _set_host_hidden(tag_html: str, hidden: bool) -> str:
    cleaned = re.sub(r'\s+data-hidden="[^"]*"', "", tag_html)
    if hidden:
        cleaned = re.sub(r">", ' data-hidden="true">', cleaned, count=1)
    return cleaned


def update_hyperframes_layer_toggles(
    project_dir: Path,
    options: GenerationOptions,
    palette: Optional[Dict[str, str]] = None,
    source_video_rel: str = "",
) -> bool:
    """Update ``index.html`` & ``overlay.html`` cleanly when background/graphics/caption toggles change."""
    project_dir = Path(project_dir)
    index_path = project_dir / "index.html"
    if not index_path.is_file():
        return False
    palette = palette or {"background": "#0b0f16", "surface": "#1b2a4a"}
    html_text = index_path.read_text(encoding="utf-8")

    # Toggle graphics and captions hosts cleanly via data-hidden="true".
    html_text = re.sub(
        r'<div\b[^>]*data-track-kind="graphics"[^>]*>',
        lambda m: _set_host_hidden(m.group(0), not options.generate_motion_graphics),
        html_text,
    )
    html_text = re.sub(
        r'<div\b[^>]*data-track-kind="captions"[^>]*>',
        lambda m: _set_host_hidden(m.group(0), not options.generate_captions),
        html_text,
    )

    comp = composition_plan(options, bool(source_video_rel))
    if comp["include_video"] and source_video_rel:
        bg_css = "transparent !important"
        preview_rel = "assets/media/preview.webm" if (project_dir / "assets" / "media" / "preview.webm").is_file() else ""
        preview_attr = f'data-preview-src="{html_lib.escape(preview_rel)}" ' if preview_rel else ""
        if 'id="mf-source-video"' not in html_text:
            video_tag = (
                f'      <video id="mf-source-video" class="clip" src="{html_lib.escape(source_video_rel)}" '
                f'{preview_attr}muted playsinline preload="auto" data-start="0" data-track-index="0" '
                f'style="position:absolute;left:0;top:0;width:100%;height:100%;object-fit:cover;z-index:0;"></video>\n'
            )
            html_text = re.sub(r'(<div\b[^>]*id="root"[^>]*>\s*)', r"\1" + video_tag, html_text, count=1)
        else:
            html_text = re.sub(
                r'<video\b[^>]*id="mf-source-video"[^>]*>',
                lambda m: _set_host_hidden(m.group(0), False),
                html_text,
            )
    else:
        bg_css = (
            "transparent !important" if comp["transparent"]
            else f"linear-gradient(135deg, {palette.get('background', '#0b0f16')}, {palette.get('surface', '#1b2a4a')})"
        )
        html_text = re.sub(
            r'<video\b[^>]*id="mf-source-video"[^>]*>\s*(?:</video>)?\s*',
            "",
            html_text,
        )

    html_text = re.sub(
        r"(background:\s*)([^;]+)(;)",
        lambda m: m.group(1) + bg_css + m.group(3),
        html_text,
        count=2,
    )
    tmp = index_path.with_suffix(".html.tmp")
    tmp.write_text(html_text, encoding="utf-8", newline="\n")
    tmp.replace(index_path)
    return True
