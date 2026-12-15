"""Frame renderer: Playwright capture inside background worker threads.

The renderer is usable from two places:

* :class:`FrameRenderer` — synchronous engine used by ``RenderWorker`` (own thread,
  owns its Playwright instance and local HTTP server).
* :class:`SnapshotWorker` — grabs single stills for the preview "Inspect" button
  without disturbing the embedded preview.
"""
from __future__ import annotations

import base64
import os
import queue
import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, Optional

from config.settings import TEMP_OUTPUT_ROOT
from core.animation_controller import AnimationController, install_runtime, STAGE_SOURCE
from core.browser_manager import launch_browser, new_context
from core.timeline import FrameRange
from core.local_server import LocalServer
from utils.logger import get_logger

log = get_logger("renderer")

# Keep the preview window happy: never render larger than these (Chromium limit
# is 10000px per side, but very large surfaces eat memory).
MAX_VIEWPORT = 8192

# Source samples per exported frame.  Animations are authored at 60 fps;
# exports below that use sub-frame sampling so motion is not visually skipped.
SHUTTER_SUBSAMPLES = 2

#: how often a lost page may be reloaded inside one capture run
MAX_RECOVERIES = 2


def shutter_frames(fps: int, motion_blur: bool = False) -> int:
    """Number of temporal samples per exported frame (1 = no blur)."""
    if not motion_blur:
        return 1
    return SHUTTER_SUBSAMPLES if int(fps) < 60 else 1


@dataclass
class RenderOptions:
    width: int
    height: int
    fps: int
    duration: float
    start_time: float = 0.0
    end_time: Optional[float] = None
    transparent: bool = False
    render_scale: int = 1
    wait_selector: str = ""
    channel: str = ""
    frame_settle: float = 0.03  # seconds to let the compositor present a seeked frame
    preload_media: bool = False
    gpu: bool = False           # Chromium GPU rendering (only when verified)
    cdp_capture: bool = True    # capture over CDP (no animation handling, cheaper)
    perf_mode: str = "Balanced" # Draft | Balanced | High Quality (never changes timing)
    # Composition: the page is laid out at ``source_*`` and placed inside the
    # ``width``x``height`` capture canvas (see core/js/mf_stage.js).
    source_width: int = 0       # 0 = same as width
    source_height: int = 0
    composition: str = "fit"    # fit | fill | stretch
    background: str = ""
    overlay_only: bool = False  # hide source video + keep alpha transparent for FFmpeg compositing
    motion_blur: bool = False   # opt-in sub-frame shutter blur below 60 fps
    capture_workers: int = 0    # 0 = auto parallel workers for deterministic renders; 1 = single worker


def make_temp_dir(prefix: str = "frames_") -> Path:
    TEMP_OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
    path = TEMP_OUTPUT_ROOT / f"{prefix}{time.strftime('%Y%m%d_%H%M%S')}_{os.getpid()}_{threading.get_ident()}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def cleanup_dir(path: Optional[Path]) -> None:
    if path and path.exists():
        shutil.rmtree(path, ignore_errors=True)


class FrameRenderer:
    """Deterministic frame capture for one project."""

    _transparent = False
    _overlay_only = False

    def __init__(self, project_root: Path, entry: str):
        self.project_root = Path(project_root).resolve()
        self.entry = entry
        self._pw = None
        self._browser = None
        self._context = None
        self._page = None
        self._server: Optional[LocalServer] = None
        self.controller: Optional[AnimationController] = None
        self.url = ""
        self._cdp = None
        self._cdp_disabled = False
        self._counters: Dict[str, float] = {}
        # Capture-mode tuning: a page that keeps painting (video, CSS loops) would
        # make every page.screenshot() wait for a "stable" frame and stall the
        # render, so frames are captured as-is.
        self._capture_opts: Dict[str, str] = {"animations": "allow", "caret": "hide"}
        self._explicit_modes: Dict[str, bool] = {}
        self.mode = ""
        # Native-mode (audit) constraints for GSAP-driven pages.
        self.hide_api_from_project = False
        self._clock_origin_ms = 0.0
        self._transparent = False
        self._overlay_only = False

    # ------------------------------------------------------------------
    def set_mode(self, mode: str) -> None:
        """Choose the control path explicitly (tests / audit): ``api`` or ``native``.

        ``native`` ignores the project's MotionForge API so the renderer drives
        GSAP/CSS itself; both paths must produce identical frames.
        """
        self.mode = mode
        self._explicit_modes = {"api": True} if mode == "api" else {"api": False}
        self.hide_api_from_project = mode == "native"

    # ------------------------------------------------------------------
    def start(self, options: RenderOptions) -> None:
        from playwright.sync_api import sync_playwright

        self._server = LocalServer(self.project_root)
        self._server.start()
        self.url = self._server.url_for(self.entry)
        self._pw = sync_playwright().start()
        self._browser = launch_browser(self._pw, channel=options.channel, gpu=bool(options.gpu))
        scale = max(1, int(options.render_scale))
        w = min(MAX_VIEWPORT, options.width * scale)
        h = min(MAX_VIEWPORT, options.height * scale)
        self._context = new_context(self._browser, w, h, reduced_motion=True)
        self._page = self._context.new_page()
        self._page.on("pageerror", lambda err: log.warning("[render] page error: %s", err))
        # CDP screenshot channel: captures the painted surface without Playwright's
        # animation/caret handling (which costs a full extra settle per frame).
        self._transparent = bool(options.transparent or options.overlay_only)
        self._overlay_only = bool(options.overlay_only)
        self._cdp = None
        self._cdp_disabled = not bool(getattr(options, "cdp_capture", True))
        if not self._cdp_disabled:
            try:
                self._cdp = self._context.new_cdp_session(self._page)
            except Exception as exc:
                log.debug("CDP session unavailable (%s); using page.screenshot", exc)
                self._cdp = None
                self._cdp_disabled = True
        if self._transparent and self._cdp is not None:
            try:
                self._cdp.send(
                    "Emulation.setDefaultBackgroundColorOverride",
                    {"color": {"r": 0, "g": 0, "b": 0, "a": 0}},
                )
            except Exception as exc:
                log.debug("CDP transparent background override unavailable: %s", exc)
        if self.hide_api_from_project:
            # Hide the page API before its application scripts run.
            self._page.add_init_script(
                "try { Object.defineProperty(window, '__mfHideAPI', { value: true, writable: true }); } catch (e) {}")
        if self._overlay_only:
            self._page.add_init_script(
                "try { Object.defineProperty(window, '__mfOverlayOnly', { value: true, writable: true }); } catch (e) {}")
        self._page.goto(self.url, wait_until="load", timeout=60000)
        install_runtime(self._page)
        # Keep the programmatic viewport mapped to the project canvas: pages that
        # measure themselves at load time later see a correctly sized canvas.
        try:
            self._page.evaluate("src => (0, eval)(src)", STAGE_SOURCE)
            # Composition: authored content placed inside the capture canvas.
            # fit/fill keep the authored aspect ratio; only "stretch" rescales
            # both axes (an explicit user choice).
            stage_bg = "transparent" if self._transparent else (options.background or "")
            self._page.evaluate(
                "([w, h, o]) => (window.__mfStage ? window.__mfStage.set(w, h, o) : null)",
                [int(options.width), int(options.height), {
                    "sourceWidth": int(options.source_width or 0),
                    "sourceHeight": int(options.source_height or 0),
                    "mode": options.composition or "fit",
                    "background": stage_bg,
                }],
            )
            if self._overlay_only:
                self._page.evaluate(
                    "() => { if (window.MFSceneDoc && window.MFSceneDoc.setOverlayOnly) window.MFSceneDoc.setOverlayOnly(true); }"
                )
        except Exception:
            pass
        if self.hide_api_from_project:
            try:
                self._clock_origin_ms = float(self._page.evaluate("() => performance.now()"))
            except Exception:
                self._clock_origin_ms = 0.0
        if options.wait_selector:
            try:
                self._page.wait_for_selector(options.wait_selector, timeout=15000)
            except Exception:
                log.warning("wait_selector %r not found", options.wait_selector)
        if self._page.is_closed() or self._page.url != self.url:
            raise RuntimeError(f"Project navigation changed during renderer startup; expected {self.url}, got {self._page.url if not self._page.is_closed() else 'closed page'}")
        self.controller = AnimationController(self._page)
        if not self.controller.ready():
            raise RuntimeError("MotionForge renderer runtime could not initialize after project navigation. Check the project page for navigation errors and retry.")

    def stop(self) -> None:
        try:
            if self._browser is not None:
                self._browser.close()
        except Exception:
            pass
        try:
            if self._pw is not None:
                self._pw.stop()
        except Exception:
            pass
        if self._server is not None:
            self._server.stop()
        self._browser = None
        self._pw = None
        self._page = None
        self._server = None
        self._cdp = None

    # ------------------------------------------------------------------
    def _wait(self, seconds: float) -> None:
        """Sleep on the wall clock without starving Playwright's event loop.

        Playwright pumps its own asyncio loop whenever a call blocks, so a plain
        ``time.sleep`` leaves the CDP connection idle for its full length; the next
        command then pays for that.  Yielding in small slices keeps commands short
        and cancellable (``cancel_event`` is polled by the caller between frames).
        """
        end = time.time() + seconds
        while True:
            left = end - time.time()
            if left <= 0:
                return
            time.sleep(min(0.008, left))

    @staticmethod
    def _configure_page_for_options(page, cdp, options: RenderOptions,
                                    transparent: bool, overlay_only: bool) -> None:
        if transparent and cdp is not None:
            try:
                cdp.send(
                    "Emulation.setDefaultBackgroundColorOverride",
                    {"color": {"r": 0, "g": 0, "b": 0, "a": 0}},
                )
            except Exception as exc:
                log.debug("CDP transparent background override unavailable: %s", exc)
        if overlay_only:
            try:
                page.add_init_script(
                    "try { Object.defineProperty(window, '__mfOverlayOnly', { value: true, writable: true }); } catch (e) {}"
                )
            except Exception:
                pass

    @staticmethod
    def _clean_page(page, transparent: bool, overlay_only: bool) -> None:
        if page is None:
            return
        try:
            page.evaluate(
                "([enabled, transparent, overlayOnly]) => { "
                "if (window.MFSceneDoc && window.MFSceneDoc.setEditorOverlay) "
                "window.MFSceneDoc.setEditorOverlay(!enabled); "
                "document.querySelectorAll('[data-mf-editor-ui], .mf-editor-ui, "
                ".mf-editor-overlay, #mf-editor-overlay').forEach(el => "
                "el.style.setProperty('visibility', enabled ? 'hidden' : '', 'important')); "
                "if (transparent) {"
                "  document.documentElement.style.setProperty('background', 'transparent', 'important');"
                "  if (document.body) document.body.style.setProperty('background', 'transparent', 'important');"
                "  const st = document.getElementById('stage');"
                "  if (st) st.style.setProperty('background', 'transparent', 'important');"
                "}"
                "if (overlayOnly) {"
                "  const sv = document.getElementById('mf-source-video');"
                "  if (sv) { sv.style.setProperty('display', 'none', 'important');"
                "    sv.style.setProperty('visibility', 'hidden', 'important');"
                "    sv.style.setProperty('opacity', '0', 'important'); }"
                "}"
                "}",
                [True, bool(transparent), bool(overlay_only)],
            )
        except Exception as exc:
            log.debug("Could not toggle editor-only preview layers: %s", exc)

    def _set_clean_scene_output(self, clean: bool = True) -> None:
        '''Hide editor-only layers (and source video in overlay_only mode) before capture.'''
        if clean:
            self._clean_page(
                self._page,
                bool(getattr(self, "_transparent", False)),
                bool(getattr(self, "_overlay_only", False)),
            )
            return
        page = self._page
        if page is None:
            return
        try:
            page.evaluate(
                "() => { "
                "if (window.MFSceneDoc && window.MFSceneDoc.setEditorOverlay) "
                "window.MFSceneDoc.setEditorOverlay(true); "
                "document.querySelectorAll('[data-mf-editor-ui], .mf-editor-ui, "
                ".mf-editor-overlay, #mf-editor-overlay').forEach(el => "
                "el.style.setProperty('visibility', '', 'important')); }"
            )
        except Exception as exc:
            log.debug("Could not toggle editor-only preview layers: %s", exc)

    def _shot(self, path: Path, clip, cache_images: bool) -> float:
        """Capture one animation-only PNG; returns the elapsed seconds."""
        self._set_clean_scene_output(True)
        args: Dict = dict(self._capture_opts, path=str(path), omit_background=bool(self._transparent))
        if cache_images:
            args["type"] = "png"
        if clip:
            args["clip"] = clip
        t0 = time.time()
        self._page.screenshot(**args, timeout=60000)  # type: ignore[union-attr]
        return time.time() - t0

    @staticmethod
    def _resolved_worker_count(options: RenderOptions, total: int, mode: str,
                               explicit_modes: Dict[str, bool], hide_api: bool, shutter: int) -> int:
        if shutter > 1 or hide_api or explicit_modes or mode not in ("api", "dom"):
            return 1
        req = int(getattr(options, "capture_workers", 0) or 0)
        if req == 1 or total < 12:
            return 1
        if req > 1:
            return min(4, req)
        cpus = os.cpu_count() or 2
        px = int(options.width) * int(options.height) * max(1, int(options.render_scale)) ** 2
        cap = 3 if px <= 2_100_000 else 2
        return max(1, min(cap, max(2, cpus // 4)))

    # ------------------------------------------------------------------
    def render_frames(self, options: RenderOptions, frames_dir: Optional[Path],
                      on_frame: Optional[Callable[[int, int, float], None]] = None,
                      cancel_event: Optional[threading.Event] = None,
                      on_control: Optional[Callable[[Dict], None]] = None,
                      on_frame_bytes: Optional[Callable[[int, bytes], None]] = None) -> Dict:
        """Capture ``range`` frames as PNGs (to ``frames_dir`` or ``on_frame_bytes``).

        Frames are captured deterministically with exact timestamps
        ``t = frame_index / fps`` and delivered strictly in order ``0..total-1``.
        When deterministic seeking (``api`` or ``dom`` mode) allows it, multiple
        isolated headless Chromium workers capture interleaved slices in parallel
        while ordered frames stream to ``on_frame_bytes`` or disk.
        """
        if on_frame_bytes is None and frames_dir is not None:
            frames_dir.mkdir(parents=True, exist_ok=True)
        elif frames_dir is not None:
            frames_dir.mkdir(parents=True, exist_ok=True)
        page = self._page
        if page is None:
            raise RuntimeError("FrameRenderer was not started")
        options_js = {"durationMs": options.duration * 1000.0, "mediaTimeoutMs": 8000}
        if self.controller is None:
            self.controller = AnimationController(page)
        if not self.controller.ready():
            raise RuntimeError("MotionForge runtime is missing or incomplete; refusing to capture frames.")
        self._set_clean_scene_output(True)
        if options.preload_media:
            try:
                page.evaluate("() => (window.__mf && window.__mf.waitMedia) ? window.__mf.waitMedia(6000) : true")
            except Exception:
                pass
        self._set_clean_scene_output(True)
        if self.hide_api_from_project:
            self._page.evaluate("() => { window.__mfHideAPI = true; }")
            self._page.evaluate("() => (window.__mf.setModes ? window.__mf.setModes({api: false}) : null)")
        if self._explicit_modes.get("api") is False:
            self._page.evaluate("() => { window.__mfHideAPI = true; }")
            self._page.evaluate("() => (window.__mf.setModes ? window.__mf.setModes({api: false}) : null)")
            self._page.evaluate("t => (window.__mf.setClockOrigin ? window.__mf.setClockOrigin(t) : null)",
                                self._clock_origin_ms)
        elif self._explicit_modes.get("api") is True:
            self._page.evaluate("() => { window.__mfExplicitApi = true; window.__mfHideAPI = false; }")
            self._page.evaluate("() => (window.__mf.setModes ? window.__mf.setModes({api: true}) : null)")
        fr = FrameRange.from_seconds(
            options.start_time,
            options.end_time if options.end_time is not None else options.start_time + options.duration,
            options.fps,
        )
        total = fr.count
        first_i, _first_frame, first_t = next(fr.iter_frames())
        force_api = self._explicit_modes.get("api")
        prep = self._page.evaluate(  # type: ignore[union-attr]
            "([opts, t]) => { const mf = window.__mf; "
            "if (!mf || typeof mf.prepareFrame !== 'function') "
            "throw new Error('MotionForge runtime is unavailable or missing prepareFrame after page navigation'); "
            "return mf.prepareFrame(opts, t); }", [options_js, first_t * 1000.0]
        ) or {}
        if not isinstance(prep, dict) or not prep.get("mode"):
            raise RuntimeError("MotionForge runtime returned an invalid prepareFrame result; no frames were captured.")
        mode = str(prep.get("mode") or "none")
        if force_api is True:
            self._page.evaluate("() => { window.__mfForceApi = true; }")  # type: ignore[union-attr]
            mode = "api"
            self._counters["explicit_mode"] = 1
        elif force_api is False:
            mode = str(prep.get("mode") or "dom")
            self._counters["explicit_mode"] = 1
        self.controller.mode = mode
        self.controller.span = prep.get("span") or {}
        if on_control:
            on_control({"mode": mode, "span": self.controller.span})
        log.info("Capture mode=%s frames=%d %sx%s@%sfps", mode, total, options.width, options.height, options.fps)

        clip = None
        element = prep.get("el")
        if element and element.get("width") and (
                abs(element["width"] - options.width) <= 2 and abs(element["height"] - options.height) <= 2):
            clip = {k: element[k] for k in ("x", "y", "width", "height")}
            log.info("Clipping frames to %s", element.get("tag"))

        cache_images = mode in ("api", "dom")
        css_pin = mode == "dom" and self._explicit_modes.get("css", True) is not False
        has_media = False
        try:
            has_media = int(page.evaluate("() => document.querySelectorAll('video,audio').length") or 0) > 0
        except Exception:
            has_media = False
        if not self._explicit_modes:
            try:
                css_pin = int(page.evaluate("() => document.getAnimations().length") or 0) > 0
            except Exception:
                pass

        # Synchronous api/dom without <video> elements paints inside evaluate/captureScreenshot;
        # avoid sleeping 15-30ms on every frame while preserving settle for media seek / raf-replay.
        if has_media or mode == "raf-replay":
            settle = max(0.004, float(options.frame_settle))
        elif css_pin:
            settle = min(0.004, float(options.frame_settle))
        else:
            settle = 0.0

        shutter = shutter_frames(options.fps, motion_blur=bool(getattr(options, "motion_blur", False)))
        if shutter > 1:
            log.info("Motion blur: %d source samples per exported frame", shutter)

        workers = self._resolved_worker_count(
            options, total, mode, self._explicit_modes, self.hide_api_from_project, shutter
        )
        self._counters["workers"] = workers
        self._counters["shutter"] = shutter

        if workers > 1:
            return self._render_frames_parallel(
                options, fr, total, first_i, mode, clip, cache_images, css_pin, settle,
                workers, frames_dir, on_frame, cancel_event, on_frame_bytes, options_js,
            )

        prefer_cdp = self._cdp is not None
        cdp_failures = 0
        recoveries = 0
        captured = 0
        start_wall = time.time()
        for local_i, _frame_no, t in fr.iter_frames():
            if cancel_event is not None and cancel_event.is_set():
                raise RenderCancelled()
            try:
                if local_i != first_i:
                    go_start = time.time()
                    seek_result = self._page.evaluate(
                        "t => { const mf = window.__mf; if (!mf || typeof mf.go !== 'function') "
                        "throw new Error('MotionForge runtime lost during capture (go method unavailable)'); "
                        "return mf.go(t); }", t * 1000.0)  # type: ignore[union-attr]
                    if isinstance(seek_result, str) and seek_result.startswith("error:"):
                        raise RuntimeError(f"Animation API seek failed at {t:.4f}s: {seek_result}")
                    self._counters["go_ms"] = self._counters.get("go_ms", 0.0) + (time.time() - go_start) * 1000.0
            except Exception as exc:
                if recoveries >= MAX_RECOVERIES or not self._recover_frame_session():
                    raise
                recoveries += 1
                self._counters["recoveries"] = recoveries
                log.warning("Seek failed (%s); reusing the browser window (recovery %d)", exc, recoveries)
                self._page.evaluate("t => window.__mf.go(t)", t * 1000.0)  # type: ignore[union-attr]
            if settle > 0:
                self._wait(settle)
            if css_pin and local_i != first_i:
                pin_start = time.time()
                for attempt in range(3):
                    try:
                        self._page.evaluate("() => (window.__mf.pinCss ? window.__mf.pinCss() : 0)")  # type: ignore[union-attr]
                        break
                    except Exception as exc:
                        if attempt == 2:
                            raise
                        log.debug("css pin retry %d: %s", attempt + 1, exc)
                        self._wait(0.1)
                self._counters["pins"] = self._counters.get("pins", 0) + 1
                self._counters["pin_ms"] = self._counters.get("pin_ms", 0.0) + (time.time() - pin_start) * 1000.0

            frame_png: Optional[bytes] = None
            path = (
                frames_dir / (f"f_{local_i:06d}.png" if shutter <= 1 else f"f_{local_i:06d}_0.png")
                if frames_dir is not None else None
            )
            for attempt in range(3):
                shot_start = time.time()
                try:
                    png: Optional[bytes] = None
                    if prefer_cdp:
                        png = self._cdp_capture()
                        if png:
                            frame_png = png
                        else:
                            cdp_failures += 1
                            if cdp_failures >= 3:
                                prefer_cdp = False
                                log.info("CDP capture unavailable; using page.screenshot for the rest of the job")
                    if frame_png is None:
                        self._set_clean_scene_output(True)
                        shot_args = dict(self._capture_opts, omit_background=bool(self._transparent))
                        if cache_images:
                            shot_args["type"] = "png"
                        if clip:
                            shot_args["clip"] = clip
                        if on_frame_bytes is None and path is not None:
                            shot_args["path"] = str(path)
                            self._page.screenshot(**shot_args, timeout=60000)  # type: ignore[union-attr]
                        else:
                            frame_png = self._page.screenshot(**shot_args, timeout=60000)  # type: ignore[union-attr]
                    shot_time = time.time() - shot_start
                    self._counters["screenshots"] = self._counters.get("screenshots", 0) + 1
                    self._counters["shot_ms"] = self._counters.get("shot_ms", 0.0) + shot_time * 1000.0
                    if shot_time > 2.0:
                        log.debug("slow screenshot %.2fs (frame %d)", shot_time, local_i)
                    break
                except Exception as exc:
                    if attempt == 2:
                        raise
                    log.warning("Screenshot retry %d for frame %d: %s", attempt + 1, local_i, exc)
                    self._wait(0.25)
                    if self._cdp is not None and self._page is not None:
                        try:
                            self._cdp = self._page.context.new_cdp_session(self._page)
                        except Exception:
                            self._cdp = None
                            prefer_cdp = False

            write_t0 = time.perf_counter()
            if on_frame_bytes is not None and shutter <= 1:
                assert frame_png is not None
                on_frame_bytes(local_i, frame_png)
            elif path is not None and frame_png is not None:
                path.write_bytes(frame_png)
            self._counters["write_ms"] = self._counters.get("write_ms", 0.0) + (time.perf_counter() - write_t0) * 1000.0

            if shutter > 1 and frames_dir is not None:
                for k in range(1, shutter):
                    sub_t = (fr.frame_index(local_i) + k / shutter) / fr.fps
                    if cancel_event is not None and cancel_event.is_set():
                        raise RenderCancelled()
                    seek_result = self._page.evaluate(
                        "t => { const mf = window.__mf; if (!mf || typeof mf.go !== 'function') "
                        "throw new Error('MotionForge runtime lost during sub-frame capture'); "
                        "return mf.go(t); }", sub_t * 1000.0)  # type: ignore[union-attr]
                    if isinstance(seek_result, str) and seek_result.startswith("error:"):
                        raise RuntimeError(f"Animation API seek failed at {sub_t:.4f}s: {seek_result}")
                    if css_pin:
                        self._page.evaluate("() => window.__mf.pinCss()")  # type: ignore[union-attr]
                    self._wait(max(0.002, settle * 0.6))
                    sub_path = frames_dir / f"f_{local_i:06d}_{k}.png"
                    sub_png = self._cdp_capture() if prefer_cdp else None
                    if sub_png:
                        sub_path.write_bytes(sub_png)
                    else:
                        self._shot(sub_path, clip, cache_images)
            captured += 1
            if on_frame:
                on_frame(local_i, total, t)
        elapsed = max(1e-6, time.time() - start_wall)
        log.info("Captured %d frames in %.1fs (%.1f fps)", captured, elapsed, captured / elapsed)
        return {"frames": captured, "mode": mode, "range": fr, "frames_dir": frames_dir,
                "seconds": elapsed, "clipped": bool(clip), "shutter": shutter,
                "counters": dict(self._counters)}

    def _render_frames_parallel(
        self,
        options: RenderOptions,
        fr: FrameRange,
        total: int,
        first_i: int,
        mode: str,
        clip,
        cache_images: bool,
        css_pin: bool,
        settle: float,
        workers: int,
        frames_dir: Optional[Path],
        on_frame: Optional[Callable[[int, int, float], None]],
        cancel_event: Optional[threading.Event],
        on_frame_bytes: Optional[Callable[[int, bytes], None]],
        options_js: Dict,
    ) -> Dict:
        """Capture deterministic frames across ``workers`` parallel Chromium instances."""
        start_wall = time.time()
        all_items = list(fr.iter_frames())
        max_ahead = workers * 4
        cond = threading.Condition()
        ready_buf: Dict[int, bytes] = {}
        next_emit = 0
        worker_errors: list[BaseException] = []
        sink_error: list[BaseException] = []
        active_workers = workers
        counters_lock = threading.Lock()

        def abort_check() -> bool:
            return (
                (cancel_event is not None and cancel_event.is_set())
                or bool(worker_errors)
                or bool(sink_error)
            )

        def deposit_frame(idx: int, data: bytes) -> None:
            with cond:
                while not abort_check() and (idx - next_emit) >= max_ahead:
                    cond.wait(timeout=0.05)
                if abort_check():
                    return
                ready_buf[idx] = data
                cond.notify_all()

        def sink_loop() -> None:
            nonlocal next_emit
            try:
                while next_emit < total:
                    with cond:
                        while next_emit not in ready_buf:
                            if cancel_event is not None and cancel_event.is_set():
                                return
                            if worker_errors:
                                return
                            if active_workers == 0 and next_emit not in ready_buf:
                                return
                            cond.wait(timeout=0.05)
                        png_bytes = ready_buf.pop(next_emit)
                        cond.notify_all()
                    wt0 = time.perf_counter()
                    if on_frame_bytes is not None:
                        on_frame_bytes(next_emit, png_bytes)
                    elif frames_dir is not None:
                        (frames_dir / f"f_{next_emit:06d}.png").write_bytes(png_bytes)
                    with counters_lock:
                        self._counters["write_ms"] = (
                            self._counters.get("write_ms", 0.0) + (time.perf_counter() - wt0) * 1000.0
                        )
                    _idx, _fn, t_sec = all_items[next_emit]
                    if on_frame:
                        on_frame(next_emit, total, t_sec)
                    next_emit += 1
            except BaseException as exc:  # noqa: BLE001
                sink_error.append(exc)
                with cond:
                    cond.notify_all()

        def capture_slice_on_page(page, cdp, items, *, prepared: bool) -> None:
            prefer_cdp = cdp is not None
            cdp_failures = 0
            local_go_ms = 0.0
            local_shot_ms = 0.0
            local_pin_ms = 0.0
            local_shots = 0
            for local_i, _frame_no, t in items:
                if abort_check():
                    break
                if not prepared or local_i != first_i:
                    gt0 = time.perf_counter()
                    res = page.evaluate(
                        "t => { const mf = window.__mf; if (!mf || typeof mf.go !== 'function') "
                        "throw new Error('MotionForge runtime lost during capture'); return mf.go(t); }",
                        t * 1000.0,
                    )
                    if isinstance(res, str) and res.startswith("error:"):
                        raise RuntimeError(f"Animation API seek failed at {t:.4f}s: {res}")
                    local_go_ms += (time.perf_counter() - gt0) * 1000.0
                if settle > 0:
                    self._wait(settle)
                if css_pin and (not prepared or local_i != first_i):
                    pt0 = time.perf_counter()
                    page.evaluate("() => (window.__mf.pinCss ? window.__mf.pinCss() : 0)")
                    local_pin_ms += (time.perf_counter() - pt0) * 1000.0

                st0 = time.perf_counter()
                png: Optional[bytes] = None
                for attempt in range(3):
                    try:
                        if prefer_cdp:
                            png = self._cdp_capture_with(page, cdp, self._transparent)
                            if not png:
                                cdp_failures += 1
                                if cdp_failures >= 3:
                                    prefer_cdp = False
                        if png is None:
                            self._clean_page(page, self._transparent, self._overlay_only)
                            shot_args = dict(self._capture_opts, omit_background=bool(self._transparent))
                            if cache_images:
                                shot_args["type"] = "png"
                            if clip:
                                shot_args["clip"] = clip
                            png = page.screenshot(**shot_args, timeout=60000)
                        break
                    except Exception:
                        if attempt == 2:
                            raise
                        self._wait(0.15)
                assert png is not None
                local_shot_ms += (time.perf_counter() - st0) * 1000.0
                local_shots += 1
                deposit_frame(local_i, png)

            with counters_lock:
                self._counters["go_ms"] = self._counters.get("go_ms", 0.0) + local_go_ms
                self._counters["shot_ms"] = self._counters.get("shot_ms", 0.0) + local_shot_ms
                self._counters["pin_ms"] = self._counters.get("pin_ms", 0.0) + local_pin_ms
                self._counters["screenshots"] = self._counters.get("screenshots", 0) + local_shots

        def helper_worker(worker_id: int) -> None:
            nonlocal active_workers
            pw = None
            browser = None
            try:
                from playwright.sync_api import sync_playwright

                pw = sync_playwright().start()
                browser = launch_browser(pw, channel=options.channel, gpu=bool(options.gpu))
                scale = max(1, int(options.render_scale))
                w = min(MAX_VIEWPORT, options.width * scale)
                h = min(MAX_VIEWPORT, options.height * scale)
                ctx = new_context(browser, w, h, reduced_motion=True)
                wpage = ctx.new_page()
                wcdp = None
                if bool(getattr(options, "cdp_capture", True)):
                    try:
                        wcdp = ctx.new_cdp_session(wpage)
                    except Exception:
                        wcdp = None
                self._configure_page_for_options(wpage, wcdp, options, self._transparent, self._overlay_only)
                wpage.goto(self.url, wait_until="load", timeout=60000)
                install_runtime(wpage)
                try:
                    wpage.evaluate("src => (0, eval)(src)", STAGE_SOURCE)
                    stage_bg = "transparent" if self._transparent else (options.background or "")
                    wpage.evaluate(
                        "([w, h, o]) => (window.__mfStage ? window.__mfStage.set(w, h, o) : null)",
                        [int(options.width), int(options.height), {
                            "sourceWidth": int(options.source_width or 0),
                            "sourceHeight": int(options.source_height or 0),
                            "mode": options.composition or "fit",
                            "background": stage_bg,
                        }],
                    )
                    if self._overlay_only:
                        wpage.evaluate(
                            "() => { if (window.MFSceneDoc && window.MFSceneDoc.setOverlayOnly) "
                            "window.MFSceneDoc.setOverlayOnly(true); }"
                        )
                except Exception:
                    pass
                self._clean_page(wpage, self._transparent, self._overlay_only)
                w_items = all_items[worker_id::workers]
                if w_items:
                    first_t_ms = w_items[0][2] * 1000.0
                    wpage.evaluate(
                        "([opts, t]) => window.__mf.prepareFrame(opts, t)",
                        [options_js, first_t_ms],
                    )
                    capture_slice_on_page(wpage, wcdp, w_items, prepared=False)
            except BaseException as exc:  # noqa: BLE001
                worker_errors.append(exc)
            finally:
                try:
                    if browser is not None:
                        browser.close()
                except Exception:
                    pass
                try:
                    if pw is not None:
                        pw.stop()
                except Exception:
                    pass
                with cond:
                    active_workers -= 1
                    cond.notify_all()

        sink_thread = threading.Thread(target=sink_loop, daemon=True, name="mf-frame-sink")
        sink_thread.start()
        helpers = [
            threading.Thread(target=helper_worker, args=(wid,), daemon=True, name=f"mf-cap-{wid}")
            for wid in range(1, workers)
        ]
        for th in helpers:
            th.start()
        try:
            capture_slice_on_page(self._page, self._cdp, all_items[0::workers], prepared=True)
        except BaseException as exc:  # noqa: BLE001
            worker_errors.append(exc)
        finally:
            with cond:
                active_workers -= 1
                cond.notify_all()
        for th in helpers:
            th.join()
        sink_thread.join()

        if cancel_event is not None and cancel_event.is_set():
            raise RenderCancelled()
        if worker_errors:
            raise worker_errors[0]
        if sink_error:
            raise sink_error[0]

        elapsed = max(1e-6, time.time() - start_wall)
        log.info("Captured %d frames in %.1fs (%.1f fps, workers=%d)", next_emit, elapsed, next_emit / elapsed, workers)
        return {"frames": next_emit, "mode": mode, "range": fr, "frames_dir": frames_dir,
                "seconds": elapsed, "clipped": bool(clip), "shutter": 1,
                "workers": workers, "counters": dict(self._counters)}

    # ------------------------------------------------------------------
    def _cdp_capture(self) -> Optional[bytes]:
        """Grab the current frame over CDP (lossless PNG, optimizeForSpeed)."""
        return self._cdp_capture_with(self._page, self._cdp, self._transparent)

    @staticmethod
    def _cdp_capture_with(page, cdp, transparent: bool) -> Optional[bytes]:
        if page is None or cdp is None:
            return None
        try:
            params: Dict = {
                "format": "png",
                "optimizeForSpeed": True,
                "captureBeyondViewport": False,
            }
            if transparent:
                params["omitBackground"] = True
            res = cdp.send("Page.captureScreenshot", params)
            data = (res or {}).get("data") or ""
            return base64.b64decode(data) if data else None
        except Exception as exc:
            log.debug("CDP capture unavailable (%s); using page.screenshot", exc)
            return None

    # ------------------------------------------------------------------
    def _recover_frame_session(self) -> bool:
        """Reuse the running browser: fresh page in the same context + runtime.

        Used when a long capture loses its JavaScript world (crash, navigation
        race).  The browser process, the GPU/software compositing setup and the
        local HTTP server are kept, only the document is reloaded.
        """
        if self._context is None or self._browser is None or self._browser.is_connected() is False:
            return False
        try:
            try:
                if self._page is not None:
                    self._page.close()
            except Exception:
                pass
            self._page = self._context.new_page()
            self._page.on("pageerror", lambda err: log.warning("[render] page error: %s", err))
            self._page.goto(self.url, wait_until="load", timeout=60000)
            install_runtime(self._page)
            self._cdp = None
            try:
                self._cdp = self._context.new_cdp_session(self._page)
            except Exception:
                self._cdp = None
            self.controller = AnimationController(self._page)
            return self.controller.ready()
        except Exception as exc:
            log.warning("Frame session recovery failed: %s", exc)
            return False

    # ------------------------------------------------------------------
    def capture_still(self, time_seconds: float, out_png: Path, prepare: bool = True) -> bool:
        if self.controller is None or self._page is None:
            return False
        try:
            if prepare:
                self._page.evaluate(
                    "([opts, t]) => window.__mf.prepareFrame(opts, t)",
                    [{"durationMs": None, "mediaTimeoutMs": 4000}, time_seconds * 1000.0],
                )
            else:
                self._page.evaluate("t => window.__mf.go(t)", time_seconds * 1000.0)
            self._wait(0.08)
            self._set_clean_scene_output(True)
            self._page.screenshot(path=str(out_png), animations="allow",
                                  omit_background=bool(self._transparent))
            return True
        except Exception as exc:
            log.warning("still capture failed: %s", exc)
            return False


class RenderCancelled(RuntimeError):
    pass


class SnapshotWorker(threading.Thread):
    """Background still capture used by the preview inspector.

    Snapshots run in a dedicated Chromium instance so the live preview keeps
    playing.  A single worker is reused for many snapshots; the project is
    reloaded when its folder changes.
    """

    def __init__(self) -> None:
        super().__init__(daemon=True, name="mf-snapshot")
        self._requests: "queue.Queue" = queue.Queue()
        self._stop = threading.Event()
        self._renderer: Optional[FrameRenderer] = None
        self._key: Optional[tuple] = None
        self.result_callback: Optional[Callable[[Path, bool, str], None]] = None

    def request(self, project_root: Path, entry: str, width: int, height: int,
                time_seconds: float, out_png: Path) -> None:
        self._requests.put((project_root, entry, width, height, time_seconds, out_png))

    def stop(self) -> None:
        self._stop.set()
        self._requests.put(None)

    # ------------------------------------------------------------------
    def _ensure_renderer(self, project_root: Path, entry: str, width: int, height: int) -> FrameRenderer:
        key = (str(project_root), entry)
        if self._renderer is not None and self._key == key:
            try:
                self._renderer.controller.prepare(duration_ms=None)
                return self._renderer
            except Exception:
                self._renderer.stop()
                self._renderer = None
        if self._renderer is not None:
            self._renderer.stop()
        renderer = FrameRenderer(project_root, entry)
        renderer.start(RenderOptions(width=width, height=height, fps=30, duration=1))
        self._renderer = renderer
        self._key = key
        return renderer

    def run(self) -> None:
        while not self._stop.is_set():
            item = self._requests.get()
            if item is None:
                break
            project_root, entry, width, height, t, out = item
            try:
                renderer = self._ensure_renderer(project_root, entry, width, height)
                ok = renderer.capture_still(t, out, prepare=False)
                if self.result_callback:
                    self.result_callback(out, ok, "" if ok else "screenshot failed")
            except Exception as exc:
                log.warning("snapshot failed: %s", exc)
                if self.result_callback:
                    self.result_callback(out, False, str(exc))
        if self._renderer is not None:
            self._renderer.stop()
