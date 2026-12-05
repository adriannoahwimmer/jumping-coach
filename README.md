# Jumping Coach

A camera and a belt-worn sensor that analyse a countermovement jump and tell the athlete how to jump higher.

Built at the KA:IGNITE hardware hackathon (KIT nova, Karlsruhe, 04.–06.12.2026), Track 03 "Personal Companion".

## Status (Sat 05.12, late evening)

The **video track** runs end to end on the laptop: athlete → calibration (standing reach) → jump → skeleton → metrics → one rule-chosen tip → dashboard and voice. It has been run on about 40 real jumps of several people (their skeleton and result files are stored in `data/jumps/` and replayed by the tests). The pressure insoles and the belt sensor are not connected yet. The plan is in [docs/PLAN.md](docs/PLAN.md).

## What it does today

1. A Luxonis OAK-D Lite films the athlete: colour at 30 pictures per second and a global-shutter camera at 99 pictures per second. A video file (for example from a phone) can be uploaded instead.
2. The laptop watches the live skeleton, notices a jump by itself and saves the clip. "Save last 8 s / 15 s" saves what the camera has just seen; the jump is found in the clip.
3. The skeleton of the clip is extracted (MediaPipe Pose, on the laptop), only around the jump.
4. It recognises the **jump type** (standing, approach with two-foot takeoff, approach with one-foot takeoff) from the ground contacts of each foot.
5. The **jump height** is a distance measured in the picture, with the athlete's own body as the ruler:
   - at the hand: how much higher the hand gets than in the athlete's standing reach (the calibration, done once per athlete),
   - at the hips: how much higher the hips get than when standing upright, when the hand cannot be used (not raised, or out of the picture),
   - only when neither exists, the height is **estimated from the flight time** and shown as an estimate ("≈"). That value and the feet are always listed as cross-checks.
6. Further numbers: ground contact time, RSI, approach speed, horizontal distance, flight time, countermovement depth, hip, knee and ankle angles of both body sides, arm swing, and a "jumper profile" (hip and strength driven ↔ ankle and elastic).
7. Fixed, readable rules ([app/coaching/rules.yaml](app/coaching/rules.yaml)) pick exactly one tip.
8. A dashboard in the browser shows the live picture, the jump height, the tip, the phases of the jump, key moments, curves linked to the video and the history per athlete. **Every number explains itself on hover**: what it is, how it was computed from this jump, and the pictures it was measured in.

9. After every new jump the **speaker says the height and the tip**. The voice is ElevenLabs when an API key is set (stored recordings of sentences it has already spoken when offline, the built-in Windows voice as the last fallback). The tip is still chosen by the rules; with a Claude API key, Claude puts that tip into one or two spoken sentences that fit this jump (every number it says is checked against the measurements, otherwise the fixed sentence is spoken). The dashboard shows which voice spoke and who worded the tip.

Still to come: pressure insoles (ground contact and pressure under the feet), belt sensor (force curve).

## Running it

Requirements: Windows, [uv](https://docs.astral.sh/uv/), ffmpeg on PATH, an OAK-D Lite on a USB 3 port.

On Windows, double-click `start.bat` (starts the app and opens the dashboard), or use the terminal:

```
uv sync
uv run python -m app.main            # dashboard on http://127.0.0.1:8000, stop with Ctrl+C
uv run python -m app.cli check       # camera check: frame rates, test pictures
uv run pytest                        # tests, no hardware needed (simulated and recorded jumps)
```

Other sources instead of the camera: `--source webcam` or `--source <video file>`.

Voice: copy `.env.example` to `.env` and put the ElevenLabs API key into it (`ELEVENLABS_API_KEY=...`); without it the Windows voice speaks. Optional: `ANTHROPIC_API_KEY=...` lets Claude word the tip; without it the fixed sentences are spoken. `.env` is never committed.

Camera set-up: tripod at hip height, 3–4 m away, turned to portrait (use "Rotate 90°" in the dashboard), whole body in the picture including the raised hand at the top of the jump. Film from the side for joint angles and technique tips; from the front only heights and timing are measured.

Jump protocol (the left column of the dashboard leads through it):
- **Athlete**: choose or create the athlete with name, height and weight. Nothing is recorded before that; the body height turns pixels into centimetres.
- **Step 1, calibration**: "Measure standing reach". Stand side-on, flat on both feet (not on the toes), one hand stretched up as high as possible, and hold still for 3 seconds. The result also says how high a jump the picture has room for.
- **Step 2, jump**: from standing or with an approach across the picture (not towards the camera), reaching up with one hand at the top. The hand must stay in the picture.

Recorded jumps are saved automatically in `data/jumps/<date-time>_<number>/` and stay in the jump list after a restart. Videos, pictures and athlete names stay on the laptop; skeleton and result files can be committed.

## Hardware

- Luxonis OAK-D Lite on a tripod, USB 3 (borrowed at the event)
- Laptop: Surface Book 2 (own hardware)
- Pressure insoles "SMOLEs" by Alex (16 pressure sensors and a motion sensor per foot, Bluetooth). **Brought hardware, built before the event**; firmware: [AlexYcode/smoles_firmware](https://github.com/AlexYcode/smoles_firmware), used with his permission. Not connected to the app yet.
- Planned: Arduino Nano ESP32 + Boardoza BNO055 IMU on a belt, powerbank with on/off switch; Hama USB speaker

## Repository layout

| Folder | Content |
|---|---|
| `app/ingest/` | Camera, video-file and webcam sources; rolling clip recorder |
| `app/analysis/` | Skeleton extraction, joint angles, jump events, jump type and ground contacts, heights, video metrics |
| `app/coaching/` | `rules.yaml` and the rule engine; voice output (`voice.py`); wording of the chosen tip by Claude (`phrasing.py`) |
| `app/dashboard/` | Web server and the dashboard page |
| `app/engine.py`, `app/worker.py`, `app/pipeline.py` | Live engine, analysis process, clip-to-result pipeline |
| `app/athletes.py` | Athlete profiles (local file, not committed) |
| `tests/` | Tests on a simulated stick-figure jump and on the recorded jumps |
| `firmware/insoles/` | Copy of the insole firmware by Alex (brought hardware, see `ORIGIN.md` there); `insoles_ratetest.bat` measures their Bluetooth frame rate |
| `firmware/` | Belt unit (not started) |
| `data/` | Recorded jumps for replay; videos stay local |
| `docs/` | Plan |

## Real vs. faked

**Real, running live:**
- Camera capture from the OAK-D Lite, automatic jump detection, clip recording, video upload.
- Skeleton extraction, jump type, all video metrics, the rule-based tip, the dashboard.

**Real, but not validated against a reference:**
- Jump height at the hand (against the standing reach): tested on the simulated figure only (within about 2.5 cm there, also when calibration and jump are at different distances from the camera). **It has not yet been checked on real jumps against a tape measure.**
- Jump height at the hips, angles and arm-swing values: checked against the simulated figure. No comparison against a force plate, jump mat or Vertec has been made.
- Height estimated from flight time: on clean clips the two cameras agree within about 1–2 cm, and it agrees with the hip rise after takeoff within about 0.5 cm on average (±4 cm for single jumps, 13 jumps). With pulled-up legs it is unreliable: for one real jump it came out as 42 cm or 63 cm depending on camera and skeleton model, while the hip rise measured in the picture stayed at 52–54 cm. That is why it is no longer the headline number.
- Jump type and ground contact time: checked by eye on our own clips. Contact times come from the 30-pictures-per-second camera, so they are only good to about ±33 ms.

**Real, with a fallback that is labelled as such:**
- Voice output through ElevenLabs (run with a real key: about 1–2 s per sentence); without a key or internet the built-in Windows voice speaks, and the dashboard says so.
- Wording of the tip by Claude. The request is built and tested against a simulated answer, but had **not been run against the real API** when this was written (no key yet). Without a key, without internet, or when the answer fails a check, the fixed sentence of the tip is spoken, and the dashboard says so. Claude never chooses the tip, and no name, picture, body height or weight is sent to it.

**Not built yet (nothing is faked in their place):**
- Pressure insoles, belt sensor, force curve, force-based tips (those rules are skipped while no force value exists).

**By design, not a measurement:**
- The tips come from thresholds we chose ourselves. They are heuristics, not validated limits.
- The jumper profile (hip and strength ↔ ankle and elastic) is a rule of thumb from three numbers of one jump.

## Known limitations

- Recommendations are rule-based heuristics, not scientifically validated.
- The height at the hand needs the calibration (standing reach) of the same athlete and the hand in the picture at the top of the jump. Without them the height is measured at the hips or, failing that, only estimated from the flight time; an estimate is marked as such and overestimates when the athlete pulls the legs up or lands with bent knees.
- A standing reach taken on the toes makes every jump height of that athlete too low. The system warns when the heels look lifted, but cannot be sure.
- "Confidence" rates only the jump height that is shown. Remarks about other numbers (approach speed, joint angles, flight time) are shown with those numbers.
- The hand is tracked at the knuckles, so absolute reach heights are about 9 cm below a fingertip measurement (the difference is not affected). Accuracy is about ±2 cm with the standing reach in the same clip and about ±5 cm with the one stored in the profile.
- Centimetre values rely on the entered body height and on standard body proportions (eye height = 93.6 % of body height).
- Joint angles are measured in the picture plane and are only meaningful in a view from the side. The body side away from the camera is partly hidden; its angles are the model's estimate. Left and right can be swapped by the model in a side view.
- Movement towards or away from the camera is not measured and makes centimetre values less exact; the system flags it.
- The colour camera delivers 30 pictures per second; the 99-pictures-per-second camera is used only to time the flight.
- The laptop has two CPU cores: the first result takes roughly 10–20 seconds, and the live skeleton pauses while a jump is analysed. The more accurate "heavy" skeleton model takes about three times as long; on three real jumps it placed the body the same at the top of the jump and mainly changed the takeoff timing, so it is not the default (`analysis.clip_model` in `settings.yaml`).
- With several people in the picture the skeleton model follows one of them and can switch; keep the background clear.
- A slow-motion phone video that is stored at playback speed has the wrong time base and gives no valid result; record at normal speed.

## Credits

| What | Used for | Licence |
|---|---|---|
| [DepthAI](https://github.com/luxonis/depthai-core) (Luxonis) | OAK-D Lite camera access | MIT |
| [MediaPipe Pose Landmarker](https://developers.google.com/edge/mediapipe/solutions/vision/pose_landmarker) (Google) | Skeleton model (pretrained; downloaded at first run) | Apache 2.0 |
| [OpenCV](https://opencv.org/) | Image handling, drawing | Apache 2.0 |
| [NumPy](https://numpy.org/), [SciPy](https://scipy.org/) | Signal processing | BSD |
| [FastAPI](https://fastapi.tiangolo.com/), [Uvicorn](https://www.uvicorn.org/) | Web server | MIT / BSD |
| [uPlot](https://github.com/leeoniya/uPlot) | Charts (vendored in `app/dashboard/static/vendor/uplot/`) | MIT |
| [PyYAML](https://pyyaml.org/) | Reading `rules.yaml` | MIT |
| [FFmpeg](https://ffmpeg.org/) | Writing video clips | LGPL/GPL |
| [pytest](https://pytest.org/), [uv](https://docs.astral.sh/uv/) | Tests, environment | MIT / Apache 2.0 |
| [ElevenLabs](https://elevenlabs.io/) text-to-speech API | Speaking the height and the tip | commercial API |
| [Claude API](https://platform.claude.com/) with the [Anthropic Python SDK](https://github.com/anthropics/anthropic-sdk-python) | Wording the rule-chosen tip for this jump (model `claude-opus-5-5` by default) | commercial API / MIT |
| Manufacturer's wiring drawing of the 16-zone insole film (FS-INS-16Z) | Positions of the pressure zones in `app/ingest/insole_layout.yaml` (the drawing itself is not in the repository) | — |
| [SMOLEs firmware](https://github.com/AlexYcode/smoles_firmware) (Alex) | Pressure insoles: data format and sensor layout (`app/ingest/insole_layout.yaml`); not connected yet | no licence file, used with the author's permission |

All application code in this repository was written during the event, with Claude Code.
