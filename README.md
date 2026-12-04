# Jumping Coach

A camera and a belt-worn sensor that analyse a countermovement jump and tell the athlete how to jump higher.

Built at the KA:IGNITE hardware hackathon (KIT nova, Karlsruhe, 04.–06.12.2026), Track 03 "Personal Companion".

## Status (Sat 05.12, early morning)

The **video track** runs end to end on the laptop: camera → clip → skeleton → metrics → one rule-chosen tip → dashboard. It has been run on the first real jumps (five of them are stored in `data/jumps/` and replayed by the tests). The belt sensor and the voice are not built yet. The plan is in [docs/PLAN.md](docs/PLAN.md).

## What it does today

1. A Luxonis OAK-D Lite films the athlete from the side: colour at 30 pictures per second and a global-shutter camera at 99 pictures per second.
2. The laptop watches the live skeleton, notices a jump by itself and saves the clip.
3. The skeleton of the clip is extracted (MediaPipe Pose, on the laptop).
4. From the skeleton it measures flight time and jump height, time to takeoff, RSImod, countermovement depth, hip, knee and ankle angles, and arm swing.
5. Fixed, readable rules ([app/coaching/rules.yaml](app/coaching/rules.yaml)) pick exactly one tip.
6. A dashboard in the browser shows the live picture, the jump height, the tip, key moments with joint angles, and curves linked to the video.

Still to come: belt sensor (force curve), spoken feedback (ElevenLabs), LLM phrasing of the tip.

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

Camera set-up: side view, tripod at hip height, 3–4 m away, turned to portrait (use "Rotate 90°" in the dashboard), whole body in the picture including raised hands.

Jump protocol: stand still, side-on to the camera, jump straight up, land on the same spot with straight legs. A step or run-up before the jump is detected and answered with "start from standing still", because its numbers are not comparable.

Recorded jumps are saved automatically in `data/jumps/<date-time>_<number>/` and stay in the jump list after a restart. Videos and pictures stay on the laptop; skeleton and result files can be committed.

## Hardware

- Luxonis OAK-D Lite on a tripod, USB 3 (borrowed at the event)
- Laptop: Surface Book 2 (own hardware)
- Planned: Arduino Nano ESP32 + Boardoza BNO055 IMU on a belt, powerbank with on/off switch; Hama USB speaker

## Repository layout

| Folder | Content |
|---|---|
| `app/ingest/` | Camera, video-file and webcam sources; rolling clip recorder |
| `app/analysis/` | Skeleton extraction, joint angles, jump events, video metrics |
| `app/coaching/` | `rules.yaml` and the rule engine |
| `app/dashboard/` | Web server and the dashboard page |
| `app/engine.py`, `app/worker.py`, `app/pipeline.py` | Live engine, analysis process, clip-to-result pipeline |
| `tests/` | Tests on a simulated stick-figure jump |
| `firmware/` | Belt unit (not started) |
| `data/` | Recorded jumps for replay; videos stay local |
| `docs/` | Plan |

## Real vs. faked

**Real, running live:**
- Camera capture from the OAK-D Lite, automatic jump detection, clip recording.
- Skeleton extraction, all video metrics, the rule-based tip, the dashboard.

**Real, but not validated against a reference:**
- Jump height, angles and arm-swing values. The algorithms are checked against a computer-generated stick figure with known numbers, and on real jumps the two cameras agree on the jump height within about 1–2 cm. No comparison against a reference measurement (force plate, jump mat) has been made.

**Not built yet (nothing is faked in their place):**
- Belt sensor, force curve, force-based tips (those rules are skipped while no force value exists).
- Voice output and LLM phrasing. The tip text is a fixed sentence per tip.

**By design, not a measurement:**
- The tips come from thresholds we chose ourselves. They are heuristics, not validated limits.

## Known limitations

- Recommendations are rule-based heuristics, not scientifically validated.
- Jump height is computed from flight time. Landing with bent knees makes the flight longer and the height too large; the system flags this and asks for a repeat.
- Joint angles are measured in the picture plane and are only meaningful in a true side view.
- The colour camera delivers 30 pictures per second; the 99-pictures-per-second camera is used only to time the flight.
- The laptop has two CPU cores: the first result takes roughly 5–10 seconds, and the live skeleton pauses while a jump is analysed.
- With several people in the picture the skeleton model follows one of them and can switch; keep the background clear.
- Centimetre values other than jump height (for example countermovement depth) rely on a picture scale derived from gravity during the flight.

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

All application code in this repository was written during the event, with Claude Code.
