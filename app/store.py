"""Jump history: reading recorded jumps from data/jumps/ for the dashboard."""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from app.config import JUMPS_DIR

JUMP_ID = re.compile(r"^\d{8}-\d{6}_\d{3}$")
FILES_URL = "/files/jumps"


def _read_json(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _rounded(value) -> float | None:
    return round(value, 3) if isinstance(value, (int, float)) else None


def jump_folder(jump_id: str) -> Path | None:
    """Folder of a jump, or None when the id is malformed or unknown."""
    if not JUMP_ID.match(jump_id):
        return None
    folder = JUMPS_DIR / jump_id
    return folder if folder.is_dir() else None


def _summary(folder: Path) -> dict:
    meta = _read_json(folder / "meta.json")
    result = _read_json(folder / "result.json")
    headline = result.get("headline") or {}
    tip = result.get("tip") or {}
    date, clock = folder.name.split("_")[0].split("-")
    return {
        "id": folder.name,
        "number": int(folder.name.rsplit("_", 1)[1]),
        "date": f"{date[:4]}-{date[4:6]}-{date[6:]}",
        "time": f"{clock[:2]}:{clock[2:4]}:{clock[4:]}",
        "trigger": meta.get("trigger"),
        "status": result.get("status", "recorded" if meta else "unknown"),
        "headline": headline,
        "tip_title": tip.get("title"),
        "confidence": (result.get("quality") or {}).get("confidence"),
        "athlete": {"id": (meta.get("athlete") or {}).get("id"), "label": (meta.get("athlete") or {}).get("label")},
        "jump_type": (result.get("jump") or {}).get("type"),
        "jump_label": (result.get("jump") or {}).get("label"),
        # A few numbers per jump, for the history of an athlete.
        "numbers": {key: _rounded((result.get("values") or {}).get(key))
                    for key in ("jump_height_cm", "reach_jump_cm", "hip_rise_cm", "ground_contact_s", "rsi", "time_to_takeoff_s",
                                "rsi_mod", "flight_time_s", "profile_index")},
    }


def list_jumps() -> list[dict]:
    """All jumps, newest first."""
    if not JUMPS_DIR.is_dir():
        return []
    # A folder without meta.json is a recording that failed while being saved.
    folders = [p for p in JUMPS_DIR.iterdir() if p.is_dir() and JUMP_ID.match(p.name) and (p / "meta.json").exists()]
    return [_summary(p) for p in sorted(folders, key=lambda p: p.name, reverse=True)]


def get_jump(jump_id: str) -> dict | None:
    folder = jump_folder(jump_id)
    if folder is None:
        return None
    files = {p.name: f"{FILES_URL}/{folder.name}/{p.name}" for p in sorted(folder.iterdir()) if p.is_file()}
    return {
        **_summary(folder),
        "meta": _read_json(folder / "meta.json"),
        "result": _read_json(folder / "result.json"),
        "spoken": _read_json(folder / "spoken.json") or None,     # what the speaker said for the tip, if Claude worded it
        "files": files,
    }


def delete_jump(jump_id: str) -> bool:
    folder = jump_folder(jump_id)
    if folder is None:
        return False
    shutil.rmtree(folder)
    return True
