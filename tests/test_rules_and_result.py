"""Rules pick exactly one tip, and the result file is built from stored skeletons alone."""
import json

import pytest

from app.config import Settings
from app.coaching.rules import choose_tip, choose_training, load_rules, rule_matches
from app.pipeline import build_result, load_folder_pose
from tests.synth_pose import JumpSpec, make_jump

def _measured() -> Settings:
    """Settings with the height measured in the picture as the big number (the default is the
    height from the flight time; see test_flight_time_height_is_the_big_number)."""
    settings = Settings()
    settings.analysis.headline = "measured"
    return settings


GOOD = {
    "jump_height_cm": 32.0, "time_to_takeoff_s": 0.75, "rsi_mod": 0.43, "cm_depth_cm": 28.0,
    "knee_min_deg": 95.0, "knee_takeoff_deg": 174.0, "hip_takeoff_deg": 176.0, "hip_share": 0.52,
    "hip_rom_deg": 95.0, "arm_range_deg": 180.0, "arm_takeoff_deg": 150.0,
    "arm_peak_velocity_time_s": -0.15, "landing_knee_bend_deg": 5.0, "quality_low": 0.0, "height_measured": 0.0,
    "side_view": 1.0, "is_standing": 1.0, "is_approach": 0.0, "is_one_foot": 0.0, "takeoff_leg_seen": 1.0,
}
APPROACH = {**GOOD, "is_standing": 0.0, "is_approach": 1.0, "ground_contact_s": 0.32, "rsi": 1.0,
            "time_to_takeoff_s": None, "rsi_mod": None}


@pytest.mark.parametrize("change,expected", [
    ({}, "solid"),
    ({"landing_knee_bend_deg": 40.0}, "retry_landing"),
    # Measured at the hand or hips, the landing does not change the height: no reason to repeat.
    ({"landing_knee_bend_deg": 40.0, "height_measured": 1.0}, "solid"),
    ({"quality_low": 1.0}, "retry_view"),
    ({"arm_range_deg": 50.0}, "arm_swing"),
    ({"arm_takeoff_deg": 40.0}, "arm_swing"),
    ({"arm_peak_velocity_time_s": 0.02}, "arm_timing"),
    # A shallow dip is only a fault when the jump was weak, for everybody or for this athlete.
    ({"knee_min_deg": 130.0}, "solid"),
    ({"knee_min_deg": 130.0, "rsi_mod": 0.31}, "deeper_dip"),
    ({"knee_min_deg": 130.0, "vs_own_avg": 0.85}, "deeper_dip"),
    ({"cm_depth_rel": 0.05, "rsi_mod": 0.31}, "deeper_dip"),
    # The arms never went behind the body.
    ({"arm_min_deg": -5.0}, "arm_backswing"),
    ({"arm_min_deg": -45.0}, "solid"),
    # A pause at the lowest point, long enough to be seen.
    ({"pause_s": 0.22}, "no_pause"),
    ({"pause_s": 0.07}, "solid"),
    # The takeoff leg was hidden behind the other leg: no tip about leg angles.
    ({"knee_takeoff_deg": 150.0, "takeoff_leg_seen": 0.0}, "solid"),
    # Without force values the jumper profile gives the direction of training.
    ({"profile_index": 0.6}, "strength_base"),
    ({"profile_index": -0.6}, "reactive_base"),
    ({"knee_takeoff_deg": 150.0}, "full_extension"),
    ({"hip_share": 0.30}, "hip_drive"),
    ({"time_to_takeoff_s": 1.3}, "plyometrics"),
    ({"rel_peak_force_bw": 1.6}, "max_strength"),
    # Priority: a bad measurement beats every coaching tip; arms beat depth.
    ({"landing_knee_bend_deg": 40.0, "arm_range_deg": 50.0}, "retry_landing"),
    ({"arm_range_deg": 50.0, "knee_min_deg": 130.0, "rsi_mod": 0.31}, "arm_swing"),
    # Filmed from the front: joint angles are not trusted, so no angle-based tip.
    ({"side_view": 0.0, "arm_range_deg": 50.0, "knee_min_deg": 130.0, "landing_knee_bend_deg": 40.0}, "solid"),
    # Approach jumps have their own rules; the standing-jump rules do not apply to them.
    ({**APPROACH}, "solid"),
    ({**APPROACH, "knee_min_deg": 130.0, "hip_share": 0.30}, "solid"),
    ({**APPROACH, "ground_contact_s": 0.70, "rsi": 0.45}, "quick_plant"),
    # Half a second on the ground with a two-foot takeoff is normal: no complaint in a good jump ...
    ({**APPROACH, "ground_contact_s": 0.55, "rsi": 1.10}, "solid"),
    # ... unless it was clearly below this athlete's own average.
    ({**APPROACH, "ground_contact_s": 0.55, "rsi": 1.10, "vs_own_avg": 0.85}, "quick_plant"),
    # One-foot takeoffs are quicker: their own, lower limit.
    ({**APPROACH, "is_one_foot": 1.0, "ground_contact_s": 0.40, "rsi": 0.70, "free_leg_hip_takeoff_deg": 100.0}, "quick_plant"),
    ({**APPROACH, "ground_contact_s": 0.40, "rsi": 0.70}, "solid"),
    # Jumping forwards instead of up; more forward travel is allowed with a one-foot takeoff,
    # and nothing is said when the athlete moved towards the camera.
    ({**APPROACH, "takeoff_angle_deg": 36.0, "moved_in_depth": 0.0, "flight_distance_cm": 90.0}, "jump_up"),
    ({**APPROACH, "takeoff_angle_deg": 36.0, "moved_in_depth": 1.0}, "solid"),
    ({**APPROACH, "is_one_foot": 1.0, "takeoff_angle_deg": 36.0, "moved_in_depth": 0.0, "free_leg_hip_takeoff_deg": 100.0}, "solid"),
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


def test_a_technique_tip_comes_with_one_gym_recommendation():
    """One technique cue and one training recommendation, never two technique cues."""
    weak_arms = {**APPROACH, "arm_range_deg": 50.0, "rsi": 0.5, "jump_height_cm": 16.0}
    tip = choose_tip(weak_arms)
    training = choose_training(weak_arms, tip)
    assert tip["id"] == "arm_swing" and tip["category"] == "technique"
    assert training["id"] == "elastic" and training["category"] == "training"
    # No training rule holds: no second tip (the catch-all does not count).
    assert choose_training({**APPROACH, "arm_range_deg": 50.0}, choose_tip({**APPROACH, "arm_range_deg": 50.0})) is None
    # The main tip is already about training, or asks to repeat the jump: nothing is added.
    assert choose_training({**GOOD, "time_to_takeoff_s": 1.3}, choose_tip({**GOOD, "time_to_takeoff_s": 1.3})) is None
    assert choose_training({**GOOD, "quality_low": 1.0}, choose_tip({**GOOD, "quality_low": 1.0})) is None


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
    result = build_result(tmp_path, load_folder_pose(tmp_path), _measured())
    assert result["status"] == "ok"
    # A jump from standing without calibration: the height is measured at the hips against the
    # moment of standing still. The flight-time value is listed as an estimate only.
    heights = {h["key"]: h for h in result["heights"]}
    assert result["headline"]["key"] == "hips" and result["headline"]["measured"]
    assert heights["flight"]["value"] == pytest.approx(truth["jump_height_cm"], abs=0.7)
    assert result["headline"]["value"] == pytest.approx(result["values"]["hip_rise_cm"], abs=0.06)
    assert 0.0 < result["headline"]["value"] - heights["flight"]["value"] < 15.0     # the stretch onto the toes
    assert heights["reach"]["value"] is None and "No athlete" in heights["reach"]["reason"]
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
    again = build_result(tmp_path, load_folder_pose(tmp_path), _measured())
    assert again["tip"] == result["tip"]


def test_good_jump_gets_no_technique_complaint(tmp_path):
    pose, _ = make_jump(JumpSpec())
    pose.save(tmp_path / "pose_synthetic.csv")
    result = build_result(tmp_path, load_folder_pose(tmp_path), _measured())
    assert result["tip"]["category"] == "training"          # nothing to correct: only the gym recommendation
    assert result["training_tip"] is None
    assert result["values"]["pause_s"] < 0.1 and result["values"]["takeoff_leg_seen"] == 1.0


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

    first = build_result(tmp_path, {"color": color}, _measured(), refining=True)
    assert first["status"] == "ok" and first["refining"] and first["streams"]["flight"] == "color"

    result = build_result(tmp_path, load_folder_pose(tmp_path), _measured())
    assert result["streams"]["analysis"] == "color" and result["streams"]["flight"] == "mono"
    flight = next(h for h in result["heights"] if h["key"] == "flight")
    assert flight["value"] == pytest.approx(truth["jump_height_cm"], abs=0.8)
    assert "high-speed" in flight["explain"]["how"]
    assert result["cross_check"]["stream"] == "color"
    assert not any(f["key"] == "fps" for f in result["quality"]["flags"])
    assert np.isfinite(result["values"]["rsi_mod"])


def test_confidence_counts_only_warnings_about_the_shown_height(tmp_path):
    """A warning about another number (here: the landing, which only matters for the flight
    time) is shown with that number and does not lower the confidence of a measured height."""
    pose, _ = make_jump(JumpSpec())
    pose.save(tmp_path / "pose_synthetic.csv")
    result = build_result(tmp_path, load_folder_pose(tmp_path), _measured())
    quality = result["quality"]
    assert result["headline"]["key"] == "hips" and quality["confidence"] == "high" and quality["reasons"] == []
    assert all(f["about"] and f["topic"] for f in quality["flags"])
    # The same jump with warnings that only concern the flight time keeps its confidence ...
    from app.analysis import video_metrics as vm
    from app import pipeline

    real = pipeline.analyse_pose

    def with_flight_warnings(*args, **kwargs):
        va = real(*args, **kwargs)
        va.flags.append(vm.flag("fit", "warning", "test: flight not clean", "flight"))
        va.flags.append(vm.flag("bent_landing", "warning", "test: bent landing", "flight"))
        return va

    pipeline.analyse_pose = with_flight_warnings
    try:
        noisy = build_result(tmp_path, load_folder_pose(tmp_path), _measured())
    finally:
        pipeline.analyse_pose = real
    assert noisy["quality"]["confidence"] == "high" and noisy["values"]["quality_low"] == 0.0
    flight_tile = next(m for m in noisy["metrics"] if m["key"] == "flight_time")
    assert len(flight_tile["careful"]) == 2                      # ... and the flight time carries them
    assert "careful" not in next(m for m in noisy["metrics"] if m["key"] == "knee_min")


def test_two_phases_calibration_then_jump(tmp_path):
    """Phase 1: a clip with only the standing reach is the calibration. Phase 2: a later jump,
    at another distance from the camera, is measured at the hand against it."""
    from app.analysis.pose import PoseSeries
    from app.pipeline import write_meta

    first, truth = make_jump(JumpSpec(fps=30.0, reach_before=1.5))
    keep = first.t < truth["t_reach_end"] + 1.2
    standing = PoseSeries("color", first.width, first.height, first.t[keep], first.xy[keep], first.z[keep],
                          first.vis[keep], first.valid[keep])
    athlete = {"id": "a", "label": "A", "body_height_m": truth["body_height_m"], "body_mass_kg": 80.0, "reach": None}
    cal_dir = tmp_path / "calibration"
    cal_dir.mkdir()
    standing.save(cal_dir / "pose_color.csv")
    write_meta(cal_dir, {"trigger": "reach", "athlete": athlete})
    cal = build_result(cal_dir, load_folder_pose(cal_dir), _measured(), keyframes=False)
    assert cal["status"] == "reach"
    assert cal["headline"]["value"] == pytest.approx(truth["standing_reach_cm"], abs=1.0)
    assert 0.45 * 100 * truth["body_height_m"] < cal["calibration"]["hip_standing_cm"] < 0.62 * 100 * truth["body_height_m"]
    assert cal["calibration"]["headroom_cm"] > 0
    calibration = cal["reach"]["calibration"]

    later, truth2 = make_jump(JumpSpec(fps=30.0, px_per_m=230.0, flight_time=0.56))
    later.stream = "color"
    jump_dir = tmp_path / "jump"
    jump_dir.mkdir()
    later.save(jump_dir / "pose_color.csv")
    write_meta(jump_dir, {"trigger": "button", "athlete": {**athlete, "reach": calibration}})
    result = build_result(jump_dir, load_folder_pose(jump_dir), _measured(), keyframes=False)
    heights = {h["key"]: h for h in result["heights"]}
    assert result["headline"]["key"] == "reach" and result["headline"]["label"] == "Jump height"
    assert result["headline"]["value"] == pytest.approx(truth2["jump_reach_cm"] - truth["standing_reach_cm"], abs=2.5)
    assert result["values"]["height_measured"] == 1.0
    # The hips are measured against the same calibration and tell the same story.
    assert heights["hips"]["value"] == pytest.approx(result["headline"]["value"], abs=6.0)
    assert heights["flight"]["value"] < result["headline"]["value"]            # the estimate leaves out the toe stretch
    assert "profile" in result["headline"]["note"]

    # A calibration clip in which nobody reaches up says what was missing.
    plain, _ = make_jump(JumpSpec(fps=30.0))
    still = plain.t < plain.t[0] + 1.2
    nothing = PoseSeries("color", plain.width, plain.height, plain.t[still], plain.xy[still], plain.z[still],
                         plain.vis[still], plain.valid[still])
    miss_dir = tmp_path / "missed"
    miss_dir.mkdir()
    nothing.save(miss_dir / "pose_color.csv")
    write_meta(miss_dir, {"trigger": "reach", "athlete": athlete})
    missed = build_result(miss_dir, load_folder_pose(miss_dir), _measured(), keyframes=False)
    assert missed["status"] == "no_jump" and "No standing reach was found" in missed["message"]


def test_flight_time_height_is_the_big_number(tmp_path):
    """By default the height from the time in the air is shown large; the heights measured in
    the picture follow in the list below it."""
    pose, truth = make_jump(JumpSpec())
    pose.save(tmp_path / "pose_synthetic.csv")
    result = build_result(tmp_path, load_folder_pose(tmp_path), Settings())
    assert result["headline"]["key"] == "flight" and result["headline"]["label"] == "Jump height"
    assert result["headline"]["value"] == pytest.approx(truth["jump_height_cm"], abs=0.7)
    assert result["headline"]["sub"] == "from the time in the air" and result["headline"]["measured"] is False
    assert [h["key"] for h in result["heights"]][:2] == ["flight", "hips"]
    assert result["quality"]["confidence"] == "high"          # being the flight-time value is no remark by itself
