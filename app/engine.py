"""Live engine: capture, live skeleton preview, recording, and analysis jobs.

Background threads:
  capture  reads frames from the source and keeps the rolling clip buffer filled
  pose     runs the fast skeleton model on the newest frame and renders the live preview
  worker   saves clips and hands them to the analysis process, one after the other

The heavy analysis of a saved clip runs in a separate low-priority process, so it never
slows down the camera or the live picture.

The web server talks to this object only; it never touches the camera itself.
"""
from __future__ import annotations

import json
import queue
import threading
import time
import traceback
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Callable, Iterator

import cv2

from app import athletes, pipeline
from app.analysis.depth import save_depth, trunk_distance
from app.analysis.overlay import draw_skeleton, to_bgr
from app.coaching import phrasing
from app.coaching.voice import GUIDE, Speaker, spoken_parts
from app.config import JUMPS_DIR, Settings, save_settings
from app.ingest.clip_recorder import ClipRecorder, clip_summary, new_jump_folder, save_clip
from app.ingest.frame_source import EndOfStream, Frame, open_source
from app.ingest.insoles import ClockMap, InsoleReceiver, write_insoles_csv
from app.worker import AnalysisWorker

PREVIEW_SIDE = 640  # longest side of the live preview in pixels

Listener = Callable[[dict], None]


class Engine:
    def __init__(self, source_spec: str, settings: Settings, live_pose: bool = True, loop_file: bool = False):
        self.source_spec = source_spec
        self.settings = settings
        self.live_pose_enabled = live_pose
        self.loop_file = loop_file
        self.recorder = ClipRecorder(settings.recording.buffer_seconds, settings.recording.jpeg_quality)

        self.latest: dict[str, Frame] = {}
        self.stream_info: dict[str, dict] = {}
        self.device = ""
        self.usb = ""
        self.camera_error: str | None = None
        self.pose_error: str | None = None
        self.person = False
        self.state = "starting"       # starting | idle | countdown | recording | ended
        self.processing: str | None = None
        self.auto_trigger = True
        self.detector = None           # set by enable_auto_trigger (video jump detection)

        self._fps_count: dict[str, int] = {}
        self._fps: dict[str, float] = {}
        self._fps_t = time.monotonic()
        self._preview: bytes | None = None
        self._preview_seq = 0
        self._preview_cond = threading.Condition()
        self._listeners: set[Listener] = set()
        self._listeners_lock = threading.Lock()
        self._jobs: queue.Queue = queue.Queue()
        # Live skeletons of the last seconds (time, landmarks in full-picture pixels). They are
        # saved with a "Save last N s" clip, so the jump is found in it without extra work.
        self._live_poses: deque = deque(maxlen=400)
        # Depth pictures of the last seconds (OAK camera with depth switched on).
        self._depth: deque = deque()
        self.depth: dict = {"on": False, "error": None, "info": None}
        self._stop = threading.Event()
        self._restart = threading.Event()
        self._threads: list[threading.Thread] = []
        self.worker = AnalysisWorker()
        # Pressure insoles: found and read in the background; the app works the same without them.
        ins = settings.insoles
        self.insoles = (InsoleReceiver(rate_hz=ins.rate_hz, settle_us=ins.settle_us, post_read_us=ins.post_read_us,
                                       buffer_seconds=settings.recording.buffer_seconds + 4.0,
                                       chunk_rate_hz=ins.chunk_rate_hz) if ins.enabled else None)
        # Laptop clock minus camera clock: by arrival of the pictures, and from the camera's own sync.
        self._camera_clock = ClockMap()
        self._camera_synced: float | None = None
        self.speaker = Speaker(on_done=lambda info: self.emit({"type": "voice", **info}))
        self._wording_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="wording")

    # ---- lifecycle ---------------------------------------------------------------------

    def start(self) -> None:
        self.worker.start()   # loads the analysis process now, so the first jump is not slow
        if self.insoles is not None:
            self.insoles.start()
        for target in (self._capture_loop, self._pose_loop, self._worker_loop, self._status_loop, self._insole_loop):
            thread = threading.Thread(target=target, name=target.__name__, daemon=True)
            thread.start()
            self._threads.append(thread)

    def stop(self) -> None:
        self._stop.set()
        with self._preview_cond:
            self._preview_cond.notify_all()
        for thread in self._threads:
            thread.join(timeout=3.0)
        if self.insoles is not None:
            self.insoles.stop()
        self.worker.stop()

    # ---- events ------------------------------------------------------------------------

    def add_listener(self, listener: Listener) -> None:
        with self._listeners_lock:
            self._listeners.add(listener)

    def remove_listener(self, listener: Listener) -> None:
        with self._listeners_lock:
            self._listeners.discard(listener)

    def emit(self, message: dict) -> None:
        with self._listeners_lock:
            listeners = list(self._listeners)
        for listener in listeners:
            try:
                listener(message)
            except Exception:
                pass

    def status(self) -> dict:
        return {
            "type": "status",
            "source": self.source_spec,
            "device": self.device,
            "usb": self.usb,
            "streams": {name: {**info, "fps": round(self._fps.get(name, 0.0), 1)}
                        for name, info in self.stream_info.items()},
            "camera_error": self.camera_error,
            "pose_error": self.pose_error,
            "person": self.person,
            "state": self.state,
            "processing": self.processing,
            "auto_trigger": self.auto_trigger and self.detector is not None,
            "rotate": self.settings.camera.rotate,
            "depth": {"wanted": bool(self.settings.camera.use_depth), "on": self.depth["on"], "error": self.depth["error"],
                      "fps": round(self._fps.get("depth", 0.0), 1), "athlete_m": self.depth.get("athlete_m"),
                      "athlete_read_m": self.depth.get("athlete_read_m")},
            "voice": {**self.speaker.describe(), **phrasing.describe()},
            "insoles": ({"enabled": True, **self.insoles.status()} if self.insoles is not None
                        else {"enabled": False, "available": False, "error": None, "feet": {}}),
        }

    def _status_loop(self) -> None:
        while not self._stop.wait(1.0):
            now = time.monotonic()
            span = now - self._fps_t
            if span > 0:
                self._fps = {name: count / span for name, count in self._fps_count.items()}
            self._fps_count = {name: 0 for name in self._fps_count}
            self._fps_t = now
            self.emit(self.status())

    # ---- capture -----------------------------------------------------------------------

    def _capture_loop(self) -> None:
        offset = 0.0
        while not self._stop.is_set():
            self._restart.clear()
            try:
                source = open_source(self.source_spec, self.settings, realtime=True)
                source.start()
            except Exception as exc:
                self.camera_error = f"{type(exc).__name__}: {exc}"
                self.state = "starting"
                self._stop.wait(2.0)
                continue
            self.camera_error = None
            self.device = getattr(source, "device_name", "") or self.source_spec
            self.usb = getattr(source, "usb_speed", "")
            self.stream_info = {name: {"width": s.width, "height": s.height, "nominal_fps": round(s.fps, 1)}
                                for name, s in source.streams.items()}
            self._fps_count = {name: 0 for name in source.streams}
            read_depth = getattr(source, "read_depth", None) if getattr(source, "depth_on", False) else None
            self.depth = {"on": read_depth is not None, "error": getattr(source, "depth_error", None),
                          "info": getattr(source, "depth_info", None)}
            self._depth.clear()
            self._camera_clock.reset()
            self._camera_synced = None
            if self.state in ("starting", "ended"):
                self.state = "idle"
            raw_first = None
            last_t = None
            ended = False
            try:
                while not self._stop.is_set() and not self._restart.is_set():
                    try:
                        frames = source.read()
                    except EndOfStream:
                        ended = True
                        break
                    arrived = time.perf_counter()
                    if frames and offset == 0.0:
                        self._camera_synced = getattr(source, "host_offset", None)
                    for frame in frames:
                        if raw_first is None:
                            raw_first = frame.t
                        frame.t += offset
                        last_t = frame.t
                        self._camera_clock.add(frame.t, arrived)
                        self.recorder.push(frame)
                        self.latest[frame.stream] = frame
                        self._fps_count[frame.stream] = self._fps_count.get(frame.stream, 0) + 1
                    if read_depth is not None:
                        for picture in read_depth():
                            picture.t += offset
                            self._depth.append(picture)
                            self._fps_count["depth"] = self._fps_count.get("depth", 0) + 1
                        while self._depth and self._depth[0].t < self._depth[-1].t - self.recorder.buffer_seconds:
                            self._depth.popleft()
            except Exception as exc:
                self.camera_error = f"{type(exc).__name__}: {exc}"
                traceback.print_exc()
            finally:
                source.stop()
            if ended:
                if self.loop_file and last_t is not None:
                    offset = last_t + 0.05 - raw_first  # keep time running forwards across loops
                    continue
                self.state = "ended"
                while not self._stop.is_set() and not self._restart.is_set():
                    self._stop.wait(0.2)
            elif self.camera_error:
                self._stop.wait(2.0)

    def camera_offset(self) -> tuple[float | None, str | None]:
        """Laptop clock = camera clock + offset, and how the offset is known.

        The camera's own clock sync is exact to about a millisecond. It is used when it agrees
        with the arrival times of the pictures (they arrive at most half a second after they were
        taken). Otherwise the earliest arrival is the estimate: then the insoles are placed a few
        tens of milliseconds too early on the video's time axis (the camera's transfer time).
        """
        arrival = self._camera_clock.offset
        synced = self._camera_synced
        if synced is not None and arrival is not None and -0.02 <= arrival - synced <= 0.5:
            return synced, "camera clock sync"
        if arrival is not None:
            return arrival, "arrival time of the pictures"
        return None, None

    def _insole_loop(self) -> None:
        """Newest pressure picture of each foot to the dashboard, ten times per second."""
        while not self._stop.wait(0.1):
            if self.insoles is None or not self.insoles.any_connected():
                continue
            latest = self.insoles.latest()
            if latest:
                self.emit({"type": "insoles", "feet": latest})

    def _save_insoles(self, folder, job: dict) -> dict | None:
        """The pressure pictures of the clip's seconds -> insoles.csv, on the clip's time axis."""
        if self.insoles is None:
            return None
        offset, method = self.camera_offset()
        if offset is None:
            return None
        time.sleep(0.3)      # the last pictures of the clip may still be on their way over Bluetooth
        feet = self.insoles.window(job["t_start"] + offset - 0.2, job["t_end"] + offset + 0.2)
        if not feet:
            return None
        to_clip = lambda foot, device_s: device_s + feet[foot]["offset"] - offset   # noqa: E731
        summary = write_insoles_csv(folder / "insoles.csv", feet, to_clip)
        return {"feet": summary, "sync": method, "file": "insoles.csv",
                "note": "Raw counts of the 16 pressure zones per foot (channels 0..15, see app/ingest/insole_layout.yaml)."}

    def set_depth(self, on: bool) -> None:
        """Switch the depth pictures of the camera on or off (the camera restarts)."""
        self.settings.camera.use_depth = bool(on)
        save_settings(self.settings)
        self._restart.set()

    def set_rotation(self, degrees: int) -> None:
        self.settings.camera.rotate = int(degrees) % 360
        save_settings(self.settings)
        self._restart.set()

    # ---- live skeleton + preview -------------------------------------------------------

    def _display_stream(self) -> str | None:
        if "color" in self.latest:
            return "color"
        return next(iter(self.latest), None)

    def _pose_loop(self) -> None:
        estimator = None
        if self.live_pose_enabled:
            try:
                from app.analysis.pose import PoseEstimator

                estimator = PoseEstimator(self.settings.analysis.live_model)
            except Exception as exc:
                self.pose_error = f"{type(exc).__name__}: {exc}"
        last_key = None
        last_landmarks = None          # (time, landmarks in preview pixels)
        while not self._stop.is_set():
            name = self._display_stream()
            frame = self.latest.get(name) if name else None
            if frame is None or (frame.stream, frame.seq, frame.t) == last_key or frame.seq % 2:
                # Every second picture is enough for the live view.
                time.sleep(0.004)
                continue
            last_key = (frame.stream, frame.seq, frame.t)
            busy = self.processing is not None
            if busy and frame.seq % 4:
                continue                       # slower live view while a clip is analysed
            info = self.stream_info.get(name) or {}
            full_w, full_h = info.get("width", 0), info.get("height", 0)
            reduce = 1
            while max(full_w, full_h) / reduce > 1.5 * PREVIEW_SIDE and reduce < 4:
                reduce *= 2
            small = to_bgr(frame.preview(reduce))
            scale = small.shape[1] / full_w if full_w else 1.0

            # The skeleton model is the expensive part: it runs on every fourth picture
            # (about 7 per second), and not at all while a clip is analysed, so the
            # analysis gets the CPU and the result arrives sooner.
            if estimator is not None and not busy and frame.seq % 4 == 0:
                landmarks = None
                try:
                    landmarks = estimator.process(small, frame.t)
                except Exception as exc:
                    self.pose_error = f"{type(exc).__name__}: {exc}"
                self.person = landmarks is not None
                last_landmarks = (frame.t, landmarks) if landmarks is not None else None
                full = None
                if landmarks is not None:
                    full = landmarks.copy()
                    full[:, :3] /= scale
                self._live_poses.append((frame.t, name, full, full_w, full_h))
                if full is not None and self._depth and name == "color":
                    # Distance of the athlete right now, to compare with a tape measure.
                    try:
                        z, _ = trunk_distance(self._depth[-1].mm, full[:, :2], full_w, full_h)
                        bias = float(self.settings.camera.depth_bias or 0.0)
                        self.depth["athlete_read_m"] = round(z, 2) if z == z else None
                        self.depth["athlete_m"] = round(1.0 / (1.0 / z + bias), 2) if z == z and z > 0 else None
                    except Exception:
                        self.depth["athlete_m"] = None
                elif full is None:
                    self.depth["athlete_m"] = None
                if full is not None and self.detector is not None and self.auto_trigger and self.state == "idle":
                    self._on_live_pose(frame.t, full, full_w, full_h)
            if last_landmarks is not None and frame.t - last_landmarks[0] < 0.4 and not busy:
                draw_skeleton(small, last_landmarks[1][:, :2], last_landmarks[1][:, 3])
            ok, jpeg = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 72])
            if ok:
                with self._preview_cond:
                    self._preview = jpeg.tobytes()
                    self._preview_seq += 1
                    self._preview_cond.notify_all()
        if estimator is not None:
            estimator.close()

    def _on_live_pose(self, t: float, landmarks, width: int, height: int) -> None:
        event = self.detector.update(t, landmarks, width, height)
        if event is None:
            return
        rec = self.settings.recording
        self.emit({"type": "jump_detected"})
        self._jobs.put({"kind": "save", "t_start": event["t_takeoff"] - rec.pre_seconds,
                        "t_end": event["t_landing"] + rec.post_seconds, "trigger": "auto"})

    def preview_frames(self) -> Iterator[bytes]:
        """Blocks until a new preview image exists, then yields it. Ends on shutdown."""
        seen = -1
        while not self._stop.is_set():
            with self._preview_cond:
                self._preview_cond.wait_for(lambda: self._preview_seq != seen or self._stop.is_set(), timeout=1.0)
                jpeg, seen = self._preview, self._preview_seq
            if jpeg is not None:
                yield jpeg

    # ---- recording ---------------------------------------------------------------------

    def record_countdown(self, delay: float = 3.0, seconds: float = 5.0, trigger: str = "button") -> bool:
        """Count down, then record `seconds` of video and analyse it. With trigger "reach"
        the clip is meant to hold a standing reach (one hand stretched up) instead of a jump.
        With the voice switched on, the coach leads through it by voice instead of the silent countdown."""
        if self.state != "idle":
            return False
        self.state = "countdown"
        target = self._guided if (self.speaker.enabled and self.speaker.can_play) else self._countdown
        threading.Thread(target=target, args=(delay, seconds, trigger), daemon=True).start()
        return True

    def _guided(self, delay: float, seconds: float, trigger: str = "button") -> None:
        """The coach's voice leads through the calibration or counts the jump in.

        Calibration: "stand tall, arms down" (the body is measured), then "stretch one hand
        up and hold" (the reach is measured). Jump: "three, two, one, jump", then recording.
        The clip covers everything from the first instruction on.
        """
        def show(text: str | None, n=0) -> None:
            self.emit({"type": "countdown", "n": None if text is None else n, "text": text, "trigger": trigger})

        def now() -> float | None:
            return self.recorder.latest_time()

        try:
            reach = trigger == "reach"
            lines = [GUIDE["reach_tall"], GUIDE["reach_up"], GUIDE["reach_done"]] if reach else [GUIDE["jump_ready"], GUIDE["jump_go"]]
            show("Getting the voice ready…", n=-1)
            self.speaker.prepare(lines)
            if reach:
                show("Stand tall: feet flat, arms down, keep still", n=-1)
                if not self.speaker.say_now(lines[0]):
                    return self._countdown(delay, seconds, trigger)
                t_start = now()
                self.state = "recording"
                if self._stop.wait(1.6) or t_start is None:
                    return
                show("Now one hand up, as high as you can — and hold")
                self.speaker.say_now(lines[1])
                if self._stop.wait(2.4):
                    return
                t_end = now()
                show("Got it")
                self.speaker.say_now(lines[2])
                self._jobs.put({"kind": "save", "t_start": t_start - 0.2, "t_end": t_end, "trigger": trigger})
            else:
                show("Get ready", n=-1)
                if not self.speaker.say_now(lines[0]):
                    return self._countdown(delay, seconds, trigger)
                show("3 · 2 · 1", n=-1)
                self.speaker.say_now(lines[1])
                t_start = now()
                self.state = "recording"
                show("Recording: jump now")
                if self._stop.wait(seconds) or t_start is None:
                    return
                self._jobs.put({"kind": "save", "t_start": t_start - 0.8, "t_end": now(), "trigger": trigger})
        finally:
            self.state = "idle"
            self.emit({"type": "countdown", "n": None})

    def _countdown(self, delay: float, seconds: float, trigger: str = "button") -> None:
        try:
            for n in range(int(round(delay)), 0, -1):
                self.emit({"type": "countdown", "n": n})
                if self._stop.wait(1.0):
                    return
            t_start = self.recorder.latest_time()
            self.state = "recording"
            self.emit({"type": "countdown", "n": 0, "seconds": seconds, "trigger": trigger})
            if self._stop.wait(seconds) or t_start is None:
                return
            t_end = self.recorder.latest_time()
            self._jobs.put({"kind": "save", "t_start": t_start - 0.3, "t_end": t_end, "trigger": trigger})
        finally:
            self.state = "idle"
            self.emit({"type": "countdown", "n": None})

    def save_last(self, seconds: float = 8.0) -> bool:
        """Save the most recent seconds of the rolling buffer and analyse them."""
        t_end = self.recorder.latest_time()
        if t_end is None:
            return False
        self._jobs.put({"kind": "save", "t_start": t_end - seconds, "t_end": t_end, "trigger": "last"})
        return True

    def reprocess(self, jump_id: str, rebuild: bool = False) -> None:
        """Analyse a stored jump again. With `rebuild` the stored skeletons are kept and only
        the numbers are recomputed (fast)."""
        self._jobs.put({"kind": "analyse", "id": jump_id, "rebuild": rebuild})

    def import_video(self, path, name: str) -> None:
        """Take an uploaded video file as a new jump and analyse it."""
        self._jobs.put({"kind": "import", "path": path, "name": name})

    def assign_athlete(self, jump_id: str, athlete_id: str) -> bool:
        """Say who jumped; the numbers are recomputed with that athlete's body height and reach."""
        folder = JUMPS_DIR / jump_id
        meta = pipeline.read_meta(folder)
        if not meta:
            return False
        meta["athlete"] = athletes.snapshot(athlete_id, settings=self.settings)
        pipeline.write_meta(folder, meta)
        self.reprocess(jump_id, rebuild=True)
        return True

    # ---- worker ------------------------------------------------------------------------

    def _worker_loop(self) -> None:
        while not self._stop.is_set():
            try:
                job = self._jobs.get(timeout=0.2)
            except queue.Empty:
                continue
            jump_id = job.get("id")
            try:
                if job["kind"] == "save":
                    folder = self._save(job)
                    if folder is None:
                        continue
                    jump_id = folder.name
                elif job["kind"] == "import":
                    folder = self._import(job)
                    jump_id = folder.name
                else:
                    folder = JUMPS_DIR / job["id"]
                # A new recording is answered by voice; analysing an old jump again is not.
                self._analyse(folder, rebuild=bool(job.get("rebuild")), speak=job["kind"] in ("save", "import"))
            except Exception as exc:
                traceback.print_exc()
                self.emit({"type": "error", "id": jump_id, "message": f"{type(exc).__name__}: {exc}"})
            finally:
                self.processing = None

    def _save(self, job: dict):
        deadline = time.monotonic() + 5.0
        while (self.recorder.latest_time() or 0.0) < job["t_end"] and time.monotonic() < deadline:
            time.sleep(0.02)
        frames = self.recorder.snapshot(job["t_start"], job["t_end"])
        if not frames:
            self.emit({"type": "error", "id": None, "message": "nothing in the video buffer to save"})
            return None
        folder = new_jump_folder()
        self.processing = folder.name
        # The main stream is written now; the high-speed stream is written in the background
        # while the first analysis already runs (it is only needed for the refinement).
        summary = clip_summary(frames)
        main = "color" if "color" in summary else next(iter(summary), None)
        if main is None:
            self.emit({"type": "error", "id": None, "message": "the clip is too short to save"})
            return None
        try:
            save_clip({main: frames[main]}, folder)
        except Exception:
            import shutil

            shutil.rmtree(folder, ignore_errors=True)      # no empty entry in the jump list
            raise
        later = {name: f for name, f in frames.items() if name != main and name in summary}
        if later:
            def write_later():
                try:
                    save_clip(later, folder)
                except Exception:
                    traceback.print_exc()
            threading.Thread(target=write_later, name="save-extra-streams", daemon=True).start()
        meta = {
            "created": datetime.now().isoformat(timespec="seconds"),
            "source": self.source_spec,
            "device": self.device,
            "trigger": job.get("trigger", "manual"),
            "rotate": self.settings.camera.rotate,
            "athlete": athletes.snapshot(settings=self.settings),
            "streams": summary,
        }
        # Depth pictures of the same seconds, written in the background (the analysis waits for them).
        depth = [d for d in list(self._depth) if job["t_start"] <= d.t <= job["t_end"]]
        info = self.depth.get("info") or {}
        if len(depth) >= 6 and info.get("focal_px") and main == "color":
            span = depth[-1].t - depth[0].t
            meta["camera"] = {"stream": "color", "focal_px": info["focal_px"], "depth_frames": len(depth),
                              "depth_bias": float(self.settings.camera.depth_bias or 0.0),
                              "depth_fps": round((len(depth) - 1) / span, 1) if span > 0 else None,
                              "depth_size": [int(depth[0].mm.shape[1]), int(depth[0].mm.shape[0])]}

            def write_depth():
                try:
                    save_depth(folder, [d.t for d in depth], [d.mm for d in depth])
                except Exception:
                    traceback.print_exc()
            threading.Thread(target=write_depth, name="save-depth", daemon=True).start()
        try:
            insoles = self._save_insoles(folder, job)
        except Exception:
            traceback.print_exc()
            insoles = None
        if insoles:
            meta["insoles"] = insoles
        pipeline.write_meta(folder, meta)
        self._save_live_skeleton(folder, job)
        self.emit({"type": "jump_saved", "id": folder.name})
        return folder

    def _save_live_skeleton(self, folder, job: dict) -> None:
        """Store the live skeletons that fall into a long clip as its quick look
        (coarse_<stream>.csv). The analysis then knows where the jump is without searching."""
        import numpy as np

        from app.analysis.pose import N_LANDMARKS, PoseSeries

        entries = [e for e in list(self._live_poses) if job["t_start"] <= e[0] <= job["t_end"]]
        if len(entries) < 12 or len({e[1] for e in entries}) != 1:
            return
        stream, width, height = entries[0][1], entries[0][3], entries[0][4]
        n = len(entries)
        xy = np.full((n, N_LANDMARKS, 2), np.nan)
        z = np.full((n, N_LANDMARKS), np.nan)
        vis = np.zeros((n, N_LANDMARKS))
        valid = np.zeros(n, bool)
        for i, (_, _, lm, _, _) in enumerate(entries):
            if lm is not None:
                xy[i], z[i], vis[i], valid[i] = lm[:, :2], lm[:, 2], lm[:, 3], True
        series = PoseSeries(stream, int(width), int(height), np.array([e[0] for e in entries], float), xy, z, vis, valid)
        series.save(folder / f"coarse_{stream}.csv")
        meta = pipeline.read_meta(folder)
        meta["coarse"] = {stream: {"role": "full", "model": "live skeleton", "frames": n, "found": int(valid.sum())}}
        pipeline.write_meta(folder, meta)

    def _import(self, job: dict):
        """Uploaded video -> jump folder. The upload is deleted afterwards, also on failure."""
        folder = new_jump_folder()
        self.processing = folder.name
        self.emit({"type": "jump_saved", "id": folder.name})
        self.emit({"type": "progress", "id": folder.name, "stage": "reading the video", "fraction": 0.0})
        try:
            summary = pipeline.import_video(job["path"], folder)
        except Exception:
            import shutil

            shutil.rmtree(folder, ignore_errors=True)
            raise
        finally:
            try:
                job["path"].unlink()
            except OSError:
                pass
        pipeline.write_meta(folder, {
            "created": datetime.now().isoformat(timespec="seconds"),
            "source": "upload", "device": job.get("name", "uploaded video"), "trigger": "upload", "rotate": 0,
            "athlete": athletes.snapshot(settings=self.settings),
            "streams": summary,
        })
        return folder

    def speak_result(self, folder) -> bool:
        """Say the height and the tip of a jump through the speaker."""
        try:
            result = json.loads((folder / "result.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        parts = spoken_parts(result)
        wording = {"source": phrasing.SOURCE_FIXED, "problem": None}
        facts = phrasing.tip_facts(result, self._earlier_jumps(folder)) if len(parts) == 2 else None
        if facts is not None:
            # The rules chose the tip; Claude only words it. The height is spoken first, and the
            # wording is worked out meanwhile. What was said is kept, so "Say it again" repeats it.
            kept = folder / "spoken.json"
            key = {"tip": result["tip"].get("id"), "height": result["headline"]["value"], "fixed": parts[1]}
            try:
                stored = json.loads(kept.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                stored = {}
            if stored.get("key") == key and str(stored.get("source", "")).startswith(phrasing.SOURCE_CLAUDE):
                parts[1] = stored["text"]
                wording.update(source=stored["source"])
            elif phrasing.available():
                pending = self._wording_pool.submit(phrasing.phrase_tip, facts)

                def tip_sentence(pending=pending, fixed=parts[1]):
                    try:
                        out = pending.result(timeout=phrasing.TIMEOUT_S + 3)
                    except Exception as exc:
                        out = {"text": fixed, "source": phrasing.SOURCE_FIXED, "problem": f"{type(exc).__name__}"}
                    wording.update(source=out["source"], problem=out["problem"])
                    try:
                        kept.write_text(json.dumps({"key": key, **out}, indent=1), encoding="utf-8")
                    except OSError:
                        pass
                    return out["text"] or fixed

                parts[1] = tip_sentence
        self.speaker.say(parts, tag=folder.name, wording=wording)
        return True

    def _earlier_jumps(self, folder) -> list[dict]:
        """Summaries of the same athlete's jumps before this one, newest first."""
        from app import store

        athlete_id = (pipeline.read_meta(folder).get("athlete") or {}).get("id")
        if not athlete_id:
            return []
        return [j for j in store.list_jumps() if j["id"] < folder.name and (j.get("athlete") or {}).get("id") == athlete_id]

    def _analyse(self, folder, rebuild: bool = False, speak: bool = False) -> None:
        self.processing = folder.name
        spoken = []

        def progress(stage: str, fraction: float) -> None:
            self.emit({"type": "progress", "id": folder.name, "stage": stage, "fraction": round(fraction, 3)})

        def ready(kind: str) -> None:
            self.emit({"type": "jump_updated", "id": folder.name, "what": kind})
            # Speak at the first result; the refinement that follows changes the height by a centimetre at most.
            if speak and self.speaker.enabled and not spoken:
                spoken.append(self.speak_result(folder))

        if not rebuild:
            progress("finding the skeleton", 0.0)
        self.worker.run(folder, self.settings, progress, ready, rebuild=rebuild)
        if speak and self.speaker.enabled and not spoken:
            self.speak_result(folder)
        self._keep_standing_reach(folder)
        self.emit({"type": "jump_ready", "id": folder.name})

    def _keep_standing_reach(self, folder) -> None:
        """A standing reach measured in this clip goes into the athlete's profile, so later
        jumps without one can use it."""
        try:
            import json

            result = json.loads((folder / "result.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        calibration = (result.get("reach") or {}).get("calibration")
        athlete_id = (pipeline.read_meta(folder).get("athlete") or {}).get("id")
        if not calibration or not athlete_id:
            return
        # Analysing an old clip again must not replace a calibration measured after it.
        stored = (athletes.snapshot(athlete_id, settings=self.settings).get("reach") or {}).get("jump_id")
        if stored and stored > folder.name:
            return
        if athletes.set_reach(athlete_id, calibration, folder.name):
            self.emit({"type": "athletes"})
