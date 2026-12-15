"""Comprehensive tests for AI Assistant Video Duration, Saved Provider Configurations,
and boolean/type safety fixes.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


class _FakeKeyringStore:
    """In-memory replacement for OS keyring during tests."""

    def __init__(self) -> None:
        self.data: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.data.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.data[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        self.data.pop((service, username), None)


def _patch_keyring(store: _FakeKeyringStore):
    return unittest.mock.patch.multiple(
        "keyring",
        get_password=store.get_password,
        set_password=store.set_password,
        delete_password=store.delete_password,
    )


class TestVideoDurationPipeline(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def test_duration_options_calculation_and_ui_sync(self) -> None:
        from PySide6.QtWidgets import QComboBox, QPushButton
        from core import aspect_ratio as ar
        from ui.ai_assistant_panel import AIAssistantPanel

        self.assertEqual(ar.DEFAULT_AI_DURATION, 10.0)
        self.assertEqual(ar.calculate_total_frames(15, 60), 900)
        self.assertEqual(ar.calculate_total_frames(20, 30), 600)
        self.assertEqual(ar.calculate_total_frames(10, 24), 240)

        panel = AIAssistantPanel()
        panel.resize(380, 620)
        panel.show()
        self.app.processEvents()

        keys = [panel.duration_combo.itemData(i) for i in range(panel.duration_combo.count())]
        self.assertEqual(keys, [opt for opt, _ in ar.AI_DURATION_OPTIONS])
        self.assertEqual(panel.generation_settings()["duration_seconds"], 10.0)
        self.assertEqual(panel.generation_settings()["total_frames"], 300)

        panel.fps_combo.setCurrentIndex(panel.fps_combo.findData(60))
        panel.duration_combo.setCurrentIndex(panel.duration_combo.findData(15.0))
        self.app.processEvents()
        cfg = panel.generation_settings()
        self.assertEqual(cfg["duration_seconds"], 15.0)
        self.assertEqual(cfg["fps"], 60)
        self.assertEqual(cfg["total_frames"], 900)
        self.assertIn("15s", panel.gen_settings_summary.text())
        self.assertIn("900 frames", panel.gen_settings_summary.text())

        # Custom duration option shows spinbox and updates frame count cleanly
        panel.duration_combo.setCurrentIndex(panel.duration_combo.findData("custom"))
        panel.custom_duration_spin.setValue(25.0)
        self.app.processEvents()
        cfg_custom = panel.generation_settings()
        self.assertTrue(panel.custom_size_row.isVisible())
        self.assertTrue(panel.custom_duration_spin.isVisible())
        self.assertEqual(cfg_custom["duration_seconds"], 25.0)
        self.assertEqual(cfg_custom["total_frames"], 1500)

        # No clipped buttons or narrow combos at panel width 380px
        for combo in panel.findChildren(QComboBox):
            if combo.isVisible():
                self.assertGreaterEqual(combo.width(), 80)
        for btn in panel.findChildren(QPushButton):
            if btn.isVisible() and btn.text():
                self.assertGreaterEqual(btn.width(), btn.fontMetrics().horizontalAdvance(btn.text()))
        panel.close()

    def test_duration_flows_from_ui_to_prompt_worker_preview_and_export(self) -> None:
        from config.settings import AppSettings
        from core.ai.prompt_manager import build_user_prompt
        from core.export_settings import ExportSettings
        from core.project_loader import import_project
        from core.prompt_settings import resolve_project_settings
        from ui.main_window import MainWindow
        from workers.ai_generation_worker import AIGenerationWorker

        win = MainWindow(AppSettings())
        win.resize(1280, 760)
        panel = win.bottom.ai_panel
        panel.aspect_ratio_combo.setCurrentIndex(panel.aspect_ratio_combo.findData("16:9"))
        panel.resolution_combo.setCurrentIndex(panel.resolution_combo.findData("1080p"))
        panel.fps_combo.setCurrentIndex(panel.fps_combo.findData(60))
        panel.duration_combo.setCurrentIndex(panel.duration_combo.findData(15.0))
        panel.prompt.setPlainText("Create a crisp tech reveal.")
        self.app.processEvents()

        ui_cfg = win._current_ui_project_settings()
        resolved = resolve_project_settings(
            panel.prompt.toPlainText(),
            ui_settings=ui_cfg,
            manual_overrides=win._effective_ai_manual_overrides(),
        )
        tech = resolved.to_technical_dict()
        self.assertEqual(tech["duration"], 15.0)
        self.assertEqual(tech["duration_seconds"], 15.0)
        self.assertEqual(tech["total_frames"], 900)

        prompt_body = build_user_prompt("Create a crisp tech reveal.", technical_output=tech)
        self.assertIn("Duration: 15 seconds", prompt_body)
        self.assertIn("Total Frames: 900", prompt_body)

        # Model attempts a wrong duration (7s); worker must enforce 15s (900 frames)
        wrong_duration_response = json.dumps({
            "files": {
                "index.html": '<!doctype html><html><body><script>window.MotionForge={duration:7,seek(t){}}</script></body></html>'
            },
            "duration": 7,
            "width": 1920,
            "height": 1080,
            "fps": 60,
            "summary": "Tech reveal",
        })

        class FakeManager:
            def generate(self, *args, **kwargs):
                return wrong_duration_response

        with tempfile.TemporaryDirectory() as tmp:
            worker = AIGenerationWorker(
                FakeManager(), "Gemini", "gemini-2.5-flash", "sys", prompt_body,
                parent_folder=Path(tmp), project_name="DurationFlow",
                technical=tech,
            )
            out = []
            worker.result.connect(lambda *a: out.append(a))
            worker.run()
            self.assertEqual(len(out), 1)
            proj_folder = Path(out[0][0])

            loaded = import_project(proj_folder)
            self.assertEqual(loaded.duration, 15.0)
            self.assertEqual(loaded.fps, 60)
            self.assertEqual(loaded.generation_settings.get("duration_seconds"), 15.0)
            self.assertEqual(loaded.generation_settings.get("total_frames"), 900)

            exp = ExportSettings(width=loaded.width, height=loaded.height, fps=loaded.fps, duration=loaded.duration)
            self.assertEqual(exp.duration, 15.0)
            self.assertEqual(exp.fps, 60)

            win.open_project(proj_folder)
            self.app.processEvents()
            restored = win.bottom.ai_panel.generation_settings()
            self.assertEqual(restored["duration_seconds"], 15.0)
            self.assertEqual(restored["total_frames"], 900)
            self.assertEqual(win.inspector.duration_spin.value(), 15.0)
        win.close()


class TestSavedConfigurationsManager(unittest.TestCase):
    def test_crud_multi_model_activate_default_duplicate_and_delete(self) -> None:
        from config.settings import AppSettings
        from core.ai.saved_configurations import SavedConfigurations

        store = _FakeKeyringStore()
        with _patch_keyring(store), tempfile.TemporaryDirectory() as tmp:
            with patch("config.settings.settings_dir", return_value=Path(tmp)):
                settings = AppSettings()
                mgr = SavedConfigurations(settings)

                # 1-4: Save multiple independent Gemini models + OpenRouter + local Custom
                r_flash = mgr.save(
                    name="Gemini - Flash",
                    provider="Gemini",
                    model="gemini-2.5-flash",
                    api_key="AIzaSyFakeFlashKey1234567890",
                    streaming=True,
                )
                r_pro = mgr.save(
                    name="Gemini - Pro",
                    provider="Gemini",
                    model="gemini-2.5-pro",
                    api_key="AIzaSyFakeProKey1234567890",
                    streaming=False,
                )
                r_lite = mgr.save(
                    name="Gemini - Flash Lite",
                    provider="Gemini",
                    model="gemini-2.5-flash-lite",
                    api_key="AIzaSyFakeFlashKey1234567890",
                    streaming=True,
                )
                r_or = mgr.save(
                    name="OpenRouter - Qwen",
                    provider="OpenRouter",
                    model="qwen/qwen-2.5-coder-32b-instruct",
                    api_key="sk-or-v1-fake-openrouter-key",
                    streaming=True,
                )
                r_local = mgr.save(
                    name="Local Ollama",
                    provider="Custom: Local Ollama",
                    model="qwen2.5-coder:latest",
                    api_key="",
                    base_url="http://localhost:11434/v1",
                    streaming=False,
                )

                self.assertEqual(len({r_flash["id"], r_pro["id"], r_lite["id"], r_or["id"], r_local["id"]}), 5)
                self.assertEqual(len(mgr.all()), 5)

                # Deep copy guarantee: mutating returned dict never alters persisted record
                fetched = mgr.get(r_flash["id"])
                self.assertIsNotNone(fetched)
                fetched["model"] = "mutated-model"
                fetched["provider_options"]["effort"] = "mutated"
                self.assertEqual(mgr.get(r_flash["id"])["model"], "gemini-2.5-flash")

                # Activate Gemini Pro -> applies Pro's settings & unique key
                activated_key = mgr.activate(r_pro["id"])
                self.assertEqual(activated_key, "AIzaSyFakeProKey1234567890")
                self.assertEqual(settings.ai_provider, "Gemini")
                self.assertEqual(settings.ai_model, "gemini-2.5-pro")
                self.assertFalse(settings.ai_streaming)
                self.assertEqual(settings.ai_active_configuration_id, r_pro["id"])
                self.assertEqual(store.get_password("MotionForgeStudio", settings.ai_active_credential_ref),
                                 "AIzaSyFakeProKey1234567890")

                # Set Gemini Flash as default and reload AppSettings from disk
                mgr.set_default(r_flash["id"])
                settings.save()
                reloaded = AppSettings.load()
                self.assertEqual(reloaded.ai_default_configuration_id, r_flash["id"])
                self.assertEqual(reloaded.ai_active_configuration_id, r_flash["id"])
                self.assertEqual(reloaded.ai_model, "gemini-2.5-flash")

                # Duplicate Gemini Pro -> new ID + independent credential copy
                mgr2 = SavedConfigurations(reloaded)
                dup = mgr2.duplicate(r_pro["id"])
                self.assertNotEqual(dup["id"], r_pro["id"])
                self.assertNotEqual(dup["credential_ref"], r_pro["credential_ref"])
                self.assertEqual(store.get_password("MotionForgeStudio", dup["credential_ref"]),
                                 "AIzaSyFakeProKey1234567890")
                mgr2.save(
                    uid=dup["id"],
                    name="Gemini - Pro Copy",
                    provider="Gemini",
                    model="gemini-3-pro",
                    api_key="AIzaSyFakeCopyKey999999",
                    streaming=True,
                )
                self.assertEqual(mgr2.get(r_pro["id"])["model"], "gemini-2.5-pro")

                # Deleting non-active dup removes only dup's unique key
                mgr2.delete(dup["id"])
                self.assertIsNone(mgr2.get(dup["id"]))
                self.assertIsNone(store.get_password("MotionForgeStudio", dup["credential_ref"]))
                self.assertEqual(store.get_password("MotionForgeStudio", r_pro["credential_ref"]),
                                 "AIzaSyFakeProKey1234567890")

                # Deleting active+default record safely resets active/default IDs without harming remaining records
                mgr2.delete(r_flash["id"])
                self.assertIsNone(mgr2.get(r_flash["id"]))
                self.assertEqual(reloaded.ai_active_configuration_id, "")
                self.assertEqual(reloaded.ai_default_configuration_id, "")
                self.assertEqual(reloaded.ai_active_credential_ref, "")
                self.assertEqual(len(mgr2.all()), 4)
                self.assertEqual(store.get_password("MotionForgeStudio", r_pro["credential_ref"]),
                                 "AIzaSyFakeProKey1234567890")

    def test_legacy_migration_preserves_existing_provider_credentials(self) -> None:
        from config.settings import AppSettings

        store = _FakeKeyringStore()
        store.set_password("MotionForgeStudio", "Gemini", "AIzaSyLegacyGeminiKey777")
        with _patch_keyring(store), tempfile.TemporaryDirectory() as tmp:
            settings_path = Path(tmp) / "settings.json"
            settings_path.write_text(
                json.dumps({
                    "ai_provider": "Gemini",
                    "ai_model": "gemini-2.5-flash",
                    "ai_streaming": False,
                }),
                encoding="utf-8",
            )
            with patch("config.settings.settings_dir", return_value=Path(tmp)):
                loaded = AppSettings.load()
                self.assertEqual(len(loaded.ai_configurations), 1)
                rec = loaded.ai_configurations[0]
                self.assertEqual(rec["provider"], "Gemini")
                self.assertEqual(rec["model"], "gemini-2.5-flash")
                self.assertFalse(rec["streaming"])
                self.assertEqual(store.get_password("MotionForgeStudio", rec["credential_ref"]),
                                 "AIzaSyLegacyGeminiKey777")


class TestTypeSafetyAndBooleanValidation(unittest.TestCase):
    def test_strict_type_validation_never_throws_bool_strip_error(self) -> None:
        from config.settings import AppSettings
        from core.ai.saved_configurations import SavedConfigurations, normalize_bool, normalize_text
        from core.ai_manager import AIManager

        with self.assertRaises(ValueError) as ctx:
            normalize_text(False, field_name="Configuration name", required=True)
        self.assertNotIn("has no attribute 'strip'", str(ctx.exception))

        self.assertTrue(normalize_bool(True))
        self.assertFalse(normalize_bool(False))
        with self.assertRaises(ValueError):
            normalize_bool("yes")
        with self.assertRaises(ValueError):
            normalize_bool(1)

        with self.assertRaises(ValueError):
            AIManager.save_api_key("Gemini", False)  # type: ignore[arg-type]

        store = _FakeKeyringStore()
        with _patch_keyring(store), tempfile.TemporaryDirectory() as tmp, \
                patch("config.settings.settings_dir", return_value=Path(tmp)):
            mgr = SavedConfigurations(AppSettings())
            # Bool passed to any text field raises clean ValueError, never AttributeError
            for kw in (
                {"name": False},
                {"provider": True},
                {"model": False},
                {"api_key": False},
                {"base_url": True},
            ):
                args = {
                    "name": "TestCfg",
                    "provider": "Gemini",
                    "model": "gemini-2.5-flash",
                    "api_key": "AIzaSyFake123",
                    "streaming": True,
                }
                args.update(kw)
                with self.assertRaises(ValueError):
                    mgr.save(**args)  # type: ignore[arg-type]

            # Missing model rejected
            with self.assertRaises(ValueError):
                mgr.save(name="NoModel", provider="Gemini", model="", api_key="AIzaSyFake123")

            # Missing endpoint for custom provider rejected cleanly
            with self.assertRaises(ValueError):
                mgr.save(name="BadCustom", provider="Custom: Local", model="llama3", api_key="", base_url="")

            # Valid custom localhost endpoint succeeds without an API key
            local_rec = mgr.save(
                name="LocalOllama",
                provider="Custom: Local",
                model="qwen2.5-coder",
                api_key=None,
                base_url="http://localhost:11434/v1",
                streaming=False,
            )
            self.assertEqual(local_rec["base_url"], "http://localhost:11434/v1")
            self.assertEqual(local_rec["credential_ref"], "")
            self.assertFalse(mgr.has_stored_key(local_rec))


class TestAISettingsDialogSavedConfigs(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def test_editor_isolation_save_click_edit_cancel_duplicate_name_and_resolve(self) -> None:
        from PySide6.QtWidgets import QInputDialog, QMessageBox, QPushButton
        from config.settings import AppSettings
        from ui.ai_settings_dialog import AISettingsDialog
        from ui.main_window import MainWindow

        store = _FakeKeyringStore()
        with _patch_keyring(store), tempfile.TemporaryDirectory() as tmp, \
                patch("config.settings.settings_dir", return_value=Path(tmp)):
            settings = AppSettings()
            dlg = AISettingsDialog(settings)
            dlg.resize(840, 780)
            dlg.show()
            self.app.processEvents()

            # Fill upper editor and click the actual QPushButton (emits clicked(False)!)
            dlg.provider.setCurrentText("Gemini")
            dlg.model.setCurrentText("gemini-2.5-flash")
            dlg.key.setText("AIzaSyFakeFlashSecretKey11111")
            dlg.stream_check.setChecked(True)
            self.app.processEvents()

            with patch.object(QInputDialog, "getText", return_value=("Gemini - Flash", True)), \
                 patch.object(QMessageBox, "information"):
                dlg.save_config_button.click()
            self.app.processEvents()

            # Second Gemini model via direct helper + click path
            dlg.model.setCurrentText("gemini-2.5-pro")
            dlg.key.setText("AIzaSyFakeProSecretKey22222")
            dlg.stream_check.setChecked(False)
            with patch.object(QInputDialog, "getText", return_value=("Gemini - Pro", True)), \
                 patch.object(QMessageBox, "information"):
                dlg.save_config_button.click()
            self.app.processEvents()

            self.assertEqual(dlg.saved_config_list.count(), 2)
            saved_before = [dict(r) for r in settings.ai_configurations]

            # Mutating ALL upper editor controls must NOT touch saved configurations
            dlg.provider.setCurrentText("OpenRouter")
            dlg.model.setCurrentText("anthropic/claude-3.7-sonnet")
            dlg.key.setText("sk-or-temporary-unsaved")
            dlg.stream_check.setChecked(True)
            self.app.processEvents()
            self.assertEqual([r["provider"] for r in settings.ai_configurations], ["Gemini", "Gemini"])
            self.assertEqual([r["model"] for r in settings.ai_configurations], ["gemini-2.5-flash", "gemini-2.5-pro"])
            self.assertEqual(settings.ai_configurations[0]["streaming"], saved_before[0]["streaming"])
            self.assertEqual(settings.ai_configurations[1]["streaming"], saved_before[1]["streaming"])

            # Edit second record -> Edit Copy loads editor cleanly, Cancel Edit discards changes
            dlg.saved_config_list.setCurrentRow(1)
            dlg.saved_action_buttons["edit"].click()
            self.app.processEvents()
            self.assertTrue(dlg.update_config_button.isVisible())
            self.assertTrue(dlg.save_as_new_button.isVisible())
            self.assertTrue(dlg.cancel_edit_button.isVisible())
            dlg.model.setCurrentText("temporary-unsaved-edit")
            dlg.cancel_edit_button.click()
            self.app.processEvents()
            self.assertFalse(dlg.update_config_button.isVisible())
            self.assertEqual(settings.ai_configurations[1]["model"], "gemini-2.5-pro")

            # Edit again and Update Existing modifies only the edited record
            dlg.saved_config_list.setCurrentRow(1)
            dlg.saved_action_buttons["edit"].click()
            self.app.processEvents()
            dlg.model.setCurrentText("gemini-2.5-pro-exp")
            with patch.object(QMessageBox, "information"):
                dlg.update_config_button.click()
            self.app.processEvents()
            self.assertEqual(settings.ai_configurations[0]["model"], "gemini-2.5-flash")
            self.assertEqual(settings.ai_configurations[1]["model"], "gemini-2.5-pro-exp")

            # Saving with existing name prompts Update Existing / Save as New / Cancel
            dlg.provider.setCurrentText("Gemini")
            dlg.model.setCurrentText("gemini-2.5-flash-lite")
            dlg.key.setText("AIzaSyFakeLiteKey33333")

            class _FakeMsgBox:
                AcceptRole = 0
                ActionRole = 1
                RejectRole = 2

                class ButtonRole:
                    AcceptRole = 0
                    ActionRole = 1
                    RejectRole = 2

                def __init__(self, *args, **kwargs):
                    self._buttons = []
                    self._clicked = None

                def setWindowTitle(self, *_a):
                    pass

                def setText(self, *_a):
                    pass

                def addButton(self, text, _role):
                    btn = object()
                    self._buttons.append((text, btn))
                    if text == "Save as New":
                        self._clicked = btn
                    return btn

                def exec(self):
                    return 0

                def clickedButton(self):
                    return self._clicked

                @staticmethod
                def information(*_args, **_kwargs):
                    return 0

                @staticmethod
                def warning(*_args, **_kwargs):
                    return 0

            with patch.object(
                QInputDialog,
                "getText",
                side_effect=[("Gemini - Flash", True), ("Gemini - Flash Copy", True)],
            ), patch("ui.ai_settings_dialog.QMessageBox", _FakeMsgBox):
                dlg.save_config_button.click()
            self.app.processEvents()
            self.assertEqual(dlg.saved_config_list.count(), 3)

            # Activate Gemini - Pro (row 1) and test MainWindow._resolve_ai_target()
            dlg.saved_config_list.setCurrentRow(1)
            with patch.object(QMessageBox, "information"):
                dlg.saved_action_buttons["activate"].click()
            self.app.processEvents()

            win = MainWindow(settings)
            provider, model, key = win._resolve_ai_target()
            self.assertEqual((provider, model, key), ("Gemini", "gemini-2.5-pro-exp", "AIzaSyFakeProSecretKey22222"))

            # Cancelling open_ai_settings() must restore saved configs and credential ref unchanged
            snapshot_count = len(win.settings.ai_configurations)
            snapshot_active = win.settings.ai_active_configuration_id
            snapshot_ref = win.settings.ai_active_credential_ref

            def _mutate_and_cancel(dialog_self):
                dialog_self.saved_configs.delete(snapshot_active, persist=False)
                return 0  # QDialog.Rejected

            with patch("ui.ai_settings_dialog.AISettingsDialog.exec", _mutate_and_cancel):
                win.open_ai_settings()
            self.assertEqual(len(win.settings.ai_configurations), snapshot_count)
            self.assertEqual(win.settings.ai_active_configuration_id, snapshot_active)
            self.assertEqual(win.settings.ai_active_credential_ref, snapshot_ref)

            # Button text must never clip at standard dialog widths
            for btn in dlg.findChildren(QPushButton):
                if btn.isVisible() and btn.text():
                    self.assertGreaterEqual(btn.width(), btn.fontMetrics().horizontalAdvance(btn.text()))

            # Never leak API keys in list labels or status text
            list_texts = "\n".join(dlg.saved_config_list.item(i).text() for i in range(dlg.saved_config_list.count()))
            self.assertNotIn("AIzaSyFake", list_texts)
            self.assertNotIn("AIzaSyFake", dlg.status.text())

            win.close()
            dlg.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
