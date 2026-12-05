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
from app.analysis.heights import calibrated_scale, find_reach_stance, jump_reach, reach_gain
from app.analysis.jump_phases import DEPTH_CHANGE, JumpPhases, analyse_phases
from app.analysis.pose import IDX, PoseSeries
from app.analysis.video_events import G, SHOULDER_TO_ANKLE, JumpEvents, detect_jump, hip_y, lowest_foot_y

ASSUMED_BODY_HEIGHT_M = 1.75
HEADROOM_WANTED_CM = 90.0  # picture wanted above the standing hand, so that a high jump stays visible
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


def _reach_only(pose: PoseSeries, side: str, stance: dict, body_height_m: float | None) -> VideoAnalysis:
    """Result for a clip that only holds a standing reach (the calibration of an athlete)."""
    va = VideoAnalysis("reach", stream=pose.stream, fps=pose.fps, side=side, stance=stance)
    scale = calibrated_scale(stance, None, stance["segments_px"], body_height_m)
    va.levels = {"ground_y": stance["ground_y"], "standing_hand_y": stance["hand_y"]}
    if scale is None:
        va.message = "Standing reach found. Enter the athlete's body height to get it in centimetres."
        return va
    va.px_per_m, va.scale_source = scale["px_per_m"], "standing reach"
    va.values = {"standing_reach_cm": scale["standing_reach_cm"], "reach_ratio": stance["reach_ratio"],
                 "seg_ratio": stance["seg_ratio"],
                 "hip_standing_cm": 100.0 * stance["hip_px"] / scale["px_per_m"],
                 # How far the hand can rise before it leaves the picture, at this distance from the camera.
                 "headroom_cm": 100.0 * stance["hand_y"] / scale["px_per_m"]}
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


def analyse_pose(pose: PoseSeries, body_height_m: float | None = None,
                 calibration: dict | None = None) -> VideoAnalysis:
    """All video metrics of one clip.

    `calibration` are the body proportions from the athlete's profile (standing reach
    measured in an earlier clip); see heights.py.
    """
    if pose.valid.sum() < 10:
        return VideoAnalysis("no_person", "No person was found in this clip.", stream=pose.stream, fps=pose.fps)
    side, ev = _find_jump(pose)
    if not ev.found:
        stance = find_reach_stance(pose, side)
        if stance is not None:
            return _reach_only(pose, side, stance, body_height_m)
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

    # ---- picture scale (pixels per metre) ----
    # Best first: the athlete measured standing (in this clip or in the profile); then the
    # entered body height with average body proportions; then gravity (the curvature of the
    # flight parabola, noisy at 30 pictures per second); last an assumed height.
    start_of_jump = min(x for x in (ev.t_start, phases.t_plant, ev.t_takeoff - 1.0) if np.isfinite(x))
    stance = find_reach_stance(pose, side, exclude=(start_of_jump - 0.2, ev.t_landing + 0.5))
    standing = calibrated_scale(stance, calibration, ev.body_px * SHOULDER_TO_ANKLE, body_height_m)
    if standing is not None:
        scale, source = standing["px_per_m"], "standing reach" if standing["source"] == "this clip" else "profile"
    elif body_height_m:
        scale, source = ev.body_px / body_height_m, "body height"
    elif np.isfinite(ev.px_per_m) and 1.35 <= ev.body_px / ev.px_per_m <= 2.25:
        scale, source = ev.px_per_m, "gravity"
    else:
        scale, source = ev.body_px / ASSUMED_BODY_HEIGHT_M, "assumed"
    va.px_per_m, va.scale_source, va.stance = float(scale), source, stance
    v["body_height_est_m"] = ev.body_px / scale

    # ---- heights measured in the picture ----
    gap = max(1, int(0.08 * pose.fps))
    hip_s = smooth(fill_gaps(hip_y(pose), gap), pose.fps, window_s=0.07, poly=2)
    feet_s = smooth(fill_gaps(lowest_foot_y(pose), gap), pose.fps, window_s=0.05, poly=2)
    flight = _window(t, ev.t_takeoff, ev.t_landing)
    levels = va.levels
    levels["ground_y"] = ev.ground_y
    if len(flight) and np.isfinite(hip_s[flight]).any():
        hip_peak = float(np.nanmin(hip_s[flight]))
        hip_takeoff = interp_at(t, hip_s, ev.t_takeoff)
        levels.update(hip_peak_y=hip_peak, hip_takeoff_y=hip_takeoff)
        if np.isfinite(hip_takeoff):
            v["hip_rise_flight_cm"] = 100.0 * (hip_takeoff - hip_peak) / scale
        # Hip level when standing upright: measured standing (best), or just before a standing jump.
        if standing is not None and np.isfinite(standing["hip_px"]):
            standing_hip = ev.ground_y - standing["hip_px"]
            va.notes["hip_standing"] = ("the standing reach in this clip" if standing["source"] == "this clip"
                                        else "the standing reach stored in the profile")
        elif not approach and np.isfinite(ev.standing_hip_y):
            standing_hip = ev.standing_hip_y
            va.notes["hip_standing"] = "the moment of standing still just before the dip"
        else:
            standing_hip = float("nan")
        if np.isfinite(standing_hip):
            rise = 100.0 * (standing_hip - hip_peak) / scale
            # At takeoff the hips are already higher than when standing flat (stretched onto the
            # toes), so the rise above standing cannot be smaller than the rise after takeoff.
            # If it is, that "standing" level was not the athlete standing upright.
            if rise >= max(3.0, v.get("hip_rise_flight_cm", 0.0) - 3.0):
                levels["standing_hip_y"] = standing_hip
                v["hip_rise_cm"] = rise
                v["hip_standing_cm"] = 100.0 * (ev.ground_y - standing_hip) / scale
                v["hip_peak_cm"] = 100.0 * (ev.ground_y - hip_peak) / scale
            else:
                flags.append(flag("hips_unclear", "info", "The height at the hips is not shown: the athlete was not "
                                  "standing upright at the moment taken as standing.", "hips"))
    middle = _window(t, ev.t_takeoff + T / 3, ev.t_landing - T / 3)
    if len(middle) and np.isfinite(feet_s[middle]).any():
        # Middle third of the flight (within 3 % of the top of a parabola): one stray
        # foot marker cannot decide the value.
        feet_peak = float(np.nanmedian(feet_s[middle]))
        levels["feet_peak_y"] = feet_peak
        v["foot_clearance_cm"] = 100.0 * (ev.ground_y - feet_peak) / scale

    hand = jump_reach(pose, ev.t_takeoff, ev.t_landing, ev.ground_y)
    if hand is not None:
        levels.update(hand_peak_y=hand["hand_y"], t_hand_peak=hand["t"])
    reach = reach_gain(standing, hand)
    if reach is not None:
        levels["standing_hand_y"] = ev.ground_y - standing["standing_px"]
        v["standing_reach_cm"] = reach["standing_reach_cm"]
        usable = reach["above_head"] and not reach["cut_off"] and 3.0 <= reach["gain_cm"] <= 150.0
        reach["usable"] = bool(usable)
        if usable:
            v["jump_reach_cm"] = reach["jump_reach_cm"]
            v["reach_jump_cm"] = reach["gain_cm"]
            if reach["gain_cm"] < v["jump_height_cm"] - 3.0:
                flags.append(flag("reach_low", "warning", "The hand rose less than the body did: the arm was probably "
                                  "not fully stretched at the top, or the standing reach was taken on tiptoes.", "reach"))
        elif reach["cut_off"]:
            flags.append(flag("hand_cut_off", "info", "The hand left the picture at the top, so the height at the hand "
                              "could not be measured. Move the camera back or turn it upright (Rotate 90°).", "reach"))
        va.reach = reach
    if stance is not None and stance["tiptoe"]:
        flags.append(flag("tiptoe", "warning", "The heels looked lifted during the standing reach. Stand flat on both "
                          "feet for it, otherwise the jump height comes out too low.", "reach"))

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
            v[f"{name}_lowest_deg"] = angles.at(name, ev.t_lowest)
        idx = _window(t, dip_start, ev.t_takeoff)
        if len(idx) and np.isfinite(angles.angle["knee"][idx]).any():
            v["knee_min_deg"] = float(np.nanmin(angles.angle["knee"][idx]))

    # ---- extension at takeoff ----
    for name in ("hip", "knee", "ankle", "arm"):
        v[f"{name}_takeoff_deg"] = angles.at(name, ev.t_takeoff)
    if np.isfinite(ev.t_lowest):
        push = _window(t, ev.t_lowest, ev.t_takeoff + 0.03)
        for name in ("hip", "knee", "ankle"):
            peak, when = _nanmax_with_time(t, angles.velocity[name], push)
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
    if phases.takeoff_feet in ("left", "right"):
        free = OTHER[phases.takeoff_feet]
        v["free_leg_hip_takeoff_deg"] = sides[free].at("hip", ev.t_takeoff)

    # ---- landing ----
    knee_landing = angles.at("knee", ev.t_landing)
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

    # ---- remarks on the measurement: each one names the numbers it is about ----
    if not ev.fit_used:
        flags.append(flag("fit", "warning", "The flight of the feet did not follow a clean curve (legs pulled up or feet "
                          "hidden), so the flight time, and the height estimated from it, is rougher.", "flight"))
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
    if abs(phases.depth_change) > DEPTH_CHANGE:
        flags.append(flag("toward_camera", "warning", "The athlete came towards the camera (or moved away) during the "
                          "approach. Approach speed and horizontal distance only see movement across the picture and "
                          "are less exact here. The jump height is not affected.", "distances"))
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
