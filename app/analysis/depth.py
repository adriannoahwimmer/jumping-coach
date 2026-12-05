"""The athlete's distance from the camera, from the depth pictures of the OAK-D Lite.

The camera has two small cameras side by side. From the shift between their two pictures
it computes, for every pixel, how far away the surface is (a "depth picture", in
millimetres, already laid over the colour picture by the camera). Here only one number
per depth picture is taken from it: the distance of the athlete's trunk.

    pixels per metre at the athlete = focal length in pixels / distance in metres

That is what the depth camera adds: the picture scale at the athlete at every moment,
also while they run towards the camera, without using the body as the ruler.

Stored per clip:
  depth.npz            the depth pictures (local only, large)
  depth_<stream>.csv   time and distance of the athlete per depth picture (small; with it
                       everything can be replayed without the depth pictures)

Simplifications: the distance is that of the trunk (shoulders to hips); hands and feet are
taken to be equally far away. The OAK-D Lite measures distance by stereo vision without
its own light: at 4 m a reading is good to a few percent, less on plain dark clothes.
"""
from __future__ import annotations

import csv
from pathlib import Path

import numpy as np

from app.analysis.pose import IDX, PoseSeries

DEPTH_FILE = "depth.npz"
MIN_MM, MAX_MM = 400, 15000


def save_depth(folder: Path, times: list[float], pictures: list[np.ndarray]) -> None:
    """Write the depth pictures of a clip (same orientation as the stored video)."""
    tmp = folder / ("tmp_" + DEPTH_FILE)
    with tmp.open("wb") as fh:
        np.savez_compressed(fh, t=np.asarray(times, np.float64), mm=np.stack(pictures).astype(np.uint16))
    tmp.replace(folder / DEPTH_FILE)


def trunk_distance(mm: np.ndarray, xy: np.ndarray, width: int, height: int) -> tuple[float, int]:
    """Distance of the trunk in one depth picture (metres) and how many pixels it rests on.

    Pixels are read along the middle line of the trunk (between the shoulders down to
    between the hips). Readings far from their own median (the wall seen past the athlete,
    holes) are dropped before the median is taken again.
    """
    pts = xy[[IDX[n] for n in ("left_shoulder", "right_shoulder", "left_hip", "right_hip")]]
    if not np.isfinite(pts).all():
        return float("nan"), 0
    h, w = mm.shape[:2]
    top, bottom = (pts[0] + pts[1]) / 2, (pts[2] + pts[3]) / 2
    length = float(np.linalg.norm(bottom - top))
    if length < 8:
        return float("nan"), 0
    half = max(1, int(round(0.10 * length * w / max(width, 1))))
    values = []
    for f in np.linspace(0.12, 0.88, 12):
        x, y = top + f * (bottom - top)
        cx, cy = int(round(x * w / width)), int(round(y * h / height))
        if 0 <= cx < w and 0 <= cy < h:
            values.append(mm[max(cy - half, 0):cy + half + 1, max(cx - half, 0):cx + half + 1].ravel())
    if not values:
        return float("nan"), 0
    values = np.concatenate(values).astype(np.float64)
    values = values[(values >= MIN_MM) & (values <= MAX_MM)]
    if len(values) < 12:
        return float("nan"), int(len(values))
    middle = np.median(values)
    values = values[np.abs(values - middle) <= 0.2 * middle]
    if len(values) < 12:
        return float("nan"), int(len(values))
    return float(np.median(values)) / 1000.0, int(len(values))


def athlete_distance(folder: Path, stream: str, pose: PoseSeries) -> dict | None:
    """Distance of the athlete in every depth picture of a clip; stored as depth_<stream>.csv."""
    path = folder / DEPTH_FILE
    if not path.exists() or len(pose) == 0:
        return None
    try:
        with np.load(path) as data:
            times, pictures = data["t"], data["mm"]
    except (OSError, ValueError, KeyError):
        return None
    step = 1.0 / (pose.fps or 30.0)
    rows = []
    for time, mm in zip(times, pictures):
        k = int(np.argmin(np.abs(pose.t - time)))
        if abs(float(pose.t[k]) - time) > step or not pose.valid[k]:
            continue
        z, n = trunk_distance(mm, pose.xy[k], pose.width, pose.height)
        rows.append((float(time), z, n))
    with (folder / f"depth_{stream}.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["t", "z_m", "pixels"])
        for time, z, n in rows:
            writer.writerow([f"{time:.6f}", "" if not np.isfinite(z) else f"{z:.4f}", n])
    return load_distance(folder, stream)


def load_distance(folder: Path, stream: str) -> dict | None:
    """{"t": times, "z": distances in metres (NaN where not seen)} or None."""
    path = folder / f"depth_{stream}.csv"
    if not path.exists():
        return None
    times, zs = [], []
    with path.open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            times.append(float(row["t"]))
            zs.append(float(row["z_m"]) if row["z_m"] else float("nan"))
    if len(times) < 3:
        return None
    return {"t": np.asarray(times), "z": np.asarray(zs)}
