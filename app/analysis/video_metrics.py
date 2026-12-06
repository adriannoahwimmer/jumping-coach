"""Jump metrics from the skeleton of one clip: the two jump heights and the joint angles.

Order of work:
  1. Find the jump in the clip (video_events). Everything else is measured around it, so a
     long clip with walking before and after gives the same numbers as a short one.
  2. Where the jump starts (jump_phases: a standing start or the plant after an approach).
     Only used to know from when to measure the dip and the arm swing; not shown.
  3. Heights: from the flight time, and at the hand against the standing reach.
  4. Joint angles of both body sides (hip, knee, ankle) and the arm swing.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from app.analysis.angles import (AngleSeries, choose_side, compute_angles, fill_gaps, interp_at, side_visibility,
                                 smooth)
from app.analysis.heights import SAME_DISTANCE, find_reach_stance, jump_reach, segments_px, standing_measures, tip_peak
from app.analysis.jump_phases import DEPTH_CHANGE, JumpPhases, analyse_phases
from app.analysis.perspective import Ruler, build_ruler
from app.analysis.pose import IDX, PoseSeries
from app.analysis.video_events import G, SHOULDER_TO_ANKLE, JumpEvents, detect_jump, hip_y

ASSUMED_BODY_HEIGHT_M = 1.75
HEADROOM_WANTED_CM = 90.0  # picture wanted above the standing hand, so that a high jump stays visible
REACH_MAX_SHORT_CM = 8.0   # the hand may rise at most this much less than the body (an arm not quite stretched)
REACH_MAX_EXTRA_CM = 40.0  # the hand may rise this much more than the body before it is called implausible
SIDES = ("left", "right")
JOINTS = ("hip", "knee", "ankle")


@dataclass
class VideoAnalysis:
    status: str                      # "ok", "reach" (standing reach only), "no_person" or "no_jump"
    message: str = ""
    stream: str = ""
    fps: float = 0.0
    side: str = ""                   # body side facing the camera
    facing: int = 1
    events: JumpEvents | None = None
    sides: dict[str, AngleSeries] = field(default_factory=dict)   # angles of both body sides
    phases: JumpPhases | None = None
    values: dict[str, float] = field(default_factory=dict)   # every number as a plain number
    flags: list[dict] = field(default_factory=list)          # {"key", "level", "text", "about"}
    notes: dict[str, str] = field(default_factory=dict)      # short texts about how something was measured
    px_per_m: float = float("nan")
    scale_source: str = ""           # "standing reach", "profile", "body height", "gravity" or "assumed"
    stance: dict | None = None       # standing reach found in this clip (pixels and body proportions)
    reach: dict | None = None        # standing reach, jump reach and gain in cm
    levels: dict[str, float] = field(default_factory=dict)   # image y of the lines drawn into the pictures
    ruler: Ruler | None = None       # floor row and pixels per metre at the athlete, per sample
    dip_start: float = float("nan")  # from here on the dip and the arm swing are measured

    @property
    def confidence(self) -> str:
        warnings = sum(1 for f in self.flags if f["level"] == "warning")
        if any(f["level"] == "critical" for f in self.flags) or warnings >= 2:
            return "low"
        return "medium" if warnings == 1 else "high"


def flag(key: str, level: str, text: str, *about: str) -> dict:
    """A remark about the measurement. `about` names the numbers it concerns:
    "reach" (height at the hand), "flight" (flight time and the height from it),
    "angles" (joint angles, arm swing) or "all". A remark only lowers the confidence of
    the numbers it is about."""
    return {"key": key, "level": level, "text": text, "about": list(about)}


def _window(t: np.ndarray, t0: float, t1: float) -> np.ndarray:
    return np.flatnonzero((t >= t0) & (t <= t1))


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


def _reach_only(pose: PoseSeries, side: str, stance: dict, body_height_m: float | None,
                tape_reach_m: float | None = None) -> VideoAnalysis:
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
                 # How far the hand can rise before it leaves the picture, at this distance from the camera.
                 "headroom_cm": 100.0 * top_row / scale}
    if standing["tip_m"]:
        va.values["standing_touch_cm"] = 100.0 * standing["tip_m"]
        va.values["camera_touch_cm"] = 100.0 * standing["camera_tip_m"]
    va.notes["ref_kind"] = standing["ref_kind"]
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


def _measure_reach(pose: PoseSeries, ev: JumpEvents, ruler: Ruler, standing: dict | None, hand: dict | None,
                   detail, hip_s: np.ndarray) -> dict:
    """The hand above the floor at the top of the jump, against the standing reach; and the
    hips' rise after takeoff, which is only used to check the hand's value."""
    t = pose.t
    out: dict = {"v": {}, "m": {}, "reach": None}
    v, m = out["v"], out["m"]
    flight = _window(t, ev.t_takeoff, ev.t_landing)
    hip_h = ruler.heights_m(hip_s)
    if len(flight) and np.isfinite(hip_h[flight]).any():
        hip_peak = float(np.nanmax(hip_h[flight]))
        hip_takeoff = ruler.height_m(interp_at(t, hip_s, ev.t_takeoff), ev.t_takeoff)
        if np.isfinite(hip_takeoff):
            v["hip_rise_flight_cm"] = 100.0 * (hip_peak - hip_takeoff)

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
                 calibration: dict | None = None, detail=None, tape_reach_m: float | None = None) -> VideoAnalysis:
    """All numbers of one clip.

    `calibration` are the body proportions from the athlete's profile (standing reach
    measured in an earlier clip); see heights.py. `detail` are the close-up measurements of
    this clip (top of the head, fingertips; detail.py). `tape_reach_m` is the athlete's
    standing reach measured with a tape, when entered.
    """
    if pose.valid.sum() < 10:
        return VideoAnalysis("no_person", "No person was found in this clip.", stream=pose.stream, fps=pose.fps)
    side, ev = _find_jump(pose)
    if not ev.found:
        stance = find_reach_stance(pose, side, detail=detail)
        if stance is not None:
            return _reach_only(pose, side, stance, body_height_m, tape_reach_m)
        va = VideoAnalysis("no_jump", stream=pose.stream, fps=pose.fps, side=side, events=ev)
        if "no person" in ev.reason:
            va.status = "no_person"
        elif lower_body_visible(pose, side) < 0.5 and "middle of the jump" not in ev.reason:
            va.status = "no_person"
            va.message = "The whole body must be in the picture: legs or feet are not visible."
            return va
        va.message = ev.reason[:1].upper() + ev.reason[1:] + "."
        return va

    sides = {s: compute_angles(pose, s) for s in SIDES}
    phases = analyse_phases(pose, ev, side)
    va = VideoAnalysis("ok", stream=pose.stream, fps=pose.fps, side=side, facing=sides[side].facing, events=ev,
                       sides=sides, phases=phases)
    t = pose.t
    v = va.values
    flags = va.flags
    approach = phases.jump_type != "standing"

    # ---- height from flight time ----
    T = ev.flight_time
    v["flight_time_s"] = T
    v["jump_height_cm"] = 100.0 * G * T * T / 8.0
    v["fps"] = pose.fps

    # ---- picture scale and floor: pixels to metres at the athlete ----
    # The metres come, best first, from: the athlete measured standing (in this clip or in
    # the profile); the entered body height with average body proportions; gravity (the
    # curvature of the flight parabola, noisy at 30 pictures per second); an assumed height.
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
    ruler = build_ruler(pose, ev, chain_m=chain_m, jump_chain_px=jump_chain, source=source, const_scale=const_scale)
    scale = ruler.scale(ev.t_takeoff)
    va.ruler = ruler
    va.px_per_m, va.scale_source, va.stance = float(scale), source, stance
    v["body_height_est_m"] = ev.body_px / scale

    # ---- height at the hand, against the standing reach ----
    gap = max(1, int(0.08 * pose.fps))
    hip_s = smooth(fill_gaps(hip_y(pose), gap), pose.fps, window_s=0.07, poly=2)
    hand = jump_reach(pose, ev.t_takeoff, ev.t_landing)
    measured = _measure_reach(pose, ev, ruler, standing, hand, detail, hip_s)
    v.update(measured["v"])
    heights_m = measured["m"]
    reach = measured["reach"]
    if reach is not None:
        # About how exact: best when the athlete was measured standing on the same spot.
        reach["accuracy_cm"] = 2.0 if same_spot else 5.0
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
                              "distance from the camera than the calibration, or seen from the front), so it is not shown.",
                              "reach"))
        elif reach["cut_off"]:
            flags.append(flag("hand_cut_off", "info", "The hand left the picture at the top, so the height at the hand "
                              "could not be measured. Move the camera back or turn it upright (Rotate 90°).", "reach"))
        va.reach = reach
    if stance is not None and stance["tiptoe"]:
        flags.append(flag("tiptoe", "warning", "The heels looked lifted during the standing reach. Stand flat on both "
                          "feet for it, otherwise the jump height comes out too low.", "reach"))

    # Image rows of the measured heights in the picture of the top of the jump, for drawing.
    t_show = reach["t"] if (reach is not None and reach.get("usable")) else ev.t_peak
    levels = va.levels
    levels["t_show"] = float(t_show)
    levels["ground_y"] = ruler.floor(t_show)
    for key, name in (("hand_peak", "hand_peak_y"), ("hand_standing", "standing_hand_y")):
        if key in heights_m and np.isfinite(heights_m[key]):
            levels[name] = ruler.row_of(heights_m[key], t_show)
    if hand is not None:
        levels["t_hand_peak"] = hand["t"]

    # ---- joint angles of both body sides: deepest in the dip, and at takeoff ----
    if approach and np.isfinite(phases.t_plant):
        dip_start = phases.t_plant - 0.05      # approach jump: the dip happens during the plant
    else:
        dip_start = ev.t_start if np.isfinite(ev.t_start) else ev.t_lowest - 0.6
    va.dip_start = float(dip_start) if np.isfinite(dip_start) else float(ev.t_takeoff - 1.0)
    dip = _window(t, dip_start, ev.t_takeoff)
    swing = _window(t, dip_start - 0.3, ev.t_takeoff)
    around = (t >= dip_start - 0.2) & (t <= ev.t_landing + 0.2)
    for s, series in sides.items():
        v[f"{s}_visibility"] = side_visibility(pose, s, around)
        for name in JOINTS:
            if np.isfinite(ev.t_lowest):
                v[f"{s}_{name}_lowest_deg"] = series.at(name, ev.t_lowest)
            v[f"{s}_{name}_takeoff_deg"] = series.at(name, ev.t_takeoff)
            if len(dip) and np.isfinite(series.angle[name][dip]).any():
                v[f"{s}_{name}_min_deg"] = float(np.nanmin(series.angle[name][dip]))
        # Arm swing: the upper arm against the trunk, from its rearmost point to takeoff.
        a = series.angle["arm"]
        v[f"{s}_arm_takeoff_deg"] = series.at("arm", ev.t_takeoff)
        if len(swing) and np.isfinite(a[swing]).any():
            v[f"{s}_arm_min_deg"] = float(np.nanmin(a[swing]))
            v[f"{s}_arm_max_deg"] = float(np.nanmax(a[swing]))
            v[f"{s}_arm_range_deg"] = v[f"{s}_arm_max_deg"] - v[f"{s}_arm_min_deg"]
    knee_landing = sides[side].at("knee", ev.t_landing)
    v["knee_landing_deg"] = knee_landing
    v["landing_knee_bend_deg"] = sides[side].at("knee", ev.t_takeoff) - knee_landing

    # ---- remarks on the measurement: each one names the numbers it is about ----
    if not ev.fit_used:
        reason = ("Hip motion confirms the jump, but the feet do not follow a clean flight arc"
                  if ev.hip_confirmed else
                  "The flight of the feet did not follow a clean curve (legs pulled up or feet hidden)")
        flags.append(flag("fit", "warning", reason + ", so the flight time and the height "
                          "from it are rougher.", "flight"))
    move = _window(t, dip_start - 0.2, ev.t_landing + 0.2)
    if len(move) and pose.valid[move].mean() < 0.9:
        flags.append(flag("lost", "warning", "The skeleton was lost during part of the jump.", "all"))
    if np.isfinite(v["landing_knee_bend_deg"]) and v["landing_knee_bend_deg"] > 25:
        flags.append(flag("bent_landing", "warning", "Landed with bent knees: that keeps you in the air longer, so the "
                          "height from the flight time is too large.", "flight"))
    ratio = np.nanmedian(shoulders[move] / torso[move]) if len(move) else float("nan")
    v["side_on_ratio"] = float(ratio)
    v["side_view"] = 0.0 if (np.isfinite(ratio) and ratio > 0.45) else 1.0
    if v["side_view"] < 0.5:
        flags.append(flag("not_side_on", "info", "Filmed from the front or at an angle: heights and timing are measured "
                          "as usual, but joint angles are not reliable. Film from the side for the angles.", "angles"))
    if abs(phases.depth_change) > DEPTH_CHANGE:
        flags.append(flag("toward_camera", "warning", "The athlete came towards the camera (or moved away), so the height "
                          "at the hand is less exact here. Jump across the picture, at the distance of the calibration.",
                          "reach"))
    flight = _window(t, ev.t_takeoff, ev.t_landing)
    if len(flight):
        margin = 0.01
        pts = pose.xy[flight]
        outside = ((pts[:, :, 0] < margin * pose.width) | (pts[:, :, 0] > (1 - margin) * pose.width)
                   | (pts[:, :, 1] < margin * pose.height) | (pts[:, :, 1] > (1 - margin) * pose.height))

        def left_picture(*parts: str) -> bool:
            idx = [IDX[f"{s}_{part}"] for s in SIDES for part in parts]
            return bool(np.nanmean(outside[:, idx].any(axis=1)) > 0.2)

        if left_picture("ankle", "heel", "foot_index"):
            flags.append(flag("out_of_frame", "warning", "The feet left the picture during the flight, so takeoff and "
                              "landing are timed less exactly.", "flight"))
        if left_picture("wrist", "index", "pinky", "thumb") and not (va.reach and va.reach.get("usable")):
            flags.append(flag("hands_out", "info", "A hand left the picture during the flight.", "reach"))
    if source == "assumed":
        flags.append(flag("scale", "warning", "No body height is known for this jump, so centimetres use an assumed "
                          "height of 1.75 m. Choose the athlete to get real values.", "reach"))
    if pose.fps < 50:
        step_cm = 100.0 * G * T / 4.0 / pose.fps   # effect of one frame of timing error
        flags.append(flag("fps", "info", f"Flight time measured at {pose.fps:.0f} pictures per second: one picture of "
                          f"timing error is about {step_cm:.1f} cm in the height from it.", "flight"))
    return va
