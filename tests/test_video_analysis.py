"""The video analysis must recover the known numbers of a simulated jump."""
import numpy as np
import pytest

from app.analysis.pose import IDX, PoseSeries
from app.analysis.video_events import LiveJumpDetector, _hip_flight_peak
from app.analysis.video_metrics import analyse_pose
from tests.synth_pose import JumpSpec, make_jump


@pytest.mark.parametrize("fps", [99.0, 30.0])
@pytest.mark.parametrize("flight", [0.42, 0.50, 0.58])
def test_flight_time_and_height(fps, flight):
    pose, truth = make_jump(JumpSpec(fps=fps, flight_time=flight))
    va = analyse_pose(pose)
    assert va.status == "ok"
    assert va.events.fit_used
    assert va.values["flight_time_s"] == pytest.approx(truth["flight_time"], abs=0.004)
    assert va.values["jump_height_cm"] == pytest.approx(truth["jump_height_cm"], abs=0.6)


@pytest.mark.parametrize("fps,tol_cm", [(99.0, 1.5), (30.0, 3.0)])
def test_height_with_marker_noise(fps, tol_cm):
    errors = []
    for seed in range(8):
        pose, truth = make_jump(JumpSpec(fps=fps, noise_px=2.0, seed=seed))
        va = analyse_pose(pose)
        assert va.status == "ok"
        errors.append(va.values["jump_height_cm"] - truth["jump_height_cm"])
    assert np.max(np.abs(errors)) < tol_cm


def test_events_and_scale():
    pose, truth = make_jump(JumpSpec())
    va = analyse_pose(pose)
    ev = va.events
    assert ev.t_takeoff == pytest.approx(truth["t_takeoff"], abs=0.01)
    assert ev.t_landing == pytest.approx(truth["t_landing"], abs=0.01)
    assert ev.t_lowest == pytest.approx(truth["t_lowest"], abs=0.04)
    assert ev.t_start == pytest.approx(truth["t_start"], abs=0.08)
    assert va.scale_source == "gravity"
    assert va.px_per_m == pytest.approx(truth["px_per_m"], rel=0.03)
    assert va.values["cm_depth_cm"] == pytest.approx(truth["cm_depth_cm"], abs=1.5)


def test_joint_angles():
    pose, truth = make_jump(JumpSpec())
    va = analyse_pose(pose)
    v = va.values
    assert v["knee_min_deg"] == pytest.approx(truth["knee_min_deg"], abs=3)
    assert v["hip_lowest_deg"] == pytest.approx(truth["hip_min_deg"], abs=3)
    assert v["knee_takeoff_deg"] > 170
    assert v["hip_takeoff_deg"] > 170
    assert v["arm_takeoff_deg"] == pytest.approx(truth["arm_takeoff_deg"], abs=6)
    assert v["arm_range_deg"] == pytest.approx(truth["arm_range_deg"], abs=8)
    assert v["time_to_takeoff_s"] == pytest.approx(0.75, abs=0.08)


@pytest.mark.parametrize("facing,near", [(1, "right"), (-1, "left")])
def test_facing_either_way(facing, near):
    pose, truth = make_jump(JumpSpec(facing=facing, near=near))
    va = analyse_pose(pose)
    assert va.side == near
    assert va.facing == facing
    assert va.values["arm_takeoff_deg"] == pytest.approx(truth["arm_takeoff_deg"], abs=6)
    assert va.values["arm_min_deg"] < -20


def test_weak_arm_swing_is_measured():
    pose, _ = make_jump(JumpSpec(arm_back=-5.0, arm_takeoff=40.0))
    va = analyse_pose(pose)
    assert va.values["arm_range_deg"] < 60
    assert va.values["arm_takeoff_deg"] < 60


def test_shallow_countermovement_is_measured():
    deep, _ = make_jump(JumpSpec(crouch=1.0))
    shallow, _ = make_jump(JumpSpec(crouch=0.4))
    assert analyse_pose(shallow).values["knee_min_deg"] > analyse_pose(deep).values["knee_min_deg"] + 30
    assert analyse_pose(shallow).values["cm_depth_cm"] < analyse_pose(deep).values["cm_depth_cm"] - 8


def test_no_jump_and_no_person():
    pose, _ = make_jump(JumpSpec())
    standing = PoseSeries(pose.stream, pose.width, pose.height, pose.t[:120], pose.xy[:120], pose.z[:120],
                          pose.vis[:120], pose.valid[:120])
    assert analyse_pose(standing).status == "no_jump"
    nobody = PoseSeries(pose.stream, pose.width, pose.height, pose.t, np.full_like(pose.xy, np.nan),
                        pose.z, pose.vis, np.zeros(len(pose), bool))
    assert analyse_pose(nobody).status == "no_person"


def test_swinging_feet_use_hip_arc_to_confirm_flight():
    """A synthetic jump remains a jump when airborne feet stop tracing a parabola."""
    pose, truth = make_jump(JumpSpec(flight_time=0.50))
    u = (pose.t - truth["t_takeoff"]) / truth["flight_time"]
    swing = 40 * np.sin(2 * np.pi * u) ** 2 * ((0 < u) & (u < 1))
    foot_points = [IDX[f"{side}_{landmark}"] for side in ("left", "right")
                   for landmark in ("ankle", "heel", "foot_index")]
    pose.xy[:, foot_points, 1] -= swing[:, None]

    va = analyse_pose(pose)
    assert va.status == "ok"
    assert va.events.hip_confirmed
    assert not va.events.fit_used
    assert va.events.t_takeoff == pytest.approx(truth["t_takeoff"], abs=0.04)
    assert va.events.t_landing == pytest.approx(truth["t_landing"], abs=0.04)
    assert va.events.t_takeoff < va.events.t_peak < va.events.t_landing
    assert va.confidence != "high"
    assert any(f["key"] == "fit" and f["level"] == "warning" and f["about"] == ["flight"]
               for f in va.flags)
    assert va.scale_source != "gravity"


@pytest.mark.parametrize("motion", ["walking", "step", "small_wobble", "missing", "tracking_noise"])
def test_hip_confirmation_rejects_non_flight(motion):
    t = np.linspace(0, 0.4, 25)
    body = 400.0
    if motion == "walking":
        y = 500 - 200 * t                 # moving away: no downward half of the arc
    elif motion == "step":
        y = 500 - 200 * t ** 2            # wrong curvature
    elif motion == "small_wobble":
        y = 500 + 50 * (t - 0.2) ** 2     # only 2 px of rise
    elif motion == "tracking_noise":
        y = 500 + 1200 * (t - 0.2) ** 2 + 25 * np.sin(60 * t)
    else:
        y = 500 + 1200 * (t - 0.2) ** 2
        y[8:16] = np.nan                  # insufficient evidence through the apex
    assert _hip_flight_peak(t, y, body) is None


def test_pose_csv_round_trip(tmp_path):
    pose, _ = make_jump(JumpSpec(fps=30.0))
    path = tmp_path / "pose_synthetic.csv"
    pose.save(path)
    loaded = PoseSeries.load(path)
    assert loaded.stream == "synthetic"
    assert len(loaded) == len(pose)
    assert np.allclose(loaded.xy, pose.xy, atol=0.01)
    a, b = analyse_pose(pose), analyse_pose(loaded)
    assert b.values["jump_height_cm"] == pytest.approx(a.values["jump_height_cm"], abs=0.2)


def test_live_detector_sees_one_jump():
    pose, truth = make_jump(JumpSpec(fps=99.0))
    detector = LiveJumpDetector()
    events = []
    for i in range(0, len(pose), 5):          # the live skeleton runs at about 20 per second
        lm = np.concatenate([pose.xy[i], np.zeros((33, 1)), np.ones((33, 1))], axis=1)
        event = detector.update(pose.t[i], lm)
        if event:
            events.append(event)
    assert len(events) == 1
    assert events[0]["t_takeoff"] == pytest.approx(truth["t_takeoff"], abs=0.15)
    assert events[0]["t_landing"] == pytest.approx(truth["t_landing"], abs=0.15)


def test_high_speed_window_measures_the_flight():
    """Only the frames around the flight are available, as for the high-speed camera."""
    from app.analysis.video_events import measure_flight

    pose, truth = make_jump(JumpSpec(fps=99.0, flight_time=0.47, noise_px=1.5))
    keep = (pose.t >= truth["t_takeoff"] - 0.2) & (pose.t <= truth["t_landing"] + 0.2)
    window = PoseSeries(pose.stream, pose.width, pose.height, pose.t[keep], pose.xy[keep], pose.z[keep],
                        pose.vis[keep], pose.valid[keep])
    flight = measure_flight(window, "right")
    assert flight.found and flight.fit_used
    assert flight.flight_time == pytest.approx(0.47, abs=0.006)


# ---- jump type and the heights measured in the picture ----

def test_standing_jump_is_recognised_as_standing():
    pose, _ = make_jump(JumpSpec(fps=30.0))
    va = analyse_pose(pose)
    assert va.phases.jump_type == "standing"
    assert va.phases.takeoff_feet == "both"
    assert "ground_contact_s" not in va.values           # no plant: the feet never left the floor
    assert va.values["is_standing"] == 1.0 and va.values["side_view"] == 1.0
    assert va.values["time_to_takeoff_s"] == pytest.approx(0.75, abs=0.08)


def test_both_body_sides_are_reported():
    pose, truth = make_jump(JumpSpec())
    v = analyse_pose(pose).values
    for side in ("left", "right"):
        assert v[f"{side}_knee_min_deg"] == pytest.approx(truth["knee_min_deg"], abs=3)
        assert v[f"{side}_knee_takeoff_deg"] > 170
        assert v[f"{side}_arm_range_deg"] == pytest.approx(truth["arm_range_deg"], abs=8)
    assert v["right_visibility"] > v["left_visibility"]   # the right side faces the camera


@pytest.mark.parametrize("fps", [99.0, 30.0])
def test_reach_height_from_a_standing_reach_in_the_clip(fps):
    pose, truth = make_jump(JumpSpec(fps=fps, reach_before=1.2))
    va = analyse_pose(pose, body_height_m=truth["body_height_m"])
    assert va.status == "ok" and va.scale_source == "standing reach"
    assert va.reach["usable"] and va.reach["source"] == "this clip"
    assert va.values["standing_reach_cm"] == pytest.approx(truth["standing_reach_cm"], abs=1.0)
    assert va.values["reach_jump_cm"] == pytest.approx(truth["reach_gain_cm"], abs=1.5)
    # The hand rises more than the flight-time height: the body stretches before takeoff.
    assert va.values["reach_jump_cm"] > va.values["jump_height_cm"]
    # (The simulated figure gains its takeoff speed in an instant, which costs accuracy between two pictures.)
    assert va.values["hip_rise_flight_cm"] == pytest.approx(truth["jump_height_cm"], abs=1.5 if fps > 50 else 2.5)
    assert va.values["hip_rise_cm"] > va.values["hip_rise_flight_cm"]


def test_reach_height_from_the_profile_at_another_distance():
    """Standing reach measured once; a later jump, further from the camera, uses the stored proportions."""
    from app.pipeline import _calibration_of

    first, truth = make_jump(JumpSpec(reach_before=1.2))
    stance = analyse_pose(first, body_height_m=truth["body_height_m"]).stance
    calibration = _calibration_of(stance, None)
    later, truth2 = make_jump(JumpSpec(px_per_m=230.0, flight_time=0.56))
    va = analyse_pose(later, body_height_m=truth["body_height_m"], calibration=calibration)
    assert va.scale_source == "profile" and va.reach["usable"]
    assert va.values["reach_jump_cm"] == pytest.approx(truth2["jump_reach_cm"] - truth["standing_reach_cm"], abs=2.5)
    # Without a standing reach there is no reach height, only the flight-time height.
    assert "reach_jump_cm" not in analyse_pose(later, body_height_m=truth["body_height_m"]).values


def test_clip_with_only_a_standing_reach():
    pose, truth = make_jump(JumpSpec(fps=30.0, reach_before=1.5))
    keep = pose.t < truth["t_reach_end"] + 1.2
    clip = PoseSeries(pose.stream, pose.width, pose.height, pose.t[keep], pose.xy[keep], pose.z[keep],
                      pose.vis[keep], pose.valid[keep])
    va = analyse_pose(clip, body_height_m=truth["body_height_m"])
    assert va.status == "reach"
    assert va.values["standing_reach_cm"] == pytest.approx(truth["standing_reach_cm"], abs=1.0)
