"""Joint angles from a side-view skeleton.

All angles are measured in the image plane, which for a proper side view is the plane the
jump happens in.

  knee   angle at the knee between thigh and shank       180° = straight leg
  hip    angle at the hip between trunk and thigh        180° = fully extended
  ankle  angle at the ankle between shank and foot       about 100° standing, 140° pointed
  arm    upper arm relative to the trunk                 0° hanging down, 90° horizontal in
                                                         front, 180° overhead, negative = behind
  trunk  lean of the trunk from vertical                 0° upright, positive = leaning forward
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from scipy.signal import savgol_filter

from app.analysis.pose import IDX, PoseSeries

SIDE_LANDMARKS = ("shoulder", "elbow", "wrist", "hip", "knee", "ankle", "heel", "foot_index")
ANGLE_NAMES = ("hip", "knee", "ankle", "arm", "trunk")


def fill_gaps(x: np.ndarray, max_gap: int) -> np.ndarray:
    """Linearly interpolate runs of NaN that are at most `max_gap` samples long."""
    x = np.asarray(x, dtype=float).copy()
    nan = np.isnan(x)
    if not nan.any() or nan.all():
        return x
    idx = np.arange(len(x))
    filled = np.interp(idx, idx[~nan], x[~nan])
    # Keep long gaps (and leading/trailing gaps) as NaN.
    start = None
    for i in range(len(x) + 1):
        if i < len(x) and nan[i]:
            if start is None:
                start = i
        elif start is not None:
            length = i - start
            if length <= max_gap and start > 0 and i < len(x):
                x[start:i] = filled[start:i]
            start = None
    return x


def smooth(x: np.ndarray, fps: float, window_s: float = 0.09, poly: int = 3, deriv: int = 0) -> np.ndarray:
    """Savitzky-Golay smoothing (or smoothed derivative per second) that tolerates NaN."""
    x = np.asarray(x, dtype=float)
    window = max(int(round(window_s * fps)) | 1, 3)   # odd, at least 3
    poly = min(poly, window - 1)
    if len(x) < window:
        return np.full_like(x, np.nan) if deriv else x.copy()
    nan = np.isnan(x)
    if nan.all():
        return x.copy()
    idx = np.arange(len(x))
    filled = np.interp(idx, idx[~nan], x[~nan])
    out = savgol_filter(filled, window, poly, deriv=deriv, delta=1.0 / fps)
    # Do not trust values next to missing data.
    if nan.any():
        spoiled = np.convolve(nan.astype(float), np.ones(window), mode="same") > 0
        out[spoiled] = np.nan
    return out


def joint_angle(a: np.ndarray, b: np.ndarray, c: np.ndarray) -> np.ndarray:
    """Angle at b (degrees) between the segments b-a and b-c. Inputs are (N, 2)."""
    v1, v2 = a - b, c - b
    dot = (v1 * v2).sum(axis=1)
    cross = v1[:, 0] * v2[:, 1] - v1[:, 1] * v2[:, 0]
    return np.degrees(np.arctan2(np.abs(cross), dot))


def choose_side(pose: PoseSeries, sel: np.ndarray | None = None) -> str:
    """The side of the body that faces the camera ("left" or "right").

    `sel` (a mask over the samples) restricts the decision to a part of the clip, for
    example the jump itself: before and after it the athlete may walk the other way.
    """
    use = pose.valid if sel is None else (pose.valid & sel)
    if not use.any():
        use = pose.valid
    scores = {}
    for side in ("left", "right"):
        cols = [IDX[f"{side}_{name}"] for name in SIDE_LANDMARKS]
        vis = pose.vis[use][:, cols]
        scores[side] = float(vis.mean()) if vis.size else 0.0
    if abs(scores["left"] - scores["right"]) < 0.03 and use.any():
        # Visibility cannot decide: the side closer to the camera has the smaller z.
        z = {side: float(np.nanmean(pose.z[use][:, [IDX[f"{side}_hip"], IDX[f"{side}_shoulder"]]]))
             for side in ("left", "right")}
        return "left" if z["left"] <= z["right"] else "right"
    return "left" if scores["left"] >= scores["right"] else "right"


def side_visibility(pose: PoseSeries, side: str, sel: np.ndarray | None = None) -> float:
    """How well the model saw one body side (0..1). The side away from the camera is
    partly hidden and partly guessed by the model."""
    use = pose.valid if sel is None else (pose.valid & sel)
    cols = [IDX[f"{side}_{name}"] for name in SIDE_LANDMARKS]
    vis = pose.vis[use][:, cols]
    return float(vis.mean()) if vis.size else 0.0


def facing_direction(pose: PoseSeries, side: str) -> int:
    """+1 when the athlete faces the right edge of the picture, -1 when facing left."""
    toe = pose.point(f"{side}_foot_index")[:, 0]
    heel = pose.point(f"{side}_heel")[:, 0]
    d = toe - heel
    d = d[np.isfinite(d)]
    if len(d) and abs(np.median(d)) > 1e-6:
        return 1 if np.median(d) > 0 else -1
    nose = pose.point("nose")[:, 0]
    mid = (pose.point("left_shoulder")[:, 0] + pose.point("right_shoulder")[:, 0]) / 2
    d = (nose - mid)[np.isfinite(nose - mid)]
    return 1 if len(d) == 0 or np.median(d) >= 0 else -1


@dataclass
class AngleSeries:
    t: np.ndarray
    fps: float
    side: str
    facing: int
    angle: dict[str, np.ndarray] = field(default_factory=dict)     # degrees, smoothed
    velocity: dict[str, np.ndarray] = field(default_factory=dict)  # degrees per second

    def at(self, name: str, time: float) -> float:
        return interp_at(self.t, self.angle[name], time)


def interp_at(t: np.ndarray, x: np.ndarray, time: float) -> float:
    """Value of a series at a time, linearly interpolated; NaN outside or next to gaps."""
    if len(t) == 0 or not (t[0] <= time <= t[-1]):
        return float("nan")
    i = int(np.searchsorted(t, time))
    if i == 0:
        return float(x[0])
    t0, t1 = t[i - 1], t[i]
    w = 0.0 if t1 == t0 else (time - t0) / (t1 - t0)
    return float((1 - w) * x[i - 1] + w * x[i])


def compute_angles(pose: PoseSeries, side: str | None = None) -> AngleSeries:
    side = side or choose_side(pose)
    facing = facing_direction(pose, side)
    fps = pose.fps or 30.0
    p = {name: pose.point(f"{side}_{name}") for name in SIDE_LANDMARKS}
    max_gap = max(1, int(round(0.08 * fps)))

    raw = {
        "knee": joint_angle(p["hip"], p["knee"], p["ankle"]),
        "hip": joint_angle(p["shoulder"], p["hip"], p["knee"]),
        "ankle": joint_angle(p["knee"], p["ankle"], p["foot_index"]),
    }
    # Upper arm relative to the trunk, signed: positive in front of the body.
    trunk_down = p["hip"] - p["shoulder"]
    upper_arm = p["elbow"] - p["shoulder"]
    dot = (trunk_down * upper_arm).sum(axis=1)
    cross = trunk_down[:, 0] * upper_arm[:, 1] - trunk_down[:, 1] * upper_arm[:, 0]
    arm = -facing * np.arctan2(cross, dot)
    ok = np.isfinite(arm)
    if ok.any():
        arm[ok] = np.unwrap(arm[ok])   # no jump from +180° to -180° when the arm passes overhead
        # Keep the series anchored so that a hanging arm reads close to 0°.
        arm[ok] -= 2 * np.pi * np.round(np.median(arm[ok][: max(3, int(0.3 * fps))]) / (2 * np.pi))
    raw["arm"] = np.degrees(arm)
    trunk_up = p["shoulder"] - p["hip"]
    raw["trunk"] = np.degrees(np.arctan2(facing * trunk_up[:, 0], -trunk_up[:, 1]))

    series = AngleSeries(t=pose.t, fps=fps, side=side, facing=facing)
    for name, values in raw.items():
        values = fill_gaps(values, max_gap)
        series.angle[name] = smooth(values, fps, window_s=0.09, poly=3)
        series.velocity[name] = smooth(values, fps, window_s=0.11, poly=3, deriv=1)
    return series
