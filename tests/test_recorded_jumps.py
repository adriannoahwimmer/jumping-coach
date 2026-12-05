"""Replay of the real jumps stored in data/jumps/: the result must not change by accident.

Each recorded jump keeps its skeleton (pose_*.csv) and the result that was computed for it.
Re-running the analysis on the stored skeleton must give the same jump height and the same
tip. A deliberate change to the analysis or the rules shows up here; then re-analyse the
jumps in the dashboard ("Analyse again") and commit the new results.
"""
import json
import shutil

import pytest

from app.config import JUMPS_DIR, Settings
from app.pipeline import build_result, load_folder_pose

RECORDED = sorted(p.parent for p in JUMPS_DIR.glob("*/result.json")
                  if json.loads(p.read_text(encoding="utf-8")).get("status") == "ok")


@pytest.mark.skipif(not RECORDED, reason="no recorded jumps in data/jumps yet")
@pytest.mark.parametrize("folder", RECORDED, ids=lambda p: p.name)
def test_replay_gives_the_stored_result(folder, tmp_path):
    stored = json.loads((folder / "result.json").read_text(encoding="utf-8"))
    work = tmp_path / folder.name
    work.mkdir()
    for path in folder.iterdir():
        if path.suffix in (".csv", ".json"):
            shutil.copy(path, work / path.name)
    settings = Settings()
    result = build_result(work, load_folder_pose(work), settings, keyframes=False)
    assert result["status"] == "ok"
    assert result["headline"]["value"] == pytest.approx(stored["headline"]["value"], abs=0.05)
    assert result["tip"]["id"] == stored["tip"]["id"]
    assert result["quality"]["confidence"] == stored["quality"]["confidence"]
    assert result["jump"]["type"] == stored["jump"]["type"]
    assert result["jump"]["takeoff_feet"] == stored["jump"]["takeoff_feet"]
