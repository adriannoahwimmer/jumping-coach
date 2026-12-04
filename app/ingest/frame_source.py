"""Frame sources: one interface for the OAK camera, video files and webcams.

Everything downstream (recording, skeleton, dashboard) only sees `Frame` objects, so the
camera can be swapped for a recorded clip without touching the analysis.
"""
from __future__ import annotations

import csv
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import cv2
import numpy as np

from app.config import Settings

VIDEO_SUFFIXES = {".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v"}


class Frame:
    """One picture from a source.

    Frames from the OAK arrive JPEG-compressed by the camera itself (`jpeg`); the pixel
    array is only decoded when somebody asks for `image`. Frames from files and webcams
    carry the pixel array directly.
    """

    __slots__ = ("stream", "seq", "t", "jpeg", "rotate", "color", "_image")

    def __init__(self, stream: str, seq: int, t: float, image: np.ndarray | None = None,
                 jpeg: bytes | None = None, rotate: int = 0, color: bool = True):
        self.stream = stream      # "color", "mono" or "video"
        self.seq = seq            # frame counter of the source; gaps mean dropped frames
        self.t = t                # seconds on the source's clock (device clock for the OAK)
        self.jpeg = jpeg          # camera-compressed picture, not yet rotated
        self.rotate = rotate      # rotation still to apply to `jpeg`
        self.color = color
        self._image = image       # BGR or single channel, already rotated

    @property
    def image(self) -> np.ndarray:
        if self._image is None:
            flag = cv2.IMREAD_COLOR if self.color else cv2.IMREAD_GRAYSCALE
            self._image = rotate_image(cv2.imdecode(np.frombuffer(self.jpeg, np.uint8), flag), self.rotate)
        return self._image

    def preview(self, reduce: int = 2) -> np.ndarray:
        """A fresh, reduced copy for the live view (1/2 or 1/4 size).

        For camera-compressed frames the JPEG is decoded directly at the reduced size,
        which is several times cheaper than decoding in full and shrinking afterwards.
        """
        if self.jpeg is not None and self._image is None and reduce in (2, 4):
            flags = {(True, 2): cv2.IMREAD_REDUCED_COLOR_2, (True, 4): cv2.IMREAD_REDUCED_COLOR_4,
                     (False, 2): cv2.IMREAD_REDUCED_GRAYSCALE_2, (False, 4): cv2.IMREAD_REDUCED_GRAYSCALE_4}
            small = cv2.imdecode(np.frombuffer(self.jpeg, np.uint8), flags[(self.color, reduce)])
            return rotate_image(small, self.rotate)
        image = self.image
        if reduce > 1:
            h, w = image.shape[:2]
            return cv2.resize(image, (w // reduce, h // reduce), interpolation=cv2.INTER_AREA)
        return image.copy()


@dataclass(slots=True)
class StreamInfo:
    name: str
    fps: float
    width: int
    height: int
    color: bool


class EndOfStream(Exception):
    """Raised by file sources when there are no more frames."""


class FrameSource(Protocol):
    live: bool
    streams: dict[str, StreamInfo]

    def start(self) -> None: ...

    def read(self) -> list[Frame]:
        """Frames that arrived since the last call, oldest first. May be empty."""
        ...

    def stop(self) -> None: ...


_ROTATIONS = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}


def rotate_image(image: np.ndarray, degrees: int) -> np.ndarray:
    degrees = int(degrees) % 360
    if degrees == 0:
        return image
    if degrees not in _ROTATIONS:
        raise ValueError(f"rotation must be 0, 90, 180 or 270, got {degrees}")
    return cv2.rotate(image, _ROTATIONS[degrees])


def rotated_size(width: int, height: int, degrees: int) -> tuple[int, int]:
    return (height, width) if int(degrees) % 180 == 90 else (width, height)


def read_frame_times(path: Path) -> list[float] | None:
    """Per-frame timestamps written next to a clip, if present."""
    if not path.exists():
        return None
    with path.open(newline="", encoding="utf-8") as fh:
        return [float(row["t"]) for row in csv.DictReader(fh)]


class VideoFileSource:
    """One or more video files played as streams. Used for replay and for phone clips.

    `files` maps stream name -> video path. When a `frames_<stream>.csv` file sits next to
    the video (as written by the clip recorder), its timestamps are used; otherwise the
    timestamps stored in the video file are used.
    """

    live = False

    def __init__(self, files: dict[str, Path], rotate: int = 0, realtime: bool = False):
        self.files = {name: Path(p) for name, p in files.items()}
        self.rotate = rotate
        self.realtime = realtime
        self.streams: dict[str, StreamInfo] = {}
        self._caps: dict[str, cv2.VideoCapture] = {}
        self._times: dict[str, list[float] | None] = {}
        self._seq: dict[str, int] = {}
        self._next: dict[str, Frame | None] = {}
        self._wall0: float | None = None
        self._t0: float | None = None

    def start(self) -> None:
        for name, path in self.files.items():
            cap = cv2.VideoCapture(str(path))
            if not cap.isOpened():
                raise FileNotFoundError(f"cannot open video: {path}")
            times = read_frame_times(path.with_name(f"frames_{name}.csv"))
            fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
            if times and len(times) > 1:
                fps = (len(times) - 1) / (times[-1] - times[0])
            w, h = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
            w, h = rotated_size(w, h, self.rotate)
            self._caps[name] = cap
            self._times[name] = times
            self._seq[name] = 0
            self.streams[name] = StreamInfo(name, float(fps), w, h, color=(name != "mono"))
            self._next[name] = self._decode(name)

    def _decode(self, name: str) -> Frame | None:
        cap = self._caps[name]
        pos_ms = cap.get(cv2.CAP_PROP_POS_MSEC)
        ok, image = cap.read()
        if not ok:
            return None
        i = self._seq[name]
        self._seq[name] = i + 1
        times = self._times[name]
        if times is not None and i < len(times):
            t = times[i]
        elif pos_ms > 0 or i == 0:
            t = pos_ms / 1000.0
        else:
            t = i / self.streams[name].fps
        if name == "mono" and image.ndim == 3:
            image = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        return Frame(name, i, t, rotate_image(image, self.rotate), color=(name != "mono"))

    def read(self) -> list[Frame]:
        pending = [(f.t, name) for name, f in self._next.items() if f is not None]
        if not pending:
            raise EndOfStream
        _, name = min(pending)
        frame = self._next[name]
        self._next[name] = self._decode(name)
        if self.realtime:
            now = time.monotonic()
            if self._wall0 is None:
                self._wall0, self._t0 = now, frame.t
            delay = (frame.t - self._t0) - (now - self._wall0)
            if delay > 0:
                time.sleep(delay)
        return [frame]

    def stop(self) -> None:
        for cap in self._caps.values():
            cap.release()
        self._caps.clear()


class WebcamSource:
    """A normal webcam through OpenCV. Fallback when the OAK is not available."""

    live = True

    def __init__(self, index: int = 0, rotate: int = 0):
        self.index = index
        self.rotate = rotate
        self.streams: dict[str, StreamInfo] = {}
        self._cap: cv2.VideoCapture | None = None
        self._seq = 0

    def start(self) -> None:
        cap = cv2.VideoCapture(self.index, cv2.CAP_DSHOW)
        if not cap.isOpened():
            raise RuntimeError(f"cannot open webcam {self.index}")
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
        self._cap = cap
        w, h = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        w, h = rotated_size(w, h, self.rotate)
        self.streams = {"video": StreamInfo("video", cap.get(cv2.CAP_PROP_FPS) or 30.0, w, h, True)}

    def read(self) -> list[Frame]:
        ok, image = self._cap.read()
        if not ok:
            time.sleep(0.01)
            return []
        frame = Frame("video", self._seq, time.monotonic(), rotate_image(image, self.rotate))
        self._seq += 1
        return [frame]

    def stop(self) -> None:
        if self._cap is not None:
            self._cap.release()
            self._cap = None


def jump_folder_files(folder: Path) -> dict[str, Path]:
    """Video files of a recorded jump, keyed by stream name."""
    files = {}
    for path in sorted(folder.glob("video_*.mp4")):
        files[path.stem.removeprefix("video_")] = path
    return files


def open_source(spec: str, settings: Settings, realtime: bool = False) -> FrameSource:
    """Create a frame source from a short description.

    "oak"            the OAK-D Lite camera
    "webcam" / "webcam:1"   a normal webcam
    a video file     played as one stream called "video"
    a jump folder    its recorded streams, replayed
    """
    rotate = settings.camera.rotate
    if spec == "oak":
        from app.ingest.oak_camera import OakCamera

        return OakCamera(settings.camera)
    if spec.startswith("webcam"):
        index = int(spec.split(":", 1)[1]) if ":" in spec else 0
        return WebcamSource(index, rotate)
    path = Path(spec)
    if path.is_dir():
        files = jump_folder_files(path)
        if not files:
            raise FileNotFoundError(f"no video_*.mp4 files in {path}")
        # Recorded clips are stored already rotated.
        return VideoFileSource(files, rotate=0, realtime=realtime)
    if path.suffix.lower() in VIDEO_SUFFIXES:
        return VideoFileSource({"video": path}, rotate=rotate, realtime=realtime)
    raise ValueError(f"unknown source: {spec!r}")
