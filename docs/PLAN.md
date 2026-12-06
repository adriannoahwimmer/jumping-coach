# Jumping Coach — Build Plan

Status: revision 2, waiting for Adrian's go-ahead · Fri 04.12.2026 · build freeze Sun 06.12.2026 12:00

**What changed in revision 2:** the work is split into two tracks. The **video track** (camera → skeleton → dashboard) starts now and is built on Adrian's laptop. The **sensor track** (belt unit → laptop) is built by a teammate in parallel. The tracks join once sensor data arrives. Voice and force metrics move behind the video track. The camera is assumed to be a Luxonis OAK-D Lite connected by USB (to be confirmed).

Every milestone ends in something that can be demoed on its own, and `main` never leaves a demo-able state.

## Status (Sat 05.12, late evening)

| Step | State |
|---|---|
| V0–V5 Video track | Done (see below). |
| V6 Jump types and reach height | Done on Sat evening: the jump is found in the clip first; jump type (standing, approach two-foot, approach one-foot); ground contact time, RSI, approach speed, horizontal distance; jump height at the hand (jump reach minus standing reach) next to the flight-time height; both body sides; jumper profile. The reach height is tested on the simulated figure only. |
| V7 Dashboard 2 | Done: explanation with numbers and pictures on hover for every value, phases timeline, athlete profiles, video upload, "Save last 15 s", full screen with skeleton. |
| V8 Two phases and measured height | Done late Sat evening after the first camera session with the new build: the dashboard leads through athlete → step 1 calibration (standing reach) → step 2 jump. The jump height is a measured distance (hand above standing reach; hips above standing upright as the stand-in) and the flight-time value is only a labelled estimate. Every remark names the numbers it concerns; confidence rates only the shown height. Fixed: key pictures were taken about 0.7 s too early in camera clips. |
| V9 Depth, head, fingertips, spoken guidance | Built in the night to Sunday. (1) The voice leads through calibration ("stand tall", "one hand up and hold") and counts the jump in. (2) A head model finds the top of the head, so the body height itself is the ruler. (3) A hand model finds the fingertips, so the result says the highest point touched. (4) Depth pictures of the OAK-D Lite give the picture scale at every moment, for approaches towards the camera. (4) runs on the camera since Sunday 1 a.m. (colour 30, global-shutter 30, depth 10 per second; at 99 per second with depth the camera broke down, so the high-speed rate is given up while depth is on), but **no person has been measured with it yet**. Without depth the earlier way is used, and heights that cannot be right are hidden. A first attempt to follow the floor line from the athlete's body alone, without depth, was dropped: on our real clips the camera height it estimated varied between 0.5 m and 2.5 m. |
| V10 Rules, second round | Done Sunday night, after a teammate's review: leg angles from the takeoff leg (not the camera-side leg), no leg tip when that leg was hidden; long ground contact and shallow dip only count in a weak jump; new rules for the arm backswing, a takeoff that goes forwards instead of up, and a pause at the lowest point; limits per jump type; one technique tip plus one gym recommendation; a tape-measured standing reach per athlete. Left out on purpose: the second-to-last step and hip bounce in the approach (not enough of the approach is in the picture). |
| P1 Pressure insoles (brought hardware, replaces part of S1/S2) | Built in the night to Sunday (1–2 a.m.): Bluetooth receiver for both feet (`app/ingest/insoles.py`, reconnects by itself, keeps the insoles awake), raw values saved with every clip (`insoles.csv`), analysis of contacts, flight, ground contact and load shares (`app/analysis/insoles.py`), dashboard: live feet, insole lanes in the phase timeline, insole card with pressure at the video position and load curves; `python -m app.cli insoles` for a terminal test. **Run on hardware with the left insole only** (25 pictures per second, 2 % lost); the right insole was not found that night; no jump recorded with insoles yet. The insoles run older firmware that sends each picture in ten pieces: 25 per second is the reliable rate (50 asked → 36–38 arrive). Next: both insoles connected, press the big toe (channel 6) to check the layout, record jumps, compare insole and video takeoff; with Alex, flashing the newer firmware for 100 per second. |
| J2 Voice | Done: the speaker says height and tip after every new jump. ElevenLabs was run with a real key (1–2 s per sentence); stored recordings and the Windows voice are the fallbacks. |
| J3 Wording by Claude | Built, **not yet run against the real API** (no key yet): the rules choose the tip, Claude words it for this jump in at most two sentences while the height is being spoken; numbers are checked against the measurements; the fixed sentence is the fallback. Needs `ANTHROPIC_API_KEY` in `.env`. |
| S1, S2, J1 | Not started. |

Decisions on Sat 05.12 (Adrian): jump types before voice; the three jump types above are enough; the big number is the reach height when a standing reach exists, with the other heights next to it; the same set of numbers for every jump; the insoles are declared as brought hardware and Alex agreed to the use of his firmware repository.

Decisions late on Sat 05.12 (Adrian): athlete, height and weight are chosen before anything is recorded; two phases, calibration and jump; the jump height is the one measured against the standing reach, with the hip height from the same calibration next to it; a height from flight time alone is not shown as "the" jump height; better results matter more than a short wait; recognising a person automatically is dropped.

What Saturday's jumps showed:

- **Standing reach against a tape measure** (5 athletes, 15 calibration clips): the first version was 12.5 cm low on average, because the skeleton follows the knuckles and not the fingertips. With the hand model it is 0.6 cm low on average, with a spread of 5 cm per clip. A tape-measured reach can now be entered per athlete and is then the ruler. Jump heights have no reference measurement yet.

- **The athletes run towards the camera** (from about 8 m to 4 m), not across the picture. Heights measured in the picture against the stored standing reach were then far off (hips "73 cm" above standing where the flight time says 45 cm), because the body-length scale of one moment does not fit another distance and bent legs look shorter from the front. Hence the depth pictures.

- **The athletes do not jump from standing.** Almost every recorded jump had a step or an approach, so the "start from standing still" answer was dropped and the jump type is recognised instead.
- **"Time to takeoff" is not defined for approach jumps**, which is why RSImod varied between 0.16 and 0.85. Approach jumps now get ground contact time and RSI.
- **The flight-time height is unstable when the legs are pulled up**: for one jump it was 42 cm or 63 cm depending on camera and skeleton model, while the hip rise measured in the picture stayed at 52–54 cm. Measured distances are now the headline.
- **The camera must see the hand at the top**: in the first session with the new build the raised hand left the picture. The calibration now reports how high a jump fits into the picture.
- **Flight time is a valid height on clean jumps**, but not the height athletes mean: the hip rise measured in the picture agrees with it within 0.5 cm on average (13 jumps, ±4 cm per jump), while the hips are about 13 cm higher than when standing. Hence the reach height as the main number.
- **Long clips cost most of their time in saving the video**, not in the analysis. The colour video is saved first and analysed at once; the high-speed video is saved in the background. The live skeleton tells where the jump is in the clip.
- **The laptop's speed varies** (30–100 ms per picture for the skeleton model, apparently thermal): the first result takes 10–20 s.

V0–V5 were merged into `main` on Sat 05.12 early morning, after the first real jumps ran cleanly. What that first build showed, and how the plan changed because of it:

- **Camera frame rates.** The colour camera gives clean pictures at 30 per second (35 tears). The global-shutter camera gives 99 per second at 640×480. Both are recorded, on one clock.
- **The laptop has two CPU cores** (Core i5-7300U), and the skeleton model needs 30–40 ms per picture. So the analysis is staged: the colour stream gives the complete result first; the high-speed stream is analysed only around the flight and then takes over the jump height; the preview video comes last.
- **The camera compresses the pictures itself** (MJPEG on the device), so recording costs the laptop almost nothing.
- **The analysis runs in a separate low-priority process**, and the live skeleton pauses while a clip is analysed, so no camera pictures are lost.
- **Flight time is measured by fitting a parabola** to the foot during the flight instead of counting frames. This gives timing finer than the frame spacing, and the curvature of the parabola gives the picture scale in pixels per metre without calibration.
- **RSImod and countermovement depth are available from video alone**, so several rules that were planned for the sensor track already work.
- **Real people walk in and out of the picture.** The first real jumps were not found because the detection assumed the athlete stands on one spot. It now measures against a local ground line, uses both feet (so walking never counts as flight) and requires the feet to follow a parabola.
- **The first test jumps had a step or run-up.** That is detected (sideways travel before takeoff) and answered with "start from standing still".
- **The skeleton is drawn by the browser** over the plain video, from the stored pose data, instead of rendering a second video. That removed about a third of the processing time.
- **Timing on this laptop:** about 10 s to the first result for a 5-second manual recording, less for automatically cut clips; the high-speed refinement follows a few seconds later.

## 1. Principles

- **Demo path first.** After each milestone the chain "jump → something useful on the laptop" works. Later milestones add to it, never break it.
- **Replay everywhere.** Every feature runs from files in `data/` with no camera and no sensor attached. Live and replay share the same code after the ingest step.
- **Each track stands alone.** Video alone gives jump height, joint angles, arm swing and a tip. The sensor alone gives jump height and force metrics. Together they give the fused recommendation. If one track is late, the demo still works.
- **Rules decide, the LLM only words.** `rules.yaml` picks exactly one tip from the metrics. The LLM receives that tip and a few numbers and returns at most two sentences. If it is slow or unreachable, a template sentence is used.
- **Video stays on the laptop.** The skeleton is extracted locally with MediaPipe. No video or image is sent to any API.
- **Honest output.** Each jump result carries quality flags. Low-confidence jumps are shown as such instead of producing a confident tip.

## 2. The big picture

```
 BELT SENSOR (teammate)                      CAMERA (Adrian, now)
 how much force, how fast                    which joints drive the jump, what the arms do
        | Wi-Fi                                      | USB
        v                                            v
+------------------------------- LAPTOP (Surface Book 2) -------------------------------+
|  receive sensor data                        record video                              |
|        |                                          |                                   |
|        v                                          v                                   |
|  detect jump, height,                       find the skeleton (MediaPipe)             |
|  force curve, RSImod                        joint angles, arm swing, height           |
|        +-----------------------+------------------+                                   |
|                                v                                                      |
|                 rules.yaml picks exactly ONE tip                                      |
|                                |                                                      |
|                +---------------+----------------+                                     |
|                v                                v                                     |
|       dashboard in the browser         voice: Claude words it, ElevenLabs speaks it   |
|                                        -> USB speaker                                 |
+---------------------------------------------------------------------------------------+
        everything is also written to data/ so it can be replayed without hardware
```

## 3. Order of work

| Step | Track | What | Demo at the end | Time |
|---|---|---|---|---|
| V0 | Video | Camera on the laptop | Live picture from the camera in a window | 0.5–1 h |
| V1 | Video | Record and replay | A jump clip is saved and plays back from file | 1–1.5 h |
| V2 | Video | Skeleton | Skeleton drawn over the live picture and over saved clips | 1.5–2 h |
| V3 | Video | Dashboard | Browser page: live camera with skeleton, last jump, key frames, jump list | 2–2.5 h |
| V4 | Video | Video metrics | Jump detected automatically; height, joint angles, arm swing shown | 3–4 h |
| V5 | Video | First tip | One rule-chosen tip shown on the dashboard | 1–1.5 h |
| S1 | Sensor | Belt unit streams to the laptop (teammate) + jump height | Jump height from the sensor | 3–4 h firmware, 1.5–2 h laptop side |
| J1 | Join | Sensor and video on one timeline | Both jump heights side by side, synced on takeoff | 1–1.5 h |
| J2 | Join | Voice | The speaker says the height and the tip | 2.5–3 h |
| S2 | Sensor | Force curve + RSImod | Force–time curve with phases, force-based tips | 3–4 h |
| J3 | Join | Fusion, rehearsal, README | Full demo run, offline drill | 2–3 h |

Video track total: about 9–12 hours. Time estimates are rough; camera and hardware bring-up are the largest uncertainties.

**Suggested schedule:** Fri: V0–V2. Sat morning: V3, V4. Sat afternoon: V5, J2 (voice), S1 laptop side and J1 as soon as sensor data exists. Sat evening: S2. Sun until 11:00: J3. Sun 11:00–12:00: fixes only.

**Cut lines if time runs short:** S2 (force curve) is dropped first, then V5 shrinks to the arm-swing rule only. Camera + skeleton + voice with one tip is already a complete "senses and responds" device.

## 4. Laptop stack

| Concern | Choice | Why |
|---|---|---|
| Language, environment | Python 3.12, managed with `uv` and a lockfile | Best-tested version for MediaPipe; `uv` fetches it itself. One command reproduces the setup on a second laptop. |
| Camera | Luxonis `depthai` library for the OAK-D Lite; any other source (video file, phone clip, laptop webcam) through OpenCV | The OAK delivers frames with exact device timestamps. All sources sit behind one "frame source" interface, so swapping the camera never touches the analysis. |
| Skeleton | MediaPipe Pose Landmarker on the laptop CPU | Runs locally, costs nothing per jump, no video leaves the laptop. |
| Video files | OpenCV + ffmpeg (already installed) | Saving clips, reading phone formats. |
| Signal processing | NumPy + SciPy | Smoothing, derivatives, integration, peak finding. |
| Dashboard | FastAPI + WebSocket, one static page (plain JavaScript + uPlot, vendored into the repo) | Live picture and live curves, no Node build step, works with no internet. |
| Rules | `rules.yaml` + a small engine (PyYAML) | Readable by non-programmers, deterministic, testable as a table. |
| Phrasing | Claude API through the official `anthropic` SDK, template fallback | The LLM only words the chosen tip. Model set in one config value: default `claude-opus-5-5` at low effort; `claude-haiku-5-5` is the faster option if measured latency is too high for live voice (Adrian decides). |
| Speech | ElevenLabs SDK (low-latency Flash model) → PCM → `sounddevice` → Hama USB speaker | Playback needs no external player. Every clip is cached on disk, which doubles as the offline fallback. The coach speaks English. |
| Sensor ingest | `asyncio` UDP endpoint (standard library) | No dependency; shares the event loop with the web server. |
| Tests | pytest, synthetic jumps, recorded jumps | Replay without hardware; recorded jumps become regression fixtures. |

## 5. Data contract (what makes replay possible)

```
data/
  jumps/<YYYYMMDD-HHMMSS>_<nnn>/
    pose.csv       skeleton landmarks per video frame, with timestamps          committed
    frames.csv     timestamp of every video frame                               committed
    imu.csv        raw sensor samples around the jump (once the sensor exists)  committed
    meta.json      athlete label, body mass, camera settings, notes             committed
    result.json    metrics, quality flags, chosen tip, spoken text              committed
    video.mp4      the clip                                                     local only (git-ignored)
  videos/          drop zone for clips from a phone or elsewhere                local only (git-ignored)
  sessions/        optional continuous logs                                     local only (git-ignored)
```

Raw videos are not committed because they are large and show people. A video is added to the repo only deliberately and only with the filmed person's consent. Because `pose.csv` is committed, every step after the skeleton can be replayed on any machine, drawn as a stick figure when the clip itself is missing.

## 6. Video track (Adrian, starts now)

### Camera

- Assumed model: **Luxonis OAK-D Lite**. One 13 MP colour camera (rolling shutter) and two 640×480 global-shutter cameras for depth, connected and powered through one USB-C cable. It has a tripod thread.
- It is used as a precise USB camera. The skeleton is computed on the laptop, not on the camera's own chip: simpler, and the laptop is fast enough.
- Use a USB 3 port and a good, short cable. With a poor cable the camera falls back to USB 2 speed or disconnects.
- Set-up: side view, tripod at hip height, 3–4 m from the athlete, camera turned to portrait so raised hands at the top of the jump stay in frame. The laptop sits next to the camera.

### V0 — Camera on the laptop · 0.5–1 h

**Demo:** live picture from the camera in a window; the terminal reports camera model, USB speed and the frame rate actually reached.

- **Files:** `pyproject.toml`, `scripts/camera_check.py`.
- **Libraries:** `depthai`, OpenCV.
- **Test path:** this is the one hardware check. If the camera does not come up within the time box, work continues with the laptop webcam or phone clips through the same interface, and the OAK is revisited later.
- **Done when** a stable picture runs for five minutes and the real frame rate is known.

### V1 — Record and replay · 1–1.5 h

**Demo:** press a key, jump, the last seconds are saved as a clip; the clip plays back from file through the same code.

- **Files:** `app/ingest/frame_source.py` (one interface, three sources: OAK camera, video file, webcam), `app/ingest/oak_camera.py`, `app/ingest/video_file.py`, `app/ingest/clip_recorder.py` (rolling buffer of the last seconds, saves clip + `frames.csv`), `app/cli.py`.
- **Libraries:** `depthai`, OpenCV, ffmpeg.
- **Test path:** a clip in `data/videos/` (also one filmed with a phone) is used as the camera: `python -m app.cli record --source data/videos/<file>`.

### V2 — Skeleton · 1.5–2 h

**Demo:** the skeleton is drawn over the live picture; one command turns a saved clip into `pose.csv`, a preview clip with the skeleton and a contact sheet of key frames.

- **Files:** `app/analysis/pose.py` (MediaPipe, writes `pose.csv`), `app/analysis/overlay.py` (drawing), `scripts/extract_pose.py`.
- **Libraries:** `mediapipe`, OpenCV.
- **Two speeds:** live preview uses the fast model on reduced frames; after a jump the saved clip is analysed again with the accurate model at full frame rate.
- **To find out here:** which stream gives the better skeleton for a fast jump: the colour camera (sharper, rolling shutter) or a global-shutter camera (lower resolution, no motion skew, higher frame rate).
- **Test path:** stored clips → `pose.csv`; a stored `pose.csv` lets everything downstream run with no camera and without MediaPipe.

### V3 — Dashboard · 2–2.5 h

**Demo:** a browser page with the live camera picture and skeleton, a record button, the last jump as a clip with overlay, a strip of key frames, and the list of recorded jumps.

- **Files:** `app/main.py` (single entry point), `app/store.py` (jump history from `data/jumps/`), `app/dashboard/server.py`, `app/dashboard/static/index.html`, `app.js`, `style.css`, `vendor/uplot/`.
- **Libraries:** FastAPI, uvicorn, uPlot (vendored).
- **Test path:** `python -m app.main --source data/videos/<file>` drives the same page with no camera; `--replay data/jumps/<id>` shows a stored jump.

### V4 — Video metrics · 3–4 h

**Demo:** the system notices a jump by itself, saves it, and shows jump height, joint angles at takeoff, and arm-swing size and timing. Key frames (start, lowest point, takeoff, peak) are annotated with the angles; angle curves are plotted over time.

- **Files:** `app/analysis/video_events.py` (jump detection, takeoff and landing from the foot landmarks), `app/analysis/angles.py` (hip, knee, ankle, shoulder angles, smoothed angular velocities), `app/analysis/video_metrics.py` (flight time → jump height, hip- versus ankle-dominant, arm-swing amplitude and timing relative to takeoff, countermovement depth relative to body height), `app/analysis/quality.py`, dashboard additions.
- **Libraries:** NumPy, SciPy.
- **Known accuracy limit:** at 60 frames per second, one frame of timing error is about 2 cm at a 30 cm jump. A higher frame rate improves this directly.
- **Test path:** `pose.csv` fixtures from our own clips; a synthetic stick-figure jump with known angles and flight time must return those values within tolerance.

### V5 — First tip · 1–1.5 h

**Demo:** after each jump the dashboard shows exactly one tip, chosen by rules.

- **Files:** `app/coaching/rules.yaml`, `app/coaching/rules.py` (first matching rule wins, so there is always exactly one tip; a rule whose inputs are missing is skipped), `app/coaching/phrasing.py` (template sentences).
- **Rules at this stage (video only):** weak or late arm swing → arm-swing cue; ankle-dominant with little hip extension → hip thrust, RDL, hip-hinge cue; shallow countermovement → deeper, faster dip; implausible flight → "land with straight legs and repeat". Force-based rules switch on automatically when S2 delivers its metrics.
- **Thresholds** start from published reference values where we find them (cited in comments in `rules.yaml`) and are tuned on our own jumps. They are heuristics, and the README says so.
- **Test path:** a table test maps metric sets to expected tip IDs; replaying a stored jump always yields the same tip.

### Stretch for the video track

- Use the camera's depth to convert pixels to centimetres, giving a second jump-height measure from how far the hip actually rises.
- Clips from a phone through an upload page served by the laptop.

## 7. Sensor track (teammate, in parallel)

The teammate builds the belt unit and gets its data to the laptop. This section is the agreement between the two tracks.

### What the laptop needs from the belt unit

- About 100 samples per second, each with: a running sequence number, a timestamp from the device in microseconds, linear acceleration (x, y, z), gravity vector (x, y, z), orientation quaternion (w, x, y, z), and the sensor's calibration status.
- Sent over UDP on the shared Wi-Fi. The exact byte layout is free; the laptop gets a small decoder for whatever is sent. Sending the last two samples again in each packet makes single lost packets harmless.
- A recorded example file (CSV with those columns) as early as possible, even from the sensor lying on a table. With that file the laptop side can be built and tested before the belt unit is finished.

### Hardware notes for the belt unit

| BNO055 breakout (Boardoza) | Arduino Nano ESP32 |
|---|---|
| VCC | 3V3 |
| GND | GND |
| SDA | A4 (GPIO11) |
| SCL | A5 (GPIO12) |
| ADR | not connected; expected I2C address 0x28, to be checked with an I2C scan |

- Powerbank → USB-C of the Nano, with an inline on/off switch in that cable. The Nano's VIN pin is specified for 6–21 V, so 5 V must not go to VIN.
- Many powerbanks switch off at very low current. Test for 15 minutes.
- Sensor fixed rigidly to the belt at the sacrum, cables strain-relieved. A loose sensor is the biggest source of bad data.
- Network: a phone hotspot on 2.4 GHz for laptop and ESP32, because venue Wi-Fi may block device-to-device traffic and eduroam is impractical on the ESP32. Set up later.

### S1 — Sensor stream + jump height · firmware 3–4 h (teammate), laptop side 1.5–2 h

**Demo:** jump with the belt on; the laptop shows the jump height from flight time.

- **Files, laptop side:** `app/ingest/packet.py`, `app/ingest/udp_receiver.py`, `app/ingest/imu_recorder.py`, `app/analysis/vertical.py` (projection onto world vertical), `app/analysis/imu_events.py` (quiet → flight → landing), `app/analysis/flight.py` (h = g·t²/8), `tools/fake_device.py`.
- **How flight is detected:** total measured acceleration (linear + gravity) drops close to zero in free fall. Thresholds with hysteresis, plausible flight duration 0.15–1.0 s, interpolation between samples.
- **Test path without hardware:** a synthetic jump generator with known flight time, including a clipped landing peak and lost packets; `tools/fake_device.py` plays a jump over real UDP on localhost; later, recorded jumps.
- **Known accuracy limit:** at 100 samples per second, expect roughly ±1–2 cm; bent-knee landings add more.

### S2 — Force curve + RSImod · 3–4 h

**Demo:** force–time curve with coloured phases and tiles for peak force (N and × body weight), RFD, time to takeoff, RSImod, countermovement depth and pelvis tilt.

- **Files:** `app/analysis/phases.py`, `app/analysis/integrate.py` (from quiet standing to takeoff only), `app/analysis/imu_metrics.py`, dashboard additions, force rules in `rules.yaml`.
- **Rules switched on:** low relative peak force → max strength; high force but long time to takeoff or low RSImod → plyometrics/ballistic.
- **Test path:** a synthetic jump with a known force profile; replayed real jumps compared against stored results; a jump where the two height methods differ by more than 25 % must be flagged.
- **Limitation to state:** the sensor sits at the sacrum, not at the centre of mass, so the force curve is an estimate, not a force-plate measurement. The sensor clips at ±4 g, so only takeoff-side values are used.

## 8. Joining the tracks

### J1 — One timeline · 1–1.5 h

**Demo:** for one jump the dashboard shows the sensor's jump height and the video's jump height side by side, with sensor values written onto the key frames.

- **Files:** `app/analysis/sync.py` (aligns video and sensor on the takeoff event seen in both; flags a jump when the two flight times disagree).
- **Test path:** a stored jump that has both `pose.csv` and `imu.csv`.

### J2 — Voice · 2.5–3 h

**Demo:** after landing, the speaker says the jump height and the tip, in English.

- **Files:** `app/coaching/phrasing.py` (adds the LLM with a timeout and a two-sentence check), `app/coaching/tts.py` (ElevenLabs, disk cache, playback), `app/coaching/audio/` (pre-generated clip per tip), `scripts/pregenerate_audio.py`.
- **Libraries:** `elevenlabs`, `anthropic`, `sounddevice`, python-dotenv.
- **Latency plan:** the height is spoken at once from a template while the tip is being phrased.
- **Fallback chain:** LLM + live ElevenLabs → template sentence + live ElevenLabs → pre-generated ElevenLabs clip (no internet needed) → Windows built-in voice.
- **Test path:** replay gives the same tip every time; a `--mute` switch writes audio to a file; a test with the network disabled must still produce audio.
- Voice does not depend on the sensor. It can be built right after V5.

### J3 — Fusion, rehearsal, README · 2–3 h (Sunday morning)

- One recommendation from both sources: the rule order in `rules.yaml` is the fusion. Review it with real jumps from two or three people.
- Offline drill: disconnect the internet, run the demo, confirm the voice still speaks.
- Dress rehearsal of the 5-minute demo; backup video of a successful run (with consent of everyone in frame).
- README: credits, "real vs. faked", limitations, photos. `docs/DEMO.md`: demo script and table set-up checklist.

### Stretch

- Conversational voice coach with ElevenLabs Agents: the athlete asks follow-up questions hands-free, answered from the stored metrics and the rule-chosen tip. Aimed at the ElevenLabs award.
- Session summary across the last jumps, athlete profiles, progress over time.

## 9. Keeping the demo path safe

- Work happens on a branch per milestone; `main` only receives merges after the automated tests pass and one manual end-to-end run succeeds.
- Every finished milestone is tagged (`v2-demo`, `v4-demo`, …). If something breaks on Sunday, we go back to the last tag.
- One smoke command replays every recorded jump through the full pipeline and fails loudly if a result changes unexpectedly.

## 10. Risks and fallbacks

| Risk | Mitigation |
|---|---|
| OAK camera does not run on this laptop (driver, cable, library version) | Time-boxed in V0. The frame-source interface lets the laptop webcam or phone clips stand in at once. |
| Frame rate lower than hoped | Measure in V0. Options: lower resolution, the global-shutter cameras, or phone clips for analysis. |
| Skeleton tracking fails (lighting, loose clothing, people in the background) | Checked in V2 on the first clips. Fixed camera position, plain background, fitted clothing. |
| Motion blur or skew on fast limbs | Short exposure with good light; compare colour and global-shutter streams in V2. |
| Sensor track is late | Video track gives a full demo alone; sensor laptop side is built against a simulated device. |
| Venue Wi-Fi blocks device-to-device traffic | Phone hotspot on 2.4 GHz. |
| No internet at the demo | Voice fallback chain; pre-generated audio for every tip; nothing in the dashboard loads from a CDN. |
| Voice too slow | Height spoken immediately from a template; LLM timeout; faster model as a config switch. |
| A late change breaks the demo | Branch + tag policy, smoke command, feature freeze Sunday 11:00. |
| Rules are not validated | Said openly in pitch and README; thresholds visible in one file. |

## 11. Needed from Adrian

Now, for the video track:

1. **Camera model:** confirm it is a Luxonis OAK-D Lite (the label on the back or a photo is enough), and plug it into a USB 3 port.
2. **Permission to install** the Python packages (`depthai`, `mediapipe`, OpenCV, FastAPI and the rest) into a project-local environment.
3. **Tripod or fixed stand** for the camera, and a spot with a plain background.

Later:

4. **From the teammate:** what the belt unit sends (format), and a first recorded example file.
5. **API keys in `.env`:** `ELEVENLABS_API_KEY`, `ANTHROPIC_API_KEY`. Copy `.env.example` to `.env` and paste them there, not into the chat.
6. **Body mass** of the test athlete in kg (only needed for the force curve).
7. **Hotspot** name and password, when the belt unit is ready.
8. **Open decisions:** per-jump tip only, or additionally a gym recommendation after a few jumps; licence for the public repository (MIT suggested); teammates to add on GitHub.

Decided: the coach speaks English.

### Recording checklist

- Side view, camera on a tripod at hip height, about 3–4 m away, at a right angle to the athlete.
- Portrait orientation; the whole body in frame including fully raised hands at the top of the jump.
- Good light, plain background, nobody else in frame, fitted clothing.
- Stand still for 2 seconds, jump, land with straight legs, stand still again.
- Ask before filming anyone.

## 12. To verify during implementation (not yet confirmed)

- That the camera is an OAK-D Lite, which `depthai` version supports it on Windows with the pinned Python version, and whether a driver step is needed.
- The frame rates the camera really reaches over this laptop's USB port (published figures differ between sources).
- MediaPipe wheel availability for the pinned Python version on Windows, and its speed on this laptop.
- Current ElevenLabs SDK call for streaming PCM output and the best low-latency model.
- Measured end-to-end voice latency, which decides the LLM model setting.
- For the sensor track: board identifier for flashing, Boardoza pin order and I2C address, sign conventions of the BNO055 outputs.
