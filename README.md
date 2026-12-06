# Jumping Coach — minimal version

A camera films a jump. The laptop finds the athlete's skeleton and measures two things:

1. **The jump height**, in two independent ways shown side by side:
   - **from the flight time**: the time in the air gives the height (h = g·t²/8), like a jump mat,
   - **at the hand**: fingertips at the top of the jump minus the athlete's standing reach, like a Vertec or a mark on the wall.
2. **The joint angles over time** for the left and right hip, knee and ankle, and the arm swing of both arms.

This is the branch `minimal` of the Jumping Coach built at the KA:IGNITE hardware hackathon (KIT nova, Karlsruhe, 04.–06.12.2026). The full version on `main` also has pressure insoles, a coaching voice (ElevenLabs), rule-based tips, the camera's depth pictures, the jump type, ground contact time and more. All of that is removed here on purpose.

## What it does

1. **Athlete**: name and body height, optionally the standing reach measured with a tape (stand flat at a wall, one hand up, fingertips above the floor).
2. **Calibration (standing reach)**: the live picture leads through two steps, both recorded:
   - stand tall with the arms down for 3 s: a **head model** finds the top of the head, so the body height becomes the ruler in the picture,
   - stretch one hand up and hold for 3 s: a **hand model** finds the fingertips, so the standing reach is a fingertip height.
3. **Jump**: recorded by button, found automatically in the live picture, saved from the last 8 or 15 seconds, or **uploaded as a video file** (for example from a phone). An uploaded video may hold a jump, a standing reach, or both; with both in one video the standing reach of that video is the reference.
4. **Analysis** (MediaPipe on the laptop, nothing leaves the machine):
   - skeleton of every picture around the jump,
   - takeoff and landing from a parabola fitted to the feet during the flight, timed with the high-speed camera (99 pictures per second) when there is one,
   - the hand model looks again at the top of the jump for the fingertips,
   - joint angles of both body sides, deepest in the dip and at takeoff, and their curves over time.
5. **Dashboard** in the browser: the two heights (every number explains how it was computed when you hover over it), the video with the skeleton drawn in, key moments (start of the dip, lowest point, takeoff, peak, landing) with angles and measured heights drawn into the pictures, a table of the angles left and right, four charts (hip, knee, ankle, arm swing; blue = left, orange = right), and the list of jumps.

## Running it

Requirements: Windows, [uv](https://docs.astral.sh/uv/), ffmpeg on PATH. A Luxonis OAK-D Lite on USB 3 for live recording; without a camera, video upload and the stored jumps still work.

Double-click `start.bat`, or:

```
uv sync
uv run python -m app.main            # dashboard on http://127.0.0.1:8000
uv run python -m app.main --source webcam            # laptop webcam instead of the OAK camera
uv run python -m app.main --source <jump folder> --loop   # replay a stored recording as if it were the camera
uv run python -m app.cli check       # camera check: frame rates, test pictures
uv run python -m app.cli redo        # analyse every stored recording again
uv run pytest                        # tests, no hardware needed
```

Camera set-up: tripod at hip height, 3–4 m away, **side-on to the athlete**, the whole body and the raised hand in the picture at the top of the jump ("Rotate 90°" in the dashboard for portrait). Jump **across the picture, at the distance of the calibration**, not towards the camera.

## How the numbers are made, and what is simplified

- **Height from flight time.** Only the time in the air is measured; the height follows from gravity. It leaves out the stretch onto the toes and is therefore smaller than the height at the hand. It is too large when the athlete lands with bent knees or pulls the legs up (on one real jump: 42 or 63 cm depending on camera and skeleton model). One picture of timing error is about 5 cm at 30 pictures per second and about 1.5 cm at 99 (for 0.6 s in the air); the parabola fit narrows that.
- **Height at the hand.** A distance measured in the picture. Pixels become centimetres through the athlete's own body: the floor-to-head (or floor-to-eyes) length of the calibration and the entered body height, or the tape-measured standing reach when one was entered. One picture scale is used for the whole jump, so the athlete must stay at the distance of the calibration. The value is hidden when it cannot be right: the hand rising far more than the body did, clearly less (arm not stretched), or leaving the picture.
- **Standing reach**, checked against a tape on 15 calibration clips of 5 athletes: 0.6 cm low on average with a spread of 5 cm per clip. With a tape value entered, the tape is the ruler.
- **Joint angles** are measured in the picture plane and only mean something in a side view. The side away from the camera is partly hidden; its values are the model's estimate and are drawn dashed. Left and right can be swapped by the skeleton model in a side view.
- **Arm swing** is the angle of the upper arm against the trunk (0° hanging, 90° in front, 180° overhead, negative behind), measured from its rearmost point (backswing) to takeoff.
- **Approach jumps** are found as before (the plant before takeoff marks the start of the dip), but jump type and ground contact are not shown.

## Real vs. faked

- Real, run on recorded jumps: everything above. The stored jumps in `data/jumps/` (skeletons and results, no videos) were analysed again with this version; flight-time heights and hand heights are the same as on `main` for every jump measured without depth pictures.
- Not validated: no jump height has been compared with a jump mat, a force plate or a Vertec. The joint angles were checked on a simulated stick figure only.
- The head and hand models were tried on our own clips. At the top of a jump the hand is small (about 20 pixels) and the fingertips are found only in some pictures; then the knuckles are used, about 9 cm lower in absolute terms, with the same difference.

## Repository layout

| Folder | Content |
|---|---|
| `app/ingest/` | OAK camera, video file and webcam sources; rolling clip recorder |
| `app/analysis/` | Skeleton (`pose.py`), joint angles (`angles.py`), finding the jump and the flight time (`video_events.py`), start of the dip (`jump_phases.py`), heights against the standing reach (`heights.py`, `perspective.py`), head and fingertips (`detail.py`), all numbers of one clip (`video_metrics.py`) |
| `app/pipeline.py` | Clip → skeleton → result, key pictures and curves |
| `app/engine.py`, `app/worker.py` | Live camera, recording, analysis process |
| `app/dashboard/` | Web server and the dashboard page |
| `app/athletes.py` | Athlete profiles (`data/athletes.json`) |
| `tests/` | Simulated jumps and the stored real jumps |
| `data/` | Recorded jumps for replay; videos and pictures stay local |

## Credits

| What | Used for | Licence |
|---|---|---|
| [DepthAI](https://github.com/luxonis/depthai-core) (Luxonis) | OAK-D Lite camera access | MIT |
| [MediaPipe Pose Landmarker](https://developers.google.com/edge/mediapipe/solutions/vision/pose_landmarker) (Google) | Skeleton model (pretrained; downloaded at first run) | Apache 2.0 |
| [MediaPipe Hand Landmarker](https://developers.google.com/edge/mediapipe/solutions/vision/hand_landmarker) (Google) | Fingertips in the standing reach and at the top of the jump | Apache 2.0 |
| [MediaPipe Image Segmenter](https://developers.google.com/edge/mediapipe/solutions/vision/image_segmenter), selfie multiclass model (Google) | Top of the head | Apache 2.0 |
| [OpenCV](https://opencv.org/) | Image handling, drawing | Apache 2.0 |
| [NumPy](https://numpy.org/), [SciPy](https://scipy.org/) | Signal processing | BSD |
| [FastAPI](https://fastapi.tiangolo.com/), [Uvicorn](https://www.uvicorn.org/) | Web server | MIT / BSD |
| [uPlot](https://github.com/leeoniya/uPlot) | Charts (vendored in `app/dashboard/static/vendor/uplot/`) | MIT |
| [PyYAML](https://pyyaml.org/) | Settings file | MIT |
| [FFmpeg](https://ffmpeg.org/) | Writing and importing video clips | LGPL/GPL |
| [pytest](https://pytest.org/), [uv](https://docs.astral.sh/uv/) | Tests, environment | MIT / Apache 2.0 |

All application code was written during the event, with Claude Code.
