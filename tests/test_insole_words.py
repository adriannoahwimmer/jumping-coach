"""One sentence and a few numbers from the pressure insoles, and the two rules that use them."""
import pytest

from app.coaching import voice
from app.coaching.insole_words import insole_remark
from app.coaching.rules import choose_tip


def _ins(left=None, right=None, left_share=None, takeoff=(0.0, 0.0), uncertainty_ms=10.0, landing_heel=0.05):
    """The insole part of a result, as analysis/insoles.py writes it (only what is used here)."""
    push, per_foot, feet = {}, {}, {}
    for foot, shares, t_off in (("left", left, takeoff[0]), ("right", right, takeoff[1])):
        if shares is None:
            continue
        front, heel = shares
        push[foot] = {"front": front, "mid": 1 - front - heel, "heel": heel, "inner": 0.5, "outer": 0.5, "sum": 1000.0}
        per_foot[foot] = {"takeoff": t_off, "landing": 0.5, "landing_shares": {"front": 1 - landing_heel, "mid": 0.0,
                                                                                 "heel": landing_heel, "inner": 0.5,
                                                                                 "outer": 0.5, "sum": 500.0}}
        feet[foot] = {"frames": 100, "rate_hz": 50.0}
    return {"feet": feet, "missing_feet": [f for f in ("left", "right") if f not in feet],
            "flight": {"push": push, "per_foot": per_foot, "left_share": left_share, "uncertainty_ms": uncertainty_ms}}


def test_even_push_over_the_balls_of_the_feet():
    r = insole_remark(_ins(left=(0.9, 0.0), right=(0.88, 0.02), left_share=0.52), standing_left=0.50)
    assert r["say"] == "You pushed off evenly over the balls of both feet."
    assert r["values"]["insole_uneven"] == 0.0 and r["values"]["insole_feet"] == 2.0


def test_one_foot_carrying_more_is_judged_against_standing_still():
    # 64 % on the left in the push, 50 % when standing: said, and worth a tip.
    r = insole_remark(_ins(left=(0.9, 0.0), right=(0.9, 0.0), left_share=0.64), standing_left=0.50)
    assert r["say"].startswith("Your left foot carried more of the push: 64 percent") and "50 when you stand" in r["say"]
    assert choose_tip({**r["values"], "is_one_foot": 0.0})["id"] == "even_push"
    assert "left insole carried 64 %" in choose_tip({**r["values"], "is_one_foot": 0.0})["why"]
    # The same 64 % from an athlete whose left insole already reads 60 % when standing: nothing to say.
    same = insole_remark(_ins(left=(0.9, 0.0), right=(0.9, 0.0), left_share=0.64), standing_left=0.60)
    assert same["values"]["insole_uneven"] == 0.0 and "carried more" not in same["say"]
    # Without a measurement of standing still the limit is wider (the insoles are not matched).
    assert insole_remark(_ins(left=(0.9, 0.0), right=(0.9, 0.0), left_share=0.64))["values"]["insole_uneven"] == 0.0
    # One-foot takeoff: left against right means nothing.
    one = insole_remark(_ins(left=(0.9, 0.0), right=(0.9, 0.0), left_share=0.80), standing_left=0.5, two_foot=False)
    assert "insole_uneven" not in one["values"]


def test_heels_and_late_foot():
    assert "pressure on your heels while you pushed off" in insole_remark(
        _ins(left=(0.6, 0.3), right=(0.7, 0.2), left_share=0.5), standing_left=0.5)["say"]
    landed = insole_remark(_ins(left=(0.9, 0.0), right=(0.9, 0.0), left_share=0.5, landing_heel=0.6), standing_left=0.5)
    assert landed["say"] == "You landed on your heels."
    assert choose_tip({**landed["values"], "is_one_foot": 0.0})["id"] == "land_soft"
    late = insole_remark(_ins(left=(0.9, 0.0), right=(0.9, 0.0), left_share=0.5, takeoff=(0.09, 0.0)), standing_left=0.5)
    assert late["say"] == "Your left foot left the ground 90 milliseconds after the other one."
    # A gap smaller than the insoles can time is not mentioned.
    coarse = insole_remark(_ins(left=(0.9, 0.0), right=(0.9, 0.0), left_share=0.5, takeoff=(0.09, 0.0), uncertainty_ms=220.0),
                           standing_left=0.5)
    assert "left the ground" not in coarse["say"]


def test_one_insole_only_and_no_flight():
    r = insole_remark(_ins(left=(0.95, 0.0)))
    assert r["say"] == "You pushed off over the ball of your left foot." and "Only the left insole" in r["notes"][0]
    assert r["values"]["insole_feet"] == 1.0 and "insole_side_diff" not in r["values"]
    assert insole_remark(None) is None and insole_remark({"feet": {}, "flight": None}) is None


def test_the_voice_adds_the_insole_sentence_to_the_height():
    result = {"status": "ok", "headline": {"key": "hips", "value": 24.4}, "tip": {"text": "Use your arms."},
              "insoles": {"remark": {"say": "You landed on your heels."}}}
    parts = voice.spoken_parts(result)
    assert parts == ["Your hips rose 24 centimetres above standing. You landed on your heels.", "Use your arms."]
