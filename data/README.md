# data/

Recorded jumps, so every feature can be tested without hardware.

| Path | Content | In git |
|---|---|---|
| `athletes.json` | Athlete profiles: name, body height, tape-measured standing reach, latest calibration | yes |
| `jumps/<YYYYMMDD-HHMMSS>_<nnn>/meta.json` | Athlete at the time of the recording, camera streams, how the clip was made | yes |
| `jumps/<...>/frames_<stream>.csv` | Time stamp of every picture | yes |
| `jumps/<...>/pose_<stream>.csv` | Skeleton landmarks per picture | yes |
| `jumps/<...>/detail_<stream>.json` | Top of the head and fingertips in the pictures that matter | yes |
| `jumps/<...>/result.json`, `series.json` | The two jump heights, joint angles, curves, quality remarks | yes |
| `jumps/<...>/video_<stream>.mp4`, `key_*.jpg` | Clip and key pictures | no (local only) |
| `videos/` | Uploads while they are imported | no (local only) |

Raw videos are not committed: they are large and show people. Add one deliberately only with the filmed person's consent.

## Recording a test video

- Side view, camera on a tripod at hip height, about 3–4 m away, at a right angle to the athlete.
- Portrait orientation; the whole body in frame including fully raised hands at the top of the jump.
- 1080p at 60 fps, good light, plain background, nobody else in frame, fitted clothing.
- Stand still for 2 seconds, jump, land with straight legs, stand still again.
- Ask before filming anyone.
