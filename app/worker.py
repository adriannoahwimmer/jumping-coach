"""The heavy clip analysis, in its own low-priority process.

The accurate skeleton model uses every CPU core for several seconds. Inside the main
process that starves the camera threads and frames get lost. In a separate process with
lowered priority, the operating system gives the camera and the live picture what they
need first and the analysis takes the rest.
"""
from __future__ import annotations

import multiprocessing as mp
import os
import sys
import time
import traceback
from pathlib import Path
from typing import Callable


def _lower_priority() -> None:
    try:
        if sys.platform == "win32":
            import ctypes

            BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
            kernel32 = ctypes.windll.kernel32
            kernel32.SetPriorityClass(kernel32.GetCurrentProcess(), BELOW_NORMAL_PRIORITY_CLASS)
        else:
            os.nice(5)
    except Exception:
        pass


def _main(conn) -> None:
    _lower_priority()
    from app import pipeline

    while True:
        try:
            job = conn.recv()
        except (EOFError, OSError):
            break
        if job is None:
            break
        folder, settings, rebuild = job
        try:
            if rebuild:
                # Same skeletons, new numbers (for example after the athlete was changed): fast.
                pipeline.reanalyse_folder(Path(folder), settings)
            else:
                pipeline.analyse_folder(Path(folder), settings,
                                        progress=lambda stage, fraction: conn.send(("progress", stage, fraction)),
                                        notify=lambda kind: conn.send(("ready", kind, None)))
            conn.send(("done", None, None))
        except Exception as exc:
            traceback.print_exc()
            conn.send(("error", f"{type(exc).__name__}: {exc}", None))


class AnalysisWorker:
    def __init__(self):
        self._process = None
        self._conn = None

    def start(self) -> None:
        if self._process is not None and self._process.is_alive():
            return
        ctx = mp.get_context("spawn")
        parent, child = ctx.Pipe()
        self._process = ctx.Process(target=_main, args=(child,), daemon=True, name="jumping-coach-analysis")
        self._process.start()
        child.close()
        self._conn = parent

    def run(self, folder: Path, settings, progress: Callable[[str, float], None],
            ready: Callable[[str], None] | None = None, timeout: float = 240.0, rebuild: bool = False) -> None:
        """Analyse one jump folder; blocks until done. Raises on failure.
        With `rebuild` only the result is recomputed from the stored skeletons."""
        self.start()
        self._conn.send((str(folder), settings, rebuild))
        deadline = time.monotonic() + timeout
        while True:
            if self._conn.poll(0.2):
                try:
                    kind, a, b = self._conn.recv()
                except (EOFError, OSError):
                    raise RuntimeError("the analysis process stopped unexpectedly")
                if kind == "progress":
                    progress(a, b)
                elif kind == "ready":
                    if ready:
                        ready(a)
                elif kind == "done":
                    return
                else:
                    raise RuntimeError(a)
            elif not self._process.is_alive():
                raise RuntimeError("the analysis process stopped unexpectedly")
            elif time.monotonic() > deadline:
                self._process.kill()
                raise TimeoutError("the analysis took too long and was stopped")

    def stop(self) -> None:
        if self._process is None:
            return
        try:
            self._conn.send(None)
        except Exception:
            pass
        self._process.join(timeout=2.0)
        if self._process.is_alive():
            self._process.kill()
        self._process = None
