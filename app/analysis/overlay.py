"""Drawing the skeleton onto frames, preview clips and contact sheets."""
from __future__ import annotations

import cv2
import numpy as np

from app.analysis.pose import IDX

# BGR colours
C_LEFT = (255, 170, 60)     # blue-ish: left side of the body
C_RIGHT = (60, 170, 255)    # orange: right side of the body
C_MID = (235, 235, 235)     # trunk
C_JOINT = (255, 255, 255)
C_TEXT = (255, 255, 255)

_BONES = [
    ("left_shoulder", "left_elbow", C_LEFT), ("left_elbow", "left_wrist", C_LEFT),
    ("left_hip", "left_knee", C_LEFT), ("left_knee", "left_ankle", C_LEFT),
    ("left_ankle", "left_heel", C_LEFT), ("left_heel", "left_foot_index", C_LEFT),
    ("left_ankle", "left_foot_index", C_LEFT),
    ("right_shoulder", "right_elbow", C_RIGHT), ("right_elbow", "right_wrist", C_RIGHT),
    ("right_hip", "right_knee", C_RIGHT), ("right_knee", "right_ankle", C_RIGHT),
    ("right_ankle", "right_heel", C_RIGHT), ("right_heel", "right_foot_index", C_RIGHT),
    ("right_ankle", "right_foot_index", C_RIGHT),
    ("left_shoulder", "right_shoulder", C_MID), ("left_hip", "right_hip", C_MID),
    ("left_shoulder", "left_hip", C_MID), ("right_shoulder", "right_hip", C_MID),
]
_JOINTS = ["nose", "left_shoulder", "right_shoulder", "left_elbow", "right_elbow", "left_wrist",
           "right_wrist", "left_hip", "right_hip", "left_knee", "right_knee", "left_ankle",
           "right_ankle", "left_heel", "right_heel", "left_foot_index", "right_foot_index"]


def to_bgr(image: np.ndarray) -> np.ndarray:
    return cv2.cvtColor(image, cv2.COLOR_GRAY2BGR) if image.ndim == 2 else image


def draw_skeleton(image: np.ndarray, xy: np.ndarray, vis: np.ndarray | None = None,
                  min_vis: float = 0.3) -> np.ndarray:
    """Draw the skeleton in place on a BGR image. `xy` is (33, 2) in pixels."""
    if xy is None or not np.all(np.isfinite(xy[IDX["left_hip"]])):
        return image
    h, w = image.shape[:2]
    scale = max(h, w) / 1000.0
    thick = max(2, int(round(3 * scale)))
    radius = max(3, int(round(5 * scale)))

    def ok(name: str) -> bool:
        return vis is None or vis[IDX[name]] >= min_vis

    def pt(name: str) -> tuple[int, int]:
        x, y = xy[IDX[name]]
        return int(round(x)), int(round(y))

    for a, b, colour in _BONES:
        if ok(a) and ok(b):
            cv2.line(image, pt(a), pt(b), colour, thick, cv2.LINE_AA)
    if ok("nose"):
        mid = (xy[IDX["left_shoulder"]] + xy[IDX["right_shoulder"]]) / 2
        cv2.line(image, pt("nose"), (int(mid[0]), int(mid[1])), C_MID, thick, cv2.LINE_AA)
    for name in _JOINTS:
        if ok(name):
            cv2.circle(image, pt(name), radius, C_JOINT, -1, cv2.LINE_AA)
            cv2.circle(image, pt(name), radius, (40, 40, 40), 1, cv2.LINE_AA)
    return image


def put_label(image: np.ndarray, text: str, org: tuple[int, int], scale: float | None = None,
              colour=C_TEXT, background=(20, 20, 20)) -> None:
    """Text with a dark box behind it, readable on any background."""
    h, w = image.shape[:2]
    scale = scale or max(0.45, max(h, w) / 1600.0)
    thick = max(1, int(round(scale * 2)))
    (tw, th), base = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, scale, thick)
    x, y = org
    x = min(max(2, x), max(2, w - tw - 6))
    y = min(max(th + 4, y), h - base - 2)
    cv2.rectangle(image, (x - 3, y - th - 4), (x + tw + 3, y + base + 2), background, -1)
    cv2.putText(image, text, (x, y), cv2.FONT_HERSHEY_SIMPLEX, scale, colour, thick, cv2.LINE_AA)


def contact_sheet(images: list[np.ndarray], labels: list[str] | None = None, tile_height: int = 480,
                  columns: int | None = None) -> np.ndarray:
    """Tiles of equal height in a grid, each with an optional label."""
    tiles = []
    for i, image in enumerate(images):
        image = to_bgr(image)
        h, w = image.shape[:2]
        tile = cv2.resize(image, (max(1, int(round(w * tile_height / h))), tile_height), interpolation=cv2.INTER_AREA)
        if labels:
            put_label(tile, labels[i], (8, 26), scale=0.6)
        tiles.append(tile)
    if not tiles:
        return np.zeros((tile_height, tile_height, 3), np.uint8)
    columns = columns or len(tiles)
    width = max(t.shape[1] for t in tiles)
    rows = []
    for r in range(0, len(tiles), columns):
        row = [cv2.copyMakeBorder(t, 0, 0, 0, width - t.shape[1], cv2.BORDER_CONSTANT) for t in tiles[r:r + columns]]
        while len(row) < columns:
            row.append(np.zeros((tile_height, width, 3), np.uint8))
        rows.append(np.hstack(row))
    return np.vstack(rows)
