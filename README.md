# MotionaryAI

<p align="center">
  <img src="assets/logo.webp" alt="MotionaryAI logo" width="220">
</p>

<p align="center">
  <strong>AI-assisted motion graphics preview and rendering studio for Windows.</strong><br>
  Build web-based animations, preview them in Chromium, and export videos with FFmpeg.
</p>

<p align="center">
  <a href="https://github.com/deepakarya2011/MotionaryAI">GitHub Repository</a> ·
  <a href="https://github.com/deepakarya2011/MotionaryAI/issues">Report an Issue</a> ·
  <a href="https://www.linkedin.com/in/deepak-arya-860881276/">Developer</a>
</p>

> **License notice:** MotionaryAI is source-available under a custom Personal Use & Private Modification License. You may use it personally and modify your own local copy privately. You may not redistribute the original or modified project, rebrand it, or publish it as your own. See [LICENSE](LICENSE). This is **not** an OSI-approved open-source license.

## Overview

MotionaryAI is a Windows desktop studio for importing, previewing, inspecting, and rendering HTML/CSS/JavaScript motion-graphics projects. It embeds Chromium for live preview and uses Playwright plus FFmpeg for frame-based video export. AI generation is optional; normal import, preview, and rendering workflows can be used without an AI API.

## Product demos

### 20-second intro

A short visual introduction to MotionaryAI.

<p align="center">
  <video src="https://raw.githubusercontent.com/deepakarya2011/MotionaryAI/main/assets/intro.mp4" width="100%" autoplay muted loop playsinline controls>
    <a href="assets/intro.mp4">Watch the MotionaryAI intro</a>
  </video>
</p>

### 75-second — How to use MotionaryAI

A practical walkthrough: OpenRouter API setup, free-model selection, connecting and saving provider settings, writing a prompt, choosing optional Rules, generating an animation, and rendering the result.

<p align="center">
  <video src="https://raw.githubusercontent.com/deepakarya2011/MotionaryAI/main/assets/how%20to%20use.mp4" width="100%" controls playsinline>
    <a href="assets/how%20to%20use.mp4">Watch the MotionaryAI tutorial</a>
  </video>
</p>

> If your GitHub client does not render inline video, use the [20-second intro](assets/intro.mp4) or [75-second tutorial](assets/how%20to%20use.mp4) links to open the MP4 files.

## Features

- Import existing HTML/CSS/JS projects without modifying their source files.
- Preview animations, scrub the timeline, and inspect individual frames.
- Render video and image-sequence outputs through FFmpeg.
- Work with structured scenes and motion-graphics projects.
- Optional AI-assisted generation through supported providers.
- Store AI API credentials through the operating-system credential store.
- Help Center, keyboard shortcuts, and an optional UPI support panel.

## Screenshots

### Application identity

<p align="center">
  <img src="assets/logo.webp" alt="MotionaryAI application logo" width="260">
</p>

### Application screenshots

Actual application screenshots have not yet been added to this repository. Screenshots of the main workspace, AI settings, timeline/preview, render queue, and Help Center can be added here after capturing them from the running application. No mock screenshots are used.

## Technology

- Python 3.10 / 3.11
- PySide6 and Qt WebEngine
- Playwright Chromium
- FFmpeg and FFprobe
- Optional Gemini / OpenRouter integrations

## Requirements

- Windows 10 or Windows 11, 64-bit.
- Python 3.10 or 3.11.
- FFmpeg and FFprobe available on `PATH` or configured in Settings.
- Internet access for initial dependency and Playwright browser installation.
- A supported provider account and API key only when using AI features.

## Installation (Windows)

Clone the repository:

```powershell
git clone https://github.com/deepakarya2011/MotionaryAI.git
cd MotionaryAI
powershell -ExecutionPolicy Bypass -File .\setup.ps1
.\run.ps1
```

Manual setup:

```powershell
py -3.10 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m playwright install chromium
.\.venv\Scripts\python.exe main.py
```

`run.ps1` opens the bundled demo when called without arguments. Use `python main.py` to open the normal workspace without forcing the demo.

## FFmpeg

Install a Windows FFmpeg build that includes FFmpeg and FFprobe. For example:

```powershell
winget install Gyan.FFmpeg
```

Alternatively, use the downloads at [ffmpeg.org](https://ffmpeg.org/download.html). Restart the terminal after updating `PATH`, then open MotionaryAI Settings and use Auto-detect if needed.

## Optional AI setup

Open **Rules → AI Settings**. Select a supported provider, enter its API key, choose a model, and save the configuration. Credentials are stored through Python `keyring` in Windows Credential Manager. Never put real keys in source files, issue reports, screenshots, or project files.

Rendering an existing project does not require an AI API. AI requests are made only when an AI feature is explicitly used.

## User data and configuration

For backward compatibility with existing installations, MotionaryAI continues to use the existing `%APPDATA%\MotionForge` settings/log directory and `MotionForgeStudio` Credential Manager service. The rebrand does not rename, reset, or migrate those locations. Projects and exports remain wherever the user saves them.

Do not publish personal project folders, logs, settings exports, API keys, or credential data.

## Project structure

```text
config/       application settings and constants
core/         project, rendering, AI, and media logic
ui/           PySide6 windows, dialogs, and panels
workers/      background rendering and AI tasks
utils/        logging, hardware, and FFmpeg helpers
assets/       application logo, videos, and UPI QR image
tests/        automated regression tests
tools/        release checks and developer utilities
```

## Development

Create the environment using the manual setup commands above. Run tests and validation with:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -t .
.\.venv\Scripts\python.exe tools\validate_release.py --skip-tests
```

Please read [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md), and [CODING_STANDARDS.md](CODING_STANDARDS.md) before proposing changes. Do not include credentials, private project media, generated exports, or personal logs in shared patches.

## Support and developer

If you find MotionaryAI useful, you can optionally support development using the UPI QR displayed in the application.

- GitHub: https://github.com/deepakarya2011
- LinkedIn: https://www.linkedin.com/in/deepak-arya-860881276/

**Created and maintained by Deepak Arya.**

## License

Copyright (c) 2026 Deepak Arya. All rights reserved, subject to the permissions in the [custom Personal Use & Private Modification License](LICENSE).

Personal use and private local modifications are permitted. Redistribution of the original or modified Software, public publication of modified versions, rebranding, and commercial distribution require prior written permission. This is source-available software, not OSI-approved open source.
