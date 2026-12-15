# motionaryAI

motionaryAI is a Windows desktop studio for importing, previewing, editing, and rendering HTML/CSS/JavaScript motion graphics. It embeds Chromium for live preview and uses Playwright plus FFmpeg for frame-accurate video export. AI generation is optional; normal import, preview, and rendering workflows can be used without an AI API.

## Features

- Import existing HTML/CSS/JS projects without modifying their source files.
- Preview, inspect, scrub, and render deterministic frames.
- Export MP4, MOV, WebM, or PNG sequences through FFmpeg.
- Edit structured scene objects and generate motion graphics with optional AI providers.
- Store AI API credentials in the operating system credential store.
- Open Help ? Support for the bundled UPI QR code and developer social links.

## Screenshots

No application screenshots are currently included. Add reviewed screenshots here before publishing a release.

## Technology

Python 3.10/3.11, PySide6 / Qt WebEngine, Playwright Chromium, FFmpeg/FFprobe, and optional Gemini/OpenRouter APIs.

## Requirements

- Windows 10 or 11, 64-bit.
- Python 3.10 or 3.11.
- FFmpeg and FFprobe on `PATH` or configured in Settings.
- Internet access during initial dependency and Playwright browser installation. AI use requires a supported provider account and network access.

## Install and run (Windows)

```powershell
git clone https://github.com/YOUR-USERNAME/YOUR-REPOSITORY.git
cd YOUR-REPOSITORY
powershell -ExecutionPolicy Bypass -File .\setup.ps1
.\run.ps1
```

Manual virtual environment setup:

```powershell
py -3.10 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m playwright install chromium
.\.venv\Scripts\python.exe main.py
```

`run.ps1` opens the bundled demo when called without arguments. Use `python main.py` to open the normal workspace without forcing the demo.

### FFmpeg

Install a Windows FFmpeg build that includes FFmpeg and FFprobe, for example with `winget install Gyan.FFmpeg`, or use the download links at [ffmpeg.org](https://ffmpeg.org/download.html). Restart the terminal after updating `PATH`; then open motionaryAI Settings and use Auto-detect if needed.

## Optional AI setup

Open **Rules → AI Settings**. Select a supported provider, enter its API key, select a model, and save. Credentials are stored through Python `keyring` in Windows Credential Manager. Do not paste real keys into source files, issue reports, screenshots, or project files. AI requests are made only when an AI feature is explicitly used. Saved provider/model configurations are kept in the user's application settings; API key material remains in secure credential storage.

## User data and configuration

For backward compatibility with existing installations, motionaryAI continues to use the existing `%APPDATA%\MotionForge` settings/log directory and `MotionForgeStudio` Credential Manager service. The rebrand does not rename, reset, or migrate those locations. Projects and exports remain wherever the user saves them. Do not publish personal project folders, logs, or settings exports.

## Project structure

```text
config/       application settings and constants
core/         project, rendering, AI, and media logic
ui/           PySide6 windows, dialogs, and panels
workers/      background rendering and AI tasks
utils/        logging, hardware, and FFmpeg helpers
assets/       application logo and UPI QR image
tests/        automated regression tests
tools/        release checks and developer utilities
```

## Development

Create the environment using the manual setup commands above. Run focused tests with:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_ai -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -t .
.\.venv\Scripts\python.exe tools\validate_release.py --skip-tests
```

Please open an issue before a substantial change. Keep changes focused, add regression coverage for behavior changes, and never include credentials, private project media, generated exports, or personal logs in a pull request.

## Security reports

Please do not report vulnerabilities publicly with credentials or exploit details. See [SECURITY.md](SECURITY.md) for private reporting guidance.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for the proposed contribution workflow.

## License

No project-level `LICENSE` file is present in this checkout. A license must be selected by the project owner before users can treat motionaryAI as an officially open-source project. Third-party notices in `THIRD_PARTY_NOTICES.md` cover listed dependencies and integrations, not the project as a whole.
