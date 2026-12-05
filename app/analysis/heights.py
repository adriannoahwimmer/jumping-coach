"""Heights measured directly in the picture: the reaching hand, the hips, the feet.

The jump height from flight time (video_events) says how far the body rises after leaving
the ground. Athletes usually mean something else: how much higher the hand gets than when
standing and reaching up ("standing reach" vs "jump reach", as on a Vertec). That is
measured here, with the athlete's own body as the ruler:

  1. Standing reach (the calibration): the athlete stands still with one hand stretched up.
     Measured in pixels above the floor: the hand, the hips, and a reference length that
     is known in metres. The reference is the top of the head (= the entered body height)
     when the head model found it, otherwise the eyes (93.6 % of the body height, a
     standard body proportion). All other lengths are stored as ratios to that reference,
     which do not depend on the distance to the camera.
  2. Jump reach: the highest point of the hand above the floor during the jump.
  3. Pixels become metres through a `Ruler` (perspective.py): the floor row and the
     pixels per metre at the athlete at that moment.

The skeleton model follows the hand at the knuckles; it has no fingertips. A second model
(detail.py) finds the fingertips in the calibration picture and at the top of the jump.
Where it found them in both, the heights are fingertip heights; otherwise knuckle heights,
which are about 9 cm lower in absolute terms and give the same difference.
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
# Top of the head above the eyes as a share of the body height: accepted range (the standard
# proportion is 6.4 %). Checked on 15 calibration clips of 5 people against a tape measure:
# with the head found while reaching (tilted head, hair) the reach was off by about 7 cm,
# with the eyes by about 5 cm. So the head is only used when found while standing tall
# and close to where the eyes say it must be; otherwise the eyes are the ruler.
HEAD_ABOVE_EYES = (0.042, 0.088)
TAPE_FACTOR = (0.90, 1.10)         # a tape-measured reach may correct the body ruler by this much, not more
TIP_ABOVE_KNUCKLES = (0.0, 0.11)   # fingertips above the skeleton's hand point, as a share of the body height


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


def find_reach_stance(pose: PoseSeries, side: str, exclude: tuple[float, float] | None = None,
                      detail=None) -> dict | None:
    """The moment the athlete stands still with a hand stretched up, if the clip has one.

    Returns the measurements of that stance in pixels and as body proportions, or None.
    `exclude` is the time span of the jump itself, which must not be mistaken for a stance.
    `detail` are the close-up measurements (top of the head, fingertips) when they exist.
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
            # Seen from the front the toes are closer to the camera than the heels and so
            # lower in the picture, also when standing flat: lifted heels cannot be told there.
            across = np.abs(pose.point("left_shoulder")[sel, 0] - pose.point("right_shoulder")[sel, 0])
            trunk = np.linalg.norm(pose.point(f"{side}_shoulder")[sel] - pose.point(f"{side}_hip")[sel], axis=1)
            side_on = bool(np.nanmedian(across / trunk) <= 0.45)
            heel_lift = max(float(np.nanmedian(pose.point(f"{s}_foot_index")[sel, 1] - pose.point(f"{s}_heel")[sel, 1]))
                            for s in ("left", "right"))
            best = {
                "t0": float(t[i0]), "t1": float(t[i1]),
                "t_best": float(t[sel[int(np.nanargmin(top[sel]))]]),
                "reach_px": reach, "upright_px": floor - eyes,
                "segments_px": float(np.nanmedian(seg[sel])), "body_px": float(np.nanmedian(body[sel])),
                "ground_y": floor, "hand_y": hand, "hip_px": floor - float(np.nanmedian(hip[sel, 1])),
                "hand": "left" if np.median(which[sel]) < 0.5 else "right",
                "tiptoe": bool(side_on and heel_lift > 0.03 * float(np.nanmedian(body[sel]))),
            }
    if best is None or not np.isfinite(best["upright_px"]) or best["upright_px"] <= 0:
        return None

    # Standing tall with the arms down, on the same spot (before or after the reach): there
    # the head is upright, so eyes and top of the head are at their true height. While
    # reaching, the head tilts and the body leans, which makes them a little lower.
    with np.errstate(invalid="ignore"):
        shoulders = np.fmin(pose.point("left_shoulder")[:, 1], pose.point("right_shoulder")[:, 1])
        tall = (still & (top_s > shoulders) & (np.abs(ground - best["ground_y"]) < 0.02 * best["body_px"])
                & (np.abs(seg / best["segments_px"] - 1.0) < 0.05) & (np.abs(t - best["t_best"]) < 8.0))
    if exclude is not None:
        tall &= ~((t >= exclude[0]) & (t <= exclude[1]))
    best["upright"] = None
    spans, start = [], None
    for i, flag in enumerate(np.append(tall, False)):
        if flag and start is None:
            start = i
        elif not flag and start is not None:
            spans.append((start, i - 1))
            start = None
    spans = [(a, b) for a, b in spans if t[b] - t[a] >= MIN_STANCE_S]
    if spans:
        a, b = max(spans, key=lambda ab: t[ab[1]] - t[ab[0]])
        sel = np.arange(a, b + 1)
        eyes_tall = float(np.nanmedian(eye_y(pose)[sel]))
        floor_tall = float(np.nanmedian(feet[sel]))
        if np.isfinite(eyes_tall) and floor_tall - eyes_tall > 0:
            best["upright"] = {"t0": float(t[a]), "t1": float(t[b]), "ground_y": floor_tall}
            best["upright_px"] = floor_tall - eyes_tall
    measured_at = best["upright"] or best

    # The reference length that is known in metres: the top of the head (the body height)
    # when the head model found it and it fits the eyes; otherwise the eyes.
    best.update(ref_px=best["upright_px"], ref_frac=EYE_HEIGHT_FRACTION, ref_kind="eyes", head_y=None, tip_y=None)
    if detail is not None:
        head = detail.head_between(measured_at["t0"], measured_at["t1"])
        above_eyes = (measured_at["ground_y"] - head) - best["upright_px"] if np.isfinite(head) else float("nan")
        # In shares of the body height, which the eyes give well enough for this check.
        share = above_eyes / (best["upright_px"] / EYE_HEIGHT_FRACTION) if np.isfinite(above_eyes) else float("nan")
        if best["upright"] is not None and np.isfinite(share) and HEAD_ABOVE_EYES[0] <= share <= HEAD_ABOVE_EYES[1]:
            best.update(ref_px=measured_at["ground_y"] - head, ref_frac=1.0, ref_kind="head", head_y=float(head))
        tip = detail.tip_between(best["t0"], best["t1"], best["hand"])
        if np.isfinite(tip):
            extra = (best["hand_y"] - tip) / (best["ref_px"] / best["ref_frac"])
            if TIP_ABOVE_KNUCKLES[0] <= extra <= TIP_ABOVE_KNUCKLES[1]:
                best["tip_y"] = float(tip)
    ref = best["ref_px"]
    best["reach_ratio"] = best["reach_px"] / ref           # hand height / reference
    best["seg_ratio"] = best["segments_px"] / ref           # body proportion, for other clips
    best["hip_ratio"] = best["hip_px"] / ref                # hip height / reference
    best["tip_ratio"] = (best["ground_y"] - best["tip_y"]) / ref if best["tip_y"] is not None else None
    return best


def jump_reach(pose: PoseSeries, t_takeoff: float, t_landing: float) -> dict | None:
    """Highest point of the hand during the jump: its image row and when it was reached."""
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
        "t": float(t[i]), "hand_y": float(top_s[i]),
        "hand": "left" if which[i] == 0 else "right",
        "above_head": bool(np.isfinite(nose) and top_s[i] < nose),
        # The hand may have left the picture at the top: then the true peak was not seen.
        "cut_off": bool(top_s[i] < 0.02 * pose.height or not np.isfinite(top[i])),
    }


def standing_measures(stance: dict | None, calibration: dict | None, body_height_m: float | None,
                      tape_reach_m: float | None = None) -> dict | None:
    """The athlete's standing lengths in metres: hand, hips, fingertips, and the body length
    (shoulder-hip-knee-ankle) that tells the picture scale in other clips.

    `stance` is a standing reach found in this clip; `calibration` are the body proportions
    stored in the athlete's profile from an earlier clip. One of them is needed, plus the
    body height. Returns None when the athlete has not been measured standing.

    `tape_reach_m` is the athlete's standing reach measured with a tape (fingertips above
    the floor), when it was entered. Then it is the ruler: every length is scaled so that
    the fingertips found in the calibration picture are exactly that high. What the camera
    would have said on its own is kept as "camera_tip_m".
    """
    if not body_height_m:
        return None
    if stance is not None and stance.get("segments_px", 0) > 0:
        src, source = stance, "this clip"
    elif calibration and calibration.get("reach_ratio") and calibration.get("seg_ratio"):
        src, source = calibration, "profile"
    else:
        return None
    frac = float(src.get("ref_frac") or EYE_HEIGHT_FRACTION)
    ref_m = frac * body_height_m
    tip, hip = src.get("tip_ratio"), src.get("hip_ratio")
    ruler = src.get("ref_kind") or "eyes"
    camera_tip = float(tip) * ref_m if tip else None
    if tape_reach_m and camera_tip and TAPE_FACTOR[0] <= tape_reach_m / camera_tip <= TAPE_FACTOR[1]:
        ref_m *= tape_reach_m / camera_tip
        ruler = "tape"
    return {
        "source": source, "ref_m": ref_m, "ref_kind": ruler, "camera_tip_m": camera_tip,
        "chain_m": float(src["seg_ratio"]) * ref_m,
        "reach_m": float(src["reach_ratio"]) * ref_m,
        "hip_m": float(hip) * ref_m if hip else float("nan"),
        "tip_m": float(tip) * ref_m if tip else None,
        "stance": stance if source == "this clip" else None,
    }


def tip_peak(detail, ruler, t_peak: float, hand: str, window_s: float = 0.12) -> dict | None:
    """Highest fingertip height above the floor found around the top of the jump, in metres."""
    if detail is None:
        return None
    times, rows = detail.tips_near(t_peak, window_s, hand)
    best = None
    for time, row in zip(times, rows):
        height = ruler.height_m(row, time)
        if np.isfinite(height) and (best is None or height > best["height_m"]):
            best = {"t": float(time), "tip_y": float(row), "height_m": float(height)}
    return best
