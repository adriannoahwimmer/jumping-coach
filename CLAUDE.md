# Jumping Coach — KA:IGNITE 2026

## Language
- Code, comments, README, docs, slides, UI: English.
- Explanations and questions to me (Adrian): German.

## Event
- KA:IGNITE hardware hackathon, KIT nova Karlsruhe, 04.–06.12.2026. Track 03 "Personal Companion": a physical device built here that senses and responds. No software-only projects.
- Rules: real hardware; built this weekend; declare own hardware; credit reused code/models/tech; be honest about what is real vs. faked; off switch, nothing loose; ask before filming anyone.
- Judging: relevance, interaction & usefulness, functionality, creativity, execution.
- Build freeze Sun 06.12 12:00. Demos 13:30–15:00, 5 min + Q&A. Awards 16:00.
- Separate ElevenLabs award (best project built with ElevenLabs).

## Product
Jumping Coach analyses a countermovement jump (CMJ) and tells the athlete how to jump higher:
1. Technique cue: more arms, more hips, deeper/faster countermovement.
2. Next gym session: max strength vs. plyometrics/ballistic work.
It fuses hip-IMU kinetics (how much force, how fast) with video kinematics (which joints drive the jump, arm swing) into one recommendation.

## Hardware
- Arduino Nano ESP32 + Boardoza BNO055 9-axis IMU via I2C (3V3, GND, SDA, SCL), belt-mounted at the sacrum, powered by a powerbank. Needs a physical on/off switch and secured cabling.
- Phone camera (slow motion), side view.
- surface 2 book as hup, hier der computer (suggested stack: Python); Hama USB speaker.

## Pipeline
1. Firmware (firmware/): BNO055 in NDOF mode at ~100 Hz: linear acceleration, gravity vector, quaternion, timestamp (micros), calibration status. Send via UDP (or WebSocket) to the laptop with sequence numbers.
2. Ingest (app/): receive, buffer, log every jump raw to data/ (CSV) for replay.
3. Phase detection: quiet standing → unweighting/countermovement → braking → propulsion → takeoff → flight (~0 g) → landing.
4. IMU metrics:
   - Vertical = linear accel projected onto world vertical (quaternion/gravity vector), NOT sensor z.
   - Jump height from flight time: h = g·t²/8 (primary).
   - Takeoff velocity by integrating vertical accel from quiet standing (v=0) to takeoff: h = v²/2g (cross-check).
   - Force F = m·(a_vert + g), body mass entered in UI → force-time curve, peak force (also relative to body mass), RFD, time to takeoff.
   - RSImod = jump height / time to takeoff.
   - Countermovement depth (double integration over CM phase), pelvis tilt at takeoff.

bin ich mir noch ncihts sicher, aber halt irgendwie die input der sensoren müssen mirveratebitetet werden und es soll sprachfeedback live mit elevenlabs geben das auf den mikrophonen ausgespielt wird
5. Video (MediaPipe Pose, side view): hip, knee, ankle angles at takeoff and their extension velocities → hip- vs. ankle-dominant. Shoulder angle / wrist trajectory → arm swing amplitude and timing relative to takeoff.
idealderweise können wir live video mit dem handy machen und da dir feedback geben und du kannst das dann live verartbetien oder wir geben dir hochgealdene sensoren und das video . etc. irgendwie so
und dann extrahierst du aus dem video das skelet des atheltehns und wir arbeiten damit weiter um zu sparen
6. Sync IMU ↔ video via the takeoff event visible in both.
7. Coaching: deterministic rules map metrics → exactly one tip, rules in one readable config file (rules.yaml). Examples:
   - high relative peak force but long time to takeoff / low RSImod → plyometrics/ballistic
   - low relative peak force → max strength (squat, hip thrust)
   - ankle-dominant, little hip extension → hip thrust, RDL, hip-hinge cue
   - weak or late arm swing → arm-swing technique cue
   - shallow countermovement → deeper, faster dip
   The LLM only phrases the chosen tip in ≤2 sentences; it never chooses it. TTS via ElevenLabs → speaker.
dass können wir vielelciht auch soäter per api von claude machen und dann den text an elenlavs schcikenetc. irgendwie so 
8. Dashboard: live jump height, force-time curve, joint angles, last tip, jump history.
idealerweise habe ich das video mit dem exterahierten skelet und dann dann paar frames davon und dann da schön eingezeichent die sensordarten uwas die so sagen etc. s

## Priorities
1. Stable IMU stream + jump height
2. Voice feedback
3. Force curve + RSImod
4. Video joint angles + arm swing
The demo must work end to end at every stage. Nothing gets merged that breaks the demo path.

## Known limitations & risks (state openly in pitch and README)
- Recommendations are rule-based, not scientifically validated.
- BNO055 accel range is fixed at ±4 g in fusion modes → landing peaks clip; use takeoff metrics only.
- Flight-time method overestimates with bent-knee landings → instruct: land with straight legs.
- Integration drift → integrate only from quiet standing to takeoff.
- Hip IMU cannot see the arms; arm analysis comes from video only.
- Venue Wi-Fi (KA-Wlan/eduroam) may block device-to-device traffic, eduroam impractical on ESP32 → use laptop or phone hotspot.
- Internet dependency (LLM, ElevenLabs) → offline fallback: template sentences + pre-generated audio per tip, or local TTS.
- Video latency (slow-mo file transfer) → define demo flow early; fallback: phone stream or laptop webcam.

## Working mode
- I do not read or write code myself. Work Research → Plan → Implement; show the plan before implementing.
- Commit every working milestone.
- Replay mode: every feature testable from recorded data/ without hardware.
- README keeps a credits list (libraries, models, APIs) and a "real vs. faked" section.

## Repo layout
firmware/ · app/ (ingest, analysis, coaching, dashboard) · data/ · docs/
