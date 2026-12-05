"""Key pictures must show the video frame that belongs to the skeleton sample.

Regression test: clips recorded with the camera are analysed only around the jump, so the
skeleton starts later than the video. The pictures were once picked by counting frames and
showed a moment about 0.7 s too early, with the skeleton drawn somewhere else.
"""
from __future__ import annotations

import cv2
import numpy as np

from app.analysis.pose import LANDMARKS, PoseSeries
from app.ingest.clip_recorder import write_mp4
from app.pipeline import pose_row_at, render_keyframes

FPS = 30.0
T_START = 100.0          # camera clock at the first frame
WIDTH, HEIGHT = 96, 64


def _clip(folder, frames: int) -> list[float]:
    """A video whose brightness tells the frame number: frame i is uniformly 4*i grey."""
    jpegs = []
    for i in range(frames):
        ok, jpeg = cv2.imencode(".jpg", np.full((HEIGHT, WIDTH, 3), 4 * i, np.uint8))
        assert ok
        jpegs.append(jpeg.tobytes())
    write_mp4(jpegs, folder / "video_color.mp4", FPS)
    times = [T_START + i / FPS for i in range(frames)]
    with (folder / "frames_color.csv").open("w", encoding="utf-8", newline="") as fh:
        fh.write("index,seq,t\n")
        for i, t in enumerate(times):
            fh.write(f"{i},{i},{t:.6f}\n")
    return times


def _pose(times: list[float]) -> PoseSeries:
    n = len(times)
    # No valid skeleton: nothing is drawn, so the brightness of the picture stays readable.
    return PoseSeries("color", WIDTH, HEIGHT, np.array(times), np.full((n, len(LANDMARKS), 2), np.nan),
                      np.zeros((n, len(LANDMARKS))), np.zeros((n, len(LANDMARKS))), np.zeros(n, bool))


def test_key_picture_is_taken_at_the_time_of_the_skeleton_not_by_counting(tmp_path):
    times = _clip(tmp_path, 50)
    pose = _pose(times[20:45])                 # the skeleton covers only frames 20..44
    moments = [{"key": "takeoff", "name": "Takeoff", "time": times[30], "t_rel": 0.0, "lines": []},
               {"key": "start", "name": "Start", "time": times[22] + 0.004, "t_rel": -0.27, "lines": []}]
    out = render_keyframes(tmp_path, pose, moments, "left", 1, None)
    assert [k["key"] for k in out] == ["takeoff", "start"]
    for key, frame in (("takeoff", 30), ("start", 22)):
        picture = cv2.imread(str(tmp_path / f"key_{key}.jpg"))
        assert abs(float(picture.mean()) - 4 * frame) < 3.0, f"{key}: picture is not frame {frame}"


def test_skeleton_row_is_found_by_time_and_missing_outside_the_analysed_part():
    times = [T_START + i / FPS for i in range(50)]
    pose = _pose(times[20:45])
    assert pose_row_at(pose, times[20]) == 0
    assert pose_row_at(pose, times[33]) == 13
    assert pose_row_at(pose, times[5]) is None       # before the analysed part: no skeleton
    assert pose_row_at(pose, times[48]) is None


def test_the_start_module_can_be_loaded():
    """start.bat runs app.main; a typing mistake there would only show up at the hackathon table."""
    import app.main

    assert callable(app.main.main)
