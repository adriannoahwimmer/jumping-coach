"""Speaking the result through the laptop's speaker.

What is said is decided elsewhere: the measured height and the sentence of the tip that
the rules picked. This module only turns sentences into sound:

  1. ElevenLabs text-to-speech, when an API key is in `.env` and the internet is there.
  2. Every sentence ElevenLabs has spoken is kept in data/voice_cache/. The same sentence
     is played from there next time, also without internet.
  3. Otherwise the voice built into Windows (offline fallback, clearly labelled as such).

Sentences are synthesized one by one, because the tip sentences are always the same and
only the height changes: after a tip was spoken once it works offline.
"""
from __future__ import annotations

import hashlib
import json
import os
import queue
import shutil
import subprocess
import threading
import urllib.error
import urllib.request
from pathlib import Path

from app.config import DATA_DIR, ROOT

VOICE_CACHE = DATA_DIR / "voice_cache"
API_URL = "https://api.elevenlabs.io/v1/text-to-speech/{voice}?output_format=mp3_44100_128"
DEFAULT_VOICE = "JBFqnCBsd6RMkjVDRZzb"      # the voice used in the ElevenLabs API examples
DEFAULT_MODEL = "eleven_flash_v2_5"         # low-latency model
SOURCE_ELEVENLABS, SOURCE_STORED = "ElevenLabs", "ElevenLabs (stored recording)"
SOURCE_WINDOWS, SOURCE_NONE = "Windows voice (offline fallback)", "no voice available"


def load_env(path: Path = ROOT / ".env") -> None:
    """Read KEY=VALUE lines from .env into the environment (existing variables win)."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip().strip('"').strip("'")
        if value and key.strip() not in os.environ:
            os.environ[key.strip()] = value


def _cm(value) -> str:
    return f"{float(value):.0f} centimetres"


def spoken_parts(result: dict) -> list[str]:
    """The sentences to say for a result: first the measurement, then the tip."""
    status = result.get("status")
    headline = result.get("headline") or {}
    value = headline.get("value")
    if status == "ok" and value is not None:
        kind = headline.get("key")
        touch = (result.get("reach") or {}).get("touch_cm")
        first = (f"{_cm(value)} above your standing reach." + (f" You touched {_cm(touch)}." if touch else "")
                 if kind == "reach" else
                 f"Your hips rose {_cm(value)} above standing." if kind == "hips" else
                 f"About {_cm(value)}, estimated from your time in the air.")
        # One sentence from the pressure insoles, when they were worn.
        insoles = ((result.get("insoles") or {}).get("remark") or {}).get("say")
        if insoles:
            first += " " + insoles
        tip = (result.get("tip") or {}).get("text")
        return [first] + ([tip] if tip else [])
    if status == "reach":
        if value is None:
            return ["I need your body height before I can measure the standing reach."]
        low = (result.get("calibration") or {}).get("headroom_cm")
        return [f"Standing reach, {_cm(value)}. Calibration saved."] + (
            ["Careful: there is little room above your hand in the picture. Move the camera back."]
            if low is not None and low < 90 else ["Now jump and reach up with one hand."])
    if status == "no_person":
        return ["I could not see you. Keep your whole body in the picture."]
    if "standing reach" in (result.get("message") or ""):
        return ["I could not see a standing reach. Stand still with one hand stretched up."]
    return ["I could not find a jump in that clip. Try again."]


# What the coach says to lead through the two steps. Fixed sentences: after they were spoken
# once they are played from the stored recordings, also without internet.
GUIDE = {
    "reach_tall": "Calibration. Stand where you will jump, feet flat on the floor, arms down. Stand tall and keep still.",
    "reach_up": "Now stretch one hand up as high as you can, and hold it there.",
    "reach_done": "Got it.",
    "jump_ready": "Get ready for your jump. Reach up with one hand at the top.",
    "jump_go": "Three. Two. One. Jump!",
}


def _key(*parts: str) -> str:
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:20]


def _elevenlabs(text: str, api_key: str, voice: str, model: str, timeout: float = 10.0) -> bytes:
    """One sentence as MP3 bytes. Raises RuntimeError with a readable reason on failure."""
    request = urllib.request.Request(
        API_URL.format(voice=voice), method="POST",
        data=json.dumps({"text": text, "model_id": model}).encode("utf-8"),
        headers={"xi-api-key": api_key, "Content-Type": "application/json", "Accept": "audio/mpeg"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            audio = response.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:300]
        try:
            parsed = json.loads(detail).get("detail")
            detail = parsed.get("message", detail) if isinstance(parsed, dict) else str(parsed or detail)
        except (ValueError, AttributeError):
            pass
        raise RuntimeError(f"ElevenLabs answered {exc.code}: {detail}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise RuntimeError(f"ElevenLabs could not be reached ({getattr(exc, 'reason', exc)})") from None
    if len(audio) < 500:
        raise RuntimeError("ElevenLabs returned no audio")
    return audio


def _windows_voice(text: str, out: Path) -> bool:
    """The speech synthesizer built into Windows, written to a wav file. False if unavailable."""
    script = ("Add-Type -AssemblyName System.Speech; "
              "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
              "try { $s.SelectVoiceByHints('NotSet', 'NotSet', 0, [System.Globalization.CultureInfo]'en-US') } catch {}; "
              "$s.SetOutputToWaveFile($env:JC_TTS_OUT); $s.Speak($env:JC_TTS_TEXT); $s.Dispose()")
    try:
        done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                              env={**os.environ, "JC_TTS_OUT": str(out), "JC_TTS_TEXT": text},
                              capture_output=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0 and out.exists() and out.stat().st_size > 1000


def synthesize(text: str, cache: Path = VOICE_CACHE) -> tuple[Path | None, str, str | None]:
    """Audio file for one sentence: (path or None, where it came from, problem or None)."""
    load_env()
    cache.mkdir(parents=True, exist_ok=True)
    api_key = os.environ.get("ELEVENLABS_API_KEY", "").strip()
    voice = os.environ.get("ELEVENLABS_VOICE_ID", "").strip() or DEFAULT_VOICE
    model = os.environ.get("ELEVENLABS_MODEL_ID", "").strip() or DEFAULT_MODEL
    stored = cache / f"el_{_key(voice, model, text)}.mp3"
    if stored.exists():
        return stored, SOURCE_STORED, None
    problem = None if api_key else "no ElevenLabs API key in .env"
    if api_key:
        try:
            audio = _elevenlabs(text, api_key, voice, model)
            tmp = stored.with_suffix(".part")
            tmp.write_bytes(audio)
            tmp.replace(stored)
            return stored, SOURCE_ELEVENLABS, None
        except RuntimeError as exc:
            problem = str(exc)
    wav = cache / f"win_{_key(text)}.wav"
    if wav.exists() or _windows_voice(text, wav):
        return wav, SOURCE_WINDOWS, problem
    return None, SOURCE_NONE, problem


class Speaker:
    """Says sentences one after the other in the background. A new request replaces
    whatever is still waiting, so the voice never lags behind the jumps."""

    def __init__(self, on_done=None):
        load_env()
        self.enabled = True
        self.last: dict = {}
        self._on_done = on_done
        self._queue: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._player = shutil.which("ffplay")
        self._current: subprocess.Popen | None = None

    @property
    def can_play(self) -> bool:
        return bool(self._player)

    def describe(self) -> dict:
        return {"enabled": self.enabled, "has_key": bool(os.environ.get("ELEVENLABS_API_KEY", "").strip()),
                "player": bool(self._player), **self.last}

    def say(self, parts: list, tag: str = "", wording: dict | None = None) -> None:
        """Say the parts one after the other. A part is a sentence, or a function that returns
        one (it is called when its turn comes, so it can be prepared while the part before it
        is spoken). `wording` says who wrote the words; it is read after the last part."""
        if not parts:
            return
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._run, name="voice", daemon=True)
            self._thread.start()
        while not self._queue.empty():            # drop what has not been said yet
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
        self._queue.put((parts, tag, wording))

    def _run(self) -> None:
        while True:
            parts, tag, wording = self._queue.get()
            sources, problems, said = [], [], []
            for part in parts:
                if not self._queue.empty():       # something newer is waiting
                    break
                try:
                    text = part() if callable(part) else part
                except Exception:
                    text = ""
                if not text:
                    continue
                said.append(text)
                path, source, problem = synthesize(text)
                sources.append(source)
                if problem:
                    problems.append(problem)
                if path is not None:
                    self._play(path)
            order = [SOURCE_NONE, SOURCE_WINDOWS, SOURCE_STORED, SOURCE_ELEVENLABS]
            self.last = {"text": " ".join(said), "tag": tag,
                         "source": min(sources, key=order.index) if sources else SOURCE_NONE,
                         "problem": problems[0] if problems else (None if self._player else "ffplay was not found"),
                         "wording": (wording or {}).get("source"), "wording_problem": (wording or {}).get("problem")}
            if self._on_done:
                try:
                    self._on_done(dict(self.last))
                except Exception:
                    pass

    def prepare(self, texts: list[str]) -> None:
        """Make sure the audio of these sentences exists, so that saying them starts at once."""
        for text in texts:
            synthesize(text)

    def say_now(self, text: str) -> bool:
        """Say one sentence and return when it has been spoken. False when there is no sound."""
        path, source, problem = synthesize(text)
        self.last = {**self.last, "source": source, "problem": problem}
        if path is None or not self._player:
            return False
        self._play(path)
        return True

    def _play(self, path: Path) -> None:
        if not self._player:
            return
        try:
            quiet = ["-volume", "0"] if os.environ.get("JC_VOICE_MUTE") else []      # for tests
            self._current = subprocess.Popen([self._player, "-nodisp", "-autoexit", "-loglevel", "quiet", *quiet, str(path)],
                                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self._current.wait(timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            if self._current is not None:
                self._current.kill()
        finally:
            self._current = None
