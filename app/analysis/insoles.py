"""What the pressure insoles say about a clip: ground contact of each foot, takeoff and landing,
flight time, and where the load sits under the foot.

Input is insoles.csv of a jump folder (written by the engine, see app/ingest/insoles.py): raw
counts of 16 pressure zones per foot, on the clip's time axis.

What is measured and what is not:
- The values are raw ADC counts of pressure-sensitive film. They rise with pressure but not in
  proportion to it, and they are not Newton. So the insoles give TIMES (when a foot is loaded)
  and SHARES (which part of the foot carries more), not forces.
- A foot counts as loaded while the sum of its 16 zones is above 8 % of the way from its
  unloaded level to its loaded level in this clip (the 3rd and the 95th percentile of the sum).
  The moment of takeoff or landing is where the sum crosses that line, interpolated between the
  two pressure pictures around it.
"""
from __future__ import annotations

import csv
import math
from pathlib import Path

import numpy as np

from app.ingest.insoles import FEET, load_layout

G = 9.81
THRESHOLD = 0.08          # share of the way from unloaded to loaded that counts as "foot down"
MIN_SPREAD = 60.0         # raw counts: below this the clip has no clear loaded/unloaded difference
FLIGHT_MIN_S, FLIGHT_MAX_S = 0.12, 1.3
PUSH_S = 0.25             # load shares are taken over the last 0.25 s before takeoff


def load_insoles(folder: Path) -> dict | None:
    """insoles.csv -> {foot: {"t", "seq", "p" (n,16)}}, sorted by time; None without the file."""
    path = folder / "insoles.csv"
    if not path.exists():
        return None
    rows: dict[str, list] = {}
    with path.open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            try:
                rows.setdefault(row["foot"], []).append(
                    (float(row["t"]), int(row["seq"]), [float(row[f"p{k}"]) for k in range(16)]))
            except (KeyError, ValueError):
                continue
    out = {}
    for foot, items in rows.items():
        items.sort(key=lambda x: x[0])
        if len(items) < 5:
            continue
        out[foot] = {"t": np.array([x[0] for x in items]), "seq": np.array([x[1] for x in items]),
                     "p": np.array([x[2] for x in items])}
    return out or None


def _crossing(t: np.ndarray, y: np.ndarray, i: int, thr: float) -> float:
    """Time where y crosses thr between samples i and i+1 (linear)."""
    y0, y1 = y[i], y[i + 1]
    if y1 == y0:
        return float(t[i])
    f = (thr - y0) / (y1 - y0)
    return float(t[i] + min(max(f, 0.0), 1.0) * (t[i + 1] - t[i]))


def foot_contacts(t: np.ndarray, load: np.ndarray, rate: float) -> dict:
    """Loaded intervals of one foot. Each edge has the time between the two pictures around it
    as its uncertainty (larger where pictures were lost)."""
    lo, hi = float(np.percentile(load, 3)), float(np.percentile(load, 95))
    spread = hi - lo
    info = {"unloaded": lo, "loaded": hi, "threshold": None, "intervals": [], "edges": []}
    if spread < MIN_SPREAD:
        # Loaded all along (standing) or unloaded all along: no edges in this clip.
        info["always"] = "on" if hi >= MIN_SPREAD else "off"
        if info["always"] == "on":
            info["intervals"] = [(float(t[0]), float(t[-1]), True, True)]
        return info
    thr = lo + THRESHOLD * spread
    info["threshold"] = thr
    on = load > thr
    # Remove flickers shorter than one and a half pictures (or 30 ms).
    shortest = max(0.03, 1.5 / rate)
    changed = True
    while changed:
        changed = False
        idx = np.flatnonzero(np.diff(on.astype(int)) != 0) + 1
        bounds = np.concatenate([[0], idx, [len(on)]])
        for a, b in zip(bounds[:-1], bounds[1:]):
            if 0 < a and b < len(on) and t[b - 1] - t[a - 1] < shortest:
                on[a:b] = not on[a]
                changed = True
                break
    intervals, edges = [], []
    start, open_start = None, False
    for i in range(len(on)):
        if on[i] and start is None:
            if i == 0:
                start, open_start = float(t[0]), True
            else:
                start, open_start = _crossing(t, load, i - 1, thr), False
                edges.append(("down", start, float(t[i] - t[i - 1])))
        elif not on[i] and start is not None:
            end = _crossing(t, load, i - 1, thr)
            edges.append(("up", end, float(t[i] - t[i - 1])))
            intervals.append((start, end, open_start, False))
            start = None
    if start is not None:
        intervals.append((start, float(t[-1]), open_start, True))
    info["intervals"], info["edges"] = intervals, edges
    return info


def _shares(p: np.ndarray, mask: np.ndarray, layout: dict) -> dict | None:
    """Share of the load per foot region over the chosen pictures (raw counts, not force)."""
    if not mask.any():
        return None
    total = p[mask].sum()
    if total <= 0:
        return None
    regions = layout["regions"]
    front = sum(p[mask][:, c].sum() for c in regions["toes"] + regions["forefoot"])
    mid = sum(p[mask][:, c].sum() for c in regions["midfoot"])
    heel = sum(p[mask][:, c].sum() for c in regions["heel"])
    inner = sum(p[mask][:, c].sum() for c in layout["columns"]["inner"])
    outer = sum(p[mask][:, c].sum() for c in layout["columns"]["outer"])
    return {"front": float(front / total), "mid": float(mid / total), "heel": float(heel / total),
            "inner": float(inner / total), "outer": float(outer / total), "sum": float(total)}


def analyse_insoles(data: dict, t_hint: float | None = None, layout: dict | None = None) -> dict:
    """Contacts, takeoff, landing and flight from the insoles.

    `t_hint` is the video's takeoff time: the flight closest to it is taken. Without it, the
    longest flight in the clip.
    """
    layout = layout or load_layout()
    out: dict = {"feet": {}, "flight": None}
    for foot in FEET:
        d = data.get(foot)
        if d is None:
            continue
        t, p = d["t"], d["p"]
        span = t[-1] - t[0]
        rate = (len(t) - 1) / span if span > 0 else float("nan")
        lost = int(np.sum(np.clip(np.diff(d["seq"]) - 1, 0, None)))
        load = p.sum(axis=1)
        contacts = foot_contacts(t, load, rate)
        out["feet"][foot] = {"t": t, "p": p, "load": load, "rate": rate, "lost": lost, "frames": len(t), **contacts}
    feet = out["feet"]
    if not feet:
        return out

    # ---- flight: no foot loaded, between two contacts ----
    t_lo = max(f["t"][0] for f in feet.values())
    t_hi = min(f["t"][-1] for f in feet.values())
    candidates = []
    for foot, f in feet.items():
        for (_, end, _, open_end) in f["intervals"]:
            if open_end:
                continue
            # The flight starts at the last foot to leave; it ends at the first foot down.
            later = [i for g in feet.values() for i in g["intervals"] if i[1] > end + 1e-6 and i[0] < end + 1e-6]
            if later:
                continue          # another foot is still down
            downs = [i[0] for g in feet.values() for i in g["intervals"] if i[0] > end and not i[2]]
            if not downs:
                continue
            land = min(downs)
            if FLIGHT_MIN_S <= land - end <= FLIGHT_MAX_S and t_lo <= end and land <= t_hi:
                candidates.append((end, land))
    candidates = sorted(set(candidates))
    if candidates:
        if t_hint is not None and math.isfinite(t_hint):
            best = min(candidates, key=lambda c: abs(c[0] - t_hint))
            if abs(best[0] - t_hint) > 0.6:
                best = max(candidates, key=lambda c: c[1] - c[0])
        else:
            best = max(candidates, key=lambda c: c[1] - c[0])
        takeoff, landing = best
        per_foot = {}
        for foot, f in feet.items():
            off = [(i[1], e[2]) for i in f["intervals"] for e in f["edges"]
                   if e[0] == "up" and abs(e[1] - i[1]) < 1e-9 and i[1] <= takeoff + 1e-6]
            on = [(i[0], e[2]) for i in f["intervals"] for e in f["edges"]
                  if e[0] == "down" and abs(e[1] - i[0]) < 1e-9 and i[0] >= landing - 1e-6]
            if not off or not on:
                continue
            t_off, gap_off = max(off)
            t_on, gap_on = min(on)
            final = [i for i in f["intervals"] if abs(i[1] - t_off) < 1e-9][0]
            per_foot[foot] = {"takeoff": t_off, "landing": t_on, "flight_s": t_on - t_off,
                              "takeoff_gap_s": gap_off, "landing_gap_s": gap_on,
                              "contact_start": None if final[2] else final[0],
                              "contact_s": None if final[2] else t_off - final[0]}
        # A foot that left more than 0.1 s before the other did not push off (one-foot takeoff).
        pushing = [foot for foot, x in per_foot.items() if takeoff - x["takeoff"] <= 0.1]
        starts = [per_foot[foot]["contact_start"] for foot in pushing]
        flight = {"takeoff": takeoff, "landing": landing, "flight_s": landing - takeoff,
                  "height_cm": 100.0 * G * (landing - takeoff) ** 2 / 8.0, "per_foot": per_foot,
                  "pushing": pushing,
                  "uncertainty_s": max([x["takeoff_gap_s"] for x in per_foot.values()]
                                       + [x["landing_gap_s"] for x in per_foot.values()] + [0.0]),
                  "contact_s": (takeoff - min(starts)) if starts and all(s is not None for s in starts) else None}
        # Load shares over the push: the last PUSH_S before each pushing foot left the ground.
        push = {}
        for foot in pushing:
            f = feet[foot]
            x = per_foot[foot]
            a = max(x["takeoff"] - PUSH_S, x["contact_start"] if x["contact_start"] is not None else -1e9)
            push[foot] = _shares(f["p"], (f["t"] >= a) & (f["t"] <= x["takeoff"]), layout)
            land_mask = (f["t"] >= x["landing"]) & (f["t"] <= x["landing"] + 0.06)
            if not land_mask.any():
                later = np.flatnonzero(f["t"] >= x["landing"])
                land_mask = np.zeros(len(f["t"]), bool)
                land_mask[later[:1]] = True
            x["landing_shares"] = _shares(f["p"], land_mask, layout)
        flight["push"] = push
        if len(pushing) == 2 and all(push.get(foot) for foot in pushing):
            total = push["left"]["sum"] + push["right"]["sum"]
            flight["left_share"] = push["left"]["sum"] / total if total > 0 else None
        out["flight"] = flight
    return out


def standing_shares(data: dict, t0: float, t1: float, layout: dict | None = None) -> dict | None:
    """Load shares while standing still (calibration): left/right, front/heel per foot."""
    layout = layout or load_layout()
    per_foot = {}
    for foot in FEET:
        d = data.get(foot)
        if d is None:
            continue
        mask = (d["t"] >= t0) & (d["t"] <= t1)
        per_foot[foot] = _shares(d["p"], mask, layout)
    if not per_foot or not all(per_foot.values()):
        return None
    out = {"feet": per_foot}
    if len(per_foot) == 2:
        total = per_foot["left"]["sum"] + per_foot["right"]["sum"]
        out["left_share"] = per_foot["left"]["sum"] / total if total > 0 else None
    return out


def _r(x, digits=3):
    return None if x is None or not math.isfinite(x) else round(float(x), digits)


def insole_result(folder: Path, meta: dict, t_ref: float | None, t_hint: float | None = None,
                  stance: tuple[float, float] | None = None) -> dict | None:
    """The insole part of result.json, and insoles_series.json for the charts and the foot pictures.

    Times are relative to `t_ref` (the video's takeoff), like every other time in the result.
    Without a video takeoff the insoles' own takeoff is the reference.
    """
    import json

    data = load_insoles(folder)
    if data is None:
        return None
    layout = load_layout()
    a = analyse_insoles(data, t_hint, layout)
    fl = a["flight"]
    if t_ref is None or not math.isfinite(t_ref):
        t_ref = fl["takeoff"] if fl else float(min(d["t"][0] for d in data.values()))
    rel = lambda x: _r(None if x is None else x - t_ref)       # noqa: E731
    stored = (meta.get("insoles") or {})
    out: dict = {
        "sync": stored.get("sync"),
        "feet": {foot: {"frames": f["frames"], "rate_hz": _r(f["rate"], 1), "lost": f["lost"],
                        "always": f.get("always")}
                 for foot, f in a["feet"].items()},
        "missing_feet": [foot for foot in FEET if foot not in a["feet"]],
        "contacts": {foot: [[rel(s), rel(e)] for s, e, _, _ in f["intervals"]] for foot, f in a["feet"].items()},
        "flight": None,
        "series_file": "insoles_series.json",
    }
    if fl:
        per_foot = {foot: {"takeoff": rel(x["takeoff"]), "landing": rel(x["landing"]), "flight_ms": _r(1000 * x["flight_s"], 0),
                           "contact_ms": _r(None if x["contact_s"] is None else 1000 * x["contact_s"], 0),
                           "landing_shares": x.get("landing_shares")}
                    for foot, x in fl["per_foot"].items()}
        out["flight"] = {"takeoff": rel(fl["takeoff"]), "landing": rel(fl["landing"]),
                         "flight_ms": _r(1000 * fl["flight_s"], 0), "height_cm": _r(fl["height_cm"], 1),
                         "uncertainty_ms": _r(1000 * fl["uncertainty_s"], 0),
                         "contact_ms": _r(None if fl["contact_s"] is None else 1000 * fl["contact_s"], 0),
                         "pushing": fl["pushing"], "per_foot": per_foot, "push": fl.get("push"),
                         "left_share": _r(fl.get("left_share"), 3)}
        if t_hint is not None and math.isfinite(t_hint):
            out["flight"]["video_takeoff_diff_ms"] = _r(1000 * (t_hint - fl["takeoff"]), 0)
    if stance:
        out["standing"] = standing_shares(data, stance[0], stance[1], layout)

    # ---- curves and foot pictures, at the insoles' own rate ----
    top = max((float(np.percentile(f["load"], 99)) for f in a["feet"].values()), default=0.0) or 1.0
    zone_top = max((float(np.percentile(f["p"], 99.5)) for f in a["feet"].values()), default=0.0) or 1.0
    series = {"t_ref": t_ref, "feet": {}, "zone_scale": zone_top, "load_scale": top,
              "note": "Load = sum of the 16 zones in raw counts, shown as % of the highest value of either foot in this "
                      "clip. Raw counts rise with pressure but not in proportion to it: compare times and shapes, "
                      "not sizes."}
    for foot, f in a["feet"].items():
        series["feet"][foot] = {
            "t": [round(float(x - t_ref), 4) for x in f["t"]],
            "load": [round(100.0 * float(x) / top, 1) for x in f["load"]],
            "zones": [[int(round(100.0 * min(1.0, v / zone_top))) for v in row] for row in f["p"]],
            "threshold": _r(100.0 * f["threshold"] / top, 1) if f.get("threshold") is not None else None,
        }
    (folder / "insoles_series.json").write_text(json.dumps(series), encoding="utf-8")
    return out
