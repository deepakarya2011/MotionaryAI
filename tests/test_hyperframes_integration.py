"""Dedicated integration tests for HyperFrames inside Voiceover to Motion ONLY.

Verifies:
1. Local HyperFrames CLI discovery & Apache-2.0 isolation.
2. Normal MotionForge projects remain unaffected (is_hyperframes_project == False).
3. HyperFrames <template> compositions pass real `hyperframes check --json`.
4. Concept-aware SVG diagrams (AI agent architecture, API flow, comparison chart).
5. Layer toggles (`original_video_background`, `generate_motion_graphics`,
   `generate_captions`) update `index.html` and `overlay.html` independently.
6. Offline `hf_preview_runtime.js` drives deterministic `window.MotionForge.seek(t)`
   inside Chromium with zero page errors.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.hyperframes import (  # noqa: E402
    build_hyperframes_project,
    detect_hyperframes_status,
    is_hyperframes_project,
    parse_hyperframes_reply,
    run_hyperframes_check,
    update_hyperframes_layer_toggles,
)
from core.voiceover_motion import PlanEntry, captions_from_segments  # noqa: E402
from core.voiceover_options import GenerationOptions, caption_preset  # noqa: E402


class TestHyperFramesIsolationAndComposition(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mf_hf_unit_"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_status_and_non_vo2m_project_isolation(self):
        status = detect_hyperframes_status()
        self.assertEqual(status.license_name, "Apache-2.0")
        normal_proj = self.tmp / "normal_editor_project"
        normal_proj.mkdir()
        (normal_proj / "motionforge.json").write_text(
            json.dumps({"entry": "index.html", "engine": "pixi2d"}),
            encoding="utf-8",
        )
        self.assertFalse(is_hyperframes_project(normal_proj))

        vo2m_proj = self.tmp / "vo2m_project"
        vo2m_proj.mkdir()
        (vo2m_proj / "motionforge.json").write_text(
            json.dumps({"entry": "index.html", "vo2m_engine": "hyperframes"}),
            encoding="utf-8",
        )
        self.assertTrue(is_hyperframes_project(vo2m_proj))

    def test_build_concept_diagrams_and_layer_toggles(self):
        plan = [
            PlanEntry(
                index=0, scene_id="scene_1", name="Agents", start=0.0, end=2.0,
                narration="Aaj hum AI agents ke baare mein jaanenge.",
                concept="AI Agent Architecture",
                placement={"x": 0.06, "y": 0.08, "w": 0.44, "h": 0.24},
            ),
            PlanEntry(
                index=1, scene_id="scene_2", name="Metrics", start=2.0, end=4.0,
                narration="Accuracy jumped from 45% to 92%.",
                concept="Performance Comparison Chart",
                placement={"x": 0.08, "y": 0.12, "w": 0.44, "h": 0.24},
            ),
        ]
        caps = captions_from_segments(
            [
                {"start": 0.1, "end": 1.8, "text": "Aaj hum AI agents ke baare mein jaanenge."},
                {"start": 2.1, "end": 3.8, "text": "Accuracy 45% se 92% tak pahunchi."},
            ],
            4.0,
            "hi-Latn",
        )
        semantic = [
            {"start": 0.1, "end": 1.8, "text": "Today we learn AI agents architecture."},
            {"start": 2.1, "end": 3.8, "text": "Accuracy improved from 45% to 92%."},
        ]
        palette = {"background": "#0b0f16", "surface": "#16213e", "primary": "#3b82f6",
                   "accent": "#f59e0b", "text": "#ffffff"}
        out = self.tmp / "hf_proj"
        written = build_hyperframes_project(
            out, plan, caps, semantic, GenerationOptions(),
            caption_preset("Minimal Clean"), palette,
            640, 360, 10, 4.0, source_video_rel="assets/media/source.mp4",
        )
        self.assertIn("compositions/scene_1.html", written)
        self.assertIn("compositions/scene_2.html", written)
        self.assertIn("compositions/captions.html", written)
        self.assertIn("Agent", written["compositions/scene_1.html"])
        self.assertIn("92%", written["compositions/scene_2.html"])
        self.assertIn("Aaj hum AI agents", written["compositions/captions.html"])
        self.assertIn('id="mf-source-video"', (out / "index.html").read_text(encoding="utf-8"))
        self.assertFalse((out / "overlay.html").exists())

        # Turn Captions OFF while keeping Motion Graphics & Video ON.
        update_hyperframes_layer_toggles(
            out,
            GenerationOptions(generate_captions=False, generate_motion_graphics=True,
                              original_video_background=True),
            palette=palette,
            source_video_rel="assets/media/source.mp4",
        )
        idx_html = (out / "index.html").read_text(encoding="utf-8")
        self.assertIn('data-composition-id="captions"', idx_html)
        cap_tag = [ln for ln in idx_html.splitlines() if 'id="captions"' in ln][0]
        self.assertIn('data-hidden="true"', cap_tag)
        gfx_tag = [ln for ln in idx_html.splitlines() if 'id="scene_1"' in ln][0]
        self.assertNotIn('data-hidden="true"', gfx_tag)

        # Turn Background OFF and Motion Graphics OFF while re-enabling Captions.
        update_hyperframes_layer_toggles(
            out,
            GenerationOptions(generate_captions=True, generate_motion_graphics=False,
                              original_video_background=False),
            palette=palette,
            source_video_rel="",
        )
        idx_html2 = (out / "index.html").read_text(encoding="utf-8")
        self.assertNotIn('id="mf-source-video"', idx_html2)
        gfx_tag2 = [ln for ln in idx_html2.splitlines() if 'id="scene_1"' in ln][0]
        self.assertIn('data-hidden="true"', gfx_tag2)
        cap_tag2 = [ln for ln in idx_html2.splitlines() if 'id="captions"' in ln][0]
        self.assertNotIn('data-hidden="true"', cap_tag2)

    def test_parse_hyperframes_ai_reply_validates_contract(self):
        good = json.dumps({
            "summary": "AI sub-composition",
            "duration": 4.0,
            "width": 640,
            "height": 360,
            "fps": 10,
            "files": {
                "compositions/scene_1.html": (
                    "<template><style>#root{position:absolute;inset:0;background:transparent!important;}</style>"
                    '<div id="root" data-composition-id="scene_1" data-width="640" data-height="360">'
                    '<div id="s1" class="clip" data-start="0" data-duration="2"><span id="s1t">OK</span></div>'
                    "</div><script>const tl=gsap.timeline({paused:true});"
                    'tl.fromTo("#s1t",{opacity:0},{opacity:1,duration:0.3},0);'
                    'window.__timelines=window.__timelines||{};window.__timelines["scene_1"]=tl;'
                    "</script></template>"
                ),
            },
        })
        parsed = parse_hyperframes_reply(good, 4.0, 640, 360, 10)
        self.assertIn("compositions/scene_1.html", parsed)

        bad_raf = good.replace("gsap.timeline", "requestAnimationFrame(()=>{});gsap.timeline")
        with self.assertRaises(Exception):
            parse_hyperframes_reply(bad_raf, 4.0, 640, 360, 10)


class TestHyperFramesCLIAndRuntime(unittest.TestCase):
    def test_hyperframes_check_and_preview_runtime_in_browser(self):
        status = detect_hyperframes_status()
        if not status.available:
            self.skipTest("HyperFrames CLI not installed locally")
        tmp = Path(tempfile.mkdtemp(prefix="mf_hf_chk_"))
        try:
            plan = [
                PlanEntry(
                    index=0, scene_id="scene_1", name="AI Agents", start=0.0, end=2.0,
                    narration="Aaj hum AI agents dekhenge.",
                    concept="AI Agent Architecture",
                    placement={"x": 0.06, "y": 0.08, "w": 0.50, "h": 0.25},
                ),
            ]
            caps = captions_from_segments(
                [{"start": 0.1, "end": 1.8, "text": "Aaj hum AI agents dekhenge."}],
                2.0,
                "hi-Latn",
            )
            build_hyperframes_project(
                tmp, plan, caps,
                [{"start": 0.0, "end": 2.0, "text": "Today we see AI agents."}],
                GenerationOptions(original_video_background=True),
                caption_preset("Minimal Clean"),
                {"background": "#0b0f16", "surface": "#16213e", "primary": "#3b82f6",
                 "accent": "#f59e0b", "text": "#ffffff"},
                640, 360, 10, 2.0, source_video_rel="",
            )
            chk = run_hyperframes_check(tmp, samples=3, timeout=90)
            self.assertTrue(chk.get("ok"), chk)

            # Verify offline hf_preview_runtime.js drives window.MotionForge cleanly in Playwright.
            os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
            from playwright.sync_api import sync_playwright
            from core.browser_manager import launch_browser, new_context
            from core.local_server import LocalServer

            srv = LocalServer(tmp)
            srv.start()
            pw = sync_playwright().start()
            browser = launch_browser(pw)
            try:
                ctx = new_context(browser, 640, 360, reduced_motion=True)
                page = ctx.new_page()
                errors = []
                page.on("pageerror", lambda err: errors.append(str(err)))
                page.goto(srv.url_for("index.html"), wait_until="load", timeout=30000)
                page.evaluate("() => window.MotionForge && window.MotionForge.ready ? window.MotionForge.ready() : true")
                page.evaluate("() => window.MotionForge.seek(1.0)")
                state = page.evaluate(
                    "() => ({ engine: window.MotionForge.engine, t: window.MotionForge.time(), "
                    "hostVis: document.getElementById('scene_1').style.display, "
                    "capText: document.getElementById('cap_1-pill') && document.getElementById('cap_1-pill').textContent })"
                )
                self.assertEqual(errors, [])
                self.assertEqual(state["engine"], "hyperframes")
                self.assertEqual(state["hostVis"], "block")
                self.assertIn("Aaj hum AI agents", state["capText"])
            finally:
                browser.close()
                pw.stop()
                srv.stop()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_portrait_caption_scaling_and_subcomposition_sanitization(self):
        from core.hyperframes.composer import _sanitize_subcomposition_html

        raw_ai = json.dumps({
            "files": {
                "compositions/scene_2.html": (
                    '<template><style>#root{background:transparent!important;}</style>'
                    '<div id="root" data-composition-id="scene_2" data-width="720" data-height="1280">'
                    '<div class="clip" data-start="6.00" data-duration="4.00"><div id="c">Hi</div></div>'
                    '</div>'
                    '<script src="https://cdnjs.cloudflare.com/ajax/libs/gsap/3.12.2/gsap.min.js"></script>'
                    '<script>const tl = gsap.timeline({ paused: true });'
                    'tl.fromTo("#c",{opacity:0},{opacity:1,duration:0.3},0);'
                    'window.__timelines = window.__timelines || {}; window.__timelines["scene_2"] = tl;</script>'
                    '</template>'
                )
            }
        })
        parsed = parse_hyperframes_reply(raw_ai, 10.0, 720, 1280, 60)
        comp = _sanitize_subcomposition_html(parsed["compositions/scene_2.html"], scene_start=6.0, scene_duration=4.0)
        self.assertNotIn("cdnjs.cloudflare.com", comp)
        self.assertIn("(function ()", comp)
        self.assertIn('data-start="0.00"', comp)

        plan = [
            PlanEntry(index=0, scene_id="scene_1", name="Hook", start=0.0, end=6.0,
                      narration="Intro", concept="Intro"),
            PlanEntry(index=1, scene_id="scene_2", name="Body", start=6.0, end=10.0,
                      narration="Body", concept="Body"),
        ]
        caps = captions_from_segments([{"start": 0.0, "end": 3.0, "text": "Bhai dekho tool"}], 10.0, "hi")
        tmp = Path(tempfile.mkdtemp(prefix="mf_hf_portrait_"))
        try:
            written = build_hyperframes_project(
                tmp, plan, caps, [], GenerationOptions(), caption_preset("Minimal Clean"),
                {"primary": "#4f8cff", "accent": "#ffd166", "text": "#ffffff"},
                width=720, height=1280, fps=60, duration=10.0,
                ai_files={"compositions/scene_2.html": parsed["compositions/scene_2.html"]},
            )
            self.assertIn('data-start="0.00"', written["compositions/scene_2.html"])
            # Portrait 720x1280 caption font should scale with min(w, h), remaining under 40px.
            self.assertRegex(written["compositions/captions.html"], r"font-size:\s*(2[0-9]|3[0-9])px")
            self.assertIn("white-space: normal", written["compositions/captions.html"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_unified_registry_semantic_search_adapters_and_licenses(self):
        from core.hyperframes import (
            get_motion_entry,
            list_transitions,
            list_visual_styles,
            registry_summary,
            render_registry_composition,
            search_motion_registry,
        )

        summary = registry_summary()
        self.assertGreaterEqual(summary["total_motions"], 1000)
        self.assertGreaterEqual(summary["transitions"], 100)
        self.assertGreaterEqual(summary["visual_styles"], 80)
        self.assertGreaterEqual(summary["by_repo"].get("https://github.com/GovinduSasanka/opus-motion-library", 0), 600)
        # Restricted / unlicensed repositories must never be imported into the catalog.
        repos_joined = " ".join(summary["by_repo"].keys()).lower()
        self.assertNotIn("ali-abassi/remotion-templates", repos_joined)
        self.assertNotIn("locomotion-pro/locomotion", repos_joined)
        self.assertNotIn("remotion-dev/animated-captions", repos_joined)
        self.assertEqual(len(list_visual_styles()), summary["visual_styles"])
        self.assertGreaterEqual(len(list_transitions("16:9")), 50)

        hits = search_motion_registry("AI agents can connect to multiple tools", aspect_ratio="16:9", limit=8)
        self.assertTrue(hits)
        agent_entry = get_motion_entry(hits[0]["id"])
        self.assertIsNotNone(agent_entry)

        rendered = render_registry_composition(
            "scene_agent",
            "AI Agent Tools",
            "Agents connect APIs and storage",
            entry_meta=agent_entry,
            width=1920,
            height=1080,
            duration=4.5,
        )
        self.assertIn("<template>", rendered)
        self.assertIn('window.__timelines["scene_agent"]', rendered)

        asset_html = render_registry_composition(
            "scene_logo",
            "Brand Showcase",
            "Uploaded product badge",
            entry_meta={"category": "product", "image_fields": ["image"]},
            width=720,
            height=1280,
            duration=4.0,
            asset_src="assets/images/logo.png",
        )
        self.assertIn('src="assets/images/logo.png"', asset_html)

    def test_caption_presets_count_and_word_sync_rendering(self):
        from core.hyperframes.composer import _render_captions_composition
        from core.voiceover_options import CAPTION_PRESETS, CAPTION_PRESET_NAMES, caption_preset

        self.assertGreaterEqual(len(CAPTION_PRESETS), 45)
        self.assertEqual(len(CAPTION_PRESET_NAMES), len(set(CAPTION_PRESET_NAMES)))
        caps = captions_from_segments(
            [{"start": 0.0, "end": 3.0, "text": "Bhai AI tool super fast hai"}],
            3.0,
            "hi-Latn",
        )
        for pname in ("Karaoke Gold Fill", "Scaling Active Word", "Animated Pill Backdrop", "Glitch Split"):
            html = _render_captions_composition(caps, caption_preset(pname), 720, 1280, 3.0)
            self.assertIn("hf-cap-w", html)
            self.assertIn('window.__timelines["captions"]', html)

    def test_local_server_http_range_and_webm_preview_fallback(self):
        import urllib.request
        from core.local_server import LocalServer

        tmp = Path(tempfile.mkdtemp(prefix="mf_srv_range_"))
        try:
            payload = b"0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
            (tmp / "test.webm").write_bytes(payload)
            (tmp / "assets" / "media").mkdir(parents=True)
            (tmp / "assets" / "media" / "preview.webm").write_bytes(payload)
            with LocalServer(tmp) as srv:
                req = urllib.request.Request(srv.url_for("test.webm"), headers={"Range": "bytes=4-9"})
                with urllib.request.urlopen(req, timeout=5) as resp:
                    self.assertEqual(resp.status, 206)
                    self.assertEqual(resp.headers.get("Accept-Ranges"), "bytes")
                    self.assertEqual(resp.read(), b"456789")

            plan = [PlanEntry(index=0, scene_id="scene_1", name="Hook", start=0.0, end=3.0, narration="Hi")]
            written = build_hyperframes_project(
                tmp, plan, [], [], GenerationOptions(), caption_preset("Minimal Clean"),
                {"primary": "#4f8cff", "accent": "#ffd166", "text": "#ffffff"},
                720, 1280, 60, 3.0, source_video_rel="assets/media/source.mp4",
            )
            self.assertIn('data-preview-src="assets/media/preview.webm"', written["index.html"])
            self.assertIn("canPlayType", written["hf_preview_runtime.js"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
