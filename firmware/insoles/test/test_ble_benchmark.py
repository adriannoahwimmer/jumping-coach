"""Receiver checks need no BLE hardware or third-party packages."""
import binascii
import asyncio
from contextlib import redirect_stdout
import io
from pathlib import Path
import struct
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from ble_benchmark import Capture, Session, summarize_results


def packets(sequence=0, timestamp=10000, flags=0):
    frame = bytearray(74)
    struct.pack_into("<HBBBBIQQ", frame, 0, 0x534D, 1, 1, flags, 0,
                     sequence, timestamp, 1700000000000)
    struct.pack_into("<H", frame, 72, binascii.crc_hqx(frame[:72], 0xFFFF))
    return [struct.pack("<HBBIHH", 0x4348, 1, 2, sequence, i, 10) + frame[i*8:i*8+8]
            for i in range(10)]


class CaptureTests(unittest.TestCase):
    def test_reassembles_out_of_order_and_detects_sequence_loss(self):
        capture = Capture()
        for seq in (0, 2):
            for packet in reversed(packets(seq, (seq + 1) * 10000)):
                capture.feed(packet, seq)
        result = capture.summary(1, 10)
        self.assertEqual(result["complete_crc_valid_frames"], 2)
        self.assertEqual(result["observed_missing_frames"], 1)
        self.assertFalse(result["transport_pass"])

    def test_crc_corruption_is_not_counted_as_delivered(self):
        capture = Capture()
        damaged = packets()
        damaged[3] = damaged[3][:-1] + bytes([damaged[3][-1] ^ 1])
        for packet in damaged:
            capture.feed(packet, 0)
        self.assertEqual(capture.errors["crc_failure"], 1)
        self.assertFalse(capture.frames)

    def test_incomplete_tail_and_unavailable_imu(self):
        capture = Capture()
        for packet in packets(flags=1):
            capture.feed(packet, 0)
        capture.feed(packets(1)[0], 0)
        result = capture.summary(1, 1)
        self.assertEqual(result["observed_missing_frames"], 1)
        self.assertEqual(result["imu_unavailable_frames"], 1)
        self.assertFalse(result["imu_present"])

    def test_micros_wrap_is_not_a_huge_gap(self):
        capture = Capture()
        for seq, timestamp in ((0, 0xFFFFFF00), (1, 9744)):
            for packet in packets(seq, timestamp):
                capture.feed(packet, seq)
        result = capture.summary(1, 2)
        self.assertEqual(result["device_interval_median_ms"], 10)
        self.assertTrue(result["transport_pass"])

    def test_truncated_chunk_is_rejected(self):
        capture = Capture()
        capture.feed(packets()[0][:-1], 0)
        self.assertEqual(capture.errors["invalid_chunk_length"], 1)

    def test_whole_frames_need_one_notification_and_same_crc(self):
        capture = Capture("frame")
        for seq in range(2):
            capture.feed(b"".join(p[12:] for p in packets(seq, (seq + 1) * 100000)), seq)
        result = capture.summary(1, 2)
        self.assertEqual(result["complete_crc_valid_frames"], 2)
        self.assertEqual(result["notification_values_per_s"], 2)
        self.assertEqual(result["notification_value_bytes_per_s"], 148)
        self.assertTrue(result["transport_pass"])

    def test_whole_frame_corruption_and_truncation_are_rejected(self):
        capture = Capture("frame")
        frame = b"".join(p[12:] for p in packets())
        capture.feed(frame[:-1], 0)
        capture.feed(frame[:-1] + bytes([frame[-1] ^ 1]), 0)
        self.assertEqual(capture.errors["invalid_frame"], 1)
        self.assertEqual(capture.errors["crc_failure"], 1)
        self.assertFalse(capture.frames)

    def test_unexpected_format_cannot_pass_the_transport_comparison(self):
        raw_capture = Capture("frame")
        raw_capture.feed(packets()[0], 0)
        chunks_capture = Capture()
        chunks_capture.feed(b"".join(p[12:] for p in packets()), 0)
        self.assertEqual(raw_capture.errors["unexpected_transport"], 1)
        self.assertEqual(chunks_capture.errors["unexpected_transport"], 1)


class FakeClient:
    def __init__(self, mtu=517, fail=False):
        self._mtu = mtu
        self.is_connected = True
        self.fail = fail
        self.writes = []
        self.payload = bytearray()
        self.session = None

    @property
    def mtu_size(self):
        if not self.is_connected:
            raise AssertionError("WinRT MTU not available after disconnect")
        return self._mtu

    async def write_gatt_char(self, _uuid, data, response):
        self.writes.append(data)
        if self.fail:
            raise RuntimeError("Unreachable")
        self.payload.extend(data)
        if b"\n" in self.payload:
            self.session.notification(None, b'{"id":"bench-1","ok":true}\n')


class SessionTests(unittest.IsolatedAsyncioTestCase):
    def session(self, mtu=517, fail=False):
        client = FakeClient(mtu, fail)
        session = Session(SimpleNamespace(address="test-address"), "test-foot", client=client)
        session.mtu = client.mtu_size
        client.session = session
        return session

    async def test_large_mtu_sends_one_command_write(self):
        session = self.session()
        await session.command("stop_recording")
        self.assertEqual(len(session.client.writes), 1)
        self.assertGreater(len(session.client.writes[0]), 20)

    async def test_whole_frame_notifications_reach_capture_not_json_parser(self):
        session = self.session()
        session.capture = Capture("frame")
        session.notification(None, b"".join(p[12:] for p in packets()))
        self.assertEqual(len(session.capture.frames), 1)
        self.assertFalse(session.json_buffer)

    async def test_minimum_mtu_still_fragments_commands(self):
        session = self.session(mtu=23)
        await session.command("stop_recording")
        self.assertGreater(len(session.client.writes), 1)
        self.assertTrue(all(len(part) <= 20 for part in session.client.writes))

    async def test_write_failure_identifies_command_and_is_not_retried(self):
        session = self.session(fail=True)
        with self.assertRaisesRegex(RuntimeError, "test-foot.*stop_recording.*bench-1.*Unreachable"):
            await session.command("stop_recording")
        self.assertEqual(len(session.client.writes), 1)
        self.assertTrue(session.command_failed)
        self.assertFalse(session.pending)

    async def test_failed_stop_preserves_partial_capture_and_forces_failure(self):
        session = self.session()

        async def command(cmd, **_fields):
            if cmd == "start_recording":
                for seq in range(2):
                    for packet in packets(seq, (seq + 1) * 100000):
                        session.notification(None, packet)
            if cmd == "stop_recording":
                raise RuntimeError("Unreachable")
            return {"ok": True}

        session.command = command
        args = SimpleNamespace(settle_us=1000, post_read_us=0, seconds=0)
        with redirect_stdout(io.StringIO()):
            result = await session.measure(10, args)
        self.assertEqual(result["complete_crc_valid_frames"], 2)
        self.assertEqual(result["failed_phase"], "stop_recording")
        self.assertFalse(result["stage_complete"])
        self.assertFalse(result["transport_pass"])
        self.assertIsNone(session.capture)

    async def test_disconnect_ends_capture_without_waiting_for_stage_timeout(self):
        session = self.session()

        async def command(cmd, **_fields):
            if cmd == "start_recording":
                session.client.is_connected = False
                session.disconnected.set()
            return {"ok": True}

        session.command = command
        args = SimpleNamespace(settle_us=1000, post_read_us=0, seconds=60)
        with redirect_stdout(io.StringIO()):
            result = await asyncio.wait_for(session.measure(10, args), 1)
        self.assertEqual(result["failed_phase"], "capture")
        self.assertEqual(result["mtu"], 517)
        self.assertFalse(result["transport_pass"])

    async def test_joint_summary_keeps_success_and_excludes_failed_peer(self):
        results = [dict(device="left", stage_complete=True, transport_pass=True,
                        imu_present=True, requested_hz=10),
                   dict(device="right", stage_complete=False, transport_pass=True,
                        imu_present=True, requested_hz=10)]
        result = summarize_results(results, ["left", "right"], [10], "stop failed")
        self.assertEqual(len(result["results"]), 2)
        self.assertEqual(result["highest_passing_requested_hz_per_device"]["left"], 10)
        self.assertIsNone(result["highest_joint_passing_requested_hz"])


if __name__ == "__main__":
    unittest.main()
