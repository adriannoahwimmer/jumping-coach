# SMOLEs Android/Flutter interface

Status labels in this document are important:

- **Implemented** means present in the firmware in this repository.
- **Future** means an application or hardware decision remains.

## Firmware changes, 2026-11-15

- Separate PlatformIO `left` and `right` builds advertise the foot name and
  return `status.foot`. `esp32dev` remains a right-foot build. Both streams
  use the same protocol and channel order; the app must identify their source.
- GPIO2 now drives the active-low pressure MUX enable. The MUX is disabled
  between scans and during inactivity. Unconditional MUX serial debug prints
  were removed.
- After 30 seconds without detected IMU motion, pressure scanning and DATA
  notifications pause and LEDs/buzzers are silenced. A connected BLE client
  remains available for commands. While disconnected, Bluetooth is disabled,
  the IMU enters 5 Hz accelerometer-only mode, and the ESP32 light-sleeps
  between 500 ms timer wakeups. Movement restores operation/advertising.
  The RTC remains powered. This is periodic motion polling, not interrupt wake.
- Missing/unreadable IMU data keeps pressure scanning enabled. A board removed
  from its sensor PCB can therefore blink blue indefinitely and transmit IMU
  unavailable sentinels. That is not a valid combined-sensor benchmark.
- Added opt-in `set_sampling` rate/settling controls and a dual-device BLE
  benchmark. Default acquisition delays and the 74-byte binary format remain
  unchanged. The accepted 0..500 rate range is not a measured capability claim.
- JSON responses are now split into notification values of at most 20 bytes;
  accumulate bytes until newline. A TX mutex prevents DATA and JSON calls
  from overwriting the shared characteristic value during transmission.
- Added opt-in `set_transport` mode `frame`: one complete 74-byte DATA frame
  per notification at negotiated MTU >=77. Default `chunks` mode remains
  compatible with existing clients. The benchmark supports both formats and
  `--transport frame`; new firmware must be flashed before using this option.

The earlier approximately 22 Hz statement was incorrect: it considered only
the 44 ms main-loop delay and omitted the 32 ms of pressure-scan delays.

## BLE transport

**Implemented**

| Item | Value |
| --- | --- |
| Device names | `SMOLEsDevice-Left`, `SMOLEsDevice-Right` |
| Service | `ab0828b1-198e-4351-b779-901fa0e0371e` |
| RX characteristic, Flutter writes | `4ac8a682-9736-4e5d-932b-e9b31405049c` |
| TX characteristic, firmware notifies | `0972EF8C-7613-4075-AD52-756F33D4DA91` |
| I2C device addresses (not BLE addresses) | MPU6050 `0x69`, DS3231 `0x68` |
| I2C pins | SDA GPIO21, SCL GPIO22 |

The firmware requests a 517-byte BLE MTU, but the negotiated MTU is controlled
by the platform. Default chunk values are at most 20 bytes (12-byte header plus
8-byte payload), fitting minimum ATT MTU 23. Opt-in `frame` transport sends
one 74-byte value and requires negotiated MTU >=77. The ATT value limit is
MTU minus 3. Increasing MTU alone does not select frame transport.

The firmware restarts advertising after disconnect while active. It stops advertising during disconnected inactivity sleep; movement is needed to wake it. Connection and disconnection tones are implemented. The old pressure-only CSV/JSON notification behavior is no longer used by the sampling loop. Do not require a service UUID in the scan advertisement: the current setup creates the GATT service but does not explicitly add its UUID to the advertisement. Match either foot name, connect, then verify the service and characteristics.

## Hardware map

| Function | GPIO or address | Implemented behavior |
| --- | --- | --- |
| Pressure mux S0/S1/S2/S3 | GPIO5, 18, 19, 23 | Existing mux selection |
| Pressure ADC | GPIO4 | Existing 16-channel scan |
| Pressure mux enable E | GPIO2 | LOW selects channels, HIGH disconnects all channels |
| LED blue | GPIO32 | Status and override output |
| LED green | GPIO17 | Status and override output |
| LED red | GPIO16 | Status and override output |
| Buzzer low | GPIO25 | Square-wave tone output |
| Buzzer high | GPIO26 | Square-wave tone output |
| I2C SDA/SCL | GPIO21/GPIO22 | 400 kHz Wire bus |
| MPU6050 | `0x69` | Raw accelerometer, temperature, gyroscope registers |
| DS3231 | `0x68` | UTC calendar read/write |

Older project notes mention GPIO34/GPIO35 for LED outputs. Those pins are input-only on a classic ESP32 and are not the current LED mapping. GPIO17, GPIO16, and GPIO32 are the implemented output mapping.

LED status behavior is implemented as follows:

- Disconnected and active: green on, blue toggles at a nominal 125 ms interval
  (250 ms full cycle, about 4 Hz); red off. This means waiting for a BLE connection,
  not an upload fault. Loop timing makes the observed blink slower/less exact.
- Connected and not recording: green/blue alternate at nominal 500 ms intervals.
- Connected and recording: blue/red alternate at nominal 500 ms intervals.
- Inactive: all outputs are silenced, including LED overrides. The override
  setting is retained and becomes visible again when activity resumes.

These status rules refer to the external LEDs on GPIO32/17/16. Some ESP32
DevKit variants also have an onboard LED on GPIO2. If fitted, that LED shares
the newly enabled MUX E signal and can flash with channel switching/scan
enable, independently of BLE state. Confirm the actual module LED wiring
before interpreting an onboard blue blink as a connection indicator.

## Binary DATA frame

**Implemented.** All multi-byte fields are little-endian. The frame is packed and is exactly 74 bytes.

| Offset | Size | Field | Meaning |
| ---: | ---: | --- | --- |
| 0 | 2 | magic | `0x534D`, bytes `4D 53` (`SM`) |
| 2 | 1 | version | `1` |
| 3 | 1 | type | `1` for DATA |
| 4 | 1 | flags | Bit 0 IMU unavailable, bit 1 RTC unavailable |
| 5 | 1 | reserved | Zero; do not assign a meaning |
| 6 | 4 | sequence | Firmware frame sequence, starts at zero for each recording |
| 10 | 8 | monotonic_us | ESP32 `micros()` value, unsigned |
| 18 | 8 | rtc_unix_ms | DS3231 UTC Unix milliseconds, zero when unavailable |
| 26 | 32 | pressure[16] | Sixteen signed int16 raw ADC counts |
| 58 | 2 | accel_x | Raw MPU6050 register value |
| 60 | 2 | accel_y | Raw MPU6050 register value |
| 62 | 2 | accel_z | Raw MPU6050 register value |
| 64 | 2 | gyro_x | Raw MPU6050 register value |
| 66 | 2 | gyro_y | Raw MPU6050 register value |
| 68 | 2 | gyro_z | Raw MPU6050 register value |
| 70 | 2 | imu_temp | Raw MPU6050 temperature register value |
| 72 | 2 | crc16 | CRC-16-CCITT over offsets 0 through 71 |

CRC parameters are polynomial `0x1021`, initial value `0xFFFF`, no reflected input/output, and no final XOR. The CRC field itself is excluded. IMU unavailable fields use sentinel `0x7FFF` and set flag bit 0. RTC unavailable uses `rtc_unix_ms = 0` and sets flag bit 1.

The loop reads MPU6050 first, then sequentially scans pressure channels 0..15,
then reads DS3231 before constructing the frame. One frame contains one latest
IMU register snapshot and one reading of each pressure channel. These are not
simultaneous samples. With default delays, pressure channels are separated by
at least 2 ms and first-to-last pressure skew is at least 30 ms. `monotonic_us`
is assigned after the RTC read; it is a frame-assembly timestamp, not an exact
IMU conversion timestamp. The current code assigns 32-bit Arduino `micros()`
to this 64-bit field: it still wraps approximately every 71.6 minutes. Unwrap
that counter within a recording and distinguish wraps from device restarts.
RTC calendar precision is one second even though the field is in milliseconds.

## Sampling rates and throughput

**Default / legacy mode:** one scan/send, followed by `delay(44)`. Each of 16
channels waits 1 ms after selection and 1 ms after ADC read. Thus the explicit
delay budget is `44 + 16*(1+1) = 76 ms`, giving an ideal ceiling of about
13.16 complete frames/s per device, before ADC, I2C, RTOS, and BLE overhead.
The actual delivered rate must be measured. Both pressure-per-channel and
IMU capture rates equal the complete-frame rate; the IMU is not streamed at
its internal conversion rate. Sixteen pressure samples at 13 frames/s means
about 208 ADC readings/s overall, not 208 Hz per pressure channel.

**Opt-in pacing:** `set_sampling` requests an integer 1..500 frames/s. Zero
restores legacy post-loop pacing. Acquisition, notification calls, and pacing
remain synchronous: if work exceeds the requested period, the loop runs slower
and yields 1 ms rather than bursting to catch up. This is not a hardware-timed
sampler, independent acquisition task, FIFO capture, or guaranteed rate.

**Pressure constraints:** with `settle_us=1000,post_read_us=1000`, even without
the legacy 44 ms delay the explicit scan waits cap acquisition below 31.25 Hz.
Removing the post-read wait leaves a delay-only ceiling of 62.5 Hz. At 100 us
settling and no post-read wait, that ceiling is 625 Hz before all real overhead.
These are bounds, not validated rates. Pressure-divider impedance, MUX/ADC
settling, cross-talk, and signal stability must be checked before accepting
shorter delays. Compare loaded and unloaded channels against the 1 ms baseline.

**IMU constraints:** normal-mode full scales are explicitly +/-2 g (16384
LSB/g) and +/-250 degrees/s (131 LSB/(degree/s)). Firmware does not explicitly
set CONFIG/DLPF or SMPLRT_DIV and does not read a FIFO or data-ready flag.
On register defaults, the MPU6050 accelerometer updates at 1 kHz; its gyro
sample clock is 8 kHz with DLPF disabled, or 1 kHz with DLPF enabled, divided
by `1 + SMPLRT_DIV`. These internal rates do not imply corresponding captured
or delivered rates. No independent pressure-only/IMU-only rates are implemented.

**Default chunked Bluetooth constraints:** every 74-byte frame uses ten notifications,
even with a larger MTU: nine 20-byte values and one 14-byte value, totalling
194 notification-value bytes/frame before ATT/L2CAP/link overhead. At 100 Hz,
that is 1000 notifications/s and 19400 value bytes/s **per foot**. Two feet
double the phone's workload. Increasing MTU alone currently changes neither
chunk count nor size. Notifications have no application acknowledgement or
retransmission; sequence and CRC checks at the receiver are essential. Calls
to `notify()` are not proof of delivery. Larger payload chunks/batched frames,
congestion-aware buffering, deliberate connection parameters, and a separate
acquisition task require measurement. A single-frame opt-in mode is now
implemented below; its maximum hardware throughput is not yet measured.

References: [MPU6050 register map](https://invensense.tdk.com/wp-content/uploads/2015/02/MPU-6000-Register-Map.pdf)
and [Espressif BLE throughput guidance](https://docs.espressif.com/projects/esp-techpedia/en/latest/esp-friends/advanced-development/ble-application-note/performance.html).

## Chunk protocol

**Implemented, default `chunks` mode.** Each DATA frame is split into notifications.
Every notification value has this header followed by up to 8 bytes of frame
data, for a maximum value length of 20 bytes.

| Offset | Size | Field |
| ---: | ---: | --- |
| 0 | 2 | chunk magic `0x4348`, bytes `48 43` (`CH`) |
| 2 | 1 | version `1` |
| 3 | 1 | type `2` |
| 4 | 4 | frame sequence, same as DATA sequence |
| 8 | 2 | zero-based chunk index |
| 10 | 2 | total chunk count |
| 12 | 0..8 | DATA frame bytes |

A 74-byte frame currently produces 10 chunks. Flutter must reassemble chunks by frame sequence, not by notification arrival across different sequences. For each sequence, reject inconsistent chunk counts, duplicate indexes with different payloads, invalid magic/version/type, missing chunks, and CRC failures. A later frame may cause an incomplete older frame to be discarded according to the app's storage policy.

## JSON command plane

### Opt-in whole-frame transport

The same packed DATA layout, sequence, flags, units, and CRC are used in both
modes. In `frame` mode, a DATA notification is exactly 74 bytes beginning
`4D 53 01 01` (`MS`, version 1, DATA type 1). There is no CH envelope and no
application reassembly. Validate the entire frame and CRC before storage.
JSON responses remain newline-delimited fragments of at most 20 bytes in
either mode. Dispatch binary values by magic/type and accumulate JSON separately.

After subscribing and negotiating MTU, stop recording, select the transport,
wait for success, then configure sampling and start:

```json
{"id":"x1","cmd":"set_transport","mode":"frame"}
```

```json
{"id":"x1","ok":true,"transport":"frame","mtu":517}
```

`mode` must be `chunks` or `frame`. Changing mode while recording returns
`recording_active`; invalid modes return `invalid_transport`; requesting
`frame` with negotiated MTU below 77 returns `mtu_too_small` without changing
mode. Older firmware returns `unknown_command`. `get_status` now also returns
`status.transport` and `status.mtu`. Mode defaults to `chunks` after reboot
or BLE disconnect; reapply it for each connection. `set_transport` with
`mode:"chunks"` explicitly restores the legacy transport while stopped.

At 10 Hz, frame mode requests 10 DATA notifications/s per foot instead of
100; value bytes fall from 1940/s to 740/s. This is a reduction in application
notifications, not a guarantee of one over-the-air packet per frame or a
tenfold increase in sustainable sampling rate. Firmware still has no DATA
acknowledgement/retransmission or congestion-aware acquisition queue. Android
must implement this binary dispatch before requesting frame mode; existing
chunk-only clients should continue using the default mode.

**Implemented.** RX is newline-delimited UTF-8 JSON. Send one object per line
to RX, splitting writes into negotiated-MTU-sized pieces if necessary. TX
responses can span many notifications of at most 20 bytes: buffer until newline
before decoding. Each command requires an integer or string `id`, echoed in its
response; use a new ID per request. Starting a recording resets sequence even
if already recording, so it must not be treated as an idempotent retry.

### Recording and status

```json
{"id":"r1","cmd":"start_recording"}
{"id":"r2","cmd":"stop_recording"}
{"id":"s1","cmd":"get_status"}
```

```json
{"id":"r1","ok":true}
{"id":"s1","ok":true,"status":{"recording":false,"connected":true,"imu_available":true,"rtc_available":true,"foot":"left","sampling":{"rate_hz":0,"settle_us":1000,"post_read_us":1000,"keep_awake":false}}}
```

Starting recording resets the binary sequence to zero and enables DATA frames.
Stopping recording disables DATA frames. DATA is sent only while recording,
connected, and active (or with `keep_awake=true`). Idle gaps retain the recording
command state and do not reset sequence. Sampling settings reset to defaults
on BLE disconnect and reboot; reapply them after reconnect if desired.

### Sampling configuration (new firmware required)

Stop recording, change configuration, wait for `ok:true`, then start a new
recording. `get_status` exposes requested settings, not measured throughput.

```json
{"id":"r0","cmd":"stop_recording"}
{"id":"p1","cmd":"set_sampling","rate_hz":50,"settle_us":1000,"post_read_us":0,"keep_awake":true}
{"id":"r1","cmd":"start_recording"}
```

- `rate_hz` is required, integer 0..500. Zero uses the legacy 44 ms post-loop delay.
- `settle_us` is optional, integer 50..2000, the wait after each MUX selection.
- `post_read_us` is optional, integer 0..2000, the wait after each ADC reading.
- `keep_awake` is optional, boolean. True bypasses inactivity suspension while
  connected for a repeatable stationary benchmark; it consumes additional power.
- Omitted optional fields retain their current values. Configuration is held
  atomically and snapshotted for each loop. A loop already in progress may
  still finish with its earlier settings.
- Changing settings while recording returns `recording_active`. Invalid types
  or values return `invalid_sampling`. Older firmware returns `unknown_command`.

Example acknowledgement:

```json
{"id":"p1","ok":true,"sampling":{"rate_hz":50,"settle_us":1000,"post_read_us":0,"keep_awake":true}}
```

Restore normal operation after testing:

```json
{"id":"r2","cmd":"stop_recording"}
{"id":"p2","cmd":"set_sampling","rate_hz":0,"settle_us":1000,"post_read_us":1000,"keep_awake":false}
```

### LED override

```json
{"id":"l1","cmd":"set_led","color":"blue","mode":"blink","period_ms":250}
{"id":"l2","cmd":"set_led","color":"all","mode":"off"}
```

`color` is `green`, `blue`, `red`, or `all`. `mode` is `off`, `on`, or `blink`. `period_ms` is optional and must be 50 through 10000; the firmware uses 500 ms when omitted. `off` clears the override and returns to status behavior.

### Buzzer

```json
{"id":"b1","cmd":"buzzer","low_hz":440,"high_hz":880,"duration_ms":150}
```

Frequencies are 0 through 10000 Hz, at least one must be nonzero, and duration is 1 through 5000 ms. The firmware uses square-wave output and schedules the stop without delaying DATA sampling.

### Time

```json
{"id":"t1","cmd":"get_time"}
{"id":"t2","cmd":"set_time","unix_ms":1762060800000}
{"id":"t3","cmd":"sync_time","phone_unix_ms":1762060800000}
```

`set_time` and `sync_time` write the DS3231 in UTC. Accepted values are from 2000 through 2100. `get_time` returns the DS3231 Unix milliseconds.

### Errors

```json
{"id":"l3","cmd":"set_led","color":"purple","mode":"on"}
```

```json
{"id":"l3","ok":false,"error":{"code":"invalid_led_color","message":"color must be green, blue, red, or all"}}
```

Malformed JSON, missing `id` or `cmd`, unknown commands, invalid ranges, and
unavailable RTC writes produce `ok:false` errors. Commands run in the BLE
callback and share a TX mutex with DATA; notification submission and lock waits
can affect acquisition timing. Do not poll status continuously during a rate test.

## Timestamp synchronization

The phone should first use `get_time`, record the local send and receive monotonic timestamps, and estimate round-trip delay. Send `sync_time` with the phone's UTC Unix milliseconds at the chosen request instant, then repeat several times and retain the lowest-delay sample. Resynchronize after reconnect and periodically during long recordings. Use the firmware `monotonic_us` and frame sequence for ordering and drift analysis; do not derive sample timing from RTC fields. The firmware does not currently return a phone request timestamp or implement a clock-drift model.

## Flutter parsing, reconnect, and storage checklist

- Request Android Bluetooth permissions appropriate to the target Android SDK.
- Scan for either foot name, verify the service after connecting, then discover RX and TX.
- Request a larger MTU, but keep the parser valid at the minimum MTU.
- Subscribe to TX notifications before sending commands.
- Keep a byte-oriented chunk parser and a separate newline JSON parser; do not decode binary notifications as UTF-8.
- Reassemble by frame sequence and validate frame header, lengths, flags, and CRC before storing.
- Persist complete frames with raw bytes, receipt time, sequence, and connection/session identifier.
- Apply bounded buffers and discard incomplete frames on timeout or reconnect.
- Retry idempotent commands with a new request ID and show connection state clearly.
- Keep recording storage in a background-safe path and expose export of raw frames plus decoded CSV/JSON.
- Show sensor availability, recording state, current time-sync quality, and CRC/drop counters.
- Keep reassembly, sequence, and timestamp state separate for each connected foot.
- On Android, request high connection priority during throughput tests, record
  the negotiated MTU, and avoid UI redraw/storage work on every notification.
  Repeat tests with both feet simultaneously and the app in background.

## Reproducible rate test

The repository provides [ble_benchmark.py](tools/ble_benchmark.py). It uses
Bleak to test one or both boards on a Windows BLE central. This does not
measure Android performance; repeat the same acceptance checks on the target
phone. Use real IMU/pressure wiring after resolving the PCB power/boot issue.
Floating ADC readings or IMU sentinels do not establish valid sensor capture.

Install in a separate environment (example PowerShell commands):

```powershell
py -m venv .pio/ble-benchmark-venv
& ./.pio/ble-benchmark-venv/Scripts/python.exe -m pip install -r tools/requirements-ble-benchmark.txt
& ./.pio/ble-benchmark-venv/Scripts/python.exe tools/ble_benchmark.py --scan
```

Close other BLE clients, wake both boards, and test the existing/default
timing first. `--baseline` does not require the new `set_sampling` command:

```powershell
& ./.pio/ble-benchmark-venv/Scripts/python.exe tools/ble_benchmark.py --baseline --seconds 60
```

Flash the matching new left/right builds before sweeping rates. Start with
1 ms MUX settling and no post-read delay, then try reduced settling only after
checking pressure signal quality:

```powershell
& ./.pio/ble-benchmark-venv/Scripts/python.exe tools/ble_benchmark.py --rates 10 25 50 100 200 --settle-us 1000 --post-read-us 0 --seconds 60
& ./.pio/ble-benchmark-venv/Scripts/python.exe tools/ble_benchmark.py --rates 50 100 200 300 500 --settle-us 100 --post-read-us 0 --seconds 60
```

Use `--names SMOLEsDevice-Left` or `--names SMOLEsDevice-Right` for one-device
tests. By default the script requires exactly one of each and records both
connections concurrently at each rate. JSON results are printed to stdout.
The supplied `--names` order is now also the connection order, allowing
repeatable comparisons with `--names SMOLEsDevice-Right SMOLEsDevice-Left`.
It refuses to interrupt an existing recording and restores default settings
on normal cleanup. Disconnect also resets configuration. It does not upload
firmware. `--baseline` still obeys inactivity; move the board during longer
baseline runs, or use the new rate=0 mode with `keep_awake=true` for a stationary
legacy-timing test (`--rates 0 --post-read-us 1000`).

The benchmark uses negotiated-MTU-sized command writes (capped at 512 bytes),
with 20-byte fragmentation retained at minimum MTU. Commands have a 10-second
deadline covering writes and JSON acknowledgement. It never automatically
retries a failed/partial command: retrying a partial JSON line can corrupt the
RX buffer, and retrying start resets sequence. Failed stages retain captured
frames, command/device/address context, failed phase, disconnect events, and
last-notification age. They always report `stage_complete:false` and
`transport_pass:false`, even if the received frames themselves were valid.
The final summary preserves successful peers' results and stops the sweep
after an incomplete stage. No failed stage contributes to a passing maximum.

For the new whole-frame firmware, first compare the previous failing 10 Hz
test without changing sensor acquisition timing:

```powershell
& ./.pio/ble-benchmark-venv/Scripts/python.exe tools/ble_benchmark.py --transport frame --rates 10 --seconds 60
```

Only after both feet pass, try `--transport frame --rates 10 25 50 --seconds 60`
and a longer confirmation run. `--transport chunks` explicitly selects the
legacy comparison mode; default `--transport unchanged` sends no transport
command and works with the previously installed firmware. In frame mode the
receiver requires raw frames; receiving CH chunks is an error, preventing an
unintended fallback from masquerading as a successful comparison. Cleanup
restores chunk mode when possible; disconnect also resets it. It still requires
manual flashing of the new left/right firmware and real pressure validation.

After a command failure, cleanup disconnects rather than appending more JSON
to an uncertain RX state. Disconnect restores sampling defaults but the
firmware currently retains recording state and its partial RX buffer. Reset
the affected ESP32 before retrying. Capture failure is not proof of a particular
rate limit: compare each foot alone before repeating both connections together.

For each stage it reports CRC-valid complete frames/s, sequence losses,
incomplete frames, corrupt/malformed data, device timestamp intervals, MTU,
IMU availability, and notification-value throughput. Loss counts include
leading gaps from sequence zero and incomplete observed tails; a completely
unobserved final frame cannot be counted without firmware-side counters.
The tool drains trailing notifications for one second before reporting.
The denominator includes start/stop command overhead, so short tests give a
conservative throughput estimate. No DATA acknowledgement/retry is added.

A transport pass requires at least two valid frames, no observed missing or
incomplete frames, no parser errors, and at least 95% of the requested rate
(except baseline/rate zero). IMU availability is checked separately. Pressure
settling and correct hardware attachment require independent validation. Find
the highest passing rate on BOTH feet at once, then run a 10-minute test and
select an operating rate with headroom. Repeat tests; a single pass does not
establish a universal BLE maximum.

Host receiver tests (no BLE hardware needed):

```powershell
& ./.pio/ble-benchmark-venv/Scripts/python.exe -m unittest discover -s test -p test_ble_benchmark.py
```

### Measured baseline, 2026-11-15

An actual Windows BLE capture from the installed right-foot firmware returned:

- Device: `SMOLEsDevice-Right`, BLE address `10:06:1C:67:87:BE`, MTU 517.
- Default acquisition pacing; installed status response has no `sampling`
  object, so this board has not yet received the new rate-control build.
- 176 CRC-valid complete frames over 15.299 s including command overhead:
  **11.504 frames/s**, representing the delivered rate per pressure channel
  and one captured IMU register snapshot per frame.
- No observed sequence losses, incomplete frames, or parser/CRC errors.
- Median consecutive device timestamp interval 86 ms; maximum 88 ms.
- IMU and RTC reported available; no captured frame had IMU-unavailable set.
- Pressure attachment/calibration/settling quality was not independently verified.

This is a short single-board baseline, not a maximum-rate or Android result.
Both foot names were seen during discovery, but the left board was absent from
other scan windows and the dual-device run could not start. The first sandboxed
right connection also failed; a later Windows connection/capture succeeded.
No maximum combined-sensor rate has yet been qualified. Flash the new builds
and run the sweep with both devices awake and connected to establish it.
Build success and synthetic receiver tests are not hardware throughput tests.

### User-reported two-device run

This is the earlier run with a failed stop command. The completed repeat
below is the latest result; neither run establishes a joint passing rate.

Both devices connected at MTU 517 and reported IMU/RTC available with the new
sampling controls. At requested 10 Hz, `settle_us=1000,post_read_us=0`, the
left foot delivered 602 complete CRC-valid frames in 60.284 s (9.986 frames/s),
with no observed losses or incomplete frames. Median device interval was
100 ms; maximum 102 ms. This is a left-foot transport pass during concurrent
connections, with pressure signal quality still unverified.

The right foot failed the `bench-4` command write with Windows `Unreachable`.
The command sequence is status (1), set_sampling (2), start (3), stop (4), so
this was the stop-recording phase after the capture interval. The older
benchmark discarded that board's partial capture on this exception. Therefore
neither the time it stopped delivering nor its right-foot throughput can be
recovered from the supplied log. The dual-device 10 Hz stage did not pass,
and 25/50/100/200 Hz were not reached.

In that run, the advertised mapping was right=`08:3A:F2:B5:D2:8E`,
left=`10:06:1C:67:87:BE`, reversed from the earlier baseline's build identity.
Foot labels follow the flashed build, not an immutable Bluetooth address;
verify `status.foot` and the physical insole after reflashing.

### Latest completed two-device 10 Hz repeat

Both devices negotiated MTU 517, reported IMU/RTC available, and completed
start and stop commands. Settings were `rate_hz=10,settle_us=1000,post_read_us=0`
with `keep_awake=true` during capture. The command plane succeeded on both;
`stage_complete:true` and summary `failure:null` do not mean transport passed.

- **Right** (`08:3A:F2:B5:D2:8E`): 600 complete CRC-valid frames over
  60.136 s, **9.977 frames/s**. No observed losses, incomplete frames, or
  parser errors. Median device interval 100 ms, maximum 102.004 ms.
  **Transport passed at 10 Hz for this run.**
- **Left** (`10:06:1C:67:87:BE`): 124 complete CRC-valid frames over
  60.802 s, **2.039 frames/s**. There were 435 observed sequence positions
  without a valid complete frame, 9 pending incomplete frames at reporting,
  and 270 expired reassembly entries. These counters overlap and must not
  be added together. Median interval among consecutive valid frames was
  101 ms, maximum 101.004 ms; these surviving pairs do not establish timing
  or availability of all missing samples. **Transport failed at 10 Hz.**
- Both connections were still reported connected at the end, and no valid
  received frame had the IMU-unavailable flag. Pressure quality remains
  unverified. No CRC failures were reported among reassembled frames.

The left received about 48 notification values/s compared with the right's
100/s. Each complete frame requires ten chunks; losing or delaying even one
chunk prevents that entire frame from being used. The observed failure is
missing/late chunks and incomplete reassembly, not an IMU-unavailable error
or the previous unreachable stop command. The log alone cannot locate the
loss in firmware notification submission, Windows/BLE buffering, link behavior,
or receiver scheduling. A stable connected flag does not guarantee delivery.
Increasing the timeout alone would not restore chunks that never arrive.

**Joint result:** `highest_joint_passing_requested_hz` remains null. The right
has passed 10 Hz; the left has not passed in this latest simultaneous run.
No higher rate was requested in this repeat, and a maximum is still unknown.

The next isolation test was to run the left board alone at the same settings
(see the successful result below), then repeat both together:

```powershell
& ./.pio/ble-benchmark-venv/Scripts/python.exe tools/ble_benchmark.py --names SMOLEsDevice-Left --rates 10 --seconds 60
& ./.pio/ble-benchmark-venv/Scripts/python.exe tools/ble_benchmark.py --rates 10 --seconds 60
```

If left alone passes repeatedly but simultaneous tests fail, investigate the
shared central/dual-connection path and firmware buffering before increasing
rate. If left alone also fails, investigate that device/link independently.
The current MTU 517 does not reduce the ten fixed-size chunks per frame;
packing more DATA into each notification was the next transport optimization.
An opt-in whole-frame implementation and updated receiver are now available
as described above, but have not yet been measured on both boards.

### Latest left-foot isolation result

The left foot (`10:06:1C:67:87:BE`) passed alone at requested 10 Hz with
MTU 517, `settle_us=1000,post_read_us=0`, and IMU/RTC available:

- 601 complete CRC-valid frames in 60.244 s: **9.976 frames/s**.
- No observed missing frames, incomplete frames, parser errors, or unavailable
  IMU samples among received frames.
- Median device interval 100 ms; maximum 102.015 ms.
- Start/stop completed, and the connection remained active through cleanup.
  Pressure signal quality remains independently unverified.

The script's `highest_joint_passing_requested_hz:10` in this output applies
only to the selected device set, which contained the left foot alone. It does
not supersede the failed two-foot 10 Hz result. Both devices now have a 10 Hz
pass in at least one run, but reliable simultaneous 10 Hz operation and the
maximum rate remain unqualified.

This comparison supports a simultaneous-connection-dependent problem rather
than a reproducible left-only 10 Hz failure. One isolation pass does not prove
the adapter is responsible or exclude intermittent device/power/radio issues.
Candidate bottlenecks include central scheduling/buffering and firmware
notification submission. The current ten-notification frame format makes
complete-frame delivery sensitive to missing chunks.

Next compare both feet at 5 Hz and 10 Hz with the existing firmware:

```powershell
& ./.pio/ble-benchmark-venv/Scripts/python.exe tools/ble_benchmark.py --rates 5 10 --seconds 60
```

At 5 Hz per foot, both streams together request about 100 DATA notifications/s,
the same aggregate count as a single foot at 10 Hz; at 10 Hz per foot this
doubles to about 200/s. A difference in outcomes helps isolate aggregate-load
effects, but is not proof of a fixed radio throughput limit. Repeat the
two-foot 10 Hz test on the target Android phone to distinguish Windows-central
behavior. Do not qualify a higher operating rate until the dual-device data
path is reliable. The new opt-in larger-MTU frame mode implements the proposed
ten-to-one notification reduction; the tests above used legacy chunk transport.

### Latest two-foot 5 Hz / 10 Hz chunked repeat

Both stages completed commands on both connected devices, at MTU 517 and
`settle_us=1000,post_read_us=0` with IMU available in all valid received frames:

- At **5 Hz**, right passed: 300 valid frames, 4.990 frames/s, no observed
  losses. Left failed: 264 valid frames, 4.356 frames/s, 36 observed missing
  frames, one pending incomplete frame, and 33 expired reassembly entries.
- At **10 Hz**, right passed: 601 valid frames, 9.977 frames/s, no observed
  losses. Left failed: 106 valid frames, 1.746 frames/s, 452 observed missing
  frames, ten pending incomplete frames, and 274 expired reassembly entries.
- Left DATA notification receipt stayed near **47.6/s at 5 Hz** and **47.3/s
  at 10 Hz**. Right received about 49.9/s and 99.8/s respectively. Missing,
  incomplete, and expired counters overlap. No CRC failures were reported.

These observations are consistent with constrained notification delivery on
the left stream during simultaneous connections, but do not identify a fixed
hardware limit or the exact loss location. Left has already passed 10 Hz alone.
Neither 5 Hz nor 10 Hz is qualified jointly in this repeat. The next comparison
is opt-in whole-frame mode at 10 Hz with unchanged acquisition settings, reducing
each foot from 100 DATA notifications/s to 10/s. This new mode needs a firmware
reflash on both boards; no whole-frame hardware pass is claimed yet.

## Firmware acceptance tests

- Verify exact name, UUIDs, discovery, notification subscription, reconnect advertising, and both connection tones.
- Connect at the minimum supported MTU and verify every chunk value is no larger than 20 bytes.
- Start recording, capture chunks, reassemble 74 bytes, verify all offsets and CRC, and confirm sequence starts at zero.
- Stop recording and confirm no DATA chunks are sent while connected.
- Disconnect and confirm no DATA chunks are sent; reconnect and verify status.
- Exercise every command and invalid range; verify repeated start resets sequence.
- Verify green/blue/red/all LED overrides, blink periods, clearing, and status precedence.
- Verify buzzer command output and that sampling continues during the tone.
- Set and read RTC time, including leap-day dates, and verify unavailable-device flags/sentinels.
- Verify unavailable MPU6050 data produces six sentinel motion fields plus temperature sentinel.
- Confirm pressure scanning remains 16-channel and ADC values are raw counts.
- Verify `set_sampling` rejects changes while recording and preserves defaults
  when unused; disconnect restores defaults and cancels `keep_awake`.
- Test split JSON responses at minimum MTU and concurrent command/DATA traffic.
- Verify default chunk mode at MTU 23, frame-mode rejection below MTU 77,
  successful frame mode at MTU >=77, identical 74-byte layout/CRC in both modes,
  mode-change rejection while recording, and default restoration on disconnect.
- Verify inactivity pauses DATA without resetting sequence and motion resumes it.

## Current limitations and unresolved hardware questions

- **Future:** pressure calibration, units, sensor ordering, and per-channel calibration constants are not defined.
- **Implemented:** MPU6050 ranges are +/-2 g and +/-250 degrees/s. **Future:**
  explicit DLPF/divider configuration, FIFO/data-ready capture, and anti-aliasing
  settings matched to the chosen acquisition rate. Fields remain raw registers.
- **Future:** LED electrical polarity and whether the physical board has active-low drivers need hardware confirmation.
- **Future:** the best final negotiated MTU and notification throughput need device testing.
- **Future:** Android background execution, storage format, export format, and user-facing error policy belong to the Flutter app.
- **Implemented but verify:** MPU6050 is expected at `0x69` (AD0 high); boards wired with AD0 low will report the sentinel.
- **Implemented but verify:** DS3231 UTC interpretation assumes the module clock is set and its oscillator is healthy.
- **Future:** a richer time-sync exchange with explicit phone timestamps could improve offset/drift estimation without changing the current frame fields.
