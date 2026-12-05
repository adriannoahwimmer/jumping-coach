"""Skeleton extraction with MediaPipe Pose Landmarker, and the pose.csv file format.

The model runs on the laptop CPU. Each frame yields 33 body landmarks in pixel
coordinates. A `PoseSeries` (all frames of one clip) is what every later step works on,
and it round-trips through CSV so those steps can be replayed without camera or model.
"""
from __future__ import annotations

import csv
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import cv2
import numpy as np

from app.config import MODELS_DIR

LANDMARKS = [
    "nose", "left_eye_inner", "left_eye", "left_eye_outer", "right_eye_inner", "right_eye",
    "right_eye_outer", "left_ear", "right_ear", "mouth_left", "mouth_right",
    "left_shoulder", "right_shoulder", "left_elbow", "right_elbow", "left_wrist", "right_wrist",
    "left_pinky", "right_pinky", "left_index", "right_index", "left_thumb", "right_thumb",
    "left_hip", "right_hip", "left_knee", "right_knee", "left_ankle", "right_ankle",
    "left_heel", "right_heel", "left_foot_index", "right_foot_index",
]
IDX = {name: i for i, name in enumerate(LANDMARKS)}
N_LANDMARKS = len(LANDMARKS)

_MODEL_URL = ("https://storage.googleapis.com/mediapipe-models/pose_landmarker/"
              "pose_landmarker_{name}/float16/latest/pose_landmarker_{name}.task")
MODEL_NAMES = ("lite", "full", "heavy")


def ensure_model(name: str) -> Path:
    """Path of the model file, downloading it once into models/ if needed."""
    if name not in MODEL_NAMES:
        raise ValueError(f"model must be one of {MODEL_NAMES}, got {name!r}")
    path = MODELS_DIR / f"pose_landmarker_{name}.task"
    if not path.exists():
        MODELS_DIR.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".part")
        with urllib.request.urlopen(_MODEL_URL.format(name=name), timeout=60) as resp:
            tmp.write_bytes(resp.read())
        tmp.replace(path)
    return path


class PoseEstimator:
    """One MediaPipe pose model. Feed frames in time order."""

    def __init__(self, model: str = "full", min_confidence: float = 0.5):
        # Imported here so that everything that only reads pose files stays lightweight.
        import mediapipe as mp
        from mediapipe.tasks import python as mp_tasks
        from mediapipe.tasks.python import vision

        self._mp = mp
        options = vision.PoseLandmarkerOptions(
            base_options=mp_tasks.BaseOptions(model_asset_path=str(ensure_model(model))),
            running_mode=vision.RunningMode.VIDEO,
            num_poses=1,
            min_pose_detection_confidence=min_confidence,
            min_pose_presence_confidence=min_confidence,
            min_tracking_confidence=min_confidence,
        )
        self._landmarker = vision.PoseLandmarker.create_from_options(options)
        self._t0: float | None = None
        self._last_ms = -1

    def process(self, image: np.ndarray, t: float) -> np.ndarray | None:
        """Landmarks of one frame as an array (33, 4): x px, y px, z px, visibility.

        Returns None when no person was found.
        """
        if image.ndim == 2:
            rgb = cv2.cvtColor(image, cv2.COLOR_GRAY2RGB)
        else:
            rgb = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
        if self._t0 is None:
            self._t0 = t
        ms = max(int(round((t - self._t0) * 1000.0)), self._last_ms + 1)  # must strictly increase
        self._last_ms = ms
        result = self._landmarker.detect_for_video(
            self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=rgb), ms)
        if not result.pose_landmarks:
            return None
        h, w = image.shape[:2]
        out = np.empty((N_LANDMARKS, 4), dtype=np.float32)
        for i, lm in enumerate(result.pose_landmarks[0]):
            out[i] = (lm.x * w, lm.y * h, lm.z * w, lm.visibility if lm.visibility is not None else 0.0)
        return out

    def close(self) -> None:
        self._landmarker.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


@dataclass
class PoseSeries:
    """Skeleton of every frame of one clip."""

    stream: str
    width: int
    height: int
    t: np.ndarray        # (N,) seconds
    xy: np.ndarray       # (N, 33, 2) pixels, y grows downwards
    z: np.ndarray        # (N, 33) relative depth in pixels, smaller = closer to the camera
    vis: np.ndarray      # (N, 33) visibility 0..1
    valid: np.ndarray    # (N,) False where no person was found

    def __len__(self) -> int:
        return len(self.t)

    @property
    def fps(self) -> float:
        """Pictures per second, from the usual spacing of the pictures. (Not from first to
        last: a series may cover two separate parts of a clip, or have dropped pictures.)"""
        if len(self.t) < 2:
            return 0.0
        dt = float(np.median(np.diff(self.t)))
        return 1.0 / dt if dt > 0 else 0.0

    def point(self, name: str) -> np.ndarray:
        """(N, 2) pixel positions of one landmark."""
        return self.xy[:, IDX[name], :]

    def save(self, path: Path) -> None:
        header = ["frame", "t", "width", "height", "valid"]
        for name in LANDMARKS:
            header += [f"{name}_x", f"{name}_y", f"{name}_z", f"{name}_v"]
        with path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(header)
            for i in range(len(self.t)):
                row = [i, f"{self.t[i]:.6f}", self.width, self.height, int(self.valid[i])]
                for j in range(N_LANDMARKS):
                    row += [f"{self.xy[i, j, 0]:.2f}", f"{self.xy[i, j, 1]:.2f}",
                            f"{self.z[i, j]:.2f}", f"{self.vis[i, j]:.3f}"]
                writer.writerow(row)

    @classmethod
    def load(cls, path: Path, stream: str | None = None) -> "PoseSeries":
        data = np.loadtxt(path, delimiter=",", skiprows=1, ndmin=2)
        if stream is None:
            stream = path.stem.removeprefix("pose_") if path.stem.startswith("pose_") else "video"
        n = len(data)
        if n == 0:
            empty = np.zeros((0, N_LANDMARKS))
            return cls(stream, 0, 0, np.zeros(0), np.zeros((0, N_LANDMARKS, 2)), empty, empty, np.zeros(0, bool))
        body = data[:, 5:].reshape(n, N_LANDMARKS, 4)
        return cls(stream=stream, width=int(data[0, 2]), height=int(data[0, 3]), t=data[:, 1],
                   xy=body[:, :, 0:2].copy(), z=body[:, :, 2].copy(), vis=body[:, :, 3].copy(),
                   valid=data[:, 4] > 0.5)


def extract_pose(frames: Iterable[tuple[float, np.ndarray]], stream: str, model: str = "full",
                 progress=None, max_side: int = 640) -> PoseSeries:
    """Run the pose model over (time, image) pairs and collect the result.

    Pictures larger than `max_side` are reduced first: the model looks at a 256-pixel crop
    of the person anyway, so this costs no accuracy and roughly halves the time per frame.
    Landmarks are reported in pixels of the original picture.
    """
    times, xy, z, vis, valid = [], [], [], [], []
    width = height = 0
    with PoseEstimator(model) as estimator:
        for i, (t, image) in enumerate(frames):
            height, width = image.shape[:2]
            scale = min(1.0, max_side / max(height, width))
            if scale < 1.0:
                small = cv2.resize(image, (int(round(width * scale)), int(round(height * scale))),
                                   interpolation=cv2.INTER_AREA)
                lm = estimator.process(small, t)
                if lm is not None:
                    lm[:, :3] /= scale
            else:
                lm = estimator.process(image, t)
            times.append(t)
            if lm is None:
                xy.append(np.full((N_LANDMARKS, 2), np.nan, np.float32))
                z.append(np.full(N_LANDMARKS, np.nan, np.float32))
                vis.append(np.zeros(N_LANDMARKS, np.float32))
                valid.append(False)
            else:
                xy.append(lm[:, 0:2])
                z.append(lm[:, 2])
                vis.append(lm[:, 3])
                valid.append(True)
            if progress is not None:
                progress(i + 1)
    n = len(times)
    return PoseSeries(
        stream=stream, width=width, height=height, t=np.asarray(times, dtype=np.float64),
        xy=np.asarray(xy, dtype=np.float64).reshape(n, N_LANDMARKS, 2),
        z=np.asarray(z, dtype=np.float64).reshape(n, N_LANDMARKS),
        vis=np.asarray(vis, dtype=np.float64).reshape(n, N_LANDMARKS),
        valid=np.asarray(valid, dtype=bool),
    )
