# Copy-paste prompt for the Flutter implementation agent

Implement the Android/Flutter client for the SMOLEs firmware protocol in this repository. Do not invent protocol fields, rename UUIDs, or silently reinterpret raw values. Use the exact contract below.

## BLE contract

Connect to device name `SMOLEsDevice-0001` and service UUID `ab0828b1-198e-4351-b779-901fa0e0371e`.

- Write newline-delimited UTF-8 JSON to RX `4ac8a682-9736-4e5d-932b-e9b31405049c`.
- Subscribe to notifications from TX `0972EF8C-7613-4075-AD52-756F33D4DA91`.
- Request a larger Android MTU, but work at the minimum negotiated MTU.
- Never decode every notification as text: TX carries both JSON response lines and binary chunks.

## Binary frame parser

A complete DATA frame is exactly 74 bytes, packed little-endian:

| Offset | Size | Field |
| ---: | ---: | --- |
| 0 | 2 | magic `0x534D` (`4D 53`) |
| 2 | 1 | version `1` |
| 3 | 1 | type `1` |
| 4 | 1 | flags: bit 0 IMU unavailable, bit 1 RTC unavailable |
| 5 | 1 | reserved, zero |
| 6 | 4 | sequence uint32 |
| 10 | 8 | monotonic_us uint64 from ESP32 micros() |
| 18 | 8 | rtc_unix_ms uint64 UTC Unix milliseconds, or zero if unavailable |
| 26 | 32 | 16 signed int16 raw pressure ADC counts |
| 58 | 2 | raw accel x |
| 60 | 2 | raw accel y |
| 62 | 2 | raw accel z |
| 64 | 2 | raw gyro x |
| 66 | 2 | raw gyro y |
| 68 | 2 | raw gyro z |
| 70 | 2 | raw IMU temperature |
| 72 | 2 | CRC-16-CCITT |

CRC is over bytes 0 through 71, polynomial `0x1021`, initial `0xFFFF`, non-reflected, final XOR zero. If the IMU flag is set, every IMU field is sentinel `0x7FFF`. If the RTC flag is set, RTC is zero.

Each notification is a chunk with this exact little-endian header:

| Offset | Size | Field |
| ---: | ---: | --- |
| 0 | 2 | magic `0x4348` (`48 43`) |
| 2 | 1 | version `1` |
| 3 | 1 | type `2` |
| 4 | 4 | DATA frame sequence |
| 8 | 2 | zero-based chunk index |
| 10 | 2 | total chunk count |
| 12 | 0..8 | DATA frame payload bytes |

The current firmware emits 10 chunks for one frame, each no larger than 20 bytes. Reassemble by frame sequence. Reject inconsistent counts, duplicate indexes with different data, invalid headers, missing chunks, invalid frame fields, and CRC failures. Handle out-of-order chunks and discard stale incomplete frames after a bounded timeout. Preserve raw bytes for later export.

## JSON commands

Send one JSON object followed by `\n`; parse one response object per newline. Every request has an `id` and `cmd`.

```json
{"id":"r1","cmd":"start_recording"}
{"id":"r2","cmd":"stop_recording"}
{"id":"s1","cmd":"get_status"}
{"id":"l1","cmd":"set_led","color":"blue","mode":"blink","period_ms":250}
{"id":"l2","cmd":"set_led","color":"all","mode":"off"}
{"id":"b1","cmd":"buzzer","low_hz":440,"high_hz":880,"duration_ms":150}
{"id":"t1","cmd":"get_time"}
{"id":"t2","cmd":"set_time","unix_ms":1762060800000}
{"id":"t3","cmd":"sync_time","phone_unix_ms":1762060800000}
```

Recording commands are idempotent. Starting resets the frame sequence to zero. DATA is sent only while recording and connected. `set_led` colors are only `green`, `blue`, `red`, `all`; modes are `off`, `on`, `blink`; blink `period_ms` is 50..10000. `buzzer` frequencies are 0..10000 Hz, at least one is nonzero, and duration is 1..5000 ms. Time values are UTC Unix milliseconds from 2000 through 2100.

Successful responses have `{"id":...,"ok":true}`. Errors have this shape:

```json
{"id":"l3","ok":false,"error":{"code":"invalid_led_color","message":"..."}}
```

`get_status` includes `status.recording`, `status.connected`, `status.imu_available`, and `status.rtc_available`. `get_time` includes `unix_ms`.

## Time and drift strategy

Use `get_time` after connection and record phone send/receive monotonic timestamps. Estimate round-trip delay and retain the lowest-delay sample. Call `sync_time` with the phone UTC Unix milliseconds at the chosen request instant, repeat several times, and resynchronize after reconnect and periodically during long recordings. Use firmware `monotonic_us` plus sequence for sample ordering and drift. RTC is a wall-clock reference, not the sample clock. Do not add fields to the binary frame or assume a timezone other than UTC.

## UI requirements

Build a clear connection screen showing scan, exact-device filtering, connect/disconnect, discovery errors, negotiated MTU, and reconnect state. Provide a recording control that shows stopped/recording state, elapsed duration, frame count, dropped/incomplete chunk count, CRC failures, and sensor availability. Provide LED override controls for four colors and off/on/blink plus period validation. Provide buzzer controls for low frequency, high frequency, duration, validation, and an explicit send action. Provide time synchronization status, last sync delay/offset estimate, and RTC availability. Keep controls disabled or visibly unavailable when disconnected.

Store complete raw frames safely during background recording. Include session metadata, sequence, raw frame bytes, receipt timestamp, and parser counters. Offer decoded export without losing the raw frame. Avoid unbounded buffers and handle reconnects by clearing or explicitly finalizing incomplete frames.

## Tests

Add unit tests for every little-endian frame offset, CRC vectors, invalid magic/version/type, all flags and sentinels, chunk reassembly in order and out of order, duplicate and missing chunks, inconsistent counts, stale-frame timeout, and mixed JSON/binary notifications. Add command serialization tests for every example and validation/error path. Add integration tests for scan/filter, discovery, notification subscription, reconnect, MTU fallback, start/stop recording, LED override, buzzer, RTC sync, background storage, and export. Use fake notifications; do not require hardware for parser tests.

Do not invent protocol fields, do not treat pressure values as calibrated units, do not treat MPU fields as scaled physical units, and do not assume the old GPIO34/GPIO35 LED notes are current. Refer to `ANDROID_FLUTTER_INTERFACE.md` for the same contract and implementation status.
