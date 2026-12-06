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
                 the feet at landing.
  pixels/metre   One value for the whole jump, from the athlete's body length in the picture.

Simplifications: the camera does not move during the clip, a point of the body is as far
from the camera as the trunk, and the athlete stays at one distance from the camera during
the jump (jump across the picture, not towards the camera).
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
    source: str                # where the metres come from: "standing reach", "profile", "body height", ...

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


def build_ruler(pose, ev, *, chain_m: float | None, jump_chain_px: float, source: str,
                const_scale: float | None = None) -> Ruler:
    """Floor row and picture scale for every sample of a clip with a found jump.

    chain_m        the athlete's shoulder-hip-knee-ankle length in metres (from the standing
                   measurement or the body height), or None
    jump_chain_px  the same length in pixels around the jump
    const_scale    pixels per metre to use when nothing better is known (gravity, assumed height)
    """
    t = pose.t
    air = (t >= ev.t_takeoff) & (t <= ev.t_landing)
    landing = ev.ground_y_landing if np.isfinite(ev.ground_y_landing) else ev.ground_y
    floor = np.where(t <= ev.t_takeoff, ev.ground_y, landing)
    floor[air] = flight_line(t, ev.t_takeoff, ev.t_landing, ev.ground_y, landing)[air]
    value = jump_chain_px / chain_m if chain_m else (float(const_scale) if const_scale else float("nan"))
    return Ruler(t, floor, np.full(len(t), value), source)
