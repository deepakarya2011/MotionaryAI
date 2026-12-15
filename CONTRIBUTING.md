# Contributing to motionaryAI

Thanks for considering a contribution. Before starting a substantial change, open an issue to discuss scope and compatibility.

## Development setup

1. Use Windows 10/11 and Python 3.10 or 3.11.
2. Run `powershell -ExecutionPolicy Bypass -File .\setup.ps1`.
3. Make focused changes and add regression tests for changed behavior.
4. Run relevant unit tests and `tools\validate_release.py --skip-tests` before opening a pull request.

## Pull requests

- Describe the user-visible behavior and how it was verified.
- Keep project/runtime compatibility and saved user data intact.
- Do not include API keys, `.env` files, Credential Manager exports, private media, logs, caches, or rendered output.
- Do not claim live provider testing unless it was performed with a test account.

## License

A project-level license has not yet been selected. Contributions should not be represented as licensed for redistribution until the project owner adds a license and clarifies contribution terms.
