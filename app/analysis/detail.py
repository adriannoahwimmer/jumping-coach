"""A closer look at single pictures: the top of the head and the fingertips.

The skeleton model gives 33 points of the body, but neither the top of the head nor the
fingertips. Two more models look at small cut-outs of single pictures, at full resolution:

  head   MediaPipe Image Segmenter (selfie multiclass): marks hair and face pixel by pixel
         in a cut-out around the head. The highest row of hair or face is the top of the
         head. With it the body height itself is the ruler (floor to top of the head)
         instead of the eye height, which is only a standard proportion.
  hand   MediaPipe Hand Landmarker: 21 points of a hand in a cut-out around the wrist.
         The highest of them is the fingertip that would touch the wall.

They run only on the pictures that matter (the standing reach and the top of the jump),
so they cost a second or two per clip. The result is stored as detail_<stream>.json, so
everything after it can be replayed without the models and without the video.

Simplifications: hair, a cap or a hood count as part of the head (they make the athlete
"taller" in the picture than the entered body height, by one to a few centimetres). A
half-closed hand gives the highest knuckle instead of a fingertip.
"""
from __future__ import annotations

import json
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

from app.analysis.pose import IDX, PoseSeries
from app.config import MODELS_DIR

MODEL_URLS = {
    "selfie_multiclass_256x256.tflite": "https://storage.googleapis.com/mediapipe-models/image_segmenter/"
                                        "selfie_multiclass_256x256/float32/latest/selfie_multiclass_256x256.tflite",
    "hand_landmarker.task": "https://storage.googleapis.com/mediapipe-models/hand_landmarker/hand_landmarker/"
                            "float16/latest/hand_landmarker.task",
}
HAIR, FACE = 1, 3                  # classes of the segmentation model
HAND_LENGTH = (0.065, 0.15)        # wrist to middle fingertip as a share of the body height: accepted range
SHOULDER_TO_ANKLE = 0.78


def ensure_model_file(name: str) -> Path:
    """Path of a model file, downloading it once into models/ if needed."""
    path = MODELS_DIR / name
    if not path.exists():
        MODELS_DIR.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".part")
        with urllib.request.urlopen(MODEL_URLS[name], timeout=90) as resp:
            tmp.write_bytes(resp.read())
        tmp.replace(path)
    return path


@dataclass
class Detail:
    """Close-up measurements of some pictures of a clip (image rows; NaN where not found)."""
    t: np.ndarray = field(default_factory=lambda: np.zeros(0))
    head_y: np.ndarray = field(default_factory=lambda: np.zeros(0))
    tip_y: dict[str, np.ndarray] = field(default_factory=lambda: {"left": np.zeros(0), "right": np.zeros(0)})
    tip_x: dict[str, np.ndarray] = field(default_factory=lambda: {"left": np.zeros(0), "right": np.zeros(0)})

    def __len__(self) -> int:
        return len(self.t)

    def head_between(self, t0: float, t1: float) -> float:
        sel = (self.t >= t0 - 1e-6) & (self.t <= t1 + 1e-6) & np.isfinite(self.head_y)
        return float(np.median(self.head_y[sel])) if sel.sum() >= 2 else float("nan")

    def tip_between(self, t0: float, t1: float, hand: str) -> float:
        """Fingertip row of a hand that is held still (the upper part of what was seen)."""
        rows = self.tip_y[hand]
        sel = (self.t >= t0 - 1e-6) & (self.t <= t1 + 1e-6) & np.isfinite(rows)
        return float(np.percentile(rows[sel], 25)) if sel.sum() >= 2 else float("nan")

    def tips_near(self, time: float, window_s: float, hand: str) -> tuple[np.ndarray, np.ndarray]:
        rows = self.tip_y[hand]
        sel = (np.abs(self.t - time) <= window_s) & np.isfinite(rows)
        return self.t[sel], rows[sel]

    def to_json(self) -> dict:
        def clean(values):
            return [None if not np.isfinite(v) else round(float(v), 2) for v in values]

        return {"t": [round(float(x), 6) for x in self.t], "head_y": clean(self.head_y),
                "tip_y": {h: clean(v) for h, v in self.tip_y.items()},
                "tip_x": {h: clean(v) for h, v in self.tip_x.items()}}

    @classmethod
    def from_json(cls, data: dict) -> "Detail":
        def arr(values):
            return np.array([np.nan if v is None else v for v in values], float)

        return cls(np.array(data.get("t", []), float), arr(data.get("head_y", [])),
                   {h: arr((data.get("tip_y") or {}).get(h, [])) for h in ("left", "right")},
                   {h: arr((data.get("tip_x") or {}).get(h, [])) for h in ("left", "right")})


def load_detail(folder: Path, stream: str) -> Detail | None:
    path = folder / f"detail_{stream}.json"
    if not path.exists():
        return None
    try:
        detail = Detail.from_json(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return None
    return detail if len(detail) else None


class DetailModels:
    """The two close-up models, loaded when first needed."""

    def __init__(self):
        import mediapipe as mp
        from mediapipe.tasks import python as mp_tasks
        from mediapipe.tasks.python import vision

        self._mp = mp
        self._segmenter = vision.ImageSegmenter.create_from_options(vision.ImageSegmenterOptions(
            base_options=mp_tasks.BaseOptions(model_asset_path=str(ensure_model_file("selfie_multiclass_256x256.tflite"))),
            output_category_mask=True, output_confidence_masks=False))
        self._hands = vision.HandLandmarker.create_from_options(vision.HandLandmarkerOptions(
            base_options=mp_tasks.BaseOptions(model_asset_path=str(ensure_model_file("hand_landmarker.task"))),
            num_hands=2, min_hand_detection_confidence=0.25, min_hand_presence_confidence=0.25))

    def close(self) -> None:
        self._segmenter.close()
        self._hands.close()

    def _image(self, bgr: np.ndarray):
        return self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))

    def head_top(self, image: np.ndarray, xy: np.ndarray, body_px: float) -> float:
        """Image row of the top of the head, or NaN."""
        points = xy[[IDX[n] for n in ("nose", "left_eye", "right_eye", "left_ear", "right_ear")]]
        points = points[np.isfinite(points).all(axis=1)]
        if len(points) < 2 or not np.isfinite(body_px) or body_px < 60:
            return float("nan")
        cx, cy = float(np.median(points[:, 0])), float(np.median(points[:, 1]))
        h, w = image.shape[:2]
        x0, x1 = int(max(cx - 0.17 * body_px, 0)), int(min(cx + 0.17 * body_px, w))
        y0, y1 = int(max(cy - 0.26 * body_px, 0)), int(min(cy + 0.12 * body_px, h))
        if x1 - x0 < 24 or y1 - y0 < 24:
            return float("nan")
        crop = image[y0:y1, x0:x1]
        zoom = 512.0 / max(crop.shape[:2])
        big = cv2.resize(crop, None, fx=zoom, fy=zoom, interpolation=cv2.INTER_CUBIC)
        mask = np.squeeze(self._segmenter.segment(self._image(big)).category_mask.numpy_view())
        head = ((mask == HAIR) | (mask == FACE)).astype(np.uint8)
        # Only the blob the face belongs to: not somebody else's hair at the edge of the cut-out.
        count, labels = cv2.connectedComponents(head)
        fx, fy = int((cx - x0) * zoom), int((cy - y0) * zoom)
        fx, fy = min(max(fx, 0), head.shape[1] - 1), min(max(fy, 0), head.shape[0] - 1)
        label = labels[fy, fx]
        if label == 0:
            near = labels[max(fy - 12, 0):fy + 13, max(fx - 12, 0):fx + 13]
            near = near[near > 0]
            if len(near) == 0:
                return float("nan")
            label = int(np.bincount(near).argmax())
        blob = labels == label
        # The head must be the middle of the cut-out, and its top a real edge, not a speckle.
        rows = np.flatnonzero(blob.sum(axis=1) >= max(4, int(0.02 * blob.shape[1])))
        if len(rows) == 0 or rows[0] <= 1:           # touches the upper edge: the top was cut off
            return float("nan")
        top = int(rows[0])
        # A hood or a cap is "clothes" to the model. Straight above the face it belongs to
        # the head: follow it upwards in a narrow band until the background starts.
        band = max(3, int(0.04 * body_px * zoom))
        covered = (mask[:, max(fx - band, 0):fx + band + 1] != 0).mean(axis=1) >= 0.5
        limit = max(top - int(0.07 * body_px * zoom), 1)
        while top > limit and covered[top - 1]:
            top -= 1
        if top <= 1:
            return float("nan")
        return float(y0 + top / zoom)

    def hand_tip(self, image: np.ndarray, xy: np.ndarray, vis: np.ndarray, side: str, body_px: float):
        """(x, y) of the highest point of one hand, or None."""
        wrist, elbow = xy[IDX[f"{side}_wrist"]], xy[IDX[f"{side}_elbow"]]
        h, w = image.shape[:2]
        if not (np.isfinite(wrist).all() and np.isfinite(elbow).all()) or vis[IDX[f"{side}_wrist"]] < 0.4:
            return None
        if not (0 <= wrist[0] <= w and 0 <= wrist[1] <= h) or not np.isfinite(body_px) or body_px < 60:
            return None
        along = (wrist - elbow) / max(float(np.linalg.norm(wrist - elbow)), 1.0)
        centre = wrist + along * 0.05 * body_px
        r = 0.17 * body_px
        x0, x1 = int(max(centre[0] - r, 0)), int(min(centre[0] + r, w))
        y0, y1 = int(max(centre[1] - r, 0)), int(min(centre[1] + r, h))
        if x1 - x0 < 24 or y1 - y0 < 24:
            return None
        crop = image[y0:y1, x0:x1]
        zoom = 384.0 / max(crop.shape[:2])
        big = cv2.resize(crop, None, fx=zoom, fy=zoom, interpolation=cv2.INTER_CUBIC)
        found = self._hands.detect(self._image(big)).hand_landmarks
        best = None
        for hand in found:
            pts = np.array([[p.x * big.shape[1] / zoom + x0, p.y * big.shape[0] / zoom + y0] for p in hand])
            length = float(np.linalg.norm(pts[12] - pts[0])) / body_px
            off = float(np.linalg.norm(pts[0] - wrist)) / body_px
            # A hand of human size whose wrist sits where the skeleton has this wrist.
            if not (HAND_LENGTH[0] <= length <= HAND_LENGTH[1]) or off > 0.08:
                continue
            if best is None or off < best[0]:
                top = pts[int(np.argmin(pts[:, 1]))]
                best = (off, float(top[0]), float(top[1]))
        return None if best is None else (best[1], best[2])


def measure_details(folder: Path, stream: str, pose: PoseSeries, spans: list[tuple[float, float, int]],
                    progress=None, max_pictures: int = 60) -> Detail:
    """Run the close-up models on the pictures inside the time spans and store the result.

    spans: (from, to, every n-th picture). Earlier measurements of the same clip are kept
    and replaced where a picture is measured again.
    """
    from app.pipeline import iter_video, pose_row_at

    def step_of(time: float) -> int:
        steps = [step for a, b, step in spans if a - 1e-6 <= time <= b + 1e-6]
        return min(steps) if steps else 0

    video = folder / f"video_{stream}.mp4"
    wanted = []
    counters: dict[int, int] = {}
    for k in range(len(pose)):
        step = step_of(float(pose.t[k]))
        if step and pose.valid[k]:
            counters[step] = counters.get(step, 0) + 1
            if (counters[step] - 1) % step == 0:
                wanted.append(float(pose.t[k]))
    wanted = wanted[:max_pictures]
    rows = []
    if wanted and video.exists():
        models = DetailModels()
        try:
            pending = list(wanted)
            for time, image in iter_video(video, stream):
                if not pending:
                    break
                if time < pending[0] - 1e-4:
                    continue
                while pending and pending[0] < time - 1e-4:
                    pending.pop(0)
                if not pending or abs(time - pending[0]) > 1e-4:
                    continue
                pending.pop(0)
                k = pose_row_at(pose, time)
                if k is None or not pose.valid[k]:
                    continue
                if image.ndim == 2:
                    image = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
                xy, vis = pose.xy[k], pose.vis[k]
                chain = max(_chain(xy, "left"), _chain(xy, "right"))
                body_px = chain / SHOULDER_TO_ANKLE
                entry = {"t": time, "head": models.head_top(image, xy, body_px), "tips": {}}
                for side in ("left", "right"):
                    entry["tips"][side] = models.hand_tip(image, xy, vis, side, body_px)
                rows.append(entry)
                if progress:
                    progress(len(rows), len(wanted))
        finally:
            models.close()

    old = load_detail(folder, stream)
    merged: dict[float, dict] = {}
    if old is not None:
        for i, time in enumerate(old.t):
            merged[round(float(time), 4)] = {
                "t": float(time), "head": float(old.head_y[i]),
                "tips": {s: (None if not np.isfinite(old.tip_y[s][i]) else (float(old.tip_x[s][i]), float(old.tip_y[s][i])))
                         for s in ("left", "right")}}
    for entry in rows:
        merged[round(entry["t"], 4)] = entry
    entries = [merged[key] for key in sorted(merged)]
    detail = Detail(
        np.array([e["t"] for e in entries], float), np.array([e["head"] for e in entries], float),
        {s: np.array([e["tips"][s][1] if e["tips"][s] else np.nan for e in entries], float) for s in ("left", "right")},
        {s: np.array([e["tips"][s][0] if e["tips"][s] else np.nan for e in entries], float) for s in ("left", "right")})
    (folder / f"detail_{stream}.json").write_text(json.dumps(detail.to_json()), encoding="utf-8")
    return detail


def _chain(xy: np.ndarray, side: str) -> float:
    p = [xy[IDX[f"{side}_{n}"]] for n in ("shoulder", "hip", "knee", "ankle")]
    total = sum(float(np.linalg.norm(p[i] - p[i + 1])) for i in range(3))
    return total if np.isfinite(total) else 0.0
