"""The result file is built from stored skeletons alone: the two jump heights, the joint
angles of both body sides, the curves and the quality remarks."""
import json

import pytest

from app.config import Settings
from app.pipeline import build_result, load_folder_pose, write_meta
from tests.synth_pose import JumpSpec, make_jump


def test_result_from_stored_skeleton(tmp_path):
    pose, truth = make_jump(JumpSpec(arm_back=-5.0, arm_takeoff=40.0))
    pose.save(tmp_path / "pose_synthetic.csv")
    result = build_result(tmp_path, load_folder_pose(tmp_path), Settings())
    assert result["status"] == "ok"
    # No athlete and no standing reach: only the height from the flight time exists.
    heights = {h["key"]: h for h in result["heights"]}
    assert result["headline"]["key"] == "flight"
    assert heights["flight"]["value"] == pytest.approx(truth["jump_height_cm"], abs=0.7)
    assert heights["reach"]["value"] is None and "No athlete" in heights["reach"]["reason"]
    assert set(heights) <= {"reach", "flight", "touch", "cross"}
    assert result["events"]["takeoff"] == 0
    assert result["events"]["landing"] == pytest.approx(truth["flight_time"], abs=0.01)
    stored = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert stored["quality"]["confidence"] == "high"
    for gone in ("tip", "training_tip", "metrics", "profile", "jump", "phases", "insoles", "own"):
        assert gone not in stored
    # Joint angles of both sides, deepest and at takeoff, and the arm swing of both arms.
    joints = result["joints"]
    assert [r["key"] for r in joints["rows"]] == ["hip", "knee", "ankle"]
    assert all(len(r["left"]) == 2 and len(r["right"]) == 2 for r in joints["rows"])
    assert set(joints["arm"]) == {"left", "right"} and joints["arm"]["left"]["range"] != "–"
    series = json.loads((tmp_path / "series.json").read_text(encoding="utf-8"))
    assert [c["key"] for c in series["charts"]] == ["hip", "knee", "ankle", "arm"]
    assert {c["key"] for c in series["curves"]} == {f"{j}_{s}" for j in ("hip", "knee", "ankle", "arm")
                                                    for s in ("left", "right")}
    assert all(len(c["values"]) == len(series["t"]) for c in series["curves"])


def test_high_speed_stream_refines_the_height(tmp_path):
    """Colour at 30 fps gives the full result; the 99 fps window then takes over the height."""
    from app.analysis.pose import PoseSeries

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
    flight = next(h for h in result["heights"] if h["key"] == "flight")
    assert flight["value"] == pytest.approx(truth["jump_height_cm"], abs=0.8)
    assert "high-speed" in flight["explain"]["how"]
    assert result["cross_check"]["stream"] == "color"
    assert not any(f["key"] == "fps" for f in result["quality"]["flags"])


def test_a_warning_about_the_flight_time_stays_with_the_flight_time(tmp_path):
    """Warnings about the flight time (feet not on a clean arc, bent landing) are shown with
    the flight-time height and do not lower the confidence of the height at the hand."""
    from app import pipeline
    from app.analysis import video_metrics as vm

    pose, truth = make_jump(JumpSpec(fps=30.0, reach_before=1.2))
    pose.save(tmp_path / "pose_synthetic.csv")
    write_meta(tmp_path, {"athlete": {"id": "a", "label": "A", "body_height_m": truth["body_height_m"], "reach": None}})
    real = pipeline.analyse_pose

    def with_flight_warnings(*args, **kwargs):
        va = real(*args, **kwargs)
        va.flags.append(vm.flag("fit", "warning", "test: flight not clean", "flight"))
        va.flags.append(vm.flag("bent_landing", "warning", "test: bent landing", "flight"))
        return va

    pipeline.analyse_pose = with_flight_warnings
    try:
        result = build_result(tmp_path, load_folder_pose(tmp_path), Settings(), keyframes=False)
    finally:
        pipeline.analyse_pose = real
    heights = {h["key"]: h for h in result["heights"]}
    assert result["headline"]["key"] == "reach" and result["quality"]["confidence"] == "high"
    assert heights["reach"]["confidence"] == "high" and heights["reach"]["careful"] == []
    assert heights["flight"]["confidence"] == "low" and len(heights["flight"]["careful"]) == 2
    assert all(f["about"] and f["topic"] for f in result["quality"]["flags"])


def test_two_phases_calibration_then_jump(tmp_path):
    """Phase 1: a clip with only the standing reach is the calibration. Phase 2: a later jump,
    at another distance from the camera, is measured at the hand against it."""
    from app.analysis.pose import PoseSeries

    first, truth = make_jump(JumpSpec(fps=30.0, reach_before=1.5))
    keep = first.t < truth["t_reach_end"] + 1.2
    standing = PoseSeries("color", first.width, first.height, first.t[keep], first.xy[keep], first.z[keep],
                          first.vis[keep], first.valid[keep])
    athlete = {"id": "a", "label": "A", "body_height_m": truth["body_height_m"], "body_mass_kg": 80.0, "reach": None}
    cal_dir = tmp_path / "calibration"
    cal_dir.mkdir()
    standing.save(cal_dir / "pose_color.csv")
    write_meta(cal_dir, {"trigger": "reach", "athlete": athlete})
    cal = build_result(cal_dir, load_folder_pose(cal_dir), Settings(), keyframes=False)
    assert cal["status"] == "reach"
    assert cal["headline"]["value"] == pytest.approx(truth["standing_reach_cm"], abs=1.0)
    assert cal["calibration"]["headroom_cm"] > 0
    calibration = cal["reach"]["calibration"]

    later, truth2 = make_jump(JumpSpec(fps=30.0, px_per_m=230.0, flight_time=0.56))
    later.stream = "color"
    jump_dir = tmp_path / "jump"
    jump_dir.mkdir()
    later.save(jump_dir / "pose_color.csv")
    write_meta(jump_dir, {"trigger": "button", "athlete": {**athlete, "reach": calibration}})
    result = build_result(jump_dir, load_folder_pose(jump_dir), Settings(), keyframes=False)
    heights = {h["key"]: h for h in result["heights"]}
    assert result["headline"]["key"] == "reach" and result["headline"]["label"] == "Jump height"
    assert result["headline"]["value"] == pytest.approx(truth2["jump_reach_cm"] - truth["standing_reach_cm"], abs=2.5)
    assert heights["flight"]["value"] < result["headline"]["value"]            # the flight leaves out the toe stretch
    assert "the calibration in the profile" in heights["reach"]["explain"]["how"]

    # A calibration clip in which nobody reaches up says what was missing.
    plain, _ = make_jump(JumpSpec(fps=30.0))
    still = plain.t < plain.t[0] + 1.2
    nothing = PoseSeries("color", plain.width, plain.height, plain.t[still], plain.xy[still], plain.z[still],
                         plain.vis[still], plain.valid[still])
    miss_dir = tmp_path / "missed"
    miss_dir.mkdir()
    nothing.save(miss_dir / "pose_color.csv")
    write_meta(miss_dir, {"trigger": "reach", "athlete": athlete})
    missed = build_result(miss_dir, load_folder_pose(miss_dir), Settings(), keyframes=False)
    assert missed["status"] == "no_jump" and "No standing reach was found" in missed["message"]
