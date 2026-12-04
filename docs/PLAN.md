# Jumping Coach — Build Plan

Status: proposal, waiting for Adrian's go-ahead · written Fri 04.12.2026 · build freeze Sun 06.12.2026 12:00

Nothing in this plan is implemented yet. The milestone order follows the priorities in `CLAUDE.md`. Every milestone ends in something that can be demoed on its own, and `main` never leaves a demo-able state.

## 1. Principles

- **Demo path first.** After each milestone the full chain "jump → number/voice on the laptop" works. A later milestone may add to it, never break it.
- **Replay everywhere.** Every feature runs from files in `data/` with no hardware attached. The live path and the replay path share the same code after the ingest step.
- **Rules decide, the LLM only words.** `rules.yaml` picks exactly one tip from the metrics. The LLM receives that tip and a few numbers and returns at most two sentences. If it is slow or unreachable, a template sentence is used instead.
- **Video stays on the laptop.** The skeleton is extracted locally with MediaPipe. No video or image is sent to any API; only the chosen tip and a handful of numbers go to the LLM.
- **Honest output.** Each jump result carries quality flags (packet loss, clipping, mismatch between the two height methods). Low-confidence jumps are shown as such instead of producing a confident tip.

## 2. Architecture

```
 belt unit                       laptop (Surface Book 2, Windows)
+---------------------+  UDP    +----------------------------------------------------+
| BNO055 --I2C-- Nano |  100 Hz | ingest --> jump detector --> IMU metrics --+       |
| ESP32, powerbank,   | ------> |    |                                       v       |
| on/off switch       | hotspot |    +--> raw CSV per jump (data/)      rules.yaml   |
+---------------------+         |                                            |       |
                                | replay <-- data/                     exactly one   |
 phone camera                   |                                         tip        |
+---------------------+  file / |                                            |       |
| side view, tripod   | stream  | video --> pose (MediaPipe) --> angles -----+       |
+---------------------+ ------> |                                            v       |
                                |          phrasing (template | Claude) --> ElevenLabs
                                |                                           --> speaker
                                | dashboard in the browser (WebSocket, live)         |
                                +----------------------------------------------------+
```

One Python process on the laptop does ingest, analysis, coaching and serves the dashboard.

## 3. Laptop stack

| Concern | Choice | Why |
|---|---|---|
| Language, environment | Python 3.12, managed with `uv` and a lockfile | MediaPipe is best tested on 3.12 (3.13 is installed system-wide; `uv` fetches 3.12 itself). One command reproduces the setup on a second laptop. |
| UDP ingest | `asyncio` datagram endpoint (standard library) | No dependency. Shares the event loop with the web server, so there is one process and no inter-process plumbing. |
| Signal processing | NumPy + SciPy | Filtering, integration, peak finding. Fast enough for 100 Hz by a wide margin. |
| Dashboard | FastAPI + WebSocket, one static page (plain JavaScript + uPlot, vendored into the repo) | Smooth live curves at 100 Hz, no Node build step, works with no internet, and the phone can open the same server to upload a video. |
| Video | MediaPipe Pose Landmarker + OpenCV; ffmpeg (already installed) for phone formats | Runs locally on CPU, costs nothing per jump, no video leaves the laptop. |
| Rules | `rules.yaml` + a small engine (PyYAML) | Readable by non-programmers, deterministic, testable as a table. |
| Phrasing | Claude API through the official `anthropic` SDK, template fallback | The LLM only words the chosen tip. Model set in one config value: default `claude-opus-5-5` at low effort; `claude-haiku-5-5` is the faster option if measured latency is too high for live voice (Adrian decides). |
| Speech | ElevenLabs SDK (low-latency Flash model) → PCM → `sounddevice` → Hama USB speaker | Playback needs no external player. Every generated clip is cached on disk, which doubles as the offline fallback. |
| Firmware toolchain | `arduino-cli` + Arduino ESP32 core + Adafruit BNO055 library | Compiles and flashes from the terminal, so the whole build is scripted and repeatable. |
| Tests | pytest, a synthetic jump generator, recorded jumps | Replay without hardware; recorded jumps become regression fixtures. |

## 4. Data contract (what makes replay possible)

```
data/
  jumps/<YYYYMMDD-HHMMSS>_<nnn>/
    imu.csv        raw samples around the jump (about 3 s before to 2 s after)   committed
    meta.json      athlete label, body mass, firmware version, loss stats, notes committed
    pose.csv       skeleton landmarks per video frame (from M4)                  committed
    result.json    metrics, quality flags, chosen tip, spoken text               committed
    video.mp4      original clip                                                 local only (git-ignored)
  videos/          drop zone for phone videos                                    local only (git-ignored)
  sessions/        optional continuous stream logs                               local only (git-ignored)
```

`imu.csv` columns: `seq, t_us, t_host_s, lin_x, lin_y, lin_z, grav_x, grav_y, grav_z, qw, qx, qy, qz, acc_x, acc_y, acc_z, gyr_x, gyr_y, gyr_z, cal_sys, cal_gyr, cal_acc, cal_mag, flags`.

Raw videos are not committed because they are large and show people. A video is added to the repo only deliberately and only with the filmed person's consent.

## 5. Hardware

### Wiring (to be confirmed against the board silkscreen)

| BNO055 breakout (Boardoza) | Arduino Nano ESP32 |
|---|---|
| VCC | 3V3 |
| GND | GND |
| SDA | A4 (GPIO11) |
| SCL | A5 (GPIO12) |
| ADR | not connected; expected I2C address 0x28, checked with an I2C scan in M0 |

- **Power and switch.** Powerbank → USB-C of the Nano, with an inline USB on/off switch in that cable. The Nano's VIN pin is specified for 6–21 V, so 5 V from the powerbank must not go to VIN.
- **Powerbank auto-off.** Many powerbanks switch off below roughly 50–100 mA. The Nano with Wi-Fi active is close to that limit. Test for 15 minutes in M1; if it cuts out, use a powerbank with a low-current mode.
- **Mounting.** Sensor fixed rigidly to the belt at the sacrum (any orientation, the software finds vertical from the gravity vector). Cables strain-relieved, nothing dangling. A loose sensor is the single biggest source of bad data.
- **Status LED.** The Nano's on-board RGB LED shows the state: no sensor / connecting / streaming / calibrating.

### Firmware behaviour

- BNO055 in NDOF mode (as specified), mode kept in one constant so IMU mode (no magnetometer) can be tried: only the vertical direction matters here, and the magnetometer adds calibration effort and is disturbed indoors.
- A 10 ms timer tick reads one contiguous register block per sample (raw acceleration, gyro, quaternion, linear acceleration, gravity, calibration status) and timestamps it with `micros()`.
- **Packet format v1** (binary, little-endian, one UDP datagram per tick): header (magic, version, device id) + the newest sample **plus the two previous samples**. A lost datagram is therefore invisible unless three in a row are lost. Each sample: `seq` (u32), `t_us` (u32), linear acceleration, gravity, raw acceleration, gyro (3 × i16 each), quaternion (4 × i16), calibration byte, flags byte (I2C error, near-clipping).
- **Finding the laptop.** The device broadcasts a small "hello" once per second; the laptop app answers; from then on the device sends directly to the laptop's address. No IP address has to be typed anywhere. Fallback: a fixed address in `secrets.h`.
- Wi-Fi power saving off (lower latency, fewer stalls), automatic reconnect, hotspot credentials in a git-ignored `secrets.h`.

## 6. Milestones

Time estimates are working time with the hardware on the table and are rough; hardware bring-up is the largest uncertainty.

### M0 — Workspace and toolchain · 0.5–1 h (mostly downloads)

- Already done in this step: repository, `CLAUDE.md`, this plan, README skeleton, `.gitignore`, `.env.example`.
- After go-ahead: install `arduino-cli`, the Arduino ESP32 board core and the BNO055 libraries; create the Python 3.12 environment with `uv`.
- Bench check: an I2C scan sketch finds the BNO055 and reads its chip ID.
- **Done when** the board can be flashed from the terminal and the sensor answers.

### M1 — Stable IMU stream + jump height (priority 1) · 3–4 h

**Demo:** the athlete jumps; within about a second the laptop shows the jump height. Stream rate and packet loss are visible.

- **Files, firmware:** `firmware/jumping_coach/jumping_coach.ino`, `config.h`, `secrets.example.h` (`secrets.h` is git-ignored), `firmware/README.md` (wiring, flashing, LED codes).
- **Files, app:** `pyproject.toml`, `app/config.py`, `app/ingest/packet.py` (decode), `app/ingest/udp_receiver.py` (receive, de-duplicate, loss statistics, answer "hello"), `app/ingest/recorder.py` (ring buffer, per-jump CSV), `app/ingest/replay.py`, `app/analysis/vertical.py` (projection onto world vertical), `app/analysis/jump_detector.py` (quiet → flight → landing), `app/analysis/flight.py` (h = g·t²/8), `app/cli.py` (`live` and `replay` commands), `tools/fake_device.py` (sends the real packet format over UDP from a file or a synthetic jump), `tests/`.
- **Libraries:** Arduino ESP32 core (WiFi, WiFiUDP, Wire), Adafruit BNO055, Adafruit Unified Sensor; Python standard library, NumPy, SciPy, pytest.
- **How flight is detected:** total measured acceleration (linear + gravity) drops close to zero in free fall. That signal does not depend on the sensor's fusion algorithm. Thresholds with hysteresis, plausible flight duration 0.15–1.0 s, and interpolation between samples so timing is finer than the 10 ms sample spacing.
- **Test path without hardware:**
  1. A synthetic CMJ generator with known flight time, including a clipped landing peak, lost packets and duplicated samples. The pipeline must recover the height within ±1 cm.
  2. `tools/fake_device.py` plays a jump over real UDP on localhost, including the "hello" handshake, so the whole laptop path is exercised.
  3. From the first real session on: `python -m app.cli replay data/jumps/<id>`; recorded jumps become regression tests.
- **Acceptance with hardware:** 10 minutes of streaming at 100 ± 2 Hz with under 1 % effective loss; at rest the vertical acceleration reads about zero; five jumps roughly agree with a reference (flight time counted from a phone slow-motion clip).
- **Known accuracy limit:** at 100 Hz, 10 ms of timing error is about 1.2 cm at a 30 cm jump. Expect roughly ±1–2 cm; bent-knee landings add more (instruction: land with straight legs).

### M1b — Dashboard shell · 1–1.5 h

**Demo:** a browser page with the jump height in large type, a live vertical-acceleration trace, connection and calibration status, and a list of jumps.

- **Files:** `app/main.py` (single entry point: ingest + analysis + dashboard), `app/store.py` (jump history from `data/jumps/`), `app/dashboard/server.py`, `app/dashboard/static/index.html`, `app.js`, `style.css`, `vendor/uplot/`.
- **Libraries:** FastAPI, uvicorn, uPlot (vendored).
- **Test path:** `python -m app.main --replay data/jumps/<id>` drives the same page with no hardware.

### M2 — Voice feedback (priority 2) · 2.5–3 h

**Demo:** after landing, the speaker says the jump height and one tip.

- **Files:** `app/coaching/rules.yaml`, `app/coaching/rules.py` (engine: first matching rule wins, so there is always exactly one tip; a rule whose inputs are missing is skipped), `app/coaching/phrasing.py` (templates + LLM with a timeout and a "max two sentences" check), `app/coaching/tts.py` (ElevenLabs, disk cache, playback), `app/coaching/audio/` (pre-generated clip per tip), `scripts/pregenerate_audio.py`.
- **Libraries:** `elevenlabs`, `anthropic`, `sounddevice`, PyYAML, python-dotenv.
- **Rules available at this stage:** only what M1 measures (height versus the athlete's best and last jump, implausible flight → "land with straight legs and repeat"). Rules for force, countermovement and video switch on automatically when M3 and M4 deliver their metrics.
- **Latency plan:** the jump height is spoken immediately from a template while the tip is being phrased. Target: first word under 1.5 s after landing, tip under 4 s.
- **Fallback chain:** LLM + live ElevenLabs → template sentence + live ElevenLabs → pre-generated ElevenLabs clip for that tip (no internet needed) → Windows built-in voice as last resort.
- **Test path:** replaying a jump yields the same tip and the same sentence source every time; a `--mute` switch writes the audio to a file instead of the speaker; a table test maps metric sets to expected tip IDs; a test with the network disabled must still produce audio.

### M3 — Force curve + RSImod (priority 3) · 3–4 h

**Demo:** the dashboard shows the force–time curve with coloured phases and tiles for peak force (N and × body weight), RFD, time to takeoff, RSImod, countermovement depth and pelvis tilt. Tips now react to force and timing.

- **Files:** `app/analysis/phases.py` (quiet standing → unweighting → braking → propulsion → takeoff → flight → landing), `app/analysis/integrate.py` (velocity and displacement from quiet standing to takeoff only, offset removed from the quiet window), `app/analysis/metrics.py`, `app/analysis/quality.py` (flags), dashboard additions (force chart, tiles, body-mass input, history table), new rules in `rules.yaml`.
- **Libraries:** NumPy, SciPy (no new ones).
- **Metrics:** F = m·(a_vert + g); peak force absolute and relative; RFD; time to takeoff; RSImod = height / time to takeoff; takeoff-velocity height h = v²/2g as cross-check; countermovement depth; pelvis tilt at takeoff relative to quiet standing.
- **Rules switched on:** low relative peak force → max strength; high force but long time to takeoff or low RSImod → plyometrics/ballistic; shallow countermovement → deeper, faster dip. Thresholds start from published CMJ reference values where we find them (cited in comments in `rules.yaml`) and are tuned on our own jumps. They are heuristics, and the README says so.
- **Test path:** a synthetic jump with a known force profile must return the known metrics within tolerance; replayed real jumps are compared against stored `result.json` files; a jump where the two height methods differ by more than 25 % must be flagged low-confidence.
- **Limitation to state:** the sensor sits at the sacrum, not at the centre of mass. Arm swing and trunk motion move the centre of mass relative to the sensor, so the force curve is an estimate, not a force-plate measurement.

### M4 — Video: joint angles + arm swing (priority 4) · 5–6 h

**Demo:** the dashboard shows the clip with the skeleton drawn over it, a strip of key frames (start, lowest point, takeoff, peak) annotated with joint angles and the IMU values at the same instant, and angle curves. Tips can now be about arms and hips.

- **M4.0 Skeleton spike · about 1 h · can be pulled forward as soon as test videos are in `data/videos/`.** One command turns a clip into `pose.csv`, a preview clip with the skeleton overlay and a contact sheet of key frames. Purpose: see early how good the skeleton is under venue lighting and from our camera position, before building on it.
- **Files:** `app/analysis/pose.py` (MediaPipe extraction, real frame timestamps), `app/analysis/angles.py` (hip, knee, ankle, shoulder angles and smoothed angular velocities), `app/analysis/video_events.py` (takeoff and landing from foot landmarks), `app/analysis/sync.py` (aligns video and IMU on takeoff; compares the two flight times), `app/analysis/video_metrics.py` (hip- versus ankle-dominant, arm-swing amplitude and timing relative to takeoff), `app/ingest/video_inbox.py`, dashboard additions (player with overlay, key-frame strip, angle chart), new rules.
- **Libraries:** `mediapipe`, `opencv-python`, ffmpeg.
- **Getting the video to the laptop**, in build order:
  1. Folder drop: any clip placed in `data/videos/` is picked up. Used for development and replay.
  2. Phone upload page served by the laptop: open the page on the phone, tap record, the clip uploads over the hotspot. No app to install.
  3. Fallback: laptop or USB camera with a rolling buffer; the IMU's jump event automatically cuts out the right seconds. Fully hands-off, lower frame rate.
- **Recording format:** normal 1080p at 60 fps is the default. Slow motion is optional: the files are large and some phones re-time them on export, so the app reads the real frame timestamps instead of trusting the nominal frame rate.
- **Spoken tip with video:** the jump height is spoken at once. In "IMU + video" mode the tip waits for the video analysis; if no video arrives within 20 s, the IMU-only tip is spoken.
- **Test path:** `pose.csv` files in `data/jumps/` let angles, events, sync and rules be tested without video or MediaPipe; a stick-figure rendering from `pose.csv` lets the dashboard replay a jump even when the original clip is not on the machine.

### M5 — Fusion, hardening, pitch · 2–3 h (Sunday morning)

- One recommendation from both sources: the rule order in `rules.yaml` is the fusion. Review it once with real jumps from two or three people.
- Offline drill: disconnect the internet, run the demo, confirm the voice still speaks.
- Full dress rehearsal of the 5-minute demo; record a backup video of a successful run (with consent of everyone in frame).
- README: credits, "real vs. faked", limitations, wiring photo. `docs/DEMO.md`: demo script and a checklist for setup at the table.
- Feature freeze Sunday 11:00; only fixes until the build freeze at 12:00.

### M6 — Stretch, only if everything above is solid

- Conversational voice coach with ElevenLabs Agents: the athlete asks follow-up questions hands-free ("why?", "what should I train?"), answered from the stored metrics and the rule-chosen tip. Aimed at the ElevenLabs award.
- Session summary across the last jumps, athlete profiles, progress over time.

## 7. Schedule

| When | Target |
|---|---|
| Fri 04.12 | M0, M1, M1b: first real jumps recorded and in `data/` |
| Sat 05.12 morning | M2: the device talks |
| Sat 05.12 midday–afternoon | M3: force curve and RSImod |
| Sat 05.12 late afternoon–evening | M4: video |
| Sun 06.12 until 11:00 | M5: fusion, rehearsal, README |
| Sun 06.12 11:00–12:00 | Fixes only, then build freeze |

Total estimate 17–22 hours of work. **Cut lines if time runs short:** M4 shrinks to "skeleton overlay + arm-swing rule only"; if M4 is at risk altogether, the demo ships as IMU + voice + force curve, which is already a complete Track 03 device. M6 is dropped first.

## 8. Keeping the demo path safe

- Work happens on a branch per milestone; `main` only receives merges after the automated tests pass and one manual end-to-end run (replay, and live when the hardware is at hand) succeeds.
- Every finished milestone is tagged (`m1-demo`, `m2-demo`, …). If something breaks on Sunday, we go back to the last tag.
- One smoke command replays every recorded jump through the full pipeline and fails loudly if any result changes unexpectedly.

## 9. Risks and fallbacks

| Risk | Mitigation |
|---|---|
| Venue Wi-Fi blocks device-to-device traffic | Phone hotspot on 2.4 GHz for laptop and ESP32 (also provides internet). Not the laptop's own hotspot: with one Wi-Fi radio it can end up on 5 GHz, which the ESP32 cannot see. |
| Packet loss on a crowded 2.4 GHz band | Three samples per datagram, sequence numbers, loss shown on the dashboard. Emergency fallback: stream over the USB cable. |
| BNO055 clips at ±4 g | Only takeoff-side metrics are used; clipping before takeoff raises a flag. |
| BNO055 I2C quirks (clock stretching) on ESP32 | Single block read per sample, bus timeout, retry, error counter in the packet flags. |
| Powerbank switches off at low current | 15-minute test in M1; second powerbank as spare. |
| Sensor wobbles on the belt | Rigid mount; quality flag when flight-phase acceleration is noisy. |
| No internet at the demo | Fallback chain in M2; pre-generated audio for every tip; nothing in the dashboard loads from a CDN. |
| Voice too slow | Height spoken immediately from a template; LLM timeout; faster model as a config switch. |
| Video transfer too slow or fiddly | Three ingest paths (folder, phone upload page, laptop camera); 60 fps instead of slow motion by default. |
| Pose tracking fails (lighting, loose clothing, people in the background) | M4.0 spike early; fixed camera position, plain background, fitted clothing; the system degrades to IMU-only tips. |
| A late change breaks the demo | Branch + tag policy, smoke command, feature freeze at 11:00. |
| Rules are not validated | Said openly in pitch and README; thresholds visible in one file. |

## 10. Needed from Adrian

1. **Hotspot:** which phone hosts it, network name and password (2.4 GHz; on an iPhone "Maximise Compatibility" on). Use a throwaway password for the weekend.
2. **API keys in `.env`:** `ELEVENLABS_API_KEY` (and a preferred voice, if any), `ANTHROPIC_API_KEY`. Copy `.env.example` to `.env` and paste the keys there, not into the chat.
3. **Body mass** of the test athlete in kg, as worn during the jump.
4. **Wiring:** confirm the table in section 5 against the board's printed labels (a photo of the wired board is enough), where the on/off switch sits, and which powerbank is used.
5. **Phone:** model, and whether a tripod or a fixed stand is available.
6. **Test videos** in `data/videos/` for the skeleton spike (see recording checklist below).
7. **Decisions:** spoken language of the coach (English by default); per-jump tip only, or additionally a gym recommendation after a few jumps; licence for the public repository (MIT suggested); teammates to add on GitHub.
8. **Permission to install** `arduino-cli`, the ESP32 board package (a large download, best started early) and the Python packages.

### Recording checklist for test videos

- Side view, camera on a tripod at hip height, about 3–4 m away, at a right angle to the athlete.
- Portrait orientation; the whole body in frame including fully raised hands at the top of the jump.
- 1080p at 60 fps, good light, plain background, nobody else in frame, fitted clothing.
- Stand still for 2 seconds, jump, land with straight legs, stand still again.
- Ask before filming anyone.

## 11. To verify during implementation (not yet confirmed)

- The exact board identifier for `arduino-cli` and that flashing over USB works on this laptop without extra drivers.
- Boardoza header pin order and the I2C address (single retailer source so far).
- Sign conventions of the BNO055 linear-acceleration and gravity outputs, checked on the bench before any metric is trusted.
- MediaPipe wheel availability for the pinned Python version on Windows.
- Current ElevenLabs SDK call for streaming PCM output and the best low-latency model.
- Measured end-to-end voice latency on the hotspot, which decides the LLM model setting.
- Whether NDOF or IMU mode gives the cleaner vertical signal on the belt.
