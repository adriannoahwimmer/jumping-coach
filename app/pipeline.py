"""Turning a recorded clip into results.

A jump folder holds, per camera stream, `video_<stream>.mp4` + `frames_<stream>.csv`.
Processing adds:
  pose_<stream>.csv       skeleton of every frame
  key_<moment>.jpg        key moments with joint angles and measured heights drawn in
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

from app.analysis.depth import DEPTH_FILE, athlete_distance, load_distance
from app.analysis.detail import load_detail, measure_details
from app.analysis.overlay import contact_sheet, draw_skeleton, put_label, to_bgr
from app.analysis.pose import IDX, PoseSeries
from app.analysis.video_events import G, measure_flight
from app.analysis.video_metrics import flag  # noqa: F401  (used below)
from app.analysis.video_metrics import VideoAnalysis, analyse_pose
from app.coaching.insole_words import insole_remark
from app.coaching.rules import choose_tip, choose_training
from app.ingest.clip_recorder import write_mp4
from app.ingest.frame_source import jump_folder_files, read_frame_times

Progress = Callable[[str, float], None]
STREAM_LABEL = {"color": "colour camera", "mono": "high-speed camera", "video": "video"}
CONFIDENCE_RANK = {"high": 2, "medium": 1, "low": 0}
OTHER_SIDE = {"left": "right", "right": "left"}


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

def pose_row_at(pose: PoseSeries, t: float) -> int | None:
    """Row of the skeleton that belongs to the video picture taken at time t, or None.

    A skeleton may cover only part of a clip (the part around the jump), so pictures and
    skeleton rows are always paired by their time stamps, never by counting.
    """
    if len(pose) == 0 or not math.isfinite(t):
        return None
    i = int(np.argmin(np.abs(pose.t - t)))
    return i if abs(float(pose.t[i]) - t) <= 0.6 / (pose.fps or 30.0) else None


def render_overlay(video: Path, stream: str, pose: PoseSeries, out: Path, fps: float) -> None:
    """Preview clip with the skeleton burned in."""
    jpegs = []
    for t, image in iter_video(video, stream):
        image = to_bgr(image).copy()
        k = pose_row_at(pose, t)
        if k is not None and pose.valid[k]:
            draw_skeleton(image, pose.xy[k], pose.vis[k])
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
    wanted = [float(pose.t[i]) for i in sorted(set(np.linspace(0, n - 1, min(count, n)).round().astype(int).tolist()))]
    images, labels = [], []
    for t, image in iter_video(video, stream):
        if not wanted or t < wanted[0] - 1e-6:
            continue
        wanted.pop(0)
        image = to_bgr(image).copy()
        k = pose_row_at(pose, t)
        if k is not None and pose.valid[k]:
            draw_skeleton(image, pose.xy[k], pose.vis[k])
        images.append(image)
        labels.append(f"{t - pose.t[0]:.2f} s")
    if not images:
        return
    sheet = contact_sheet(images, labels, tile_height=420, columns=min(len(images), 4))
    cv2.imwrite(str(out), sheet, [cv2.IMWRITE_JPEG_QUALITY, 88])


def extract_stream_pose(folder: Path, stream: str, model: str = "full",
                        on_frame: Callable[[int, int], None] | None = None,
                        window: tuple[float, float] | None = None,
                        windows: list[tuple[float, float]] | None = None,
                        role: str | None = None, step: int = 1, coarse: bool = False) -> PoseSeries:
    """Run the skeleton model over one stream of a jump folder and store pose_<stream>.csv.

    With `window`/`windows` only the frames in those time spans are analysed and stored.
    `role` says what the stored skeleton covers: "full" (enough to analyse the whole jump)
    or "flight" (the high-speed stream, only around the flight). `step` takes every n-th
    picture; `coarse` stores the result as coarse_<stream>.csv, a quick look to find the
    jump in a long clip, which is not used for measuring.
    """
    from app.analysis.pose import extract_pose

    video = folder / f"video_{stream}.mp4"
    times = read_frame_times(folder / f"frames_{stream}.csv") or []
    spans = list(windows or []) + ([window] if window else [])
    inside = (lambda t: any(a <= t <= b for a, b in spans)) if spans else (lambda t: True)
    total = sum(1 for i, t in enumerate(times) if i % step == 0 and inside(t))
    frames = ((t, image) for i, (t, image) in enumerate(iter_video(video, stream)) if i % step == 0 and inside(t))
    t0 = time.perf_counter()
    pose = extract_pose(frames, stream, model, progress=(lambda i: on_frame(i, total)) if on_frame and total else None)
    elapsed = time.perf_counter() - t0
    pose.save(folder / (f"coarse_{stream}.csv" if coarse else f"pose_{stream}.csv"))
    meta = read_meta(folder)
    meta.setdefault("coarse" if coarse else "pose", {})[stream] = {
        "role": role or ("flight" if spans else "full"),
        "model": model,
        "frames": len(pose),
        "found": int(pose.valid.sum()),
        "ms_per_frame": round(1000 * elapsed / max(1, len(pose)), 1),
        **({"windows": [[round(a, 3), round(b, 3)] for a, b in spans]} if spans else {}),
    }
    write_meta(folder, meta)
    return pose


LONG_CLIP_S = 6.5      # longer clips are searched for the jump first and then analysed only around it
COARSE_RATE = 10.0     # pictures per second for that search
BEFORE_JUMP_S = 2.2    # analysed before takeoff: approach, plant and dip
AFTER_JUMP_S = 0.9     # analysed after landing


def find_clip_windows(coarse: PoseSeries) -> list[tuple[float, float]]:
    """The parts of a long clip worth analysing carefully: around the highest jump, and a
    standing reach (one hand stretched up) if the athlete did one. Empty when there is neither."""
    from app.analysis.angles import choose_side
    from app.analysis.heights import find_reach_stance
    from app.analysis.video_events import flight_candidates

    if coarse.valid.sum() < 6:
        return []
    side = choose_side(coarse)
    spans = []
    jumps = flight_candidates(coarse, side)
    exclude = None
    if jumps:
        up, down, _ = jumps[0]
        spans.append((up - BEFORE_JUMP_S, down + AFTER_JUMP_S))
        exclude = (up - 1.0, down + 0.5)
    stance = find_reach_stance(coarse, side, exclude=exclude)
    if stance is not None:
        spans.append((stance["t0"] - 0.25, min(stance["t1"], stance["t0"] + 1.5) + 0.25))
    spans.sort()
    merged: list[tuple[float, float]] = []
    for a, b in spans:
        if merged and a <= merged[-1][1] + 0.3:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


def import_video(source: Path, folder: Path, max_side: int = 1280, max_fps: float = 60.0) -> dict:
    """Bring a video file (for example from a phone) into a jump folder.

    The video is re-encoded to a constant frame rate at its real speed, at most `max_side`
    pixels and `max_fps` pictures per second, and stored as the "color" stream, so the rest
    of the pipeline treats it like a camera clip. Returns a summary like the clip recorder.
    """
    import subprocess

    from app.ingest.clip_recorder import ffmpeg_path

    cap = cv2.VideoCapture(str(source))
    src_fps = cap.get(cv2.CAP_PROP_FPS) or 0.0
    cap.release()
    if not 5.0 <= src_fps <= 1000.0:
        src_fps = 30.0
    fps = min(src_fps, max_fps)
    out = folder / "video_color.mp4"
    scale = (f"scale='if(gt(iw,ih),min({max_side},iw),-2)':'if(gt(iw,ih),-2,min({max_side},ih))',"
             "pad=ceil(iw/2)*2:ceil(ih/2)*2")
    cmd = [ffmpeg_path(), "-loglevel", "error", "-y", "-i", str(source), "-an", "-vf", f"fps={fps:.3f},{scale}",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
           "-movflags", "+faststart", str(out)]
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0 or not out.exists():
        raise RuntimeError("this file could not be read as a video: " + proc.stderr.decode(errors="replace")[:300])
    cap = cv2.VideoCapture(str(out))
    count = 0
    while cap.grab():
        count += 1
    width, height = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    cap.release()
    if count < 10:
        raise RuntimeError("the video is too short")
    with (folder / "frames_color.csv").open("w", encoding="utf-8", newline="") as fh:
        fh.write("index,seq,t\n")
        for i in range(count):
            fh.write(f"{i},{i},{i / fps:.6f}\n")
    return {"color": {"frames": count, "fps": round(fps, 2), "duration_s": round((count - 1) / fps, 3),
                      "t_start": 0.0, "t_end": round((count - 1) / fps, 6), "dropped": 0,
                      "source_fps": round(src_fps, 2), "width": width, "height": height}}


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
            render_contact_sheet(folder / f"video_{stream}.mp4", stream, result[stream],
                                 folder / f"contact_{stream}.jpg")
    return result


def load_folder_pose(folder: Path) -> dict[str, PoseSeries]:
    """Stored skeletons of a jump folder (no model needed)."""
    return {p.stem.removeprefix("pose_"): PoseSeries.load(p) for p in sorted(folder.glob("pose_*.csv"))}


# ---- pictures ------------------------------------------------------------------------------

# BGR colours of the lines drawn into the pictures (same hues as the dashboard charts).
C_FLOOR, C_HAND, C_HIPS, C_FEET, C_MARK = (205, 205, 205), (5, 142, 210), (237, 140, 51), (136, 168, 0), (36, 102, 231)


def _crop_box(pose: PoseSeries, t0: float, t1: float, margin: float = 0.14,
              extra_y: tuple[float, ...] = ()) -> tuple[int, int, int, int] | None:
    """Box around the athlete over a time span, the same for every key frame of that span.
    `extra_y` are image heights that must be inside too (lines drawn into the picture)."""
    sel = np.flatnonzero((pose.t >= t0) & (pose.t <= t1) & pose.valid)
    if len(sel) == 0:
        return None
    pts = pose.xy[sel].reshape(-1, 2)
    pts = pts[np.isfinite(pts).all(axis=1)]
    if len(pts) == 0:
        return None
    x0, y0 = np.percentile(pts, 1, axis=0)
    x1, y1 = np.percentile(pts, 99, axis=0)
    for y in extra_y:
        if y is not None and math.isfinite(y):
            y0, y1 = min(y0, y), max(y1, y)
    mx, my = margin * (x1 - x0) + 30, margin * (y1 - y0) + 20
    x0, x1 = max(0, int(x0 - mx)), min(pose.width, int(x1 + mx))
    y0, y1 = max(0, int(y0 - my)), min(pose.height, int(y1 + my))
    # Wide enough for the labels of the lines drawn into the picture.
    missing = int(0.62 * (y1 - y0)) - (x1 - x0)
    if missing > 0:
        x0, x1 = x0 - missing // 2, x1 + (missing - missing // 2)
        x0, x1 = (0, min(pose.width, x1 - x0)) if x0 < 0 else (x0, x1)
        x0, x1 = (max(0, pose.width - (x1 - x0)), pose.width) if x1 > pose.width else (x0, x1)
    if x1 - x0 < 40 or y1 - y0 < 40:
        return None
    return x0, y0, x1, y1


def draw_levels(image: np.ndarray, lines: list[tuple], box: tuple[int, int, int, int]) -> None:
    """Horizontal lines with a label, across the box. lines: (image y, text, colour, "left"/"right")."""
    h, w = image.shape[:2]
    x0, _, x1, _ = box
    scale = max(0.45, max(h, w) / 1600.0)
    thick = max(2, int(round(max(h, w) / 600)))
    for y, text, colour, anchor in lines:
        if y is None or not math.isfinite(y):
            continue
        yy = int(round(min(max(y, 2), h - 3)))
        cv2.line(image, (x0, yy), (x1, yy), colour, thick, cv2.LINE_AA)
        (tw, _), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, scale, max(1, int(round(scale * 2))))
        put_label(image, text, (x0 + 8, yy - 8) if anchor == "left" else (x1 - tw - 10, yy - 8), colour=colour)


def draw_span(image: np.ndarray, xa: float, xb: float, y: float, text: str) -> None:
    """A horizontal distance marked on the floor: two ticks, a line and a label."""
    if not all(math.isfinite(v) for v in (xa, xb, y)):
        return
    h, w = image.shape[:2]
    thick = max(2, int(round(max(h, w) / 500)))
    tick = int(0.025 * h)
    xa, xb, yy = int(round(xa)), int(round(xb)), int(round(min(y, h - 4)))
    cv2.line(image, (xa, yy), (xb, yy), C_MARK, thick, cv2.LINE_AA)
    for x in (xa, xb):
        cv2.line(image, (x, yy - tick), (x, yy + tick), C_MARK, thick, cv2.LINE_AA)
    put_label(image, text, (min(xa, xb) + 6, yy - tick - 8), colour=C_MARK)


def render_keyframes(folder: Path, display: PoseSeries, moments: list[dict], side: str, facing: int,
                     default_box: tuple[int, int, int, int] | None) -> list[dict]:
    """Write key_<name>.jpg for each moment: frame, skeleton, joint angles and drawn-in measurements.

    A moment may bring its own crop "box" and a "draw" function for lines and marks.
    """
    video = folder / f"video_{display.stream}.mp4"
    if not video.exists() or not moments or len(display) == 0:
        return []
    # Each moment is shown at the nearest skeleton sample; the picture is the video frame
    # with that time stamp (the skeleton may cover only part of the clip).
    pending = sorted(((float(display.t[int(np.argmin(np.abs(display.t - m["time"])))]), n) for n, m in enumerate(moments)))
    out = []
    previous = None                       # (time, picture) of the frame before
    for t, frame in iter_video(video, display.stream):
        while pending and t >= pending[0][0] - 1e-6:
            target, n = pending.pop(0)
            # The frame at or after the wanted time, or the one before if that is closer.
            t_pic, picture = (previous if previous is not None and target - previous[0] < t - target else (t, frame))
            moment = moments[n]
            image = to_bgr(picture).copy()
            box = moment.get("box") or default_box or (0, 0, image.shape[1], image.shape[0])
            k = pose_row_at(display, t_pic)
            if k is not None and display.valid[k]:
                draw_skeleton(image, display.xy[k], display.vis[k])
                for joint, text in moment.get("joint_labels", {}).items():
                    x, y = display.xy[k, IDX[f"{moment.get('leg_side', side) if joint in ('hip', 'knee', 'ankle') else side}_{joint}"]]
                    if np.isfinite(x) and np.isfinite(y):
                        # Write the value behind the athlete so it does not cover the arms.
                        dx = -facing * 0.05 * image.shape[1]
                        put_label(image, text, (int(x + dx - (40 if dx < 0 else 0)), int(y)))
            if moment.get("draw"):
                moment["draw"](image, box)
            image = image[box[1]:box[3], box[0]:box[2]]
            name = f"key_{moment['key']}.jpg"
            cv2.imwrite(str(folder / name), image, [cv2.IMWRITE_JPEG_QUALITY, 90])
            out.append({"key": moment["key"], "name": moment["name"], "file": name,
                        "t": moment["t_rel"], "lines": moment["lines"]})
        if not pending:
            break
        previous = (t, frame)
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
                va.status == "reach", va.status != "no_person", va.fps)

    return max(analyses, key=score)


def _deg(value) -> str:
    n = _num(value)
    return "–" if n is None else f"{n}°"


def _ms(seconds) -> str:
    return "–" if seconds is None or not math.isfinite(seconds) else f"{1000 * seconds:.0f} ms"


FEET_TEXT = {"both": "both feet", "left": "left foot", "right": "right foot", "unknown": "takeoff foot unclear"}
ABOUT_LABEL = {"reach": "Height at the hand", "hips": "Height at the hips", "flight": "Flight time",
               "contact": "Ground contact", "distances": "Distances", "angles": "Joint angles", "all": "Whole jump"}
HEIGHT_NAME = {"reach": "the jump height at the hand", "hips": "the jump height at the hips",
               "flight": "the jump height estimated from the flight time"}
SCALE_TEXT = {
    "standing reach": "the athlete measured standing in this clip",
    "profile": "the standing measurement stored in the athlete's profile",
    "depth": "the distance to the athlete measured by the depth camera",
    "body height": "the entered body height and average body proportions",
    "gravity": "gravity during the flight (no body height entered)",
    "assumed": "an assumed body height of 1.75 m",
}


def _calibration_of(stance: dict, body_height_m: float | None, depth_bias: float | None = None,
                    tape_reach_m: float | None = None) -> dict:
    """What the athlete's profile keeps from a standing reach: body proportions, relative to
    a reference length that is known in metres (top of the head or eyes). The centimetre
    values follow the tape-measured reach when one was entered."""
    from app.analysis.heights import standing_measures

    measures = standing_measures(stance, None, body_height_m, tape_reach_m)
    ref_m = measures["ref_m"] if measures else None
    tip = stance.get("tip_ratio")
    return {"reach_ratio": round(stance["reach_ratio"], 4), "seg_ratio": round(stance["seg_ratio"], 4),
            "hip_ratio": round(stance["hip_ratio"], 4), "tip_ratio": None if tip is None else round(tip, 4),
            "ref_frac": stance["ref_frac"], "ref_kind": stance["ref_kind"],
            "depth_bias": None if depth_bias is None else round(float(depth_bias), 5),
            "standing_reach_cm": None if ref_m is None else round(100 * stance["reach_ratio"] * ref_m, 1),
            "standing_touch_cm": None if ref_m is None or tip is None else round(100 * tip * ref_m, 1)}


REF_TEXT = {"head": "the top of your head, found by the head model, which is your entered body height",
            "eyes": "your eyes, which are at 93.6 % of the entered body height (a standard body proportion; the top "
                    "of the head was not found in this clip)"}


def _insoles(folder: Path, t_ref: float | None, t_hint: float | None = None, stance=None) -> dict | None:
    """The pressure insoles' part of the result; None without insole data. Never breaks the video result."""
    if not (folder / "insoles.csv").exists():
        return None
    try:
        from app.analysis.insoles import insole_result

        return insole_result(folder, read_meta(folder), t_ref, t_hint, stance)
    except Exception as exc:
        import traceback

        traceback.print_exc()
        return {"error": f"{type(exc).__name__}: {exc}"}


def _insole_height(ins: dict | None) -> dict | None:
    """The flight-time height from the insoles, as one more way to look at the height."""
    fl = (ins or {}).get("flight")
    if not fl or fl.get("height_cm") is None:
        return None
    rates = " and ".join(f"{foot} {f['rate_hz']:.0f}" for foot, f in ins["feet"].items() if f.get("rate_hz"))
    diff = fl.get("video_takeoff_diff_ms")
    return {
        "key": "insoles", "label": "Insoles: from flight time", "value": fl["height_cm"], "unit": "cm",
        "text": "time without load on either insole, not measured as a distance",
        "explain": {
            "what": "The same flight-time estimate as above, but takeoff and landing come from the pressure under the "
                    "feet instead of the picture: the flight is the time in which neither insole carries load.",
            "how": f"No load from {1000 * fl['takeoff']:+.0f} ms to {1000 * fl['landing']:+.0f} ms (video takeoff = 0) → "
                   f"{fl['flight_ms']:.0f} ms in the air → ½ × 9.81 × ({fl['flight_ms'] / 2000:.3f} s)² = {fl['height_cm']:.1f} cm. "
                   f"Pressure pictures per second: {rates}. Takeoff and landing are interpolated between the two pictures "
                   f"around them." + (f" The insoles' takeoff is {abs(diff):.0f} ms {'before' if diff > 0 else 'after'} "
                                      "the video's." if diff is not None else ""),
            "caveat": f"Each edge lies between two pressure pictures at most {fl.get('uncertainty_ms') or 0:.0f} ms apart; "
                      "interpolating between them places it closer (on a made-up jump at 25 pictures per second: within "
                      "3–7 ms). Left and right insole have separate clocks, put onto the laptop clock separately. Like "
                      "every flight-time height it is too large when you land with bent knees or pulled-up legs.",
            "span": [fl["takeoff"], fl["landing"]],
        }}


def _reach_result(folder: Path, result: dict, va: VideoAnalysis, poses: dict, display: str, keyframes: bool) -> dict:
    """Result of a calibration clip: the athlete standing with one hand stretched up, no jump."""
    stance = va.stance
    v = va.values
    body_height = (result.get("athlete") or {}).get("body_height_m")
    tape_cm = (result.get("athlete") or {}).get("reach_tape_cm")
    tape_m = tape_cm / 100.0 if tape_cm else None
    by_tape = va.notes.get("ref_kind") == "tape"
    knuckles, touch = v.get("standing_reach_cm"), v.get("standing_touch_cm")
    cm = touch if touch else knuckles
    hip_cm, headroom = v.get("hip_standing_cm"), v.get("headroom_cm")
    flags = list(va.flags)
    for f in flags:
        f["topic"] = ABOUT_LABEL.get(f["about"][0], "") if f.get("about") else ""
        f["counts"] = f["level"] != "info"
    depth = None
    if v.get("distance_m"):
        depth = {"distance_m": _num(v["distance_m"], 2), "distance_by_body_m": _num(v["distance_by_body_m"], 2),
                 "difference_percent": _num(100.0 * (v["distance_m"] / v["distance_by_body_m"] - 1.0), 1),
                 "adjusted": v.get("depth_bias") is not None, "bias_per_m": _num(v.get("depth_bias"), 4)}
    result["headline"] = {
        "key": "standing_reach", "label": "Standing reach",
        "sub": ("fingertips above the floor, standing flat" if touch else "hand (knuckles) above the floor, standing flat"),
        "value": _num(cm, 1), "unit": "cm", "measured": True,
        "note": (f"Your tape measurement is the ruler. The camera alone would have said {v['camera_touch_cm']:.0f} cm "
                 f"({v['camera_touch_cm'] - touch:+.0f} cm)." if by_tape else
                 f"Measured at the fingertips by the hand model. The skeleton follows the knuckles: {knuckles:.0f} cm."
                 if touch and knuckles else
                 "Followed at the knuckles (the fingertips were not found); a fingertip measurement is about 9 cm more. "
                 "Jump heights are not affected."),
        "explain": {
            "what": "How high your hand is when you stand flat on both feet and stretch one arm up. Every jump is "
                    "compared with this: jump height = hand at the top of the jump minus this standing reach.",
            "how": ("The ruler is the standing reach you measured with a tape: the fingertips found in the picture are "
                    "set to that height, and hips and knuckles are scaled with it." if by_tape else
                    "Measured against your own body. The ruler in the picture is the distance from the floor to "
                    f"{REF_TEXT[stance['ref_kind']]}. The hand is {stance['reach_ratio']:.2f} times as high as that. "
                    "The same picture also gives the height of your hips when standing.")
                   + (f" Depth camera: it read {v['distance_m']:.2f} m to you, while your size in the picture puts you at "
                      f"{v['distance_by_body_m']:.2f} m. The camera's readings are adjusted by that difference in your jumps."
                      if depth else ""),
            "caveat": ("Stand still, heels on the floor, arm fully stretched, as at the wall when you measured."
                       if by_tape else
                       "Without a tape measurement this is good to about ±5 cm: on 15 calibrations of 5 people it was "
                       "0.5 cm low on average, single ones up to 10 cm off. It relies on the entered body height and on "
                       "a standard body proportion. Enter a tape-measured standing reach in the profile to make it exact."),
            "pictures": ["reach"],
        } if cm else None,
    }
    result["calibration"] = {"standing_reach_cm": _num(cm, 1), "knuckles_cm": _num(knuckles, 1), "touch_cm": _num(touch, 1),
                             "hip_standing_cm": _num(hip_cm, 1), "ruler": va.notes.get("ref_kind", stance["ref_kind"]),
                             "camera_touch_cm": _num(v.get("camera_touch_cm"), 1), "tape_cm": tape_cm,
                             "headroom_cm": _num(headroom), "hand": stance.get("hand"),
                             "held_s": round(stance["t1"] - stance["t0"], 2), "depth": depth}
    result["quality"] = {"confidence": va.confidence, "of": "the standing reach",
                         "reasons": [f["text"] for f in flags if f["counts"]], "flags": flags}
    result["reach"] = {"source": "this clip", "standing_reach_cm": _num(cm, 1),
                       "calibration": _calibration_of(stance, body_height, v.get("depth_bias"), tape_m)}
    upright = stance.get("upright")
    result["analysis"] = {"stance_abs": [stance["t0"], stance["t1"]], "hand": stance.get("hand"),
                          "upright_abs": [upright["t0"], upright["t1"]] if upright else None,
                          "px_per_m": va.px_per_m, "scale_source": va.scale_source}
    result["events"] = {"reach": 0.0}
    ins = _insoles(folder, stance["t_best"], None, (stance["t0"], stance["t1"]))
    if ins:
        result["insoles"] = ins
        # How the pressure is split between the feet when standing still: the yardstick for
        # "one foot pushed more" in this athlete's jumps.
        left = (ins.get("standing") or {}).get("left_share")
        if left is not None:
            result["reach"]["calibration"]["insole_standing_left"] = round(float(left), 3)
    if keyframes and display in poses and poses[display].stream == va.stream:
        pose = poses[display]
        top = stance["tip_y"] if stance.get("tip_y") is not None else stance["hand_y"]
        box = _crop_box(pose, stance["t0"], stance["t1"], extra_y=(stance["ground_y"], top))
        label = "standing reach" + (f" {cm:.0f} cm" if cm else "")
        hip_y = stance["ground_y"] - stance["hip_px"]

        def draw(image, b):
            lines = [(stance["ground_y"], "floor", C_FLOOR, "left"),
                     (hip_y, "hips standing" + (f" {hip_cm:.0f} cm" if hip_cm else ""), C_HIPS, "left")]
            if stance.get("head_y") is not None and not stance.get("upright"):
                lines.append((stance["head_y"], "top of the head" + (f" {100 * body_height:.0f} cm" if body_height else ""),
                              C_FEET, "left"))
            if stance.get("tip_y") is not None:
                lines.append((stance["hand_y"], "knuckles", C_FLOOR, "right"))
            lines.append((top, label, C_HAND, "right"))
            draw_levels(image, lines, b)

        result["keyframes"] = render_keyframes(folder, pose, [
            {"key": "reach", "name": "Standing reach", "time": stance["t_best"], "t_rel": 0.0,
             "lines": [(f"{'Fingertips' if touch else 'Hand'} {cm:.0f} cm above the floor" if cm
                        else "Enter the body height for centimetres"),
                       f"Hips {hip_cm:.0f} cm above the floor" if hip_cm else "",
                       ("Ruler: your tape measurement" if by_tape else
                        f"Ruler: floor to {'top of the head' if stance['ref_kind'] == 'head' else 'eyes'}"
                        + (", taken while standing tall" if stance.get("upright") else ", taken while reaching"))],
             "box": box, "draw": draw}], va.side, va.facing, box)
    (folder / "result.json").write_text(json.dumps(_clean(result), indent=2), encoding="utf-8")
    return result


def _extras(folder: Path, meta: dict, stream: str):
    """Close-up measurements and the depth camera's distance series of one stream, if stored."""
    camera = meta.get("camera") or {}
    distance = load_distance(folder, stream) if camera.get("focal_px") and camera.get("stream", "color") == stream else None
    depth = {**distance, "focal_px": float(camera["focal_px"]), "bias": camera.get("depth_bias")} if distance else None
    return load_detail(folder, stream), depth


def build_result(folder: Path, poses: dict[str, PoseSeries], settings, keyframes: bool = True,
                 refining: bool = False) -> dict:
    """Metrics, quality flags, tip, chart curves and key frames from the stored skeletons."""
    meta = read_meta(folder)
    athlete = meta.get("athlete") or {}
    body_height = athlete.get("body_height_m") or settings.athlete.body_height_m
    calibration = athlete.get("reach")
    tape_m = athlete["reach_tape_cm"] / 100.0 if athlete.get("reach_tape_cm") else None
    if not poses:
        result = {"status": "no_person", "message": "No video was found for this jump."}
        (folder / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        return result

    roles = {name: (meta.get("pose") or {}).get(name, {}).get("role", "full") for name in poses}
    full = {name: pose for name, pose in poses.items() if roles[name] == "full"} or poses
    analyses = {}
    for name, one in full.items():
        detail, depth = _extras(folder, meta, name)
        analyses[name] = analyse_pose(one, body_height, calibration, detail=detail, depth=depth,
                                      tape_reach_m=tape_m)
    chosen = _pick_analysis(analyses, settings.analysis.analysis_stream)
    va = analyses[chosen]
    pose = poses[chosen]
    display = "color" if "color" in full else chosen
    ok = va.status == "ok"
    ev = va.events
    if ok:
        t_ref = ev.t_takeoff
    elif va.status == "reach":
        t_ref = va.stance["t_best"]
    else:
        t_ref = float(pose.t[0]) if len(pose) else 0.0
    result: dict = {
        "status": va.status,
        "message": va.message,
        "refining": refining,   # True while another camera stream is still being analysed
        "athlete": {"id": athlete.get("id"), "label": athlete.get("label"), "body_height_m": body_height,
                    "reach_tape_cm": athlete.get("reach_tape_cm")},
        "streams": {
            "analysis": chosen,
            "display": display,
            "offsets": _video_offsets(folder, poses, t_ref),
            "fps": {name: round(p.fps, 1) for name, p in poses.items()},
        },
    }
    if va.status == "reach":
        return _reach_result(folder, result, va, poses, display, keyframes)
    if not ok:
        if meta.get("trigger") == "reach" and va.status != "no_person":
            result["message"] = ("No standing reach was found in this clip. Stand still for two seconds, flat on both "
                                 "feet, with one hand stretched up, and keep the whole body and the hand in the picture.")
        ins = _insoles(folder, t_ref)      # same time axis as the video player
        if ins:
            result["insoles"] = ins
        (folder / "result.json").write_text(json.dumps(_clean(result), indent=2), encoding="utf-8")
        return result

    v = dict(va.values)
    flags = list(va.flags)
    ph = va.phases
    approach = ph.jump_type != "standing"

    # Second opinion from the other camera stream, when it also saw the jump.
    cross = None
    for name, other in analyses.items():
        if name != chosen and other.status == "ok":
            cross = {"stream": name, "label": STREAM_LABEL.get(name, name),
                     "jump_height_cm": _num(other.values["jump_height_cm"], 1),
                     "flight_time_ms": _num(1000 * other.values["flight_time_s"])}
            if abs(other.values["jump_height_cm"] - v["jump_height_cm"]) > max(3.0, 0.15 * v["jump_height_cm"]):
                flags.append(flag("cameras_disagree", "warning", "The two cameras disagree on the flight time (as height: "
                                  f"{v['jump_height_cm']:.1f} cm vs {other.values['jump_height_cm']:.1f} cm).", "flight"))
            break

    # Flight time from the high-speed stream, which was only analysed around the flight.
    measured_with, measured_fps = chosen, pose.fps
    flight_fit_used = ev.fit_used
    for name, role in roles.items():
        if role != "flight" or name == chosen:
            continue
        flight = measure_flight(poses[name], va.side)
        if not flight.found:
            flags.append(flag("high_speed", "info", "The high-speed camera could not confirm the flight time ("
                              + flight.reason + ").", "flight"))
            break
        fast_height = 100.0 * G * flight.flight_time ** 2 / 8.0
        slow_height = v["jump_height_cm"]
        if abs(fast_height - slow_height) > max(3.0, 0.15 * slow_height):
            flags.append(flag("cameras_disagree", "warning", "The two cameras disagree on the flight time (as height: "
                              f"{slow_height:.1f} cm vs {fast_height:.1f} cm).", "flight"))
        if flight.fit_used or not ev.fit_used:
            # The high-speed measurement becomes the flight-time height; the colour one the cross-check.
            cross = {"stream": chosen, "label": STREAM_LABEL.get(chosen, chosen),
                     "jump_height_cm": _num(slow_height, 1), "flight_time_ms": _num(1000 * v["flight_time_s"])}
            v["flight_time_s"] = flight.flight_time
            v["jump_height_cm"] = fast_height
            if "time_to_takeoff_s" in v:
                v["rsi_mod"] = (fast_height / 100.0) / v["time_to_takeoff_s"]
            if "ground_contact_s" in v:
                v["rsi"] = (fast_height / 100.0) / v["ground_contact_s"]
            measured_with, measured_fps = name, poses[name].fps
            flight_fit_used = flight.fit_used
            flags = [f for f in flags if f["key"] != "fps" and not (f["key"] == "fit" and flight.fit_used)]
        else:
            cross = {"stream": name, "label": STREAM_LABEL.get(name, name),
                     "jump_height_cm": _num(fast_height, 1), "flight_time_ms": _num(1000 * flight.flight_time)}
        break

    T = v["flight_time_s"]
    reach = va.reach if (va.reach and va.reach.get("usable")) else None
    camera_text = (f"the {STREAM_LABEL.get(measured_with, measured_with)} at {measured_fps:.0f} pictures per second")
    scale_text = SCALE_TEXT.get(va.scale_source, va.scale_source)
    rel = lambda x: None if x is None or not math.isfinite(x) else round(float(x - t_ref), 3)   # noqa: E731
    insoles = _insoles(folder, t_ref, ev.t_takeoff)
    remark = insole_remark(insoles, (calibration or {}).get("insole_standing_left"), ph.takeoff_feet == "both")
    if remark:
        v.update(remark["values"])
        insoles["remark"] = {key: remark[key] for key in ("say", "notes", "numbers")}

    # ---- the jump height ----
    # Measured at the hand against the standing reach when possible. Otherwise measured at the
    # hips against standing upright. Only when neither exists: estimated from the flight time,
    # and shown as an estimate, because no distance is measured for it.
    no_reach = None if reach else (
        "the hand left the picture at the top: move the camera back or turn it upright" if va.reach and va.reach["cut_off"] else
        "the height at the hand did not fit the rise of the body (picture scale off for this jump)"
        if va.reach and va.reach.get("implausible") else
        "the arm was not stretched at the top as in the standing reach" if va.reach and va.reach.get("arm_not_stretched") else
        "no hand was raised above the head in this jump" if va.reach else
        "this athlete has no standing reach yet: do the calibration first" if body_height else
        "no athlete with a body height was chosen for this jump")
    heights = []
    tips = bool(reach) and reach["point"] == "fingertips"
    point = "fingertips" if tips else "hand"
    moving_text = (" The athlete's distance to the camera changed during the jump; the floor line and the scale are "
                   "those of the moment the hand was at its highest." if va.ruler is not None and va.ruler.moving else "")
    if reach:
        heights.append({
            "key": "reach", "label": "At the fingertips" if tips else "At the hand", "value": _num(reach["gain_cm"], 1),
            "unit": "cm", "text": f"{point} above your standing reach",
            "explain": {
                "what": "How much higher your hand gets in the jump than when you stand flat and reach up. "
                        "It is measured as a distance in the picture, like a mark on the wall or a Vertec.",
                "how": f"{point.capitalize()} at the top {reach['jump_reach_cm']:.0f} cm above the floor, standing reach "
                       f"{reach['standing_reach_cm']:.0f} cm → {reach['gain_cm']:.1f} cm. Pixels become centimetres through "
                       f"{scale_text}.{moving_text}",
                "caveat": f"About ±{reach['accuracy_cm']:.0f} cm. "
                          + ("Both heights are fingertip heights, found by the hand model in the calibration picture and "
                             "at the top of the jump." if tips else
                             "The hand is followed at the knuckles (the fingertips were not found in both pictures), so "
                             "both heights are about 9 cm below a fingertip measurement; their difference is not affected.")
                          + " Stretch the arm fully at the top, as in the standing reach.",
                "span": [rel(reach["t"]), rel(reach["t"])], "pictures": (["reach"] if va.stance else []) + ["peak"],
            }})
    if "hip_rise_cm" in v:
        heights.append({
            "key": "hips", "label": "At the hips", "value": _num(v["hip_rise_cm"], 1), "unit": "cm",
            "text": "hips above standing upright",
            "explain": {
                "what": "How much higher your hips are at the top of the jump than when you stand upright. It is measured "
                        "as a distance in the picture. The dip before the jump does not count.",
                "how": f"Hips {v['hip_standing_cm']:.0f} cm above the floor when standing (from "
                       f"{va.notes.get('hip_standing', 'standing upright')}), {v['hip_peak_cm']:.0f} cm at the top → "
                       f"{v['hip_rise_cm']:.1f} cm. Pixels become centimetres through {scale_text}.",
                "caveat": "The hip point is the model's estimate of the hip joints under the clothes; pulling the knees up "
                          "tilts the pelvis and can shift it by a few centimetres.",
                "pictures": (["reach"] if va.stance else []) + ["peak"],
            }})
    heights.append({
        "key": "flight", "label": "Estimated from flight time", "value": _num(v["jump_height_cm"], 1), "unit": "cm",
        "text": "calculated from the time in the air, not measured as a distance",
        "explain": {
            "what": "No distance is measured here. Once the feet have left the ground only gravity acts, so the time "
                    "in the air fixes how far the body went up: it rises for half of that time and falls for the other "
                    "half, and a falling body covers ½ × 9.81 m/s² × time². Jump mats work the same way.",
            "how": f"In the air for {1000 * T:.0f} ms, so falling for {500 * T:.0f} ms: ½ × 9.81 × {T / 2:.3f}² = "
                   f"{v['jump_height_cm']:.1f} cm. Takeoff and landing are the moments the feet leave and touch the floor "
                   f"line, timed with {camera_text}.",
            "caveat": "This is the rise after the feet leave the ground, so it leaves out the stretch onto the toes and is "
                      "smaller than the height at the hand or hips. It is only right if you land as stretched as you took "
                      "off: pulled-up legs or bent knees keep you in the air longer and make it too large.",
            "span": [0.0, round(T, 3)], "pictures": ["takeoff", "peak", "landing"],
        }})
    if _insole_height(insoles):
        heights.append(_insole_height(insoles))
    if reach and reach.get("touch_cm") is not None:
        heights.append({"key": "touch", "label": "Highest point touched", "value": _num(reach["touch_cm"]), "unit": "cm",
                        "text": "fingertips above the floor at the top of the jump",
                        "explain": {"what": "The highest point your fingertips reached: what you could touch on a wall, "
                                            "a rim or a Vertec.",
                                    "how": ("Fingertips found by the hand model at the top of the jump." if tips else
                                            "Your standing fingertip reach from the calibration plus the rise of the hand "
                                            "in this jump (the fingertips were not found at the top of this jump)."),
                                    "pictures": ["peak"]}})
    if va.cross:
        other = "the depth camera" if va.cross["source"] == "depth" else "the body size in the picture"
        for key, label, value in (("reach", f"At the {point}", va.cross.get("reach_cm")),
                                  ("hips", "At the hips", va.cross.get("hip_rise_cm"))):
            if value is not None and math.isfinite(value) and (key != "reach" or reach):
                heights.append({"key": f"cross_{key}", "label": f"{label}, second ruler", "value": _num(value, 1),
                                "unit": "cm", "text": f"the same measurement scaled by {other}",
                                "explain": {"what": "A cross-check: the same points in the picture, turned into centimetres "
                                                    f"by {other} instead of {scale_text}. The closer the two values, the "
                                                    "more the height can be trusted.",
                                            "pictures": ["peak"]}})
    if not reach:
        heights.append({"key": "reach", "label": "At the hand", "value": None, "unit": "cm",
                        "text": "hand above your standing reach",
                        "reason": no_reach[:1].upper() + no_reach[1:] + "."})
    if "hip_rise_flight_cm" in v:
        heights.append({"key": "hips_flight", "label": "Hips after takeoff", "value": _num(v["hip_rise_flight_cm"], 1),
                        "unit": "cm", "text": "hip height at the top minus hip height at takeoff",
                        "explain": {"what": "The rise the flight time stands for, but measured as a distance in the picture. "
                                            "It checks the flight-time estimate: the two should agree within a few "
                                            "centimetres. If the estimate is clearly larger, the legs were pulled up.",
                                    "how": f"Measured in the picture and converted with {scale_text}.",
                                    "pictures": ["takeoff", "peak"]}})
    if "foot_clearance_cm" in v and ev.fit_used:
        heights.append({"key": "feet", "label": "Feet above the floor", "value": _num(v["foot_clearance_cm"], 1),
                        "unit": "cm", "text": "lowest point of the feet at the top",
                        "explain": {"what": "How far your feet are off the floor at the top. Pulling the legs up makes this "
                                            "larger without jumping higher.",
                                    "how": f"Measured in the picture and converted with {scale_text}.",
                                    "pictures": ["peak"]}})
    if cross:
        heights.append({"key": "cross", "label": f"Flight time, {cross['label']}", "value": cross["jump_height_cm"],
                        "unit": "cm", "text": "second camera, same estimate"})
    # Which height is the big number: by default the one from the time in the air; the
    # heights measured in the picture follow in the list (see settings: analysis.headline).
    flight_first = getattr(settings.analysis, "headline", "flight") == "flight"
    if flight_first:
        heights.sort(key=lambda h: h["key"] != "flight")
    main = heights[0]
    if main["key"] == "reach":
        note = (f"Hand {reach['jump_reach_cm']:.0f} cm at the top, {reach['standing_reach_cm']:.0f} cm standing reach "
                f"(from {'this clip' if reach['source'] == 'this clip' else 'the calibration in the profile'})")
    elif main["key"] == "hips":
        note = f"Measured at the hips, because {no_reach}."
    elif flight_first:
        note = (f"In the air for {1000 * T:.0f} ms. The heights measured in the picture (hand, hips) are listed below; "
                "they depend on the picture scale, this one does not.")
    else:
        note = f"In the air for {1000 * T:.0f} ms. Only an estimate, because {no_reach}."
    result["headline"] = {
        "key": main["key"],
        "label": "Jump height" if (main["key"] != "flight" or flight_first) else "Jump height (estimate)",
        "sub": "from the time in the air" if (main["key"] == "flight" and flight_first) else main["text"],
        "value": main["value"], "unit": "cm", "note": note, "explain": main["explain"],
        "measured": main["key"] != "flight",
    }
    result["heights"] = heights

    # ---- how far to trust the jump height ----
    # Only warnings about the number that is shown as the jump height count. A warning about
    # another number (approach speed, joint angles, ...) is shown with that number instead.
    counted = [f for f in flags if f["level"] != "info" and (main["key"] in f["about"] or "all" in f["about"])]
    confidence = "low" if len(counted) >= 2 else "medium" if counted else "high"
    reasons = [f["text"] for f in counted]
    if main["key"] == "flight" and confidence == "high" and not flight_first:
        confidence = "medium"
        reasons.append("The height is estimated from the flight time; no distance was measured.")
    for f in flags:
        f["topic"] = ABOUT_LABEL.get(f["about"][0], "") if f.get("about") else ""
        f["counts"] = f in counted
    v["quality_low"] = 1.0 if confidence == "low" else 0.0
    v["height_measured"] = 0.0 if main["key"] == "flight" else 1.0    # a distance in the picture, not an estimate
    if va.reach:
        result["reach"] = {"source": va.reach["source"], "standing_reach_cm": _num(va.reach["standing_reach_cm"], 1),
                           "usable": bool(va.reach.get("usable")), "point": va.reach["point"],
                           "touch_cm": _num(va.reach.get("touch_cm"), 1)}
        if va.stance:
            result["reach"]["calibration"] = _calibration_of(va.stance, body_height, v.get("depth_bias"), tape_m)
    result["streams"]["flight"] = measured_with
    result["cross_check"] = cross
    result["quality"] = {"confidence": confidence, "of": HEIGHT_NAME[main["key"]], "reasons": reasons, "flags": flags}
    result["events"] = {k: (getattr(ev, f"t_{k}") - t_ref if math.isfinite(getattr(ev, f"t_{k}")) else None)
                        for k in ("start", "lowest", "takeoff", "peak", "landing")}
    result["events"]["plant"] = rel(ph.t_plant)
    result["values"] = v
    result["analysis"] = {"t_takeoff_abs": ev.t_takeoff, "t_landing_abs": ev.t_landing,
                          "t_window_abs": [min(x for x in (ev.t_start, ph.t_plant, ev.t_takeoff - 1.0) if math.isfinite(x)),
                                           ev.t_landing],
                          "side": va.side, "facing": "right" if va.facing > 0 else "left",
                          "px_per_m": va.px_per_m, "scale_source": va.scale_source,
                          "t_hand_peak_abs": va.levels.get("t_hand_peak"),
                          "stance_abs": [va.stance["t0"], va.stance["t1"]] if va.stance else None,
                          "upright_abs": ([va.stance["upright"]["t0"], va.stance["upright"]["t1"]]
                                          if va.stance and va.stance.get("upright") else None),
                          "distance_takeoff_m": v.get("distance_takeoff_m"),
                          "depth_scale_ratio": v.get("depth_scale_ratio"),
                          "fit_r2": ev.fit_r2, "fit_used": ev.fit_used,
                          "hip_confirmed": ev.hip_confirmed,
                          "flight_time_cross_s": ev.flight_time_cross}

    # ---- jump type ----
    travel = 100 * v.get("approach_travel_body", 0.0)
    if approach:
        why = (f"The hips travelled {travel:.0f} % of the body height in the second before takeoff"
               + (" and the athlete came towards the camera" if abs(ph.depth_change) > 0.15 else "")
               + (f", and a foot was planted {1000 * v['ground_contact_s']:.0f} ms before takeoff."
                  if "ground_contact_s" in v else "."))
    else:
        why = f"Both feet stayed where they were and the hips travelled only {travel:.0f} % of the body height before takeoff."
    result["jump"] = {"type": ph.jump_type, "label": ph.label, "takeoff_feet": ph.takeoff_feet,
                      "takeoff_feet_label": FEET_TEXT[ph.takeoff_feet], "why": why}

    # ---- phases, for the timeline ----
    start = ev.t_start if math.isfinite(ev.t_start) else ev.t_takeoff - 1.0
    t0 = (ph.t_plant - 0.9) if (approach and math.isfinite(ph.t_plant)) else start - 0.5
    t0 = max(t0, float(pose.t[0]))
    t1 = min(ev.t_landing + 0.45, float(pose.t[-1]))
    segments = []

    def seg(key, label, a, b):
        if math.isfinite(a) and math.isfinite(b) and b - a > 0.02:
            segments.append({"key": key, "label": label, "from": rel(max(a, t0)), "to": rel(min(b, t1))})

    lowest_in_push = math.isfinite(ev.t_lowest) and ev.t_lowest < ev.t_takeoff
    if approach and math.isfinite(ph.t_plant):
        seg("approach", "Approach", t0, ph.t_plant)
        if lowest_in_push and ev.t_lowest > ph.t_plant:
            seg("dip", "Plant and dip", ph.t_plant, ev.t_lowest)
            seg("push", "Push", ev.t_lowest, ev.t_takeoff)
        else:
            seg("push", "Ground contact", ph.t_plant, ev.t_takeoff)
    elif lowest_in_push:
        seg("standing", "Approach" if approach else "Standing", t0, start)
        seg("dip", "Dip", start, ev.t_lowest)
        seg("push", "Push", ev.t_lowest, ev.t_takeoff)
    else:
        seg("standing", "Before the jump", t0, ev.t_takeoff)
    seg("flight", "Flight", ev.t_takeoff, ev.t_landing)
    seg("landing", "Landing", ev.t_landing, t1)
    feet = {}
    for foot, contact in ph.contacts.items():
        feet[foot] = [[rel(max(a, t0)), rel(min(b, t1))] for a, b in contact.intervals if b > t0 and a < t1]
    result["phases"] = {"t0": rel(t0), "t1": rel(t1), "segments": segments, "feet": feet,
                        "resolution_ms": _num(1000 * ph.time_resolution)}
    if insoles and insoles.get("contacts"):
        lo, hi = rel(t0), rel(t1)
        result["phases"]["soles"] = {foot: [[max(a, lo), min(b, hi)] for a, b in spans if b > lo and a < hi]
                                     for foot, spans in insoles["contacts"].items()}
    if insoles:
        result["insoles"] = insoles
        fl = insoles.get("flight") or {}
        for key, value in (("insole_flight_time_s", fl.get("flight_ms")), ("insole_contact_s", fl.get("contact_ms"))):
            if value is not None:
                v[key] = value / 1000.0
        if fl.get("left_share") is not None:
            v["push_left_share"] = fl["left_share"]
        fronts = [x["front"] for x in (fl.get("push") or {}).values() if x]
        if fronts:
            v["push_front_share"] = float(np.mean(fronts))

    # ---- tiles: the same set for every jump; a number that does not exist says why ----
    frame_ms = 1000.0 / pose.fps
    feet_times = " · ".join(f"{foot} foot {1000 * v[f'contact_{foot}_s']:.0f} ms" for foot in ("left", "right")
                            if f"contact_{foot}_s" in v)
    no_contact = ("Jump from standing: the feet were on the floor all along, so there is no contact time. "
                  "Time to takeoff is the matching number." if not approach else
                  "The feet could not be followed cleanly before takeoff.")
    no_standing = "Approach jump: there is no moment of standing still to start the clock from. Ground contact time is the matching number."
    need_side = "" if v.get("side_view", 1.0) > 0.5 else " Filmed from the front: this angle is not reliable here."

    def tile(key, label, value, unit, note, reason=None, about=(), **explain):
        entry = {"key": key, "label": label, "value": value, "unit": unit, "note": note}
        if value is None:
            entry["reason"] = reason or "Not measured in this jump."
        else:
            # Warnings that concern this number are shown with it.
            careful = [f["text"] for f in flags if f["level"] != "info" and ("all" in f["about"] or set(f["about"]) & set(about))]
            if careful:
                entry["careful"] = careful
        entry["explain"] = {k: x for k, x in explain.items() if x}
        return entry

    tiles = [
        tile("ground_contact", "Ground contact time", _num(1000 * v["ground_contact_s"]) if "ground_contact_s" in v else None,
             "ms", "plant to takeoff", no_contact,
             about=('contact',),
             what="How long you were on the ground for the jump: from planting the first foot until both feet left the floor. "
                  "Short contact with the same height means a more elastic, reactive jump.",
             how=(f"Plant {rel(ph.t_plant):+.2f} s, takeoff 0.00 s → {1000 * v['ground_contact_s']:.0f} ms. {feet_times}."
                  if "ground_contact_s" in v else ""),
             caveat=f"A foot counts as down while it is low and not moving. Measured at {pose.fps:.0f} pictures per second, "
                    f"so ±{frame_ms:.0f} ms.",
             span=[rel(ph.t_plant), 0.0] if "ground_contact_s" in v else None, pictures=["plant", "takeoff"]),
        tile("rsi", "RSI", _num(v.get("rsi"), 2), "m/s", "flight-time height ÷ ground contact time", no_contact,
             about=('contact', 'flight'),
             what="Reactive strength index: how much height you get per second on the ground. Higher is better; it rises "
                  "when you jump higher or leave the ground faster.",
             how=(f"{v['jump_height_cm']:.1f} cm ÷ {1000 * v['ground_contact_s']:.0f} ms = {v['rsi']:.2f} m/s "
                  "The index is defined with the height estimated from the flight time, so it can be compared "
                  "with other systems." if "rsi" in v else ""),
             caveat="Only comparable between jumps of the same type.", pictures=["plant", "takeoff"]),
        tile("approach_speed", "Approach speed", _num(v.get("approach_speed_ms"), 1), "m/s", "before the plant",
             "Jump from standing: there is no approach." if not approach else "The plant could not be found.",
             about=('distances',),
             what="How fast your hips travelled across the picture in the 0.4 s before you planted for the jump.",
             how=f"Hip travel in the picture, converted with {scale_text}.",
             caveat="Only movement across the picture is seen. Running towards the camera is not measured.",
             span=[rel(ph.t_plant - 0.45), rel(ph.t_plant - 0.05)] if math.isfinite(ph.t_plant) else None,
             pictures=["approach", "plant"]),
        tile("camera_distance", "Distance to the camera", _num(v.get("distance_takeoff_m"), 2), "m", "depth camera, at takeoff",
             "No depth camera data for this jump (uploaded video, another camera, or the depth camera is switched off). "
             "The picture scale comes from the athlete's body instead.",
             about=('distances',),
             what="How far the athlete's trunk was from the camera at takeoff, from the depth camera (after adjustment). From "
                  "it comes the picture scale: pixels per metre = focal length / distance.",
             how=((f"Picture scale from the depth camera compared with the one from the body size: "
                   f"{100 * (v['depth_scale_ratio'] - 1):+.1f} %. "
                   + (f"The camera read {v['distance_read_m']:.2f} m; its readings are adjusted with the bias found in "
                      "this athlete's calibration (our camera reads too far, more so at larger distances)."
                      if va.notes.get("depth_factor") == "calibration" else
                      f"The camera read {v['distance_read_m']:.2f} m; its readings are adjusted with the bias measured for "
                      "this camera with a tape (it reads too far, more so at larger distances). This athlete has no "
                      "calibration made with the depth camera on, so the standing reach and the depth ruler may differ "
                      "by a few percent." if va.notes.get("depth_factor") == "camera" else
                      "The camera's reading is used as it is.")
                   + (f" During the flight the athlete's size in the picture changed by "
                      f"{100 * v['size_change_flight']:+.0f} %." if "size_change_flight" in v else ""))
                  if "depth_scale_ratio" in v else ""),
             caveat="Stereo depth without its own light. Against a tape our camera read 10 to 20 % too far at 4 to 5 m "
                    "before adjustment; how good it is after adjustment has not been measured.",
             pictures=["takeoff"]),
        tile("flight_time", "Flight time", _num(1000 * T), "ms", "both feet off the ground",
             about=('flight',),
             what="Time between leaving the ground and touching it again.",
             how=(("A parabola is fitted to the lowest point of the feet during the flight; where it meets the floor line "
                   "is takeoff and landing.") if flight_fit_used else
                  "Takeoff and landing are estimated where the feet leave and return to the local floor line.") +
                 f" Timed with {camera_text}.",
             span=[0.0, round(T, 3)], pictures=["takeoff", "landing"]),
        tile("distance", "Horizontal distance", _num(v.get("flight_distance_cm")), "cm", "takeoff to landing",
             about=('distances',),
             what="How far you travelled across the picture while in the air.",
             how=f"Hip position at landing minus hip position at takeoff, converted with {scale_text}.",
             caveat="Only movement across the picture is seen.", span=[0.0, round(T, 3)], pictures=["landing"]),
        tile("feet_contact", "Foot contact left / right",
             " / ".join(f"{1000 * v[f'contact_{f}_s']:.0f}" if f"contact_{f}_s" in v else "–" for f in ("left", "right"))
             if feet_times else None, "ms", FEET_TEXT[ph.takeoff_feet], no_contact,
             about=('contact',),
             what="Ground contact of each foot before takeoff. A foot with “–” was lifted before takeoff (free leg) "
                  "or was already standing when the clip started.",
             caveat="Left and right are the model's guess and can be swapped in a side view. Push force per foot needs "
                    "the pressure insoles.", pictures=["plant", "takeoff"]),
        tile("arm_swing", "Arm swing", _num(v.get("arm_range_deg")), "°", "from backswing to takeoff",
             about=('angles',),
             what="How far the upper arm (camera side) swings from its rearmost point until takeoff.",
             how=(f"From {v['arm_min_deg']:.0f}° to {v['arm_max_deg']:.0f}° relative to the trunk "
                  "(0° hanging down, 90° horizontal in front, 180° overhead)." if "arm_min_deg" in v else "") + need_side,
             pictures=["lowest", "takeoff"]),
        tile("arm_takeoff", "Arms at takeoff", _num(v.get("arm_takeoff_deg")), "°", "90° horizontal, 180° overhead",
             about=('angles',),
             what="Where the upper arm is the moment you leave the ground. High arms at takeoff pull the body up.",
             how=need_side.strip(), pictures=["takeoff"]),
        tile("knee_min", "Deepest knee angle", _num(v.get("knee_min_deg")), "°", "180° is a straight leg",
             about=('angles',),
             what="The smallest knee angle (camera side) during the dip before the jump.",
             how=need_side.strip(), pictures=["lowest"]),
        tile("cm_depth", "Dip depth", _num(v.get("cm_depth_cm")), "cm", "how far the hips dropped",
             about=('distances',),
             what="How far the hips went down before the push, relative to their height just before the dip.",
             how=f"Measured in the picture and converted with {scale_text}.", pictures=["lowest"]),
        tile("hip_share", "Hip share of the push", _num(100 * v["hip_share"]) if "hip_share" in v else None, "%",
             "hip part of hip + knee extension",
             about=('angles',),
             what="How much of the leg extension from the lowest point to takeoff comes from the hip joint rather than the knee.",
             how=(f"Hip opened {v['hip_rom_deg']:.0f}°, knee opened {v['knee_rom_deg']:.0f}°." if "hip_rom_deg" in v
                  and math.isfinite(v["hip_rom_deg"]) and math.isfinite(v.get("knee_rom_deg", float("nan"))) else "") + need_side,
             pictures=["lowest", "takeoff"]),
        tile("time_to_takeoff", "Time to takeoff", _num(v.get("time_to_takeoff_s"), 2), "s", "first dip to leaving the ground",
             no_standing if approach else None,
             what="From the first downward movement of the hips until the feet leave the ground (standing jumps).",
             span=[rel(ev.t_start), 0.0] if not approach else None, pictures=["start", "takeoff"]),
        tile("rsi_mod", "RSImod", _num(v.get("rsi_mod"), 2), "m/s", "flight-time height ÷ time to takeoff",
             no_standing if approach else None,
             about=('flight',),
             what="Height estimated from the flight time, divided by time to takeoff, for jumps from standing.",
             how=(f"{v['jump_height_cm']:.1f} cm ÷ {v['time_to_takeoff_s']:.2f} s = {v['rsi_mod']:.2f} m/s."
                  if "rsi_mod" in v else "")),
    ]
    result["metrics"] = tiles

    # ---- every joint, both body sides ----
    side_view = v.get("side_view", 1.0) > 0.5
    far = OTHER_SIDE[va.side]
    result["joints"] = {
        "sides": {va.side: {"state": "camera side" if side_view else "seen from the front",
                            "visibility": _num(v.get(f"{va.side}_visibility"), 2)},
                  far: {"state": "far side, partly hidden: estimated by the model" if side_view else "seen from the front",
                        "visibility": _num(v.get(f"{far}_visibility"), 2)}},
        "note": ("Angles are measured in the picture. " + ("The far side is partly hidden behind the body; its values "
                 "are the model's estimate." if side_view else "From the front, knee and hip bend are hardly visible: "
                 "film from the side for these angles.")),
        "columns": ["Deepest", "At takeoff"],
        "rows": [{"label": label,
                  "left": [_deg(v.get(f"left_{a}")), _deg(v.get(f"left_{b}"))],
                  "right": [_deg(v.get(f"right_{a}")), _deg(v.get(f"right_{b}"))]}
                 for label, a, b in (("Hip", "hip_min_deg", "hip_takeoff_deg"), ("Knee", "knee_min_deg", "knee_takeoff_deg"),
                                     ("Ankle", "ankle_min_deg", "ankle_takeoff_deg"),
                                     ("Arm (backswing / takeoff)", "arm_min_deg", "arm_takeoff_deg"))],
    }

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

    # ---- jumper profile ----
    if va.profile:
        result["profile"] = {**va.profile, "position": round(50 + 50 * va.profile["index"]),
                             "note": "A rule of thumb from this one jump, not a validated test. It gets more "
                                     "meaningful over several jumps of the same type."}

    # ---- curves for the charts, time relative to takeoff ----
    sel = np.flatnonzero((pose.t >= t0 - 0.1) & (pose.t <= ev.t_landing + 0.5))
    ang, ang_far = va.angles, va.sides[far]
    curves = [
        {"key": "hip", "label": "Hip", "chart": "legs", "color": 1, "values": ang.angle["hip"][sel]},
        {"key": "knee", "label": "Knee", "chart": "legs", "color": 2, "values": ang.angle["knee"][sel]},
        {"key": "ankle", "label": "Ankle", "chart": "legs", "color": 3, "values": ang.angle["ankle"][sel]},
        {"key": "arm", "label": "Arm", "chart": "arm", "color": 4, "values": ang.angle["arm"][sel]},
    ]
    for c in list(curves):
        c["side"] = va.side
        curves.append({"key": c["key"] + "_far", "label": f"{c['label']} ({far})", "chart": c["chart"], "color": c["color"],
                       "side": far, "far": True, "values": ang_far.angle[c["key"]][sel]})
    charts = [
        {"key": "legs", "title": f"Leg joint angles ({va.side} = camera side)", "unit": "°",
         "note": "180° = straight. The shaded band is the flight."},
        {"key": "arm", "title": "Arm swing (upper arm relative to the trunk)", "unit": "°",
         "note": "0° = hanging down, 90° = horizontal in front, 180° = overhead, negative = behind the body."},
    ]
    if va.hip_height_cm is not None:
        curves.append({"key": "hip_height", "label": "Hip height", "chart": "height", "color": 1,
                       "values": va.hip_height_cm[sel]})
        charts.append({"key": "height", "title": "Hip height relative to the level before the dip", "unit": "cm",
                       "note": "Below zero is the dip before the jump."})
    series = {"t": [round(float(x - t_ref), 4) for x in pose.t[sel]], "charts": charts,
              "curves": [{**c, "values": [None if not math.isfinite(x) else round(float(x), 1) for x in c["values"]]}
                         for c in curves]}
    (folder / "series.json").write_text(json.dumps(series), encoding="utf-8")
    result["series_file"] = "series.json"

    # ---- key moments, with the measurements drawn in ----
    if keyframes and display in poses:
        shown = poses[display]
        same_picture = display == chosen          # lines are in pixels of the analysed stream
        lv = va.levels
        moments = []

        def add(key, name, t_abs, lines, joint_labels=None, **extra):
            if t_abs is not None and math.isfinite(t_abs):
                moments.append({"key": key, "name": name, "time": t_abs, "t_rel": round(t_abs - t_ref, 3),
                                "leg_side": va.leg_side or va.side,
                                "lines": [line for line in lines if line], "joint_labels": joint_labels or {}, **extra})

        level_lines = [(lv.get("ground_y"), "floor", C_FLOOR, "left")]
        if reach:
            level_lines += [(lv.get("standing_hand_y"), f"standing reach {reach['standing_reach_cm']:.0f} cm", C_HAND, "right"),
                            (lv.get("hand_peak_y"), f"jump reach +{reach['gain_cm']:.0f} cm ({point})", C_HAND, "right")]
        if "hip_rise_cm" in v:
            level_lines += [(lv.get("standing_hip_y"), "hips standing", C_HIPS, "left"),
                            (lv.get("hip_peak_y"), f"hips +{v['hip_rise_cm']:.0f} cm", C_HIPS, "left")]
        elif "hip_rise_flight_cm" in v:
            level_lines += [(lv.get("hip_takeoff_y"), "hips at takeoff", C_HIPS, "left"),
                            (lv.get("hip_peak_y"), f"hips +{v['hip_rise_flight_cm']:.0f} cm", C_HIPS, "left")]
        if "foot_clearance_cm" in v and ev.fit_used:
            level_lines.append((lv.get("feet_peak_y"), f"feet {v['foot_clearance_cm']:.0f} cm up", C_FEET, "right"))
        box = _crop_box(shown, t0 - 0.1, ev.t_landing + 0.2,
                        extra_y=tuple(y for y, *_ in level_lines) if same_picture else ())

        if va.stance and same_picture:
            st = va.stance
            st_box = _crop_box(shown, st["t0"], st["t1"], extra_y=(st["ground_y"], st["hand_y"]))
            add("reach", "Standing reach", st["t_best"],
                [f"Hand {va.reach['standing_reach_cm']:.0f} cm above the floor" if va.reach else "Standing reach"],
                box=st_box, draw=lambda image, b, st=st: draw_levels(image, [
                    (st["ground_y"], "floor", C_FLOOR, "left"), (st["hand_y"], "standing reach", C_HAND, "right")], b))
        if approach and math.isfinite(ph.t_plant):
            add("approach", "Approach", max(ph.t_plant - 0.4, float(shown.t[0])),
                [f"{v['approach_speed_ms']:.1f} m/s" if "approach_speed_ms" in v else "Coming in"])
            add("plant", "Plant", ph.t_plant, [f"First foot down, {1000 * v['ground_contact_s']:.0f} ms before takeoff"
                                               if "ground_contact_s" in v else "First foot down"])
        else:
            add("start", "Start", start, ["Standing still"])
        add("lowest", "Lowest point", ev.t_lowest if lowest_in_push else None,
            [f"Knee {_deg(v.get('knee_lowest_deg'))}, hip {_deg(v.get('hip_lowest_deg'))}",
             f"Hips {_num(v.get('cm_depth_cm'))} cm down" if _num(v.get("cm_depth_cm")) is not None else ""],
            {"knee": _deg(v.get("knee_lowest_deg")), "hip": _deg(v.get("hip_lowest_deg"))})
        add("takeoff", "Takeoff", ev.t_takeoff,
            [f"Knee {_deg(v.get('knee_takeoff_deg'))}, hip {_deg(v.get('hip_takeoff_deg'))}",
             f"Arms {_deg(v.get('arm_takeoff_deg'))}"],
            {"knee": _deg(v.get("knee_takeoff_deg")), "hip": _deg(v.get("hip_takeoff_deg")),
             "shoulder": _deg(v.get("arm_takeoff_deg"))})
        add("peak", "Peak", reach["t"] if reach else ev.t_peak,
            [f"{main['value']} cm ({main['text']})"],
            draw=(lambda image, b: draw_levels(image, level_lines, b)) if same_picture else None)
        hip_x = (shown.point("left_hip")[:, 0] + shown.point("right_hip")[:, 0]) / 2
        from app.analysis.angles import interp_at
        xa, xb = interp_at(shown.t, hip_x, ev.t_takeoff), interp_at(shown.t, hip_x, ev.t_landing)
        distance = v.get("flight_distance_cm")
        add("landing", "Landing", ev.t_landing,
            [f"{distance:.0f} cm from the takeoff spot" if distance is not None and math.isfinite(distance) else "",
             f"Knee {_deg(v.get('knee_landing_deg'))}"],
            draw=(lambda image, b: draw_span(image, xa, xb, lv.get("ground_landing_y", float("nan")), f"{distance:.0f} cm"))
            if same_picture and distance is not None and math.isfinite(distance) and distance >= 5 else None)
        # Drawn on the display stream, timed and measured by the analysis stream.
        result["keyframes"] = render_keyframes(folder, shown, moments, va.side, va.facing, box)

    # The athlete's own earlier jumps of the same type: was this one weak for them?
    own = own_history(folder, athlete.get("id"), ph.jump_type)
    v["own_jumps"] = float(len(own))
    if len(own) >= 3:
        v["own_avg_cm"], v["own_best_cm"] = float(np.mean(own)), float(max(own))
        v["vs_own_avg"] = v["jump_height_cm"] / v["own_avg_cm"] if v["own_avg_cm"] > 0 else float("nan")
        result["own"] = {"jumps": len(own), "average_cm": _num(v["own_avg_cm"], 1), "best_cm": _num(v["own_best_cm"], 1),
                         "this_cm": _num(v["jump_height_cm"], 1), "percent_of_average": _num(100 * v["vs_own_avg"]),
                         "note": "Flight-time height of this jump against this athlete's earlier jumps of the same type."}
    result["tip"] = choose_tip(v)
    result["training_tip"] = choose_training(v, result["tip"])
    (folder / "result.json").write_text(json.dumps(_clean(result), indent=2), encoding="utf-8")
    return result


def analyse_folder(folder: Path, settings, progress: Progress | None = None,
                   notify: Callable[[str], None] | None = None) -> dict:
    """Full analysis of a recorded clip, in stages so a first result appears quickly.

    0. Long clips only: a quick look at a few pictures per second to find the jump (and a
       standing reach). Only those parts are analysed carefully.
    1. Skeleton of the main stream (colour) -> complete first result.
    2. Skeleton of the high-speed stream, only around the flight -> refined jump height.
    The dashboard draws the skeleton over the video itself, from the stored pose files.
    `notify("result")` is called whenever a new result is ready.
    """
    names = stream_order(folder)
    model = settings.analysis.clip_model
    if not names:
        return build_result(folder, {}, settings)
    main = names[0]
    # The high-speed video may still be written while the first stage runs.
    recorded = list((read_meta(folder).get("streams") or {}).keys())
    extra = [n for n in dict.fromkeys(names[1:] + recorded) if n == "mono" and n != main]

    def stage(label: str, lo: float, hi: float):
        def on_frame(i, total):
            if progress and (i % 5 == 0 or i == total):
                progress(label, lo + (hi - lo) * i / total)
        return on_frame

    times = read_frame_times(folder / f"frames_{main}.csv") or []
    duration = times[-1] - times[0] if len(times) > 1 else 0.0
    windows = None
    begin = 0.0
    # The live skeleton recorded with the clip already tells where the jump is, if it covers
    # the clip well: then only that part is analysed, also in a short clip.
    coarse = None
    stored = folder / f"coarse_{main}.csv"
    if stored.exists() and (read_meta(folder).get("coarse") or {}).get(main, {}).get("model") == "live skeleton":
        live = PoseSeries.load(stored, stream=main)
        if len(live) >= 12 and live.t[-1] - live.t[0] >= 0.8 * duration and live.fps >= 5.0:
            coarse = live
    # A calibration clip is short and every part of it counts (standing tall, then reaching).
    whole = read_meta(folder).get("trigger") == "reach" and duration <= 14.0
    if not whole and (duration > LONG_CLIP_S or (coarse is not None and duration > BEFORE_JUMP_S + AFTER_JUMP_S + 1.0)):
        # Without a usable live skeleton: a quick look at a few pictures per second.
        if coarse is None:
            rate = (len(times) - 1) / duration
            step = max(1, int(round(rate / COARSE_RATE)))
            coarse = extract_stream_pose(folder, main, settings.analysis.live_model,
                                         stage("looking for the jump", 0.0, 0.25), step=step, coarse=True)
            begin = 0.25
        windows = find_clip_windows(coarse)
        if not windows and duration <= LONG_CLIP_S:
            windows = None           # short clip, nothing seen live: analyse all of it
        elif not windows and coarse.fps < COARSE_RATE - 1:
            # The live skeleton saw nothing; make sure with the proper quick look.
            rate = (len(times) - 1) / duration
            step = max(1, int(round(rate / COARSE_RATE)))
            coarse = extract_stream_pose(folder, main, settings.analysis.live_model,
                                         stage("looking for the jump", 0.0, 0.25), step=step, coarse=True)
            windows = find_clip_windows(coarse)
            begin = 0.25
        if windows is not None and not windows:
            # Nothing to look at closely: report what the quick look saw.
            coarse.save(folder / f"pose_{main}.csv")
            meta = read_meta(folder)
            meta.setdefault("pose", {})[main] = {**(meta.get("coarse") or {}).get(main, {}), "role": "full"}
            write_meta(folder, meta)
            result = build_result(folder, {main: coarse}, settings)
            if notify:
                notify("result")
            if progress:
                progress("done", 1.0)
            return result

    poses = {main: extract_stream_pose(folder, main, model, stage("finding the skeleton", begin, 0.50),
                                       windows=windows, role="full")}
    _read_depth(folder, main, poses[main])
    result = build_result(folder, poses, settings, refining=True)
    if notify:
        notify("result")

    # A closer look at the pictures that matter: top of the head and fingertips.
    spans = detail_spans(result)
    if spans:
        try:
            measure_details(folder, main, poses[main], spans, stage("measuring head and fingertips", 0.50, 0.58))
        except Exception as exc:               # the first result stands; say why the close-up is missing
            meta = read_meta(folder)
            meta["detail_error"] = f"{type(exc).__name__}: {exc}"
            write_meta(folder, meta)
        else:
            result = build_result(folder, poses, settings, refining=bool(extra))
            # The peak may have moved a little with the new numbers: look again there if needed.
            again = [span for span in detail_spans(result) if span not in spans]
            if again:
                try:
                    measure_details(folder, main, poses[main], again)
                    result = build_result(folder, poses, settings, refining=bool(extra))
                except Exception:
                    pass
            if notify:
                notify("result")

    for stream in list(extra):
        deadline = time.monotonic() + 45.0
        while not (folder / f"video_{stream}.mp4").exists() and time.monotonic() < deadline:
            time.sleep(0.2)
        if not (folder / f"video_{stream}.mp4").exists():
            extra.remove(stream)
    if extra and result.get("status") == "ok":
        t0, t1 = result["analysis"]["t_takeoff_abs"], result["analysis"]["t_landing_abs"]
        for stream in extra:
            label = f"refining with the {STREAM_LABEL.get(stream, stream)}"
            poses[stream] = extract_stream_pose(folder, stream, model, stage(label, 0.58, 0.92),
                                                window=(t0 - 0.20, t1 + 0.20))
    if extra or result.get("refining"):
        result = build_result(folder, poses, settings)
        if notify:
            notify("result")

    if progress:
        progress("done", 1.0)
    return result


def own_history(folder: Path, athlete_id: str | None, jump_type: str) -> list[float]:
    """Flight-time heights (cm) of the same athlete's earlier jumps of the same type.

    The flight-time height is used because every jump has it, obtained the same way.
    """
    from app.config import JUMPS_DIR

    if not athlete_id or not JUMPS_DIR.is_dir():
        return []
    heights = []
    for other in sorted(JUMPS_DIR.iterdir()):
        if other.name >= folder.name or not (other / "result.json").exists():
            continue
        try:
            stored = json.loads((other / "result.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if (stored.get("status") == "ok" and (stored.get("athlete") or {}).get("id") == athlete_id
                and (stored.get("jump") or {}).get("type") == jump_type):
            height = (stored.get("values") or {}).get("jump_height_cm")
            if isinstance(height, (int, float)) and math.isfinite(height):
                heights.append(float(height))
    return heights


def detail_spans(result: dict) -> list[tuple[float, float, int]]:
    """The parts of a clip the close-up models should look at: the standing reach (every
    second picture) and the top of the jump (every picture). Times on the clip's clock."""
    info = result.get("analysis") or {}
    spans = []
    stance = info.get("stance_abs")
    if stance:
        spans.append((round(float(stance[0]), 3), round(min(float(stance[1]), float(stance[0]) + 2.5), 3), 2))
    upright = info.get("upright_abs")
    if upright:
        spans.append((round(float(upright[0]), 3), round(min(float(upright[1]), float(upright[0]) + 2.0), 3), 2))
    peak = info.get("t_hand_peak_abs")
    if result.get("status") == "ok" and peak is not None and (result.get("athlete") or {}).get("body_height_m"):
        spans.append((round(float(peak) - 0.14, 3), round(float(peak) + 0.14, 3), 1))
    return spans


def _read_depth(folder: Path, stream: str, pose: PoseSeries) -> None:
    """Take the athlete's distance out of the depth pictures of this clip, if it has any."""
    meta = read_meta(folder)
    if not (meta.get("camera") or {}).get("depth_frames"):
        return
    deadline = time.monotonic() + 30.0          # the depth pictures are written in the background
    while not (folder / DEPTH_FILE).exists() and time.monotonic() < deadline:
        time.sleep(0.2)
    try:
        athlete_distance(folder, stream, pose)
    except Exception as exc:
        meta["depth_error"] = f"{type(exc).__name__}: {exc}"
        write_meta(folder, meta)


def reanalyse_folder(folder: Path, settings) -> dict:
    """Recompute the result from the stored skeletons (no pose model, fast)."""
    return build_result(folder, load_folder_pose(folder), settings)
