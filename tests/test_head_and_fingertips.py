"""Heights with the top of the head, the fingertips and a tape-measured standing reach.

Checked on the simulated figure. The two close-up models themselves (head and hand) are not
part of these tests: their output is simulated here as they would deliver it.
"""
import numpy as np
import pytest

from app.analysis.detail import Detail
from app.analysis.pose import IDX, PoseSeries
from app.analysis.video_metrics import analyse_pose
from tests.synth_pose import JumpSpec, make_jump


def _detail_for(pose: PoseSeries, truth: dict, tip_above_wrist_m: float = 0.19) -> Detail:
    """Close-up measurements as the two extra models would give them: the top of the head at
    the true body height and the fingertips a hand's length above the wrist."""
    floor_y = truth["horizon_y"] + 1.2 * truth["scale"]            # the simulated camera is 1.2 m up
    head_y = floor_y - truth["body_height_m"] * truth["scale"]
    wrist_y = pose.xy[:, IDX["right_wrist"], 1]
    tip_y = wrist_y - tip_above_wrist_m * truth["scale"]
    nan = np.full(len(pose), np.nan)
    return Detail(pose.t.copy(), head_y, {"left": tip_y.copy(), "right": tip_y}, {"left": nan.copy(), "right": nan.copy()})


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
    assert "reach_jump_cm" not in va.values
    assert any(f["key"] == "arm_not_stretched" for f in va.flags)
