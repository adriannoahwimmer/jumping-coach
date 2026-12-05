"""Rules pick exactly one tip, and the result file is built from stored skeletons alone."""
import json

import pytest

from app.config import Settings
from app.coaching.rules import choose_tip, load_rules, rule_matches
from app.pipeline import build_result, load_folder_pose
from tests.synth_pose import JumpSpec, make_jump

GOOD = {
    "jump_height_cm": 32.0, "time_to_takeoff_s": 0.75, "rsi_mod": 0.43, "cm_depth_cm": 28.0,
    "knee_min_deg": 95.0, "knee_takeoff_deg": 174.0, "hip_takeoff_deg": 176.0, "hip_share": 0.52,
    "hip_rom_deg": 95.0, "arm_range_deg": 180.0, "arm_takeoff_deg": 150.0,
    "arm_peak_velocity_time_s": -0.15, "landing_knee_bend_deg": 5.0, "quality_low": 0.0,
    "side_view": 1.0, "is_standing": 1.0, "is_approach": 0.0, "is_one_foot": 0.0,
}
APPROACH = {**GOOD, "is_standing": 0.0, "is_approach": 1.0, "ground_contact_s": 0.32, "rsi": 1.0,
            "time_to_takeoff_s": None, "rsi_mod": None}


@pytest.mark.parametrize("change,expected", [
    ({}, "solid"),
    ({"landing_knee_bend_deg": 40.0}, "retry_landing"),
    ({"quality_low": 1.0}, "retry_view"),
    ({"arm_range_deg": 50.0}, "arm_swing"),
    ({"arm_takeoff_deg": 40.0}, "arm_swing"),
    ({"arm_peak_velocity_time_s": 0.02}, "arm_timing"),
    ({"knee_min_deg": 130.0}, "deeper_dip"),
    ({"cm_depth_cm": 10.0}, "deeper_dip"),
    ({"knee_takeoff_deg": 150.0}, "full_extension"),
    ({"hip_share": 0.30}, "hip_drive"),
    ({"time_to_takeoff_s": 1.3}, "plyometrics"),
    ({"rel_peak_force_bw": 1.6}, "max_strength"),
    # Priority: a bad measurement beats every coaching tip; arms beat depth.
    ({"landing_knee_bend_deg": 40.0, "arm_range_deg": 50.0}, "retry_landing"),
    ({"arm_range_deg": 50.0, "knee_min_deg": 130.0}, "arm_swing"),
    # Filmed from the front: joint angles are not trusted, so no angle-based tip.
    ({"side_view": 0.0, "arm_range_deg": 50.0, "knee_min_deg": 130.0, "landing_knee_bend_deg": 40.0}, "solid"),
    # Approach jumps have their own rules; the standing-jump rules do not apply to them.
    ({**APPROACH}, "solid"),
    ({**APPROACH, "knee_min_deg": 130.0, "hip_share": 0.30}, "solid"),
    ({**APPROACH, "ground_contact_s": 0.70, "rsi": 0.45}, "quick_plant"),
    ({**APPROACH, "ground_contact_s": 0.45, "rsi": 0.50}, "elastic"),
    ({**APPROACH, "arm_range_deg": 50.0}, "arm_swing"),
    ({**APPROACH, "is_one_foot": 1.0, "free_leg_hip_takeoff_deg": 160.0}, "knee_drive"),
    ({**APPROACH, "is_one_foot": 1.0, "free_leg_hip_takeoff_deg": 100.0}, "solid"),
])
def test_rules_table(change, expected):
    tip = choose_tip({**GOOD, **change})
    assert tip["id"] == expected
    assert tip["title"] and tip["text"]
    assert tip["text"].count(".") + tip["text"].count("!") + tip["text"].count("?") <= 3   # short enough to say


def test_missing_metrics_never_trigger_a_rule():
    # With nothing measured, every rule that needs a number is skipped: the last rule wins.
    assert choose_tip({})["id"] == "solid"
    rules = load_rules()
    force_rule = next(r for r in rules["rules"] if r["tip"] == "max_strength")
    assert not rule_matches(force_rule, GOOD)          # no force value without the belt sensor


def test_every_rule_refers_to_a_tip_and_reason_is_filled():
    rules = load_rules()
    assert rules["rules"][-1]["tip"] == "solid" and "all" not in rules["rules"][-1]
    tip = choose_tip({**GOOD, "arm_range_deg": 50.0, "arm_takeoff_deg": 40.0})
    assert "50°" in tip["why"] and "40°" in tip["why"]


def test_result_from_stored_skeleton(tmp_path):
    pose, truth = make_jump(JumpSpec(arm_back=-5.0, arm_takeoff=40.0))
    pose.save(tmp_path / "pose_synthetic.csv")
    result = build_result(tmp_path, load_folder_pose(tmp_path), Settings())
    assert result["status"] == "ok"
    assert result["headline"]["value"] == pytest.approx(truth["jump_height_cm"], abs=0.7)
    assert result["tip"]["id"] == "arm_swing"
    assert result["events"]["takeoff"] == 0
    assert result["events"]["landing"] == pytest.approx(truth["flight_time"], abs=0.01)
    stored = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert stored["quality"]["confidence"] == "high"
    series = json.loads((tmp_path / "series.json").read_text(encoding="utf-8"))
    assert {c["key"] for c in series["curves"] if not c.get("far")} == {"hip", "knee", "ankle", "arm", "hip_height"}
    assert {c["key"] for c in series["curves"] if c.get("far")} == {"hip_far", "knee_far", "ankle_far", "arm_far"}
    assert len(series["t"]) == len(series["curves"][0]["values"])
    # The same stored skeleton always gives the same tip.
    again = build_result(tmp_path, load_folder_pose(tmp_path), Settings())
    assert again["tip"] == result["tip"]


def test_good_jump_gets_no_technique_complaint(tmp_path):
    pose, _ = make_jump(JumpSpec())
    pose.save(tmp_path / "pose_synthetic.csv")
    result = build_result(tmp_path, load_folder_pose(tmp_path), Settings())
    assert result["tip"]["id"] == "solid"


def test_high_speed_stream_refines_the_height(tmp_path):
    """Colour at 30 fps gives the full result; the 99 fps window then takes over the height."""
    import numpy as np

    from app.analysis.pose import PoseSeries
    from app.pipeline import write_meta

    color, truth = make_jump(JumpSpec(fps=30.0, noise_px=2.0, seed=3))
    color.stream = "color"
    fast, _ = make_jump(JumpSpec(fps=99.0, noise_px=1.0, seed=4, width=480, height=640, px_per_m=150.0))
    keep = (fast.t >= truth["t_takeoff"] - 0.2) & (fast.t <= truth["t_landing"] + 0.2)
    mono = PoseSeries("mono", fast.width, fast.height, fast.t[keep], fast.xy[keep], fast.z[keep],
                      fast.vis[keep], fast.valid[keep])
    color.save(tmp_path / "pose_color.csv")
    mono.save(tmp_path / "pose_mono.csv")
    write_meta(tmp_path, {"pose": {"color": {"role": "full"}, "mono": {"role": "flight"}}})

    first = build_result(tmp_path, {"color": color}, Settings(), refining=True)
    assert first["status"] == "ok" and first["refining"] and first["streams"]["flight"] == "color"

    result = build_result(tmp_path, load_folder_pose(tmp_path), Settings())
    assert result["streams"]["analysis"] == "color" and result["streams"]["flight"] == "mono"
    assert result["headline"]["value"] == pytest.approx(truth["jump_height_cm"], abs=0.8)
    assert "high-speed" in result["headline"]["note"]
    assert result["cross_check"]["stream"] == "color"
    assert not any(f["key"] == "fps" for f in result["quality"]["flags"])
    assert np.isfinite(result["values"]["rsi_mod"])
