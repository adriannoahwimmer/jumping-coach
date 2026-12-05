"""Start the Jumping Coach: camera, analysis and dashboard in one process.

    python -m app.main                          OAK camera, dashboard on http://127.0.0.1:8000
    python -m app.main --source webcam          laptop webcam instead
    python -m app.main --source <video file>    a recorded clip played as if it were the camera
"""
from __future__ import annotations

import argparse
import atexit
import datetime
import faulthandler
import sys
import threading

import uvicorn

from app.config import DATA_DIR, load_settings
from app.dashboard.server import create_app
from app.engine import Engine

LOG_DIR = DATA_DIR / "logs"


class _Tee:
    """Writes to the console and to the log file."""

    def __init__(self, console, log):
        self._console, self._log = console, log

    def write(self, text):
        for out in (self._console, self._log):
            try:
                if out is not None:
                    out.write(text)
            except (OSError, ValueError):
                pass
        return len(text)

    def flush(self):
        for out in (self._console, self._log):
            try:
                if out is not None:
                    out.flush()
            except (OSError, ValueError):
                pass

    def isatty(self):
        return False


def start_log():
    """Copy everything the app prints into data/logs/ and record crashes there.

    When the app stops unexpectedly its window is usually gone. This file then says what
    the last message was, whether a library crashed, and when the app was last alive.
    Returns the open file, or None if it could not be created.
    """
    stamp = lambda: datetime.datetime.now().strftime("%H:%M:%S")   # noqa: E731
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        for old in sorted(LOG_DIR.glob("app_*.log"))[:-9]:
            old.unlink(missing_ok=True)
        log = (LOG_DIR / f"app_{datetime.datetime.now():%Y%m%d-%H%M%S}.log").open("a", encoding="utf-8", buffering=1)
    except OSError:
        return None
    log.write(f"{stamp()} started: {' '.join(sys.argv)}\n")
    sys.stdout, sys.stderr = _Tee(sys.stdout, log), _Tee(sys.stderr, log)
    faulthandler.enable(file=log, all_threads=True)          # hard crash inside a native library
    atexit.register(lambda: log.write(f"{stamp()} stopped (normal end of the program)\n"))
    return log


def _heartbeat(engine: Engine, log) -> None:
    """One line per minute, so the log shows until when the app was alive and in which state."""
    while True:
        threading.Event().wait(60.0)
        try:
            s = engine.status()
            log.write(f"{datetime.datetime.now():%H:%M:%S} alive: state={s['state']} person={s['person']} "
                      f"camera={'error: ' + str(s['camera_error']) if s['camera_error'] else 'ok'} "
                      f"analysing={s['processing'] or '-'}\n")
        except Exception:
            pass


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.main", description="Jumping Coach live app")
    parser.add_argument("--source", default="oak", help='"oak", "webcam", a video file or a jump folder')
    parser.add_argument("--host", default="127.0.0.1", help="use 0.0.0.0 to reach the dashboard from other devices")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--rotate", type=int, choices=[0, 90, 180, 270], help="override the stored camera rotation")
    parser.add_argument("--no-live-pose", action="store_true", help="live preview without skeleton")
    parser.add_argument("--loop", action="store_true", help="repeat a video file source endlessly")
    args = parser.parse_args(argv)

    log = start_log()
    settings = load_settings()
    if args.rotate is not None:
        settings.camera.rotate = args.rotate
    engine = Engine(args.source, settings, live_pose=not args.no_live_pose, loop_file=args.loop)
    try:
        from app.analysis.video_events import LiveJumpDetector

        engine.detector = LiveJumpDetector()
    except ImportError:
        pass  # automatic jump detection is not available yet
    if log is not None:
        threading.Thread(target=_heartbeat, args=(engine, log), name="heartbeat", daemon=True).start()
    print(f"Jumping Coach dashboard: http://{args.host}:{args.port}")
    app = create_app(engine)
    server = uvicorn.Server(uvicorn.Config(app, host=args.host, port=args.port, log_level="warning",
                                           timeout_graceful_shutdown=2))
    app.state.server = server   # lets POST /api/shutdown stop the app cleanly
    server.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
