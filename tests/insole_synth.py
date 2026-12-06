"""A made-up jump recorded by both insoles, for tests: standing, dip, push, flight, landing."""
from __future__ import annotations

import csv
from pathlib import Path

import numpy as np

FRONT = [6, 7, 5, 8, 15, 4, 11, 14]
HEEL = [3, 2, 0, 10, 13, 1, 9, 12]


def foot_load(t: float, takeoff: float, landing: float) -> float:
    """Sum of the 16 zones: 1600 standing, a dip, a push peak, 0 in the air, a landing peak."""
    if t < takeoff - 0.6:
        return 1600.0
    if t < takeoff - 0.35:                       # unweighting in the dip
        return 1600.0 - 900.0 * np.sin(np.pi * (t - (takeoff - 0.6)) / 0.25)
    if t < takeoff - 0.08:                       # push
        return 1600.0 + 1400.0 * np.sin(np.pi * (t - (takeoff - 0.35)) / 0.54)
    if t < takeoff:                              # unloading onto the toes
        return 2300.0 * (takeoff - t) / 0.08
    if t < landing:
        return 0.0
    return min(3500.0, 3500.0 * (t - landing) / 0.05)


def write_synthetic(folder: Path, rate: float = 25.0, takeoff=(2.0, 2.012), landing=(2.49, 2.5),
                    lose=(31, 52), phase: float = 0.013) -> None:
    """insoles.csv of a jump: left foot leaves at takeoff[0], right at takeoff[1]."""
    with (folder / "insoles.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["foot", "seq", "t", "device_s", "host_s", "flags", *[f"p{k}" for k in range(16)],
                    "ax", "ay", "az", "gx", "gy", "gz"])
        for j, foot in enumerate(("left", "right")):
            n = int(3.5 * rate)
            for i in range(n):
                if i in lose:
                    continue
                t = i / rate + phase * (j + 1)
                load = foot_load(t, takeoff[j], landing[j])
                p = [0.0] * 16
                in_push = takeoff[j] - 0.2 <= t < takeoff[j]
                front = 0.85 if in_push else 0.55
                for k in FRONT:
                    p[k] = load * front / len(FRONT)
                for k in HEEL:
                    p[k] = load * (1 - front) / len(HEEL)
                w.writerow([foot, i, f"{t:.6f}", f"{t + 100:.6f}", f"{t + 5:.6f}", 0, *[int(round(x)) for x in p],
                            0, 0, 16384, 0, 0, 0])
