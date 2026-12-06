"""Command line tools.

    python -m app.cli check                      camera check: model, USB speed, real frame rates, depth pictures
    python -m app.cli insoles --save             find the pressure insoles, show their values live, keep them
    python -m app.cli voice                      fetch the coach's fixed sentences, so they work without internet
    python -m app.cli redo                       go through every stored recording again with the current analysis
    python -m app.cli record --seconds 6         record a clip into data/jumps/
    python -m app.cli pose <jump folder|video>   extract the skeleton, write preview + contact sheet
"""
from __future__ import annotations

import argparse
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np

from app.config import VIDEOS_DIR, load_settings
from app.ingest.clip_recorder import ClipRecorder, new_jump_folder, save_clip
from app.ingest.frame_source import VIDEO_SUFFIXES, EndOfStream, open_source


def cmd_check(args) -> int:
    import cv2

    settings = load_settings()
    if args.rotate is not None:
        settings.camera.rotate = args.rotate
    source = open_source("oak", settings)
    source.start()
    print(f"camera: {source.device_name}   USB: {source.usb_speed}")
    times: dict[str, list[float]] = {name: [] for name in source.streams}
    last = {}
    depth = []
    t_end = time.monotonic() + args.seconds
    try:
        while time.monotonic() < t_end:
            for frame in source.read():
                times[frame.stream].append(frame.t)
                last[frame.stream] = frame
            depth.extend(source.read_depth())
    finally:
        source.stop()
    ok = True
    VIDEOS_DIR.mkdir(parents=True, exist_ok=True)
    for name, ts in times.items():
        ts = np.asarray(ts[20:])
        if len(ts) < 10:
            print(f"{name}: no frames")
            ok = False
            continue
        dt = np.diff(ts)
        med = float(np.median(dt))
        dropped = int(round((ts[-1] - ts[0]) / med)) - (len(ts) - 1)
        image = last[name].image
        print(f"{name}: {image.shape[1]}x{image.shape[0]}  {1 / med:.1f} fps  "
              f"frame spacing {dt.min() * 1e3:.1f}-{dt.max() * 1e3:.1f} ms  dropped {dropped}")
        out = VIDEOS_DIR / f"_camera_check_{name}.jpg"
        cv2.imwrite(str(out), image)
        print(f"   test picture: {out}")
        ok = ok and dropped <= max(2, len(ts) // 100)
    # Depth pictures: how many arrive, how much of the picture has a distance, and what
    # distance the middle of the picture shows (stand there and compare with a tape measure).
    if not settings.camera.use_depth:
        print("depth: switched off (camera.use_depth in settings.yaml, or the switch in the dashboard)")
    elif not source.depth_on:
        print(f"depth: could NOT be started ({source.depth_error}); the camera runs without it")
    elif len(depth) < 5:
        print("depth: started, but no depth pictures arrived")
        ok = False
    else:
        span = depth[-1].t - depth[0].t
        mm = depth[-1].mm
        h, w = mm.shape
        centre = mm[h // 2 - h // 10:h // 2 + h // 10, w // 2 - w // 10:w // 2 + w // 10]
        known = centre[centre > 0]
        print(f"depth: {w}x{h}  {(len(depth) - 1) / span:.1f} per second  {100 * (mm > 0).mean():.0f} % of the picture has a distance")
        print("   middle of the picture: " + (f"{np.median(known) / 1000:.2f} m" if len(known) else "no distance")
              + f"   focal length {source.depth_info.get('focal_px', float('nan')):.0f} px")
        np.save(VIDEOS_DIR / "_camera_check_depth.npy", mm)
        cv2.imwrite(str(VIDEOS_DIR / "_camera_check_depth.jpg"),
                    cv2.applyColorMap(np.clip(mm / 8000.0 * 255, 0, 255).astype(np.uint8), cv2.COLORMAP_TURBO))
        print(f"   test picture (near = blue, far = red, up to 8 m): {VIDEOS_DIR / '_camera_check_depth.jpg'}")
    print("camera OK" if ok else "camera has problems (see above)")
    return 0 if ok else 1


def record_clip(source_spec: str, seconds: float, settings, warmup: float = 1.0) -> Path:
    """Capture `seconds` of video from a source and save it as a new jump folder."""
    from app.pipeline import write_meta

    source = open_source(source_spec, settings)
    recorder = ClipRecorder(buffer_seconds=max(seconds, 1.0) + 0.5, jpeg_quality=settings.recording.jpeg_quality)
    source.start()
    try:
        t_first = None
        t_now = None
        while True:
            try:
                frames = source.read()
            except EndOfStream:
                break
            for frame in frames:
                if t_first is None:
                    t_first = frame.t
                t_now = frame.t
                if not source.live or frame.t - t_first >= warmup:
                    recorder.push(frame)
            if source.live and t_first is not None and t_now - t_first >= warmup + seconds:
                break
    finally:
        source.stop()
    folder = new_jump_folder()
    summary = save_clip(recorder.snapshot(), folder)
    write_meta(folder, {
        "created": datetime.now().isoformat(timespec="seconds"),
        "source": source_spec,
        "trigger": "manual",
        "rotate": settings.camera.rotate,
        "athlete": settings.athlete.label,
        "streams": summary,
    })
    return folder


def cmd_record(args) -> int:
    settings = load_settings()
    if args.rotate is not None:
        settings.camera.rotate = args.rotate
    print(f"recording {args.seconds:.0f} s from {args.source} ...")
    folder = record_clip(args.source, args.seconds, settings)
    from app.pipeline import read_meta

    for name, s in read_meta(folder)["streams"].items():
        print(f"  {name}: {s['frames']} frames, {s['fps']} fps, {s['duration_s']} s, dropped {s['dropped']}")
    print(f"saved: {folder}")
    return 0


def cmd_pose(args) -> int:
    from app.pipeline import extract_folder_pose, write_meta

    settings = load_settings()
    target = Path(args.target)
    if target.is_file() and target.suffix.lower() in VIDEO_SUFFIXES:
        # A loose video (e.g. from a phone): import it as a new jump folder first.
        if args.rotate is not None:
            settings.camera.rotate = args.rotate
        folder = record_clip(str(target), 1e9, settings)
        meta = {"created": datetime.now().isoformat(timespec="seconds"), "source": target.name, "trigger": "import"}
        from app.pipeline import read_meta

        meta["streams"] = read_meta(folder).get("streams", {})
        write_meta(folder, meta)
        print(f"imported {target.name} -> {folder}")
    elif target.is_dir():
        folder = target
    else:
        print(f"not a jump folder or video file: {target}")
        return 1
    model = args.model or settings.analysis.clip_model
    last = [0.0]

    def progress(stage: str, fraction: float) -> None:
        if fraction - last[0] >= 0.1 or fraction >= 1.0:
            last[0] = fraction
            print(f"  {stage}: {fraction * 100:.0f} %")

    poses = extract_folder_pose(folder, model=model, progress=progress)
    from app.pipeline import read_meta

    for name, stats in read_meta(folder)["pose"].items():
        print(f"  {name}: person found in {stats['found']}/{stats['frames']} frames, "
              f"{stats['ms_per_frame']} ms per frame ({stats['model']} model)")
    print(f"results in: {folder}")
    return 0 if poses else 1


def cmd_voice(args) -> int:
    """Fetch every fixed sentence of the coach once, so it is played from disk afterwards."""
    import yaml

    from app.coaching import voice

    rules = yaml.safe_load((Path(__file__).parent / "coaching" / "rules.yaml").read_text(encoding="utf-8"))
    tips = [tip["say"] for tip in (rules.get("tips") or {}).values() if isinstance(tip, dict) and tip.get("say")]
    for text in list(voice.GUIDE.values()) + tips:
        path, source, problem = voice.synthesize(text)
        print(f"  {source:32s} {text[:60]}" + (f"   ({problem})" if problem else ""))
    return 0


def cmd_redo(args) -> int:
    """Every stored recording again, oldest first, with the current analysis and the athletes'
    current profiles (body height, tape-measured reach, latest calibration).

    The stored skeletons are kept. The close-up models (top of the head, fingertips) look
    at the stored videos again unless --fast is given. A calibration clip updates the
    athlete's profile, so the jumps after it are measured against it.
    """
    from app import athletes, pipeline
    from app.analysis.detail import measure_details
    from app.config import JUMPS_DIR

    settings = load_settings()
    folders = sorted(p for p in JUMPS_DIR.iterdir()
                     if (p / "meta.json").exists() and any(p.glob("pose_*.csv")) and p.name >= (args.since or ""))
    for folder in folders:
        meta = pipeline.read_meta(folder)
        athlete = meta.get("athlete") if isinstance(meta.get("athlete"), dict) else {}
        athlete_id = athlete.get("id")
        if athlete_id:
            fresh = athletes.snapshot(athlete_id, settings=settings)
            if fresh.get("id"):
                meta["athlete"] = fresh
                pipeline.write_meta(folder, meta)
        try:
            poses = pipeline.load_folder_pose(folder)
            result = pipeline.build_result(folder, poses, settings)
            main = "color" if "color" in poses else next(iter(poses))
            if not args.fast and (folder / f"video_{main}.mp4").exists():
                done = []
                for _ in range(2):                   # the top of the jump may move a little with the new numbers
                    spans = [s for s in pipeline.detail_spans(result) if s not in done]
                    if not spans:
                        break
                    measure_details(folder, main, poses[main], spans)
                    done += spans
                    result = pipeline.build_result(folder, poses, settings)
        except Exception as exc:
            print(f"{folder.name}  FAILED: {type(exc).__name__}: {exc}")
            continue
        calibration = (result.get("reach") or {}).get("calibration")
        if result.get("status") == "reach" and calibration and athlete_id:
            athletes.set_reach(athlete_id, calibration, folder.name)
        headline = result.get("headline") or {}
        print(f"{folder.name}  {(athlete.get('label') or '-'):10s} {result.get('status', ''):9s} "
              f"{headline.get('label', ''):22s} {headline.get('value', '')} {headline.get('unit', '') if headline.get('value') is not None else ''}")
    return 0


def cmd_insoles(args) -> int:
    """Find both insoles, connect, and print what they measure twice per second."""
    from app.ingest.insoles import FEET, InsoleReceiver, write_insoles_csv

    settings = load_settings().insoles
    receiver = InsoleReceiver(rate_hz=args.rate or settings.rate_hz, settle_us=settings.settle_us,
                              post_read_us=settings.post_read_us, buffer_seconds=max(30.0, args.seconds + 5),
                              chunk_rate_hz=args.rate or settings.chunk_rate_hz)
    receiver.start()
    if not receiver.available:
        print(f"Insoles cannot be used: {receiver.error}")
        return 1
    print("Looking for SMOLEsDevice-Left and SMOLEsDevice-Right. Move both insoles so they wake up.")
    print("Each line: foot, state, pressure pictures per second, then the 16 raw values (channels 0..15) and their sum.")
    print("Press a zone and its number must change. Big toe = channel 6. Stop with Ctrl+C.\n")
    t_start = time.perf_counter()
    t_end = t_start + args.seconds if args.seconds > 0 else float("inf")
    try:
        while time.perf_counter() < t_end:
            time.sleep(0.5)
            status = receiver.status()
            latest = receiver.latest()
            elapsed = time.perf_counter() - t_start
            for foot in FEET:
                st = status["feet"][foot]
                rate = f"{st['rate_hz']:5.1f}/s" if st["rate_hz"] else "   -   "
                values = latest.get(foot)
                shown = " ".join(f"{v:4d}" for v in values) + f"  sum {sum(values):6d}" if values else ""
                note = f"  ({st['error']})" if st["error"] and st["state"] != "connected" else ""
                print(f"{elapsed:6.1f}s {foot:5s} {st['state']:10s} {rate} {shown}{note}")
            if status["error"]:
                print(f"        {status['error']}")
    except KeyboardInterrupt:
        pass
    finally:
        if args.save:
            now = time.perf_counter()
            feet = receiver.window(now - 3600, now + 1)
            if feet:
                out = Path("data") / "sessions" / f"insoles_{datetime.now():%Y%m%d-%H%M%S}.csv"
                out.parent.mkdir(parents=True, exist_ok=True)
                summary = write_insoles_csv(out, feet, lambda foot, device_s: device_s + feet[foot]["offset"] - t_start)
                print(f"\nSaved to {out}: {summary}")
        receiver.stop()
    status = receiver.status()
    print("\nSummary: " + ", ".join(f"{foot} {st['frames']} pictures, {st['missing']} lost, {st['damaged']} damaged"
                                    for foot, st in status["feet"].items()))
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description="Jumping Coach tools")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("insoles", help="find the pressure insoles and show their values live")
    p.add_argument("--seconds", type=float, default=0.0, help="stop after this many seconds (0 = until Ctrl+C)")
    p.add_argument("--rate", type=int, help="pressure pictures per second (default from settings: 100, or 25 with older firmware)")
    p.add_argument("--save", action="store_true", help="write everything received to data/sessions/ at the end")
    p.set_defaults(func=cmd_insoles)

    p = sub.add_parser("check", help="camera check")
    p.add_argument("--seconds", type=float, default=6.0)
    p.add_argument("--rotate", type=int, choices=[0, 90, 180, 270])
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("voice", help="fetch the coach's fixed sentences for offline use")
    p.set_defaults(func=cmd_voice)

    p = sub.add_parser("redo", help="analyse every stored recording again")
    p.add_argument("--fast", action="store_true", help="numbers only: do not look at the videos again")
    p.add_argument("--since", help="only recordings from this id on, e.g. 20261205-2149")
    p.set_defaults(func=cmd_redo)

    p = sub.add_parser("record", help="record a clip")
    p.add_argument("--source", default="oak", help='"oak", "webcam", a video file or a jump folder')
    p.add_argument("--seconds", type=float, default=6.0)
    p.add_argument("--rotate", type=int, choices=[0, 90, 180, 270])
    p.set_defaults(func=cmd_record)

    p = sub.add_parser("pose", help="extract the skeleton from a jump folder or a video file")
    p.add_argument("target")
    p.add_argument("--model", choices=["lite", "full", "heavy"])
    p.add_argument("--rotate", type=int, choices=[0, 90, 180, 270])
    p.set_defaults(func=cmd_pose)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
