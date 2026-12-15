'''Render-time containment check for a *written* project.

Serves the project, drives ``MotionForge.seek`` at a few timestamps and reads
``window.__mfContainment`` back, so the generator can report (honestly) which
elements escaped the canvas/safe area and what the runtime corrected.
'''
from __future__ import annotations

import json
from pathlib import Path
from typing import List

from core.ai.canvas_containment import ContainmentReport

#: Timestamps sampled per scene: entrance, middle and exit of the animation.
SAMPLE_FRACTIONS = (0.05, 0.5, 0.95)


class ContainmentCheckError(RuntimeError):
    pass


def check_project_containment(root: str | Path, entry: str, width: int, height: int,
                              duration: float, scenes: List[dict] | None = None,
                              viewport: tuple[int, int] | None = None) -> ContainmentReport:
    '''Open the written project in headless Chromium and return its containment report.

    ``viewport`` deliberately defaults to the output canvas, but a different
    (e.g. desktop) viewport can be forced to prove the canvas — not the viewport
    — defines the design boundary.  Never raises for a *layout* problem; it
    reports it.  It only raises when the page itself cannot be inspected.
    '''
    from playwright.sync_api import sync_playwright
    from core.local_server import LocalServer

    root = Path(root)
    server = LocalServer(root)
    server.start()
    report = ContainmentReport()
    vw, vh = viewport or (width, height)
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=["--disable-gpu", "--hide-scrollbars"])
            context = browser.new_context(viewport={"width": max(320, int(vw)),
                                                    "height": max(320, int(vh))},
                                          device_scale_factor=1, bypass_csp=True)
            page = context.new_page()
            page.goto(server.url_for(entry), wait_until="load", timeout=45000)
            page.wait_for_timeout(250)
            # The runtime is part of the project; ensure the stage knows the canvas.
            page.evaluate(
                "([w, h]) => { try { if (window.__mfStage) window.__mfStage.set(w, h, {mode:'fit'}); }"
                " catch (e) {} }", [int(width), int(height)])
            times: List[float] = []
            for scene in scenes or []:
                start = float(scene.get("start", 0.0))
                length = float(scene.get("duration", 0.0) or 0.0)
                if length > 0:
                    times.extend(start + length * f for f in SAMPLE_FRACTIONS)
            if not times:
                times = [max(0.0, duration * f) for f in SAMPLE_FRACTIONS]
            merged_corrections: List[dict] = []
            merged_remaining: List[dict] = []
            seen = set()
            for stamp in times:
                page.evaluate("t => { const mf = window.MotionForge;"
                              " if (mf && mf.seek) mf.seek(t); }", float(stamp))
                page.wait_for_timeout(40)
                snapshot = page.evaluate(
                    "() => { const c = window.__mfContainment; if (!c) return null;"
                    " return { corrections: c.corrections, validate: c.validate(), canvas: c.canvas }; }")
                if not snapshot:
                    continue
                for item in snapshot.get("corrections") or []:
                    key = (item.get("selector"), json.dumps(item.get("before", {}), sort_keys=True))
                    if key not in seen:
                        seen.add(key)
                        merged_corrections.append(item)
                for item in snapshot.get("validate") or []:
                    key = (item.get("selector"), json.dumps(item.get("box", {}), sort_keys=True))
                    if key not in seen:
                        seen.add(key)
                        merged_remaining.append(item)
                report.canvas = snapshot.get("canvas") or report.canvas
            report.corrections = merged_corrections
            report.remaining = merged_remaining
            context.close()
            browser.close()
    except Exception as exc:
        raise ContainmentCheckError(f"Could not inspect the generated page: {exc}") from exc
    finally:
        server.stop()
    return report
