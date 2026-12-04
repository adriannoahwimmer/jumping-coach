# Jumping Coach

A belt-worn sensor and a camera that analyse a countermovement jump and tell the athlete, out loud, how to jump higher.

Built at the KA:IGNITE hardware hackathon (KIT nova, Karlsruhe, 04.–06.12.2026), Track 03 "Personal Companion".

## Status

**Planning.** No firmware or application code exists yet. The build plan is in [docs/PLAN.md](docs/PLAN.md). This README is updated with every milestone.

## What it will do

1. A hip-mounted IMU (Arduino Nano ESP32 + BNO055) streams motion data to a laptop over Wi-Fi.
2. The laptop detects the jump and computes jump height, a force–time curve, rate of force development, time to takeoff, RSImod and countermovement depth.
3. A side-view video is turned into a skeleton (MediaPipe Pose) to measure joint angles and arm swing.
4. Fixed, readable rules pick exactly one tip: a technique cue or a training recommendation.
5. The tip is phrased in at most two sentences and spoken through a speaker (ElevenLabs).

## Hardware

- Arduino Nano ESP32
- Boardoza BNO055 9-axis IMU breakout (I2C)
- Powerbank with an inline on/off switch, belt mount
- Camera on a tripod, side view (Luxonis OAK-D Lite over USB; phone clips as an alternative)
- Laptop (Surface Book 2), Hama USB speaker

## Repository layout

| Folder | Content |
|---|---|
| `firmware/` | Arduino sketch for the belt unit |
| `app/ingest/` | UDP receiver, raw logging, replay |
| `app/analysis/` | Phase detection, IMU metrics, video pose and joint angles |
| `app/coaching/` | `rules.yaml`, phrasing, text-to-speech |
| `app/dashboard/` | Live web dashboard |
| `data/` | Recorded jumps for replay without hardware |
| `docs/` | Plan and demo notes |

## Real vs. faked

Nothing is implemented yet, so nothing is real and nothing is faked. From the first milestone on, this section lists precisely which parts run live on real sensor data and which parts, if any, are simulated or pre-recorded.

## Known limitations

- Recommendations are rule-based heuristics, not scientifically validated.
- The BNO055 measures at most ±4 g in its fusion modes, so landing peaks clip. Only takeoff-side metrics are used.
- Jump height from flight time is overestimated when landing with bent knees. Land with straight legs.
- The force curve is estimated from a sensor at the sacrum, not measured with a force plate.
- The hip sensor cannot see the arms; arm analysis comes from video only.
- Phrasing and speech need internet; there is an offline fallback with template sentences and pre-generated audio.

## Credits

Libraries, models and APIs are listed here as soon as they are actually used in the code. Planned: Arduino ESP32 core, Adafruit BNO055 library, NumPy, SciPy, FastAPI, uPlot, MediaPipe Pose, OpenCV, ffmpeg, ElevenLabs API, Claude API.

Built with the help of Claude Code.
