"""Jump metrics from the skeleton of one clip: height, timing, joint angles, arm swing."""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from app.analysis.angles import AngleSeries, compute_angles, choose_side, fill_gaps, interp_at, smooth
from app.analysis.pose import IDX, PoseSeries
from app.analysis.video_events import G, JumpEvents, detect_jump, hip_y

ASSUMED_BODY_HEIGHT_M = 1.75


@dataclass
class VideoAnalysis:
    status: str                      # "ok", "no_person" or "no_jump"
    message: str = ""
    stream: str = ""
    fps: float = 0.0
    side: str = ""
    facing: int = 1
    events: JumpEvents | None = None
    angles: AngleSeries | None = None
    values: dict[str, float] = field(default_factory=dict)   # every metric as a plain number
    flags: list[dict] = field(default_factory=list)          # {"key", "level", "text"}
    px_per_m: float = float("nan")
    scale_source: str = ""           # "gravity", "body height" or "assumed"
    hip_height_cm: np.ndarray | None = None                  # hip above standing height

    @property
    def confidence(self) -> str:
        warnings = sum(1 for f in self.flags if f["level"] == "warning")
        if any(f["level"] == "critical" for f in self.flags) or warnings >= 2:
            return "low"
        return "medium" if warnings == 1 else "high"


def _window(t: np.ndarray, t0: float, t1: float) -> np.ndarray:
    return np.flatnonzero((t >= t0) & (t <= t1))


def _nanmax_with_time(t: np.ndarray, x: np.ndarray, idx: np.ndarray) -> tuple[float, float]:
    if len(idx) == 0 or not np.isfinite(x[idx]).any():
        return float("nan"), float("nan")
    i = idx[int(np.nanargmax(x[idx]))]
    return float(x[i]), float(t[i])


def lower_body_visible(pose: PoseSeries, side: str) -> float:
    """Fraction of frames in which hip, knee, ankle and foot of the camera side are in the picture."""
    if not pose.valid.any():
        return 0.0
    ok = np.ones(len(pose), bool)
    for name in ("hip", "knee", "ankle", "heel", "foot_index"):
        i = IDX[f"{side}_{name}"]
        x, y = pose.xy[:, i, 0], pose.xy[:, i, 1]
        with np.errstate(invalid="ignore"):
            ok &= (x >= 0) & (x <= pose.width) & (y >= 0) & (y <= pose.height) & (pose.vis[:, i] >= 0.5)
    return float(ok[pose.valid].mean())


def analyse_pose(pose: PoseSeries, body_height_m: float | None = None) -> VideoAnalysis:
    """All video metrics of one clip."""
    if pose.valid.sum() < 10:
        return VideoAnalysis("no_person", "No person was found in this clip.", stream=pose.stream, fps=pose.fps)
    side = choose_side(pose)
    if lower_body_visible(pose, side) < 0.5:
        return VideoAnalysis("no_person", "The whole body must be in the picture: legs or feet are not visible.",
                             stream=pose.stream, fps=pose.fps, side=side)
    angles = compute_angles(pose, side)
    ev = detect_jump(pose, side)
    va = VideoAnalysis("ok", stream=pose.stream, fps=pose.fps, side=side, facing=angles.facing, events=ev, angles=angles)
    if not ev.found:
        va.status = "no_person" if "no person" in ev.reason else "no_jump"
        va.message = ev.reason[:1].upper() + ev.reason[1:] + "."
        return va

    t = pose.t
    v = va.values
    flags = va.flags

    # ---- height and timing ----
    T = ev.flight_time
    v["flight_time_s"] = T
    v["jump_height_cm"] = 100.0 * G * T * T / 8.0
    v["fps"] = pose.fps
    if np.isfinite(ev.t_start):
        ttt = ev.t_takeoff - ev.t_start
        if 0.15 <= ttt <= 3.0:
            v["time_to_takeoff_s"] = ttt
            v["rsi_mod"] = (v["jump_height_cm"] / 100.0) / ttt

    # ---- picture scale (pixels per metre) ----
    # Best first: the athlete's entered height; then gravity (the curvature of the flight
    # parabola, noisy at 30 pictures per second); last an assumed height.
    if body_height_m:
        scale, source = ev.body_px / body_height_m, "body height"
    elif np.isfinite(ev.px_per_m) and 1.35 <= ev.body_px / ev.px_per_m <= 2.25:
        scale, source = ev.px_per_m, "gravity"
    else:
        scale, source = ev.body_px / ASSUMED_BODY_HEIGHT_M, "assumed"
    va.px_per_m, va.scale_source = float(scale), source
    v["body_height_est_m"] = ev.body_px / scale

    # ---- countermovement ----
    hip_s = smooth(fill_gaps(hip_y(pose), max(1, int(0.08 * pose.fps))), pose.fps, window_s=0.07, poly=2)
    if np.isfinite(ev.standing_hip_y):
        va.hip_height_cm = 100.0 * (ev.standing_hip_y - hip_s) / scale
        if np.isfinite(ev.lowest_hip_y):
            v["cm_depth_cm"] = 100.0 * (ev.lowest_hip_y - ev.standing_hip_y) / scale
    if np.isfinite(ev.t_lowest):
        for name in ("hip", "knee", "ankle", "trunk"):
            v[f"{name}_lowest_deg"] = angles.at(name, ev.t_lowest)
        start = ev.t_start if np.isfinite(ev.t_start) else ev.t_lowest - 0.6
        idx = _window(t, start, ev.t_takeoff)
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
    start = (ev.t_start if np.isfinite(ev.t_start) else ev.t_takeoff - 0.8) - 0.3
    swing = _window(t, start, ev.t_takeoff)
    arm = angles.angle["arm"]
    if len(swing) and np.isfinite(arm[swing]).any():
        v["arm_min_deg"] = float(np.nanmin(arm[swing]))
        v["arm_max_deg"] = float(np.nanmax(arm[swing]))
        v["arm_range_deg"] = v["arm_max_deg"] - v["arm_min_deg"]
        peak, when = _nanmax_with_time(t, angles.velocity["arm"], _window(t, start, ev.t_takeoff + 0.1))
        v["arm_peak_velocity_dps"] = peak
        v["arm_peak_velocity_time_s"] = when - ev.t_takeoff

    # ---- landing ----
    knee_landing = angles.at("knee", ev.t_landing)
    v["knee_landing_deg"] = knee_landing
    v["landing_knee_bend_deg"] = v["knee_takeoff_deg"] - knee_landing

    # ---- quality flags ----
    if not ev.fit_used:
        flags.append({"key": "fit", "level": "warning",
                      "text": "The flight could not be fitted cleanly (legs tucked or feet hidden), "
                              "so the jump height is a rougher estimate."})
    move = _window(t, (ev.t_start if np.isfinite(ev.t_start) else ev.t_takeoff - 0.8) - 0.2, ev.t_landing + 0.2)
    if len(move) and pose.valid[move].mean() < 0.9:
        flags.append({"key": "lost", "level": "warning",
                      "text": "The skeleton was lost during part of the jump."})
    if np.isfinite(v["landing_knee_bend_deg"]) and v["landing_knee_bend_deg"] > 25:
        flags.append({"key": "bent_landing", "level": "warning",
                      "text": "Landed with bent knees: the flight-time method then overestimates the height."})
    shoulders = np.abs(pose.point("left_shoulder")[:, 0] - pose.point("right_shoulder")[:, 0])
    torso = np.linalg.norm(pose.point(f"{side}_shoulder") - pose.point(f"{side}_hip"), axis=1)
    ratio = np.nanmedian(shoulders[move] / torso[move]) if len(move) else float("nan")
    v["side_on_ratio"] = float(ratio)
    if np.isfinite(ratio) and ratio > 0.45:
        flags.append({"key": "not_side_on", "level": "warning",
                      "text": "The athlete is not side-on to the camera; joint angles are less accurate."})
    flight = _window(t, ev.t_takeoff, ev.t_landing)
    if len(flight):
        margin = 0.01
        pts = pose.xy[flight][:, :, :]
        outside = ((pts[:, :, 0] < margin * pose.width) | (pts[:, :, 0] > (1 - margin) * pose.width)
                   | (pts[:, :, 1] < margin * pose.height) | (pts[:, :, 1] > (1 - margin) * pose.height))
        if np.nanmean(outside.any(axis=1)) > 0.2:
            flags.append({"key": "out_of_frame", "level": "warning",
                          "text": "Hands or feet left the picture during the jump."})
    if source == "assumed":
        flags.append({"key": "scale", "level": "info",
                      "text": "Distances in cm use an assumed body height of 1.75 m. Enter the athlete's height "
                              "for better values."})
    # Walking or stepping into the jump: sideways travel of the hip before takeoff.
    hip_x = (pose.point("left_hip")[:, 0] + pose.point("right_hip")[:, 0]) / 2
    x_takeoff = interp_at(t, hip_x, ev.t_takeoff)
    x_before = interp_at(t, hip_x, max(ev.t_takeoff - 0.9, t[0]))
    x_landing = interp_at(t, hip_x, ev.t_landing)
    if np.isfinite(x_takeoff) and np.isfinite(x_before):
        v["approach_travel_body"] = abs(x_takeoff - x_before) / ev.body_px
        if v["approach_travel_body"] > 0.30:
            flags.append({"key": "approach", "level": "warning",
                          "text": "The athlete stepped or walked into the jump. For comparable numbers: "
                                  "stand still first, then jump straight up."})
    if np.isfinite(x_takeoff) and np.isfinite(x_landing):
        v["flight_travel_body"] = abs(x_landing - x_takeoff) / ev.body_px
    if pose.fps < 50:
        step_cm = 100.0 * G * T / 4.0 / pose.fps   # effect of one frame of timing error
        flags.append({"key": "fps", "level": "info",
                      "text": f"Measured at {pose.fps:.0f} pictures per second: one picture of timing error "
                              f"is about {step_cm:.1f} cm of height."})
    return va
