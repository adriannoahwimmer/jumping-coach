"""Start the Jumping Coach: camera, analysis and dashboard in one process.

    python -m app.main                          OAK camera, dashboard on http://127.0.0.1:8000
    python -m app.main --source webcam          laptop webcam instead
    python -m app.main --source <video file>    a recorded clip played as if it were the camera
"""
from __future__ import annotations

import argparse
import sys

import uvicorn

from app.config import load_settings
from app.dashboard.server import create_app
from app.engine import Engine


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.main", description="Jumping Coach live app")
    parser.add_argument("--source", default="oak", help='"oak", "webcam", a video file or a jump folder')
    parser.add_argument("--host", default="127.0.0.1", help="use 0.0.0.0 to reach the dashboard from other devices")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--rotate", type=int, choices=[0, 90, 180, 270], help="override the stored camera rotation")
    parser.add_argument("--no-live-pose", action="store_true", help="live preview without skeleton")
    parser.add_argument("--loop", action="store_true", help="repeat a video file source endlessly")
    args = parser.parse_args(argv)

    settings = load_settings()
    if args.rotate is not None:
        settings.camera.rotate = args.rotate
    engine = Engine(args.source, settings, live_pose=not args.no_live_pose, loop_file=args.loop)
    try:
        from app.analysis.video_events import LiveJumpDetector

        engine.detector = LiveJumpDetector()
    except ImportError:
        pass  # automatic jump detection is not available yet
    print(f"Jumping Coach dashboard: http://{args.host}:{args.port}")
    app = create_app(engine)
    server = uvicorn.Server(uvicorn.Config(app, host=args.host, port=args.port, log_level="warning",
                                           timeout_graceful_shutdown=2))
    app.state.server = server   # lets POST /api/shutdown stop the app cleanly
    server.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
