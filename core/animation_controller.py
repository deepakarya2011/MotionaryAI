"""Animation control: in-page runtime injection, timeline control and probing.

The JS runtime (``core/js/mf_runtime.js``) is injected into every page before any
application script runs.  :class:`AnimationController` wraps the runtime calls
that the app performs through Playwright:

* ``probe()``      — metadata detection (duration / fps hints / control mode)
* ``prepare()``    — freeze CSS/GSAP/media timelines for deterministic seeking
* ``seek(ms)``     — move the animation to an exact timestamp
* ``live()``       — hand control back to the browser for interactive preview

The runtime supports three control modes:

``api``
    The project implements ``window.MotionForge.seek(t)`` / ``renderFrame(t)``.
    Exact, frame-perfect seeking.
``dom``
    GSAP global timeline + CSS/Web Animations + ``<video>`` elements are
    seeked directly.  Frame accurate.
``raf-replay``
    Custom JavaScript loops (canvas/WebGL drawn from ``requestAnimationFrame``).
    Their clock is virtualized, so each captured frame is driven by an exact
    timestamp — with the caveat that stateful "one-way" JS logic cannot be
    rewound perfectly.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from config.settings import JS_DIR
from utils.logger import get_logger

log = get_logger("animation")

RUNTIME_SOURCE = (JS_DIR / "mf_runtime.js").read_text(encoding="utf-8")
STAGE_SOURCE = (JS_DIR / "mf_stage.js").read_text(encoding="utf-8")

MODE_DESCRIPTIONS = {
    "api": "Deterministic — project MotionForge API",
    "dom": "Deterministic — GSAP / CSS / media timelines",
    "raf-replay": "Approximate — custom JS loop replay (virtual clock)",
    "none": "Browser playback (no timeline detected)",
}


@dataclass
class AnimationProbe:
    has_api: bool = False
    duration_hint: Optional[float] = None  # seconds
    fps_hint: Optional[int] = None
    width_hint: Optional[int] = None
    height_hint: Optional[int] = None
    videos: List[float] = field(default_factory=list)
    raf_span: Optional[Dict[str, Any]] = None
    mode: str = "none"
    initialized: bool = False
    error: str = ""

    def effective_duration(self) -> Optional[float]:
        if self.duration_hint:
            return float(self.duration_hint)
        if self.videos:
            return max(self.videos)
        if self.raf_span and self.raf_span.get("max"):
            return float(self.raf_span["max"]) / 1000.0
        return None

    def describe(self) -> str:
        if self.error:
            return f"Control: error — {self.error}"
        return MODE_DESCRIPTIONS.get(self.mode, self.mode)


def install_runtime(page) -> None:
    """Inject the runtime for the current document (call after navigation)."""
    try:
        # RUNTIME_SOURCE is an anonymous IIFE, not a named script body.
        page.evaluate(RUNTIME_SOURCE)
        if not page.evaluate("() => !!(window.__mf && window.__mf.version)"):
            raise RuntimeError("MotionForge runtime global was not created")
    except Exception as exc:  # pragma: no cover - defensive
        raise RuntimeError(f"Could not initialize MotionForge runtime: {exc}") from exc


def inject_init_script(context) -> None:
    """Ensure the runtime exists before application scripts on every navigation."""
    try:
        context.add_init_script(RUNTIME_SOURCE)
        context.add_init_script(STAGE_SOURCE)
    except Exception as exc:  # pragma: no cover
        raise RuntimeError(f"Could not install MotionForge document runtime: {exc}") from exc


class AnimationController:
    """Thin wrapper around ``window.__mf`` for a Playwright page."""

    def __init__(self, page, mode: str = "none"):
        self.page = page
        self.mode = mode
        self.span: Dict[str, Any] = {"min": 0, "max": 0, "source": "none"}
        self.prepared = False

    # ------------------------------------------------------------------
    def probe(self) -> AnimationProbe:
        probe = AnimationProbe()
        try:
            raw = self.page.evaluate("() => (window.__mf ? window.__mf.probe() : null)")
        except Exception as exc:
            probe.error = str(exc)
            return probe
        if not raw:
            probe.error = "runtime not available"
            return probe
        probe.has_api = bool(raw.get("api"))
        probe.duration_hint = raw.get("durationHint")
        probe.fps_hint = int(raw["fpsHint"]) if raw.get("fpsHint") else None
        probe.width_hint = raw.get("widthHint")
        probe.height_hint = raw.get("heightHint")
        probe.videos = [float(v) for v in raw.get("videos") or []]
        probe.raf_span = raw.get("raf")
        probe.mode = "api" if probe.has_api else ("dom" if probe.videos else "none")
        return probe

    def prepare(self, duration_ms: Optional[float] = None, media_timeout_ms: int = 8000) -> Dict[str, Any]:
        opts = {"durationMs": duration_ms, "mediaTimeoutMs": media_timeout_ms}
        try:
            result = self.page.evaluate(
                "opts => { const mf = window.__mf; if (!mf || typeof mf.prepare !== 'function') "
                "throw new Error('MotionForge runtime is missing prepare'); return mf.prepare(opts).then(r => r); }", opts
            )
        except Exception as exc:
            log.warning("Animation prepare failed: %s", exc)
            return {"error": str(exc), "mode": "none", "span": self.span}
        if not isinstance(result, dict) or not result.get("mode"):
            return {"error": "MotionForge runtime returned an invalid preparation result", "mode": "none", "span": self.span}
        self.span = result.get("span") or self.span
        self.mode = result.get("mode") or "none"
        self.prepared = True
        log.info("Animation prepared: mode=%s span=%s", self.mode, self.span)
        return result

    def seek(self, time_ms: float) -> str:
        try:
            return str(self.page.evaluate("t => window.__mf.go(t)", float(time_ms)))
        except Exception as exc:
            log.warning("Seek to %.1fms failed: %s", time_ms, exc)
            return "error"

    def seek_settled(self, time_ms: float, timeout_ms: int = 4000) -> Dict:
        """Seek and wait two compositor frames, returning the frame clip region.

        The wait uses ``setTimeout`` (never ``requestAnimationFrame``) so it always
        resolves, even if a page cancels its animation frames.
        """
        try:
            return self.page.evaluate(
                """async ([t, n]) => {
                    const nextFrame = () => new Promise(r => {
                        let done = false;
                        const finish = () => { if (!done) { done = true; r(); } };
                        try { requestAnimationFrame(finish); } catch (e) { finish(); }
                        setTimeout(finish, 90);
                    });
                    let el = null;
                    try {
                        const r = window.__mf.goDom(t);
                        el = r && r.el ? r.el : null;
                    } catch (e) { el = null; }
                    for (let i = 0; i < n; i++) { await nextFrame(); }
                    return el;
                }""",
                [float(time_ms), 2],
            )
        except Exception as exc:
            log.debug("seek_settled fallback (%s)", exc)
            self.seek(time_ms)
            return None

    def seek_seconds(self, seconds: float) -> str:
        return self.seek(seconds * 1000.0)

    def set_stage(self, width: int, height: int, source: Optional[tuple] = None,
                  mode: str = "fit", background: str = "") -> None:
        """Keep the project canvas proportional when it differs from the viewport.

        ``source`` is the authored (project) canvas size and ``mode`` one of
        fit / fill / stretch; see core/js/mf_stage.js.
        """
        opts = {"mode": mode}
        if source:
            opts["sourceWidth"], opts["sourceHeight"] = int(source[0]), int(source[1])
        if background:
            opts["background"] = background
        try:
            self.page.evaluate(
                "([w, h, o]) => (window.__mfStage ? window.__mfStage.set(w, h, o) : null)",
                [int(width), int(height), opts],
            )
        except Exception:
            pass

    def live(self) -> None:
        try:
            self.page.evaluate("() => window.__mf.live()")
        except Exception:
            pass

    def play_media(self) -> None:
        try:
            self.page.evaluate("() => window.__mf.playMedia()")
        except Exception:
            pass

    def ready(self) -> bool:
        try:
            return bool(self.page.evaluate(
                "() => !!(window.__mf && window.__mf.version === '1.1' "
                "&& typeof window.__mf.prepareFrame === 'function' "
                "&& typeof window.__mf.go === 'function' && typeof window.__mf.probe === 'function')"
            ))
        except Exception:
            return False
