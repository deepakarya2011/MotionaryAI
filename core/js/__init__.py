"""JavaScript injected into preview/render pages."""
from __future__ import annotations

from config.settings import JS_DIR

STAGE_SOURCE = (JS_DIR / "mf_stage.js").read_text(encoding="utf-8")
#: Editable Scene Objects editor overlay (selection, hover, drag-to-move).
SCENE_EDITOR_SOURCE = (JS_DIR / "mf_scene_editor.js").read_text(encoding="utf-8")
