"""Turning a recorded clip into results: skeleton, preview video, key frames.

A jump folder holds `video_<stream>.mp4` + `frames_<stream>.csv` per stream. Processing adds
`pose_<stream>.csv`, `overlay_<stream>.mp4` and `contact_<stream>.jpg`.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Callable

import cv2
import numpy as np

from app.analysis.overlay import contact_sheet, draw_skeleton, put_label, to_bgr
from app.analysis.pose import PoseSeries, extract_pose
from app.ingest.clip_recorder import write_mp4
from app.ingest.frame_source import jump_folder_files, read_frame_times

Progress = Callable[[str, float], None]


def read_meta(folder: Path) -> dict:
    path = folder / "meta.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def write_meta(folder: Path, meta: dict) -> None:
    (folder / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")


def iter_video(path: Path, stream: str):
    """(time, image) for every frame of a recorded stream."""
    times = read_frame_times(path.with_name(f"frames_{stream}.csv"))
    cap = cv2.VideoCapture(str(path))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    i = 0
    try:
        while True:
            ok, image = cap.read()
            if not ok:
                break
            t = times[i] if times and i < len(times) else i / fps
            if stream == "mono" and image.ndim == 3:
                image = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
            yield t, image
            i += 1
    finally:
        cap.release()


def render_overlay(video: Path, stream: str, pose: PoseSeries, out: Path, fps: float) -> None:
    """Preview clip with the skeleton burned in."""
    jpegs = []
    for i, (_, image) in enumerate(iter_video(video, stream)):
        image = to_bgr(image).copy()
        if i < len(pose) and pose.valid[i]:
            draw_skeleton(image, pose.xy[i], pose.vis[i])
        ok, jpeg = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 90])
        if ok:
            jpegs.append(jpeg.tobytes())
    if jpegs:
        write_mp4(jpegs, out, fps)


def render_contact_sheet(video: Path, stream: str, pose: PoseSeries, out: Path, count: int = 8) -> None:
    """Evenly spaced frames with skeleton, as one image."""
    n = len(pose)
    if n == 0:
        return
    wanted = set(np.linspace(0, n - 1, min(count, n)).round().astype(int).tolist())
    images, labels = [], []
    for i, (t, image) in enumerate(iter_video(video, stream)):
        if i in wanted:
            image = to_bgr(image).copy()
            if pose.valid[i]:
                draw_skeleton(image, pose.xy[i], pose.vis[i])
            images.append(image)
            labels.append(f"{t - pose.t[0]:.2f} s")
    sheet = contact_sheet(images, labels, tile_height=420, columns=min(len(images), 4))
    cv2.imwrite(str(out), sheet, [cv2.IMWRITE_JPEG_QUALITY, 88])


def extract_folder_pose(folder: Path, model: str = "full", streams: list[str] | None = None,
                        progress: Progress | None = None, previews: bool = True) -> dict[str, PoseSeries]:
    """Run the skeleton model over every stream of a jump folder."""
    files = jump_folder_files(folder)
    if streams:
        files = {k: v for k, v in files.items() if k in streams}
    result = {}
    stats = {}
    for n_done, (stream, video) in enumerate(files.items()):
        times = read_frame_times(folder / f"frames_{stream}.csv")
        total = len(times) if times else 0
        t0 = time.perf_counter()

        def step(i, _stream=stream, _n=n_done, _total=total):
            if progress and _total:
                progress(f"skeleton ({_stream})", (_n + i / _total) / len(files))

        pose = extract_pose(iter_video(video, stream), stream, model, progress=step)
        elapsed = time.perf_counter() - t0
        pose.save(folder / f"pose_{stream}.csv")
        result[stream] = pose
        stats[stream] = {
            "model": model,
            "frames": len(pose),
            "found": int(pose.valid.sum()),
            "ms_per_frame": round(1000 * elapsed / max(1, len(pose)), 1),
        }
        if previews:
            render_overlay(video, stream, pose, folder / f"overlay_{stream}.mp4", pose.fps or 30.0)
            render_contact_sheet(video, stream, pose, folder / f"contact_{stream}.jpg")
    meta = read_meta(folder)
    meta["pose"] = stats
    write_meta(folder, meta)
    return result


def load_folder_pose(folder: Path) -> dict[str, PoseSeries]:
    """Stored skeletons of a jump folder (no model needed)."""
    return {p.stem.removeprefix("pose_"): PoseSeries.load(p) for p in sorted(folder.glob("pose_*.csv"))}


__all__ = ["extract_folder_pose", "load_folder_pose", "read_meta", "write_meta", "iter_video",
           "render_overlay", "render_contact_sheet", "put_label"]
