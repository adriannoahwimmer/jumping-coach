"""Paths and settings shared by the whole app."""
from __future__ import annotations

from dataclasses import dataclass, field, fields
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
JUMPS_DIR = DATA_DIR / "jumps"
VIDEOS_DIR = DATA_DIR / "videos"
MODELS_DIR = ROOT / "models"
SETTINGS_FILE = ROOT / "settings.yaml"


@dataclass
class CameraSettings:
    # Colour camera: 720p at 30 fps is the fastest setting without dropped or torn frames
    # on the OAK-D Lite (measured on this laptop; 35 fps tears).
    color_size: tuple[int, int] = (1280, 720)
    color_fps: float = 30.0
    # Global-shutter camera: low resolution, but 99 fps and no motion skew.
    mono_size: tuple[int, int] = (640, 480)
    mono_fps: float = 99.0
    use_mono: bool = True
    # Clockwise rotation applied to every frame (0, 90, 180, 270). Use 90 or 270 when the
    # camera is mounted in portrait orientation.
    rotate: int = 0
    # Upper limit for auto exposure in microseconds. Shorter = less motion blur, darker image.
    color_max_exposure_us: int = 8000
    mono_max_exposure_us: int = 4000
    # Depth pictures from the two global-shutter cameras (needs use_mono). With depth on,
    # both run at depth_mono_fps instead of mono_fps (the camera cannot do depth at 99 fps),
    # and every n-th depth picture is kept: 30 / 3 = 10 per second.
    use_depth: bool = True
    depth_mono_fps: float = 30.0
    depth_keep_every: int = 3
    # Bias of this camera's depth readings: 1 / true distance = 1 / read distance + depth_bias.
    # Measured for our OAK-D Lite on 06.12.2026 with a tape (toes of a standing person to the
    # point under the camera): read 4.13 / 6.28 / 5.2 / 5.1 m at 3.54 / 5.10 / 4.30 / 4.30 m,
    # that is 0.036 to 0.040 per metre (a fifth reading, 4.10 at 3.72 m, gave 0.025).
    # Another camera needs its own value; 0 means "trust the readings".
    depth_bias: float = 0.037


@dataclass
class RecordingSettings:
    buffer_seconds: float = 16.0  # rolling buffer kept in memory ("Save last 15 s" needs it)
    pre_seconds: float = 1.6      # saved before takeoff
    post_seconds: float = 0.7     # saved after landing
    jpeg_quality: int = 90


@dataclass
class AnalysisSettings:
    live_model: str = "lite"     # skeleton model for the live preview
    clip_model: str = "full"     # skeleton model for saved clips
    # Stream used for timing and angles: "auto" picks the fastest stream that is available.
    analysis_stream: str = "auto"
    # The big number of a jump. "flight": the height from the time in the air (decided on
    # Sunday 06.12: it does not depend on the picture scale, so it is the steadiest value).
    # "measured": the height at the hand, else at the hips, flight time only as the fallback.
    headline: str = "flight"


@dataclass
class AthleteSettings:
    label: str = "athlete"
    body_mass_kg: float | None = None
    body_height_m: float | None = None


@dataclass
class InsoleSettings:
    # Pressure insoles (SMOLEs, brought hardware). The app looks for them in the background;
    # without them everything works as before.
    enabled: bool = True
    # Pressure pictures per second and foot. 100 = one every 10 ms, the time resolution of
    # takeoff and landing. settle_us is how long each of the 16 zones settles before it is read:
    # 16 × 300 µs = 4.8 ms per picture, which leaves room for 100 per second.
    rate_hz: int = 100
    settle_us: int = 300
    post_read_us: int = 0
    # The firmware on the insoles on 06.12. is older than the repository copy: it sends every
    # picture in ten pieces. Measured with the left insole on this laptop: 25 asked -> 24 per
    # second arrive, 50 asked -> 36-38 arrive (the rest is lost). Newer firmware sends whole pictures.
    chunk_rate_hz: int = 25


@dataclass
class Settings:
    camera: CameraSettings = field(default_factory=CameraSettings)
    recording: RecordingSettings = field(default_factory=RecordingSettings)
    analysis: AnalysisSettings = field(default_factory=AnalysisSettings)
    athlete: AthleteSettings = field(default_factory=AthleteSettings)
    insoles: InsoleSettings = field(default_factory=InsoleSettings)


def _apply(obj, values: dict) -> None:
    known = {f.name: f for f in fields(obj)}
    for key, value in (values or {}).items():
        if key not in known:
            continue
        current = getattr(obj, key)
        if isinstance(current, tuple) and isinstance(value, (list, tuple)):
            value = tuple(value)
        setattr(obj, key, value)


def save_settings(settings: Settings, path: Path = SETTINGS_FILE) -> None:
    """Write the current settings to settings.yaml (machine-local, git-ignored)."""
    from dataclasses import asdict

    data = asdict(settings)
    for section in data.values():
        for key, value in section.items():
            if isinstance(value, tuple):
                section[key] = list(value)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def load_settings(path: Path = SETTINGS_FILE) -> Settings:
    """Defaults, overridden by settings.yaml when it exists."""
    settings = Settings()
    if path.exists():
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        _apply(settings.camera, data.get("camera"))
        _apply(settings.recording, data.get("recording"))
        _apply(settings.analysis, data.get("analysis"))
        _apply(settings.athlete, data.get("athlete"))
        _apply(settings.insoles, data.get("insoles"))
    # "Save last 15 s" needs the buffer; an older settings file may still hold 10 s.
    settings.recording.buffer_seconds = max(settings.recording.buffer_seconds, 16.0)
    return settings
