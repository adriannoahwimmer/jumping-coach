"""Heights with the depth camera, the top of the head and the fingertips.

Checked on the simulated figure, which can also come towards the camera with a real
camera's perspective, and on made-up depth pictures. The real depth camera is not part of
these tests: what it delivers has to be checked at the camera (python -m app.cli check).
"""
import numpy as np
import pytest

from app.analysis.depth import athlete_distance, load_distance, save_depth, trunk_distance
from app.analysis.detail import Detail
from app.analysis.pose import IDX, PoseSeries
from app.analysis.video_metrics import analyse_pose
from app.coaching import voice
from tests.synth_pose import JumpSpec, make_jump


def _depth(truth: dict, every: int = 6, noise: float = 0.0, seed: int = 3) -> dict:
    """What the depth camera would deliver: the distance at every n-th picture."""
    rng = np.random.default_rng(seed)
    z = truth["distance_m"][::every]
    return {"t": truth["t"][::every], "z": z * (1.0 + noise * rng.standard_normal(len(z))), "focal_px": truth["focal_px"]}


def _detail_for(pose: PoseSeries, truth: dict, tip_above_wrist_m: float = 0.19) -> Detail:
    """Close-up measurements as the two extra models would give them: the top of the head at
    the true body height and the fingertips a hand's length above the wrist."""
    floor_y = truth["horizon_y"] + 1.2 * truth["scale"]            # the simulated camera is 1.2 m up
    head_y = floor_y - truth["body_height_m"] * truth["scale"]
    wrist_y = pose.xy[:, IDX["right_wrist"], 1]
    tip_y = wrist_y - tip_above_wrist_m * truth["scale"]
    nan = np.full(len(pose), np.nan)
    return Detail(pose.t.copy(), head_y, {"left": tip_y.copy(), "right": tip_y}, {"left": nan.copy(), "right": nan.copy()})


@pytest.mark.parametrize("fps", [99.0, 30.0])
def test_jump_towards_the_camera_is_measured_with_the_depth_camera(fps):
    """The athlete comes 1 m per second closer, also during the flight. With the distance
    from the depth camera the reach height is right; without it, it is far off."""
    pose, truth = make_jump(JumpSpec(fps=fps, reach_before=1.2, approach_speed=1.0, px_per_m=170.0, flight_time=0.52))
    every = 6 if fps > 50 else 2
    va = analyse_pose(pose, body_height_m=truth["body_height_m"], depth=_depth(truth, every, noise=0.01))
    assert va.status == "ok" and va.scale_source == "depth" and va.ruler.moving
    assert va.reach["usable"]
    assert va.values["reach_jump_cm"] == pytest.approx(truth["reach_gain_cm"], abs=4.0)
    assert va.values["hip_rise_flight_cm"] == pytest.approx(truth["jump_height_cm"], abs=3.0)
    assert va.values["distance_takeoff_m"] == pytest.approx(
        float(np.interp(truth["t_takeoff"], truth["t"], truth["distance_m"])), abs=0.1)
    assert any(f["key"] == "toward_camera" and f["level"] == "info" for f in va.flags)
    # The same clip without depth pictures: the body-size scale of one moment does not fit the others.
    plain = analyse_pose(pose, body_height_m=truth["body_height_m"])
    wrong = plain.values.get("reach_jump_cm")
    assert wrong is None or abs(wrong - truth["reach_gain_cm"]) > 2 * abs(va.values["reach_jump_cm"] - truth["reach_gain_cm"])


def test_depth_camera_agrees_with_the_body_when_nobody_moves():
    pose, truth = make_jump(JumpSpec(fps=30.0, reach_before=1.2))
    with_depth = analyse_pose(pose, body_height_m=truth["body_height_m"], depth=_depth(truth, 2))
    plain = analyse_pose(pose, body_height_m=truth["body_height_m"])
    assert with_depth.scale_source == "depth" and not with_depth.ruler.moving
    assert with_depth.values["depth_scale_ratio"] == pytest.approx(1.0, abs=0.02)
    assert with_depth.values["reach_jump_cm"] == pytest.approx(plain.values["reach_jump_cm"], abs=1.0)
    assert with_depth.cross["source"] == "standing reach"          # the body ruler is kept as the cross-check
    assert with_depth.cross["reach_cm"] == pytest.approx(plain.values["reach_jump_cm"], abs=0.5)


def test_a_depth_camera_that_reads_too_far_is_corrected_by_the_calibration():
    """Our OAK-D Lite read 4.10 m at about 3.85 m and 6.28 m at about 5.25 m: the error of a
    stereo camera that is a little out of adjustment (1/true = 1/read + bias). The standing
    athlete, whose size is known, gives the bias; the jump towards the camera is then right."""
    pose, truth = make_jump(JumpSpec(fps=30.0, reach_before=1.2, approach_speed=1.0, px_per_m=170.0, flight_time=0.52))
    depth = _depth(truth, 2)
    depth["z"] = 1.0 / (1.0 / depth["z"] - 0.03)                    # reads too far, more so far away
    va = analyse_pose(pose, body_height_m=truth["body_height_m"], depth=depth)
    assert va.scale_source == "depth" and va.values["depth_bias"] == pytest.approx(0.03, abs=0.004)
    assert va.values["distance_read_m"] > va.values["distance_takeoff_m"] + 0.2
    assert va.values["reach_jump_cm"] == pytest.approx(truth["reach_gain_cm"], abs=4.0)
    # The bias from a calibration clip is kept in the profile and used in a later clip.
    jump_only, truth2 = make_jump(JumpSpec(fps=30.0, approach_speed=1.0, px_per_m=170.0, flight_time=0.52))
    read = _depth(truth2, 2)
    read["z"] = 1.0 / (1.0 / read["z"] - 0.03)
    later = analyse_pose(jump_only, body_height_m=truth2["body_height_m"], depth=read,
                         calibration={**_profile_of(va), "depth_bias": va.values["depth_bias"]})
    assert later.scale_source == "depth"
    assert later.values["distance_takeoff_m"] == pytest.approx(
        float(np.interp(truth2["t_takeoff"], truth2["t"], truth2["distance_m"])), abs=0.15)


def _profile_of(va) -> dict:
    return {key: va.stance[key] for key in ("reach_ratio", "seg_ratio", "hip_ratio", "tip_ratio", "ref_frac", "ref_kind")}


def test_depth_far_from_the_body_scale_is_not_used():
    pose, truth = make_jump(JumpSpec(fps=30.0, reach_before=1.2))
    depth = _depth(truth, 2)
    depth["z"] = depth["z"] * 1.4                                   # as if the camera looked past the athlete
    va = analyse_pose(pose, body_height_m=truth["body_height_m"], calibration=None, depth={**depth, "focal_px": truth["focal_px"]})
    # An error that large is not believed as a camera bias: the body ruler is used and the result is right.
    assert va.scale_source == "standing reach" and any(f["key"] == "depth_disagrees" for f in va.flags)
    assert va.values["reach_jump_cm"] == pytest.approx(truth["reach_gain_cm"], abs=2.0)
    # Without a standing reach in the clip, a depth that disagrees with the body by 40 % is dropped.
    jump_only, truth2 = make_jump(JumpSpec(fps=30.0))
    bad = _depth(truth2, 2)
    bad["z"] = bad["z"] * 1.4
    va = analyse_pose(jump_only, body_height_m=truth2["body_height_m"], depth=bad)
    assert va.scale_source == "body height"
    assert any(f["key"] == "depth_disagrees" for f in va.flags)


def test_top_of_the_head_and_fingertips_are_used_when_found():
    pose, truth = make_jump(JumpSpec(fps=30.0, reach_before=1.2))
    detail = _detail_for(pose, truth)
    va = analyse_pose(pose, body_height_m=truth["body_height_m"], detail=detail)
    assert va.stance["ref_kind"] == "head" and va.stance["upright"] is not None
    assert va.reach["point"] == "fingertips" and va.reach["usable"]
    # Fingertips are a hand's length above the wrist in both pictures: same gain, higher absolute heights.
    assert va.values["reach_jump_cm"] == pytest.approx(truth["reach_gain_cm"], abs=1.5)
    assert va.values["standing_reach_cm"] == pytest.approx(truth["standing_reach_cm"] + 19.0, abs=1.5)
    assert va.values["touch_cm"] == pytest.approx(truth["jump_reach_cm"] + 19.0, abs=2.0)
    # A head found far from where the eyes say it must be is not believed.
    wrong = Detail(detail.t, detail.head_y - 0.25 * truth["px_per_m"], detail.tip_y, detail.tip_x)
    assert analyse_pose(pose, body_height_m=truth["body_height_m"], detail=wrong).stance["ref_kind"] == "eyes"


def test_fingertips_only_in_the_calibration_still_give_the_touch_height():
    """Fingertips found while standing but not at the top of the jump: the knuckles give the
    gain, and the touch height is the standing fingertip reach plus that gain."""
    pose, truth = make_jump(JumpSpec(fps=30.0, reach_before=1.2))
    detail = _detail_for(pose, truth)
    for hand in ("left", "right"):
        detail.tip_y[hand][pose.t > truth["t_reach_end"]] = np.nan
    va = analyse_pose(pose, body_height_m=truth["body_height_m"], detail=detail)
    assert va.reach["point"] == "knuckles"
    assert va.values["reach_jump_cm"] == pytest.approx(truth["reach_gain_cm"], abs=1.5)
    assert va.values["touch_cm"] == pytest.approx(truth["jump_reach_cm"] + 19.0, abs=2.5)


def test_detail_round_trip():
    detail = Detail(np.array([1.0, 2.0]), np.array([10.0, np.nan]),
                    {"left": np.array([np.nan, 5.0]), "right": np.array([4.0, 4.5])},
                    {"left": np.array([np.nan, 7.0]), "right": np.array([8.0, 8.5])})
    again = Detail.from_json(detail.to_json())
    assert np.isnan(again.head_y[1]) and again.head_y[0] == 10.0
    assert again.tip_between(0.0, 3.0, "right") == pytest.approx(4.125)
    assert np.isnan(again.tip_between(0.0, 3.0, "left"))            # one picture is not enough


def test_distance_of_the_trunk_from_depth_pictures(tmp_path):
    """A person 4.2 m away in front of a wall 7 m away, with holes in the depth picture."""
    pose, _ = make_jump(JumpSpec(fps=30.0, width=640, height=360, px_per_m=120.0))
    rng = np.random.default_rng(1)
    times, pictures = [], []
    for k in range(0, 60, 2):
        mm = np.full((180, 320), 7000, np.uint16)
        xy = pose.xy[k] / 2.0                                       # depth pictures are half the size
        lo, hi = np.nanmin(xy, axis=0).astype(int), np.nanmax(xy, axis=0).astype(int)
        mm[max(lo[1], 0):hi[1] + 1, max(lo[0] - 6, 0):hi[0] + 7] = 4200
        mm[rng.random(mm.shape) < 0.15] = 0                         # pixels the camera could not match
        times.append(float(pose.t[k]))
        pictures.append(mm)
    z, n = trunk_distance(pictures[0], pose.xy[0], pose.width, pose.height)
    assert z == pytest.approx(4.2, abs=0.01) and n > 30
    save_depth(tmp_path, times, pictures)
    series = athlete_distance(tmp_path, "color", pose)
    assert len(series["t"]) == 30 and np.nanmedian(series["z"]) == pytest.approx(4.2, abs=0.01)
    assert load_distance(tmp_path, "color")["z"].shape == (30,)
    # Only the wall behind a hole: no distance, not the wall's.
    empty = np.zeros((180, 320), np.uint16)
    assert np.isnan(trunk_distance(empty, pose.xy[0], pose.width, pose.height)[0])


def test_the_voice_leads_through_calibration_and_jump():
    assert "arms down" in voice.GUIDE["reach_tall"] and "hand up" in voice.GUIDE["reach_up"]
    assert voice.GUIDE["jump_go"].rstrip("!").endswith("Jump")
    touched = {"status": "ok", "headline": {"key": "reach", "value": 58.6}, "reach": {"touch_cm": 301.4}, "tip": None}
    assert voice.spoken_parts(touched) == ["59 centimetres above your standing reach. You touched 301 centimetres."]


def test_a_tape_measured_reach_is_the_ruler():
    """The athlete's standing reach measured with a tape replaces the body proportions:
    the standing fingertip height is exactly the tape value and every length follows it."""
    pose, truth = make_jump(JumpSpec(fps=30.0, reach_before=1.2))
    detail = _detail_for(pose, truth)
    by_body = analyse_pose(pose, body_height_m=truth["body_height_m"], detail=detail)
    camera_cm = by_body.values["standing_reach_cm"]
    tape_cm = camera_cm * 1.03                                       # the camera was 3 % low for this athlete
    va = analyse_pose(pose, body_height_m=truth["body_height_m"], detail=detail, tape_reach_m=tape_cm / 100.0)
    assert va.values["standing_reach_cm"] == pytest.approx(tape_cm, abs=0.05)
    assert va.values["reach_jump_cm"] == pytest.approx(1.03 * by_body.values["reach_jump_cm"], abs=0.3)
    assert va.values["touch_cm"] == pytest.approx(tape_cm + va.values["reach_jump_cm"], abs=0.3)
    # A tape value that cannot belong to this athlete (a typing mistake) is ignored.
    typo = analyse_pose(pose, body_height_m=truth["body_height_m"], detail=detail, tape_reach_m=camera_cm * 1.3 / 100.0)
    assert typo.values["standing_reach_cm"] == pytest.approx(camera_cm, abs=0.05)


def test_a_hand_that_rises_much_less_than_the_body_is_not_the_jump_height():
    """Real case from Sunday night: reach +4 cm for a jump in which the body rose 22 cm,
    because the arm was not stretched at the top. The hand is then not used."""
    pose, truth = make_jump(JumpSpec(fps=30.0, reach_before=1.2))
    bent = pose.xy.copy()
    air = (pose.t >= truth["t_takeoff"] - 0.1) & (pose.t <= truth["t_landing"])
    for side in ("left", "right"):
        for part in ("wrist", "index", "pinky", "thumb"):
            bent[air, IDX[f"{side}_{part}"], 1] += 0.30 * truth["px_per_m"]      # the hand 30 cm lower than it could be
    lazy = PoseSeries(pose.stream, pose.width, pose.height, pose.t, bent, pose.z, pose.vis, pose.valid)
    va = analyse_pose(lazy, body_height_m=truth["body_height_m"])
    assert va.reach["arm_not_stretched"] and not va.reach["usable"]
    assert "reach_jump_cm" not in va.values and "hip_rise_cm" in va.values
    assert any(f["key"] == "arm_not_stretched" for f in va.flags)
