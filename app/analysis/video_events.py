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
FIT_R2_MIN = 0.95          # how well the flight must follow a parabola for the fit to be used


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
    hip_confirmed: bool = False                # flight confirmed despite swinging/tucked feet
    px_per_m: float = float("nan")             # picture scale from gravity
    body_px: float = float("nan")              # estimated body height in pixels
    ground_y: float = float("nan")              # ground level at the takeoff spot
    ground_y_landing: float = float("nan")      # ground level at the landing spot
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


def _hip_flight_peak(t: np.ndarray, y: np.ndarray, body: float) -> float | None:
    """Confirm an airborne candidate when leg movement spoils the foot parabola.

    The hips must describe a clear rise AND fall, with a well-supported upward arc.
    This only confirms flight; foot/ground crossings still supply the timing, and this
    fit is not used to calibrate centimetres (the trunk and camera can move too).
    """
    valid = np.isfinite(y)
    if valid.sum() < max(6, 0.8 * len(t)):
        return None
    tau, y = t[valid] - t[0], y[valid]
    a, b, c = np.polyfit(tau, y, 2)
    if a <= 0:
        return None
    peak = -b / (2 * a)
    total = ((y - y.mean()) ** 2).sum()
    r2 = 1 - ((y - np.polyval([a, b, c], tau)) ** 2).sum() / total if total > 0 else 0.0
    if not tau[0] < peak < tau[-1] or r2 < 0.85:
        return None
    # A monotonic step, a small tracking wobble or an arc ending at the clip boundary
    # must not substitute for a complete flight.
    if min(a * (tau[0] - peak) ** 2, a * (tau[-1] - peak) ** 2) < 0.04 * body:
        return None
    return float(t[0] + peak)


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
    foot_raw = lowest_foot_y(pose)
    foot = smooth(fill_gaps(foot_raw, gap), fps, window_s=0.05, poly=2)
    if not np.isfinite(body) or np.isfinite(foot).sum() < 8:
        return JumpEvents(False, "the feet are not visible in the high-speed pictures")
    edge = max(4, int(round(0.12 * fps)))
    g_pre = float(np.nanmedian(foot[:edge]))
    g_post = float(np.nanmedian(foot[-edge:]))
    if not np.isfinite(g_post) or abs(g_post - g_pre) > 0.15 * body:
        g_post = g_pre
    # Above the ground line, which may differ between takeoff and landing spot.
    ramp = np.linspace(g_pre, g_post, len(foot))
    rise = ramp - foot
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
        if fit["r2"] >= FIT_R2_MIN and -0.02 <= fit["flight_time"] - ev.flight_time_cross <= 0.14:
            ev.fit_used = True
            ev.t_takeoff = float(t[i0] + fit["tau_takeoff"])
            ev.t_landing = float(t[i0] + fit["tau_landing"])
            ev.t_peak = float(t[i0] + fit["tau_peak"])
            ev.px_per_m = fit["px_per_m"]
    ev.flight_time = ev.t_landing - ev.t_takeoff
    return ev


def lowest_foot_y(pose: PoseSeries) -> np.ndarray:
    """Image y of the lowest point of both feet. While walking, one foot is always down,
    so this only rises when both feet are off the ground."""
    ys = [pose.point(f"{side}_{part}")[:, 1] for side in ("left", "right") for part in ("heel", "foot_index")]
    return np.fmax.reduce(ys)


def rolling_median(t: np.ndarray, x: np.ndarray, half_window: float) -> np.ndarray:
    """Median of x within +-half_window seconds around every sample (NaN ignored)."""
    out = np.full(len(x), np.nan)
    lo = np.searchsorted(t, t - half_window, side="left")
    hi = np.searchsorted(t, t + half_window, side="right")
    for i in range(len(x)):
        window = x[lo[i]:hi[i]]
        window = window[np.isfinite(window)]
        if len(window):
            out[i] = np.median(window)
    return out


def _level(t: np.ndarray, x: np.ndarray, t0: float, t1: float) -> float:
    """Ground level in a time span (median: unbiased, and unaffected by a foot that is
    just lifting off or still settling at one end of the span)."""
    sel = (t >= t0) & (t <= t1) & np.isfinite(x)
    return float(np.median(x[sel])) if sel.sum() >= 2 else float("nan")


def flight_candidates(pose: PoseSeries, side: str) -> list[tuple[float, float, float]]:
    """Moments in which both feet and the hips were clearly up: (from, to, height in body
    heights), highest first. A quick look without the careful checks of detect_jump, used
    to find the interesting part of a long clip from a few pictures per second."""
    if pose.valid.sum() < 6:
        return []
    t = pose.t
    fps = pose.fps or 30.0
    gap = max(1, int(round(0.08 * fps)))
    body = body_size_series(pose, side)
    if not np.isfinite(body).any():
        return []
    body = np.where(np.isfinite(body), body, np.nanmedian(body))
    foot = fill_gaps(lowest_foot_y(pose), gap)
    hip = fill_gaps(hip_y(pose), gap)
    rise = rolling_median(t, foot, 0.7) - foot
    hip_rise = rolling_median(t, hip, 0.7) - hip
    airborne = np.nan_to_num(rise, nan=0.0) > 0.035 * body
    found = []
    for i0, i1 in _runs(airborne, max_gap=gap):
        size = body[(i0 + i1) // 2]
        peak = float(np.nanmax(rise[i0:i1 + 1])) / size
        hip_peak = float(np.nanmax(np.nan_to_num(hip_rise[i0:i1 + 1], nan=0.0))) / size
        if 0.08 <= t[i1] - t[i0] <= 1.0 and peak >= 0.06 and hip_peak >= 0.05:
            found.append((float(t[i0]), float(t[i1]), peak))
    return sorted(found, key=lambda c: -c[2])


def body_size_series(pose: PoseSeries, side: str) -> np.ndarray:
    """Body height in pixels around every sample (median over about a second), from the
    segment lengths of one body side. It changes when the athlete moves towards the camera."""
    p = {n: pose.point(f"{side}_{n}") for n in ("shoulder", "hip", "knee", "ankle")}
    segments = (np.linalg.norm(p["shoulder"] - p["hip"], axis=1) + np.linalg.norm(p["hip"] - p["knee"], axis=1)
                + np.linalg.norm(p["knee"] - p["ankle"], axis=1)) / SHOULDER_TO_ANKLE
    return rolling_median(pose.t, segments, 0.5)


def detect_jump(pose: PoseSeries, side: str) -> JumpEvents:
    """Locate the jump in the series.

    A long clip can hold several moments where both feet are off the ground (a hop while
    walking in, the jump itself). The candidates are tried from the highest down, and the
    first one that really looks like a jump is returned.
    """
    first_failure = None
    for rank in range(4):
        ev = _detect_jump_ranked(pose, side, rank)
        if ev is None:
            break
        if ev.found:
            return ev
        first_failure = first_failure or ev
    return first_failure or JumpEvents(False, "no jump found: the feet never left the ground clearly")


def _detect_jump_ranked(pose: PoseSeries, side: str, rank: int) -> JumpEvents | None:
    """The rank-th highest candidate of the clip (0 = highest), or None when there is none.

    People walk into position before a jump and walk off afterwards, which moves the
    ground line in the picture. So everything is measured against a local baseline (the
    median over about 1.4 s), not against one level for the whole clip.
    """
    if pose.valid.sum() < 10:
        return JumpEvents(False, "no person found in the clip") if rank == 0 else None
    t = pose.t
    fps = pose.fps or 30.0
    gap = max(1, int(round(0.08 * fps)))

    body_local = body_size_series(pose, side)
    if not np.isfinite(body_local).any() or np.nanmedian(body_local) < 20:
        return JumpEvents(False, "the person is too small in the picture") if rank == 0 else None
    body_local = np.where(np.isfinite(body_local), body_local, np.nanmedian(body_local))

    foot_raw = lowest_foot_y(pose)
    foot = smooth(fill_gaps(foot_raw, gap), fps, window_s=0.05, poly=2)
    hip_raw = hip_y(pose)
    hip = smooth(fill_gaps(hip_raw, gap), fps, window_s=0.07, poly=2)
    if np.isfinite(foot).sum() < 10:
        return JumpEvents(False, "the feet are not visible") if rank == 0 else None

    rise = rolling_median(t, foot, 0.7) - foot             # pixels above the local ground line
    hip_rise = rolling_median(t, hip, 0.7) - hip
    airborne = np.nan_to_num(rise, nan=0.0) > 0.035 * body_local
    candidates = []
    for i0, i1 in _runs(airborne, max_gap=gap):
        duration = t[i1] - t[i0]
        size = body_local[(i0 + i1) // 2]
        peak = float(np.nanmax(rise[i0:i1 + 1])) / size
        hip_peak = float(np.nanmax(np.nan_to_num(hip_rise[i0:i1 + 1], nan=0.0))) / size
        if 0.10 <= duration <= 1.0 and peak >= 0.06 and hip_peak >= 0.05:
            candidates.append((peak, i0, i1))
    if not candidates:
        if rank > 0:
            return None
        return JumpEvents(False, "no jump found: the feet never left the ground clearly",
                          body_px=float(np.nanmedian(body_local)))
    if rank >= len(candidates):
        return None
    _, i0, i1 = sorted(candidates, reverse=True)[rank]
    body = float(np.median(body_local[max(0, i0 - int(0.5 * fps)):i1 + 1]))

    # Ground level right before takeoff and right after landing. They may differ when the
    # athlete jumps towards or away from the camera.
    g_pre = _level(t, foot, t[i0] - 0.35, t[i0] - 0.03)
    if not np.isfinite(g_pre):
        g_pre = float(foot[i0] + rise[i0])
    g_post = _level(t, foot, t[i1] + 0.03, t[i1] + 0.35)
    if not np.isfinite(g_post) or abs(g_post - g_pre) > 0.15 * body:
        g_post = g_pre

    # Coarse times: where the smoothed foot height crosses a low threshold.
    low = 0.012 * body
    t_to_cross = _cross_time(t, g_pre - foot, i0, -1, low)
    t_land_cross = _cross_time(t, g_post - foot, i1, +1, low)
    t_cross = t_land_cross - t_to_cross

    # Fine times: parabola through the airborne samples of the unsmoothed foot marker.
    sel = np.arange(i0, i1 + 1)
    sel = sel[np.isfinite(foot_raw[sel])]
    ev = JumpEvents(True, body_px=body, ground_y=g_pre, ground_y_landing=g_post, flight_time_cross=t_cross,
                    airborne_samples=len(sel))
    t_takeoff, t_landing, t_peak = t_to_cross, t_land_cross, (t_to_cross + t_land_cross) / 2
    fit = _fit_flight(t[sel] - t[i0], foot_raw[sel], g_pre, g_post)
    if fit is None or fit["r2"] < 0.8:
        # A serve or a tucked jump can have swinging feet while the hips still follow
        # the flight arc. Keep the ground-crossing times and mark them as approximate.
        hip_peak = _hip_flight_peak(t[i0:i1 + 1], hip_raw[i0:i1 + 1], body)
        if hip_peak is None:
            return JumpEvents(False, "no jump found: the movement does not look like a jump", body_px=body)
        ev.hip_confirmed = True
        t_peak = hip_peak
    if fit is not None:
        ev.fit_r2 = fit["r2"]
        ev.flight_time_fit = fit["flight_time"]
        # Accept the fit when it describes the flight well and agrees roughly with the
        # coarse times (which are always a little short).
        if fit["r2"] >= FIT_R2_MIN and -0.02 <= fit["flight_time"] - t_cross <= 0.14:
            ev.fit_used = True
            t_takeoff = float(t[i0] + fit["tau_takeoff"])
            t_landing = float(t[i0] + fit["tau_landing"])
            t_peak = float(t[i0] + fit["tau_peak"])
            ev.px_per_m = fit["px_per_m"]
    ev.t_takeoff, ev.t_landing, ev.t_peak = t_takeoff, t_landing, t_peak
    ev.flight_time = t_landing - t_takeoff
    if not 0.12 <= ev.flight_time <= 1.0:
        return JumpEvents(False, "no jump found: the flight time is not plausible", body_px=body)

    # A second scale estimate from the hip's flight parabola; average when both agree.
    sel_h = np.arange(i0, i1 + 1)
    sel_h = sel_h[np.isfinite(hip_raw[sel_h])]
    if len(sel_h) >= 5 and not ev.hip_confirmed:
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
        # Standing height: the highest the hip was in the second before the lowest point
        # (a low percentile, since image y grows downwards).
        prior = np.flatnonzero((t >= t[i_low] - 1.0) & (t <= t[i_low] - 0.05) & np.isfinite(hip))
        ev.standing_hip_y = float(np.percentile(hip[prior], 10)) if len(prior) >= 3 else float(np.nanmin(hip[before]))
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

    A jump is: both feet clearly above where they were during the last second, the hip
    too, the hip moving up fast when it starts, and the feet back down within about a
    second. The speed condition rejects people walking away from the camera, whose feet
    also move up in the picture, but slowly.
    """

    _FEET = [IDX[n] for n in ("left_heel", "right_heel", "left_foot_index", "right_foot_index")]
    _HIPS = [IDX["left_hip"], IDX["right_hip"]]
    _KNEES = [IDX["left_knee"], IDX["right_knee"]]

    def __init__(self, rise_fraction: float = 0.06, min_air_s: float = 0.10, max_air_s: float = 1.0,
                 refractory_s: float = 1.5, history_s: float = 1.2, min_hip_speed: float = 0.35):
        self.rise_fraction = rise_fraction
        self.min_air_s = min_air_s
        self.max_air_s = max_air_s
        self.refractory_s = refractory_s
        self.history_s = history_s
        self.min_hip_speed = min_hip_speed            # body heights per second, upwards
        self._history: deque[tuple[float, float, float, float]] = deque()   # t, foot, hip, body
        self._air_start: float | None = None
        self._last_air: float | None = None
        self._blocked_until = -1e18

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
        sample = (t, foot, hip, seg / SHOULDER_TO_ANKLE)

        while self._history and self._history[0][0] < t - self.history_s:
            self._history.popleft()
        if len(self._history) < 6:
            if self._air_start is None:
                self._history.append(sample)
            elif t - self._air_start > self.max_air_s:
                self._air_start = self._last_air = None
            return None
        hist = np.asarray(self._history)
        ground = float(np.median(hist[:, 1]))
        hip_ref = float(np.median(hist[:, 2]))
        body = float(np.median(hist[:, 3]))
        threshold = self.rise_fraction * body
        up = (ground - foot) > threshold and (hip_ref - hip) > threshold

        if self._air_start is None:
            if up:
                recent = hist[hist[:, 0] >= t - 0.3]
                t_ref, hip_before = (recent[0, 0], recent[0, 2]) if len(recent) else (hist[-1, 0], hist[-1, 2])
                speed = (hip_before - hip) / max(t - t_ref, 1e-3) / body
                if speed >= self.min_hip_speed:
                    self._air_start = self._last_air = t
                    return None
            self._history.append(sample)      # ordinary movement: it becomes part of the baseline
            return None

        if up:
            self._last_air = t
            if t - self._air_start > self.max_air_s:
                # Up for too long to be a jump: the baseline was wrong. Start over.
                self._air_start = self._last_air = None
                self._history.clear()
            return None
        start, end = self._air_start, self._last_air
        self._air_start = self._last_air = None
        self._history.append(sample)
        if t < self._blocked_until or not (self.min_air_s <= end - start <= self.max_air_s):
            return None
        self._blocked_until = t + self.refractory_s
        return {"t_takeoff": start, "t_landing": end}
