# 🏀 Jumping Coach

**Jump. Hear how high. Hear what to fix.**

A depth camera and pressure insoles watch your jump. The laptop measures it, picks **one** thing to change, and a coach's voice tells you straight away, together with what to train in your next gym session.

Built in one weekend at **KA:IGNITE 2026** (KIT nova, Karlsruhe), Track 03 *Personal Companion*.

---

## How it works

```
 OAK-D Lite camera ──┐                                            ┌─▶ 🔊 voice (ElevenLabs)
 (colour + depth)    ├─▶ jump detected ─▶ skeleton ─▶ metrics ─▶ rules ─▶ one tip ─┤
 Pressure insoles ───┘     by itself      MediaPipe    height,     rules.yaml       └─▶ 📊 dashboard
 (16 zones / foot, BLE)                               angles, RSI
```

1. **Calibrate:** the voice guides you through a standing reach. Your own body is the ruler.
2. **Jump:** standing or with an approach. The app notices the jump and saves the clip.
3. **Measure:** the skeleton, fingertips and top of the head are found in every frame. Depth turns pixels into centimetres, even while you run towards the camera.
4. **Coach:** fixed rules pick one technique tip and one gym focus. Claude only *words* it, and the numbers it says are checked against the measurement. ElevenLabs speaks it.

## What it measures

| | |
|---|---|
| **Jump height** | from the time in the air (the big number), next to it the fingertips above your standing reach and the hip rise, measured in the picture |
| **Jump type** | standing, or an approach with a one- or two-foot takeoff |
| **Timing** | ground contact, flight time, RSI |
| **Technique** | countermovement depth; hip, knee and ankle angles; arm swing and its timing |
| **Feet** (insoles) | touchdown and takeoff, left/right and forefoot/heel load split |
| **Profile** | hip- and strength-driven ↔ ankle- and elastic |

**Every number in the dashboard explains itself on hover:** how it was computed and from which frames.

## Hardware

| Part | Role |
|---|---|
| Luxonis OAK-D Lite | colour 30 fps, depth 10 fps, global shutter up to 99 fps (borrowed at the event) |
| SMOLEs pressure insoles | 16 zones per foot over Bluetooth. **Brought hardware**, built before the event by Alex ([firmware](https://github.com/AlexYcode/smoles_firmware), used with his permission) |
| Surface Book 2 + USB speaker | runs everything, speaks the coaching |

## Run it

```
uv sync
uv run python -m app.main      # dashboard on http://127.0.0.1:8000  (or double-click start.bat)
uv run pytest                  # no hardware needed: replays recorded jumps
```

Optional keys in `.env`: `ELEVENLABS_API_KEY` (voice; otherwise the Windows voice speaks), `ANTHROPIC_API_KEY` (wording of the tip; otherwise fixed sentences are spoken). Other inputs: `--source webcam` or `--source <video file>`.

## Real vs. faked

- ✅ **Real:** camera capture, automatic jump detection, skeleton, all video metrics, the rule-chosen tip, voice and dashboard. Tested on about 80 recorded jumps and calibrations from six athletes (`data/jumps/`).
- 📏 **Checked against a tape measure:** standing reach, to about ±5 cm.
- ⚠️ **Not validated yet:** jump heights have not been compared with a jump mat or Vertec. Depth and insoles run on the hardware but have only a few recordings.
- 🧭 **By design:** the tips are our own thresholds, not science. The AI never chooses the tip.
- ❌ **Not built:** the planned belt IMU and force curve. Nothing is faked in their place.

Full details, limitations and measurement notes: **[docs/DETAILS.md](docs/DETAILS.md)**

## Credits

MediaPipe Pose, Hand and Image Segmenter (Google) · DepthAI (Luxonis) · OpenCV · NumPy and SciPy · FastAPI and Uvicorn · uPlot · Bleak · FFmpeg · ElevenLabs API · Claude API · SMOLEs firmware (Alex). Licences are listed in [docs/DETAILS.md](docs/DETAILS.md#credits).

All application code was written during the event, with Claude Code.
