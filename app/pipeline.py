"""Turning a recorded clip into results.

A jump folder holds, per camera stream, `video_<stream>.mp4` + `frames_<stream>.csv`.
Processing adds:
  pose_<stream>.csv       skeleton of every frame
  detail_<stream>.json    top of the head and fingertips in the pictures that matter
  key_<moment>.jpg        key moments with joint angles and measured heights drawn in
  series.json             joint angle curves for the charts
  result.json             the two jump heights, joint angles and quality remarks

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

from app.analysis.detail import load_detail, measure_details
from app.analysis.overlay import contact_sheet, draw_skeleton, put_label, to_bgr
from app.analysis.pose import IDX, PoseSeries
from app.analysis.video_events import G, measure_flight
from app.analysis.video_metrics import VideoAnalysis, analyse_pose, flag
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
C_FLOOR, C_HAND, C_FEET = (205, 205, 205), (5, 142, 210), (136, 168, 0)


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


ABOUT_LABEL = {"reach": "Height at the hand", "flight": "Flight time", "angles": "Joint angles", "all": "Whole jump"}
HEIGHT_NAME = {"reach": "the jump height at the hand", "flight": "the jump height from the flight time"}
SCALE_TEXT = {
    "standing reach": "the athlete measured standing in this clip",
    "profile": "the standing measurement stored in the athlete's profile",
    "body height": "the entered body height and average body proportions",
    "gravity": "gravity during the flight (no body height entered)",
    "assumed": "an assumed body height of 1.75 m",
}
SIDE_NAME = {"left": "Left", "right": "Right"}
JOINT_NAME = {"hip": "Hip", "knee": "Knee", "ankle": "Ankle", "arm": "Arm swing"}


def _calibration_of(stance: dict, body_height_m: float | None, tape_reach_m: float | None = None) -> dict:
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
            "standing_reach_cm": None if ref_m is None else round(100 * stance["reach_ratio"] * ref_m, 1),
            "standing_touch_cm": None if ref_m is None or tip is None else round(100 * tip * ref_m, 1)}


REF_TEXT = {"head": "the top of your head, found by the head model, which is your entered body height",
            "eyes": "your eyes, which are at 93.6 % of the entered body height (a standard body proportion; the top "
                    "of the head was not found in this clip)"}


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
    headroom = v.get("headroom_cm")
    flags = list(va.flags)
    for f in flags:
        f["topic"] = ABOUT_LABEL.get(f["about"][0], "") if f.get("about") else ""
        f["counts"] = f["level"] != "info"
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
                    "set to that height." if by_tape else
                    "Measured against your own body. The ruler in the picture is the distance from the floor to "
                    f"{REF_TEXT[stance['ref_kind']]}. The hand is {stance['reach_ratio']:.2f} times as high as that."),
            "caveat": ("Stand still, heels on the floor, arm fully stretched, as at the wall when you measured."
                       if by_tape else
                       "Without a tape measurement this is good to about ±5 cm: on 15 calibrations of 5 people it was "
                       "0.5 cm low on average, single ones up to 10 cm off. It relies on the entered body height and on "
                       "a standard body proportion. Enter a tape-measured standing reach in the profile to make it exact."),
            "pictures": ["reach"],
        } if cm else None,
    }
    result["calibration"] = {"standing_reach_cm": _num(cm, 1), "knuckles_cm": _num(knuckles, 1), "touch_cm": _num(touch, 1),
                             "ruler": va.notes.get("ref_kind", stance["ref_kind"]),
                             "camera_touch_cm": _num(v.get("camera_touch_cm"), 1), "tape_cm": tape_cm,
                             "headroom_cm": _num(headroom), "hand": stance.get("hand"),
                             "held_s": round(stance["t1"] - stance["t0"], 2)}
    result["quality"] = {"confidence": va.confidence, "of": "the standing reach",
                         "reasons": [f["text"] for f in flags if f["counts"]], "flags": flags}
    result["reach"] = {"source": "this clip", "standing_reach_cm": _num(cm, 1),
                       "calibration": _calibration_of(stance, body_height, tape_m)}
    upright = stance.get("upright")
    result["analysis"] = {"stance_abs": [stance["t0"], stance["t1"]], "hand": stance.get("hand"),
                          "upright_abs": [upright["t0"], upright["t1"]] if upright else None,
                          "px_per_m": va.px_per_m, "scale_source": va.scale_source}
    result["events"] = {"reach": 0.0}
    if keyframes and display in poses and poses[display].stream == va.stream:
        pose = poses[display]
        top = stance["tip_y"] if stance.get("tip_y") is not None else stance["hand_y"]
        box = _crop_box(pose, stance["t0"], stance["t1"], extra_y=(stance["ground_y"], top))
        label = "standing reach" + (f" {cm:.0f} cm" if cm else "")

        def draw(image, b):
            lines = [(stance["ground_y"], "floor", C_FLOOR, "left")]
            if stance.get("head_y") is not None and not stance.get("upright"):
                lines.append((stance["head_y"], "top of the head" + (f" {100 * body_height:.0f} cm" if body_height else ""),
                              C_FEET, "left"))
            if stance.get("tip_y") is not None:
                lines.append((stance["hand_y"], "knuckles", C_FLOOR, "right"))
            lines.append((top, label, C_HAND, "right"))
            draw_levels(image, lines, b)

        moments = [{"key": "reach", "name": "Standing reach", "time": stance["t_best"], "t_rel": 0.0,
                    "lines": [(f"{'Fingertips' if touch else 'Hand'} {cm:.0f} cm above the floor" if cm
                               else "Enter the body height for centimetres"),
                              ("Ruler: your tape measurement" if by_tape else
                               f"Ruler: floor to {'top of the head' if stance['ref_kind'] == 'head' else 'eyes'}"
                               + (", taken while standing tall" if stance.get("upright") else ", taken while reaching"))],
                    "box": box, "draw": draw}]
        if upright and stance.get("head_y") is not None:
            # The moment the head model measured: standing tall, arms down.
            up_box = _crop_box(pose, upright["t0"], upright["t1"], extra_y=(upright["ground_y"], stance["head_y"]))
            moments.insert(0, {"key": "tall", "name": "Standing tall", "time": (upright["t0"] + upright["t1"]) / 2,
                               "t_rel": round((upright["t0"] + upright["t1"]) / 2 - stance["t_best"], 3),
                               "lines": ["Top of the head found by the head model"
                                         + (f": {100 * body_height:.0f} cm (your body height)" if body_height else "")],
                               "box": up_box, "draw": lambda image, b: draw_levels(image, [
                                   (upright["ground_y"], "floor", C_FLOOR, "left"),
                                   (stance["head_y"], "top of the head", C_FEET, "left")], b)})
        result["keyframes"] = render_keyframes(folder, pose, moments, va.side, va.facing, box)
    (folder / "result.json").write_text(json.dumps(_clean(result), indent=2), encoding="utf-8")
    return result


def _both(v: dict, key: str) -> str:
    """'L 95° · R 97°' for a joint value of both body sides."""
    return f"L {_deg(v.get(f'left_{key}'))} · R {_deg(v.get(f'right_{key}'))}"


def build_result(folder: Path, poses: dict[str, PoseSeries], settings, keyframes: bool = True,
                 refining: bool = False) -> dict:
    """Heights, joint angles, chart curves and key frames from the stored skeletons."""
    meta = read_meta(folder)
    athlete = meta.get("athlete") if isinstance(meta.get("athlete"), dict) else {}
    body_height = athlete.get("body_height_m")
    calibration = athlete.get("reach")
    tape_m = athlete["reach_tape_cm"] / 100.0 if athlete.get("reach_tape_cm") else None
    if not poses:
        result = {"status": "no_person", "message": "No video was found for this jump."}
        (folder / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        return result

    roles = {name: (meta.get("pose") or {}).get(name, {}).get("role", "full") for name in poses}
    full = {name: pose for name, pose in poses.items() if roles[name] == "full"} or poses
    analyses = {name: analyse_pose(one, body_height, calibration, detail=load_detail(folder, name), tape_reach_m=tape_m)
                for name, one in full.items()}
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
        (folder / "result.json").write_text(json.dumps(_clean(result), indent=2), encoding="utf-8")
        return result

    v = dict(va.values)
    flags = list(va.flags)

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
            measured_with, measured_fps = name, poses[name].fps
            flight_fit_used = flight.fit_used
            flags = [f for f in flags if f["key"] != "fps" and not (f["key"] == "fit" and flight.fit_used)]
        else:
            cross = {"stream": name, "label": STREAM_LABEL.get(name, name),
                     "jump_height_cm": _num(fast_height, 1), "flight_time_ms": _num(1000 * flight.flight_time)}
        break

    T = v["flight_time_s"]
    reach = va.reach if (va.reach and va.reach.get("usable")) else None
    camera_text = f"the {STREAM_LABEL.get(measured_with, measured_with)} at {measured_fps:.0f} pictures per second"
    scale_text = SCALE_TEXT.get(va.scale_source, va.scale_source)
    rel = lambda x: None if x is None or not math.isfinite(x) else round(float(x - t_ref), 3)   # noqa: E731

    def careful(key: str) -> list[str]:
        """Warnings about one of the two heights."""
        return [f["text"] for f in flags if f["level"] != "info" and (key in f["about"] or "all" in f["about"])]

    def confidence(key: str) -> str:
        n = len(careful(key))
        return "low" if n >= 2 else "medium" if n else "high"

    # ---- the two jump heights ----
    no_reach = None if reach else (
        "the hand left the picture at the top: move the camera back or turn it upright" if va.reach and va.reach["cut_off"] else
        "the height at the hand did not fit the rise of the body (picture scale off for this jump)"
        if va.reach and va.reach.get("implausible") else
        "the arm was not stretched at the top as in the standing reach" if va.reach and va.reach.get("arm_not_stretched") else
        "no hand was raised above the head in this jump" if va.reach else
        "this athlete has no standing reach yet: do the calibration first, or film the standing reach in the same video"
        if body_height else
        "no athlete with a body height was chosen for this jump")
    tips = bool(reach) and reach["point"] == "fingertips"
    point = "fingertips" if tips else "hand"
    flight_entry = {
        "key": "flight", "label": "From flight time", "value": _num(v["jump_height_cm"], 1), "unit": "cm",
        "text": f"{1000 * T:.0f} ms in the air", "confidence": confidence("flight"), "careful": careful("flight"),
        "explain": {
            "what": "Once the feet have left the ground only gravity acts, so the time in the air fixes how far the body "
                    "went up: it rises for half of that time and falls for the other half, and a falling body covers "
                    "½ × 9.81 m/s² × time². Jump mats work the same way.",
            "how": f"In the air for {1000 * T:.0f} ms, so falling for {500 * T:.0f} ms: ½ × 9.81 × {T / 2:.3f}² = "
                   f"{v['jump_height_cm']:.1f} cm. "
                   + ("A parabola is fitted to the lowest point of the feet during the flight; where it meets the floor "
                      "line is takeoff and landing. " if flight_fit_used else
                      "Takeoff and landing are where the feet leave and return to the floor line. ")
                   + f"Timed with {camera_text}.",
            "caveat": "This is the rise after the feet leave the ground, so it leaves out the stretch onto the toes and "
                      "the arm, and is smaller than the height at the hand. It is only right if you land as stretched as "
                      "you took off: pulled-up legs or bent knees keep you in the air longer and make it too large.",
            "span": [0.0, round(T, 3)], "pictures": ["takeoff", "peak", "landing"],
        }}
    if reach:
        reach_entry = {
            "key": "reach", "label": "At the fingertips" if tips else "At the hand", "value": _num(reach["gain_cm"], 1),
            "unit": "cm", "text": f"{point} above your standing reach",
            "confidence": confidence("reach"), "careful": careful("reach"),
            "explain": {
                "what": "How much higher your hand gets in the jump than when you stand flat and reach up. "
                        "It is measured as a distance in the picture, like a mark on the wall or a Vertec.",
                "how": f"{point.capitalize()} at the top {reach['jump_reach_cm']:.0f} cm above the floor, standing reach "
                       f"{reach['standing_reach_cm']:.0f} cm (from "
                       f"{'this video' if reach['source'] == 'this clip' else 'the calibration in the profile'}) → "
                       f"{reach['gain_cm']:.1f} cm. Pixels become centimetres through {scale_text}.",
                "caveat": f"About ±{reach['accuracy_cm']:.0f} cm. "
                          + ("Both heights are fingertip heights, found by the hand model in the calibration picture and "
                             "at the top of the jump." if tips else
                             "The hand is followed at the knuckles (the fingertips were not found in both pictures), so "
                             "both heights are about 9 cm below a fingertip measurement; their difference is not affected.")
                          + " Jump at the same distance from the camera as in the calibration, across the picture, and "
                            "stretch the arm fully at the top.",
                "span": [rel(reach["t"]), rel(reach["t"])], "pictures": (["reach"] if va.stance else []) + ["peak"],
            }}
    else:
        reach_entry = {"key": "reach", "label": "At the hand", "value": None, "unit": "cm",
                       "text": "hand above your standing reach", "reason": no_reach[:1].upper() + no_reach[1:] + "."}
    heights = [reach_entry, flight_entry]
    if reach and reach.get("touch_cm") is not None:
        heights.append({"key": "touch", "label": "Highest point touched", "value": _num(reach["touch_cm"]), "unit": "cm",
                        "text": "fingertips above the floor at the top of the jump",
                        "explain": {"what": "The highest point your fingertips reached: what you could touch on a wall, "
                                            "a rim or a Vertec.",
                                    "how": ("Fingertips found by the hand model at the top of the jump." if tips else
                                            "Your standing fingertip reach from the calibration plus the rise of the hand "
                                            "in this jump (the fingertips were not found at the top of this jump)."),
                                    "pictures": ["peak"]}})
    if cross:
        heights.append({"key": "cross", "label": f"Flight time, {cross['label']}", "value": cross["jump_height_cm"],
                        "unit": "cm", "text": "second camera, same method",
                        "explain": {"what": "A cross-check: the same flight-time height, timed with the other camera. "
                                            "The closer the two values, the more the timing can be trusted."}})
    result["heights"] = heights
    main = reach_entry if reach else flight_entry
    result["headline"] = {"key": main["key"], "label": "Jump height", "sub": main["text"], "value": main["value"],
                          "unit": "cm", "explain": main["explain"], "measured": main["key"] == "reach"}

    # ---- how far to trust the jump height ----
    for f in flags:
        f["topic"] = ABOUT_LABEL.get(f["about"][0], "") if f.get("about") else ""
        f["counts"] = f["level"] != "info"
    result["quality"] = {"confidence": confidence(main["key"]), "of": HEIGHT_NAME[main["key"]],
                         "reasons": careful(main["key"]), "flags": flags}
    if va.reach:
        result["reach"] = {"source": va.reach["source"], "standing_reach_cm": _num(va.reach["standing_reach_cm"], 1),
                           "usable": bool(va.reach.get("usable")), "point": va.reach["point"],
                           "touch_cm": _num(va.reach.get("touch_cm"), 1)}
        if va.stance:
            result["reach"]["calibration"] = _calibration_of(va.stance, body_height, tape_m)
    result["streams"]["flight"] = measured_with
    result["cross_check"] = cross
    result["events"] = {k: (getattr(ev, f"t_{k}") - t_ref if math.isfinite(getattr(ev, f"t_{k}")) else None)
                        for k in ("start", "lowest", "takeoff", "peak", "landing")}
    result["values"] = v
    result["analysis"] = {"t_takeoff_abs": ev.t_takeoff, "t_landing_abs": ev.t_landing,
                          "side": va.side, "facing": "right" if va.facing > 0 else "left",
                          "px_per_m": va.px_per_m, "scale_source": va.scale_source,
                          "t_hand_peak_abs": va.levels.get("t_hand_peak"),
                          "stance_abs": [va.stance["t0"], va.stance["t1"]] if va.stance else None,
                          "upright_abs": ([va.stance["upright"]["t0"], va.stance["upright"]["t1"]]
                                          if va.stance and va.stance.get("upright") else None),
                          "fit_r2": ev.fit_r2, "fit_used": ev.fit_used,
                          "hip_confirmed": ev.hip_confirmed,
                          "flight_time_cross_s": ev.flight_time_cross}

    # ---- the part of the clip that is shown: from the start of the dip to after landing ----
    t0 = max(va.dip_start - 0.6, float(pose.t[0]))
    t1 = min(ev.t_landing + 0.45, float(pose.t[-1]))
    result["view"] = {"t0": rel(t0), "t1": rel(t1)}

    # ---- joint angles, both body sides ----
    side_view = v.get("side_view", 1.0) > 0.5
    far = OTHER_SIDE[va.side]
    side_state = {va.side: "camera side" if side_view else "seen from the front",
                  far: "far side, partly hidden: estimated by the model" if side_view else "seen from the front"}
    rows = []
    for joint in ("hip", "knee", "ankle"):
        rows.append({"label": JOINT_NAME[joint], "key": joint,
                     "left": [_deg(v.get(f"left_{joint}_min_deg")), _deg(v.get(f"left_{joint}_takeoff_deg"))],
                     "right": [_deg(v.get(f"right_{joint}_min_deg")), _deg(v.get(f"right_{joint}_takeoff_deg"))]})
    result["joints"] = {
        "sides": {s: {"state": side_state[s], "visibility": _num(v.get(f"{s}_visibility"), 2)} for s in ("left", "right")},
        "note": ("Angles are measured in the picture. 180° is a straight joint. " + (
            f"The {far} side is partly hidden behind the body; its values are the model's estimate."
            if side_view else "From the front, knee and hip bend are hardly visible: film from the side for these angles.")),
        "columns": ["Deepest in the dip", "At takeoff"],
        "rows": rows,
        "arm": {s: {"backswing": _deg(v.get(f"{s}_arm_min_deg")), "takeoff": _deg(v.get(f"{s}_arm_takeoff_deg")),
                    "range": _deg(v.get(f"{s}_arm_range_deg"))} for s in ("left", "right")},
        "arm_note": "Upper arm against the trunk: 0° hanging down, 90° horizontal in front, 180° overhead, "
                    "negative = behind the body. The swing is measured from the rearmost point (backswing) to takeoff.",
    }

    # ---- curves for the charts, time relative to takeoff: each joint, left and right ----
    sel = np.flatnonzero((pose.t >= t0 - 0.1) & (pose.t <= ev.t_landing + 0.5))
    curves, charts = [], []
    for joint in ("hip", "knee", "ankle", "arm"):
        charts.append({"key": joint, "title": f"{JOINT_NAME[joint]} angle" if joint != "arm" else
                       "Arm swing (upper arm against the trunk)", "unit": "°",
                       "note": ("180° = straight. " if joint != "arm" else
                                "0° = hanging down, 90° = horizontal in front, 180° = overhead, negative = behind. ")
                               + "The shaded band is the flight."})
        for s in ("left", "right"):
            curves.append({"key": f"{joint}_{s}", "label": f"{SIDE_NAME[s]}" + (" (camera side)" if s == va.side else ""),
                           "chart": joint, "color": 1 if s == "left" else 2, "side": s, "far": s == far,
                           "values": va.sides[s].angle[joint][sel]})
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
                                "leg_side": va.side,
                                "lines": [line for line in lines if line], "joint_labels": joint_labels or {}, **extra})

        level_lines = [(lv.get("ground_y"), "floor", C_FLOOR, "left")]
        if reach:
            level_lines += [(lv.get("standing_hand_y"), f"standing reach {reach['standing_reach_cm']:.0f} cm", C_HAND, "right"),
                            (lv.get("hand_peak_y"), f"jump reach +{reach['gain_cm']:.0f} cm ({point})", C_HAND, "right")]
        box = _crop_box(shown, t0 - 0.1, ev.t_landing + 0.2,
                        extra_y=tuple(y for y, *_ in level_lines) if same_picture else ())

        if va.stance and same_picture:
            st = va.stance
            st_box = _crop_box(shown, st["t0"], st["t1"], extra_y=(st["ground_y"], st["hand_y"]))
            add("reach", "Standing reach", st["t_best"],
                [f"Hand {va.reach['standing_reach_cm']:.0f} cm above the floor" if va.reach else "Standing reach"],
                box=st_box, draw=lambda image, b, st=st: draw_levels(image, [
                    (st["ground_y"], "floor", C_FLOOR, "left"), (st["hand_y"], "standing reach", C_HAND, "right")], b))
        add("start", "Start of the dip", va.dip_start, ["Before the dip"])
        lowest_in_push = math.isfinite(ev.t_lowest) and ev.t_lowest < ev.t_takeoff
        add("lowest", "Lowest point", ev.t_lowest if lowest_in_push else None,
            [f"Knee {_both(v, 'knee_lowest_deg')}", f"Hip {_both(v, 'hip_lowest_deg')}",
             f"Ankle {_both(v, 'ankle_lowest_deg')}"],
            {"knee": _deg(v.get(f"{va.side}_knee_lowest_deg")), "hip": _deg(v.get(f"{va.side}_hip_lowest_deg"))})
        add("takeoff", "Takeoff", ev.t_takeoff,
            [f"Knee {_both(v, 'knee_takeoff_deg')}", f"Hip {_both(v, 'hip_takeoff_deg')}",
             f"Arms {_both(v, 'arm_takeoff_deg')}"],
            {"knee": _deg(v.get(f"{va.side}_knee_takeoff_deg")), "hip": _deg(v.get(f"{va.side}_hip_takeoff_deg")),
             "shoulder": _deg(v.get(f"{va.side}_arm_takeoff_deg"))})
        add("peak", "Peak", reach["t"] if reach else ev.t_peak,
            [f"{reach_entry['value']} cm {reach_entry['text']}" if reach else "",
             f"{flight_entry['value']} cm from the flight time"],
            draw=(lambda image, b: draw_levels(image, level_lines, b)) if same_picture else None)
        add("landing", "Landing", ev.t_landing, [f"Knee {_deg(v.get('knee_landing_deg'))} ({va.side})",
                                                 f"{1000 * T:.0f} ms after takeoff"])
        # Drawn on the display stream, timed and measured by the analysis stream.
        result["keyframes"] = render_keyframes(folder, shown, moments, va.side, va.facing, box)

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


def reanalyse_folder(folder: Path, settings) -> dict:
    """Recompute the result from the stored skeletons (no pose model, fast)."""
    return build_result(folder, load_folder_pose(folder), settings)
