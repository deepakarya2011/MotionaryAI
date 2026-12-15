"""Local HyperFrames CLI bridge (discovery, check, transparent PNG render).

Strictly scoped to the Voiceover to Motion pipeline. Runs locally via Node.js
and Chrome without requiring any HyperFrames cloud account or API key.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, Optional

from utils.logger import get_logger

log = get_logger("hyperframes-bridge")


class HyperFramesError(RuntimeError):
    """Raised when the local HyperFrames engine reports a check or render failure."""


@dataclass
class HyperFramesStatus:
    available: bool
    version: str = ""
    cli_path: str = ""
    node_path: str = ""
    gsap_path: str = ""
    license_name: str = "Apache-2.0"
    reason: str = ""


def _candidate_cli_paths() -> list[Path]:
    """Locate cached or installed ``hyperframes/bin/hyperframes.mjs`` locally."""
    candidates: list[Path] = []
    env_cli = os.environ.get("MOTIONFORGE_HYPERFRAMES_CLI", "").strip()
    if env_cli:
        candidates.append(Path(env_cli))
    local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    npx_root = Path(local_app) / "npm-cache" / "_npx"
    if npx_root.is_dir():
        matches = list(npx_root.glob("*/node_modules/hyperframes/bin/hyperframes.mjs"))
        matches.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        candidates.extend(matches)
    appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    for base in (
        Path(appdata) / "npm" / "node_modules" / "hyperframes" / "bin" / "hyperframes.mjs",
        Path(os.environ.get("HOME") or Path.home()) / ".npm" / "_npx",
    ):
        if base.is_file():
            candidates.append(base)
        elif base.is_dir():
            candidates.extend(base.glob("*/node_modules/hyperframes/bin/hyperframes.mjs"))
    return candidates


def _find_gsap(cli_path: Optional[Path]) -> str:
    """Find bundled GSAP min script inside the HyperFrames package or MotionForge JS vendor."""
    if cli_path is not None:
        pkg_root = cli_path.parent.parent
        for pattern in (
            "dist/vendor/npm/gsap@*/dist/gsap.min.js",
            "dist/vendor/gsap.min.js",
        ):
            found = sorted(pkg_root.glob(pattern), reverse=True)
            if found:
                return str(found[0])
    fallback = Path(__file__).resolve().parents[1] / "js" / "vendor" / "gsap.min.js"
    return str(fallback) if fallback.is_file() else ""


def detect_hyperframes_status() -> HyperFramesStatus:
    """Detect whether Node.js and local HyperFrames CLI are usable offline."""
    node = shutil.which("node") or ""
    cli: Optional[Path] = None
    for cand in _candidate_cli_paths():
        if cand.is_file():
            cli = cand
            break
    if not node:
        return HyperFramesStatus(
            available=False,
            cli_path=str(cli or ""),
            gsap_path=_find_gsap(cli),
            reason="Node.js 22+ was not found on PATH.",
        )
    if cli is None:
        which_hf = shutil.which("hyperframes") or ""
        return HyperFramesStatus(
            available=bool(which_hf),
            cli_path=which_hf,
            node_path=node,
            gsap_path=_find_gsap(None),
            reason="" if which_hf else "HyperFrames CLI package not found in local npm/npx cache.",
        )
    version = ""
    pkg_json = cli.parent.parent / "package.json"
    if pkg_json.is_file():
        try:
            version = str(json.loads(pkg_json.read_text(encoding="utf-8")).get("version") or "")
        except Exception:  # noqa: BLE001
            version = ""
    return HyperFramesStatus(
        available=True,
        version=version,
        cli_path=str(cli),
        node_path=node,
        gsap_path=_find_gsap(cli),
    )


def _cli_cmd(status: HyperFramesStatus, *args: str) -> list[str]:
    cli = Path(status.cli_path)
    if cli.suffix.lower() in (".mjs", ".js") and status.node_path:
        return [status.node_path, str(cli), *args]
    return [status.cli_path, *args]


def _run_subprocess(cmd: list[str], cwd: Path, timeout: int,
                    cancel_event: Optional[threading.Event] = None) -> subprocess.CompletedProcess:
    import tempfile as _tmp

    kwargs: Dict = {"cwd": str(cwd)}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    env = dict(os.environ)
    env.setdefault("HYPERFRAMES_TELEMETRY_DISABLED", "1")
    kwargs["env"] = env
    with _tmp.TemporaryFile(mode="w+b") as out_f, _tmp.TemporaryFile(mode="w+b") as err_f:
        proc = subprocess.Popen(cmd, stdout=out_f, stderr=err_f, **kwargs)
        deadline = time.monotonic() + timeout
        while proc.poll() is None:
            if cancel_event is not None and cancel_event.is_set():
                proc.terminate()
                try:
                    proc.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    proc.kill()
                raise HyperFramesError("HyperFrames task was cancelled.")
            if time.monotonic() > deadline:
                proc.terminate()
                try:
                    proc.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    proc.kill()
                raise HyperFramesError(f"HyperFrames command timed out after {timeout}s.")
            time.sleep(0.1)
        out_f.seek(0)
        err_f.seek(0)
        stdout_text = out_f.read().decode("utf-8", errors="replace")
        stderr_text = err_f.read().decode("utf-8", errors="replace")
        return subprocess.CompletedProcess(cmd, proc.returncode, stdout_text, stderr_text)


def _extract_json_blob(text: str) -> Dict:
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        try:
            data = json.loads(text[start:end + 1])
            if isinstance(data, dict):
                return data
        except json.JSONDecodeError:
            pass
    return {}


def run_hyperframes_check(project_dir: Path, composition: str = "", samples: int = 5,
                          timeout: int = 90, cancel_event: Optional[threading.Event] = None) -> Dict:
    """Validate a HyperFrames project via ``hyperframes check --json``."""
    import tempfile as _tmp

    status = detect_hyperframes_status()
    if not status.available:
        return {
            "ok": False, "skipped": True,
            "reason": status.reason or "HyperFrames CLI unavailable",
            "lint_errors": [], "runtime_errors": [], "layout_errors": [],
        }
    stage_tmp = Path(_tmp.mkdtemp(prefix="mf_hf_chk_"))
    try:
        _prepare_overlay_stage(Path(project_dir), stage_tmp, omit_preview_shim=True)
        args = ["check", str(stage_tmp)]
        if composition:
            args.extend(["--range", "0,999999"])
        args.extend(["--json", "--no-contrast", "--no-craft", "--samples", str(max(2, samples))])
        res = _run_subprocess(_cli_cmd(status, *args), cwd=stage_tmp, timeout=timeout,
                              cancel_event=cancel_event)
    finally:
        shutil.rmtree(stage_tmp, ignore_errors=True)
    report = _extract_json_blob(res.stdout or "")
    if not report:
        return {
            "ok": res.returncode == 0,
            "skipped": False,
            "lint_errors": [] if res.returncode == 0 else [((res.stderr or res.stdout) or "check failed")[:400]],
            "runtime_errors": [],
            "layout_errors": [],
        }
    lint_findings = [
        f.get("message") or f.get("code") or str(f)
        for f in ((report.get("lint") or {}).get("findings") or [])
        if str(f.get("severity") or "").lower() == "error"
    ]
    runtime_findings = [
        f.get("message") or f.get("code") or str(f)
        for f in ((report.get("runtime") or {}).get("findings") or [])
        if str(f.get("severity") or "").lower() == "error"
    ]
    layout_findings = [
        f.get("message") or f.get("code") or str(f)
        for f in ((report.get("layout") or {}).get("findings") or [])
        if str(f.get("severity") or "").lower() == "error"
    ]
    return {
        "ok": bool(report.get("ok")) and not lint_findings and not runtime_findings,
        "skipped": False,
        "lint_errors": lint_findings,
        "runtime_errors": runtime_findings,
        "layout_errors": layout_findings,
        "raw": report,
    }


def _prepare_overlay_stage(project_dir: Path, stage_dir: Path,
                           omit_preview_shim: bool = False) -> None:
    """Create a lightweight transparent overlay stage omitting Layer 1 <video>."""
    import re as _re

    for sub in ("compositions", "lib"):
        src = project_dir / sub
        if src.is_dir():
            shutil.copytree(src, stage_dir / sub, dirs_exist_ok=True)
    for asset_sub in ("assets/images", "assets/logos", "assets/fonts"):
        src = project_dir / asset_sub
        if src.is_dir():
            shutil.copytree(src, stage_dir / asset_sub, dirs_exist_ok=True)
    names = ("hyperframes.json",) if omit_preview_shim else ("hf_preview_runtime.js", "hyperframes.json")
    for fname in names:
        src = project_dir / fname
        if src.is_file():
            shutil.copy2(src, stage_dir / fname)
    idx_text = (project_dir / "index.html").read_text(encoding="utf-8")
    idx_text = _re.sub(
        r'<video\b[^>]*id="mf-source-video"[^>]*>\s*(?:</video>)?\s*',
        "",
        idx_text,
    )
    if omit_preview_shim:
        idx_text = _re.sub(
            r'<script\b[^>]*src="hf_preview_runtime\.js"[^>]*>\s*</script>\s*',
            "",
            idx_text,
        )
    idx_text = _re.sub(
        r"(background:\s*)([^;]+)(;)",
        lambda m: m.group(1) + "transparent !important" + m.group(3),
        idx_text,
        count=2,
    )
    (stage_dir / "index.html").write_text(idx_text, encoding="utf-8", newline="\n")


def render_hyperframes_frames(
    project_dir: Path,
    frames_dir: Path,
    fps: int = 30,
    quality: str = "looks",
    composition: str = "",
    overlay_only: bool = False,
    on_progress: Optional[Callable[[int, int], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    timeout: int = 1200,
) -> Path:
    """Render HyperFrames composition to a 0-based RGBA PNG sequence (``f_%06d.png``)."""
    import tempfile as _tmp

    status = detect_hyperframes_status()
    if not status.available:
        raise HyperFramesError(status.reason or "HyperFrames CLI is unavailable.")
    frames_dir = Path(frames_dir)
    frames_dir.mkdir(parents=True, exist_ok=True)
    hf_quality = {"Draft": "draft", "Balanced": "looks", "High Quality": "delivery"}.get(quality, quality)
    if hf_quality not in ("draft", "looks", "delivery", "standard", "high"):
        hf_quality = "looks"

    stage_tmp: Optional[Path] = None
    target_dir = Path(project_dir)
    if overlay_only:
        stage_tmp = Path(_tmp.mkdtemp(prefix="mf_hf_overlay_"))
        _prepare_overlay_stage(target_dir, stage_tmp, omit_preview_shim=True)
        target_dir = stage_tmp
    try:
        args = [
            "render", str(target_dir),
            "--format", "png-sequence",
            "--quality", hf_quality,
            "--fps", str(max(1, int(fps))),
            "--output", str(frames_dir),
            "--quiet",
        ]
        if composition and not overlay_only:
            args.extend(["--composition", composition])
        res = _run_subprocess(_cli_cmd(status, *args), cwd=target_dir, timeout=timeout,
                              cancel_event=cancel_event)
        if res.returncode != 0:
            msg = (res.stderr or res.stdout or "").strip()
            raise HyperFramesError(f"HyperFrames render failed (exit {res.returncode}): {msg[:500]}")
        raw_pngs = sorted(frames_dir.glob("frame_*.png"))
        if not raw_pngs:
            raw_pngs = sorted(frames_dir.glob("*.png"))
        if not raw_pngs:
            raise HyperFramesError("HyperFrames render produced no PNG frames.")
        total = len(raw_pngs)
        for idx, src in enumerate(raw_pngs):
            dst = frames_dir / f"f_{idx:06d}.png"
            if src != dst:
                if dst.exists():
                    dst.unlink()
                src.replace(dst)
            if on_progress is not None and (idx == total - 1 or idx % 5 == 0):
                on_progress(idx + 1, total)
        return frames_dir
    finally:
        if stage_tmp is not None:
            shutil.rmtree(stage_tmp, ignore_errors=True)
