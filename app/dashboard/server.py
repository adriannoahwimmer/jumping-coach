"""Web server for the dashboard: live preview, events, jump history, controls."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import numpy as np

from app import store
from app.analysis.pose import IDX, PoseSeries
from app.ingest.frame_source import read_frame_times
from app.config import JUMPS_DIR, save_settings
from app.engine import Engine

STATIC_DIR = Path(__file__).resolve().parent / "static"
OVERLAY_JOINTS = ["nose", "left_shoulder", "right_shoulder", "left_elbow", "right_elbow", "left_wrist",
                  "right_wrist", "left_hip", "right_hip", "left_knee", "right_knee", "left_ankle",
                  "right_ankle", "left_heel", "right_heel", "left_foot_index", "right_foot_index"]


class RecordRequest(BaseModel):
    mode: str = "countdown"      # "countdown" or "last"
    delay: float = 3.0
    seconds: float = 5.0


class SettingsRequest(BaseModel):
    rotate: int | None = None
    auto_trigger: bool | None = None
    athlete_label: str | None = None
    body_mass_kg: float | None = None
    body_height_m: float | None = None


def create_app(engine: Engine) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine.start()
        yield
        engine.stop()

    app = FastAPI(title="Jumping Coach", lifespan=lifespan)
    JUMPS_DIR.mkdir(parents=True, exist_ok=True)

    @app.get("/")
    def index():
        return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-store"})

    @app.get("/live.mjpg")
    def live():
        def stream():
            for jpeg in engine.preview_frames():
                yield (b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                       + str(len(jpeg)).encode() + b"\r\n\r\n" + jpeg + b"\r\n")

        return StreamingResponse(stream(), media_type="multipart/x-mixed-replace; boundary=frame",
                                 headers={"Cache-Control": "no-store"})

    @app.websocket("/ws")
    async def events(websocket: WebSocket):
        await websocket.accept()
        loop = asyncio.get_running_loop()
        inbox: asyncio.Queue = asyncio.Queue(maxsize=500)

        def put(message: dict) -> None:
            if not inbox.full():
                inbox.put_nowait(message)

        def listener(message: dict) -> None:
            loop.call_soon_threadsafe(put, message)

        engine.add_listener(listener)
        try:
            await websocket.send_json(engine.status())
            while True:
                await websocket.send_json(await inbox.get())
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            engine.remove_listener(listener)

    @app.get("/api/status")
    def status():
        return engine.status()

    @app.get("/api/jumps")
    def jumps():
        return store.list_jumps()

    @app.get("/api/jumps/{jump_id}")
    def jump(jump_id: str):
        data = store.get_jump(jump_id)
        if data is None:
            raise HTTPException(404, "unknown jump")
        return data

    @app.get("/api/jumps/{jump_id}/pose/{stream}")
    def pose(jump_id: str, stream: str):
        """Skeleton points of one stream, timed relative to the start of its video."""
        folder = store.jump_folder(jump_id)
        if folder is None or not stream.isalpha():
            raise HTTPException(404, "unknown jump")
        path = folder / f"pose_{stream}.csv"
        if not path.exists():
            raise HTTPException(404, "no skeleton for this stream yet")
        series = PoseSeries.load(path)
        times = read_frame_times(folder / f"frames_{stream}.csv")
        t0 = times[0] if times else (float(series.t[0]) if len(series) else 0.0)
        index = [IDX[name] for name in OVERLAY_JOINTS]
        points = []
        for i in range(len(series)):
            if not series.valid[i]:
                points.append(None)
                continue
            xy = series.xy[i, index]
            vis = series.vis[i, index]
            points.append([None if not (np.isfinite(x) and np.isfinite(y)) or v < 0.3 else [int(round(x)), int(round(y))]
                           for (x, y), v in zip(xy, vis)])
        return {"width": series.width, "height": series.height, "joints": OVERLAY_JOINTS,
                "t": [round(float(t) - t0, 4) for t in series.t], "points": points}

    @app.delete("/api/jumps/{jump_id}")
    def delete(jump_id: str):
        if engine.processing == jump_id:
            raise HTTPException(409, "this jump is being analysed")
        if not store.delete_jump(jump_id):
            raise HTTPException(404, "unknown jump")
        return {"ok": True}

    @app.post("/api/jumps/{jump_id}/reprocess")
    def reprocess(jump_id: str):
        if store.jump_folder(jump_id) is None:
            raise HTTPException(404, "unknown jump")
        engine.reprocess(jump_id)
        return {"ok": True}

    @app.post("/api/record")
    def record(request: RecordRequest):
        if request.mode == "last":
            ok = engine.save_last(min(max(request.seconds, 1.0), engine.settings.recording.buffer_seconds))
        else:
            ok = engine.record_countdown(min(max(request.delay, 0.0), 10.0), min(max(request.seconds, 1.0), 8.0))
        if not ok:
            raise HTTPException(409, "cannot record right now")
        return {"ok": True}

    @app.get("/api/settings")
    def get_settings():
        a = engine.settings.athlete
        return {"rotate": engine.settings.camera.rotate, "auto_trigger": engine.auto_trigger,
                "athlete_label": a.label, "body_mass_kg": a.body_mass_kg, "body_height_m": a.body_height_m}

    @app.post("/api/settings")
    def set_settings(request: SettingsRequest):
        a = engine.settings.athlete
        if request.athlete_label is not None:
            a.label = request.athlete_label.strip()[:40] or "athlete"
        if request.body_mass_kg is not None:
            a.body_mass_kg = request.body_mass_kg if 20 <= request.body_mass_kg <= 250 else None
        if request.body_height_m is not None:
            a.body_height_m = request.body_height_m if 1.0 <= request.body_height_m <= 2.5 else None
        if request.auto_trigger is not None:
            engine.auto_trigger = request.auto_trigger
        if request.rotate is not None and request.rotate % 90 == 0:
            engine.set_rotation(request.rotate)   # also saves
        else:
            save_settings(engine.settings)
        return get_settings()

    @app.post("/api/shutdown")
    def shutdown():
        """Stop the app cleanly, so the camera is released properly."""
        server = getattr(app.state, "server", None)
        if server is None:
            raise HTTPException(501, "not started through app.main")
        server.should_exit = True
        return {"ok": True}

    app.mount("/files/jumps", StaticFiles(directory=JUMPS_DIR), name="jumps")
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app
