# 🏀 Jumping Coach

**Jump. Hear how high. Hear what to fix.**

A depth camera and pressure insoles watch your jump. The laptop measures it, picks **one** thing to change, and a coach's voice tells you straight away, together with what to train in your next gym session.

Built in one weekend at **KA:IGNITE 2026** (KIT nova, Karlsruhe), Track 03 *Personal Companion*.

<p align="center">
  <img src="docs/img/jump.gif" height="360" alt="An approach jump, slowed down">
  &nbsp;
  <img src="docs/img/02_height_and_tip.jpg" height="360" alt="Dashboard: jump height and the coaching tip">
</p>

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

## A tour through the dashboard

These are real screenshots. The jump is #048: an approach jump with a two-foot takeoff, recorded on Saturday evening.

![Dashboard overview](docs/img/01_overview.jpg)

**1 · Athlete → calibrate → jump.** The left column guides you through each step. Choose the athlete, measure the standing reach once (the voice guides you through it), then jump. The live picture already shows the skeleton.

<img src="docs/img/00_live_steps.jpg" width="260" alt="Live picture and steps">

**2 · Height and one tip.** Fingertips **47.2 cm** above the standing reach, cross-checked against hip rise, flight time and how far the feet left the floor. Next to it: one technique cue (*"Get off the ground faster"*), one gym focus (*"Train your bounce"*) and the reason for each, with the numbers behind it.

![Height and tip](docs/img/02_height_and_tip.jpg)

**3 · Every number.** Ground contact, RSI, approach speed, flight time, arm swing, knee angle, dip depth, hip share of the push. Hover over any tile and it explains how it was computed from this jump.

![Metrics](docs/img/03_metrics.jpg)

**4 · Phases.** Approach → plant and dip → push → flight → landing, with the ground contacts of each foot. Click to move the video there.

![Phases](docs/img/04_phases.jpg)

**5 · Key moments with the measurements drawn in.** Skeleton, joint angles, standing reach, jump reach, hip and foot heights.

![Key moments](docs/img/06_key_moments.jpg)

**6 · Curves.** Leg joint angles, arm swing and hip height over time; the shaded band is the flight.

![Curves](docs/img/07_curves.jpg)

**7 · Pressure insoles.** Pressure in the 16 zones of each foot at the moment the video shows, the push and the load curve. Flight time from the insoles is cross-checked with the video. (Jump #009; only the left insole was connected.)

![Pressure insoles](docs/img/05_insoles.jpg)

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
