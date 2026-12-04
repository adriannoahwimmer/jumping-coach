"""Finding the jump in a skeleton series: movement start, lowest point, takeoff, landing.

Flight time is the key measurement. While airborne the foot follows a parabola, so instead
of trusting the two single frames where the foot crosses a threshold, a parabola is fitted
to all airborne samples and intersected with the ground level. That gives takeoff and
landing times finer than the frame spacing. The curvature of the same parabola is gravity
seen in pixels, which yields the picture scale (pixels per metre) without any calibration.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass

import numpy as np

from app.analysis.angles import fill_gaps, smooth
from app.analysis.pose import IDX, PoseSeries

G = 9.81
SHOULDER_TO_ANKLE = 0.78   # shoulder-to-ankle length as a fraction of body height


@dataclass
class JumpEvents:
    found: bool
    reason: str = ""
    t_start: float = float("nan")      # hip starts to drop
    t_lowest: float = float("nan")     # deepest point of the countermovement
    t_takeoff: float = float("nan")
    t_peak: float = float("nan")
    t_landing: float = float("nan")
    flight_time: float = float("nan")          # seconds, best estimate
    flight_time_fit: float = float("nan")      # from the parabola fit
    flight_time_cross: float = float("nan")    # from threshold crossings (coarser)
    fit_r2: float = float("nan")
    fit_used: bool = False
    px_per_m: float = float("nan")             # picture scale from gravity
    body_px: float = float("nan")              # estimated body height in pixels
    ground_y: float = float("nan")
    standing_hip_y: float = float("nan")
    lowest_hip_y: float = float("nan")
    airborne_samples: int = 0


def body_height_px(pose: PoseSeries, side: str) -> float:
    """Body height in pixels, from segment lengths (independent of the posture)."""
    p = {n: pose.point(f"{side}_{n}") for n in ("shoulder", "hip", "knee", "ankle")}
    length = (np.linalg.norm(p["shoulder"] - p["hip"], axis=1) + np.linalg.norm(p["hip"] - p["knee"], axis=1)
              + np.linalg.norm(p["knee"] - p["ankle"], axis=1))
    length = length[np.isfinite(length)]
    return float(np.median(length) / SHOULDER_TO_ANKLE) if len(length) else float("nan")


def foot_low_y(pose: PoseSeries, side: str) -> np.ndarray:
    """Image y of the lowest point of the camera-side foot (larger y = lower)."""
    return np.fmax(pose.point(f"{side}_heel")[:, 1], pose.point(f"{side}_foot_index")[:, 1])


def hip_y(pose: PoseSeries) -> np.ndarray:
    return (pose.point("left_hip")[:, 1] + pose.point("right_hip")[:, 1]) / 2


def _runs(mask: np.ndarray, max_gap: int = 1) -> list[tuple[int, int]]:
    """Index ranges (first, last) where mask is True, bridging gaps up to max_gap."""
    idx = np.flatnonzero(mask)
    if len(idx) == 0:
        return []
    runs, start, prev = [], idx[0], idx[0]
    for i in idx[1:]:
        if i - prev > max_gap + 1:
            runs.append((start, prev))
            start = i
        prev = i
    runs.append((start, prev))
    return runs


def _cross_time(t: np.ndarray, x: np.ndarray, i_from: int, step: int, level: float) -> float:
    """Walk from i_from in direction step until x <= level; interpolate the crossing time."""
    i = i_from
    n = len(x)
    while 0 <= i + step < n and not (np.isfinite(x[i + step]) and x[i + step] <= level):
        i += step
    j = i + step
    if not (0 <= j < n) or not np.isfinite(x[i]) or not np.isfinite(x[j]) or x[i] == x[j]:
        return float(t[min(max(j, 0), n - 1)])
    w = (x[i] - level) / (x[i] - x[j])
    return float(t[i] + w * (t[j] - t[i]))


def _median_in(t: np.ndarray, x: np.ndarray, t0: float, t1: float) -> float:
    sel = (t >= t0) & (t <= t1) & np.isfinite(x)
    return float(np.median(x[sel])) if sel.sum() >= 3 else float("nan")


def _fit_flight(tau: np.ndarray, y: np.ndarray, g_pre: float, g_post: float) -> dict | None:
    """Parabola through airborne foot samples, intersected with the ground levels.

    tau: sample times, y: image y of the foot (larger = lower). Returns takeoff, landing and
    peak times on the tau axis, the flight time, the fit quality and the picture scale.
    """
    if len(tau) < 5:
        return None
    a, b, c = np.polyfit(tau, y, 2)
    resid = y - np.polyval([a, b, c], tau)
    total = ((y - y.mean()) ** 2).sum()
    r2 = 1.0 - (resid ** 2).sum() / total if total > 0 else 0.0
    d_pre = b * b - 4 * a * (c - g_pre)
    d_post = b * b - 4 * a * (c - g_post)
    if not (a > 0 and d_pre > 0 and d_post > 0):
        return None
    tau_to = (-b - np.sqrt(d_pre)) / (2 * a)
    tau_land = (-b + np.sqrt(d_post)) / (2 * a)
    return {"tau_takeoff": float(tau_to), "tau_landing": float(tau_land), "tau_peak": float(-b / (2 * a)),
            "flight_time": float(tau_land - tau_to), "r2": float(r2), "px_per_m": float(2 * a / G)}


def measure_flight(pose: PoseSeries, side: str) -> JumpEvents:
    """Flight time from a short, dense series covering just the flight plus a margin.

    Used for the high-speed camera: its skeleton is only computed around the flight, so the
    ground level is taken from the first and last moments of the window, when the toes are
    on the ground.
    """
    if pose.valid.sum() < 8:
        return JumpEvents(False, "no person found in the high-speed pictures")
    t = pose.t
    fps = pose.fps or 99.0
    gap = max(1, int(round(0.08 * fps)))
    body = body_height_px(pose, side)
    foot_raw = foot_low_y(pose, side)
    foot = smooth(fill_gaps(foot_raw, gap), fps, window_s=0.05, poly=2)
    if not np.isfinite(body) or np.isfinite(foot).sum() < 8:
        return JumpEvents(False, "the feet are not visible in the high-speed pictures")
    edge = max(4, int(round(0.12 * fps)))
    g_pre = float(np.nanpercentile(foot[:edge], 80))
    g_post = float(np.nanpercentile(foot[-edge:], 80))
    if not np.isfinite(g_post) or abs(g_post - g_pre) > 0.04 * body:
        g_post = g_pre
    rise = g_pre - foot
    airborne = np.nan_to_num(rise, nan=0.0) > 0.035 * body
    best = None
    for i0, i1 in _runs(airborne, max_gap=gap):
        peak = float(np.nanmax(rise[i0:i1 + 1]))
        if 0.10 <= t[i1] - t[i0] <= 1.2 and peak >= 0.06 * body and (best is None or peak > best[2]):
            best = (i0, i1, peak)
    if best is None:
        return JumpEvents(False, "no flight found in the high-speed pictures", body_px=body)
    i0, i1, _ = best
    low = 0.012 * body
    t_to = _cross_time(t, g_pre - foot, i0, -1, low)
    t_land = _cross_time(t, g_post - foot, i1, +1, low)
    sel = np.arange(i0, i1 + 1)
    sel = sel[np.isfinite(foot_raw[sel])]
    ev = JumpEvents(True, body_px=body, ground_y=g_pre, flight_time_cross=t_land - t_to, airborne_samples=len(sel),
                    t_takeoff=t_to, t_landing=t_land, t_peak=(t_to + t_land) / 2)
    fit = _fit_flight(t[sel] - t[i0], foot_raw[sel], g_pre, g_post)
    if fit is not None:
        ev.fit_r2 = fit["r2"]
        ev.flight_time_fit = fit["flight_time"]
        if fit["r2"] >= 0.98 and -0.02 <= fit["flight_time"] - ev.flight_time_cross <= 0.14:
            ev.fit_used = True
            ev.t_takeoff = float(t[i0] + fit["tau_takeoff"])
            ev.t_landing = float(t[i0] + fit["tau_landing"])
            ev.t_peak = float(t[i0] + fit["tau_peak"])
            ev.px_per_m = fit["px_per_m"]
    ev.flight_time = ev.t_landing - ev.t_takeoff
    return ev


def detect_jump(pose: PoseSeries, side: str) -> JumpEvents:
    """Locate one jump in the series."""
    if pose.valid.sum() < 10:
        return JumpEvents(False, "no person found in the clip")
    t = pose.t
    fps = pose.fps or 30.0
    gap = max(1, int(round(0.08 * fps)))
    body = body_height_px(pose, side)
    if not np.isfinite(body) or body < 20:
        return JumpEvents(False, "the person is too small in the picture")

    foot_raw = foot_low_y(pose, side)
    foot = smooth(fill_gaps(foot_raw, gap), fps, window_s=0.05, poly=2)
    hip_raw = hip_y(pose)
    hip = smooth(fill_gaps(hip_raw, gap), fps, window_s=0.07, poly=2)
    if np.isfinite(foot).sum() < 10:
        return JumpEvents(False, "the feet are not visible")

    # Feet are on the ground for most of the clip, so the median is the ground level.
    ground = float(np.nanmedian(foot))
    rise = ground - foot                                   # pixels above the ground
    airborne = np.nan_to_num(rise, nan=0.0) > 0.035 * body
    best = None
    for i0, i1 in _runs(airborne, max_gap=gap):
        duration = t[i1] - t[i0]
        peak = float(np.nanmax(rise[i0:i1 + 1]))
        if 0.10 <= duration <= 1.2 and peak >= 0.06 * body and (best is None or peak > best[2]):
            best = (i0, i1, peak)
    if best is None:
        return JumpEvents(False, "no jump found: the feet never left the ground clearly", body_px=body)
    i0, i1, _ = best

    # Ground level right before and right after the flight (the foot marker can sit a few
    # pixels differently before and after).
    g_pre = _median_in(t, foot, t[i0] - 1.2, t[i0] - 0.25)
    if not np.isfinite(g_pre):
        g_pre = ground
    g_post = _median_in(t, foot, t[i1] + 0.25, t[i1] + 1.0)
    if not np.isfinite(g_post) or abs(g_post - g_pre) > 0.04 * body:
        g_post = g_pre

    # Coarse times: where the smoothed foot height crosses a low threshold.
    low = 0.012 * body
    t_to_cross = _cross_time(t, g_pre - foot, i0, -1, low)
    t_land_cross = _cross_time(t, g_post - foot, i1, +1, low)
    t_cross = t_land_cross - t_to_cross

    # Fine times: parabola through the airborne samples of the unsmoothed foot marker.
    sel = np.arange(i0, i1 + 1)
    sel = sel[np.isfinite(foot_raw[sel])]
    ev = JumpEvents(True, body_px=body, ground_y=g_pre, flight_time_cross=t_cross, airborne_samples=len(sel))
    t_takeoff, t_landing, t_peak = t_to_cross, t_land_cross, (t_to_cross + t_land_cross) / 2
    fit = _fit_flight(t[sel] - t[i0], foot_raw[sel], g_pre, g_post)
    if fit is not None:
        ev.fit_r2 = fit["r2"]
        ev.flight_time_fit = fit["flight_time"]
        # Accept the fit when it describes the flight well and agrees roughly with the
        # coarse times (which are always a little short).
        if fit["r2"] >= 0.98 and -0.02 <= fit["flight_time"] - t_cross <= 0.14:
            ev.fit_used = True
            t_takeoff = float(t[i0] + fit["tau_takeoff"])
            t_landing = float(t[i0] + fit["tau_landing"])
            t_peak = float(t[i0] + fit["tau_peak"])
            ev.px_per_m = fit["px_per_m"]
    ev.t_takeoff, ev.t_landing, ev.t_peak = t_takeoff, t_landing, t_peak
    ev.flight_time = t_landing - t_takeoff

    # A second scale estimate from the hip's flight parabola; average when both agree.
    sel_h = np.arange(i0, i1 + 1)
    sel_h = sel_h[np.isfinite(hip_raw[sel_h])]
    if len(sel_h) >= 5:
        a_h = np.polyfit(t[sel_h] - t[i0], hip_raw[sel_h], 2)[0]
        s_h = 2 * a_h / G
        if a_h > 0:
            if not np.isfinite(ev.px_per_m):
                ev.px_per_m = float(s_h)
            elif abs(s_h - ev.px_per_m) < 0.2 * ev.px_per_m:
                ev.px_per_m = float((s_h + ev.px_per_m) / 2)

    # Countermovement: lowest hip position in the 1.5 s before takeoff.
    before = np.flatnonzero((t >= t_takeoff - 1.5) & (t <= t_takeoff) & np.isfinite(hip))
    if len(before) >= 3:
        i_low = int(before[np.argmax(hip[before])])
        ev.t_lowest = float(t[i_low])
        ev.lowest_hip_y = float(hip[i_low])
        # Standing height: the hip while it is still, well before the lowest point.
        early = np.flatnonzero((t <= t[i_low] - 0.35) & np.isfinite(hip))
        if len(early) >= 3:
            ev.standing_hip_y = float(np.median(hip[early][: max(3, int(0.8 * fps))]))
        else:
            ev.standing_hip_y = float(np.nanmin(hip[before]))
        # Start of the movement. Walking back from the lowest point, note when the hip had
        # dropped 4 % and 1 % of body height. A dip starts smoothly (roughly quadratic), so
        # the true start lies as far before the 1 % mark as the 4 % mark lies after it.
        drop = hip - ev.standing_hip_y
        t_4 = _cross_time(t, drop, i_low, -1, 0.04 * body)
        i_4 = int(np.searchsorted(t, t_4))
        t_1 = _cross_time(t, drop, min(max(i_4, 1), i_low), -1, 0.01 * body)
        ev.t_start = float(max(t_1 - (t_4 - t_1), t_1 - 0.3, t[0]))
    return ev


class LiveJumpDetector:
    """Notices a jump in the live skeleton stream, to save the clip automatically.

    Coarse on purpose: it only has to say "there was a jump around these times". The exact
    timing comes from the analysis of the saved clip.
    """

    def __init__(self, rise_fraction: float = 0.05, min_air_s: float = 0.10, max_air_s: float = 1.2,
                 refractory_s: float = 1.5, history_s: float = 3.0):
        self.rise_fraction = rise_fraction
        self.min_air_s = min_air_s
        self.max_air_s = max_air_s
        self.refractory_s = refractory_s
        self.history_s = history_s
        self._history: deque[tuple[float, float, float, float]] = deque()   # t, foot, hip, body
        self._air_start: float | None = None
        self._last_air: float | None = None
        self._blocked_until = -1e18

    _FEET = [IDX[n] for n in ("left_heel", "right_heel", "left_foot_index", "right_foot_index")]
    _HIPS = [IDX["left_hip"], IDX["right_hip"]]
    _KNEES = [IDX["left_knee"], IDX["right_knee"]]

    def update(self, t: float, landmarks: np.ndarray, width: float | None = None,
               height: float | None = None) -> dict | None:
        """Feed one live skeleton (33, 4). Returns {"t_takeoff", "t_landing"} after a jump."""
        xy = landmarks[:, :2]
        needed = self._FEET + self._HIPS + self._KNEES
        if not np.all(np.isfinite(xy[needed])):
            return None
        # A close-up of a face yields an invented skeleton whose legs lie outside the picture.
        if landmarks.shape[1] > 3 and np.any(landmarks[needed, 3] < 0.5):
            return None
        if width and height:
            pts = xy[needed]
            if np.any(pts[:, 0] < 0) or np.any(pts[:, 0] > width) or np.any(pts[:, 1] < 0) or np.any(pts[:, 1] > height):
                return None
        foot = float(xy[self._FEET, 1].max())   # lowest point of both feet
        hip = float(xy[self._HIPS, 1].mean())
        seg = 0.0
        for side in ("left", "right"):
            pts = [xy[IDX[f"{side}_{n}"]] for n in ("shoulder", "hip", "knee", "ankle")]
            seg = max(seg, sum(float(np.linalg.norm(pts[i] - pts[i + 1])) for i in range(3)))
        body = seg / SHOULDER_TO_ANKLE

        while self._history and self._history[0][0] < t - self.history_s:
            self._history.popleft()
        if len(self._history) < 8:
            self._history.append((t, foot, hip, body))
            return None
        hist = np.asarray(self._history)
        ground = float(np.median(hist[:, 1]))
        standing_hip = float(np.percentile(hist[:, 2], 25))   # upper quartile of hip height
        body_ref = float(np.median(hist[:, 3]))
        threshold = self.rise_fraction * body_ref
        airborne = (ground - foot) > threshold and (standing_hip - hip) > threshold

        if airborne:
            if self._air_start is None:
                self._air_start = t
            self._last_air = t
            return None                        # do not let flight samples move the baselines
        self._history.append((t, foot, hip, body))
        if self._air_start is None:
            return None
        start, end = self._air_start, self._last_air
        self._air_start = self._last_air = None
        if t < self._blocked_until or not (self.min_air_s <= end - start <= self.max_air_s):
            return None
        self._blocked_until = t + self.refractory_s
        return {"t_takeoff": start, "t_landing": end}
