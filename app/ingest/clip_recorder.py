"""Rolling buffer of the last seconds of video, and saving a window of it as a clip.

Frames are kept JPEG-compressed in memory, so ten seconds of both camera streams fit in
well under 100 MB. Saving writes, per stream, `video_<stream>.mp4` (H.264, plays in a
browser) and `frames_<stream>.csv` with the exact timestamp of every frame.
"""
from __future__ import annotations

import csv
import shutil
import subprocess
import threading
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

from app.config import JUMPS_DIR
from app.ingest.frame_source import Frame, rotate_image


@dataclass(slots=True)
class EncodedFrame:
    seq: int
    t: float
    jpeg: bytes
    rotate: int = 0   # rotation still to apply when the picture is used

    def decode(self, color: bool = True) -> np.ndarray:
        flag = cv2.IMREAD_COLOR if color else cv2.IMREAD_GRAYSCALE
        return rotate_image(cv2.imdecode(np.frombuffer(self.jpeg, np.uint8), flag), self.rotate)


class ClipRecorder:
    def __init__(self, buffer_seconds: float = 10.0, jpeg_quality: int = 90):
        self.buffer_seconds = buffer_seconds
        self._params = [cv2.IMWRITE_JPEG_QUALITY, int(jpeg_quality)]
        self._buffers: dict[str, deque[EncodedFrame]] = {}
        self._lock = threading.Lock()

    def push(self, frame: Frame) -> None:
        if frame.jpeg is not None:
            # Already compressed by the camera: just keep the bytes.
            item = EncodedFrame(frame.seq, frame.t, frame.jpeg, frame.rotate)
        else:
            ok, jpeg = cv2.imencode(".jpg", frame.image, self._params)
            if not ok:
                return
            item = EncodedFrame(frame.seq, frame.t, jpeg.tobytes())
        with self._lock:
            buf = self._buffers.setdefault(frame.stream, deque())
            buf.append(item)
            while buf and buf[0].t < frame.t - self.buffer_seconds:
                buf.popleft()

    def latest_time(self) -> float | None:
        with self._lock:
            times = [buf[-1].t for buf in self._buffers.values() if buf]
        return max(times) if times else None

    def snapshot(self, t_start: float | None = None, t_end: float | None = None) -> dict[str, list[EncodedFrame]]:
        """Copy of the buffered frames, optionally limited to a time window."""
        with self._lock:
            out = {}
            for name, buf in self._buffers.items():
                frames = [f for f in buf
                          if (t_start is None or f.t >= t_start) and (t_end is None or f.t <= t_end)]
                if frames:
                    out[name] = frames
        return out


def new_jump_folder(base: Path = JUMPS_DIR, now: datetime | None = None) -> Path:
    """data/jumps/<YYYYMMDD-HHMMSS>_<nnn>, numbered per day."""
    now = now or datetime.now()
    base.mkdir(parents=True, exist_ok=True)
    day = now.strftime("%Y%m%d")
    numbers = [int(p.name.rsplit("_", 1)[1]) for p in base.glob(f"{day}-*_*")
               if p.is_dir() and p.name.rsplit("_", 1)[1].isdigit()]
    folder = base / f"{now.strftime('%Y%m%d-%H%M%S')}_{max(numbers, default=0) + 1:03d}"
    folder.mkdir()
    return folder


def ffmpeg_path() -> str:
    path = shutil.which("ffmpeg")
    if not path:
        raise RuntimeError("ffmpeg was not found on PATH; it is needed to write video clips")
    return path


_TRANSPOSE = {0: "", 90: "transpose=1,", 180: "hflip,vflip,", 270: "transpose=2,"}


def write_mp4(jpegs: list[bytes], path: Path, fps: float, rotate: int = 0, preset: str = "veryfast") -> None:
    """Encode a list of JPEG images as H.264 mp4 (even dimensions, browser playable).

    The file appears under its name only when it is complete, so a reader never sees half
    a video.
    """
    tmp = path.with_name("tmp_" + path.name)
    cmd = [
        ffmpeg_path(), "-loglevel", "error", "-y",
        "-f", "image2pipe", "-framerate", f"{fps:.3f}", "-c:v", "mjpeg", "-i", "-",
        "-vf", _TRANSPOSE[int(rotate) % 360] + "pad=ceil(iw/2)*2:ceil(ih/2)*2",
        "-c:v", "libx264", "-preset", preset, "-crf", "18", "-pix_fmt", "yuv420p",
        "-movflags", "+faststart", str(tmp),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    _, err = proc.communicate(b"".join(jpegs))
    if proc.returncode != 0:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"ffmpeg failed: {err.decode(errors='replace')[:500]}")
    tmp.replace(path)


def clip_summary(frames_by_stream: dict[str, list[EncodedFrame]]) -> dict[str, dict]:
    """What a clip holds per stream (frames, rate, duration, dropped pictures), before anything is written."""
    summary = {}
    for name, frames in frames_by_stream.items():
        if len(frames) < 2:
            continue
        duration = frames[-1].t - frames[0].t
        fps = (len(frames) - 1) / duration if duration > 0 else 30.0
        expected = frames[-1].seq - frames[0].seq + 1
        summary[name] = {
            "frames": len(frames),
            "fps": round(fps, 2),
            "duration_s": round(duration, 3),
            "t_start": round(frames[0].t, 6),
            "t_end": round(frames[-1].t, 6),
            "dropped": expected - len(frames),
        }
    return summary


def save_clip(frames_by_stream: dict[str, list[EncodedFrame]], folder: Path) -> dict[str, dict]:
    """Write every stream of a clip into `folder`. Returns a summary per stream.

    The frame times are written first, then the video. Long clips are encoded with the
    fastest setting: the wait matters more than the file size.
    """
    summary = clip_summary(frames_by_stream)
    for name, frames in frames_by_stream.items():
        if name not in summary:
            continue
        with (folder / f"frames_{name}.csv").open("w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(["index", "seq", "t"])
            for i, f in enumerate(frames):
                writer.writerow([i, f.seq, f"{f.t:.6f}"])
        preset = "ultrafast" if summary[name]["duration_s"] > 7.0 else "veryfast"
        duration = frames[-1].t - frames[0].t
        fps = (len(frames) - 1) / duration if duration > 0 else 30.0
        write_mp4([f.jpeg for f in frames], folder / f"video_{name}.mp4", fps, rotate=frames[0].rotate, preset=preset)
    return summary
