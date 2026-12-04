"""Turning a recorded clip into results.

A jump folder holds, per camera stream, `video_<stream>.mp4` + `frames_<stream>.csv`.
Processing adds:
  pose_<stream>.csv       skeleton of every frame
  overlay_<stream>.mp4    the clip with the skeleton drawn in
  key_<moment>.jpg        key moments with joint angles written on
  series.json             curves for the charts
  result.json             metrics, quality flags and the tip

Everything after the skeleton step works from the pose files alone, so it can be re-run
and tested without video, camera or pose model.
"""
from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Callable

import cv2
import numpy as np

from app.analysis.overlay import contact_sheet, draw_skeleton, put_label, to_bgr
from app.analysis.pose import IDX, PoseSeries
from app.analysis.video_events import G, measure_flight
from app.analysis.video_metrics import VideoAnalysis, analyse_pose
from app.coaching.rules import choose_tip
from app.ingest.clip_recorder import write_mp4
from app.ingest.frame_source import jump_folder_files, read_frame_times

Progress = Callable[[str, float], None]
STREAM_LABEL = {"color": "colour camera", "mono": "high-speed camera", "video": "video"}
CONFIDENCE_RANK = {"high": 2, "medium": 1, "low": 0}


# ---- small helpers -------------------------------------------------------------------------

def read_meta(folder: Path) -> dict:
    path = folder / "meta.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def write_meta(folder: Path, meta: dict) -> None:
    (folder / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")


def _clean(value):
    """Make a value JSON-safe: NaN/inf become null, numpy types become Python types."""
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    if isinstance(value, (np.floating, float)):
        value = float(value)
        return value if math.isfinite(value) else None
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, np.bool_):
        return bool(value)
    return value


def _num(value, digits: int = 0):
    """Rounded number for display, or None when it was not measured."""
    if value is None or not math.isfinite(float(value)):
        return None
    value = round(float(value), digits)
    return int(value) if digits == 0 else value


def iter_video(path: Path, stream: str):
    """(time, image) for every frame of a recorded stream."""
    times = read_frame_times(path.with_name(f"frames_{stream}.csv"))
    cap = cv2.VideoCapture(str(path))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    i = 0
    try:
        while True:
            ok, image = cap.read()
            if not ok:
                break
            t = times[i] if times and i < len(times) else i / fps
            if stream == "mono" and image.ndim == 3:
                image = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
            yield t, image
            i += 1
    finally:
        cap.release()


# ---- skeleton extraction and previews ------------------------------------------------------

def render_overlay(video: Path, stream: str, pose: PoseSeries, out: Path, fps: float) -> None:
    """Preview clip with the skeleton burned in."""
    jpegs = []
    for i, (_, image) in enumerate(iter_video(video, stream)):
        image = to_bgr(image).copy()
        if i < len(pose) and pose.valid[i]:
            draw_skeleton(image, pose.xy[i], pose.vis[i])
        ok, jpeg = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 90])
        if ok:
            jpegs.append(jpeg.tobytes())
    if jpegs:
        write_mp4(jpegs, out, fps)


def render_contact_sheet(video: Path, stream: str, pose: PoseSeries, out: Path, count: int = 8) -> None:
    """Evenly spaced frames with skeleton, as one image."""
    n = len(pose)
    if n == 0:
        return
    wanted = set(np.linspace(0, n - 1, min(count, n)).round().astype(int).tolist())
    images, labels = [], []
    for i, (t, image) in enumerate(iter_video(video, stream)):
        if i in wanted:
            image = to_bgr(image).copy()
            if pose.valid[i]:
                draw_skeleton(image, pose.xy[i], pose.vis[i])
            images.append(image)
            labels.append(f"{t - pose.t[0]:.2f} s")
    sheet = contact_sheet(images, labels, tile_height=420, columns=min(len(images), 4))
    cv2.imwrite(str(out), sheet, [cv2.IMWRITE_JPEG_QUALITY, 88])


def extract_stream_pose(folder: Path, stream: str, model: str = "full",
                        on_frame: Callable[[int, int], None] | None = None,
                        window: tuple[float, float] | None = None) -> PoseSeries:
    """Run the skeleton model over one stream of a jump folder and store pose_<stream>.csv.

    With `window` only the frames in that time span are analysed and stored (role "flight":
    the high-speed stream around the flight). Without it the whole clip (role "full").
    """
    from app.analysis.pose import extract_pose

    video = folder / f"video_{stream}.mp4"
    times = read_frame_times(folder / f"frames_{stream}.csv") or []
    inside = (lambda t: window[0] <= t <= window[1]) if window else (lambda t: True)
    total = sum(1 for t in times if inside(t))
    frames = ((t, image) for t, image in iter_video(video, stream) if inside(t))
    t0 = time.perf_counter()
    pose = extract_pose(frames, stream, model, progress=(lambda i: on_frame(i, total)) if on_frame and total else None)
    elapsed = time.perf_counter() - t0
    pose.save(folder / f"pose_{stream}.csv")
    meta = read_meta(folder)
    meta.setdefault("pose", {})[stream] = {
        "role": "flight" if window else "full",
        "model": model,
        "frames": len(pose),
        "found": int(pose.valid.sum()),
        "ms_per_frame": round(1000 * elapsed / max(1, len(pose)), 1),
    }
    write_meta(folder, meta)
    return pose


def stream_order(folder: Path) -> list[str]:
    """Streams of a jump folder, the one shown in the dashboard first."""
    names = list(jump_folder_files(folder))
    return sorted(names, key=lambda n: (n != "color", n))


def extract_folder_pose(folder: Path, model: str = "full", streams: list[str] | None = None,
                        progress: Progress | None = None, previews: bool = True) -> dict[str, PoseSeries]:
    """Run the skeleton model over every stream of a jump folder."""
    names = [n for n in stream_order(folder) if not streams or n in streams]
    result = {}
    for k, stream in enumerate(names):
        def on_frame(i, total, _k=k):
            if progress:
                progress("finding the skeleton", (_k + i / total) / len(names))

        result[stream] = extract_stream_pose(folder, stream, model, on_frame)
        if previews:
            render_overlay(folder / f"video_{stream}.mp4", stream, result[stream],
                           folder / f"overlay_{stream}.mp4", result[stream].fps or 30.0)
    return result


def load_folder_pose(folder: Path) -> dict[str, PoseSeries]:
    """Stored skeletons of a jump folder (no model needed)."""
    return {p.stem.removeprefix("pose_"): PoseSeries.load(p) for p in sorted(folder.glob("pose_*.csv"))}


# ---- key frames ----------------------------------------------------------------------------

def _crop_box(pose: PoseSeries, t0: float, t1: float, margin: float = 0.14) -> tuple[int, int, int, int] | None:
    """Box around the athlete over the whole movement, the same for every key frame."""
    sel = np.flatnonzero((pose.t >= t0) & (pose.t <= t1) & pose.valid)
    if len(sel) == 0:
        return None
    pts = pose.xy[sel].reshape(-1, 2)
    pts = pts[np.isfinite(pts).all(axis=1)]
    if len(pts) == 0:
        return None
    x0, y0 = np.percentile(pts, 1, axis=0)
    x1, y1 = np.percentile(pts, 99, axis=0)
    mx, my = margin * (x1 - x0) + 30, margin * (y1 - y0) + 20
    x0, x1 = max(0, int(x0 - mx)), min(pose.width, int(x1 + mx))
    y0, y1 = max(0, int(y0 - my)), min(pose.height, int(y1 + my))
    if x1 - x0 < 40 or y1 - y0 < 40:
        return None
    return x0, y0, x1, y1


def render_keyframes(folder: Path, display: PoseSeries, va: VideoAnalysis, moments: list[dict]) -> list[dict]:
    """Write key_<name>.jpg for each moment: frame, skeleton and joint angles."""
    video = folder / f"video_{display.stream}.mp4"
    if not video.exists() or not moments:
        return []
    ev = va.events
    box = _crop_box(display, (ev.t_start if math.isfinite(ev.t_start) else ev.t_takeoff - 1.0) - 0.2,
                    ev.t_landing + 0.2)
    wanted = {}
    for moment in moments:
        wanted[int(np.argmin(np.abs(display.t - moment["time"])))] = moment
    out = []
    side = va.side
    for i, (_, image) in enumerate(iter_video(video, display.stream)):
        moment = wanted.get(i)
        if moment is None:
            continue
        image = to_bgr(image).copy()
        if display.valid[i]:
            draw_skeleton(image, display.xy[i], display.vis[i])
            for joint, text in moment.get("joint_labels", {}).items():
                x, y = display.xy[i, IDX[f"{side}_{joint}"]]
                if np.isfinite(x) and np.isfinite(y):
                    # Write the value behind the athlete so it does not cover the arms.
                    dx = -va.facing * 0.05 * image.shape[1]
                    put_label(image, text, (int(x + dx - (40 if dx < 0 else 0)), int(y)))
        if box:
            image = image[box[1]:box[3], box[0]:box[2]]
        name = f"key_{moment['key']}.jpg"
        cv2.imwrite(str(folder / name), image, [cv2.IMWRITE_JPEG_QUALITY, 90])
        out.append({"key": moment["key"], "name": moment["name"], "file": name,
                    "t": moment["t_rel"], "lines": moment["lines"]})
    order = {m["key"]: n for n, m in enumerate(moments)}
    return sorted(out, key=lambda k: order[k["key"]])


# ---- result --------------------------------------------------------------------------------

def _video_offsets(folder: Path, poses: dict[str, PoseSeries], t_ref: float) -> dict[str, float]:
    """Start time of each stream's video relative to the reference time (takeoff)."""
    offsets = {}
    for name, pose in poses.items():
        times = read_frame_times(folder / f"frames_{name}.csv")
        first = times[0] if times else (float(pose.t[0]) if len(pose) else None)
        if first is not None:
            offsets[name] = first - t_ref
    for name in jump_folder_files(folder):
        if name not in offsets:
            times = read_frame_times(folder / f"frames_{name}.csv")
            if times:
                offsets[name] = times[0] - t_ref
    return offsets


def _pick_analysis(analyses: dict[str, VideoAnalysis], preferred: str) -> str:
    """Stream to trust: a clean result first, then the higher frame rate."""
    if preferred != "auto" and preferred in analyses and analyses[preferred].status == "ok":
        return preferred

    def score(name: str):
        va = analyses[name]
        return (va.status == "ok", CONFIDENCE_RANK[va.confidence] if va.status == "ok" else 0,
                va.status != "no_person", va.fps)

    return max(analyses, key=score)


def _deg(value) -> str:
    n = _num(value)
    return "–" if n is None else f"{n}°"


def build_result(folder: Path, poses: dict[str, PoseSeries], settings, keyframes: bool = True,
                 refining: bool = False) -> dict:
    """Metrics, quality flags, tip, chart curves and key frames from the stored skeletons."""
    meta = read_meta(folder)
    athlete = meta.get("athlete") or {}
    body_height = athlete.get("body_height_m") or settings.athlete.body_height_m
    if not poses:
        result = {"status": "no_person", "message": "No video was found for this jump."}
        (folder / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        return result

    roles = {name: (meta.get("pose") or {}).get(name, {}).get("role", "full") for name in poses}
    full = {name: pose for name, pose in poses.items() if roles[name] == "full"} or poses
    analyses = {name: analyse_pose(pose, body_height) for name, pose in full.items()}
    chosen = _pick_analysis(analyses, settings.analysis.analysis_stream)
    va = analyses[chosen]
    pose = poses[chosen]
    display = "color" if "color" in full else chosen
    ok = va.status == "ok"
    ev = va.events
    t_ref = ev.t_takeoff if ok else float(pose.t[0]) if len(pose) else 0.0
    result: dict = {
        "status": va.status,
        "message": va.message,
        "refining": refining,   # True while another camera stream is still being analysed
        "streams": {
            "analysis": chosen,
            "display": display,
            "offsets": _video_offsets(folder, poses, t_ref),
            "fps": {name: round(p.fps, 1) for name, p in poses.items()},
        },
    }
    if not ok:
        (folder / "result.json").write_text(json.dumps(_clean(result), indent=2), encoding="utf-8")
        return result

    v = dict(va.values)
    v["quality_low"] = 1.0 if va.confidence == "low" else 0.0
    flags = list(va.flags)

    # Second opinion from the other camera stream, when it also saw the jump.
    cross = None
    for name, other in analyses.items():
        if name != chosen and other.status == "ok":
            cross = {"stream": name, "label": STREAM_LABEL.get(name, name),
                     "jump_height_cm": _num(other.values["jump_height_cm"], 1),
                     "flight_time_ms": _num(1000 * other.values["flight_time_s"])}
            if abs(other.values["jump_height_cm"] - v["jump_height_cm"]) > max(3.0, 0.15 * v["jump_height_cm"]):
                flags.append({"key": "cameras_disagree", "level": "warning",
                              "text": f"The two cameras disagree on the jump height "
                                      f"({v['jump_height_cm']:.1f} cm vs {other.values['jump_height_cm']:.1f} cm)."})
            break

    # Flight time from the high-speed stream, which was only analysed around the flight.
    measured_with, measured_fps = chosen, pose.fps
    for name, role in roles.items():
        if role != "flight" or name == chosen:
            continue
        flight = measure_flight(poses[name], va.side)
        if not flight.found:
            flags.append({"key": "high_speed", "level": "info",
                          "text": "The high-speed camera could not confirm the flight time ("
                                  + flight.reason + ")."})
            break
        fast_height = 100.0 * G * flight.flight_time ** 2 / 8.0
        slow_height = v["jump_height_cm"]
        if abs(fast_height - slow_height) > max(3.0, 0.15 * slow_height):
            flags.append({"key": "cameras_disagree", "level": "warning",
                          "text": f"The two cameras disagree on the jump height "
                                  f"({slow_height:.1f} cm vs {fast_height:.1f} cm)."})
        if flight.fit_used or not ev.fit_used:
            # The high-speed measurement becomes the headline; the colour one the cross-check.
            cross = {"stream": chosen, "label": STREAM_LABEL.get(chosen, chosen),
                     "jump_height_cm": _num(slow_height, 1), "flight_time_ms": _num(1000 * v["flight_time_s"])}
            v["flight_time_s"] = flight.flight_time
            v["jump_height_cm"] = fast_height
            if "time_to_takeoff_s" in v:
                v["rsi_mod"] = (fast_height / 100.0) / v["time_to_takeoff_s"]
            measured_with, measured_fps = name, poses[name].fps
            flags = [f for f in flags if f["key"] != "fps" and not (f["key"] == "fit" and flight.fit_used)]
        else:
            cross = {"stream": name, "label": STREAM_LABEL.get(name, name),
                     "jump_height_cm": _num(fast_height, 1), "flight_time_ms": _num(1000 * flight.flight_time)}
        break

    warnings = sum(1 for f in flags if f["level"] == "warning")
    confidence = "low" if warnings >= 2 else "medium" if warnings == 1 else "high"
    v["quality_low"] = 1.0 if confidence == "low" else 0.0

    T = v["flight_time_s"]
    result["headline"] = {
        "label": "Jump height", "value": _num(v["jump_height_cm"], 1), "unit": "cm",
        "note": f"Flight time {1000 * T:.0f} ms, measured with the {STREAM_LABEL.get(measured_with, measured_with)} "
                f"at {measured_fps:.0f} pictures per second",
    }
    result["streams"]["flight"] = measured_with
    result["cross_check"] = cross
    result["quality"] = {"confidence": confidence, "flags": flags}
    result["events"] = {k: (getattr(ev, f"t_{k}") - t_ref if math.isfinite(getattr(ev, f"t_{k}")) else None)
                        for k in ("start", "lowest", "takeoff", "peak", "landing")}
    result["values"] = v
    result["analysis"] = {"t_takeoff_abs": ev.t_takeoff, "t_landing_abs": ev.t_landing, "side": va.side, "facing": "right" if va.facing > 0 else "left",
                          "px_per_m": va.px_per_m, "scale_source": va.scale_source,
                          "fit_r2": ev.fit_r2, "fit_used": ev.fit_used,
                          "flight_time_cross_s": ev.flight_time_cross}

    # Tiles
    tiles = [
        {"label": "Flight time", "value": _num(1000 * T), "unit": "ms"},
        {"label": "Time to takeoff", "value": _num(v.get("time_to_takeoff_s"), 2), "unit": "s",
         "note": "first dip to leaving the ground"},
        {"label": "RSImod", "value": _num(v.get("rsi_mod"), 2), "unit": "m/s",
         "note": "jump height ÷ time to takeoff"},
        {"label": "Countermovement depth", "value": _num(v.get("cm_depth_cm")), "unit": "cm",
         "note": "how far the hips dropped"},
        {"label": "Deepest knee angle", "value": _num(v.get("knee_min_deg")), "unit": "°",
         "note": "180° is a straight leg"},
        {"label": "Arm swing", "value": _num(v.get("arm_range_deg")), "unit": "°",
         "note": "from backswing to takeoff"},
        {"label": "Arms at takeoff", "value": _num(v.get("arm_takeoff_deg")), "unit": "°",
         "note": "90° is horizontal, 180° overhead"},
        {"label": "Hip share of the push", "value": _num(100 * v["hip_share"]) if "hip_share" in v else None,
         "unit": "%", "note": "hip part of hip + knee extension"},
    ]
    if cross:
        tiles.append({"label": f"Height, {cross['label']}", "value": cross["jump_height_cm"], "unit": "cm",
                      "note": "second measurement"})
    result["metrics"] = [tile for tile in tiles if tile["value"] is not None]

    # Table
    def vel(name):
        n = _num(v.get(f"{name}_peak_velocity_dps"))
        return "–" if n is None else f"{n} °/s"

    result["table"] = {
        "columns": ["Lowest point", "Takeoff", "Fastest extension"],
        "rows": [
            {"label": "Hip", "values": [_deg(v.get("hip_lowest_deg")), _deg(v.get("hip_takeoff_deg")), vel("hip")]},
            {"label": "Knee", "values": [_deg(v.get("knee_lowest_deg")), _deg(v.get("knee_takeoff_deg")), vel("knee")]},
            {"label": "Ankle", "values": [_deg(v.get("ankle_lowest_deg")), _deg(v.get("ankle_takeoff_deg")), vel("ankle")]},
            {"label": "Arm", "values": [_deg(v.get("arm_min_deg")) + " (backswing)", _deg(v.get("arm_takeoff_deg")), vel("arm")]},
        ],
    }

    # Curves for the charts, time relative to takeoff
    start = ev.t_start if math.isfinite(ev.t_start) else ev.t_takeoff - 1.0
    sel = np.flatnonzero((pose.t >= start - 0.6) & (pose.t <= ev.t_landing + 0.5))
    ang = va.angles
    curves = [
        {"key": "hip", "label": "Hip", "chart": "legs", "color": 1, "values": ang.angle["hip"][sel]},
        {"key": "knee", "label": "Knee", "chart": "legs", "color": 2, "values": ang.angle["knee"][sel]},
        {"key": "ankle", "label": "Ankle", "chart": "legs", "color": 3, "values": ang.angle["ankle"][sel]},
        {"key": "arm", "label": "Arm", "chart": "arm", "color": 4, "values": ang.angle["arm"][sel]},
    ]
    charts = [
        {"key": "legs", "title": "Leg joint angles", "unit": "°",
         "note": "180° = straight. The shaded band is the flight."},
        {"key": "arm", "title": "Arm swing (upper arm relative to the trunk)", "unit": "°",
         "note": "0° = hanging down, 90° = horizontal in front, 180° = overhead, negative = behind the body."},
    ]
    if va.hip_height_cm is not None:
        curves.append({"key": "hip_height", "label": "Hip height", "chart": "height", "color": 1,
                       "values": va.hip_height_cm[sel]})
        charts.append({"key": "height", "title": "Hip height relative to standing", "unit": "cm",
                       "note": "Below zero is the dip before the jump."})
    series = {"t": [round(float(x - t_ref), 4) for x in pose.t[sel]], "charts": charts,
              "curves": [{**c, "values": [None if not math.isfinite(x) else round(float(x), 1) for x in c["values"]]}
                         for c in curves]}
    (folder / "series.json").write_text(json.dumps(series), encoding="utf-8")
    result["series_file"] = "series.json"

    # Key moments
    if keyframes and display in poses:
        moments = []

        def add(key, name, t_abs, lines, joint_labels):
            if math.isfinite(t_abs):
                moments.append({"key": key, "name": name, "time": t_abs, "t_rel": round(t_abs - t_ref, 3),
                                "lines": [line for line in lines if line], "joint_labels": joint_labels})

        add("start", "Start", start, ["Standing still"], {})
        add("lowest", "Lowest point", ev.t_lowest,
            [f"Knee {_deg(v.get('knee_lowest_deg'))}, hip {_deg(v.get('hip_lowest_deg'))}",
             f"Hips {_num(v.get('cm_depth_cm'))} cm down" if _num(v.get("cm_depth_cm")) is not None else ""],
            {"knee": _deg(v.get("knee_lowest_deg")), "hip": _deg(v.get("hip_lowest_deg"))})
        add("takeoff", "Takeoff", ev.t_takeoff,
            [f"Knee {_deg(v.get('knee_takeoff_deg'))}, hip {_deg(v.get('hip_takeoff_deg'))}",
             f"Arms {_deg(v.get('arm_takeoff_deg'))}"],
            {"knee": _deg(v.get("knee_takeoff_deg")), "hip": _deg(v.get("hip_takeoff_deg")),
             "shoulder": _deg(v.get("arm_takeoff_deg"))})
        add("peak", "Peak", ev.t_peak, [f"{v['jump_height_cm']:.1f} cm"], {})
        # Drawn on the display stream, timed and measured by the analysis stream.
        result["keyframes"] = render_keyframes(folder, poses[display], va, moments)

    result["tip"] = choose_tip(v)
    (folder / "result.json").write_text(json.dumps(_clean(result), indent=2), encoding="utf-8")
    return result


def analyse_folder(folder: Path, settings, progress: Progress | None = None,
                   notify: Callable[[str], None] | None = None) -> dict:
    """Full analysis of a recorded clip, in stages so a first result appears quickly.

    1. Skeleton of the main stream (colour) over the whole clip -> complete first result.
    2. Skeleton of the high-speed stream, only around the flight -> refined jump height.
    3. Preview clip with the skeleton drawn in.
    `notify("result")` / `notify("media")` is called whenever new files are ready.
    """
    names = stream_order(folder)
    model = settings.analysis.clip_model
    if not names:
        return build_result(folder, {}, settings)
    main = names[0]
    extra = [n for n in names[1:] if n == "mono"]

    def stage(label: str, lo: float, hi: float):
        def on_frame(i, total):
            if progress and (i % 5 == 0 or i == total):
                progress(label, lo + (hi - lo) * i / total)
        return on_frame

    poses = {main: extract_stream_pose(folder, main, model, stage("finding the skeleton", 0.0, 0.55))}
    result = build_result(folder, poses, settings, refining=bool(extra))
    if notify:
        notify("result")

    if extra and result.get("status") == "ok":
        t0, t1 = result["analysis"]["t_takeoff_abs"], result["analysis"]["t_landing_abs"]
        for stream in extra:
            label = f"refining with the {STREAM_LABEL.get(stream, stream)}"
            poses[stream] = extract_stream_pose(folder, stream, model, stage(label, 0.55, 0.9),
                                                window=(t0 - 0.20, t1 + 0.20))
    if extra:
        result = build_result(folder, poses, settings)
        if notify:
            notify("result")

    if progress:
        progress("drawing the skeleton into the video", 0.92)
    render_overlay(folder / f"video_{main}.mp4", main, poses[main], folder / f"overlay_{main}.mp4",
                   poses[main].fps or 30.0)
    if notify:
        notify("media")
    if progress:
        progress("done", 1.0)
    return result


def reanalyse_folder(folder: Path, settings) -> dict:
    """Recompute the result from the stored skeletons (no pose model, fast)."""
    return build_result(folder, load_folder_pose(folder), settings)
