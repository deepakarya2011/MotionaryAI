"""Playwright Chromium management shared by the preview and the renderer.

Two independent entry points:

* :class:`BrowserManager` — lives in the GUI process; launches + keeps a Chromium
  browser alive for the embedded preview.
* :func:`launch_browser` / :func:`open_page` — module level helpers used by the
  background render workers in their own threads.
"""
from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

from utils.logger import get_logger

log = get_logger("browser")

CHROMIUM_ARGS = [
    "--disable-features=Translate,BackForwardCache",
    "--autoplay-policy=no-user-gesture-required",
    "--disable-background-timer-throttling",
    "--disable-backgrounding-occluded-windows",
    "--disable-renderer-backgrounding",
    "--force-color-profile=srgb",
    "--hide-scrollbars",
    "--ignore-certificate-errors",
]

# Flags that keep frame capture cheap.  They never change what is painted, only
# how many copies of the painted surface are produced:
#  * sync-disabled stops the extra CPU raster read-back sync per frame;
#  * partial-raster keeps only the (small) dirty region instead of re-rastering
#    the full viewport for every seek when the GPU is not doing the compositing.
CAPTURE_ARGS = [
    "--disable-gpu-vsync",
    "--num-raster-threads=4",
    "--enable-partial-raster",
    "--disable-smooth-scrolling",
]


def gpu_args(enabled: bool = False, headless: bool = True) -> List[str]:
    """Chromium flags for the requested GPU mode.

    Rendering is deterministic either way.  With ``enabled`` the compositor can
    use the real GPU (helps large canvases/WebGL); when the probe found no usable
    GL renderer the caller keeps it off, because a software GL stack is slower
    than plain CPU rasterization for 2D pages.
    """
    args = list(CHROMIUM_ARGS) + (
        ["--enable-gpu-rasterization", "--ignore-gpu-blocklist", "--enable-zero-copy"]
        if enabled else ["--disable-gpu", "--disable-gpu-compositing"]
    )
    if not headless:
        # Real windows still need a GPU for compositing.
        args = [a for a in args if a not in ("--disable-gpu", "--disable-gpu-compositing")]
    return args + CAPTURE_ARGS


class BrowserError(RuntimeError):
    pass


def check_playwright_installed() -> Optional[str]:
    """Return None if playwright + chromium are usable, else an actionable message."""
    try:
        from playwright.sync_api import sync_playwright  # noqa: F401
    except Exception:
        return (
            "Playwright is not installed.\n\nRun the setup script (setup.ps1) or:\n"
            "  python -m pip install playwright\n  python -m playwright install chromium"
        )
    browsers = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            exe = p.chromium.executable_path
            if exe and Path(exe).exists():
                return None
    except Exception as exc:
        log.warning("Playwright check failed: %s", exc)
    hint = f"\n(browsers path: {browsers})" if browsers else ""
    return (
        "Playwright's Chromium browser is not downloaded.\n\nRun:\n"
        "  python -m playwright install chromium" + hint
    )


class BrowserManager:
    """Keeps one Chromium instance + context/page for the live preview."""

    def __init__(self) -> None:
        self._pw = None
        self._browser = None
        self._context = None
        self._page = None
        self._lock = threading.Lock()
        self.channel: str = ""
        self.extra_headers: Dict[str, str] = {}
        self.muted: bool = False

    # ------------------------------------------------------------------
    @property
    def page(self):
        return self._page

    @property
    def browser(self):
        return self._browser

    def ensure_started(self, width: int = 1280, height: int = 720, use_webgl: bool = True):
        with self._lock:
            if self._browser is not None and self._browser.is_connected():
                self._page.set_viewport_size({"width": width, "height": height})
                return self._page
            from playwright.sync_api import sync_playwright

            self._pw = sync_playwright().start()
            launch_kwargs: Dict[str, Any] = {"headless": True, "args": CHROMIUM_ARGS}
            if not use_webgl:
                launch_kwargs["args"] = CHROMIUM_ARGS + ["--disable-gpu", "--disable-webgl"]
            if self.channel:
                launch_kwargs["channel"] = self.channel
            try:
                self._browser = self._pw.chromium.launch(**launch_kwargs)
            except Exception as exc:
                if self.channel:
                    log.warning("Chromium channel %r failed (%s); falling back to bundled", self.channel, exc)
                    launch_kwargs.pop("channel", None)
                    self._browser = self._pw.chromium.launch(**launch_kwargs)
                else:
                    self._pw.stop()
                    self._pw = None
                    raise BrowserError(f"Could not launch Chromium: {exc}") from exc
            self._context = self._browser.new_context(
                viewport={"width": width, "height": height},
                device_scale_factor=1,
                bypass_csp=True,
                ignore_https_errors=True,
            )
            self._context.add_init_script(
                "try{Object.defineProperty(window,'__mfMuted',{value:false,writable:true});}catch(e){}"
            )
            self._page = self._context.new_page()
            self._page.on("console", lambda msg: log.debug("page console [%s] %s", msg.type, msg.text))
            self._page.on("pageerror", lambda err: log.warning("page error: %s", err))
            log.info("Chromium started for preview (%sx%s)", width, height)
            return self._page

    def new_page(self, width: int, height: int):
        page = self.ensure_started(width, height)
        self._page.set_viewport_size({"width": width, "height": height})
        return page

    def set_muted(self, muted: bool) -> None:
        """Mute/unmute all media in the preview page."""
        self.muted = muted
        if self._page is not None:
            try:
                self._page.evaluate(
                    "m => document.querySelectorAll('audio,video').forEach(e => e.muted = m)", muted
                )
            except Exception:
                pass

    def set_viewport(self, width: int, height: int) -> None:
        if self._page is not None:
            self._page.set_viewport_size({"width": max(1, width), "height": max(1, height)})

    def open_url(self, url: str, width: int, height: int, timeout_ms: int = 45000):
        page = self.new_page(width, height)
        try:
            page.goto(url, wait_until="load", timeout=timeout_ms)
        except Exception as exc:
            raise BrowserError(f"Failed to load {url}: {exc}") from exc
        return page

    def reset_page(self) -> None:
        """Drop the current page (used before loading a different project)."""
        if self._context is not None:
            try:
                if self._page is not None:
                    self._page.close()
            except Exception:
                pass
            try:
                self._page = self._context.new_page()
                self._page.on("console", lambda msg: log.debug("page console [%s] %s", msg.type, msg.text))
                self._page.on("pageerror", lambda err: log.warning("page error: %s", err))
            except Exception as exc:
                log.warning("Could not create new preview page: %s", exc)

    def shutdown(self) -> None:
        with self._lock:
            for obj, name in ((self._browser, "browser"), (self._pw, "playwright")):
                try:
                    if obj is not None:
                        obj.stop() if name == "playwright" else obj.close()
                except Exception:
                    pass
            self._page = None
            self._context = None
            self._browser = None
            self._pw = None


# ---------------------------------------------------------------------------
# Worker-thread helpers
# ---------------------------------------------------------------------------
def launch_browser(playwright, channel: str = "", disable_gpu: bool = True, gpu: bool = False):
    """Launch Chromium for rendering.  ``disable_gpu`` is kept for compatibility:
    GPU rendering is only used when ``gpu=True`` (verified by the hardware probe)."""
    use_gpu = bool(gpu) and not disable_gpu
    args = gpu_args(enabled=use_gpu, headless=True)
    kwargs: Dict[str, Any] = {"headless": True, "args": args}
    if channel:
        kwargs["channel"] = channel
        try:
            return playwright.chromium.launch(**kwargs)
        except Exception as exc:
            log.warning("Launch with channel %r failed (%s); retrying bundled chromium", channel, exc)
            kwargs.pop("channel")
    return playwright.chromium.launch(**kwargs)


def new_context(browser, width: int, height: int, headers: Optional[Dict[str, str]] = None,
                reduced_motion: bool = False):
    return browser.new_context(
        viewport={"width": width, "height": height},
        device_scale_factor=1,
        bypass_csp=True,
        ignore_https_errors=True,
        extra_http_headers=headers or {},
        # Deterministic capture: screenshot()/animations="disabled" must not
        # cancel CSS animations (that reset them to their first frame).
        reduced_motion="reduce" if reduced_motion else "no-preference",
    )
