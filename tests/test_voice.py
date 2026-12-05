"""The voice says what the rules decided, and works without internet."""
from pathlib import Path

from app.coaching import voice

RESULT = {"status": "ok", "headline": {"key": "flight", "value": 31.4, "unit": "cm"},
          "tip": {"id": "arm_swing", "text": "Swing your arms back as you dip, then drive them up hard."}}


def test_spoken_sentences_follow_the_result():
    # A height that is only estimated from the flight time is announced as an estimate.
    assert voice.spoken_parts(RESULT) == ["About 31 centimetres, estimated from your time in the air.", RESULT["tip"]["text"]]
    reach = {**RESULT, "headline": {"key": "reach", "value": 58.6}}
    assert voice.spoken_parts(reach)[0] == "59 centimetres above your standing reach."
    hips = {**RESULT, "headline": {"key": "hips", "value": 44.2}}
    assert voice.spoken_parts(hips)[0] == "Your hips rose 44 centimetres above standing."
    calibration = voice.spoken_parts({"status": "reach", "headline": {"value": 258.2}, "calibration": {"headroom_cm": 140}})
    assert "Standing reach, 258 centimetres" in calibration[0] and "jump" in calibration[1]
    tight = voice.spoken_parts({"status": "reach", "headline": {"value": 258.2}, "calibration": {"headroom_cm": 40}})
    assert "Move the camera back" in tight[1]
    assert "could not find a jump" in voice.spoken_parts({"status": "no_jump"})[0]
    assert "standing reach" in voice.spoken_parts({"status": "no_jump", "message": "No standing reach was found in this clip."})[0]
    assert len(voice.spoken_parts(RESULT)) <= 2          # short enough to listen to between two jumps


def test_elevenlabs_is_used_once_then_the_stored_recording(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setenv("ELEVENLABS_API_KEY", "test-key")
    monkeypatch.setattr(voice, "load_env", lambda *a, **k: None)
    monkeypatch.setattr(voice, "_elevenlabs", lambda text, key, v, m: calls.append(text) or b"x" * 2000)
    path, source, problem = voice.synthesize("31 centimetres.", cache=tmp_path)
    assert source == voice.SOURCE_ELEVENLABS and problem is None and path.read_bytes() == b"x" * 2000
    again, source, _ = voice.synthesize("31 centimetres.", cache=tmp_path)
    assert again == path and source == voice.SOURCE_STORED and calls == ["31 centimetres."]


def test_without_key_or_internet_the_offline_voice_is_used(tmp_path, monkeypatch):
    monkeypatch.setattr(voice, "load_env", lambda *a, **k: None)
    monkeypatch.setattr(voice, "_windows_voice", lambda text, out: Path(out).write_bytes(b"w" * 2000) > 0)
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    path, source, problem = voice.synthesize("Hello.", cache=tmp_path)
    assert source == voice.SOURCE_WINDOWS and "no ElevenLabs API key" in problem and path.exists()

    def offline(*args):
        raise RuntimeError("ElevenLabs could not be reached (test)")

    monkeypatch.setenv("ELEVENLABS_API_KEY", "test-key")
    monkeypatch.setattr(voice, "_elevenlabs", offline)
    path, source, problem = voice.synthesize("Another sentence.", cache=tmp_path)
    assert source == voice.SOURCE_WINDOWS and "could not be reached" in problem
    # Nothing at all available: no crash, just no sound.
    monkeypatch.setattr(voice, "_windows_voice", lambda text, out: False)
    assert voice.synthesize("Third sentence.", cache=tmp_path)[:2] == (None, voice.SOURCE_NONE)
