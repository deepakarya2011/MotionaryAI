"""Help and new-project dialogs."""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QSpinBox,
    QVBoxLayout,
)

from ui.settings_layout import fit_dialog_to_screen, install_wheel_guard
from utils.ffmpeg_utils import FfmpegInfo
from utils.system_info import SystemInfo

class HelpDialog(QDialog):
    """Large, searchable in-app user guide."""
    def __init__(self, ffmpeg_info: FfmpegInfo, system_info: Optional[SystemInfo], parent=None):
        super().__init__(parent)
        from ui.help_center import HelpCenterWidget

        self.setWindowTitle("motionaryAI Help Center")
        self.resize(1320, 900)
        self.setMinimumSize(980, 650)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.addWidget(HelpCenterWidget(ffmpeg_info, system_info, self), 1)
        fit_dialog_to_screen(self, margin=32, minimum_width=960)
        install_wheel_guard(self)


NEW_PROJECT_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>{name}</title>
<link rel="stylesheet" href="styles.css" />
</head>
<body>
<div id="stage">
  <div class="backdrop"></div>
  <h1 class="title">{name}</h1>
  <p class="caption">New motionaryAI project — replace these files with your AI-generated animation.</p>
</div>
<script src="animation.js"></script>
</body>
</html>
"""

NEW_PROJECT_CSS = """html, body { margin: 0; height: 100%; background: {bg}; overflow: hidden; }
#stage { position: relative; width: 100%; height: 100%; display: flex;
         flex-direction: column; align-items: center; justify-content: center;
         font-family: "Segoe UI", sans-serif; color: #fff; overflow: hidden; }
.backdrop { position: absolute; inset: -20%;
            background: radial-gradient(circle at 30% 30%, #2b4c9a, transparent 60%),
                        radial-gradient(circle at 70% 70%, #6b2f9a, transparent 60%);
            background-size: 200% 200%; }
.title { position: relative; font-size: min(9vw, 120px); letter-spacing: 0.08em;
         text-transform: uppercase; margin: 0; }
.caption { position: relative; margin-top: 18px; letter-spacing: 0.2em;
           text-transform: uppercase; font-size: 14px; opacity: 0.7; }
"""

NEW_PROJECT_JS = """/* New motionaryAI project — implement the MotionForge API for exact seeking. */
(function () {
  var tl = null;

  window.MotionForge = {
    duration: {duration},
    fps: {fps},
    width: {width},
    height: {height},

    seek: function (t) {
      // Deterministic frame rendering.
      if (!tl) { tl = build(); }
      tl.pause();
      tl.totalTime(t, false);
    },

    play: function () {
      if (!tl) { tl = build(); }
      tl.restart();
    },

    pause: function () {
      if (tl) { tl.pause(); }
    }
  };

  // Fallback playback for projects without GSAP: simple requestAnimationFrame loop.
  function build() {
    var start = performance.now();
    var title = document.querySelector(".title");
    var backdrop = document.querySelector(".backdrop");
    var anim = {
      pause: function () {{}},
      totalTime: function (t) {{
        var p = Math.min(1, t / {duration});
        title.style.opacity = String(Math.min(1, p * 2.2));
        title.style.transform = "translateY(" + ((1 - Math.min(1, p * 2.2)) * 60) + "px)";
        backdrop.style.backgroundPosition = (p * 60) + "% 50%";
      }},
      restart: function () {{
        start = performance.now();
        var tick = function (now) {{
          var t = ((now - start) / 1000) % {duration};
          anim.totalTime(t);
          requestAnimationFrame(tick);
        }};
        requestAnimationFrame(tick);
      }}
    };
    anim.totalTime(0);
    return anim;
  }

  window.addEventListener("load", function () {{ build().restart(); }});
}})();
"""


class NewProjectDialog(QDialog):
    def __init__(self, default_dir: Path, parent=None, defaults: Optional[dict] = None):
        super().__init__(parent)
        self.setWindowTitle("New Project")
        self.setMinimumWidth(560)
        self.default_dir = Path(default_dir)
        d = defaults or {}
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 18)
        lay.setSpacing(12)
        title = QLabel("New Motion Project")
        title.setObjectName("DialogTitle")
        lay.addWidget(title)
        hint = QLabel("Creates a folder with index.html, styles.css, animation.js and motionforge.json. "
                      "Replace these files with your AI-generated animation, or start editing directly.")
        hint.setObjectName("Muted")
        hint.setWordWrap(True)
        lay.addWidget(hint)

        form = QFormLayout()
        form.setSpacing(8)
        self.name_edit = QLineEdit(d.get("name", "My Motion Project"))
        form.addRow("Project name", self.name_edit)
        self.location_edit = QLineEdit(str(d.get("location", self.default_dir)))
        form.addRow("Location", self.location_edit)
        self.width_spin = QSpinBox()
        self.width_spin.setRange(16, 7680)
        self.width_spin.setValue(int(d.get("width", 1920)))
        self.height_spin = QSpinBox()
        self.height_spin.setRange(16, 4320)
        self.height_spin.setValue(int(d.get("height", 1080)))
        self.fps_spin = QSpinBox()
        self.fps_spin.setRange(1, 240)
        self.fps_spin.setValue(int(d.get("fps", 60)))
        self.duration_spin = QSpinBox()
        self.duration_spin.setRange(1, 3600)
        self.duration_spin.setValue(int(d.get("duration", 10)))
        self.duration_spin.setSuffix(" s")
        self.bg_edit = QLineEdit(d.get("background", "#0b0f1e"))
        form.addRow("Width", self.width_spin)
        form.addRow("Height", self.height_spin)
        form.addRow("FPS", self.fps_spin)
        form.addRow("Duration", self.duration_spin)
        form.addRow("Background", self.bg_edit)
        lay.addLayout(form)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("Create Project")
        buttons.button(QDialogButtonBox.Ok).setObjectName("PrimaryButton")
        buttons.button(QDialogButtonBox.Cancel).setObjectName("GhostButton")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        fit_dialog_to_screen(self, margin=40, minimum_width=420)
        install_wheel_guard(self)

    def values(self) -> dict:
        return {
            "name": self.name_edit.text().strip() or "My Motion Project",
            "location": Path(self.location_edit.text().strip() or str(self.default_dir)),
            "width": self.width_spin.value(),
            "height": self.height_spin.value(),
            "fps": self.fps_spin.value(),
            "duration": self.duration_spin.value(),
            "background": self.bg_edit.text().strip() or "#000000",
        }

    def create(self) -> Path:
        import json

        v = self.values()
        folder = Path(v["location"]) / v["name"]
        folder.mkdir(parents=True, exist_ok=True)
        subst = {
            "name": v["name"], "bg": v["background"], "duration": v["duration"],
            "fps": v["fps"], "width": v["width"], "height": v["height"],
        }
        (folder / "index.html").write_text(NEW_PROJECT_TEMPLATE.format(**subst), encoding="utf-8")
        # CSS/JS braces are syntax, not Python format fields: substitute named
        # placeholders only so properties/functions such as `margin` survive.
        css = NEW_PROJECT_CSS
        js = NEW_PROJECT_JS
        for key, value in subst.items():
            css = css.replace("{" + key + "}", str(value))
            js = js.replace("{" + key + "}", str(value))
        (folder / "styles.css").write_text(css, encoding="utf-8")
        (folder / "animation.js").write_text(js, encoding="utf-8")
        from core.project_manager import default_scenes
        config = {
            "project_name": v["name"],
            "entry": "index.html",
            "width": v["width"],
            "height": v["height"],
            "fps": v["fps"],
            "duration": v["duration"],
            "background": v["background"],
            "margin": 0,
            "scenes": [
                {"name": scene.name, "start": scene.start, "duration": scene.duration, "color": scene.color}
                for scene in default_scenes(v["duration"])
            ],
        }
        (folder / "motionforge.json").write_text(json.dumps(config, indent=2, ensure_ascii=False), encoding="utf-8")
        (folder / "assets").mkdir(exist_ok=True)
        return folder
