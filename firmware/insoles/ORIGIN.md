# Where this folder comes from

This folder is an unchanged copy of the firmware repository of the "SMOLEs" pressure insoles:

- Source: https://github.com/AlexYcode/smoles_firmware
- Commit: 3a712c3 ("docs: Update sensor channel mapping and hardware pinning details", 05.12.2026)
- Author: Alex (AlexYcode). Copied on 05.12.2026 with his permission; the repository has no licence file.

The insoles are **brought hardware**, built before KA:IGNITE 2026. Nothing in this folder was written at the event.
Only this file was added. The Jumping Coach reads the insoles' data format and sensor layout from here
(see `app/ingest/insole_layout.yaml`); the firmware itself is not modified.
