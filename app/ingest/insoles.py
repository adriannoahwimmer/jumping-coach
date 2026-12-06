"""Pressure insoles (SMOLEs by Alex, brought hardware): Bluetooth receiver for both feet.

Each insole is its own Bluetooth device ("SMOLEsDevice-Left" / "SMOLEsDevice-Right") with 16
pressure zones and a motion sensor. The receiver runs in its own thread, looks for both
insoles, connects, and keeps the newest seconds of every foot in memory, like the camera's
rolling buffer. When a clip is saved, the same seconds are taken from here.

What the receiver tells an insole when it connects (the firmware's own commands):
  set_transport frame   one Bluetooth message per pressure picture instead of ten pieces
  set_sampling          pressure pictures per second, and keep_awake: without it an insole stops
                        sending after 30 s without motion, for example while the athlete stands still
  start_recording       start sending
When it disconnects it sends stop_recording; the insole resets transport and rate by itself.

Clocks: every pressure picture carries the insole's own clock (microseconds since it was
switched on). Each picture is also stamped with this laptop's clock when it arrives. The
earliest-arriving pictures show the fixed difference between the two clocks (radio delays
only make a picture later, never earlier), so the insole clock is moved onto the laptop clock
with the smallest difference seen in the last seconds. Left and right foot have separate
clocks and are moved separately.

Data format (firmware src/BluetoothConnection.h, 74 bytes, little endian):
  magic "MS", version 1, type 1, flags, reserved, sequence u32, insole clock µs u64,
  real-time clock ms u64, 16 × pressure i16 (multiplexer channels 0..15, raw ADC counts),
  acceleration x y z i16, rotation x y z i16, temperature i16, CRC-16/CCITT over bytes 0..71.
"""
from __future__ import annotations

import asyncio
import binascii
import struct
import threading
import time
import traceback
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

import yaml

LAYOUT_FILE = Path(__file__).with_name("insole_layout.yaml")

SERVICE = "ab0828b1-198e-4351-b779-901fa0e0371e"
RX = "4ac8a682-9736-4e5d-932b-e9b31405049c"      # commands to the insole
TX = "0972ef8c-7613-4075-ad52-756f33d4da91"      # data and answers from the insole
FRAME_SIZE = 74
FRAME_HEAD = b"MS\x01\x01"
CHUNK_MAGIC = b"HC"                              # 0x4348 little endian
FLAG_IMU_UNAVAILABLE = 0x01
FEET = ("left", "right")
NAMES = {"left": "SMOLEsDevice-Left", "right": "SMOLEsDevice-Right"}
CLOCK_WRAP_S = 2 ** 32 / 1e6                     # the firmware's micros() is 32 bits: it wraps every 71.6 min

# Raw counts of the MPU-6050 at the firmware's settings (±2 g, ±250 °/s).
ACCEL_PER_G = 16384.0
GYRO_PER_DPS = 131.0


def load_layout() -> dict:
    return yaml.safe_load(LAYOUT_FILE.read_text(encoding="utf-8"))


@dataclass(slots=True)
class InsoleSample:
    foot: str
    seq: int
    device_s: float          # insole clock, unwrapped, seconds
    host_s: float            # laptop clock (time.perf_counter) when the picture arrived
    pressure: tuple          # 16 raw ADC counts, multiplexer channels 0..15
    accel: tuple             # raw x, y, z (16384 per g); None when the motion sensor is missing
    gyro: tuple              # raw x, y, z (131 per °/s)
    flags: int


def parse_frame(data: bytes) -> dict | None:
    """One 74-byte pressure picture -> dict, or None when it is damaged (wrong size, header or CRC)."""
    if len(data) != FRAME_SIZE or bytes(data[:4]) != FRAME_HEAD:
        return None
    if binascii.crc_hqx(bytes(data[:72]), 0xFFFF) != struct.unpack_from("<H", data, 72)[0]:
        return None
    flags = data[4]
    seq, device_us, _rtc_ms = struct.unpack_from("<IQQ", data, 6)
    pressure = struct.unpack_from("<16h", data, 26)
    ax, ay, az, gx, gy, gz, _temp = struct.unpack_from("<7h", data, 58)
    imu = not (flags & FLAG_IMU_UNAVAILABLE)
    return {"seq": seq, "device_us": device_us, "flags": flags, "pressure": pressure,
            "accel": (ax, ay, az) if imu else None, "gyro": (gx, gy, gz) if imu else None}


def build_frame(seq: int, device_us: int, pressure, accel=(0, 0, 16384), gyro=(0, 0, 0), flags: int = 0) -> bytes:
    """The firmware's frame layout, for tests and replays."""
    body = struct.pack("<2sBBBBIQQ16h7h", b"MS", 1, 1, flags, 0, seq, device_us, 0, *pressure, *accel, *gyro, 0)
    return body + struct.pack("<H", binascii.crc_hqx(body, 0xFFFF))


class ClockMap:
    """Difference between a sender's clock and this laptop's clock.

    Each message gives laptop time minus sender time = true offset + delay on the way. The
    delay is never negative, so the smallest value in the last `window_s` seconds is the best
    estimate of the offset. A sliding minimum, updated in constant time per message.
    """

    def __init__(self, window_s: float = 20.0):
        self.window_s = window_s
        self._q: deque = deque()            # (host time, difference), differences increasing

    def add(self, sender_s: float, host_s: float) -> None:
        diff = host_s - sender_s
        q = self._q
        while q and q[-1][1] >= diff:
            q.pop()
        q.append((host_s, diff))
        while q[0][0] < host_s - self.window_s:
            q.popleft()

    @property
    def offset(self) -> float | None:
        """Laptop time = sender time + offset."""
        return self._q[0][1] if self._q else None

    def reset(self) -> None:
        self._q.clear()


@dataclass
class FootLink:
    """State of one insole: connection and the newest seconds of pressure pictures."""
    foot: str
    state: str = "searching"          # searching | connecting | connected | off
    address: str | None = None
    error: str | None = None
    transport: str | None = None
    mtu: int | None = None
    requested_hz: int | None = None
    samples: deque = field(default_factory=deque)
    clock: ClockMap = field(default_factory=ClockMap)
    frames: int = 0
    damaged: int = 0
    missing: int = 0
    connected_at: float | None = None
    last_seq: int | None = None
    _wrap: float = 0.0
    _last_raw_s: float | None = None
    _rate_t: deque = field(default_factory=lambda: deque(maxlen=200))

    def reset_stream(self) -> None:
        self.clock = ClockMap()
        self.last_seq = None
        self._wrap = 0.0
        self._last_raw_s = None
        self._rate_t.clear()

    def accept(self, frame: dict, host_s: float, buffer_s: float) -> InsoleSample:
        raw = frame["device_us"] / 1e6
        if self._last_raw_s is not None and raw < self._last_raw_s - CLOCK_WRAP_S / 2:
            self._wrap += CLOCK_WRAP_S
        self._last_raw_s = raw
        device_s = raw + self._wrap
        seq = frame["seq"]
        if self.last_seq is not None and seq > self.last_seq + 1:
            self.missing += seq - self.last_seq - 1
        self.last_seq = seq
        sample = InsoleSample(self.foot, seq, device_s, host_s, frame["pressure"], frame["accel"], frame["gyro"],
                              frame["flags"])
        self.clock.add(device_s, host_s)
        self.samples.append(sample)
        while self.samples and self.samples[0].host_s < host_s - buffer_s:
            self.samples.popleft()
        self.frames += 1
        self._rate_t.append(device_s)
        return sample

    def rate(self) -> float | None:
        """Pressure pictures per second over the last 200, by the insole's own clock."""
        t = self._rate_t
        if len(t) < 10 or t[-1] <= t[0]:
            return None
        return (len(t) - 1) / (t[-1] - t[0])


class _Chunks:
    """Reassembles a pressure picture sent in ten pieces (when one message cannot hold 74 bytes)."""

    def __init__(self):
        self.parts: dict[int, dict[int, bytes]] = {}

    def feed(self, packet: bytes) -> bytes | None:
        if len(packet) < 13:
            return None
        magic, version, kind, seq, index, count = struct.unpack_from("<HBBIHH", packet)
        if (magic, version, kind) != (0x4348, 1, 2) or index >= count:
            return None
        chunks = self.parts.setdefault(seq, {})
        chunks[index] = bytes(packet[12:])
        for old in [s for s in self.parts if s < seq - 20]:
            del self.parts[old]
        if len(chunks) != count:
            return None
        del self.parts[seq]
        return b"".join(chunks[i] for i in range(count))


class InsoleReceiver:
    """Finds, connects and reads both insoles in a background thread.

    Nothing here can stop the camera or the dashboard: every failure is kept as text in
    `status()` and the receiver tries again a few seconds later.
    """

    def __init__(self, rate_hz: int = 100, settle_us: int = 300, post_read_us: int = 0, buffer_seconds: float = 20.0,
                 names: dict | None = None, chunk_rate_hz: int | None = None):
        self.rate_hz = int(rate_hz)
        # Older firmware sends every picture in ten pieces; Bluetooth then carries fewer pictures.
        self.chunk_rate_hz = int(chunk_rate_hz) if chunk_rate_hz else self.rate_hz
        self.settle_us = int(settle_us)
        self.post_read_us = int(post_read_us)
        self.buffer_seconds = buffer_seconds
        self.names = dict(names or NAMES)
        self.links = {foot: FootLink(foot) for foot in FEET}
        self.error: str | None = None
        self.available = True
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    # ---- public, called from other threads ----

    def start(self) -> None:
        if self._thread is not None:
            return
        try:
            import bleak  # noqa: F401
        except ImportError:
            self.available = False
            self.error = "the Bluetooth library (bleak) is not installed"
            return
        self._thread = threading.Thread(target=self._run, name="insoles", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=8.0)
            self._thread = None

    def status(self) -> dict:
        feet = {}
        with self._lock:
            for foot, link in self.links.items():
                rate = link.rate()
                age = (time.perf_counter() - link.samples[-1].host_s) if link.samples else None
                feet[foot] = {"state": link.state, "address": link.address, "error": link.error,
                              "transport": link.transport, "requested_hz": link.requested_hz,
                              "rate_hz": round(rate, 1) if rate else None, "frames": link.frames,
                              "missing": link.missing, "damaged": link.damaged,
                              "silent_s": round(age, 1) if age is not None and age > 1.0 else None}
        return {"available": self.available, "error": self.error, "feet": feet}

    def latest(self) -> dict:
        """Newest pressure picture per foot (raw counts), for the live view."""
        out = {}
        with self._lock:
            for foot, link in self.links.items():
                if link.samples and time.perf_counter() - link.samples[-1].host_s < 1.0:
                    out[foot] = list(link.samples[-1].pressure)
        return out

    def window(self, host_t0: float, host_t1: float) -> dict:
        """Pressure pictures of both feet between two laptop times, with each foot's clock offset.

        Returns {foot: {"samples": [...], "offset": laptop - insole clock, ...}}."""
        out = {}
        with self._lock:
            for foot, link in self.links.items():
                offset = link.clock.offset
                if offset is None:
                    continue
                samples = [s for s in link.samples if host_t0 <= s.device_s + offset <= host_t1]
                if samples:
                    out[foot] = {"samples": samples, "offset": offset, "address": link.address,
                                 "transport": link.transport, "requested_hz": link.requested_hz,
                                 "rate_hz": link.rate(), "missing_total": link.missing}
        return out

    def any_connected(self) -> bool:
        return any(link.state == "connected" for link in self.links.values())

    # ---- the Bluetooth thread ----

    def _run(self) -> None:
        try:
            asyncio.run(self._main())
        except Exception as exc:
            self.error = f"{type(exc).__name__}: {exc}"
            traceback.print_exc()

    async def _main(self) -> None:
        from bleak import BleakScanner

        tasks: dict[str, asyncio.Task] = {}
        while not self._stop.is_set():
            missing = [foot for foot in FEET if foot not in tasks or tasks[foot].done()]
            if missing:
                try:
                    found = await BleakScanner.discover(timeout=4.0, return_adv=True)
                    self.error = None
                except Exception as exc:
                    # Typically: Bluetooth is switched off on this laptop.
                    self.error = f"Bluetooth not usable: {type(exc).__name__}: {exc}"
                    found = {}
                    await asyncio.sleep(3.0)
                by_name = {}
                for device, adv in found.values():
                    name = adv.local_name or device.name or ""
                    by_name.setdefault(name, device)
                for foot in missing:
                    device = by_name.get(self.names[foot])
                    if device is None:
                        with self._lock:
                            link = self.links[foot]
                            link.state = "searching"
                        continue
                    tasks[foot] = asyncio.create_task(self._serve(foot, device))
            # While one insole is streaming, look for the other less often: scanning shares the radio
            # (the 4 s scan above costs the streaming insole pictures).
            await asyncio.sleep(0.5 if not missing else 8.0 if self.any_connected() else 1.0)
        for task in tasks.values():
            if not task.done():
                await asyncio.wait([task], timeout=6.0)

    async def _serve(self, foot: str, device) -> None:
        from bleak import BleakClient

        link = self.links[foot]
        disconnected = asyncio.Event()
        pending: dict[str, asyncio.Future] = {}
        text = bytearray()
        chunks = _Chunks()
        counter = [0]
        loop = asyncio.get_running_loop()

        def on_disconnect(_client):
            loop.call_soon_threadsafe(disconnected.set)

        def on_data(_sender, value: bytearray):
            host_s = time.perf_counter()
            data = bytes(value)
            if data[:2] == b"MS":
                frame = parse_frame(data)
            elif data[:2] == CHUNK_MAGIC:
                whole = chunks.feed(data)
                if whole is None:
                    return
                frame = parse_frame(whole)
            else:
                text.extend(data)
                while b"\n" in text:
                    line, _, rest = text.partition(b"\n")
                    text[:] = rest
                    try:
                        import json

                        answer = json.loads(line)
                    except ValueError:
                        continue
                    future = pending.get(str(answer.get("id")))
                    if future is not None and not future.done():
                        future.set_result(answer)
                if len(text) > 4096:
                    text.clear()
                return
            with self._lock:
                if frame is None:
                    link.damaged += 1
                else:
                    link.accept(frame, host_s, self.buffer_seconds)

        client = BleakClient(device, disconnected_callback=on_disconnect)

        async def command(cmd: str, **fields) -> dict:
            import json

            counter[0] += 1
            request = f"coach-{counter[0]}"
            future = loop.create_future()
            pending[request] = future
            payload = (json.dumps({"id": request, "cmd": cmd, **fields}, separators=(",", ":")) + "\n").encode()
            size = max(20, min(512, (client.mtu_size or 23) - 3))
            try:
                for i in range(0, len(payload), size):
                    await client.write_gatt_char(RX, payload[i:i + size], response=True)
                answer = await asyncio.wait_for(future, 5.0)
            finally:
                pending.pop(request, None)
            if not answer.get("ok"):
                raise RuntimeError(f"{cmd}: {(answer.get('error') or {}).get('message', answer)}")
            return answer

        with self._lock:
            link.state, link.address, link.error = "connecting", device.address, None
            link.reset_stream()
        try:
            await client.connect(timeout=15.0)
            await client.start_notify(TX, on_data)
            status = (await command("get_status")).get("status", {})
            if status.get("recording"):
                await command("stop_recording")
            mtu = client.mtu_size or 23
            transport = "chunks"
            # Only newer firmware knows "frame" (its get_status names the transport). The insole
            # itself refuses it when the negotiated message size is too small.
            if "transport" in status and mtu >= FRAME_SIZE + 3:
                try:
                    await command("set_transport", mode="frame")
                    transport = "frame"
                except Exception:
                    transport = "chunks"
            # In ten pieces per picture Bluetooth carries fewer pictures per second.
            rate = self.rate_hz if transport == "frame" else min(self.rate_hz, self.chunk_rate_hz)
            await command("set_sampling", rate_hz=rate, settle_us=self.settle_us, post_read_us=self.post_read_us,
                          keep_awake=True)
            with self._lock:
                link.transport, link.mtu, link.requested_hz = transport, mtu, rate
                link.reset_stream()
            await command("start_recording")
            with self._lock:
                link.state, link.connected_at = "connected", time.perf_counter()
            # While the other insole is being connected, this one stops sending. Seen on the
            # laptop on 06.12: with the left insole streaming (250 Bluetooth packets a second),
            # connecting the right one was aborted every time, and the left lost half its pictures.
            paused = False
            while not self._stop.is_set() and not disconnected.is_set():
                with self._lock:
                    other_connecting = any(l.state == "connecting" for f, l in self.links.items() if f != foot)
                if other_connecting and not paused:
                    try:
                        await command("stop_recording")
                        paused = True
                    except Exception:
                        pass
                elif paused and not other_connecting:
                    with self._lock:
                        link.reset_stream()
                    await command("start_recording")
                    paused = False
                await asyncio.sleep(0.25)
            if disconnected.is_set():
                raise RuntimeError("the Bluetooth connection was lost")
        except Exception as exc:
            with self._lock:
                link.error = f"{type(exc).__name__}: {exc}"
        finally:
            if client.is_connected:
                try:
                    await command("stop_recording")
                except Exception:
                    pass
                try:
                    await client.disconnect()
                except Exception:
                    pass
            with self._lock:
                link.state = "off" if self._stop.is_set() else "searching"
        if not self._stop.is_set():
            await asyncio.sleep(2.0)


def write_insoles_csv(path: Path, feet: dict, to_clip_time) -> dict:
    """Write the pressure pictures of a clip. `to_clip_time(foot, device_s)` gives the clip's time.

    Columns: foot, seq, t (clip clock, as the video's frames_*.csv), device_s (insole clock),
    host_s (laptop clock at arrival), flags, p0..p15 (raw counts per channel), ax ay az gx gy gz (raw).
    Returns a summary per foot for meta.json.
    """
    import csv

    summary = {}
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["foot", "seq", "t", "device_s", "host_s", "flags", *[f"p{k}" for k in range(16)],
                         "ax", "ay", "az", "gx", "gy", "gz"])
        for foot, info in feet.items():
            samples = info["samples"]
            for s in samples:
                imu = list(s.accel) + list(s.gyro) if s.accel is not None else [""] * 6
                writer.writerow([foot, s.seq, f"{to_clip_time(foot, s.device_s):.6f}", f"{s.device_s:.6f}",
                                 f"{s.host_s:.6f}", s.flags, *s.pressure, *imu])
            span = samples[-1].device_s - samples[0].device_s
            gaps = sum(max(0, b.seq - a.seq - 1) for a, b in zip(samples, samples[1:]))
            summary[foot] = {"frames": len(samples), "missing": gaps,
                             "rate_hz": round((len(samples) - 1) / span, 1) if span > 0 else None,
                             "requested_hz": info.get("requested_hz"), "transport": info.get("transport")}
    return summary
