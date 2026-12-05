"""Heights measured directly in the picture: the reaching hand, the hips, the feet.

The jump height from flight time (video_events) says how far the body rises after leaving
the ground. Athletes usually mean something else: how much higher the hand gets than when
standing and reaching up ("standing reach" vs "jump reach", as on a Vertec). That is
measured here, with the athlete's own body as the ruler:

  1. Standing reach: the athlete stands still with one hand stretched up. Measured are the
     hand above the floor and the eyes above the floor, both in pixels. Their ratio is a
     body proportion and does not depend on the distance to the camera.
  2. Jump reach: the highest point of the hand above the floor during the jump.
  3. Pixels become centimetres through the athlete's body height: the eyes are at 93.6 %
     of it (a standard body proportion).

The hand is tracked at the knuckles (the skeleton model has no fingertips), so absolute
reach heights are about 9 cm below a fingertip measurement. The difference between jump
reach and standing reach is not affected.
"""
from __future__ import annotations

import numpy as np

from app.analysis.angles import fill_gaps, smooth
from app.analysis.pose import IDX, PoseSeries
from app.analysis.video_events import SHOULDER_TO_ANKLE, lowest_foot_y, rolling_median

EYE_HEIGHT_FRACTION = 0.936    # eye height / body height
HAND_POINTS = ("wrist", "index", "pinky", "thumb")
SAME_DISTANCE = 0.04           # body size within 4 %: stance and jump are equally far from the camera
MIN_STANCE_S = 0.35


def hand_top_y(pose: PoseSeries) -> tuple[np.ndarray, np.ndarray]:
    """Image y of the highest visible hand point per sample (smaller = higher), and which
    hand it belongs to (0 = left, 1 = right). Points outside the picture do not count."""
    per_hand = []
    for side in ("left", "right"):
        ys = []
        for part in HAND_POINTS:
            i = IDX[f"{side}_{part}"]
            y = pose.xy[:, i, 1].copy()
            x = pose.xy[:, i, 0]
            with np.errstate(invalid="ignore"):
                bad = (pose.vis[:, i] < 0.5) | (y < 0) | (y > pose.height) | (x < 0) | (x > pose.width)
            y[bad] = np.nan
            ys.append(y)
        per_hand.append(np.fmin.reduce(ys))
    stacked = np.stack(per_hand)
    top = np.fmin(per_hand[0], per_hand[1])
    which = np.where(np.isfinite(stacked).any(axis=0), np.nanargmin(np.where(np.isfinite(stacked), stacked, np.inf), axis=0), 0)
    return top, which


def eye_y(pose: PoseSeries) -> np.ndarray:
    return np.nanmean(np.stack([pose.point("left_eye")[:, 1], pose.point("right_eye")[:, 1]]), axis=0)


def segments_px(pose: PoseSeries, side: str) -> np.ndarray:
    """Shoulder-hip-knee-ankle length of one body side in pixels, per sample."""
    p = {n: pose.point(f"{side}_{n}") for n in ("shoulder", "hip", "knee", "ankle")}
    return (np.linalg.norm(p["shoulder"] - p["hip"], axis=1) + np.linalg.norm(p["hip"] - p["knee"], axis=1)
            + np.linalg.norm(p["knee"] - p["ankle"], axis=1))


def find_reach_stance(pose: PoseSeries, side: str, exclude: tuple[float, float] | None = None) -> dict | None:
    """The moment the athlete stands still with a hand stretched up, if the clip has one.

    Returns the measurements of that stance in pixels, or None. `exclude` is the time span
    of the jump itself, which must not be mistaken for a stance.
    """
    if pose.valid.sum() < 10:
        return None
    t = pose.t
    fps = pose.fps or 30.0
    gap = max(1, int(round(0.08 * fps)))
    seg = segments_px(pose, side)
    body = rolling_median(t, seg, 0.5) / SHOULDER_TO_ANKLE
    if not np.isfinite(body).any():
        return None
    body = np.where(np.isfinite(body), body, np.nanmedian(body))
    top, which = hand_top_y(pose)
    top_s = smooth(fill_gaps(top, gap), fps, window_s=0.09, poly=2)
    nose = pose.point("nose")[:, 1]
    hip = (pose.point("left_hip") + pose.point("right_hip")) / 2
    feet = smooth(fill_gaps(lowest_foot_y(pose), gap), fps, window_s=0.05, poly=2)
    ground = rolling_median(t, feet, 0.6)

    def speed(x):
        return np.abs(smooth(fill_gaps(x, gap), fps, window_s=0.15, poly=2, deriv=1))

    with np.errstate(invalid="ignore"):
        still = ((speed(hip[:, 1]) < 0.15 * body) & (speed(hip[:, 0]) < 0.25 * body)
                 & (speed(top) < 0.25 * body) & (np.abs(ground - feet) < 0.03 * body))
        reaching = (nose - top_s) > 0.15 * body                 # hand clearly above the head
        stance = still & reaching & np.isfinite(top_s)
    if exclude is not None:
        stance &= ~((t >= exclude[0]) & (t <= exclude[1]))

    best = None
    runs, start = [], None
    for i, flag in enumerate(np.append(stance, False)):
        if flag and start is None:
            start = i
        elif not flag and start is not None:
            runs.append((start, i - 1))
            start = None
    for i0, i1 in runs:
        if t[i1] - t[i0] < MIN_STANCE_S:
            continue
        sel = np.arange(i0, i1 + 1)
        floor = float(np.nanmedian(feet[sel]))
        # The hand is highest when fully stretched: take the upper part of the stance.
        hand = float(np.nanpercentile(top[sel], 25))
        reach = floor - hand
        if best is None or reach / float(np.nanmedian(body[sel])) > best["reach_px"] / best["body_px"]:
            eyes = float(np.nanmedian(eye_y(pose)[sel]))
            heel_lift = max(float(np.nanmedian(pose.point(f"{s}_foot_index")[sel, 1] - pose.point(f"{s}_heel")[sel, 1]))
                            for s in ("left", "right"))
            best = {
                "t0": float(t[i0]), "t1": float(t[i1]),
                "t_best": float(t[sel[int(np.nanargmin(top[sel]))]]),
                "reach_px": reach, "upright_px": floor - eyes,
                "segments_px": float(np.nanmedian(seg[sel])), "body_px": float(np.nanmedian(body[sel])),
                "ground_y": floor, "hand_y": hand, "hip_px": floor - float(np.nanmedian(hip[sel, 1])),
                "hand": "left" if np.median(which[sel]) < 0.5 else "right",
                "tiptoe": bool(heel_lift > 0.03 * float(np.nanmedian(body[sel]))),
            }
    if best is None or not np.isfinite(best["upright_px"]) or best["upright_px"] <= 0:
        return None
    best["reach_ratio"] = best["reach_px"] / best["upright_px"]       # hand height / eye height
    best["seg_ratio"] = best["segments_px"] / best["upright_px"]      # body proportion, for other clips
    best["hip_ratio"] = best["hip_px"] / best["upright_px"]           # hip height / eye height
    return best


def jump_reach(pose: PoseSeries, t_takeoff: float, t_landing: float, ground_y: float) -> dict | None:
    """Highest point of the hand during the jump, in pixels above the floor at the takeoff spot."""
    t = pose.t
    fps = pose.fps or 30.0
    gap = max(1, int(round(0.08 * fps)))
    top, which = hand_top_y(pose)
    top_s = smooth(fill_gaps(top, gap), fps, window_s=0.07, poly=2)
    sel = np.flatnonzero((t >= t_takeoff - 0.05) & (t <= t_landing) & np.isfinite(top_s))
    if len(sel) < 3:
        return None
    i = int(sel[np.argmin(top_s[sel])])
    nose = pose.point("nose")[i, 1]
    return {
        "t": float(t[i]), "hand_y": float(top_s[i]), "reach_px": float(ground_y - top_s[i]),
        "hand": "left" if which[i] == 0 else "right",
        "above_head": bool(np.isfinite(nose) and top_s[i] < nose),
        # The hand may have left the picture at the top: then the true peak was not seen.
        "cut_off": bool(top_s[i] < 0.02 * pose.height or not np.isfinite(top[i])),
    }


def calibrated_scale(stance: dict | None, calibration: dict | None, jump_segments_px: float,
                     body_height_m: float | None) -> dict | None:
    """Picture scale at the jump and the athlete's standing levels there, in pixels.

    `stance` is a standing reach found in this clip; `calibration` are the body proportions
    stored in the athlete's profile from an earlier clip. One of them is needed, plus the
    body height. Returns None when the athlete has not been measured standing.
    """
    if not body_height_m or not np.isfinite(jump_segments_px) or jump_segments_px <= 0:
        return None
    eye_height_m = EYE_HEIGHT_FRACTION * body_height_m
    if stance is not None and stance["segments_px"] > 0:
        ratio = jump_segments_px / stance["segments_px"]     # how much larger the athlete is at the jump
        same_spot = abs(ratio - 1.0) <= SAME_DISTANCE
        factor = 1.0 if same_spot else ratio
        out = {"source": "this clip", "accuracy_cm": 2.0 if same_spot else 5.0,
               "upright_px": stance["upright_px"] * factor, "standing_px": stance["reach_px"] * factor,
               "hip_px": stance["hip_px"] * factor, "reach_ratio": stance["reach_ratio"]}
    elif calibration and calibration.get("reach_ratio") and calibration.get("seg_ratio"):
        upright = jump_segments_px / calibration["seg_ratio"]
        out = {"source": "profile", "accuracy_cm": 5.0, "upright_px": upright,
               "standing_px": calibration["reach_ratio"] * upright,
               "hip_px": calibration.get("hip_ratio", float("nan")) * upright,
               "reach_ratio": calibration["reach_ratio"]}
    else:
        return None
    if not np.isfinite(out["upright_px"]) or out["upright_px"] <= 0:
        return None
    out["px_per_m"] = float(out["upright_px"] / eye_height_m)
    out["standing_reach_cm"] = float(100.0 * out["reach_ratio"] * eye_height_m)
    return out


def reach_gain(scale: dict | None, jump: dict | None) -> dict | None:
    """Jump reach minus standing reach in centimetres, when both were measured."""
    if scale is None or jump is None:
        return None
    return {
        "source": scale["source"], "accuracy_cm": scale["accuracy_cm"],
        "standing_reach_cm": scale["standing_reach_cm"],
        "jump_reach_cm": float(100.0 * jump["reach_px"] / scale["px_per_m"]),
        "gain_cm": float(100.0 * (jump["reach_px"] - scale["standing_px"]) / scale["px_per_m"]),
        "hand": jump["hand"], "cut_off": jump["cut_off"], "above_head": jump["above_head"], "t": jump["t"],
    }
