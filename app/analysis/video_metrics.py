"""Jump metrics from the skeleton of one clip: heights, jump type, timing, joint angles, arm swing.

Order of work:
  1. Find the jump in the clip (video_events). Everything else is measured around it, so a
     long clip with walking before and after gives the same numbers as a short one.
  2. Jump type and ground contacts (jump_phases).
  3. Heights: from flight time, and measured in the picture (hand, hips, feet).
  4. Joint angles of both body sides and the arm swing.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from app.analysis.angles import (AngleSeries, choose_side, compute_angles, fill_gaps, interp_at, side_visibility,
                                 smooth)
from app.analysis.heights import (SAME_DISTANCE, find_reach_stance, jump_reach, segments_px, standing_measures,
                                  tip_peak)
from app.analysis.jump_phases import DEPTH_CHANGE, JumpPhases, analyse_phases
from app.analysis.perspective import Ruler, build_ruler
from app.analysis.pose import IDX, PoseSeries
from app.analysis.video_events import G, SHOULDER_TO_ANKLE, JumpEvents, detect_jump, hip_y, lowest_foot_y

ASSUMED_BODY_HEIGHT_M = 1.75
HEADROOM_WANTED_CM = 90.0  # picture wanted above the standing hand, so that a high jump stays visible
REACH_MAX_SHORT_CM = 8.0   # ... and at most this much less (an arm that is not quite stretched)
REACH_MAX_EXTRA_CM = 40.0  # the hand may rise this much more than the body before it is called implausible
HIPS_MAX_EXTRA_CM = 28.0   # the hips may be this much higher above standing than they rose after takeoff
DEPTH_BIAS_MAX = 0.08      # 1/m: a larger correction of the depth readings is not believed (0.03 was measured)
PAUSE_SPEED_MS = 0.25      # hips slower than this (metres per second) count as standing still at the lowest point
SIDE_SEEN = 0.6            # mean visibility above which a body side counts as "seen", not guessed
OTHER = {"left": "right", "right": "left"}


@dataclass
class VideoAnalysis:
    status: str                      # "ok", "reach" (standing reach only), "no_person" or "no_jump"
    message: str = ""
    stream: str = ""
    fps: float = 0.0
    side: str = ""                   # body side facing the camera
    facing: int = 1
    events: JumpEvents | None = None
    angles: AngleSeries | None = None                         # camera side
    sides: dict[str, AngleSeries] = field(default_factory=dict)   # both body sides
    phases: JumpPhases | None = None
    values: dict[str, float] = field(default_factory=dict)   # every metric as a plain number
    flags: list[dict] = field(default_factory=list)          # {"key", "level", "text", "about"}
    notes: dict[str, str] = field(default_factory=dict)      # short texts about how something was measured
    px_per_m: float = float("nan")
    scale_source: str = ""           # "standing reach", "profile", "body height", "gravity" or "assumed"
    hip_height_cm: np.ndarray | None = None                  # hip above standing height
    stance: dict | None = None       # standing reach found in this clip (pixels and body proportions)
    reach: dict | None = None        # standing reach, jump reach and gain in cm
    levels: dict[str, float] = field(default_factory=dict)   # image y of the lines drawn into the pictures
    profile: dict | None = None      # hip-and-strength vs ankle-and-elastic
    leg_side: str = ""               # the leg whose angles are reported: the takeoff leg (one-foot takeoff) or the camera side
    ruler: Ruler | None = None       # floor row and pixels per metre at the athlete, per sample
    cross: dict | None = None        # the same heights measured with the other ruler (depth camera vs body)

    @property
    def confidence(self) -> str:
        warnings = sum(1 for f in self.flags if f["level"] == "warning")
        if any(f["level"] == "critical" for f in self.flags) or warnings >= 2:
            return "low"
        return "medium" if warnings == 1 else "high"


def flag(key: str, level: str, text: str, *about: str) -> dict:
    """A remark about the measurement. `about` names the numbers it concerns:
    "reach" (height at the hand), "hips" (height at the hips), "flight" (flight time and the
    height estimated from it), "contact" (ground contact), "distances" (approach speed,
    horizontal distance, dip depth), "angles" (joint angles, arm swing) or "all".
    A remark only lowers the confidence of the numbers it is about."""
    return {"key": key, "level": level, "text": text, "about": list(about)}


def _window(t: np.ndarray, t0: float, t1: float) -> np.ndarray:
    return np.flatnonzero((t >= t0) & (t <= t1))


def _nanmax_with_time(t: np.ndarray, x: np.ndarray, idx: np.ndarray) -> tuple[float, float]:
    if len(idx) == 0 or not np.isfinite(x[idx]).any():
        return float("nan"), float("nan")
    i = idx[int(np.nanargmax(x[idx]))]
    return float(x[i]), float(t[i])


def lower_body_visible(pose: PoseSeries, side: str, sel: np.ndarray | None = None) -> float:
    """Fraction of frames in which hip, knee, ankle and foot of the camera side are in the picture."""
    use = pose.valid if sel is None else (pose.valid & sel)
    if not use.any():
        return 0.0
    ok = np.ones(len(pose), bool)
    for name in ("hip", "knee", "ankle", "heel", "foot_index"):
        i = IDX[f"{side}_{name}"]
        x, y = pose.xy[:, i, 0], pose.xy[:, i, 1]
        with np.errstate(invalid="ignore"):
            ok &= (x >= 0) & (x <= pose.width) & (y >= 0) & (y <= pose.height) & (pose.vis[:, i] >= 0.5)
    return float(ok[use].mean())


def _find_jump(pose: PoseSeries) -> tuple[str, JumpEvents]:
    """The jump and the body side facing the camera during it."""
    side = choose_side(pose)
    ev = detect_jump(pose, side)
    if not ev.found:
        return side, ev
    around = (pose.t >= ev.t_takeoff - 1.5) & (pose.t <= ev.t_landing + 0.3)
    near = choose_side(pose, around)
    if near != side:
        again = detect_jump(pose, near)
        if again.found and abs(again.t_takeoff - ev.t_takeoff) < 0.2:
            side, ev = near, again
    first = float(pose.t[np.flatnonzero(pose.valid)[0]])
    if ev.t_takeoff - first < 0.25:
        return side, JumpEvents(False, "no jump found: the clip starts in the middle of the jump", body_px=ev.body_px)
    if lower_body_visible(pose, side, around) < 0.5:
        return side, JumpEvents(False, "no jump found: legs or feet are not visible during the jump",
                                body_px=ev.body_px)
    return side, ev


def _scaled(value: float, low: float, mid: float, high: float) -> float:
    """Map value to -1..+1: low -> -1, mid -> 0, high -> +1 (low may be the larger number)."""
    if not np.isfinite(value):
        return float("nan")
    x = (value - mid) / (high - mid) if (value - mid) * (high - mid) >= 0 else -(value - mid) / (low - mid)
    return float(np.clip(x, -1.0, 1.0))


def jumper_profile(v: dict) -> dict | None:
    """Where the jump sits between "hip and strength driven" (-1) and "ankle and elastic" (+1).

    A heuristic from three signs: how deep the athlete dips, how long the feet stay on the
    ground, and how much of the leg extension comes from the hips. Not a validated test.
    """
    side_view = v.get("side_view", 0.0) > 0.5
    parts = []
    if side_view and np.isfinite(v.get("knee_min_deg", np.nan)):
        parts.append({"key": "depth", "label": "Depth of the dip", "score": _scaled(v["knee_min_deg"], 80, 110, 140),
                      "text": f"deepest knee angle {v['knee_min_deg']:.0f}°"})
    if np.isfinite(v.get("ground_contact_s", np.nan)):
        parts.append({"key": "time", "label": "Time on the ground", "score": _scaled(v["ground_contact_s"], 0.55, 0.35, 0.20),
                      "text": f"ground contact {1000 * v['ground_contact_s']:.0f} ms"})
    elif np.isfinite(v.get("time_to_takeoff_s", np.nan)):
        parts.append({"key": "time", "label": "Time to takeoff", "score": _scaled(v["time_to_takeoff_s"], 1.1, 0.8, 0.5),
                      "text": f"time to takeoff {v['time_to_takeoff_s']:.2f} s"})
    if side_view and np.isfinite(v.get("hip_share", np.nan)):
        parts.append({"key": "hips", "label": "Hip share of the push", "score": _scaled(v["hip_share"], 0.60, 0.50, 0.40),
                      "text": f"hips do {100 * v['hip_share']:.0f} % of the leg extension"})
    parts = [p for p in parts if np.isfinite(p["score"])]
    if not parts:
        return None
    index = float(np.mean([p["score"] for p in parts]))
    label = "hip and strength driven" if index < -0.33 else "ankle and elastic" if index > 0.33 else "balanced"
    return {"index": index, "label": label, "parts": parts, "confidence": "low" if len(parts) < 2 else "medium"}


def _distance_series(t: np.ndarray, depth: dict | None) -> np.ndarray | None:
    """Distance of the athlete from the camera at every sample of the skeleton (metres), from
    the depth camera's own, slower series. NaN where the depth camera saw nothing nearby in time."""
    if not depth or not depth.get("focal_px"):
        return None
    td, z = np.asarray(depth["t"], float), np.asarray(depth["z"], float)
    ok = np.isfinite(z) & (z > 0.3)
    if ok.sum() < 3:
        return None
    td, z = td[ok], z[ok]
    # Single wrong readings (a look past the athlete at the wall) are taken out first.
    z = np.array([np.median(z[max(0, i - 2):i + 3]) for i in range(len(z))])
    out = np.interp(t, td, z)
    gap = np.abs(td[np.clip(np.searchsorted(td, t), 0, len(td) - 1)] - t)
    gap = np.minimum(gap, np.abs(td[np.clip(np.searchsorted(td, t) - 1, 0, len(td) - 1)] - t))
    out[gap > 0.25] = np.nan
    return out


def _depth_at_stance(stance: dict, depth: dict | None) -> float:
    """Distance of the athlete from the camera while standing for the reach, in metres."""
    if not depth:
        return float("nan")
    td, z = np.asarray(depth["t"], float), np.asarray(depth["z"], float)
    sel = (td >= stance["t0"]) & (td <= stance["t1"]) & np.isfinite(z) & (z > 0.3)
    return float(np.median(z[sel])) if sel.sum() >= 2 else float("nan")


def _depth_check(stance: dict, standing: dict, depth: dict | None) -> dict | None:
    """What the depth camera says about the standing athlete, next to the entered body height.

    A stereo camera finds distance from the shift between its two pictures. When the two
    cameras are a little out of adjustment, that shift is off by a constant amount, and the
    distance it reads is too large (or too small) by more the further away something is.
    Measured on our OAK-D Lite against a tape: 4.10 m read at about 3.85 m, 6.28 m at about
    5.25 m. In numbers: 1 / true distance = 1 / read distance + bias, with one bias for the
    camera. The bias is found here from the athlete, whose size is known: the body-height
    ruler says how far away somebody of that size in the picture must be.
    """
    distance = _depth_at_stance(stance, depth)
    if not np.isfinite(distance):
        return None
    focal = float(depth["focal_px"])
    scale = stance["ref_px"] / standing["ref_m"]
    by_body = focal / scale                               # distance at which the body ruler puts the athlete
    bias = 1.0 / by_body - 1.0 / distance
    by_depth = stance["ref_px"] / (focal / distance) / stance["ref_frac"]
    return {"distance_m": distance, "distance_by_body_m": float(by_body), "focal_px": focal,
            "depth_bias": float(bias) if abs(bias) <= DEPTH_BIAS_MAX else None,
            "body_height_by_depth_m": float(by_depth)}


def _corrected(distance: np.ndarray, bias: float | None) -> np.ndarray:
    """Depth readings with the camera's bias taken out (see _depth_check)."""
    if not bias:
        return distance
    with np.errstate(invalid="ignore", divide="ignore"):
        inverse = 1.0 / distance + bias
        return np.where(inverse > 0.02, 1.0 / inverse, np.nan)


def _reach_only(pose: PoseSeries, side: str, stance: dict, body_height_m: float | None,
                depth: dict | None = None, tape_reach_m: float | None = None) -> VideoAnalysis:
    """Result for a clip that only holds a standing reach (the calibration of an athlete)."""
    va = VideoAnalysis("reach", stream=pose.stream, fps=pose.fps, side=side, stance=stance)
    standing = standing_measures(stance, None, body_height_m, tape_reach_m)
    va.levels = {"ground_y": stance["ground_y"], "standing_hand_y": stance["hand_y"],
                 "head_y": stance.get("head_y"), "tip_y": stance.get("tip_y")}
    if standing is None:
        va.message = "Standing reach found. Enter the athlete's body height to get it in centimetres."
        return va
    scale = stance["ref_px"] / standing["ref_m"]
    va.px_per_m, va.scale_source = scale, "standing reach"
    top_row = stance["tip_y"] if stance.get("tip_y") is not None else stance["hand_y"]
    va.values = {"standing_reach_cm": 100.0 * standing["reach_m"], "reach_ratio": stance["reach_ratio"],
                 "seg_ratio": stance["seg_ratio"],
                 "hip_standing_cm": 100.0 * standing["hip_m"],
                 # How far the hand can rise before it leaves the picture, at this distance from the camera.
                 "headroom_cm": 100.0 * top_row / scale}
    if standing["tip_m"]:
        va.values["standing_touch_cm"] = 100.0 * standing["tip_m"]
        va.values["camera_touch_cm"] = 100.0 * standing["camera_tip_m"]
    va.notes["ref_kind"] = standing["ref_kind"]
    check = _depth_check(stance, standing, depth)
    if check:
        va.values.update(check)
    va.message = "Standing reach measured."
    if stance["tiptoe"]:
        va.flags.append(flag("tiptoe", "warning", "The heels looked lifted. Stand flat on both feet for the standing "
                             "reach, otherwise every jump height comes out too low. Measure again if you were on your toes.",
                             "reach"))
    if va.values["headroom_cm"] < HEADROOM_WANTED_CM:
        va.flags.append(flag("headroom", "warning",
                             f"Only {va.values['headroom_cm']:.0f} cm of picture are left above the hand. A higher jump "
                             "takes the hand out of the picture and cannot be measured. Move the camera back or turn it "
                             "upright (Rotate 90°).", "reach"))
    return va


def _measure_heights(pose: PoseSeries, ev: JumpEvents, ruler: Ruler, standing: dict | None, hand: dict | None,
                     detail, approach: bool, hip_s: np.ndarray, feet_s: np.ndarray) -> dict:
    """Hips, feet and hand above the floor during the jump, in metres, with one ruler."""
    t = pose.t
    T = ev.flight_time
    out: dict = {"v": {}, "m": {}, "notes": {}, "flags": [], "reach": None}
    v, m = out["v"], out["m"]
    flight = _window(t, ev.t_takeoff, ev.t_landing)
    hip_h = ruler.heights_m(hip_s)
    if len(flight) and np.isfinite(hip_h[flight]).any():
        i_peak = int(flight[int(np.nanargmax(hip_h[flight]))])
        hip_peak = float(hip_h[i_peak])
        hip_takeoff = ruler.height_m(interp_at(t, hip_s, ev.t_takeoff), ev.t_takeoff)
        m.update(hip_peak=hip_peak, hip_takeoff=hip_takeoff)
        if np.isfinite(hip_takeoff):
            v["hip_rise_flight_cm"] = 100.0 * (hip_peak - hip_takeoff)
        # Hip level when standing upright: measured standing (best), or just before a standing jump.
        if standing is not None and np.isfinite(standing["hip_m"]):
            hip_standing = standing["hip_m"]
            out["notes"]["hip_standing"] = ("the standing reach in this clip" if standing["source"] == "this clip"
                                            else "the standing reach stored in the profile")
        elif not approach and np.isfinite(ev.standing_hip_y):
            when = ev.t_start if np.isfinite(ev.t_start) else ev.t_takeoff - 0.8
            hip_standing = ruler.height_m(ev.standing_hip_y, when)
            out["notes"]["hip_standing"] = "the moment of standing still just before the dip"
        else:
            hip_standing = float("nan")
        if np.isfinite(hip_standing):
            rise = 100.0 * (hip_peak - hip_standing)
            # At takeoff the hips are already higher than when standing flat (stretched onto the
            # toes), so the rise above standing cannot be smaller than the rise after takeoff.
            # If it is, that "standing" level was not the athlete standing upright.
            after_takeoff = v.get("hip_rise_flight_cm", float("nan"))
            if np.isfinite(after_takeoff) and rise > after_takeoff + HIPS_MAX_EXTRA_CM:
                # Stretching onto the toes lifts the hips by a hand's width or two before
                # takeoff, not by more: the picture scale does not fit this jump.
                out["flags"].append(flag("hips_implausible", "info", f"The height at the hips came out as {rise:.0f} cm, "
                                         f"far more than the {after_takeoff:.0f} cm the hips rose after takeoff. The picture "
                                         "scale does not fit this jump, so it is not shown.", "hips"))
            elif rise >= max(3.0, v.get("hip_rise_flight_cm", 0.0) - 3.0):
                m["hip_standing"] = hip_standing
                v["hip_rise_cm"] = rise
                v["hip_standing_cm"] = 100.0 * hip_standing
                v["hip_peak_cm"] = 100.0 * hip_peak
            else:
                out["flags"].append(flag("hips_unclear", "info", "The height at the hips is not shown: the athlete was not "
                                         "standing upright at the moment taken as standing.", "hips"))
    middle = _window(t, ev.t_takeoff + T / 3, ev.t_landing - T / 3)
    feet_h = ruler.heights_m(feet_s)
    if len(middle) and np.isfinite(feet_h[middle]).any():
        # Middle third of the flight (within 3 % of the top of a parabola): one stray
        # foot marker cannot decide the value.
        m["feet_peak"] = float(np.nanmedian(feet_h[middle]))
        v["foot_clearance_cm"] = 100.0 * m["feet_peak"]

    if standing is not None and hand is not None:
        knuckles = ruler.height_m(hand["hand_y"], hand["t"])
        gain = knuckles - standing["reach_m"]
        reach = {"source": standing["source"], "hand": hand["hand"], "cut_off": hand["cut_off"],
                 "above_head": hand["above_head"], "t": hand["t"], "point": "knuckles",
                 "standing_reach_cm": 100.0 * standing["reach_m"], "jump_reach_cm": 100.0 * knuckles,
                 "gain_cm": 100.0 * gain, "knuckle_gain_cm": 100.0 * gain, "touch_cm": None, "tip_y": None}
        if standing.get("tip_m"):
            # Fingertips: measured at the top of the jump too when the hand model found them
            # there; otherwise the standing fingertip height plus the rise of the knuckles.
            tip = tip_peak(detail, ruler, hand["t"], hand["hand"])
            if tip is not None and abs((tip["height_m"] - standing["tip_m"]) - gain) <= 0.10:
                reach.update(point="fingertips", standing_reach_cm=100.0 * standing["tip_m"],
                             jump_reach_cm=100.0 * tip["height_m"], gain_cm=100.0 * (tip["height_m"] - standing["tip_m"]),
                             touch_cm=100.0 * tip["height_m"], t=tip["t"], tip_y=tip["tip_y"])
            else:
                reach["touch_cm"] = 100.0 * (standing["tip_m"] + gain)
        m.update(hand_peak=reach["jump_reach_cm"] / 100.0, hand_standing=reach["standing_reach_cm"] / 100.0)
        out["reach"] = reach
    return out


def analyse_pose(pose: PoseSeries, body_height_m: float | None = None,
                 calibration: dict | None = None, detail=None, depth: dict | None = None,
                 tape_reach_m: float | None = None) -> VideoAnalysis:
    """All video metrics of one clip.

    `calibration` are the body proportions from the athlete's profile (standing reach
    measured in an earlier clip); see heights.py. `detail` are the close-up measurements of
    this clip (top of the head, fingertips; detail.py). `depth` is the athlete's distance
    from the camera over time, from the depth camera: {"t", "z" in metres, "focal_px"}.
    `tape_reach_m` is the athlete's standing reach measured with a tape, when entered.
    """
    if pose.valid.sum() < 10:
        return VideoAnalysis("no_person", "No person was found in this clip.", stream=pose.stream, fps=pose.fps)
    side, ev = _find_jump(pose)
    if not ev.found:
        stance = find_reach_stance(pose, side, detail=detail)
        if stance is not None:
            return _reach_only(pose, side, stance, body_height_m, depth, tape_reach_m)
        va = VideoAnalysis("no_jump", stream=pose.stream, fps=pose.fps, side=side, events=ev)
        if "no person" in ev.reason:
            va.status = "no_person"
        elif lower_body_visible(pose, side) < 0.5 and "middle of the jump" not in ev.reason:
            va.status = "no_person"
            va.message = "The whole body must be in the picture: legs or feet are not visible."
            return va
        va.message = ev.reason[:1].upper() + ev.reason[1:] + "."
        return va

    sides = {s: compute_angles(pose, s) for s in ("left", "right")}
    angles = sides[side]
    phases = analyse_phases(pose, ev, side)
    va = VideoAnalysis("ok", stream=pose.stream, fps=pose.fps, side=side, facing=angles.facing, events=ev,
                       angles=angles, sides=sides, phases=phases)
    t = pose.t
    v = va.values
    flags = va.flags
    approach = phases.jump_type != "standing"
    # Leg angles are those of the leg that pushes off. With a one-foot takeoff that is the
    # takeoff leg, also when it is the one away from the camera: the other leg is the free
    # leg, which is bent on purpose and would look like an unfinished push.
    leg_side = phases.takeoff_feet if phases.takeoff_feet in ("left", "right") else side
    leg = sides[leg_side]
    va.leg_side = leg_side
    of = lambda name: leg if name in ("hip", "knee", "ankle") else angles      # noqa: E731
    v["is_standing"] = 0.0 if approach else 1.0
    v["is_approach"] = 1.0 if approach else 0.0
    v["is_one_foot"] = 1.0 if phases.jump_type == "approach_one" else 0.0

    # ---- height from flight time, and timing ----
    T = ev.flight_time
    v["flight_time_s"] = T
    v["jump_height_cm"] = 100.0 * G * T * T / 8.0
    v["fps"] = pose.fps
    if not approach and np.isfinite(ev.t_start):
        ttt = ev.t_takeoff - ev.t_start
        if 0.15 <= ttt <= 3.0:
            v["time_to_takeoff_s"] = ttt
            v["rsi_mod"] = (v["jump_height_cm"] / 100.0) / ttt
    if approach and np.isfinite(phases.contact_time) and 0.08 <= phases.contact_time <= RECENT_CONTACT_MAX:
        v["ground_contact_s"] = phases.contact_time
        v["rsi"] = (v["jump_height_cm"] / 100.0) / phases.contact_time
    for foot in ("left", "right"):
        contact = phases.contacts.get(foot)
        if approach and contact is not None and contact.pushed and np.isfinite(contact.duration):
            v[f"contact_{foot}_s"] = contact.duration

    # ---- picture scale and floor: pixels to metres at the athlete, at every moment ----
    # The metres come, best first, from: the athlete measured standing (in this clip or in
    # the profile); the entered body height with average body proportions; gravity (the
    # curvature of the flight parabola, noisy at 30 pictures per second); an assumed height.
    # Movement towards the camera is handled by the ruler (perspective.py).
    start_of_jump = min(x for x in (ev.t_start, phases.t_plant, ev.t_takeoff - 1.0) if np.isfinite(x))
    stance = find_reach_stance(pose, side, exclude=(start_of_jump - 0.2, ev.t_landing + 0.5), detail=detail)
    standing = standing_measures(stance, calibration, body_height_m, tape_reach_m)
    jump_chain = ev.body_px * SHOULDER_TO_ANKLE
    # Seen from the front or the back, bent legs look shorter in the picture, so the usual
    # (middle) body length around the jump is too small and every height comes out too large.
    # There the body length is taken from the moments in which the athlete is stretched.
    shoulders = np.abs(pose.point("left_shoulder")[:, 0] - pose.point("right_shoulder")[:, 0])
    torso = np.linalg.norm(pose.point(f"{side}_shoulder") - pose.point(f"{side}_hip"), axis=1)
    around_jump = _window(t, ev.t_takeoff - 0.5, ev.t_landing)
    front_ratio = np.nanmedian(shoulders[around_jump] / torso[around_jump]) if len(around_jump) else float("nan")
    if np.isfinite(front_ratio) and front_ratio > 0.45:
        both = np.fmax(segments_px(pose, "left"), segments_px(pose, "right"))[around_jump]
        if np.isfinite(both).sum() >= 4:
            jump_chain = max(jump_chain, float(np.nanpercentile(both, 85)))
            va.notes["body_length"] = "stretched"
    const_scale, same_spot = None, False
    if standing is not None:
        chain_m = standing["chain_m"]
        source = "standing reach" if standing["source"] == "this clip" else "profile"
        if standing["source"] == "this clip" and abs(jump_chain / stance["segments_px"] - 1.0) <= SAME_DISTANCE:
            jump_chain, same_spot = stance["segments_px"], True
    elif body_height_m:
        chain_m, source = SHOULDER_TO_ANKLE * body_height_m, "body height"
    elif np.isfinite(ev.px_per_m) and 1.35 <= ev.body_px / ev.px_per_m <= 2.25:
        chain_m, source, const_scale = None, "gravity", ev.px_per_m
    else:
        chain_m, source, const_scale = None, "assumed", ev.body_px / ASSUMED_BODY_HEIGHT_M
    rulers = {"body": build_ruler(pose, ev, chain_m=chain_m, jump_chain_px=jump_chain, source=source,
                                  const_scale=const_scale)}
    # Depth camera: the distance to the athlete gives the picture scale directly. The
    # camera's readings are first corrected with the bias found while the athlete stood for
    # the calibration (see _depth_check); that also makes the depth ruler agree with the
    # standing reach, which is in "body height" metres.
    distance = _distance_series(t, depth)
    depth_primary = False
    if distance is not None:
        check = _depth_check(stance, standing, depth) if (stance is not None and standing is not None
                                                           and standing["source"] == "this clip") else None
        depth_k = (check or {}).get("depth_bias")
        if depth_k is None:
            depth_k = (calibration or {}).get("depth_bias")
        from_calibration = depth_k is not None
        if depth_k is None and depth.get("bias"):
            depth_k = float(depth["bias"])        # the camera's own bias, measured once with a tape
        v["distance_read_m"] = float(np.interp(ev.t_takeoff, t[np.isfinite(distance)], distance[np.isfinite(distance)]))
        distance = _corrected(distance, depth_k)
        if depth_k is not None:
            v["depth_bias"] = float(depth_k)
        candidate = build_ruler(pose, ev, chain_m=None, jump_chain_px=jump_chain, source="depth",
                                distance_m=distance, focal_px=float(depth["focal_px"]))
        ratio = candidate.scale(ev.t_takeoff) / rulers["body"].scale(ev.t_takeoff)
        v["distance_takeoff_m"] = float(np.interp(ev.t_takeoff, t[np.isfinite(distance)], distance[np.isfinite(distance)]))
        v["depth_scale_ratio"] = float(ratio)
        va.notes["depth_factor"] = "calibration" if from_calibration else "camera" if depth_k is not None else "factory"
        if not np.isfinite(ratio):
            flags.append(flag("depth_missing", "info", "The depth camera did not see the athlete well enough at takeoff; "
                              "the picture scale comes from the body instead.", "reach", "hips", "distances"))
        elif source not in ("gravity", "assumed") and not 0.85 <= ratio <= 1.18:
            flags.append(flag("depth_disagrees", "warning", f"The depth camera and the body size disagree on the picture "
                              f"scale by {100 * abs(ratio - 1):.0f} %. The body size is used.", "reach", "hips", "distances"))
        else:
            rulers["depth"] = candidate
            # Heights that are compared with the stored standing reach need the factor from
            # the same calibration; differences inside one clip do not.
            depth_primary = depth_k is not None or standing is None
    ruler = rulers["depth"] if depth_primary else rulers["body"]
    other = rulers.get("body" if depth_primary else "depth") if len(rulers) > 1 else None
    scale, source = ruler.scale(ev.t_takeoff), ruler.source
    va.ruler = ruler
    va.px_per_m, va.scale_source, va.stance = float(scale), source, stance
    v["body_height_est_m"] = ev.body_px / scale
    if ruler.source == "depth":
        v["size_change_flight"] = ruler.notes["size_change"]

    # ---- heights measured in the picture ----
    gap = max(1, int(0.08 * pose.fps))
    hip_s = smooth(fill_gaps(hip_y(pose), gap), pose.fps, window_s=0.07, poly=2)
    feet_s = smooth(fill_gaps(lowest_foot_y(pose), gap), pose.fps, window_s=0.05, poly=2)
    flight = _window(t, ev.t_takeoff, ev.t_landing)
    hand = jump_reach(pose, ev.t_takeoff, ev.t_landing)
    measured = _measure_heights(pose, ev, ruler, standing, hand, detail, approach, hip_s, feet_s)
    v.update(measured["v"])
    va.notes.update(measured["notes"])
    flags.extend(measured["flags"])
    heights_m = measured["m"]
    reach = measured["reach"]
    if reach is not None:
        # About how exact: best when the athlete was measured standing on the same spot.
        reach["accuracy_cm"] = 2.0 if (same_spot and not ruler.moving) else 4.0 if ruler.source == "depth" else 5.0
        v["standing_reach_cm"] = reach["standing_reach_cm"]
        usable = reach["above_head"] and not reach["cut_off"] and 3.0 <= reach["gain_cm"] <= 150.0
        # The hand cannot rise much more than the body does: the body rises by about the
        # flight-time height, and stretching (toes, shoulder, a straighter arm) adds a hand's
        # length or two. More than that means the picture scale or the floor line is wrong.
        rise = max(v["jump_height_cm"], v.get("hip_rise_flight_cm", 0.0))
        reach["implausible"] = bool(usable and reach["gain_cm"] > rise + REACH_MAX_EXTRA_CM)
        # And it cannot rise clearly less than the body: then the arm was not stretched as in
        # the standing reach, and the hand says nothing about the height of the jump.
        reach["arm_not_stretched"] = bool(usable and reach["gain_cm"] < v["jump_height_cm"] - REACH_MAX_SHORT_CM)
        usable = usable and not reach["implausible"] and not reach["arm_not_stretched"]
        reach["usable"] = bool(usable)
        if usable:
            v["jump_reach_cm"] = reach["jump_reach_cm"]
            v["reach_jump_cm"] = reach["gain_cm"]
            if reach["touch_cm"] is not None:
                v["touch_cm"] = reach["touch_cm"]
            if reach["gain_cm"] < v["jump_height_cm"] - 3.0:
                flags.append(flag("reach_low", "warning", "The hand rose less than the body did: the arm was probably "
                                  "not fully stretched at the top, or the standing reach was taken on tiptoes.", "reach"))
        elif reach["arm_not_stretched"]:
            flags.append(flag("arm_not_stretched", "info", f"The hand rose only {reach['gain_cm']:.0f} cm above the standing "
                              f"reach while the body rose about {v['jump_height_cm']:.0f} cm: the arm was not stretched at "
                              "the top as it was in the standing reach, so the height at the hand is not shown. Reach up "
                              "fully at the top of the jump.", "reach"))
        elif reach["implausible"]:
            flags.append(flag("reach_implausible", "info", f"The height at the hand came out as {reach['gain_cm']:.0f} cm, "
                              "far more than the body rose. The picture scale does not fit this jump (jump at another "
                              "distance from the camera than the calibration, seen from the front), so it is not shown.",
                              "reach"))
        elif reach["cut_off"]:
            flags.append(flag("hand_cut_off", "info", "The hand left the picture at the top, so the height at the hand "
                              "could not be measured. Move the camera back or turn it upright (Rotate 90°).", "reach"))
        va.reach = reach
    if stance is not None and stance["tiptoe"]:
        flags.append(flag("tiptoe", "warning", "The heels looked lifted during the standing reach. Stand flat on both "
                          "feet for it, otherwise the jump height comes out too low.", "reach"))
    if other is not None:
        # The same heights with the other ruler, as a cross-check.
        again = _measure_heights(pose, ev, other, standing, hand, detail, approach, hip_s, feet_s)
        va.cross = {"source": other.source, "primary": ruler.source,
                    "reach_cm": again["reach"]["gain_cm"] if again["reach"] else None,
                    "hip_rise_cm": again["v"].get("hip_rise_cm"), "hip_rise_flight_cm": again["v"].get("hip_rise_flight_cm")}

    # Image rows of the measured heights in the picture of the top of the jump, for drawing.
    t_show = reach["t"] if (reach is not None and reach.get("usable")) else ev.t_peak
    levels = va.levels
    levels["t_show"] = float(t_show)
    levels["ground_y"] = ruler.floor(t_show)
    levels["ground_takeoff_y"] = ruler.floor(ev.t_takeoff)
    levels["ground_landing_y"] = ruler.floor(ev.t_landing)
    for key, name in (("hip_peak", "hip_peak_y"), ("hip_takeoff", "hip_takeoff_y"), ("hip_standing", "standing_hip_y"),
                      ("feet_peak", "feet_peak_y"), ("hand_peak", "hand_peak_y"), ("hand_standing", "standing_hand_y")):
        if key in heights_m and np.isfinite(heights_m[key]):
            levels[name] = ruler.row_of(heights_m[key], t_show)
    if hand is not None:
        levels["t_hand_peak"] = hand["t"]

    # ---- countermovement ----
    if np.isfinite(ev.standing_hip_y):
        va.hip_height_cm = 100.0 * (ev.standing_hip_y - hip_s) / scale
        if np.isfinite(ev.lowest_hip_y):
            v["cm_depth_cm"] = 100.0 * (ev.lowest_hip_y - ev.standing_hip_y) / scale
    if approach and np.isfinite(phases.t_plant):
        dip_start = phases.t_plant - 0.05      # approach jump: the dip happens during the plant
    else:
        dip_start = ev.t_start if np.isfinite(ev.t_start) else ev.t_lowest - 0.6
    if np.isfinite(ev.t_lowest):
        for name in ("hip", "knee", "ankle", "trunk"):
            v[f"{name}_lowest_deg"] = of(name).at(name, ev.t_lowest)
        idx = _window(t, dip_start, ev.t_takeoff)
        if len(idx) and np.isfinite(leg.angle["knee"][idx]).any():
            v["knee_min_deg"] = float(np.nanmin(leg.angle["knee"][idx]))

    # ---- extension at takeoff ----
    for name in ("hip", "knee", "ankle", "arm"):
        v[f"{name}_takeoff_deg"] = of(name).at(name, ev.t_takeoff)
    if np.isfinite(ev.t_lowest):
        push = _window(t, ev.t_lowest, ev.t_takeoff + 0.03)
        for name in ("hip", "knee", "ankle"):
            peak, when = _nanmax_with_time(t, leg.velocity[name], push)
            v[f"{name}_peak_velocity_dps"] = peak
            v[f"{name}_peak_velocity_time_s"] = when - ev.t_takeoff
            low, takeoff = v.get(f"{name}_lowest_deg", float("nan")), v[f"{name}_takeoff_deg"]
            v[f"{name}_rom_deg"] = takeoff - low
        if np.isfinite(v["hip_rom_deg"]) and np.isfinite(v["knee_rom_deg"]) and v["hip_rom_deg"] + v["knee_rom_deg"] > 1:
            v["hip_share"] = v["hip_rom_deg"] / (v["hip_rom_deg"] + v["knee_rom_deg"])

    # ---- arm swing ----
    swing_start = dip_start - 0.3
    swing = _window(t, swing_start, ev.t_takeoff)
    arm = angles.angle["arm"]
    if len(swing) and np.isfinite(arm[swing]).any():
        v["arm_min_deg"] = float(np.nanmin(arm[swing]))
        v["arm_max_deg"] = float(np.nanmax(arm[swing]))
        v["arm_range_deg"] = v["arm_max_deg"] - v["arm_min_deg"]
        peak, when = _nanmax_with_time(t, angles.velocity["arm"], _window(t, swing_start, ev.t_takeoff + 0.1))
        v["arm_peak_velocity_dps"] = peak
        v["arm_peak_velocity_time_s"] = when - ev.t_takeoff

    # ---- every joint of both body sides ----
    around = (t >= dip_start - 0.2) & (t <= ev.t_landing + 0.2)
    dip = _window(t, dip_start, ev.t_takeoff)
    for s, series in sides.items():
        v[f"{s}_visibility"] = side_visibility(pose, s, around)
        for name in ("hip", "knee", "ankle"):
            if np.isfinite(ev.t_lowest):
                v[f"{s}_{name}_lowest_deg"] = series.at(name, ev.t_lowest)
            v[f"{s}_{name}_takeoff_deg"] = series.at(name, ev.t_takeoff)
            if len(dip) and np.isfinite(series.angle[name][dip]).any():
                v[f"{s}_{name}_min_deg"] = float(np.nanmin(series.angle[name][dip]))
        a = series.angle["arm"]
        v[f"{s}_arm_takeoff_deg"] = series.at("arm", ev.t_takeoff)
        if len(swing) and np.isfinite(a[swing]).any():
            v[f"{s}_arm_min_deg"] = float(np.nanmin(a[swing]))
            v[f"{s}_arm_range_deg"] = float(np.nanmax(a[swing]) - np.nanmin(a[swing]))
    # Was the measured leg really seen, or mostly guessed by the model behind the other leg?
    v["takeoff_leg_seen"] = 1.0 if (leg_side == side or v[f"{leg_side}_visibility"] >= SIDE_SEEN) else 0.0
    if phases.takeoff_feet in ("left", "right"):
        free = OTHER[phases.takeoff_feet]
        v["free_leg_hip_takeoff_deg"] = sides[free].at("hip", ev.t_takeoff)

    # ---- landing ----
    knee_landing = leg.at("knee", ev.t_landing)
    v["knee_landing_deg"] = knee_landing
    v["landing_knee_bend_deg"] = v["knee_takeoff_deg"] - knee_landing

    # ---- approach and travel ----
    if np.isfinite(phases.approach_travel_body):
        v["approach_travel_body"] = phases.approach_travel_body
    if np.isfinite(phases.flight_travel_body):
        v["flight_travel_body"] = abs(phases.flight_travel_body)
        v["flight_distance_cm"] = 100.0 * abs(phases.flight_travel_body) * ev.body_px / scale
    if approach and np.isfinite(phases.approach_speed_body):
        v["approach_speed_ms"] = phases.approach_speed_body * ev.body_px / scale
    v["moved_in_depth"] = 1.0 if (abs(phases.depth_change) > DEPTH_CHANGE or ruler.moving) else 0.0
    if "flight_distance_cm" in v and v["jump_height_cm"] > 1.0:
        # Direction of the takeoff: sideways speed (distance / flight time) against upward
        # speed (g x flight time / 2). With height = g x time² / 8 this is distance / (4 x height).
        v["takeoff_angle_deg"] = float(np.degrees(np.arctan2(v["flight_distance_cm"], 4.0 * v["jump_height_cm"])))
    body_cm = 100.0 * (body_height_m or v["body_height_est_m"])
    if np.isfinite(v.get("cm_depth_cm", np.nan)) and body_cm > 0:
        v["cm_depth_rel"] = v["cm_depth_cm"] / body_cm
    # Pause at the lowest point: how long the hips stand almost still there.
    if np.isfinite(ev.t_lowest) and np.isfinite(scale) and scale > 0:
        hip_speed = np.abs(smooth(fill_gaps(hip_y(pose), gap), pose.fps, window_s=0.11, poly=2, deriv=1)) / scale
        i = int(np.argmin(np.abs(t - ev.t_lowest)))
        slow = np.isfinite(hip_speed) & (hip_speed < PAUSE_SPEED_MS) & (t >= dip_start) & (t <= ev.t_takeoff)
        if slow[i]:
            a = b = i
            while a > 0 and slow[a - 1]:
                a -= 1
            while b < len(t) - 1 and slow[b + 1]:
                b += 1
            v["pause_s"] = float(t[b] - t[a])
        else:
            v["pause_s"] = 0.0

    # ---- remarks on the measurement: each one names the numbers it is about ----
    if not ev.fit_used:
        reason = ("Hip motion confirms the jump, but the feet do not follow a clean flight arc"
                  if ev.hip_confirmed else
                  "The flight of the feet did not follow a clean curve (legs pulled up or feet hidden)")
        flags.append(flag("fit", "warning", reason + ", so the flight time and the height "
                          "estimated from it are rougher.", "flight"))
    move = _window(t, dip_start - 0.2, ev.t_landing + 0.2)
    if len(move) and pose.valid[move].mean() < 0.9:
        flags.append(flag("lost", "warning", "The skeleton was lost during part of the jump.", "all"))
    if np.isfinite(v["landing_knee_bend_deg"]) and v["landing_knee_bend_deg"] > 25:
        flags.append(flag("bent_landing", "warning", "Landed with bent knees: that keeps you in the air longer, so the "
                          "height estimated from the flight time is too large.", "flight"))
    shoulders = np.abs(pose.point("left_shoulder")[:, 0] - pose.point("right_shoulder")[:, 0])
    torso = np.linalg.norm(pose.point(f"{side}_shoulder") - pose.point(f"{side}_hip"), axis=1)
    ratio = np.nanmedian(shoulders[move] / torso[move]) if len(move) else float("nan")
    v["side_on_ratio"] = float(ratio)
    v["side_view"] = 0.0 if (np.isfinite(ratio) and ratio > 0.45) else 1.0
    if v["side_view"] < 0.5:
        flags.append(flag("not_side_on", "info", "Filmed from the front or at an angle: heights and timing are measured "
                          "as usual, but joint angles are not reliable. Film from the side for technique tips.", "angles"))
    if ruler.source == "depth" and (ruler.moving or abs(phases.depth_change) > DEPTH_CHANGE):
        flags.append(flag("toward_camera", "info", "The athlete moved towards or away from the camera. The depth camera "
                          "followed the distance, so heights are measured with the picture scale of each moment. "
                          "Approach speed and horizontal distance only see movement across the picture.", "distances"))
    elif abs(phases.depth_change) > DEPTH_CHANGE:
        flags.append(flag("toward_camera", "warning", "The athlete came towards the camera (or moved away) and no depth "
                          "camera followed the distance, so heights measured in the picture, approach speed and "
                          "horizontal distance are less exact here.", "reach", "hips", "distances"))
    if len(flight):
        margin = 0.01
        pts = pose.xy[flight]
        outside = ((pts[:, :, 0] < margin * pose.width) | (pts[:, :, 0] > (1 - margin) * pose.width)
                   | (pts[:, :, 1] < margin * pose.height) | (pts[:, :, 1] > (1 - margin) * pose.height))

        def left_picture(*parts: str) -> bool:
            idx = [IDX[f"{s}_{part}"] for s in ("left", "right") for part in parts]
            return bool(np.nanmean(outside[:, idx].any(axis=1)) > 0.2)

        if left_picture("ankle", "heel", "foot_index"):
            flags.append(flag("out_of_frame", "warning", "The feet left the picture during the flight, so takeoff and "
                              "landing are timed less exactly.", "flight", "contact"))
        if left_picture("wrist", "index", "pinky", "thumb") and not (va.reach and va.reach.get("usable")):
            flags.append(flag("hands_out", "info", "A hand left the picture during the flight.", "reach"))
    if v["takeoff_leg_seen"] < 0.5:
        flags.append(flag("takeoff_leg_hidden", "warning", f"The takeoff leg ({leg_side}) is the one away from the camera "
                          "and mostly hidden behind the other leg, so its knee and hip angles are the model's guess. "
                          "Film from the takeoff-leg side for tips about the legs.", "angles"))
    if phases.takeoff_feet == "unknown":
        flags.append(flag("feet_unclear", "info", "The feet could not be followed cleanly before takeoff, so the takeoff "
                          "foot and the ground contact time are missing.", "contact"))
    if source == "assumed":
        flags.append(flag("scale", "warning", "No body height is known for this jump, so centimetres use an assumed "
                          "height of 1.75 m. Choose the athlete to get real values.", "reach", "hips", "distances"))
    if pose.fps < 50:
        step_cm = 100.0 * G * T / 4.0 / pose.fps   # effect of one frame of timing error
        flags.append(flag("fps", "info", f"Flight time measured at {pose.fps:.0f} pictures per second: one picture of "
                          f"timing error is about {step_cm:.1f} cm in the height estimated from it.", "flight"))
    va.profile = jumper_profile(v)
    if va.profile is not None:
        v["profile_index"] = va.profile["index"]
    return va


RECENT_CONTACT_MAX = 1.5   # seconds: a longer "contact" means the athlete was standing there
