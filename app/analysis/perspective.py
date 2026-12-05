"""Pixels to metres at the athlete, at every moment of a jump: the `Ruler`.

A camera sees a person larger the closer they are, and it sees the floor under them lower
in the picture. A height in the picture is therefore only a height in metres together with
two things that belong to the same moment:

    floor row       the image row of the floor under the athlete
    pixels/metre    the picture scale at the athlete's distance

    height of a point = (floor row - row of the point) / pixels per metre

Where they come from:

  floor row      While the feet are on the ground: the feet. During the flight: a straight
                 line in time from the floor under the feet at takeoff to the floor under
                 the feet at landing. (In the air nothing pushes the athlete forwards or
                 backwards, so the distance to the camera changes evenly.)
  pixels/metre   With the depth camera: focal length / measured distance to the athlete, at
                 every moment, so running towards the camera is followed. Without it: one
                 value for the whole jump, from the athlete's body length in the picture.

Simplifications: the camera does not move during the clip, a point of the body is as far
from the camera as the trunk, and without the depth camera the athlete is taken to stay at
one distance during the jump.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass
class Ruler:
    """Floor row and pixels per metre at the athlete, for every sample of a clip."""
    t: np.ndarray
    floor_y: np.ndarray        # image row of the floor under the athlete
    px_per_m: np.ndarray       # picture scale at the athlete
    source: str                # where the metres come from: "depth", "standing reach", "profile", "body height", ...
    moving: bool = False       # the athlete's distance to the camera changed during the flight (depth camera only)
    notes: dict | None = None

    def floor(self, time: float) -> float:
        return _at(self.t, self.floor_y, time)

    def scale(self, time: float) -> float:
        return _at(self.t, self.px_per_m, time)

    def height_m(self, y: float, time: float) -> float:
        """Height above the floor of a point seen in image row y at that time."""
        scale = self.scale(time)
        return (self.floor(time) - y) / scale if np.isfinite(scale) and scale > 0 else float("nan")

    def heights_m(self, y: np.ndarray) -> np.ndarray:
        """Height above the floor of a point for every sample (y: one image row per sample)."""
        with np.errstate(invalid="ignore", divide="ignore"):
            return (self.floor_y - y) / self.px_per_m

    def row_of(self, height_m: float, time: float) -> float:
        """Image row in which a point of that height above the floor appears at that time."""
        return self.floor(time) - height_m * self.scale(time)


def _at(t: np.ndarray, x: np.ndarray, time: float) -> float:
    ok = np.isfinite(x)
    if not ok.any() or not np.isfinite(time):
        return float("nan")
    return float(np.interp(time, t[ok], x[ok]))


def flight_line(t: np.ndarray, t_takeoff: float, t_landing: float, at_takeoff: float, at_landing: float) -> np.ndarray:
    """A value that changes evenly from takeoff to landing (NaN outside the flight)."""
    out = np.full(len(t), np.nan)
    air = (t >= t_takeoff) & (t <= t_landing)
    span = max(t_landing - t_takeoff, 1e-6)
    out[air] = at_takeoff + (at_landing - at_takeoff) * (t[air] - t_takeoff) / span
    return out


def _straight(t: np.ndarray, x: np.ndarray, sel: np.ndarray) -> np.ndarray | None:
    """x over the selected samples as a straight line in time, single wrong values left out."""
    use = sel & np.isfinite(x)
    if use.sum() < 4:
        return None
    tt, xx = t[use], x[use]
    for _ in range(2):
        a, b = np.polyfit(tt - tt[0], xx, 1)
        rest = xx - (a * (tt - tt[0]) + b)
        spread = 1.4826 * np.median(np.abs(rest)) + 1e-9
        keep = np.abs(rest) <= 3.0 * spread
        if keep.all() or keep.sum() < 4:
            break
        tt, xx = tt[keep], xx[keep]
    a, b = np.polyfit(tt - tt[0], xx, 1)
    return a * (t - tt[0]) + b


def build_ruler(pose, ev, *, chain_m: float | None, jump_chain_px: float, source: str,
                const_scale: float | None = None, distance_m: np.ndarray | None = None,
                focal_px: float | None = None) -> Ruler:
    """Floor row and picture scale for every sample of a clip with a found jump.

    chain_m        the athlete's shoulder-hip-knee-ankle length in metres (from the standing
                   measurement or the body height), or None
    jump_chain_px  the same length in pixels around the jump
    const_scale    pixels per metre to use when nothing better is known (gravity, assumed height)
    distance_m     distance of the athlete from the camera per sample (depth camera), or None
    focal_px       pixels per metre at one metre distance (the focal length of the picture,
                   or the factor found for this athlete in the calibration)
    """
    from app.analysis.angles import fill_gaps, smooth
    from app.analysis.jump_phases import ground_line
    from app.analysis.video_events import lowest_foot_y

    t = pose.t
    fps = pose.fps or 30.0
    gap = max(1, int(round(0.08 * fps)))
    air = (t >= ev.t_takeoff) & (t <= ev.t_landing)
    landing = ev.ground_y_landing if np.isfinite(ev.ground_y_landing) else ev.ground_y

    if distance_m is not None and focal_px and np.isfinite(distance_m).sum() >= 6:
        with np.errstate(invalid="ignore", divide="ignore"):
            scale = np.where(distance_m > 0.3, focal_px / distance_m, np.nan)
        # Around the flight the distance changes evenly: a straight line through the readings
        # is steadier than the single readings.
        near = (t >= ev.t_takeoff - 0.15) & (t <= ev.t_landing + 0.15)
        line = _straight(t, scale, near)
        if line is not None:
            scale = np.where(near, line, scale)
        feet = smooth(fill_gaps(lowest_foot_y(pose), gap), fps, window_s=0.05, poly=2)

        def level(t0: float, t1: float, fallback: float) -> float:
            sel = (t >= t0) & (t <= t1) & np.isfinite(feet)
            return float(np.median(feet[sel])) if sel.sum() >= 2 else float(fallback)

        # The floor under the feet right at takeoff and right after landing (a short span:
        # an athlete who runs towards the camera is somewhere else a third of a second earlier).
        floor_to = level(ev.t_takeoff - 0.12, ev.t_takeoff - 0.01, ev.ground_y)
        floor_land = level(ev.t_landing + 0.02, ev.t_landing + 0.13, landing)
        s_to, s_land = _at(t, scale, ev.t_takeoff), _at(t, scale, ev.t_landing)
        change = s_land / s_to - 1.0 if s_to > 0 and np.isfinite(s_land) else 0.0
        # A floor that moves in the picture must come with a change of distance (the camera
        # is somewhere between 0.2 and 3 m above the floor). If not, the feet were misjudged.
        if abs(floor_land - floor_to) > 0.01 * pose.height:
            height_cam = (floor_land - floor_to) / (s_land - s_to) if abs(s_land - s_to) > 1e-6 else float("inf")
            if not 0.2 <= height_cam <= 3.0:
                floor_land = floor_to if abs(change) < 0.03 else landing
        floor = ground_line(pose, ev)
        floor[air] = flight_line(t, ev.t_takeoff, ev.t_landing, floor_to, floor_land)[air]
        notes = {"distance_takeoff_m": _at(t, distance_m, ev.t_takeoff), "distance_landing_m": _at(t, distance_m, ev.t_landing),
                 "size_change": float(change)}
        return Ruler(t, floor, scale, source, moving=abs(change) > 0.03, notes=notes)

    # One distance for the whole jump.
    floor = np.where(t <= ev.t_takeoff, ev.ground_y, landing)
    floor[air] = flight_line(t, ev.t_takeoff, ev.t_landing, ev.ground_y, landing)[air]
    value = jump_chain_px / chain_m if chain_m else (float(const_scale) if const_scale else float("nan"))
    return Ruler(t, floor, np.full(len(t), value), source, moving=False, notes={})
