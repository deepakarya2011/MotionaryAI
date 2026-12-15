"""Render one job synchronously (no GUI). Used by the test-suite and CI.

Examples:
    python tools/render_cli.py demo_project --fps 30 --duration 12 --out out/
    python tools/render_cli.py demo_project --fps 60 --format "MP4 H.264" --quality High
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.export_settings import ExportSettings  # noqa: E402
from core.frame_renderer import FrameRenderer, RenderCancelled, RenderOptions, cleanup_dir, make_temp_dir  # noqa: E402
from core.local_server import LocalServer  # noqa: E402
from core.project_loader import import_project  # noqa: E402
from core.video_encoder import build_encoder_plan, run_encoder  # noqa: E402
from utils.ffmpeg_utils import detect_ffmpeg, media_summary, probe_media  # noqa: E402
from utils.logger import setup_logging  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="MotionForge headless render")
    parser.add_argument("project", help="Project folder")
    parser.add_argument("--fps", type=int, default=None)
    parser.add_argument("--width", type=int, default=None)
    parser.add_argument("--height", type=int, default=None)
    parser.add_argument("--duration", type=float, default=None, help="End time in seconds")
    parser.add_argument("--start", type=float, default=0.0)
    parser.add_argument("--format", default="MP4 H.264")
    parser.add_argument("--quality", default="High")
    parser.add_argument("--codec", default="")
    parser.add_argument("--nvenc", action="store_true")
    parser.add_argument("--out", default=str(ROOT / "output"))
    parser.add_argument("--name", default="")
    parser.add_argument("--keep-frames", action="store_true")
    parser.add_argument("--sequential-preview", action="store_true",
                        help="Use the real-time browser preview clock instead of seeking (debug)")
    args = parser.parse_args(argv)

    setup_logging()
    ff = detect_ffmpeg()
    if not ff.available:
        print("FFmpeg/FFprobe not found")
        return 2

    project = import_project(args.project)
    settings = ExportSettings(
        width=args.width or project.width,
        height=args.height or project.height,
        fps=args.fps or project.fps,
        duration=args.duration or project.duration,
        start_time=args.start,
        format=args.format,
        quality=args.quality,
        codec=args.codec,
        use_nvenc=args.nvenc,
        output_dir=args.out,
        filename=args.name or project.name.replace(" ", "_"),
    )
    settings.output_path().parent.mkdir(parents=True, exist_ok=True)
    print(f"Project: {project.name} | {settings.summary()}")
    print(f"Output : {settings.output_path()}")

    frames_dir = make_temp_dir("cli_")
    server = LocalServer(project.root)
    server.start()
    renderer = FrameRenderer(project.root, project.entry)
    t0 = time.time()
    try:
        renderer.start(RenderOptions(
            width=settings.width, height=settings.height, fps=settings.fps,
            duration=settings.duration, start_time=settings.start_time, end_time=settings.duration,
        ))
        total = settings.range_duration * settings.fps
        state = {"last": 0.0}

        def on_frame(i, n, t):
            now = time.time()
            if now - state["last"] > 1.0 or i == n - 1:
                state["last"] = now
                print(f"  frame {i + 1}/{n}  t={t:.3f}s  elapsed={now - t0:.1f}s", flush=True)

        info = renderer.render_frames(RenderOptions(
            width=settings.width, height=settings.height, fps=settings.fps,
            duration=settings.duration, start_time=settings.start_time, end_time=settings.duration,
        ), frames_dir, on_frame=on_frame, on_control=lambda c: print(f"  control: {c}"))
        captured = time.time() - t0
        print(f"Captured {info['frames']} frames in {captured:.1f}s ({info['frames'] / captured:.1f} fps)")
    finally:
        renderer.stop()
        server.stop()

    plan = build_encoder_plan(settings, ff, frames_dir, settings.output_path(), int(total), settings.width, settings.height)
    print("Encoding:", " ".join(plan.commands[0])[:300], "...")
    t1 = time.time()
    run_encoder(plan, int(total), lambda p: None)
    print(f"Encoded in {time.time() - t1:.1f}s")
    if not args.keep_frames:
        cleanup_dir(frames_dir)
    else:
        print(f"Frames kept in {frames_dir}")

    if settings.format != "PNG Sequence":
        summary = media_summary(probe_media(ff.ffprobe, str(settings.output_path())))
        print(
            f"DONE {summary['width']}x{summary['height']} {summary['video_codec']} "
            f"{summary['duration']:.3f}s @ {summary['fps']}fps  frames={summary['nb_frames']}"
        )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except RenderCancelled:
        print("cancelled")
        sys.exit(3)
