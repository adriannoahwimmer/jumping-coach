"""Wording of the spoken tip by Claude.

Which tip an athlete gets is decided by the rules in rules.yaml, never here. This module
only turns that tip into one or two spoken sentences that fit this jump. Claude may use the
measured numbers and the athlete's earlier jumps, but it cannot pick another tip, and every
number it says is checked against the measurements before it is spoken.

The fixed sentence from rules.yaml is spoken instead when there is no API key, when Claude
cannot be reached in time, or when its answer fails a check.

Nothing that identifies the athlete is sent: no name, no picture, no body height or weight.
"""
from __future__ import annotations

import json
import os
import re

from app.coaching.voice import load_env

DEFAULT_MODEL = "claude-opus-5-5"
# Models that take the server-side fallback for a declined request (a 400 on the others).
FALLBACK_MODELS = {"claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5"}
TIMEOUT_S = 12.0           # the athlete is waiting for the voice
MAX_SENTENCES = 2
MAX_WORDS = 45
SOURCE_CLAUDE, SOURCE_FIXED = "Claude", "fixed sentence"

SYSTEM = """\
You put a jump coach's advice into words. The words are spoken through a loudspeaker in a noisy hall \
right after the athlete lands, so they must be short and easy to follow by ear.

You get the measurements of one jump, the athlete's earlier jumps of the same kind, and the single tip that \
a fixed rule set chose for this jump. Say that tip in your own words so that it fits this jump: you can name \
one or two of the measured numbers, or compare with the earlier jumps, when that makes the advice more concrete.

Keep to this:
- Two sentences at most, about thirty words in total. The jump height has just been said; do not repeat it.
- Give exactly the tip you were handed. Do not add a second piece of advice and do not swap it for another one, \
even if another looks better to you: the choice of the tip is deliberate and has to stay reproducible.
- Use only numbers that appear in the data, rounded to whole numbers. Say units as words (centimetres, \
milliseconds, degrees).
- Plain spoken English, addressed to the athlete as "you". No lists, no markdown, no emoji, no quotation marks.

Answer with the spoken words only."""

# Tile values worth mentioning, by their key in the result.
NUMBER_KEYS = ("ground_contact", "rsi", "approach_speed", "flight_time", "arm_swing", "arm_takeoff", "knee_min",
               "cm_depth", "hip_share", "time_to_takeoff")


def tip_facts(result: dict, earlier: list[dict] | None = None) -> dict | None:
    """What Claude is told about one jump. `earlier` are summaries of the same athlete's
    earlier jumps (as in the jump list); only heights obtained the same way are compared."""
    tip = result.get("tip") or {}
    headline = result.get("headline") or {}
    if result.get("status") != "ok" or not tip.get("text") or headline.get("value") is None:
        return None
    jump = result.get("jump") or {}
    numbers = {}
    for tile in result.get("metrics") or []:
        if tile.get("key") in NUMBER_KEYS and isinstance(tile.get("value"), (int, float)):
            numbers[tile["label"]] = {"value": tile["value"], "unit": tile.get("unit", "")}
    facts = {
        "jump": {"type": jump.get("label"), "height_cm": headline["value"], "height_is": headline.get("sub"),
                 "height_is_an_estimate": headline.get("measured") is False},
        "numbers": numbers,
        "tip": {"kind": tip.get("category_label") or tip.get("category"), "title": tip.get("title"),
                "fixed_sentence": tip["text"], "why": tip.get("why")},
    }
    same = [j["headline"]["value"] for j in (earlier or [])
            if j.get("status") == "ok" and (j.get("headline") or {}).get("key") == headline.get("key")
            and j.get("jump_type") == jump.get("type") and isinstance((j.get("headline") or {}).get("value"), (int, float))]
    if same:
        # `earlier` is newest first. Differences are given ready-made so they need not be calculated.
        facts["earlier_jumps_of_the_same_kind"] = {
            "count": len(same), "previous_cm": same[0], "best_cm": max(same),
            "this_jump_minus_previous_cm": round(headline["value"] - same[0], 1),
            "this_jump_minus_best_cm": round(headline["value"] - max(same), 1),
        }
    return facts


def _numbers_in(value) -> list[float]:
    if isinstance(value, bool):
        return []
    if isinstance(value, (int, float)):
        return [float(value)]
    if isinstance(value, dict):
        return [n for v in value.values() for n in _numbers_in(v)]
    if isinstance(value, (list, tuple)):
        return [n for v in value for n in _numbers_in(v)]
    if isinstance(value, str):
        return [float(m) for m in re.findall(r"\d+(?:\.\d+)?", value)]
    return []


def check_wording(text: str, facts: dict) -> str | None:
    """None when the sentence may be spoken, otherwise the reason it may not."""
    text = (text or "").strip()
    if not text:
        return "the answer was empty"
    if re.search(r"[*#`_\[\]<>|]|\n\s*[-•\d]", text):
        return "the answer was formatted, not spoken words"
    if len(re.findall(r"[.!?]+(?=\s|$)", text)) > MAX_SENTENCES:
        return f"more than {MAX_SENTENCES} sentences"
    if len(text.split()) > MAX_WORDS:
        return f"more than {MAX_WORDS} words"
    known = _numbers_in(facts)
    for token in re.findall(r"\d+(?:[.,]\d+)?", text):
        n = float(token.replace(",", "."))
        # A measured value may be rounded, and a difference may be said without its sign.
        if n not in (1.0, 2.0) and not any(abs(abs(k) - n) <= 0.51 for k in known):   # "one hand", "two feet"
            return f"the number {token} is not one of the measurements"
    return None


def _model() -> str:
    return os.environ.get("ANTHROPIC_MODEL", "").strip() or DEFAULT_MODEL


def available() -> bool:
    load_env()
    return bool(os.environ.get("ANTHROPIC_API_KEY", "").strip())


def describe() -> dict:
    return {"claude": available(), "claude_model": _model()}


def _ask_claude(facts: dict) -> str:
    """One request to Claude. Raises RuntimeError with a readable reason on any failure."""
    import anthropic

    model = _model()
    request = dict(
        model=model,
        max_tokens=4000,                       # includes the model's own thinking; the answer is ~40 words
        output_config={"effort": "low"},       # a short rewording, and the athlete is waiting
        system=SYSTEM,
        messages=[{"role": "user", "content": json.dumps(facts, ensure_ascii=False, indent=1)}],
    )
    client = anthropic.Anthropic(timeout=TIMEOUT_S, max_retries=0)
    try:
        if model in FALLBACK_MODELS:
            # If the model declines a request, the API answers it with a fallback model in the same call.
            response = client.beta.messages.create(betas=["server-side-fallback-2026-07-01"], fallbacks="default", **request)
        else:
            response = client.messages.create(**request)
    except anthropic.AuthenticationError:
        raise RuntimeError("Claude did not accept the API key in .env") from None
    except anthropic.PermissionDeniedError:
        raise RuntimeError("the Claude API key may not use this model") from None
    except anthropic.NotFoundError:
        raise RuntimeError(f"Claude does not know the model {model!r}") from None
    except anthropic.RateLimitError:
        raise RuntimeError("Claude is rate limited right now") from None
    except anthropic.APIStatusError as exc:
        raise RuntimeError(f"Claude answered {exc.status_code}: {str(exc.message)[:160]}") from None
    except anthropic.APIConnectionError:
        raise RuntimeError(f"Claude could not be reached within {TIMEOUT_S:.0f} s") from None
    if response.stop_reason == "refusal":
        raise RuntimeError("Claude declined the request")
    if response.stop_reason == "max_tokens":
        raise RuntimeError("Claude's answer was cut off")
    return " ".join(block.text.strip() for block in response.content if block.type == "text").strip()


def phrase_tip(facts: dict | None, ask=_ask_claude) -> dict:
    """The sentence to speak for the tip: {"text", "source", "problem"}.

    `source` is "Claude" or "fixed sentence"; `problem` says why Claude's wording was not
    used (None when it was, or when no key is configured and Claude was never asked).
    """
    if facts is None:
        return {"text": "", "source": SOURCE_FIXED, "problem": None}
    fixed = facts["tip"]["fixed_sentence"]
    if not available():
        return {"text": fixed, "source": SOURCE_FIXED, "problem": None}
    try:
        text = ask(facts)
    except RuntimeError as exc:
        return {"text": fixed, "source": SOURCE_FIXED, "problem": str(exc)}
    except Exception as exc:        # a broken install must not silence the coach
        return {"text": fixed, "source": SOURCE_FIXED, "problem": f"{type(exc).__name__}: {exc}"}
    reason = check_wording(text, facts)
    if reason:
        return {"text": fixed, "source": SOURCE_FIXED, "problem": f"Claude's wording was not used: {reason}"}
    return {"text": text.strip(), "source": f"{SOURCE_CLAUDE} ({_model()})", "problem": None}
