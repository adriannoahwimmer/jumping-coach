"""What kind of jump was it, and how long were the feet on the ground before it.

Works on the skeleton of one clip plus the flight found by `video_events.detect_jump`.

A foot counts as "on the ground" while it is low (close to the local ground line) AND not
moving (heel or toe nearly still). The second condition matters: a swinging foot passes
close to the floor too. From the last ground contact of each foot before the flight follow

  jump type            standing / approach with two-foot takeoff / approach with one-foot takeoff
  takeoff foot         both, left or right
  ground contact time  from planting the foot for the jump until leaving the ground
  approach speed       how fast the hips travelled just before the plant

All thresholds are fractions of the athlete's body height, so they do not depend on how
large the athlete is in the picture. They are starting values chosen by us, not validated.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from app.analysis.angles import fill_gaps, interp_at, smooth
from app.analysis.pose import PoseSeries
from app.analysis.video_events import JumpEvents, _runs, body_size_series, lowest_foot_y, rolling_median

JUMP_TYPE_LABELS = {
    "standing": "Standing jump",
    "approach_two": "Approach jump · two-foot takeoff",
    "approach_one": "Approach jump · one-foot takeoff",
}

ON_GROUND_HEIGHT = 0.045   # body heights: a foot is "down" below this height above the ground line ...
ON_GROUND_SPEED = 0.9      # body heights per second: ... while heel or toe move slower than this
EARLY_LIFT_S = 0.10        # a foot that left the ground this long before takeoff did not push off
APPROACH_TRAVEL = 0.30     # hip travel in the second before takeoff that makes it an approach jump
STEP_TRAVEL = 0.15         # ... or this much, when a foot was also planted shortly before takeoff
RECENT_PLANT_S = 1.5       # a contact longer than this is "was standing there", not a plant
DEPTH_CHANGE = 0.15        # change of body size in the picture that means moving towards the camera


@dataclass
class FootContact:
    """Last ground contact of one foot before the flight."""
    touchdown: float = float("nan")    # seconds; NaN when the foot was already down at the start of the clip
    toe_off: float = float("nan")
    pushed: bool = False               # still on the ground at takeoff
    intervals: list[tuple[float, float]] = field(default_factory=list)   # every contact in the clip

    @property
    def duration(self) -> float:
        return self.toe_off - self.touchdown


@dataclass
class JumpPhases:
    jump_type: str = "standing"
    takeoff_feet: str = "both"                   # "both", "left", "right" or "unknown"
    contacts: dict[str, FootContact] = field(default_factory=dict)
    t_plant: float = float("nan")                # first foot planted for the jump (approach jumps)
    contact_time: float = float("nan")           # plant -> takeoff
    approach_speed_body: float = float("nan")    # body heights per second, before the plant
    approach_travel_body: float = float("nan")   # hip travel in the second before takeoff
    flight_travel_body: float = float("nan")     # hip travel takeoff -> landing (signed: + = picture right)
    depth_change: float = 0.0                    # relative change of body size before takeoff
    time_resolution: float = float("nan")        # seconds between two pictures

    @property
    def label(self) -> str:
        return JUMP_TYPE_LABELS[self.jump_type]


def _speed(point: np.ndarray, fps: float, gap: int) -> np.ndarray:
    vx = smooth(fill_gaps(point[:, 0], gap), fps, window_s=0.11, poly=2, deriv=1)
    vy = smooth(fill_gaps(point[:, 1], gap), fps, window_s=0.11, poly=2, deriv=1)
    return np.hypot(vx, vy)


def _tidy(mask: np.ndarray, hole: int) -> np.ndarray:
    """Close holes of up to `hole` samples and drop contacts of a single sample."""
    out = np.zeros(len(mask), bool)
    for i0, i1 in _runs(mask, max_gap=hole):
        if i1 > i0:
            out[i0:i1 + 1] = True
    return out


def ground_line(pose: PoseSeries, ev: JumpEvents) -> np.ndarray:
    """Image y of the floor under the athlete at every sample, the flight left out."""
    t = pose.t
    fps = pose.fps or 30.0
    gap = max(1, int(round(0.08 * fps)))
    low = smooth(fill_gaps(lowest_foot_y(pose), gap), fps, window_s=0.05, poly=2)
    low[(t > ev.t_takeoff - 0.02) & (t < ev.t_landing + 0.02)] = np.nan
    ground = rolling_median(t, low, 0.6)
    ok = np.isfinite(ground)
    if ok.any() and not ok.all():
        ground = np.interp(t, t[ok], ground[ok])
    return ground


def foot_down(pose: PoseSeries, ev: JumpEvents, side: str, ground: np.ndarray, body: np.ndarray) -> np.ndarray:
    """True for every sample in which this foot is on the ground."""
    fps = pose.fps or 30.0
    gap = max(1, int(round(0.08 * fps)))
    heel, toe = pose.point(f"{side}_heel"), pose.point(f"{side}_foot_index")
    low = smooth(fill_gaps(np.fmax(heel[:, 1], toe[:, 1]), gap), fps, window_s=0.05, poly=2)
    height = (ground - low) / body
    speed = np.fmin(_speed(heel, fps, gap), _speed(toe, fps, gap)) / body
    with np.errstate(invalid="ignore"):
        # The foot further from the camera stands a little higher in the picture than the
        # near one (perspective). Take that out: this foot's own resting height is its zero.
        resting = (speed < 0.5) & (np.abs(height) < 0.09)
        if resting.sum() >= 5:
            height = height - np.median(height[resting])
        down = (height < ON_GROUND_HEIGHT) & (speed < ON_GROUND_SPEED)
    return _tidy(down, hole=max(1, int(round(0.04 * fps))))


def analyse_phases(pose: PoseSeries, ev: JumpEvents, side: str) -> JumpPhases:
    """Jump type, takeoff foot, ground contact time and approach speed of the found jump."""
    t = pose.t
    fps = pose.fps or 30.0
    half = 0.5 / fps
    gap = max(1, int(round(0.08 * fps)))
    out = JumpPhases(time_resolution=1.0 / fps)
    body = body_size_series(pose, side)
    body = np.where(np.isfinite(body), body, ev.body_px)
    ground = ground_line(pose, ev)
    first_seen = float(t[np.flatnonzero(pose.valid)[0]]) if pose.valid.any() else float(t[0])

    for foot in ("left", "right"):
        down = foot_down(pose, ev, foot, ground, body)
        contact = FootContact(intervals=[(float(t[a] - half), float(t[b] + half)) for a, b in _runs(down)])
        before = [(a, b) for a, b in _runs(down) if t[a] <= ev.t_takeoff]
        if before:
            a, b = before[-1]
            raw_off = float(t[b] + half)
            contact.pushed = ev.t_takeoff - raw_off < EARLY_LIFT_S
            # A foot that pushed off left the ground at takeoff (known finer than one picture).
            contact.toe_off = float(ev.t_takeoff) if contact.pushed else raw_off
            if t[a] - first_seen > 2.5 / fps:
                contact.touchdown = float(t[a] - half)
        out.contacts[foot] = contact

    pushed = [foot for foot in ("left", "right") if out.contacts[foot].pushed]
    out.takeoff_feet = "both" if len(pushed) == 2 else pushed[0] if pushed else "unknown"

    # Sideways travel of the hips, and movement towards the camera (the athlete grows).
    hip_x = smooth(fill_gaps((pose.point("left_hip")[:, 0] + pose.point("right_hip")[:, 0]) / 2, gap), fps,
                   window_s=0.09, poly=2)
    t_before = max(ev.t_takeoff - 1.0, float(t[0]))
    x_takeoff, x_before, x_landing = (interp_at(t, hip_x, x) for x in (ev.t_takeoff, t_before, ev.t_landing))
    if np.isfinite(x_takeoff) and np.isfinite(x_before):
        out.approach_travel_body = abs(x_takeoff - x_before) / ev.body_px
    if np.isfinite(x_takeoff) and np.isfinite(x_landing):
        out.flight_travel_body = (x_landing - x_takeoff) / ev.body_px
    # Body size when stretched out (a crouch seen from the front shortens the legs in the
    # picture, so the largest values of a short span are compared, not single samples).
    seg = body_size_series(pose, side)

    def stretched(t0: float, t1: float) -> float:
        part = seg[(t >= t0) & (t <= t1) & np.isfinite(seg)]
        return float(np.percentile(part, 90)) if len(part) >= 3 else float("nan")

    size_takeoff, size_before = stretched(ev.t_takeoff - 0.15, ev.t_landing), stretched(t_before - 0.5, t_before + 0.1)
    if np.isfinite(size_takeoff) and np.isfinite(size_before) and size_before > 0:
        out.depth_change = float(size_takeoff / size_before - 1.0)

    # Approach or standing: the hips travelled, or a foot was planted shortly before takeoff.
    durations = {foot: out.contacts[foot].duration for foot in pushed}
    planted = [foot for foot in pushed if np.isfinite(durations[foot]) and durations[foot] < RECENT_PLANT_S]
    travel = out.approach_travel_body if np.isfinite(out.approach_travel_body) else 0.0
    approach = (travel > APPROACH_TRAVEL or abs(out.depth_change) > DEPTH_CHANGE
                or (bool(planted) and travel > STEP_TRAVEL))
    if not approach:
        out.jump_type = "standing"
        return out
    out.jump_type = "approach_one" if out.takeoff_feet in ("left", "right") else "approach_two"

    # Ground contact: from planting the first foot for this jump until takeoff.
    if planted:
        out.t_plant = min(out.contacts[foot].touchdown for foot in planted)
        out.contact_time = float(ev.t_takeoff - out.t_plant)
        hip_v = smooth(fill_gaps((pose.point("left_hip")[:, 0] + pose.point("right_hip")[:, 0]) / 2, gap), fps,
                       window_s=0.15, poly=2, deriv=1)
        sel = (t >= out.t_plant - 0.45) & (t <= out.t_plant - 0.05) & np.isfinite(hip_v)
        if sel.sum() >= 3:
            out.approach_speed_body = float(abs(np.mean(hip_v[sel])) / ev.body_px)
    return out
