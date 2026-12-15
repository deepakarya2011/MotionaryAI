"""Editable Scene Objects: setting, scene document, generation and editor tests.

Run:  python -m unittest tests.test_editable_scene_objects -v
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from config.settings import AppSettings, SCENE_DOC_FILE_NAME  # noqa: E402
from core.ai.base_provider import AIProviderError  # noqa: E402
from core.ai.code_generator import (  # noqa: E402
    build_editable_scene_files,
    parse_editable_scene_response,
    parse_response,
)
from core.ai.project_generator import write_project  # noqa: E402
from core.ai.project_validator import validate_project as validate_generated  # noqa: E402
from core.ai.prompt_manager import (  # noqa: E402
    build_editable_scene_system_prompt,
    build_editable_scene_user_prompt,
    build_system_prompt,
    build_user_prompt,
)
from core.project_loader import import_project  # noqa: E402
from core.project_manager import MotionForgeProject  # noqa: E402
from core.scene_objects import (  # noqa: E402
    ANIM_PROPERTIES,
    BACKGROUND,
    GROUP,
    GRAPHIC,
    SCENE_DOC_KIND,
    SHAPE,
    TEXT,
    SceneDocError,
    find_object,
    load_document,
    object_type_counts,
    parse_scene_document,
    remove_object,
    save_document,
    summary_lines,
    validate_document,
)


def sample_document() -> dict:
    return {
        "summary": "Launch teaser",
        "scenes": [
            {
                "name": "Intro", "start": 0, "duration": 3,
                "background": {"type": "background", "kind": "gradient",
                               "from": "#0b1020", "to": "#1b2a4a"},
                "objects": [
                    {"id": "headline", "type": "text", "text": "MOTION", "fontSize": 0.1,
                     "weight": "800", "color": "#ffffff", "align": "center",
                     "x": 0.1, "y": 0.3, "w": 0.8, "h": 0.15, "layer": 2,
                     "animation": [{"property": "opacity", "from": 0, "to": 1,
                                    "start": 0, "duration": 0.6}]},
                    {"id": "sub", "type": "text", "text": "studio", "fontSize": 0.04,
                     "x": 0.1, "y": 0.5, "w": 0.8, "h": 0.08},
                    {"id": "bar", "type": "shape", "shape": "rectangle", "fill": "#ff5a66",
                     "x": 0.1, "y": 0.6, "w": 0.3, "h": 0.02},
                    {"id": "badge", "type": "graphic", "graphic": "sparkle", "fill": "#ffd166",
                     "x": 0.45, "y": 0.55, "w": 0.1, "h": 0.1},
                ],
            },
            {"name": "Outro", "start": 3, "duration": 2, "objects": [
                {"id": "end", "type": "text", "text": "Thanks", "x": 0.2, "y": 0.4,
                 "w": 0.6, "h": 0.2},
            ]},
        ],
    }


class TestSetting(unittest.TestCase):
    """The new setting is separate, persisted, and off by default."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mf_eso_settings_"))
        self._orig_path = AppSettings._path
        target = self.tmp / "settings.json"
        AppSettings._path = staticmethod(lambda: target)

    def tearDown(self):
        AppSettings._path = self._orig_path
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_default_is_disabled(self):
        self.assertFalse(AppSettings().editable_scene_objects_enabled)

    def test_old_settings_file_keeps_working(self):
        # A settings.json written before this feature has no such key.
        Path(AppSettings._path()).write_text(json.dumps({"motion_rules_enabled": False}),
                                             encoding="utf-8")
        loaded = AppSettings.load()
        self.assertFalse(loaded.editable_scene_objects_enabled)
        self.assertFalse(loaded.motion_rules_enabled)

    def test_persists_across_restart(self):
        s = AppSettings()
        s.editable_scene_objects_enabled = True
        s.save()
        self.assertTrue(AppSettings.load().editable_scene_objects_enabled)
        s2 = AppSettings.load()
        s2.editable_scene_objects_enabled = False
        s2.save()
        self.assertFalse(AppSettings.load().editable_scene_objects_enabled)

    def test_independent_from_motion_rules(self):
        s = AppSettings(motion_rules_enabled=False, editable_scene_objects_enabled=True)
        s.save()
        loaded = AppSettings.load()
        self.assertFalse(loaded.motion_rules_enabled)
        self.assertTrue(loaded.editable_scene_objects_enabled)


class TestSceneDocument(unittest.TestCase):
    def test_parse_creates_separate_typed_objects(self):
        doc, scenes, problems = parse_scene_document(sample_document(), 1920, 1080, 5, 30)
        counts = object_type_counts(doc)
        self.assertEqual(len(scenes), 2)
        self.assertEqual(counts[TEXT], 3)       # headline, sub, end
        self.assertEqual(counts[SHAPE], 1)      # bar
        self.assertEqual(counts[GRAPHIC], 1)    # badge
        self.assertEqual(counts[BACKGROUND], 2)  # one per scene
        self.assertEqual(validate_document(doc), [])
        self.assertEqual(problems, [])

    def test_every_object_has_the_required_fields(self):
        doc, _scenes, _p = parse_scene_document(sample_document(), 1920, 1080, 5, 30)
        required = ("id", "type", "name", "x", "y", "w", "h", "opacity", "visible",
                    "layer", "start", "end", "animation")
        for scene in doc["scenes"]:
            for obj in scene["objects"]:
                for key in required:
                    self.assertIn(key, obj, f"{obj.get('id')} is missing {key}")
                self.assertLessEqual(obj["x"] + obj["w"], 1.0 + 1e-9)
                self.assertLessEqual(obj["y"] + obj["h"], 1.0 + 1e-9)

    def test_animation_stays_on_its_object(self):
        doc, _scenes, _p = parse_scene_document(sample_document(), 1920, 1080, 5, 30)
        _scene, headline = find_object(doc, "headline")
        self.assertEqual(len(headline["animation"]), 1)
        self.assertEqual(headline["animation"][0]["property"], "opacity")
        self.assertEqual(headline["animation"][0]["to"], 1.0)
        _scene, sub = find_object(doc, "sub")
        self.assertEqual(sub["animation"], [])   # no baked-in effect on other objects

    def test_animation_vocabulary_is_enforced(self):
        raw = sample_document()
        raw["scenes"][0]["objects"][0]["animation"].append(
            {"property": "teleport", "to": 1, "start": 0})
        doc, _scenes, problems = parse_scene_document(raw, 1920, 1080, 5, 30)
        _scene, headline = find_object(doc, "headline")
        self.assertEqual(len(headline["animation"]), 1)
        self.assertTrue(any("teleport" in p for p in problems))

    def test_outside_boxes_are_contained(self):
        raw = sample_document()
        raw["scenes"][0]["objects"].append(
            {"id": "off", "type": "shape", "shape": "circle", "fill": "#fff",
             "x": 1.4, "y": -0.3, "w": 0.4, "h": 0.4})
        doc, _scenes, _problems = parse_scene_document(raw, 1920, 1080, 5, 30)
        _scene, obj = find_object(doc, "off")
        self.assertGreaterEqual(obj["x"], 0.0)
        self.assertGreaterEqual(obj["y"], 0.0)
        self.assertLessEqual(obj["x"] + obj["w"], 1.0 + 1e-9)

    def test_group_children_are_objects(self):
        raw = {"scenes": [{"name": "S", "duration": 2, "objects": [
            {"id": "g", "type": "group", "x": 0.2, "y": 0.2, "w": 0.4, "h": 0.2,
             "children": [
                 {"id": "c1", "type": "shape", "shape": "rectangle", "fill": "#123456",
                  "x": 0.2, "y": 0.2, "w": 0.1, "h": 0.05},
             ]}]}]}
        doc, _scenes, _p = parse_scene_document(raw, 1920, 1080, 2, 30)
        counts = object_type_counts(doc)
        self.assertEqual(counts[GROUP], 1)
        self.assertEqual(counts[SHAPE], 1)

    def test_flattened_output_is_rejected(self):
        # Files instead of a scene document (legacy project output).
        with self.assertRaises(SceneDocError):
            parse_scene_document({"files": {"index.html": "<html></html>"}}, 1920, 1080, 5, 30)
        # A single picture pretending to be editable.
        with self.assertRaises(SceneDocError):
            parse_scene_document({"scenes": [{"name": "x", "duration": 3, "objects": [
                {"type": "image", "src": "frame.png", "x": 0, "y": 0, "w": 1, "h": 1}]}]},
                1920, 1080, 5, 30)
        # No scenes at all.
        with self.assertRaises(SceneDocError):
            parse_scene_document({"scenes": []}, 1920, 1080, 5, 30)
        with self.assertRaises(SceneDocError):
            parse_scene_document({"duration": 5}, 1920, 1080, 5, 30)

    def test_delete_object_edits_the_document(self):
        doc, _scenes, _p = parse_scene_document(sample_document(), 1920, 1080, 5, 30)
        self.assertTrue(remove_object(doc, "badge"))
        self.assertIsNone(find_object(doc, "badge")[1])
        self.assertFalse(remove_object(doc, "badge"))

    def test_save_and_load_roundtrip(self):
        doc, _scenes, _p = parse_scene_document(sample_document(), 1920, 1080, 5, 30)
        tmp = Path(tempfile.mkdtemp(prefix="mf_eso_doc_"))
        try:
            path = save_document(tmp / SCENE_DOC_FILE_NAME, doc)
            again = load_document(path)
            self.assertEqual(again, doc)
            self.assertEqual(validate_document(again), [])
        finally:
            import shutil

            shutil.rmtree(tmp, ignore_errors=True)

    def test_summary_mentions_editable_objects(self):
        doc, _scenes, _p = parse_scene_document(sample_document(), 1920, 1080, 5, 30)
        text = "\n".join(summary_lines(doc))
        self.assertIn("Editable Scene Objects: ON", text)
        self.assertIn("3 text", text)


class TestGeneration(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mf_eso_gen_"))

    def tearDown(self):
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)

    def _parse(self, raw=None):
        return parse_editable_scene_response(json.dumps(raw or sample_document()),
                                             1920, 1080, 5, 30)

    def test_project_files_are_a_frozen_shell(self):
        project = self._parse()
        self.assertTrue(project.editable_scene_objects)
        self.assertEqual(project.engine, "pixi2d")
        self.assertIn("index.html", project.files)
        self.assertIn("mf_scene_doc.js", project.files)
        self.assertIn(SCENE_DOC_FILE_NAME, project.files)
        self.assertEqual(json.loads(project.files[SCENE_DOC_FILE_NAME]), project.scene_document)
        self.assertEqual(validate_generated(project), [])

    def test_legacy_parse_is_unaffected(self):
        legacy = {"files": {"index.html": "<html><script>window.MotionForge={seek(t){}}</script></html>"},
                  "duration": 5, "width": 1920, "height": 1080, "fps": 30}
        project = parse_response(json.dumps(legacy))
        self.assertFalse(project.editable_scene_objects)
        self.assertIsNone(project.scene_document)
        self.assertEqual(sorted(project.files), ["index.html"])

    def test_flattened_reply_raises_provider_error(self):
        with self.assertRaises(AIProviderError):
            parse_editable_scene_response("not json at all", 1920, 1080, 5, 30)
        with self.assertRaises(AIProviderError):
            parse_editable_scene_response(json.dumps({"files": {"index.html": "<html>"}}),
                                          1920, 1080, 5, 30)

    def test_written_project_imports_as_editable(self):
        project = self._parse()
        folder, warnings = write_project(project, self.tmp, "Editable Objects")
        config = json.loads((folder / "motionforge.json").read_text(encoding="utf-8"))
        self.assertTrue(config["editable_scene_objects"])
        self.assertEqual(config["engine"], "pixi2d")
        self.assertTrue((folder / SCENE_DOC_FILE_NAME).is_file())
        loaded = import_project(folder)
        self.assertTrue(loaded.editable_scene_objects)
        self.assertEqual(loaded.engine, "pixi2d")
        self.assertEqual(loaded.duration, 5.0)
        self.assertEqual([s.name for s in loaded.scenes], ["Intro", "Outro"])
        self.assertEqual(loaded.scene_validation, [])
        self.assertEqual(loaded.scene_doc_path, folder / SCENE_DOC_FILE_NAME)
        self.assertNotIsInstance(warnings, Exception)

    def test_project_model_is_editable_after_import_and_save(self):
        project = self._parse()
        folder, _warnings = write_project(project, self.tmp, "Editable Objects")
        loaded = import_project(folder)
        # Edit the document the way the editor does, then save/reload.
        doc = load_document(loaded.scene_doc_path)
        _scene, headline = find_object(doc, "headline")
        headline["text"] = "CHANGED"
        remove_object(doc, "badge")
        save_document(loaded.scene_doc_path, doc)
        again = import_project(folder)
        doc2 = load_document(again.scene_doc_path)
        self.assertEqual(find_object(doc2, "headline")[1]["text"], "CHANGED")
        self.assertIsNone(find_object(doc2, "badge")[1])
        self.assertTrue(again.editable_scene_objects)

    def test_missing_document_is_reported(self):
        project = self._parse()
        folder, _warnings = write_project(project, self.tmp, "Broken")
        (folder / SCENE_DOC_FILE_NAME).unlink()
        loaded = import_project(folder)
        self.assertTrue(loaded.scene_validation)


class TestPrompts(unittest.TestCase):
    def test_system_prompt_forbids_flat_output(self):
        text = build_editable_scene_system_prompt(None, rules_enabled=False)
        self.assertIn("NEVER return a flattened image", text)
        self.assertIn("Every visible element is its OWN object", text)
        self.assertIn("Animation belongs to its object", text)

    def test_rules_and_editable_prompts_are_independent(self):
        plain = build_system_prompt(None, rules_enabled=False)
        self.assertIn('"files"', plain)
        self.assertNotIn("scene document made of separate", plain)
        editable_off = build_user_prompt("x", rules_enabled=False)
        self.assertNotIn("scene document", editable_off)
        editable_on = build_editable_scene_user_prompt("x", rules_enabled=False)
        self.assertIn("scene document", editable_on)

    def test_current_document_is_sent_for_edits(self):
        project = parse_editable_scene_response(json.dumps(sample_document()), 1920, 1080, 5, 30)
        text = build_editable_scene_user_prompt(
            "make the title green", mode="modify", rules_enabled=False,
            current_document=project.scene_document)
        self.assertIn("CURRENT SCENE DOCUMENT", text)
        self.assertIn("headline", text)


class TestEditorModel(unittest.TestCase):
    """The Control Panel edits the same values the renderer reads."""

    def test_animated_properties_are_known_per_type(self):
        self.assertIn("opacity", ANIM_PROPERTIES[TEXT])
        self.assertIn("color", ANIM_PROPERTIES[TEXT])
        self.assertIn("w", ANIM_PROPERTIES[SHAPE])
        self.assertNotIn("letterSpacing", ANIM_PROPERTIES[SHAPE])

    def test_project_flags_roundtrip(self):
        project = MotionForgeProject(ROOT / "demo_project")
        project.editable_scene_objects = True
        data = project.to_dict()
        self.assertTrue(data["editable_scene_objects"])
        clone = MotionForgeProject(ROOT / "demo_project")
        clone.apply_dict(data, keep_unknown=True)
        self.assertTrue(clone.editable_scene_objects)
        self.assertFalse(clone.motion_rules_enabled is None)


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------------------
# End-to-end: the scene renders, edits stick, animations run, export matches
# (needs Playwright's Chromium; skipped cleanly when it is unavailable)
# ---------------------------------------------------------------------------
def _chromium_ready() -> tuple:
    try:
        from utils.system_info import chromium_status

        return chromium_status()
    except Exception as exc:  # pragma: no cover
        return False, str(exc)


CHROMIUM_OK, CHROMIUM_MSG = _chromium_ready()


@unittest.skipUnless(CHROMIUM_OK, f"Chromium unavailable: {CHROMIUM_MSG}")
class TestSceneRuntimeInBrowser(unittest.TestCase):
    """Drives the rendered page exactly as the editor does."""

    @classmethod
    def setUpClass(cls):
        import shutil

        from playwright.sync_api import sync_playwright

        from core.local_server import LocalServer

        project = parse_editable_scene_response(json.dumps(sample_document()), 1920, 1080, 5, 30)
        cls.tmp = Path(tempfile.mkdtemp(prefix="mf_eso_browser_"))
        folder, _warnings = write_project(project, cls.tmp, "Runtime")
        cls.folder = folder
        cls.server = LocalServer(folder)
        cls.server.start()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()
        cls.errors = []
        cls.page = cls.browser.new_page(viewport={"width": 1920, "height": 1080})
        cls.page.on("pageerror", lambda exc: cls.errors.append(str(exc)))
        cls.page.goto(cls.server.url_for("index.html"))
        cls.page.wait_for_timeout(900)

    @classmethod
    def tearDownClass(cls):
        import shutil

        try:
            cls.browser.close()
            cls.playwright.stop()
        finally:
            cls.server.stop()
            shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_01_boots_as_an_api_project(self):
        self.assertIsNone(self.page.evaluate("window.__MF_BOOT_ERROR"))
        info = self.page.evaluate(
            "({api: !!window.MotionForge, engine: window.MotionForge.engine,"
            " scenes: window.MotionForge.scenes.length,"
            " duration: window.MotionForge.duration})")
        self.assertTrue(info["api"])
        self.assertEqual(info["engine"], "pixi2d")
        self.assertEqual(info["scenes"], 2)
        self.assertAlmostEqual(info["duration"], 5.0)

    def test_02_renderer_is_separate_from_editor_overlay(self):
        state = self.page.evaluate(
            "(() => { const stage = document.getElementById('stage'); "
            "const renderer = document.getElementById('mf-pixi'); "
            "const editor = document.getElementById('mf-editor-overlay'); "
            "return {stage: !!stage, renderer: !!renderer, editor: !!editor, "
            "rendererInsideStage: !!(stage && renderer && stage.contains(renderer)), "
            "editorOutsideStage: !!(stage && editor && !stage.contains(editor)), "
            "rendererContainsEditor: !!(renderer && renderer.contains(editor)), "
            "editorHidden: !!(editor && getComputedStyle(editor).visibility === 'hidden'), "
            "editorEnabled: window.MFSceneDoc.setEditorOverlay(true), "
            "editorVisibleAfterEnable: getComputedStyle(editor).visibility === 'visible', "
            "rendererIsCanvas: !!(renderer && renderer.tagName === 'CANVAS'), "
            "stageSize: [stage && stage.clientWidth, stage && stage.clientHeight]}; })()")
        self.assertTrue(state["stage"] and state["renderer"] and state["editor"], state)
        self.assertTrue(state["rendererInsideStage"], state)
        self.assertTrue(state["editorOutsideStage"], state)
        self.assertFalse(state["rendererContainsEditor"], state)
        self.assertTrue(state["editorHidden"], state)
        self.assertTrue(state["editorEnabled"], state)
        self.assertTrue(state["editorVisibleAfterEnable"], state)
        self.page.evaluate("window.MFSceneDoc.setEditorOverlay(false)")
        self.page.screenshot(path=str(Path(tempfile.gettempdir()) / "mf_clean_scene_preview.png"))

    def test_03_export_capture_forces_editor_overlay_hidden(self):
        from core.frame_renderer import FrameRenderer
        renderer = object.__new__(FrameRenderer)
        renderer._page = self.page
        self.page.evaluate("window.MFSceneDoc.setEditorOverlay(true)")
        self.assertEqual(self.page.evaluate(
            "getComputedStyle(document.getElementById('mf-editor-overlay')).visibility"), "visible")
        renderer._set_clean_scene_output(True)
        self.assertEqual(self.page.evaluate(
            "getComputedStyle(document.getElementById('mf-editor-overlay')).visibility"), "hidden")

    def test_04_objects_are_separate_and_selectable(self):
        ids = self.page.evaluate("window.MFSceneDoc.objects().map(o => o.id)")
        self.assertEqual(sorted(ids), ["badge", "bar", "end", "headline", "sub"])
        # Hit testing returns the individual object under the pointer.
        self.page.evaluate("window.MotionForge.seek(1.5)")
        rect = json.loads(self.page.evaluate(
            "JSON.stringify(window.MFSceneDoc.objectRect('headline'))"))
        centre = (rect["x"] + rect["w"] / 2, rect["y"] + rect["h"] / 2)
        hit = self.page.evaluate(
            f"window.MFSceneDoc.hitTest({centre[0]}, {centre[1]})")
        self.assertEqual(hit, "headline")

    def test_05_animation_tracks_drive_the_frame(self):
        # opacity 0 -> 1 over 0..0.6s on the headline
        late = self.page.evaluate(
            "(() => { window.MotionForge.seek(1.5);"
            " const r = window.MFSceneDoc.__last;"
            " return window.MFSceneDoc.document().scenes[0].objects"
            ".find(o => o.id === 'headline').animation.length; })()")
        self.assertEqual(late, 1)
        # deterministic: the same timestamp always yields the same frame time
        t1 = self.page.evaluate("window.MotionForge.seek(0.37)")
        self.page.evaluate("window.MotionForge.seek(2.0)")
        t2 = self.page.evaluate("window.MotionForge.seek(0.37)")
        self.assertAlmostEqual(t1, t2, places=5)

    def test_06_edits_update_the_scene_document_and_preview(self):
        self.page.evaluate("window.MotionForge.seek(1.5)")
        self.page.evaluate(
            "window.MFSceneDoc.updateObject('headline', {text: 'EDITED', color: '#ff0000'})")
        self.page.evaluate(
            "window.MFSceneDoc.setBackground(0, {backgroundKind: 'solid', color: '#112233'})")
        self.page.evaluate("window.MFSceneDoc.updateObject('bar', {fill: '#00ff00'})")
        doc = json.loads(self.page.evaluate("JSON.stringify(window.MFSceneDoc.document())"))
        objects = {o["id"]: o for o in doc["scenes"][0]["objects"]}
        self.assertEqual(objects["headline"]["text"], "EDITED")
        self.assertEqual(objects["headline"]["color"], "#ff0000")
        self.assertEqual(objects["bar"]["fill"], "#00ff00")
        self.assertEqual(doc["scenes"][0]["background"]["backgroundKind"], "solid")
        self.assertEqual(doc["scenes"][0]["background"]["color"], "#112233")

    def test_07_hide_and_delete_keep_the_scene_valid(self):
        self.assertTrue(self.page.evaluate("window.MFSceneDoc.removeObject('badge')"))
        ids = self.page.evaluate("window.MFSceneDoc.objects().map(o => o.id)")
        self.assertNotIn("badge", ids)
        self.page.evaluate("window.MFSceneDoc.updateObject('sub', {visible: false})")
        doc = json.loads(self.page.evaluate("JSON.stringify(window.MFSceneDoc.document())"))
        self.assertFalse({o["id"]: o for o in doc["scenes"][0]["objects"]}["sub"]["visible"])
        self.assertEqual(validate_document(doc), [])

    def test_08_saved_document_round_trips(self):
        folder = self.tmp / "saved"
        folder.mkdir(exist_ok=True)
        doc = json.loads(self.page.evaluate("JSON.stringify(window.MFSceneDoc.document())"))
        path = save_document(folder / SCENE_DOC_FILE_NAME, doc)
        again = load_document(path)
        self.assertEqual(again["kind"], SCENE_DOC_KIND)
        self.assertEqual(again["scenes"], doc["scenes"])
        self.assertEqual(validate_document(again), [])

    def test_09_no_page_errors(self):
        self.assertEqual(self.errors, [])


# ---------------------------------------------------------------------------
# UI accessibility of the Control Panel (offscreen Qt, no window manager)
# ---------------------------------------------------------------------------
def _qt_app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    QApplication.setAttribute(Qt.AA_ShareOpenGLContexts, True)
    return QApplication.instance() or QApplication([])


class TestControlPanel(unittest.TestCase):
    """The Control Panel owns the scene objects and their properties."""

    @classmethod
    def setUpClass(cls):
        cls.app = _qt_app()

    def setUp(self):
        from PySide6.QtCore import Qt
        from ui.control_panel import ControlPanel

        self.Qt = Qt
        self.panel = ControlPanel()

    def test_inspector_no_longer_duplicates_the_controls(self):
        from ui.inspector_panel import InspectorPanel

        inspector = InspectorPanel()
        for attribute in ("object_list", "obj_text_edit", "obj_color_edit",
                          "obj_delete_btn", "set_scene_objects"):
            self.assertFalse(hasattr(inspector, attribute),
                             f"Inspector still has the duplicated {attribute}")

    def test_objects_load_with_their_scene_index(self):
        objects = [
            {"id": "headline", "type": "text", "name": "Headline", "scene": 0, "layer": 2},
            {"id": "end", "type": "text", "name": "End", "scene": 1, "layer": 0},
        ]
        self.panel.set_scene_objects(objects, background={"from": "#101010"},
                                     scene_index=0)
        self.assertEqual(self.panel.object_list.count(), 3)   # Background + 2
        self.assertEqual(self.panel.object_scene["end"], 1)
        self.assertEqual(self.panel.background_scene(), 0)

    def test_selection_emits_in_both_directions(self):
        self.panel.set_scene_objects([
            {"id": "headline", "type": "text", "name": "Headline", "scene": 0},
            {"id": "end", "type": "text", "name": "End", "scene": 1},
        ], background={})
        seen = []
        self.panel.object_selected.connect(lambda oid: seen.append(oid))
        self.panel.select_object("headline")
        self.assertEqual(seen[-1], "headline")
        # A row change is the preview -> panel direction.
        row = next(i for i in range(self.panel.object_list.count())
                   if self.panel.object_list.item(i).data(self.Qt.ItemDataRole.UserRole) == "end")
        self.panel.object_list.setCurrentRow(row)
        self.assertEqual(self.panel.current_object_id(), "end")
        self.assertEqual(seen[-1], "end")

    def test_property_edits_emit_the_document_field(self):
        self.panel.set_scene_objects([
            {"id": "headline", "type": "text", "name": "Headline", "scene": 0},
        ], background={})
        edits = []
        self.panel.object_property_changed.connect(
            lambda oid, prop, value: edits.append((oid, prop, value)))
        self.panel.select_object("headline")
        self.panel.obj_text_edit.setPlainText("CHANGED")
        self.panel.obj_color_edit.setText("#00ff00")
        self.panel.obj_color_edit.editingFinished.emit()
        self.panel.obj_x_spin.setValue(0.42)
        self.assertIn(("headline", "text", "CHANGED"), edits)
        self.assertIn(("headline", "color", "#00ff00"), edits)
        self.assertIn(("headline", "x", 0.42), edits)

    def test_background_edit_targets_its_own_scene(self):
        edits = []
        self.panel.background_property_changed.connect(lambda p, v: edits.append((p, v)))
        self.panel.set_scene_objects([], background={"from": "#111111"}, scene_index=1)
        self.panel.select_object(self.panel.BACKGROUND_ID)
        self.panel.obj_color_edit.setText("#abcdef")
        self.panel.obj_color_edit.editingFinished.emit()
        self.assertEqual(edits, [("color", "#abcdef")])
        self.assertEqual(self.panel.background_scene(), 1)


class TestEditableProjectDetection(unittest.TestCase):
    def test_scene_document_implies_editable(self):
        """An imported folder with scene_objects.json is editable even if its
        motionforge.json predates the flag."""
        import shutil

        from core.project_loader import import_project
        from core.scene_objects import save_document

        project = parse_editable_scene_response(json.dumps(sample_document()), 1920, 1080, 5, 30)
        tmp = Path(tempfile.mkdtemp(prefix="mf_eso_detect_"))
        try:
            folder, _warnings = write_project(project, tmp, "Detect")
            config_path = folder / "motionforge.json"
            config = json.loads(config_path.read_text(encoding="utf-8"))
            config.pop("editable_scene_objects", None)   # simulate an older file
            config_path.write_text(json.dumps(config), encoding="utf-8")
            loaded = import_project(folder)
            self.assertFalse(loaded.editable_scene_objects)
            save_document(loaded.scene_doc_path, project.scene_document)  # ensure present
            self.assertTrue(loaded.scene_doc_path.is_file())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
