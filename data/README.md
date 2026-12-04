# data/

Recorded jumps, so every feature can be tested without hardware.

| Path | Content | In git |
|---|---|---|
| `jumps/<YYYYMMDD-HHMMSS>_<nnn>/imu.csv` | Raw IMU samples around one jump | yes |
| `jumps/<...>/meta.json` | Athlete label, body mass, firmware version, notes | yes |
| `jumps/<...>/pose.csv` | Skeleton landmarks per video frame | yes |
| `jumps/<...>/result.json` | Metrics, quality flags, chosen tip | yes |
| `jumps/<...>/video.mp4` | Original clip | no (local only) |
| `videos/` | Drop zone for phone videos | no (local only) |
| `sessions/` | Continuous stream logs | no (local only) |

Raw videos are not committed: they are large and show people. Add one deliberately only with the filmed person's consent.

## Recording a test video

- Side view, camera on a tripod at hip height, about 3–4 m away, at a right angle to the athlete.
- Portrait orientation; the whole body in frame including fully raised hands at the top of the jump.
- 1080p at 60 fps, good light, plain background, nobody else in frame, fitted clothing.
- Stand still for 2 seconds, jump, land with straight legs, stand still again.
- Ask before filming anyone.
