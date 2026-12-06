"""What the pressure insoles say about a jump, in one spoken sentence and a few numbers.

The insoles deliver raw pressure counts for 16 zones under each foot. The counts rise with
pressure but not in proportion to it, and the two insoles are not matched to each other. So
only statements are made that survive that:

  where under the foot   share of a foot's own pressure on the balls of the foot or the heel,
                         while pushing off and at landing (one foot compared with itself)
  left against right     only against the same athlete standing still in the calibration
                         (how the pressure was split there), and only when clearly different
  which foot left later  from the times, which do not depend on the size of the counts

The limits below are starting values chosen by us; they have not been checked on jumps yet.
"""
from __future__ import annotations

SIDE_DIFF = 0.12          # share of the push on one foot, away from the split when standing still
SIDE_DIFF_NO_BASE = 0.18  # ... away from half and half, when the athlete was not measured standing
HEEL_PUSH = 0.25          # share of a foot's pressure still on the heel while pushing off
HEEL_LANDING = 0.40       # share of a foot's pressure on the heel at landing
FRONT_CLEAR = 0.75        # share on toes and balls of the foot that counts as "over the balls of the feet"
TAKEOFF_GAP_MS = 60.0     # one foot leaving this much later than the other is worth saying


def _feet_text(feet: list[str]) -> str:
    return "both feet" if len(feet) == 2 else f"your {feet[0]} foot"


def insole_remark(ins: dict | None, standing_left: float | None = None, two_foot: bool = True) -> dict | None:
    """Numbers for the rules and one sentence for the voice, or None without a usable flight.

    `ins` is the insole part of a result (analysis/insoles.py). `standing_left` is the left
    foot's share of the pressure while the athlete stood still in the calibration.
    """
    flight = (ins or {}).get("flight") or {}
    push = {foot: s for foot, s in (flight.get("push") or {}).items() if s}
    if not push:
        return None
    per_foot = flight.get("per_foot") or {}
    feet = sorted(push)
    values: dict = {"insole_feet": float(len(ins.get("feet") or {})),
                    "insole_push_front": min(s["front"] for s in push.values()),
                    "insole_push_heel": max(s["heel"] for s in push.values())}
    landing = {foot: x["landing_shares"] for foot, x in per_foot.items() if x.get("landing_shares")}
    if landing:
        values["insole_landing_heel"] = max(s["heel"] for s in landing.values())
        values["insole_landing_front"] = min(s["front"] for s in landing.values())
    notes = []
    sentence = None

    # Left against right: only with both insoles and a two-foot takeoff.
    left_share = flight.get("left_share")
    if left_share is not None and two_foot and len(push) == 2:
        base = standing_left if standing_left is not None else 0.5
        diff = left_share - base
        strong = "left" if diff > 0 else "right"
        values.update(insole_left_share=float(left_share), insole_side_diff=abs(float(diff)),
                      insole_strong_foot=strong, insole_strong_pct=100.0 * (left_share if strong == "left" else 1 - left_share),
                      insole_standing_pct=100.0 * (base if strong == "left" else 1 - base))
        limit = SIDE_DIFF if standing_left is not None else SIDE_DIFF_NO_BASE
        values["insole_uneven"] = 1.0 if abs(diff) >= limit else 0.0
        if abs(diff) >= limit:
            sentence = (f"Your {strong} foot carried more of the push: {values['insole_strong_pct']:.0f} percent of the pressure"
                        + (f", against {values['insole_standing_pct']:.0f} when you stand." if standing_left is not None else "."))
        notes.append("Left against right is compared in raw pressure counts"
                     + (" and against your own split when standing still." if standing_left is not None
                        else "; there is no measurement of you standing still with the insoles to compare with."))

    # Which foot left the ground later (times, so independent of the counts).
    if len(per_foot) == 2 and two_foot and all(x.get("takeoff") is not None for x in per_foot.values()):
        gap = 1000.0 * (per_foot["left"]["takeoff"] - per_foot["right"]["takeoff"])
        values["insole_takeoff_gap_ms"] = abs(gap)
        if sentence is None and abs(gap) >= max(TAKEOFF_GAP_MS, 1.5 * float(flight.get("uncertainty_ms") or 0.0)):
            sentence = (f"Your {'left' if gap > 0 else 'right'} foot left the ground {abs(gap):.0f} milliseconds "
                        "after the other one.")

    if sentence is None and values["insole_push_heel"] >= HEEL_PUSH:
        sentence = f"You still had pressure on your heel{'s' if len(feet) == 2 else ''} while you pushed off."
    if sentence is None and values.get("insole_landing_heel", 0.0) >= HEEL_LANDING:
        sentence = "You landed on your heels."
    if sentence is None and values["insole_push_front"] >= FRONT_CLEAR:
        even = " evenly" if values.get("insole_uneven") == 0.0 else ""
        sentence = f"You pushed off{even} over the ball{'s' if len(feet) == 2 else ''} of {_feet_text(feet)}."
    if sentence is None:
        sentence = f"The insoles show nothing unusual under {_feet_text(feet)}."
    missing = (ins or {}).get("missing_feet") or []
    if missing:
        notes.append(f"Only the {feet[0]} insole was connected.")
    return {"values": values, "say": sentence, "notes": notes,
            "numbers": {"push_front_percent": round(100 * values["insole_push_front"]),
                        "push_heel_percent": round(100 * values["insole_push_heel"]),
                        "landing_heel_percent": (round(100 * values["insole_landing_heel"])
                                                 if "insole_landing_heel" in values else None),
                        "left_share_percent": round(100 * left_share) if left_share is not None else None,
                        "standing_left_percent": round(100 * standing_left) if standing_left is not None else None,
                        "takeoff_gap_ms": round(values["insole_takeoff_gap_ms"]) if "insole_takeoff_gap_ms" in values else None}}
