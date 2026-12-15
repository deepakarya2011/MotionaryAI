"""Real end-to-end check of Auto Motion Graphics (not a unit test).

Upload-style media → automatic analysis → transcription (stubbed text, real
timing) → scene planning → project write → reopen → real Chromium frames →
FFmpeg export with the original narration muxed in → FFprobe validation.

Run:  python tools/auto_motion_e2e.py --out output/e2e
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def make_media(ffmpeg: str, out: Path, duration: float, with_video: bool) -> Path:
    """A narration-like tone track (speech/silence pattern) and optional footage."""
    if with_video:
        target = out / "e2e_video.mp4"
        subprocess.run(
            [ffmpeg, "-y", "-v", "error",
             "-f", "lavfi", "-i", f"testsrc=size=1280x720:rate=30:duration={duration}",
             "-f", "lavfi", "-i", f"sine=frequency=240:duration={duration}",
             "-shortest", "-pix_fmt", "yuv420p", str(target)],
            capture_output=True, timeout=600, check=True)
        return target
    target = out / "e2e_voice.mp3"
    # Speech bursts separated by pauses, so speech/silence detection has work.
    filters = []
    parts = []
    cursor = 0.0
    index = 0
    while cursor < duration:
        length = min(2.0, duration - cursor)
        filters.append(f"sine=frequency={200 + index * 20}:duration={length}")
        parts.append(f"[{index}:a]")
        cursor += length + 0.8
        index += 1
    graph = "".join(f"{p}" for p in parts)
    graph += f"concat=n={len(parts)}:v=0:a=1[out]"
    command = [ffmpeg, "-y", "-v", "error"]
    for spec in filters:
        command += ["-f", "lavfi", "-i", spec]
    command += ["-filter_complex", graph, "-map", "[out]", "-ac", "1", str(target)]
    subprocess.run(command, capture_output=True, timeout=600, check=True)
    return target


def fake_generate(system_prompt: str, user_prompt: str) -> str:
    """Stand-in for the AI provider: grounded scenes, real JSON contract."""
    import re
    windows = []
    for match in re.finditer(r"WINDOW (\d+): start ([0-9.]+)s, duration ([0-9.]+)s", user_prompt):
        index, start, length = match.groups()
        windows.append((int(index), float(start), float(length)))
    scenes = []
    for index, start, length in windows:
        scenes.append({
            "name": f"Narration {index}",
            "start": start, "duration": length,
            "concept": "Explains this part of the narration with a UI card",
            "motion": "headline rise, card scale-in, accent sweep",
            "text": f"Step {index}",
            "transition": "fade",
            "background": {"type": "background", "kind": "gradient",
                           "from": "#0b1020", "to": "#1b2a4a"},
            "objects": [
                {"id": f"headline_{index}", "type": "text", "text": f"Step {index}",
                 "fontSize": 0.08, "weight": "800", "color": "#f5f7ff", "align": "left",
                 "x": 0.08, "y": 0.2, "w": 0.84, "h": 0.16, "layer": 3,
                 "animation": [
                     {"property": "opacity", "from": 0, "to": 1, "start": 0, "duration": 0.5,
                      "ease": "power2.out"},
                     {"property": "y", "from": 0.26, "to": 0.2, "start": 0, "duration": 0.6,
                      "ease": "power3.out"}]},
                {"id": f"card_{index}", "type": "shape", "shape": "roundRect",
                 "fill": "#16213e", "stroke": "#4f8cff", "strokeWidth": 3, "radius": 28,
                 "x": 0.08, "y": 0.44, "w": 0.54, "h": 0.3, "layer": 1,
                 "animation": [{"property": "scale", "from": 0.72, "to": 1, "start": 0.15,
                                "duration": 0.6, "ease": "back.out"}]},
                {"id": f"arrow_{index}", "type": "graphic", "graphic": "arrowRight",
                 "fill": "#ffd166", "x": 0.7, "y": 0.54, "w": 0.18, "h": 0.1, "layer": 2,
                 "animation": [{"property": "x", "from": 0.62, "to": 0.7, "start": 0.5,
                                "duration": 0.5}]},
            ],
        })
    return json.dumps({"summary": "E2E automatic motion graphics", "scenes": scenes})


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(ROOT / "output" / "e2e"))
    parser.add_argument("--duration", type=float, default=24.0)
    parser.add_argument("--video", action="store_true")
    parser.add_argument("--no-captions", action="store_true")
    parser.add_argument("--fps", type=int, default=30)
    args = parser.parse_args()

    from utils.ffmpeg_utils import detect_ffmpeg, media_summary, probe_media

    ff = detect_ffmpeg("", "")
    if not ff.available:
        print("FFmpeg is required.")
        return 2
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="mf_e2e_"))
    media = make_media(ff.ffmpeg, work, args.duration, args.video)
    print(f"[1] media: {media.name} ({args.duration:.1f}s, "
          f"{'video' if args.video else 'audio'})")

    # Speech/silence pattern for the caption fallback, real word timings here.
    duration = args.duration
    sentences = [
        (0.4, 4.0, "Today we are exploring a new AI tool."),
        (4.6, 8.4, "This tool removes backgrounds automatically."),
        (9.0, 13.0, "Aaj hum ek naya tool dekhenge."),
        (13.6, 17.4, "आज हम एक नया AI tool देखने वाले हैं।"),
        (18.0, min(duration - 0.4, 23.4), "That saves a lot of editing time."),
    ]
    words = []
    for start, end, text in sentences:
        pieces = text.split()
        step = (end - start) / max(1, len(pieces))
        for i, piece in enumerate(pieces):
            words.append({"text": piece, "start": round(start + i * step, 3),
                          "end": round(start + (i + 1) * step, 3)})

    def transcribe(audio_path, media_duration):
        return {"language": "hi-Latn", "language_name": "Hindi/English mixed",
                "transcript": " ".join(s[2] for s in sentences),
                "segments": [{"text": text, "start": start, "end": end}
                             for start, end, text in sentences],
                "words": words}

    from workers.auto_motion_worker import AutoMotionWorker

    captured, errors, stages = {}, [], []

    class Manager:
        def generate(self, provider, model, system_prompt, user_prompt, **kwargs):
            return fake_generate(system_prompt, user_prompt)

    worker = AutoMotionWorker(
        Manager(), "Gemini", "e2e", "", str(media), out, project_name="E2E Auto Motion",
        ffmpeg=ff, captions_enabled=not args.no_captions, transcribe_fn=transcribe,
        width=1280 if args.video else 1920, height=720 if args.video else 1080, fps=args.fps)
    worker.progress.connect(lambda stage, message, percent: stages.append((stage, message, percent)))
    worker.result.connect(lambda payload: captured.update(payload))
    worker.error.connect(lambda stage, message: errors.append((stage, message)))
    started = time.perf_counter()
    worker.run()
    elapsed = time.perf_counter() - started
    for stage, message, percent in stages:
        print(f"      {stage:<12} {percent:>3}%  {message}")
    if errors:
        print("[FAIL] generation:", errors)
        return 1
    folder = Path(captured["folder"])
    timing = captured["timing"]
    print(f"[2] project: {folder}")
    print(f"      duration {timing['duration']:.2f}s · {timing['scenes']} scenes · "
          f"covered {timing['covered']:.2f}s · complete={timing['complete']}")
    print(f"      captions {'ON' if captured['captions_enabled'] else 'OFF'} · "
          f"{len(captured['captions'])} lines · language "
          f"{captured['transcription'].get('language')}")
    print(f"      narration audio: {captured.get('narration_audio')}")
    for item in captured["scene_plan"]:
        print(f"      scene {item['scene_id']}: {item['start']:.2f}-{item['end']:.2f}s "
              f"· {item['objects']} objects · {item['visual_concept'][:48]}")

    from core.project_loader import import_project, validate_project

    project = import_project(folder)
    print(f"[3] reopened: {project.duration:.2f}s · editable={project.editable_scene_objects} "
          f"· narration={project.narration_audio_path is not None} "
          f"· issues={validate_project(project)}")

    # Real render of a representative range through the existing pipeline.
    from core.export_settings import ExportSettings
    from core.frame_renderer import FrameRenderer, RenderOptions
    from core.video_encoder import build_encoder_plan, run_encoder

    render_seconds = min(6.0, project.duration)
    start = max(0.0, project.duration / 2 - render_seconds / 2)
    options = RenderOptions(width=project.width, height=project.height, fps=args.fps,
                            duration=render_seconds, start_time=start)
    frames = work / "frames"
    frames.mkdir(parents=True, exist_ok=True)
    renderer = FrameRenderer(folder, project.entry)
    renderer.start(options)
    try:
        outcome = renderer.render_frames(options, frames)
    finally:
        renderer.stop()
    count = outcome.get("frames", 0) if isinstance(outcome, dict) else 0
    pngs = sorted(frames.glob("f_*.png"))
    print(f"[4] rendered {count} frames ({len(pngs)} PNG) from "
          f"{start:.2f}s · mode {outcome.get('mode') if isinstance(outcome, dict) else '?'}")

    settings = ExportSettings(width=project.width, height=project.height, fps=args.fps,
                              duration=render_seconds, format="MP4 H.264", quality="Medium",
                              output_dir=str(out), filename="e2e_auto_motion",
                              audio_source=str(project.narration_audio_path or ""))
    output = settings.output_path()
    if output.exists():
        output.unlink()
    plan = build_encoder_plan(settings, ff, frames, output, len(pngs),
                              project.width, project.height)
    run_encoder(plan, len(pngs), lambda pct: None)
    summary = media_summary(probe_media(ff.ffprobe, str(output)))
    print(f"[5] export: {output.name} · {summary['width']}x{summary['height']} · "
          f"{summary['duration']:.2f}s · audio={summary['has_audio']} "
          f"({summary['audio_codec']}) · {summary['size'] / 1024:.0f} KB")
    result = {
        "folder": str(folder), "timing": timing, "elapsed": round(elapsed, 1),
        "captions": len(captured["captions"]), "export": summary,
        "frames": len(pngs), "visual_mode": outcome.get("mode") if isinstance(outcome, dict) else "",
    }
    (out / "e2e_report.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    ok = (timing["complete"] and summary["has_audio"] and abs(summary["duration"] - render_seconds) < 0.5
          and len(pngs) > 0)
    print("[OK] end-to-end automatic generation, render and export verified" if ok
          else "[WARN] check the report above")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
