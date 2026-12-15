'''Canvas-bound design contract + graphic containment enforcement.

Complements ``rule_engine.py`` (which enforces canvas *dimensions*) with what is
missing: **where and how big every graphic element is inside that canvas**.

Three layers, in the order they run during a generation:

1. :func:`canvas_spec` — the normalized design space (0..1 everywhere), the safe
   area and the hard limits handed to the model as structured data.
2. :func:`inject_containment_runtime` — a small, dependency-free script written
   into the generated project.  At seek time it computes every visible element's
   real box *in canvas pixels* and, if it escapes, rescales it (aspect kept)
   and/or nudges it back inside, then reports what it changed.
3. :meth:`ContainmentReport` — parsed back by the worker, so an unsatisfied
   element is reported instead of silently cropped.

Why a runtime pass is required: the AI's CSS cannot be trusted to be
canvas-relative, and text wraps/shrinks unpredictably at authoring time.  The
runtime measures the *rendered* box, which is the only trustworthy source.
'''
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Dict, List, Optional

# Default content safe area: 5 % of each canvas dimension.
DEFAULT_SAFE_INSET = 0.05

#: Elements that carry essential content and must stay inside the safe area.
ESSENTIAL_SELECTOR = ".mf-essential, [data-mf-essential], .card, .panel, .hud-panel, h1, h2, h3, p"

RUNTIME_NAME = "mf_containment.js"


# ---------------------------------------------------------------------------
# 1. Normalized design spec
# ---------------------------------------------------------------------------
def canvas_spec(width: int, height: int, safe_inset: float = DEFAULT_SAFE_INSET) -> Dict:
    '''The coordinate contract: everything is expressed in 0..1 canvas units.'''
    inset = max(0.0, min(0.2, float(safe_inset)))
    safe = {
        "x": round(inset, 4), "y": round(inset, 4),
        "w": round(1 - 2 * inset, 4), "h": round(1 - 2 * inset, 4),
    }
    return {
        "canvas": {"width": int(width), "height": int(height),
                   "aspect": round(width / height, 5) if height else 1.0},
        "coordinate_space": "normalized",
        "units": {
            "x": "0 = left edge, 1 = right edge, 0.5 = horizontal centre",
            "y": "0 = top edge, 1 = bottom edge, 0.5 = vertical centre",
            "w": "0..1 fraction of canvas width",
            "h": "0..1 fraction of canvas height",
            "origin": "top-left of the element box",
        },
        "safe_area": safe,
        "safe_area_px": {
            "x": int(round(width * safe["x"])), "y": int(round(height * safe["y"])),
            "w": int(round(width * safe["w"])), "h": int(round(height * safe["h"])),
        },
        "limits": {
            "essential_max_w": safe["w"],
            "essential_max_h": safe["h"],
            "decorative_may_touch_edge": True,
            "no_viewport_coordinates": True,
        },
        "contract": [
            "Design ONLY inside the output canvas: every position, size and animation path is "
            "expressed in canvas-relative normalized units (0..1), never in viewport pixels.",
            "The canvas is the design area. The website viewport (e.g. 1440x900) is irrelevant to "
            "motion-graphics layout and must never be used to compute an element's position or size.",
            "Every essential element (heading, card, panel, logo, CTA, main icon) must fit fully "
            "inside the safe area (x=0.05..0.95, y=0.05..0.95).",
            "Cards and panels: width 0.4..0.9 of canvas, centred or fitted inside the safe area, "
            "with internal padding. Never position a card so its right edge exceeds x=0.95.",
            "For portrait 9:16 canvases never put a wide card beside text; stack them vertically.",
            "Text must stay readable: minimum font size 0.022 of canvas height; headings <= 0.11.",
            "Animations (enter/exit/loop) must keep the element inside the safe area for the whole "
            "timeline: reserve at least 0.06 of the axis it moves along for travel distance.",
            "Decorative effects (glow, particles, background) may reach the canvas edge, but they "
            "must not cause essential content to be clipped.",
            "Never create a design larger than the canvas and rely on cropping.",
        ],
    }


def normalized_to_px(box: Dict[str, float], width: int, height: int) -> Dict[str, float]:
    return {"x": box["x"] * width, "y": box["y"] * height,
            "w": box["w"] * width, "h": box["h"] * height}


def px_to_normalized(box: Dict[str, float], width: int, height: int) -> Dict[str, float]:
    return {"x": round(box["x"] / max(1, width), 4), "y": round(box["y"] / max(1, height), 4),
            "w": round(box["w"] / max(1, width), 4), "h": round(box["h"] / max(1, height), 4)}


# ---------------------------------------------------------------------------
# 2. Bounds maths (used by the runtime and by the report)
# ---------------------------------------------------------------------------
def rotated_bounds(x: float, y: float, w: float, h: float, rotation_deg: float) -> Dict[str, float]:
    '''Axis-aligned box of a rectangle rotated about its centre.'''
    import math
    angle = math.radians(rotation_deg % 360)
    cx, cy = x + w / 2, y + h / 2
    cos_a, sin_a = abs(math.cos(angle)), abs(math.sin(angle))
    half_w = (w * cos_a + h * sin_a) / 2
    half_h = (w * sin_a + h * cos_a) / 2
    return {"x": cx - half_w, "y": cy - half_h, "w": 2 * half_w, "h": 2 * half_h}


def overflow_amount(box: Dict[str, float], bounds: Dict[str, float]) -> Dict[str, float]:
    '''How far a box escapes a bounds rect (positive = outside).'''
    left = box["x"] - bounds["x"]
    top = box["y"] - bounds["y"]
    right = (bounds["x"] + bounds["w"]) - (box["x"] + box["w"])
    bottom = (bounds["y"] + bounds["h"]) - (box["y"] + box["h"])
    return {"left": max(0.0, -left), "top": max(0.0, -top),
            "right": max(0.0, -right), "bottom": max(0.0, -bottom),
            "total": max(0.0, -left) + max(0.0, -top) + max(0.0, -right) + max(0.0, -bottom)}


def fits(box: Dict[str, float], bounds: Dict[str, float]) -> bool:
    return overflow_amount(box, bounds)["total"] <= 0.5


def fit_box(box: Dict[str, float], bounds: Dict[str, float], keep_ratio: bool = True) -> Dict[str, float]:
    '''Scale-then-move a box into bounds without distortion.'''
    w, h = box["w"], box["h"]
    if keep_ratio and w > 0 and h > 0:
        scale = min(1.0, bounds["w"] / w, bounds["h"] / h)
        if scale < 1.0:
            w, h = w * scale, h * scale
    x = box["x"]
    y = box["y"]
    if x < bounds["x"]:
        x = bounds["x"]
    if x + w > bounds["x"] + bounds["w"]:
        x = bounds["x"] + bounds["w"] - w
    if y < bounds["y"]:
        y = bounds["y"]
    if y + h > bounds["y"] + bounds["h"]:
        y = bounds["y"] + bounds["h"] - h
    return {"x": x, "y": y, "w": w, "h": h}


# ---------------------------------------------------------------------------
# 3. Runtime containment script (written into generated projects)
# ---------------------------------------------------------------------------
RUNTIME_JS = r'''/* MotionForge canvas containment runtime.
 *
 * Enforces the design contract at seek time: every essential, visible element is
 * measured in OUTPUT-CANVAS pixels and, if it escapes the canvas or the safe
 * area, it is rescaled with its aspect ratio kept and/or translated back inside.
 *
 * It is a correction pass, not a layout engine: it never stretches, never
 * distorts text, and reports every change so the generator can tell the user.
 */
(function () {
  var DESIGN_W = %(width)d, DESIGN_H = %(height)d;
  var SAFE = { x: %(safe_x).4f, y: %(safe_y).4f, w: %(safe_w).4f, h: %(safe_h).4f };
  var ESSENTIAL = %(essential)s;
  var MAX_PASSES = %(passes)d;
  var report = [];
  var seen = {};

  function stageEl() { return document.getElementById('stage') || document.body; }

  function contentEl() {
    return window.__mfStage && window.__mfStage.content ? window.__mfStage.content() : stageEl();
  }

  // Mapping from rendered CSS pixels to canvas (design) pixels.
  // The container size is re-read on every call: the viewport changes between
  // preview sizes, and a cached value would offset every measurement.
  function scaleToCanvas() {
    var st = stageEl(), content = contentEl();
    var sr = st.getBoundingClientRect();
    if (content === st) { return 1; }
    var cr = content.getBoundingClientRect();
    // Fall back to the authored canvas size when the stage has no inline size.
    var designW = NaN;
    if (window.__mfStage && window.__mfStage.layout) {
      var l = window.__mfStage.layout();
      designW = l && l.canvasWidth;
    }
    var dw = designW || sr.width || DESIGN_W;
    return (cr.width / dw) || 1;
  }

  function rectOf(el) {
    var st = stageEl(), content = contentEl();
    var base = (content === st ? st : content).getBoundingClientRect();
    var scale = scaleToCanvas();
    var r = el.getBoundingClientRect();
    return { x: (r.left - base.left) / scale, y: (r.top - base.top) / scale,
             w: r.width / scale, h: r.height / scale };
  }

  function canvasRect() { return { x: 0, y: 0, w: DESIGN_W, h: DESIGN_H }; }
  function safeRect() {
    return { x: SAFE.x * DESIGN_W, y: SAFE.y * DESIGN_H,
             w: SAFE.w * DESIGN_W, h: SAFE.h * DESIGN_H };
  }

  function isEssential(el) { try { return el.matches(ESSENTIAL); } catch (e) { return false; } }
  function visible(el) {
    var st = getComputedStyle(el);
    return st && st.visibility !== 'hidden' && st.display !== 'none' && Number(st.opacity) > 0.02;
  }

  function overflow(box, b) {
    var l = box.x - b.x, t = box.y - b.y;
    var r = (b.x + b.w) - (box.x + box.w), bt = (b.y + b.h) - (box.y + box.h);
    return { left: Math.max(0, -l), top: Math.max(0, -t),
             right: Math.max(0, -r), bottom: Math.max(0, -bt),
             total: Math.max(0, -l) + Math.max(0, -t) + Math.max(0, -r) + Math.max(0, -bt) };
  }

  // Fit one element: proportional shrink (never stretch), then translate inside.
  function fit(el, siblingClash) {
    var box = rectOf(el);
    var target = isEssential(el) ? safeRect() : canvasRect();
    var ov = overflow(box, target);
    if (ov.total <= 1) { return false; }
    var scale = Math.min(1, target.w / Math.max(1, box.w), target.h / Math.max(1, box.h));
    if (siblingClash) { scale = Math.min(scale, 0.92); }
    // 1) Rescale in place (visual only; the box keeps its top-left origin).
    if (scale < 1) {
      el.style.transformOrigin = 'top left';
      el.style.transform = 'scale(' + scale.toFixed(4) + ')';
      box = { x: box.x, y: box.y, w: box.w * scale, h: box.h * scale };
    }
    var dx = 0, dy = 0;
    if (box.x < target.x) { dx = target.x - box.x; }
    else if (box.x + box.w > target.x + target.w) { dx = (target.x + target.w) - (box.x + box.w); }
    if (box.y < target.y) { dy = target.y - box.y; }
    else if (box.y + box.h > target.y + target.h) { dy = (target.y + target.h) - (box.y + box.h); }
    // 2) Translate inside. The shift is in *visual* pixels, so it must be divided
    //    by the presentation scale before it is written to CSS pixels (left/top
    //    live in the authored, unscaled coordinate space).
    if (dx || dy) {
      var cssScale = scaleToCanvas();
      if (getComputedStyle(el).position === 'static') { el.style.position = 'relative'; }
      // Authored (unscaled) offset: inline left/top when present, else the computed
      // value (a stylesheet may set left; `parseFloat('')` would be NaN and lose it).
      var cx = parseFloat(el.style.left);
      var cy = parseFloat(el.style.top);
      if (isNaN(cx)) { cx = parseFloat(getComputedStyle(el).left) || 0; }
      if (isNaN(cy)) { cy = parseFloat(getComputedStyle(el).top) || 0; }
      el.style.left = (cx + dx / cssScale) + 'px';
      el.style.top = (cy + dy / cssScale) + 'px';
    }
    return true;
  }

  // Pick the OUTERMOST essential boxes. A card is fitted as one unit: fitting its
  // heading and paragraph separately would tear the layout apart.
  function candidates() {
    var st = stageEl();
    var all = st.querySelectorAll ? st.querySelectorAll(ESSENTIAL) : [];
    var found = [];
    for (var i = 0; i < all.length; i++) {
      var el = all[i];
      if (el === st || !visible(el)) { continue; }
      var skip = false;
      for (var j = 0; j < found.length; j++) {
        if (found[j].contains(el)) { skip = true; break; }   // inside an already-chosen box
      }
      if (!skip) { found.push(el); }
    }
    // Drop an ancestor when one of its descendants is also chosen (outermost wins).
    var result = [];
    for (var k = 0; k < found.length; k++) {
      var isInner = false;
      for (var m = 0; m < found.length; m++) {
        if (m !== k && found[k].contains(found[m])) { isInner = true; break; }
      }
      if (!isInner) { result.push(found[k]); }
    }
    return result;
  }

  function describe(el) {
    var name = el.tagName.toLowerCase();
    if (el.id) { return name + '#' + el.id; }
    if (typeof el.className === 'string' && el.className.trim()) {
      return name + '.' + el.className.trim().split(/\s+/)[0];
    }
    var text = (el.textContent || '').trim().slice(0, 20);
    return name + (text ? '["' + text + '"]' : '');
  }

  function run() {
    var nodes = candidates();
    for (var pass = 0; pass < MAX_PASSES; pass++) {
      var any = false;
      for (var n = 0; n < nodes.length; n++) {
        var el = nodes[n];
        if (!visible(el)) { continue; }
        var box = rectOf(el);
        var target = isEssential(el) ? safeRect() : canvasRect();
        if (overflow(box, target).total <= 1) { continue; }
        // Is a sibling competing for the same region? Then shrink a little more.
        var clash = false;
        for (var m = 0; m < nodes.length; m++) {
          if (m === n || !visible(nodes[m])) { continue; }
          var other = rectOf(nodes[m]);
          if (other.x < box.x + box.w && other.x + other.w > box.x &&
              other.y < box.y + box.h && other.y + other.h > box.y) { clash = true; break; }
        }
        if (fit(el, clash)) {
          any = true;
          // Element transforms overwrite the previous scale on every seek, so the
          // fit is verified here, after the new scale is in place.
          var after = rectOf(el);
          var key = describe(el);
          if (!seen[key]) {
            seen[key] = true;
            report.push({ selector: key,
              before: { x: Math.round(box.x), y: Math.round(box.y), w: Math.round(box.w), h: Math.round(box.h) },
              after: { x: Math.round(after.x), y: Math.round(after.y), w: Math.round(after.w), h: Math.round(after.h) } });
          }
        }
      }
      if (!any) { break; }
    }
    window.__mfContainment = {
      canvas: { w: DESIGN_W, h: DESIGN_H },
      safe: safeRect(),
      corrections: report.slice(0, 40),
      validate: function () {
        var bad = [];
        var list = candidates();
        for (var k = 0; k < list.length; k++) {
          var el2 = list[k];
          if (!visible(el2)) { continue; }
          var b = rectOf(el2);
          var o = overflow(b, isEssential(el2) ? safeRect() : canvasRect());
          if (o.total > 2) {
            bad.push({ selector: describe(el2), overflow: Math.round(o.total),
                       box: { x: Math.round(b.x), y: Math.round(b.y), w: Math.round(b.w), h: Math.round(b.h) } });
          }
        }
        return bad;
      }
    };
    return window.__mfContainment;
  }

  // Wrap the project's seek so containment runs for every rendered frame.
  function hook() {
    var mf = window.MotionForge;
    if (!mf || mf.__mfContained) { return; }
    var original = mf.seek || mf.renderFrame;
    if (typeof original !== 'function') { return; }
    var wrapped = function () {
      var out = original.apply(mf, arguments);
      try { run(); } catch (e) { window.__mfContainmentError = String(e); }
      return out;
    };
    if (typeof mf.seek === 'function') { mf.seek = wrapped; }
    if (typeof mf.renderFrame === 'function') { mf.renderFrame = wrapped; }
    mf.__mfContained = true;
  }

  hook();
  // The project script defines window.MotionForge *after* this file runs, so the
  // hook is re-attempted until it binds (and again after load, when layout settles).
  var tries = 0;
  var timer = setInterval(function () {
    hook();
    if ((window.MotionForge && window.MotionForge.__mfContained) || ++tries > 200) {
      clearInterval(timer);
    }
  }, 25);
  window.addEventListener('load', function () {
    hook();
    try {
      var mf = window.MotionForge;
      if (mf && mf.seek) { setTimeout(function () { mf.seek(mf.time ? mf.time() : 0); }, 0); }
    } catch (e) { }
  });
})();
'''


def inject_containment_runtime(files: Dict[str, str], width: int, height: int,
                               safe_inset: float = DEFAULT_SAFE_INSET,
                               passes: int = 3) -> Optional[str]:
    '''Add the containment runtime to a generated project.  Returns the entry file.

    The script is written to ``mf_containment.js`` and referenced before the
    project's own animation script, so it can wrap ``MotionForge.seek``.
    '''
    entry = next((name for name in files if name.lower().endswith((".html", ".htm"))), None)
    if not entry:
        return None
    script = RUNTIME_JS % {
        "width": int(width), "height": int(height),
        "safe_x": safe_inset, "safe_y": safe_inset,
        "safe_w": 1 - 2 * safe_inset, "safe_h": 1 - 2 * safe_inset,
        "essential": json.dumps(ESSENTIAL_SELECTOR),
        "passes": max(1, int(passes)),
    }
    files[RUNTIME_NAME] = script
    html = files[entry]
    if RUNTIME_NAME not in html:
        tag = f'<script src="{RUNTIME_NAME}"></script>'
        # Insert before the project's animation script so the hook installs first.
        lower = html.lower()
        anchor = lower.rfind("<script")
        if anchor >= 0:
            html = html[:anchor] + tag + "\n" + html[anchor:]
        else:
            html = html.replace("</body>", tag + "\n</body>") if "</body>" in lower else html + tag
    # Safety net only: the canvas clips decorative overflow, never essential content.
    if "mf-canvas-clip" not in html:
        css = ("<style id='mf-canvas-clip'>#stage{overflow:hidden;}"
               "iframe,object,embed,svg{max-width:100%;}</style>")
        html = html.replace("</head>", css + "\n</head>") if "</head>" in html.lower() else css + html
    files[entry] = html
    return entry


# ---------------------------------------------------------------------------
# 4. Report parsed back from the rendered page
# ---------------------------------------------------------------------------
@dataclass
class ContainmentReport:
    corrections: List[Dict] = field(default_factory=list)
    remaining: List[Dict] = field(default_factory=list)
    canvas: Dict = field(default_factory=dict)

    @classmethod
    def from_runtime(cls, payload: Optional[Dict]) -> "ContainmentReport":
        if not isinstance(payload, dict):
            return cls()
        corrections = [c for c in payload.get("corrections") or [] if isinstance(c, dict)]
        remaining = [c for c in payload.get("validate") or [] if isinstance(c, dict)]
        return cls(corrections=corrections, remaining=remaining,
                   canvas=payload.get("canvas") or {})

    @property
    def clean(self) -> bool:
        return not self.remaining

    def lines(self) -> List[str]:
        out = []
        for item in self.corrections[:8]:
            out.append(f"fitted {item.get('selector')} → "
                       f"{item['after']['w']}×{item['after']['h']} at "
                       f"({item['after']['x']},{item['after']['y']})")
        for item in self.remaining[:8]:
            out.append(f"STILL OUTSIDE: {item.get('selector')} by {item.get('overflow')}px")
        return out
