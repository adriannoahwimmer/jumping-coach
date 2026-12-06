"""Athlete profiles: name, body height, body mass and the standing reach.

Stored in data/athletes.json on this laptop only (the file holds names and is not
committed). Every recorded jump keeps a copy of the athlete's values in its meta.json, so
a jump can be re-analysed later exactly as it was, even after the profile changed.
"""
from __future__ import annotations

import json
import re
import threading
from datetime import datetime
from pathlib import Path

from app.config import DATA_DIR

ATHLETES_FILE = DATA_DIR / "athletes.json"
_lock = threading.Lock()


def _read(path: Path) -> dict:
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data.get("athletes"), list):
                return data
        except (OSError, json.JSONDecodeError):
            pass
    return {"current": None, "athletes": []}


def _write(data: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def _slug(name: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "athlete"
    slug, n = base, 2
    while slug in taken:
        slug, n = f"{base}-{n}", n + 1
    return slug


def _valid(value, low: float, high: float) -> float | None:
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if low <= value <= high else None


def load(path: Path = ATHLETES_FILE, settings=None) -> dict:
    """All profiles and the selected one. On first use the athlete from the old settings
    (one name, height and mass for everybody) becomes the first profile."""
    with _lock:
        data = _read(path)
        if not data["athletes"] and settings is not None:
            a = settings.athlete
            if a.body_height_m or a.body_mass_kg or (a.label and a.label != "athlete"):
                name = a.label if a.label and a.label != "athlete" else "Athlete 1"
                data["athletes"].append({"id": _slug(name, set()), "name": name, "body_height_m": a.body_height_m,
                                         "body_mass_kg": a.body_mass_kg, "reach": None,
                                         "created": datetime.now().isoformat(timespec="seconds")})
                data["current"] = data["athletes"][0]["id"]
                _write(data, path)
        return data


def save_athlete(name: str, body_height_m=None, body_mass_kg=None, athlete_id: str | None = None,
                 path: Path = ATHLETES_FILE, reach_tape_cm=None) -> dict:
    """Create a profile, or change one when `athlete_id` is given. It becomes the selected one.
    `reach_tape_cm` is the standing reach measured with a tape (fingertips), if known."""
    with _lock:
        data = _read(path)
        name = (name or "").strip()[:40] or "Athlete"
        entry = next((a for a in data["athletes"] if a["id"] == athlete_id), None) if athlete_id else None
        height = _valid(body_height_m, 1.0, 2.5)
        if entry is None:
            entry = {"id": _slug(name, {a["id"] for a in data["athletes"]}), "reach": None,
                     "created": datetime.now().isoformat(timespec="seconds")}
            data["athletes"].append(entry)
        entry.update(name=name, body_height_m=height, body_mass_kg=_valid(body_mass_kg, 20, 250),
                     reach_tape_cm=_valid(reach_tape_cm, 120, 330))
        if entry.get("reach") and height:
            # The stored proportions stay valid; only the centimetre value follows the body height.
            ref_m = float(entry["reach"].get("ref_frac") or 0.936) * height
            entry["reach"]["standing_reach_cm"] = round(100 * entry["reach"]["reach_ratio"] * ref_m, 1)
            if entry["reach"].get("tip_ratio"):
                camera = 100 * entry["reach"]["tip_ratio"] * ref_m
                tape = entry.get("reach_tape_cm")
                if tape and 0.90 <= tape / camera <= 1.10:      # the tape is the ruler (see analysis/heights.py)
                    entry["reach"]["standing_reach_cm"] = round(entry["reach"]["standing_reach_cm"] * tape / camera, 1)
                    camera = tape
                entry["reach"]["standing_touch_cm"] = round(camera, 1)
        data["current"] = entry["id"]
        _write(data, path)
        return entry


def select(athlete_id: str, path: Path = ATHLETES_FILE) -> bool:
    with _lock:
        data = _read(path)
        if not any(a["id"] == athlete_id for a in data["athletes"]):
            return False
        data["current"] = athlete_id
        _write(data, path)
        return True


def delete(athlete_id: str, path: Path = ATHLETES_FILE) -> bool:
    with _lock:
        data = _read(path)
        before = len(data["athletes"])
        data["athletes"] = [a for a in data["athletes"] if a["id"] != athlete_id]
        if len(data["athletes"]) == before:
            return False
        if data["current"] == athlete_id:
            data["current"] = data["athletes"][0]["id"] if data["athletes"] else None
        _write(data, path)
        return True


def set_reach(athlete_id: str, calibration: dict, jump_id: str, path: Path = ATHLETES_FILE) -> bool:
    """Store the body proportions measured in a standing reach (see analysis/heights.py)."""
    with _lock:
        data = _read(path)
        entry = next((a for a in data["athletes"] if a["id"] == athlete_id), None)
        if entry is None or not calibration.get("reach_ratio"):
            return False
        entry["reach"] = {**calibration, "jump_id": jump_id, "measured": datetime.now().isoformat(timespec="seconds")}
        _write(data, path)
        return True


def snapshot(athlete_id: str | None = None, path: Path = ATHLETES_FILE, settings=None) -> dict:
    """The values of one athlete (default: the selected one) as stored with a jump."""
    data = load(path, settings)
    wanted = athlete_id or data["current"]
    entry = next((a for a in data["athletes"] if a["id"] == wanted), None)
    if entry is None:
        return {"id": None, "label": "unknown athlete", "body_mass_kg": None, "body_height_m": None, "reach": None,
                "reach_tape_cm": None}
    reach = entry.get("reach")
    return {"id": entry["id"], "label": entry["name"], "body_mass_kg": entry.get("body_mass_kg"),
            "body_height_m": entry.get("body_height_m"), "reach_tape_cm": entry.get("reach_tape_cm"),
            "reach": {k: reach[k] for k in ("reach_ratio", "seg_ratio", "hip_ratio", "tip_ratio", "ref_frac", "ref_kind",
                                             "depth_bias", "insole_standing_left", "standing_reach_cm", "standing_touch_cm", "jump_id") if k in reach}
            if reach else None}
