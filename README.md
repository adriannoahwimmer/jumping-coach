<p align="center">
  <img src="docs/img/hero.jpg" alt="Jumping Coach: an approach jump at its peak, 47.2 cm fingertips above standing reach" width="100%">
</p>

<h1 align="center">
  <img src="docs/img/logo.svg" width="72" alt=""><br>
  Jumping Coach
</h1>

<p align="center">
  <b>Jump. Hear how high. Hear what to fix.</b><br>
  A depth camera and pressure insoles watch your jump. The laptop measures it, picks <b>one</b> thing to change,<br>
  and a coach's voice tells you straight away, together with what to train in your next gym session.
</p>

<p align="center">
  <a href="#demo-video">Demo video</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#a-tour-through-the-dashboard">Dashboard tour</a> ·
  <a href="#hardware">Hardware</a> ·
  <a href="#real-vs-faked">Real vs. faked</a> ·
  <a href="#team-air-condition">Team</a>
</p>

<p align="center">
  <img alt="Built at KA:IGNITE 2026" src="https://img.shields.io/badge/built%20at-KA%3AIGNITE%202026-FFB547">
  <img alt="Track 03: Personal Companion" src="https://img.shields.io/badge/track-03%20Personal%20Companion-10233A">
  <img alt="Hardware: OAK-D Lite and pressure insoles" src="https://img.shields.io/badge/hardware-OAK--D%20Lite%20%C2%B7%20insoles-10233A">
  <img alt="Voice: ElevenLabs" src="https://img.shields.io/badge/voice-ElevenLabs-10233A">
  <img alt="Python" src="https://img.shields.io/badge/Python-3.12-10233A?logo=python&logoColor=white">
</p>

## Demo video

<p align="center">
  <a href="https://youtu.be/XUKWs39S9Gw"><img src="docs/img/demo.jpg" alt="Watch the demo video on YouTube" width="80%"></a>
</p>

## The idea

Every athlete who jumps wants to jump higher. Few know **what** is holding them back: the arms, the hips, the dip, or
simply too little strength. A coach sees it in one look. Jumping Coach tries to be that look:

1. **Calibrate.** Stand tall, reach up and hold. The voice guides you through it, and your own body becomes the ruler.
2. **Jump.** Standing or with an approach. The laptop notices the jump by itself.
3. **Listen.** A few seconds later the speaker says your height, what the insoles felt (when worn) and one tip, for example *"Get off the ground faster:
   make the last two steps quick, plant and bounce straight up."*

<p align="center">
  <img src="docs/img/jumps.gif" height="340" alt="Six jumps in a loop, slowed down: approach jumps with a two-foot and a one-foot takeoff, and a standing jump">
  &nbsp;
  <img src="docs/img/key_peak.jpg" height="340" alt="Jump #048 at its peak, with skeleton, standing reach and jump reach drawn in">
</p>
<p align="center"><sub><b>43 analysed jumps and 20 calibrations from at least eight people</b> over the weekend: 30 approach jumps with a two-foot takeoff,<br>5 with a one-foot takeoff and 8 standing jumps. Left: six of them, slowed down. Right: jump #048 at its peak, with the measurements drawn in.</sub></p>

## How it works

```mermaid
flowchart LR
  subgraph HW["Hardware"]
    CAM["OAK-D Lite<br/>colour 30 fps · depth 10 fps<br/>global shutter up to 99 fps"]
    SOLE["Pressure insoles<br/>16 zones per foot · Bluetooth"]
  end
  subgraph LAP["Laptop (Python)"]
    DET["Jump detected<br/>from the live skeleton"]
    POSE["Skeleton, fingertips, top of the head<br/>MediaPipe"]
    MET["Metrics<br/>height, contacts, angles, arm swing"]
    RULE["rules.yaml<br/>picks one tip + one gym focus"]
    WORD["Claude words the tip<br/>numbers checked"]
  end
  CAM --> DET --> POSE --> MET
  SOLE --> MET
  MET --> RULE --> WORD --> VOICE["ElevenLabs voice<br/>USB speaker"]
  MET --> DASH["Dashboard<br/>in the browser"]
  RULE --> DASH
```

- **Height** comes two ways. The big number is calculated from the **time in the air** seen by the camera; it needs no
  picture scale and was the steadiest value on our jumps. Next to it, the height is **measured in the picture**:
  fingertips at the top of the jump minus your standing reach, and the hip rise. The depth camera turns pixels into
  centimetres at every moment, so you can run towards it.
- **The rules choose, the AI only words.** The tip comes from fixed, readable thresholds in
  [`rules.yaml`](app/coaching/rules.yaml). Claude puts it into one or two spoken sentences; every number it says is
  checked against the measurement, otherwise the fixed sentence is spoken. Offline, stored audio or the Windows voice speaks.

## What it measures

| | |
|---|---|
| **Jump height** | from the time in the air (the big number), next to it the fingertips above your standing reach and the hip rise, measured in the picture |
| **Jump type** | standing, or an approach with a one- or two-foot takeoff |
| **Timing** | ground contact, flight time, RSI |
| **Technique** | countermovement depth; hip, knee and ankle angles; arm swing and its timing |
| **Feet** (insoles) | touchdown and takeoff, left/right and forefoot/heel load split |
| **Profile** | hip- and strength-driven ↔ ankle- and elastic |

## A tour through the dashboard

Real screenshots of jump #048. They were taken just before the big number switched to the flight-time height, so the
fingertip height is still the large one here; the flight-time value (31.6 cm) is listed below it.
**Every number explains itself on hover:** how it was computed and from which frames.

![Dashboard overview](docs/img/01_overview.jpg)

<table>
  <tr>
    <td width="50%"><img src="docs/img/02_height_and_tip.jpg" alt="Jump height and the tip"><br><sub><b>Height and one tip.</b> 47.2 cm at the fingertips with the other ways to measure it, one technique cue, one gym focus, and the reason for each.</sub></td>
    <td width="50%"><img src="docs/img/03_metrics.jpg" alt="Metric tiles"><br><sub><b>Every number.</b> Ground contact, RSI, approach speed, flight time, arm swing, knee angle, dip depth, hip share of the push.</sub></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/img/04_phases.jpg" alt="Phases of the jump"><br><sub><b>Phases.</b> Approach, plant and dip, push, flight, landing, with the ground contact of each foot. Click to move the video there.</sub></td>
    <td width="50%"><img src="docs/img/07_curves.jpg" alt="Curves"><br><sub><b>Curves.</b> Leg joint angles, arm swing and hip height over time; the shaded band is the flight.</sub></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/img/05_insoles.jpg" alt="Pressure insoles"><br><sub><b>Pressure insoles.</b> 16 zones per foot at the moment the video shows, the push and the load curve (jump #009, left insole only).</sub></td>
    <td width="50%" align="center"><img src="docs/img/00_live_steps.jpg" width="200" alt="Live picture and steps"><br><sub><b>Live and steps.</b> Athlete, calibration, jump; the live picture with the skeleton.</sub></td>
  </tr>
</table>

![Key moments with the measurements drawn in](docs/img/06_key_moments.jpg)
<p align="center"><sub><b>Key moments:</b> approach, plant, lowest point (knee 81°), takeoff, peak (+47 cm), landing.</sub></p>

## Hardware

| Part | Role |
|---|---|
| Luxonis OAK-D Lite on a tripod | colour 30 fps, depth 10 fps, global shutter up to 99 fps (borrowed at the event) |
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

## KA:IGNITE 2026

[KA:IGNITE](https://ka-ignite.de/) is a hardware hackathon at **KIT nova**, the new innovation hub of the Karlsruhe
Institute of Technology, from 4 to 6 December 2026. It is organised by **[KAIRA](https://www.kaira.ing/)** (Karlsruhe
Intelligent Robotics Association, a student robotics group at KIT), **HACK//OPS** (Karlsruhe's maker community) and
**KIT nova**. Teams have one weekend to build a physical device: sensors, circuits, enclosures, with 3D printers and
laser cutters on site. We built Jumping Coach for **Track 03, "Personal Companion"**: a device that senses and responds.

## Team Air Condition

In the air, and in condition: that is what the name means, and the logo shows it, a jump's flight above two air vents.

Four people, one weekend. Every one of us brought ideas to the table; this is where each of us put most of the hours.

<table>
  <tr>
    <td align="center" width="25%">
      <a href="https://github.com/ualinurpeiis-bit"><img src="https://github.com/ualinurpeiis-bit.png?size=160" width="96" alt=""><br><b>Uali</b></a><br>
      <sub>Hardware and sensors</sub>
    </td>
    <td align="center" width="25%">
      <a href="https://github.com/Mrhrsk"><img src="https://github.com/Mrhrsk.png?size=160" width="96" alt=""><br><b>Miras</b></a><br>
      <sub>Software: co-developed the app, including the jump detection that copes with swinging feet. One of our most-recorded test jumpers</sub>
    </td>
    <td align="center" width="25%">
      <a href="https://github.com/Aidurochka"><img src="https://github.com/Aidurochka.png?size=160" width="96" alt=""><br><b>Aidu</b></a><br>
      <sub>Hardware and ideas. The athlete in the hero picture</sub>
    </td>
    <td align="center" width="25%">
      <a href="https://github.com/adriannoahwimmer"><img src="https://github.com/adriannoahwimmer.png?size=160" width="96" alt=""><br><b>Adrian</b></a><br>
      <sub>Product and software: measurement, coaching rules, voice and dashboard, built with Claude Code</sub>
    </td>
  </tr>
</table>

Thanks to **Alex** ([AlexYcode](https://github.com/AlexYcode)) for lending us his SMOLEs pressure insoles, and to everyone
who jumped in front of our camera.

## Credits

MediaPipe Pose, Hand and Image Segmenter (Google) · DepthAI (Luxonis) · OpenCV · NumPy and SciPy · FastAPI and Uvicorn · uPlot · Bleak · FFmpeg · ElevenLabs API · Claude API · SMOLEs firmware (Alex). Licences are listed in [docs/DETAILS.md](docs/DETAILS.md#credits).

All application code was written during the event, with Claude Code.
