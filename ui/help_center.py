"""Searchable documentation content and UI for the motionaryAI Help Center."""
from __future__ import annotations

import re
from html import unescape

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton,
    QSplitter, QTextBrowser, QVBoxLayout, QWidget,
)

from config.settings import APP_VERSION, asset_path
from ui.settings_layout import fit_buttons
from ui.settings_layout import install_wheel_guard


def _page(title: str, body: str) -> str:
    return f"<h1>{title}</h1>{body}"


HELP_SECTIONS = [
    ("Welcome to motionaryAI", _page("Welcome to motionaryAI", """
        <p>motionaryAI helps you open a web-based animation project, preview it in embedded Chromium,
        inspect individual moments, choose export settings, and render a video with Chromium and FFmpeg.</p>
        <p><b>AI is optional.</b> Opening, previewing and rendering an existing project are local workflows
        and do not need an AI API. Only the AI-assisted features need a configured provider.</p>
        <h2>Your first render</h2><ol><li>Create or receive a project folder.</li><li>Choose <b>Open Project</b> and select that folder.</li>
        <li>Preview the animation and inspect important frames.</li><li>Set canvas and export options.</li>
        <li>Add a job to the Render Queue, then monitor it until it completes.</li><li>Open the output folder shown by the completed job.</li></ol>
        <div class='tip'><b>Tip:</b> Try a short, low-resolution section first when checking an unfamiliar project.</div>
    """)),
    ("Create Your First Project", _page("Create Your First Project with an AI Coding Agent", """
        <p>You can use VS Code with an AI coding agent to author a project. Ask it to create a complete folder,
        then keep the HTML, scripts, styles, fonts, and images together so local references continue to work.</p>
        <h2>Starter prompt</h2><pre><code>Create a professional 15-second cinematic motion graphics animation using HTML, CSS, JavaScript, SVG and GSAP.

Requirements:
- Full HD 1920x1080 composition, 16:9 aspect ratio, 60 FPS.
- Dark cinematic background, smooth transitions, polished typography.
- Include multiple animated scenes and an index.html entry point.
- Keep all required assets and scripts in this project folder.
- Make the timeline deterministic and seekable for frame-by-frame rendering.
- Implement the window.MotionForge timeline API described in motionaryAI Help.
- Include a motionforge.json project configuration.

Create complete working files and explain how to preview the project locally.</code></pre>
        <p>Save the result in a dedicated folder. Coding agents may produce several files; do not move only
        <code>index.html</code> away from its assets or dependencies.</p>
        <div class='note'><b>Note:</b> The project API and metadata filename retain their MotionForge names for backward compatibility.</div>
    """)),
    ("Open Project", _page("Open Project", """
        <ol><li>Launch motionaryAI and click <b>Open Project</b> in the top toolbar (or press <b>Ctrl+O</b>).</li>
        <li>Select the folder containing the animation files.</li><li>Wait for the local project server and Chromium preview to load.</li>
        <li>Confirm that the expected composition appears and its assets load.</li></ol>
        <p>If a valid <code>motionforge.json</code> names an existing <code>entry</code>, the project loader uses it.
        Otherwise it scans HTML files and ranks likely entry pages, preferring a root <code>index.html</code>.
        Projects without any HTML/HTM entry file cannot be opened as motion projects.</p>
        <h2>If the preview is missing content</h2><ul><li>Confirm the project folder contains its HTML entry file.</li>
        <li>Keep relative image, font, CSS, and JavaScript paths intact and check filename capitalization.</li>
        <li>Include local libraries or modules used by the page. Remote CDN dependencies may be unavailable offline.</li>
        <li>Read project validation warnings and the in-app Logs panel. The app serves projects over a local loopback HTTP server.</li>
        <li>Reload the project after correcting missing files or paths.</li></ul>
    """)),
    ("AI Generation Settings", _page("AI Generation Settings", """
        <p>The AI Assistant panel can generate motion graphics when a provider is configured. The options above
        the prompt guide the requested composition; they do not affect ordinary project import.</p>
        <h2>Writing an effective prompt</h2><p>Describe the subject, audience, visual style, background, camera or object movement,
        typography, scene order, transitions, ending, and desired duration. State what should remain readable and what should not appear.</p>
        <pre><code>Create a 20-second premium product advertisement for a compact wireless speaker.
Use a dark studio background with warm rim light, a slow camera orbit, and restrained gold accents.
Show three scenes: silhouette reveal, close-up feature callouts, and a clean product end card.
Use large readable sans-serif type, smooth eased transitions, no extra logos, and a deterministic seekable timeline.</code></pre>
        <h2>Duration</h2><p>AI Assistant presets are 5, 10, 15, 20, 30, 45, and 60 seconds, plus Custom Duration.
        Custom duration accepts <b>0.5 to 3600 seconds</b>. The inspector and export range can also use custom values.
        Where the user explicitly changes a generation selector, that chosen value is supplied as a technical constraint;
        otherwise prompt detection and project-generation values can inform the request.</p>
        <p><b>Total frames = duration × FPS.</b> For example, 15 seconds × 60 FPS = 900 frames.</p>
        <h2>Aspect ratio and resolution</h2><p>AI generation offers 16:9 landscape, 9:16 portrait, 1:1 square, 4:3 standard,
        3:4 portrait standard, 21:9 cinematic, and Custom. Resolution tiers are 480p, 720p HD, 1080p Full HD,
        1440p QHD, and 2160p 4K. Choose Custom ratio to enter custom dimensions (width 64–7680, height 64–4320).</p>
        <ul><li>16:9: landscape video and YouTube.</li><li>9:16: vertical video, Reels, and Shorts.</li>
        <li>1:1: square social posts.</li><li>4:3: traditional presentation framing.</li>
        <li>3:4: portrait layouts.</li><li>21:9: cinematic widescreen.</li></ul>
        <h2>Frame rate</h2><p>AI generation offers 24, 25, 30, 50, and 60 FPS. 24 FPS is a common cinematic choice;
        25 FPS suits some broadcast workflows; 30 FPS is a general-purpose social choice; 50/60 FPS provide smoother motion.
        A 10-second timeline contains 300 frames at 30 FPS or 600 at 60 FPS. The Project Inspector also supports
        24, 30, 50, 60, and 120 FPS for project timing; export FPS is selected separately.</p>
        <h2>Suggested starting points</h2><table><tr><th>Use</th><th>Ratio</th><th>Size tier</th><th>FPS</th><th>Duration</th></tr>
        <tr><td>YouTube intro</td><td>16:9</td><td>1080p</td><td>30</td><td>10s</td></tr>
        <tr><td>Instagram Reel</td><td>9:16</td><td>1080p</td><td>30</td><td>15s</td></tr>
        <tr><td>Cinematic animation</td><td>16:9</td><td>2160p</td><td>60</td><td>30s</td></tr>
        <tr><td>Logo animation</td><td>1:1</td><td>1080p</td><td>30</td><td>5s</td></tr>
        <tr><td>Product advertisement</td><td>16:9</td><td>1080p</td><td>60</td><td>20s</td></tr></table>
        <p>These are suggestions; select values that suit your project and target platform.</p>
    """)),
    ("Preview & Timeline", _page("Preview and Timeline Controls", """
        <ul><li><b>Play / Pause:</b> play or freeze the preview (Space).</li><li><b>Restart:</b> return to the beginning (Home).</li>
        <li><b>Timeline slider:</b> drag or click to seek to a moment; the timestamp and frame counter update.</li>
        <li><b>Frame step:</b> Left/Right moves one frame; Shift+Left/Right moves approximately one second.</li>
        <li><b>Fullscreen:</b> use the preview control or F11; press Esc to leave fullscreen.</li></ul>
        <p>Preview playback is for interactive review. Final export captures frames at the selected output frame rate,
        rather than recording the preview screen. Preview quality and zoom are view controls; they do not lower export resolution.</p>
    """)),
    ("Inspect Frame", _page("Inspect the Current Frame", """
        <ol><li>Play or scrub to the moment you want to check.</li><li>Press <b>Inspect</b> in the preview controls.</li>
        <li>motionaryAI captures a still at the playhead and displays it in the Inspect pane.</li></ol>
        <p>Use this to review typography, scene transitions, alignment, visual composition, and possible animation glitches.
        Inspect reflects the rendered frame at the current position; move the playhead to compare other moments.</p>
    """)),
    ("Render Video", _page("Render Video", """
        <ol><li>Open a project and confirm it previews correctly.</li><li>Choose <b>Render Video</b> (Ctrl+R).</li>
        <li>Set output size/dimensions and frame rate.</li><li>Choose Format, Codec, Quality, Render mode, and any encoder options.</li>
        <li>Choose the time range and output location.</li><li>Review the summary, then add the job to the queue.</li>
        <li>Monitor progress in Render Queue and open the completed output.</li></ol>
        <h2>Available export controls</h2><ul><li><b>Format:</b> MP4 H.264, MP4 H.265, MOV, WebM, or PNG Sequence.</li>
        <li><b>Codec:</b> Auto, H.264, H.265/HEVC, or VP9 where compatible with the chosen format.</li>
        <li><b>Quality:</b> Draft (CRF 30), Medium (23), High (18), Ultra (14); lower CRF means higher quality and usually larger output.</li>
        <li><b>Render mode:</b> Draft, Balanced, or High Quality. These change capture/encode tradeoffs, not frame timing.</li>
        <li><b>CRF override / bitrate:</b> optional encoder controls; leave automatic unless you need a specific target.</li>
        <li><b>Encoder:</b> automatic hardware when verified, CPU only, or an available verified AMF/NVENC/Quick Sync encoder.</li>
        <li><b>2× supersampling:</b> sharper output at added render cost.</li><li><b>Range:</b> start time and end time (up to 3600s in the controls).</li></ul>
        <p>Keep motionaryAI open while a render is active. Jobs run in the application and are not documented as resumable background tasks.</p>
    """)),
    ("Render Queue", _page("Render Queue", """
        <p>The Render Queue panel tracks submitted jobs and their output paths. It shows status, percentage progress,
        frame progress, capture speed, estimated remaining time, and elapsed time.</p>
        <ul><li>Select a job and use <b>Cancel job</b> to stop it, or <b>Cancel all</b> for all queued/running jobs.</li>
        <li><b>Open output</b> opens the selected completed file/location when available.</li>
        <li>Completed exports are checked with FFprobe for output properties.</li></ul>
        <p>Queued jobs are passed to the render worker and processed in order. A job can be canceled, and you can submit more than one job.
        The queue is managed by the running application; it is not a resumable background service, so keep motionaryAI open while work is active.</p>
    """)),
    ("Project API", _page("Project Settings and Timeline API", """
        <p>Project metadata is stored in <code>motionforge.json</code>. Keep this filename for compatibility.
        It is optional for basic HTML import, but provides explicit canvas, timing, entry, and scene metadata.</p>
        <pre><code>{
  "project_name": "My Animation",
  "entry": "index.html",
  "width": 1920,
  "height": 1080,
  "fps": 60,
  "duration": 12,
  "background": "#000000",
  "scenes": [
    {"name": "Intro", "start": 0, "duration": 4}
  ]
}</code></pre>
        <ul><li><code>project_name</code>: display name.</li><li><code>entry</code>: relative HTML entry file.</li>
        <li><code>width</code>/<code>height</code>: composition canvas in pixels.</li><li><code>fps</code>: timeline frame rate.</li>
        <li><code>duration</code>: timeline length in seconds.</li><li><code>background</code>: canvas background color.</li>
        <li><code>scenes</code>: optional named timeline ranges; each scene has a start and duration.</li></ul>
        <h2>Deterministic JavaScript seek API</h2><pre><code>window.MotionForge = {
  duration: 12,
  fps: 60,
  width: 1920,
  height: 1080,
  seek: function (t) {
    gsap.globalTimeline.seek(t, false);
  }
};</code></pre>
        <p><code>duration</code> is seconds; <code>fps</code> is the target rate; <code>width</code>/<code>height</code> are composition dimensions;
        <code>seek(t)</code> sets the animation to absolute time <code>t</code>. A deterministic seek should derive visuals from that time
        without depending on how many frames played before it. This lets the renderer request frames in order without timing drift.</p>
        <div class='note'>The established <code>window.MotionForge</code> API remains supported. No replacement API is required.</div>
    """)),
    ("Control Modes", _page("Inspector Control Modes", """
        <ul><li><b>api:</b> the project exposes the recommended <code>window.MotionForge</code> timeline API.</li>
        <li><b>dom:</b> the controller can drive detected GSAP, CSS, and media timelines.</li>
        <li><b>raf-replay:</b> custom JavaScript animation loops are replayed against a virtual clock; results may be approximate.</li>
        <li><b>none:</b> ordinary browser playback with no deterministic timeline detected.</li></ul>
        <p>The Inspector indicates the detected mode. API/DOM modes are designed for deterministic seeking.
        RAF replay can be approximate; inspect the result carefully and do not assume frame-perfect output.</p>
    """)),
    ("AI Providers", _page("AI Providers and Configurations", """
        <p>Open <b>Rules → AI Settings</b> to select a provider, model, and API key. Built-in provider choices currently include
        Gemini, OpenRouter, and BluesMinds; user-defined compatible providers can be managed in Custom API Providers.
        BluesMinds supports a custom base URL.</p>
        <p>Use <b>Test Connection</b> to test credentials and <b>Refresh Models</b> where the provider supports discovery.
        Model IDs can also be entered manually. In Saved Configurations, save a named provider/model setup, then select it to Activate,
        Set Default, Edit, Duplicate, or Delete. The active configuration is used as the global AI provider/model preference.</p>
        <p>Keys are stored through the OS credential store (Windows Credential Manager via keyring); settings metadata stores references,
        not raw keys. Do not put API keys in project files or prompts. Existing project preview and rendering do not require a provider.</p>
    """)),
    ("Keyboard Shortcuts", _page("Keyboard Shortcuts", """
        <table><tr><th>Shortcut</th><th>Action</th></tr>
        <tr><td>Space</td><td>Play / pause preview</td></tr><tr><td>Home</td><td>Restart animation</td></tr>
        <tr><td>Left / Right</td><td>Step one frame</td></tr><tr><td>Shift + Left / Right</td><td>Step one second</td></tr>
        <tr><td>Ctrl + O</td><td>Open Project</td></tr><tr><td>Ctrl + N</td><td>New Project</td></tr>
        <tr><td>Ctrl + S</td><td>Save Project</td></tr><tr><td>Ctrl + R</td><td>Render Video</td></tr>
        <tr><td>F11</td><td>Fullscreen preview</td></tr><tr><td>F1</td><td>Open Help Center</td></tr>
        <tr><td>Ctrl + E</td><td>Show Control Panel</td></tr><tr><td>Ctrl + Shift + V</td><td>Voiceover to Motion</td></tr>
        <tr><td>Ctrl + 0</td><td>Restore Default Layout</td></tr><tr><td>Esc</td><td>Exit fullscreen</td></tr></table>
    """)),
    ("System Requirements", _page("System Requirements", """
        <ul><li>Windows 10 or 11.</li><li>Python 3.10 or 3.11 for the supplied setup script.</li>
        <li>FFmpeg and FFprobe for video rendering.</li><li>Playwright Chromium is installed by setup for headless frame capture.</li>
        <li>Node.js is needed for the generated JavaScript syntax validation path and release checks.</li>
        <li>A working graphics/display driver is recommended for the embedded Chromium preview.</li></ul>
        <p>Hardware encoding (NVENC, Intel Quick Sync, or AMD AMF) is optional and used only when detected and verified.
        Chromium still has to capture the frames; hardware encoding speeds up encoding, not browser capture. CPU encoding is the fallback.</p>
    """)),
    ("Troubleshooting", _page("Performance and Troubleshooting", """
        <h2>Rendering performance</h2><p>Higher resolutions mean more pixels per frame; higher FPS means more frames.
        A 30-second, 4K, 60-FPS export is substantially more work than a short 720p test. Chromium frame capture uses system resources;
        hardware encoding does not remove that capture work.</p>
        <h2>Common fixes</h2><ul><li><b>Black preview:</b> wait for page load, check the selected entry file and browser console/log warnings, and verify the project serves over the local server.</li>
        <li><b>Animation does not move:</b> press Play; verify the page's scripts and local dependencies loaded; check whether a timeline API or supported animation timeline was detected.</li>
        <li><b>Slow render:</b> try Draft mode, lower resolution/FPS, or a shorter range; close resource-heavy applications.</li>
        <li><b>Export failed:</b> check the job's error, free disk space, output folder permissions, and FFmpeg/FFprobe paths.</li>
        <li><b>FFmpeg not found:</b> install FFmpeg and use Settings → Auto-detect or set executable paths.</li>
        <li><b>Hardware encoder unavailable:</b> confirm a compatible driver and FFmpeg build; motionaryAI tests encoders and falls back to CPU.</li>
        <li><b>Missing assets:</b> restore referenced files, preserve relative folders and spelling, then reopen the project.</li>
        <li><b>AI connection/invalid key:</b> recheck the selected provider, key, endpoint, and model in AI Settings; rendering an existing project needs no AI key.</li>
        <li><b>Incomplete output:</b> check the job status and FFprobe validation, available storage, and whether the render was canceled or interrupted.</li></ul>
    """)),
    ("Support", _page("Support and Developer", """
        <p>Choose <b>Support</b> in the main menu to open the optional UPI support panel. Scan its QR code with a UPI app if you choose to contribute;
        contributions are voluntary.</p><p>Use the separate <b>GitHub</b> and <b>LinkedIn</b> navigation items to visit the developer profiles.</p>
        <p><b>Created and maintained by Deepak Arya</b></p>
    """)),
]


class HelpCenterWidget(QWidget):
    def __init__(self, ffmpeg_info, system_info, parent=None):
        super().__init__(parent)
        self.setObjectName("HelpCenter")
        self.setStyleSheet("""
            QWidget#HelpCenter { background:#111821; color:#e7edf5; }
            QLabel#HelpBrand { color:#f5f7fb; font-size:23px; font-weight:700; }
            QLabel#HelpStatus { color:#9eacbd; font-size:12px; }
            QLineEdit#HelpSearch { background:#192330; border:1px solid #344458; border-radius:8px; padding:9px; color:#eef3fa; }
            QListWidget#HelpNav { background:#151e29; border:1px solid #2a394b; border-radius:10px; padding:6px; color:#c5d0df; }
            QListWidget#HelpNav::item { padding:9px 8px; border-radius:6px; }
            QListWidget#HelpNav::item:selected { background:#294a73; color:white; }
            QTextBrowser#HelpContent { background:#151e29; border:1px solid #2a394b; border-radius:10px; padding:16px; color:#d9e2ee; }
            QPushButton#HelpCopy { background:#253447; border:1px solid #43566d; border-radius:7px; padding:7px 12px; color:#f3f6fa; }
            QPushButton#HelpCopy:hover { background:#30445c; }
        """)
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 12)
        root.setSpacing(10)
        header = QHBoxLayout()
        brand = QLabel(f"motionaryAI Help Center  ·  {APP_VERSION}")
        brand.setObjectName("HelpBrand")
        logo = QPixmap(str(asset_path("logo.webp")))
        if not logo.isNull():
            logo_label = QLabel()
            logo_label.setPixmap(logo.scaled(42, 42, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            header.addWidget(logo_label)
        header.addWidget(brand)
        header.addStretch(1)
        self.copy_button = QPushButton("Copy section")
        self.copy_button.setObjectName("HelpCopy")
        self.copy_button.setToolTip("Copy the current guide section to the clipboard")
        self.copy_button.clicked.connect(self._copy_section)
        header.addWidget(self.copy_button)
        root.addLayout(header)
        status_text = ffmpeg_info.status_text() if ffmpeg_info else "FFmpeg status unavailable"
        gpu = ", ".join(system_info.gpus) if system_info and system_info.gpus else "GPU information unavailable"
        chromium = "ready" if system_info and system_info.chromium_ready else "status unknown"
        self.status = QLabel(f"{status_text}   ·   {gpu}   ·   Chromium {chromium}")
        self.status.setObjectName("HelpStatus")
        self.status.setWordWrap(True)
        root.addWidget(self.status)

        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        sidebar = QWidget()
        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(0, 0, 6, 0)
        self.search = QLineEdit()
        self.search.setObjectName("HelpSearch")
        self.search.setPlaceholderText("Search guide sections…")
        self.nav = QListWidget()
        self.nav.setObjectName("HelpNav")
        self.nav.setMinimumWidth(230)
        self.nav.setMaximumWidth(310)
        self.content = QTextBrowser()
        self.content.setObjectName("HelpContent")
        self.content.setOpenExternalLinks(True)
        self.content.document().setDefaultStyleSheet("""
            body { font-family:'Segoe UI',sans-serif; font-size:14px; line-height:1.55; color:#d9e2ee; }
            h1 { color:#f5f7fb; font-size:25px; margin:4px 0 18px; }
            h2 { color:#cfe0f6; font-size:18px; margin:22px 0 8px; }
            p, li { color:#d0d9e5; }
            li { margin:5px 0; }
            a { color:#84b7ff; }
            code { color:#b7d4ff; background:#202d3b; }
            pre { white-space:pre-wrap; background:#0e151d; border:1px solid #2c3b4d; border-radius:8px; padding:14px; color:#d9e5f4; }
            table { border-collapse:collapse; width:100%; }
            th { background:#24364b; color:#f0f4fa; text-align:left; }
            td, th { border:1px solid #35465b; padding:8px; }
            .tip { background:#172d30; border-left:4px solid #38b78a; padding:12px; margin:14px 0; }
            .note { background:#2a261b; border-left:4px solid #d9aa53; padding:12px; margin:14px 0; }
        """)
        sidebar_layout.addWidget(self.search)
        sidebar_layout.addWidget(self.nav, 1)
        splitter.addWidget(sidebar)
        splitter.addWidget(self.content)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([260, 850])
        root.addWidget(splitter, 1)
        self._items = []
        for title, html in HELP_SECTIONS:
            item = QListWidgetItem(title)
            item.setData(Qt.UserRole, (title, html))
            item.setData(Qt.UserRole + 1, unescape(re.sub("<[^>]+>", " ", html)))
            self.nav.addItem(item)
            self._items.append(item)
        self.nav.currentItemChanged.connect(self._show_item)
        self.search.textChanged.connect(self._filter_items)
        if self.nav.count():
            self.nav.setCurrentRow(0)
        fit_buttons(self)
        install_wheel_guard(self)

    def _filter_items(self, query: str):
        query = query.strip().casefold()
        first = None
        for item in self._items:
            title, _html = item.data(Qt.UserRole)
            searchable = (title + " " + str(item.data(Qt.UserRole + 1))).casefold()
            item.setHidden(bool(query) and query not in searchable)
            if not item.isHidden() and first is None:
                first = item
        current = self.nav.currentItem()
        if query and (current is None or current.isHidden()) and first is not None:
            self.nav.setCurrentItem(first)
        elif not query and current is not None:
            self.nav.setCurrentItem(current)

    def _show_item(self, current, _previous=None):
        if current is None:
            return
        _title, body = current.data(Qt.UserRole)
        self.content.setHtml("<!DOCTYPE html><html><head><meta charset='utf-8'></head><body>" + body + "</body></html>")

    def _copy_section(self):
        from PySide6.QtWidgets import QApplication
        QApplication.clipboard().setText(self.content.toPlainText())
        self.copy_button.setText("Copied")
