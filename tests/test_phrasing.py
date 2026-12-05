"""Claude may only word the tip the rules chose, and every number it says must be measured."""
from __future__ import annotations

import pytest

from app.coaching import phrasing

RESULT = {
    "status": "ok",
    "headline": {"key": "reach", "value": 61.5, "unit": "cm", "sub": "hand above your standing reach", "measured": True},
    "jump": {"type": "approach_two", "label": "Approach jump · two-foot takeoff"},
    "metrics": [{"key": "ground_contact", "label": "Ground contact time", "value": 525, "unit": "ms"},
                {"key": "rsi", "label": "RSI", "value": 1.19, "unit": "m/s"},
                {"key": "time_to_takeoff", "label": "Time to takeoff", "value": None, "unit": "s"}],
    "tip": {"id": "quick_plant", "category": "technique", "title": "Get off the ground faster",
            "text": "You sit on the ground too long. Make the last two steps quick, plant, and bounce straight up.",
            "why": "Your feet were on the ground for 525 ms before takeoff. Quick approach jumps are under 400 ms."},
}
EARLIER = [   # newest first, as in the jump list
    {"id": "b", "status": "ok", "jump_type": "approach_two", "headline": {"key": "reach", "value": 58.0}},
    {"id": "a", "status": "ok", "jump_type": "approach_two", "headline": {"key": "reach", "value": 63.0}},
    {"id": "x", "status": "ok", "jump_type": "approach_two", "headline": {"key": "flight", "value": 40.0}},   # an estimate: not comparable
    {"id": "y", "status": "ok", "jump_type": "standing", "headline": {"key": "reach", "value": 45.0}},        # another jump type
]


@pytest.fixture
def with_key(monkeypatch):
    monkeypatch.setattr(phrasing, "load_env", lambda *a, **k: None)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")


def test_facts_hold_the_measurements_and_only_comparable_earlier_jumps():
    facts = phrasing.tip_facts(RESULT, EARLIER)
    assert facts["tip"]["fixed_sentence"] == RESULT["tip"]["text"]
    assert facts["numbers"] == {"Ground contact time": {"value": 525, "unit": "ms"}, "RSI": {"value": 1.19, "unit": "m/s"}}
    assert facts["earlier_jumps_of_the_same_kind"] == {"count": 2, "previous_cm": 58.0, "best_cm": 63.0,
                                                       "this_jump_minus_previous_cm": 3.5, "this_jump_minus_best_cm": -1.5}
    # Nothing that identifies the athlete is sent.
    text = str(facts).lower()
    assert "name" not in text and "athlete" not in text and "body" not in text
    assert phrasing.tip_facts({"status": "no_jump"}) is None


@pytest.mark.parametrize("text,ok", [
    ("You were on the ground for 525 milliseconds. Make the last two steps quick and bounce straight up.", True),
    ("That is 4 centimetres more than last time, but 525 milliseconds on the ground is long: plant and go.", True),   # 3.5 rounded
    ("Plant quickly and bounce straight up.", True),
    ("You were on the ground for 480 milliseconds. Plant faster.", False),            # a number that was not measured
    ("Plant faster. Bounce up. Use your arms more.", False),                           # three sentences
    ("- plant faster\n- bounce up", False),                                            # a list, not speech
    ("", False),
])
def test_wording_is_checked_before_it_is_spoken(text, ok):
    facts = phrasing.tip_facts(RESULT, EARLIER)
    assert (phrasing.check_wording(text, facts) is None) == ok


def test_claude_words_the_tip_and_the_fixed_sentence_is_the_fallback(with_key):
    facts = phrasing.tip_facts(RESULT, EARLIER)
    good = phrasing.phrase_tip(facts, ask=lambda f: "You sat on the ground for 525 milliseconds. Plant quickly and bounce up.")
    assert good["source"].startswith("Claude") and good["problem"] is None and "525" in good["text"]

    invented = phrasing.phrase_tip(facts, ask=lambda f: "Your knee angle of 71 degrees is too deep. Squat less.")
    assert invented["text"] == RESULT["tip"]["text"] and invented["source"] == phrasing.SOURCE_FIXED
    assert "71" in invented["problem"]

    def unreachable(_facts):
        raise RuntimeError("Claude could not be reached within 12 s")

    offline = phrasing.phrase_tip(facts, ask=unreachable)
    assert offline["text"] == RESULT["tip"]["text"] and "could not be reached" in offline["problem"]


def test_without_a_key_claude_is_never_asked(monkeypatch):
    monkeypatch.setattr(phrasing, "load_env", lambda *a, **k: None)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    def must_not_run(_facts):
        raise AssertionError("asked Claude without a key")

    out = phrasing.phrase_tip(phrasing.tip_facts(RESULT), ask=must_not_run)
    assert out == {"text": RESULT["tip"]["text"], "source": phrasing.SOURCE_FIXED, "problem": None}


def test_the_request_names_the_model_and_asks_for_little_effort(with_key, monkeypatch):
    """The request that would go to Claude, captured without sending it."""
    import anthropic

    seen = {}

    class FakeMessages:
        def create(self, **kwargs):
            seen.update(kwargs)

            class Block:
                type, text = "text", "Plant quickly and bounce straight up."

            class Response:
                stop_reason, content = "end_turn", [Block()]

            return Response()

    class FakeClient:
        def __init__(self, **kwargs):
            seen["client"] = kwargs
            self.beta = type("Beta", (), {"messages": FakeMessages()})()
            self.messages = FakeMessages()

    monkeypatch.setattr(anthropic, "Anthropic", FakeClient)
    monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)
    out = phrasing.phrase_tip(phrasing.tip_facts(RESULT, EARLIER))
    assert out["source"] == "Claude (claude-opus-5-5)"
    assert seen["model"] == "claude-opus-5-5" and seen["output_config"] == {"effort": "low"}
    assert seen["fallbacks"] == "default" and seen["betas"] == ["server-side-fallback-2026-07-01"]
    assert "thinking" not in seen and "temperature" not in seen          # not accepted by this model
    assert seen["client"]["timeout"] == phrasing.TIMEOUT_S
    assert "fixed_sentence" in seen["messages"][0]["content"] and "exactly the tip" in seen["system"]


def test_the_speaker_takes_a_sentence_that_is_still_being_prepared(monkeypatch, tmp_path):
    from app.coaching import voice

    spoken, done = [], []
    monkeypatch.setattr(voice, "synthesize", lambda text: (spoken.append(text) or tmp_path / "x.wav", voice.SOURCE_WINDOWS, None))
    speaker = voice.Speaker(on_done=done.append)
    monkeypatch.setattr(speaker, "_play", lambda path: None)
    wording = {"source": "fixed sentence", "problem": None}

    def later():
        wording.update(source="Claude (test)")
        return "Plant quickly."

    speaker.say(["62 centimetres above your standing reach.", later], tag="jump-1", wording=wording)
    for _ in range(100):
        if done:
            break
        __import__("time").sleep(0.02)
    assert spoken == ["62 centimetres above your standing reach.", "Plant quickly."]
    assert done[0]["text"].endswith("Plant quickly.") and done[0]["wording"] == "Claude (test)" and done[0]["tag"] == "jump-1"
