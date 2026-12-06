"""Pressure insoles: reading the firmware's frames, clocks, contact and flight detection, and the
result of a real recorded jump with made-up insole data added."""
from __future__ import annotations

import csv
import json
import shutil
from pathlib import Path

import pytest

from app.analysis.insoles import analyse_insoles, insole_result, load_insoles
from app.ingest.insoles import ClockMap, FootLink, _Chunks, build_frame, parse_frame, write_insoles_csv
from tests.insole_synth import write_synthetic

JUMPS = Path(__file__).resolve().parent.parent / "data" / "jumps"


def test_frame_round_trip_and_damaged_frames_are_refused():
    frame = build_frame(42, 3_000_000, list(range(100, 116)), (1, -2, 16384), (4, 5, -6))
    assert len(frame) == 74
    d = parse_frame(frame)
    assert d["seq"] == 42 and d["device_us"] == 3_000_000
    assert d["pressure"] == tuple(range(100, 116))
    assert d["accel"] == (1, -2, 16384) and d["gyro"] == (4, 5, -6)
    broken = bytearray(frame)
    broken[30] ^= 0x01
    assert parse_frame(bytes(broken)) is None            # CRC catches a flipped bit
    assert parse_frame(frame[:73]) is None
    assert parse_frame(build_frame(1, 0, [0] * 16, flags=1))["accel"] is None   # motion sensor missing


def test_a_frame_in_ten_pieces_is_put_back_together():
    frame = build_frame(7, 123, [5] * 16)
    pieces = []
    for index in range(10):
        part = frame[8 * index:8 * index + 8]
        pieces.append(b"HC" + bytes([1, 2]) + (7).to_bytes(4, "little") + index.to_bytes(2, "little")
                      + (10).to_bytes(2, "little") + part)
    chunks = _Chunks()
    out = [chunks.feed(p) for p in reversed(pieces)]      # order does not matter
    assert out[:-1] == [None] * 9
    assert parse_frame(out[-1])["seq"] == 7


def test_clock_offset_is_the_smallest_difference_and_forgets_old_ones():
    clock = ClockMap(window_s=1.0)
    for i, delay in enumerate([0.030, 0.008, 0.050, 0.012]):
        clock.add(i * 0.1, 100.0 + i * 0.1 + delay)
    assert clock.offset == pytest.approx(100.008)
    clock.add(5.0, 105.0 + 0.020)                       # 4 s later: the old minimum has expired
    assert clock.offset == pytest.approx(100.020)


def test_insole_clock_wraps_after_71_minutes_without_jumping_back():
    link = FootLink("left")
    near_end = 2 ** 32 - 5_000
    link.accept(parse_frame(build_frame(1, near_end, [0] * 16)), 10.0, 20.0)
    link.accept(parse_frame(build_frame(2, 5_000, [0] * 16)), 10.01, 20.0)
    a, b = link.samples
    assert b.device_s - a.device_s == pytest.approx(0.010, abs=1e-6)


def test_flight_contact_and_shares_of_a_made_up_jump(tmp_path):
    # Left foot leaves at 2.000 s, right at 2.012 s; landing 2.490 / 2.500 s; 25 pictures per second, two lost.
    write_synthetic(tmp_path)
    a = analyse_insoles(load_insoles(tmp_path), t_hint=2.0)
    fl = a["flight"]
    assert fl["pushing"] == ["left", "right"]
    assert fl["takeoff"] == pytest.approx(2.012, abs=0.01)
    assert fl["landing"] == pytest.approx(2.490, abs=0.01)
    assert fl["flight_s"] == pytest.approx(0.478, abs=0.012)
    for foot, (off, on) in {"left": (2.0, 2.49), "right": (2.012, 2.5)}.items():
        assert fl["per_foot"][foot]["takeoff"] == pytest.approx(off, abs=0.01)
        assert fl["per_foot"][foot]["landing"] == pytest.approx(on, abs=0.01)
    assert fl["contact_s"] is None                       # standing from the start of the clip
    assert fl["left_share"] == pytest.approx(0.5, abs=0.03)
    assert fl["push"]["left"]["front"] > 0.7             # the push ends on the forefoot


def test_one_foot_takeoff_counts_only_the_pushing_foot(tmp_path):
    write_synthetic(tmp_path, takeoff=(1.8, 2.0), landing=(2.45, 2.45))
    fl = analyse_insoles(load_insoles(tmp_path))["flight"]
    assert fl["pushing"] == ["right"]
    assert fl["takeoff"] == pytest.approx(2.0, abs=0.01)
    assert "left_share" not in fl


def test_csv_written_by_the_receiver_reads_back(tmp_path):
    link = FootLink("right")
    for i in range(30):
        link.accept(parse_frame(build_frame(i, 1_000_000 + 10_000 * i, [i] * 16)), 50.0 + 0.01 * i, 20.0)
    feet = {"right": {"samples": list(link.samples), "offset": 49.0, "requested_hz": 100, "transport": "frame"}}
    summary = write_insoles_csv(tmp_path / "insoles.csv", feet, lambda foot, s: s + 49.0 - 40.0)
    assert summary["right"]["frames"] == 30 and summary["right"]["missing"] == 0
    assert summary["right"]["rate_hz"] == pytest.approx(100.0)
    data = load_insoles(tmp_path)
    assert data["right"]["t"][0] == pytest.approx(10.0)
    assert data["right"]["p"][5][3] == 5


def _recorded_jump():
    for folder in sorted(JUMPS.glob("*_*"), reverse=True):
        try:
            result = json.loads((folder / "result.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if result.get("status") == "ok" and (folder / "meta.json").exists() and "analysis" in result:
            return folder, result
    pytest.skip("no recorded jump in data/jumps")


def test_a_recorded_jump_with_insoles_gets_their_flight_lanes_and_card(tmp_path):
    from app import pipeline
    from app.config import load_settings

    src, old = _recorded_jump()
    folder = tmp_path / src.name
    shutil.copytree(src, folder, ignore=shutil.ignore_patterns("*.mp4", "*.jpg", "depth.npz"))
    t_off, t_land = old["analysis"]["t_takeoff_abs"], old["analysis"]["t_landing_abs"]
    write_synthetic(folder, landing=(2.0 + t_land - t_off, 2.012 + t_land - t_off))
    rows = list(csv.reader((folder / "insoles.csv").open(encoding="utf-8")))
    shift = t_off - 2.0 + 0.015                           # insoles 15 ms after the video's takeoff
    with (folder / "insoles.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(rows[0])
        for row in rows[1:]:
            row[2] = f"{float(row[2]) + shift:.6f}"
            writer.writerow(row)
    result = pipeline.reanalyse_folder(folder, load_settings())
    assert result["status"] == "ok"
    ins = result["insoles"]
    assert ins["flight"]["video_takeoff_diff_ms"] == pytest.approx(-27, abs=8)
    assert ins["flight"]["flight_ms"] == pytest.approx(1000 * (t_land - t_off) - 12, abs=15)
    assert set(result["phases"]["soles"]) == {"left", "right"}
    assert any(h["key"] == "insoles" for h in result["heights"])
    assert result["headline"]["key"] != "insoles"        # the headline stays a measured distance
    series = json.loads((folder / "insoles_series.json").read_text(encoding="utf-8"))
    assert set(series["feet"]) == {"left", "right"} and len(series["feet"]["left"]["zones"][0]) == 16


def test_damaged_insole_data_never_breaks_the_video_result(tmp_path):
    from app import pipeline
    from app.config import load_settings

    src, _ = _recorded_jump()
    folder = tmp_path / src.name
    shutil.copytree(src, folder, ignore=shutil.ignore_patterns("*.mp4", "*.jpg", "depth.npz"))
    (folder / "insoles.csv").write_text("foot,seq,t\nleft,1,not-a-number\n", encoding="utf-8")
    result = pipeline.reanalyse_folder(folder, load_settings())
    assert result["status"] == "ok" and "insoles" not in result


def test_without_insoles_nothing_changes(tmp_path):
    from app import pipeline
    from app.config import load_settings

    src, _ = _recorded_jump()
    folder = tmp_path / src.name
    shutil.copytree(src, folder, ignore=shutil.ignore_patterns("*.mp4", "*.jpg", "depth.npz", "insoles*"))
    result = pipeline.reanalyse_folder(folder, load_settings())
    assert "insoles" not in result and "soles" not in result["phases"]
    assert insole_result(folder, {}, 0.0) is None
