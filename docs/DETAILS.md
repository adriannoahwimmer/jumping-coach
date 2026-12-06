# Jumping Coach

A camera and a belt-worn sensor that analyse a countermovement jump and tell the athlete how to jump higher.

Built at the KA:IGNITE hardware hackathon (KIT nova, Karlsruhe, 04.–06.12.2026), Track 03 "Personal Companion".

## Status (Sat 05.12, night)

The **video track** runs end to end on the laptop: athlete → calibration (standing reach) → jump → skeleton → metrics → one rule-chosen tip → dashboard and voice. It has been run on about 40 real jumps of several people (their skeleton and result files are stored in `data/jumps/` and replayed by the tests). The pressure insoles are connected since Sunday night (see below); the belt sensor is not. The plan is in [docs/PLAN.md](PLAN.md).

Added in the night to Sunday: the coach's voice leads through calibration and jump; two extra models find the top of the head and the fingertips; the camera's depth pictures give the picture scale while an athlete runs towards the camera. The depth pictures run on the camera, but **no jump has been measured with them yet** (see "Real vs. faked").

## What it does today

1. A Luxonis OAK-D Lite films the athlete: colour at 30 pictures per second, a global-shutter camera, and depth pictures (distance per pixel, from its two global-shutter cameras), of which 10 per second are kept. The camera cannot do everything at once: with depth on, the global-shutter camera runs at 30 pictures per second; with depth off (switch in the dashboard) at 99. A video file (for example from a phone) can be uploaded instead; it has no depth.
2. The laptop watches the live skeleton, notices a jump by itself and saves the clip. "Save last 8 s / 15 s" saves what the camera has just seen; the jump is found in the clip.
3. The skeleton of the clip is extracted (MediaPipe Pose, on the laptop), only around the jump.
4. It recognises the **jump type** (standing, approach with two-foot takeoff, approach with one-foot takeoff) from the ground contacts of each foot.
5. The **jump height** shown large is the one from the **time in the air** (since Sunday 06.12, Adrian's decision: it does not depend on the picture scale and was the steadiest value on our jumps; it is too large when the athlete pulls the legs up or lands with bent knees). Listed below it are the heights measured as a distance in the picture, with the athlete's own body as the ruler (`analysis.headline: measured` in `settings.yaml` makes these the big number again):
   - at the hand: how much higher the hand gets than in the athlete's standing reach (the calibration, done once per athlete). A hand model finds the **fingertips** in the calibration picture and at the top of the jump, so the result also says the highest point touched; where it does not find them, the knuckles of the skeleton are used for both,
   - at the hips: how much higher the hips get than when standing upright, when the hand cannot be used (not raised, or out of the picture),
   - the flight-time value is marked "≈" because it is calculated from a time, not measured as a distance.

   Pixels become centimetres in one of two ways. With depth pictures: pixels per metre = focal length / measured distance to the athlete, at every moment, so an athlete who runs towards the camera is followed. Without them (uploaded video, depth switched off): from the athlete's body length in the picture, one value for the whole jump. When both exist, the height is shown with both as a cross-check. In the calibration the ruler is the distance from the floor to the top of the head (found by a head model; it is the entered body height), or to the eyes (93.6 % of it) when the top of the head is not found. A height that cannot be right (the hand rising far more than the body did) is not shown.
6. Further numbers: ground contact time, RSI, approach speed, horizontal distance, flight time, countermovement depth, hip, knee and ankle angles of both body sides, arm swing, and a "jumper profile" (hip and strength driven ↔ ankle and elastic).
7. Fixed, readable rules ([app/coaching/rules.yaml](../app/coaching/rules.yaml)) pick exactly one tip, and next to a technique tip one recommendation for the next gym session. Leg angles are those of the takeoff leg. A long ground contact or a shallow dip only counts as a fault when the jump was weak (for everybody, or against the athlete's own earlier jumps).
8. A dashboard in the browser shows the live picture, the jump height, the tip, the phases of the jump, key moments, curves linked to the video and the history per athlete. **Every number explains itself on hover**: what it is, how it was computed from this jump, and the pictures it was measured in.

9. **The coach's voice leads through the steps**: calibration ("stand tall, arms down", then "stretch one hand up and hold") and the jump ("three, two, one, jump"). After every new jump the **speaker says the height and the tip**. The voice is ElevenLabs when an API key is set (stored recordings of sentences it has already spoken when offline, the built-in Windows voice as the last fallback). The tip is still chosen by the rules; with a Claude API key, Claude puts that tip into one or two spoken sentences that fit this jump (every number it says is checked against the measurements, otherwise the fixed sentence is spoken). The dashboard shows which voice spoke and who worded the tip.

10. **Pressure insoles** (brought hardware, see "Hardware"): the app finds both insoles over Bluetooth by itself and shows the pressure of their 16 zones per foot live in the dashboard. Every saved clip gets the insoles' raw values of the same seconds (`insoles.csv`). From them come, per foot, the moments of touching down and leaving the ground, and from those: flight time and the height estimated from it, ground contact time, how the push was shared between left and right and between forefoot and heel, which part of the foot landed first, and how far the insoles' takeoff is from the video's. The jump view shows the contacts of both insoles in the phase timeline next to the ones seen in the video, the pressure under each foot at the moment the video is showing, the pressure during the push, and the load curve of each foot. The values are raw counts, not newton: the insoles give times and shares, not forces. From the insoles the voice adds one sentence after the height (for example "Your left foot carried more of the push", "You landed on your heels", or "You pushed off evenly over the balls of both feet"), and two rules use them (`even_push`, `land_soft`). Left against right is only judged against the same athlete standing still in the calibration, because the raw pressure counts of the two insoles are not matched. **These limits are first guesses: when this was written, one jump with one insole had been recorded.**

Still to come: belt sensor (force curve).

## Running it

Requirements: Windows, [uv](https://docs.astral.sh/uv/), ffmpeg on PATH, an OAK-D Lite on a USB 3 port.

On Windows, double-click `start.bat` (starts the app and opens the dashboard), or use the terminal:

```
uv sync
uv run python -m app.main            # dashboard on http://127.0.0.1:8000, stop with Ctrl+C
uv run python -m app.cli check       # camera check: frame rates, test pictures, depth pictures
uv run python -m app.cli voice       # fetch the coach's fixed sentences once, so they work without internet
uv run python -m app.cli redo        # analyse every stored recording again with the current analysis and profiles
uv run python -m app.cli insoles     # find the pressure insoles and print their 16 values per foot twice a second
uv run pytest                        # tests, no hardware needed (simulated and recorded jumps)
```

Other sources instead of the camera: `--source webcam` or `--source <video file>`.

Voice: copy `.env.example` to `.env` and put the ElevenLabs API key into it (`ELEVENLABS_API_KEY=...`); without it the Windows voice speaks. Optional: `ANTHROPIC_API_KEY=...` lets Claude word the tip; without it the fixed sentences are spoken. `.env` is never committed.

Camera set-up: tripod at hip height, 3–4 m away, turned to portrait (use "Rotate 90°" in the dashboard), whole body in the picture including the raised hand at the top of the jump. Film from the side for joint angles and technique tips; from the front only heights and timing are measured.

Jump protocol (the left column of the dashboard leads through it):
- **Athlete**: choose or create the athlete with name, height and weight. Nothing is recorded before that; the body height turns pixels into centimetres. Optional and better: the standing reach measured with a tape (stand flat at a wall, one hand up, fingertips above the floor).
- **Step 1, calibration**: "Measure standing reach". The voice leads: stand where you will jump, flat on both feet (not on the toes), first tall with the arms down, then one hand stretched up as high as possible, and hold. The result also says how high a jump the picture has room for.
- **Step 2, jump**: from standing or with an approach, reaching up with one hand at the top. The hand must stay in the picture. With the depth camera on, the approach may come towards the camera; without it, jump across the picture.

Recorded jumps are saved automatically in `data/jumps/<date-time>_<number>/` and stay in the jump list after a restart. Videos, pictures and athlete names stay on the laptop; skeleton and result files can be committed.

## Hardware

- Luxonis OAK-D Lite on a tripod, USB 3 (borrowed at the event)
- Laptop: Surface Book 2 (own hardware)
- Pressure insoles "SMOLEs" by Alex (16 pressure sensors and a motion sensor per foot, Bluetooth). **Brought hardware, built before the event**; firmware: [AlexYcode/smoles_firmware](https://github.com/AlexYcode/smoles_firmware), used with his permission, not modified. Read by the app over Bluetooth (`app/ingest/insoles.py`).
- Planned: Arduino Nano ESP32 + Boardoza BNO055 IMU on a belt, powerbank with on/off switch; Hama USB speaker

## Repository layout

| Folder | Content |
|---|---|
| `app/ingest/` | Camera, video-file and webcam sources; rolling clip recorder; Bluetooth receiver for the pressure insoles (`insoles.py`) and the place of their 16 zones (`insole_layout.yaml`) |
| `app/analysis/` | Skeleton extraction, joint angles, jump events, jump type and ground contacts, heights, video metrics; `perspective.py` (floor row and picture scale per moment), `depth.py` (distance of the athlete from the depth pictures), `detail.py` (top of the head, fingertips), `insoles.py` (contacts, flight and load shares from the insoles) |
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

**Runs on the camera, but no jump measured with it yet:**
- Depth pictures from the OAK-D Lite. On the camera (Sunday, about 1 a.m.): colour 30, global-shutter 30 and depth 10 pictures per second without dropped pictures, over a USB 2 connection; a clip was recorded and its depth pictures stored. About 63 % of the picture gets a distance; plain white boards and glass do not. With depth at the full 99 pictures per second the camera broke down (high-speed stream at 35 with gaps), which is why the rate is lowered while depth is on. **Against a tape the camera read too far:** 4.10 m and 4.13 m for a person whose toes were 3.72 m and 3.54 m from the point under the camera, 6.28 m for 5.1 m (the trunk is about 0.15 m behind the toes). That is 10 to 20 %, growing with distance, the error of a stereo camera slightly out of adjustment. The calibration now finds this bias from the athlete's known size and takes it out of the readings; without a calibration made with depth on, the depth is only a cross-check. **Not done yet:** checking the readings after that correction, and measuring a jump of a person with depth. The maths that uses the distance (scale from distance, floor line during the flight) is tested on a simulated athlete who comes towards the camera: the reach height is then within about 4 cm with depth and far off without. If depth does not start, the app runs without it and says so in the dashboard; `python -m app.cli check` reports the depth pictures, and the dashboard shows the athlete's distance live next to "Depth".

**Real, and checked against a tape measure (standing reach only):**
- Five athletes measured their standing reach at a wall with a tape (fingertips). Against it, on their 15 calibration clips:

  | Method | Mean error | Spread (1 SD) | Worst clip |
  |---|---|---|---|
  | Before: skeleton's hand point (knuckles), eye height as the ruler | −12.5 cm | 5.0 cm | −19.6 cm |
  | Now: fingertips from the hand model, eye height as the ruler | −0.6 cm | 5.1 cm | +10.0 cm |
  | Fingertips, top of the head (found while reaching) as the ruler | −1.6 cm | about 7 cm | +14 cm |

  So the camera alone gives the standing reach to about ±5 cm, and the same athlete differs by several centimetres between two calibrations. That is why the profile takes an optional **tape-measured standing reach**: with it, the fingertips found in the picture are set to that height and the camera's own value is shown next to it. The top of the head was the worse ruler on these clips (tilted head while reaching, hair) and is only used when found while standing tall and close to what the eyes say.
- **Jump heights have no reference yet.** Nobody has measured a jump of ours with a Vertec, a jump mat or a mark on the wall.

**Real, but not validated against a reference:**
- Top of the head and fingertips: the two models were tried on our own clips (a calibration and a jump); in the calibration clip the fingertips were found in all 20 pictures, about 10 cm above the skeleton's hand point. At the top of a jump the hand is small (about 20 pixels) and was found in only some pictures; then the knuckles are used.
- Jump height at the hand (against the standing reach): tested on the simulated figure only (within about 2.5 cm there, also when calibration and jump are at different distances from the camera). **It has not yet been checked on real jumps against a tape measure.** On Saturday evening's real jumps, where the athletes ran towards the camera, the heights measured in the picture were clearly wrong (hips "73 cm" above standing for a jump with 45 cm from flight time). That is what the depth pictures and the plausibility check are for.
- Jump height at the hips, angles and arm-swing values: checked against the simulated figure. No comparison against a force plate, jump mat or Vertec has been made.
- Height estimated from flight time: on clean clips the two cameras agree within about 1–2 cm, and it agrees with the hip rise after takeoff within about 0.5 cm on average (±4 cm for single jumps, 13 jumps). With pulled-up legs it is unreliable: for one real jump it came out as 42 cm or 63 cm depending on camera and skeleton model, while the hip rise measured in the picture stayed at 52–54 cm. That is why it is no longer the headline number.
- Jump type and ground contact time: checked by eye on our own clips. Contact times come from the 30-pictures-per-second camera, so they are only good to about ±33 ms.

**Real, with a fallback that is labelled as such:**
- Voice output through ElevenLabs (run with a real key: about 1–2 s per sentence); without a key or internet the built-in Windows voice speaks, and the dashboard says so. The spoken guidance through calibration and jump was run end to end with the Windows voice on a replayed clip, not yet with ElevenLabs and a live athlete.
- Wording of the tip by Claude. The request is built and tested against a simulated answer, but had **not been run against the real API** when this was written (no key yet). Without a key, without internet, or when the answer fails a check, the fixed sentence of the tip is spoken, and the dashboard says so. Claude never chooses the tip, and no name, picture, body height or weight is sent to it.

**Real, but only partly run on the hardware (pressure insoles, Sunday 06.12, 1–2 a.m.):**
- The receiver ran with the **left insole only**: it connected, set the insole to send without falling asleep, and received 5031 pressure pictures at 25 per second with 97 lost (2 %). Unloaded, all 16 zones read 0. The right insole could not be found that night. **No jump has been recorded with the insoles yet.** No zone has been pressed to check the zone layout (big toe = channel 6).
- The insoles run firmware older than the copy in `firmware/insoles/`: it sends every pressure picture in ten Bluetooth pieces. Measured with the left insole: 25 asked → 24 per second arrive; 50 asked → 36–38 arrive. So the app asks for 25 per second (one picture every 40 ms). The newer firmware sends whole pictures and should allow 100; it has not been flashed.
- The analysis (contacts, flight, shares) is tested on a made-up jump at 25 per second: takeoff and landing within 3–7 ms of the true moments. The joining of insoles and video on one time axis is tested only with made-up data. On the camera it uses the camera's own clock sync with the laptop; that this sync uses the same clock as Python's `time.perf_counter` is read from the libraries, not measured. The dashboard shows the difference between the insoles' and the video's takeoff for every jump as the check.
- The insole values are raw counts of pressure-sensitive film. They rise with pressure but not in proportion, so the app shows no force from them, only times and shares of the load.

**Not built yet (nothing is faked in their place):**
- Belt sensor, force curve, force-based tips (those rules are skipped while no force value exists).

**By design, not a measurement:**
- The tips come from thresholds we chose ourselves. They are heuristics, not validated limits. They were retuned on Sunday night on our 36 analysed jumps, after "get off the ground faster" had been the tip for 14 of them, including the best ones (now 9, none of them a good jump). The newer rules (arm backswing, jumping forwards instead of up, pause at the lowest point, training direction from the jumper profile) have only been run on those stored jumps.
- The jumper profile (hip and strength ↔ ankle and elastic) is a rule of thumb from three numbers of one jump.

## Known limitations

- Recommendations are rule-based heuristics, not scientifically validated.
- The height at the hand needs the calibration (standing reach) of the same athlete and the hand in the picture at the top of the jump. Without them the height is measured at the hips or, failing that, only estimated from the flight time; an estimate is marked as such and overestimates when the athlete pulls the legs up or lands with bent knees.
- A standing reach taken on the toes makes every jump height of that athlete too low. The system warns when the heels look lifted, but cannot be sure.
- "Confidence" rates only the jump height that is shown. Remarks about other numbers (approach speed, joint angles, flight time) are shown with those numbers.
- Where the hand model does not find the fingertips, the hand is tracked at the knuckles, so absolute reach heights are about 9 cm below a fingertip measurement (the difference is not affected). Accuracy is about ±2 cm with the standing reach in the same clip and about ±5 cm with the one stored in the profile. These are our estimates from the simulated figure, not measured against a reference.
- Centimetre values rely on the entered body height. Hair, a cap or a hood count as part of the head, which makes the ruler a little too long (heights a little too small). Without the top of the head, a standard body proportion is used (eye height = 93.6 % of body height).
- Without depth pictures the picture scale is one value per jump, taken from the body length in the picture. Seen from the front, or with an approach towards the camera, heights compared with the stored standing reach can be off by 10 cm and more; implausible values are hidden, plausible-looking ones are not caught.
- The depth camera measures by stereo vision without its own light: a few percent at 4 m, less on plain dark clothes. Hands and feet are taken to be as far away as the trunk.
- Joint angles are measured in the picture plane and are only meaningful in a view from the side. The body side away from the camera is partly hidden; its angles are the model's estimate. Left and right can be swapped by the model in a side view.
- Movement towards or away from the camera is only followed with the depth pictures. Approach speed and horizontal distance never see it. The system flags it.
- The colour camera delivers 30 pictures per second; the 99-pictures-per-second camera is used only to time the flight, and only exists while depth is switched off.
- The laptop has two CPU cores: the first result takes roughly 10–20 seconds (a voice-led calibration clip is analysed as a whole and took about 40 seconds in a test run), and the live skeleton pauses while a jump is analysed. The more accurate "heavy" skeleton model takes about three times as long; on three real jumps it placed the body the same at the top of the jump and mainly changed the takeoff timing, so it is not the default (`analysis.clip_model` in `settings.yaml`).
- With several people in the picture the skeleton model follows one of them and can switch; keep the background clear.
- A slow-motion phone video that is stored at playback speed has the wrong time base and gives no valid result; record at normal speed.

## Credits

| What | Used for | Licence |
|---|---|---|
| [DepthAI](https://github.com/luxonis/depthai-core) (Luxonis) | OAK-D Lite camera access; stereo depth computed on the camera (pipeline after their `depth_align.py` example) | MIT |
| [MediaPipe Pose Landmarker](https://developers.google.com/edge/mediapipe/solutions/vision/pose_landmarker) (Google) | Skeleton model (pretrained; downloaded at first run) | Apache 2.0 |
| [MediaPipe Hand Landmarker](https://developers.google.com/edge/mediapipe/solutions/vision/hand_landmarker) (Google) | Fingertips in the calibration picture and at the top of the jump (pretrained; downloaded at first use) | Apache 2.0 |
| [MediaPipe Image Segmenter](https://developers.google.com/edge/mediapipe/solutions/vision/image_segmenter), selfie multiclass model (Google) | Top of the head (hair and face, pixel by pixel; pretrained; downloaded at first use) | Apache 2.0 |
| [OpenCV](https://opencv.org/) | Image handling, drawing | Apache 2.0 |
| [NumPy](https://numpy.org/), [SciPy](https://scipy.org/) | Signal processing | BSD |
| [FastAPI](https://fastapi.tiangolo.com/), [Uvicorn](https://www.uvicorn.org/) | Web server | MIT / BSD |
| [uPlot](https://github.com/leeoniya/uPlot) | Charts (vendored in `app/dashboard/static/vendor/uplot/`) | MIT |
| [PyYAML](https://pyyaml.org/) | Reading `rules.yaml` | MIT |
| [Bleak](https://github.com/hbldh/bleak) | Bluetooth Low Energy connection to the pressure insoles | MIT |
| [FFmpeg](https://ffmpeg.org/) | Writing video clips | LGPL/GPL |
| [pytest](https://pytest.org/), [uv](https://docs.astral.sh/uv/) | Tests, environment | MIT / Apache 2.0 |
| [ElevenLabs](https://elevenlabs.io/) text-to-speech API | Speaking the height and the tip | commercial API |
| [Claude API](https://platform.claude.com/) with the [Anthropic Python SDK](https://github.com/anthropics/anthropic-sdk-python) | Wording the rule-chosen tip for this jump (model `claude-opus-5-5` by default) | commercial API / MIT |
| Manufacturer's wiring drawing of the 16-zone insole film (FS-INS-16Z) | Positions of the pressure zones in `app/ingest/insole_layout.yaml` (the drawing itself is not in the repository) | — |
| [SMOLEs firmware](https://github.com/AlexYcode/smoles_firmware) (Alex) | Pressure insoles: data format, Bluetooth commands and sensor layout (`app/ingest/insole_layout.yaml`); the receiver's frame and command handling follows its `tools/ble_benchmark.py` | no licence file, used with the author's permission |

All application code in this repository was written during the event, with Claude Code.
