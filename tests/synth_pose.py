"""A simulated side-view countermovement jump, as a stick figure with known numbers.

Used to test the video analysis without camera, video or pose model: the generator knows
the true flight time, joint angles and arm swing, so the analysis can be checked against them.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from app.analysis.pose import IDX, N_LANDMARKS, PoseSeries

G = 9.81


@dataclass
class JumpSpec:
    fps: float = 99.0
    px_per_m: float = 300.0
    width: int = 720
    height: int = 1280
    flight_time: float = 0.50        # seconds
    stand_before: float = 1.6        # seconds standing still before the movement starts
    down_time: float = 0.45          # countermovement, standing -> lowest point
    up_time: float = 0.30            # push, lowest point -> takeoff
    stand_after: float = 1.2
    crouch: float = 1.0              # 1 = knee about 100° at the lowest point; 0.4 = shallow
    arm_back: float = -35.0          # arm angle at the end of the backswing (degrees)
    arm_takeoff: float = 150.0       # arm angle at takeoff
    arm_delay: float = 0.0           # seconds the arm swing is late
    facing: int = 1                  # +1 faces right
    near: str = "right"              # body side facing the camera
    noise_px: float = 0.0
    seed: int = 1
    reach_before: float = 0.0        # seconds of standing reach (one arm straight up) before everything else
    # Movement towards the camera (metres per second), seen with a real camera's perspective:
    # the figure grows and the floor under it moves down in the picture. It comes closer after
    # the standing reach until the dip starts, stays on its spot while the feet are planted
    # (dip and push), and travels on during the flight. 0 = the figure stays at one distance.
    approach_speed: float = 0.0
    focal_px: float = 900.0
    camera_height: float = 1.2

    @property
    def jump_height_m(self) -> float:
        return G * self.flight_time ** 2 / 8.0


def _smoothstep(x: np.ndarray) -> np.ndarray:
    x = np.clip(x, 0.0, 1.0)
    return x * x * (3 - 2 * x)


def make_jump(spec: JumpSpec = JumpSpec()) -> tuple[PoseSeries, dict]:
    """Returns the skeleton series and a dict of true values."""
    lead = spec.reach_before + 0.8 if spec.reach_before > 0 else 0.0   # reach, then lower the arm
    t_start = lead + spec.stand_before
    t_low = t_start + spec.down_time
    t_takeoff = t_low + spec.up_time
    t_land = t_takeoff + spec.flight_time
    total = t_land + spec.stand_after
    n = int(round(total * spec.fps)) + 1
    t = np.arange(n) / spec.fps

    # Crouch amount q(t): 0 standing, 1 at the lowest point, back to 0 at takeoff,
    # then a small landing absorption.
    q = np.zeros(n)
    down = (t >= t_start) & (t < t_low)
    q[down] = _smoothstep((t[down] - t_start) / spec.down_time)
    up = (t >= t_low) & (t < t_takeoff)
    q[up] = 1 - _smoothstep((t[up] - t_low) / spec.up_time)
    absorb = (t >= t_land) & (t < t_land + 0.5)
    q[absorb] = 0.35 * np.sin(np.pi * (t[absorb] - t_land) / 0.5)
    q *= spec.crouch

    shank_lean = np.radians(25.0) * q      # shank tilts forward
    thigh_lean = np.radians(55.0) * q      # thigh tilts backward
    trunk_lean = np.radians(40.0) * q      # trunk tilts forward

    # Plantarflexion: heel lifts in the last 0.1 s before takeoff, foot stays pointed in flight.
    p = np.zeros(n)
    rise = (t >= t_takeoff - 0.10) & (t < t_takeoff)
    p[rise] = _smoothstep((t[rise] - (t_takeoff - 0.10)) / 0.10)
    p[(t >= t_takeoff) & (t < t_land)] = 1.0
    settle = (t >= t_land) & (t < t_land + 0.08)
    p[settle] = 1 - _smoothstep((t[settle] - t_land) / 0.08)
    plantar = np.radians(38.0) * p

    # Flight: the whole body follows a parabola.
    lift = np.zeros(n)
    air = (t >= t_takeoff) & (t <= t_land)
    tau = t[air] - t_takeoff
    v0 = G * spec.flight_time / 2
    lift[air] = v0 * tau - 0.5 * G * tau ** 2

    # Arm angle: hanging -> backswing during the dip -> forward/up until takeoff -> overhead.
    ta = t - spec.arm_delay
    arm = np.zeros(n)
    back = (ta >= t_start) & (ta < t_low)
    arm[back] = spec.arm_back * _smoothstep((ta[back] - t_start) / spec.down_time)
    fwd = (ta >= t_low) & (ta < t_takeoff)
    arm[fwd] = spec.arm_back + (spec.arm_takeoff - spec.arm_back) * _smoothstep((ta[fwd] - t_low) / spec.up_time)
    hold = (ta >= t_takeoff) & (ta < t_land)
    arm[hold] = spec.arm_takeoff + (170.0 - spec.arm_takeoff) * _smoothstep((ta[hold] - t_takeoff) / 0.15)
    down_again = ta >= t_land
    arm[down_again] = 170.0 * (1 - _smoothstep((ta[down_again] - t_land) / 0.6))
    if spec.reach_before > 0:
        reaching = t < lead
        arm[reaching] = 180.0 * (1 - _smoothstep((t[reaching] - spec.reach_before) / 0.6))
    arm_rad = np.radians(arm)

    # Segment lengths in metres.
    L = dict(toe=0.15, heel=0.05, ankle_h=0.08, shank=0.43, thigh=0.43, trunk=0.52, neck=0.20, upper=0.30, fore=0.27)

    # Forward kinematics in metres: x forward, y up; the toe is the pivot on the ground.
    toe = np.stack([np.full(n, L["toe"]), lift], axis=1)
    ankle_rel = np.stack([-L["toe"] * np.cos(plantar) - L["ankle_h"] * np.sin(plantar),
                          L["toe"] * np.sin(plantar) + L["ankle_h"] * np.cos(plantar)], axis=1)
    ankle = toe + ankle_rel
    ankle[:, 1] -= 0.0
    heel = ankle + np.stack([-L["heel"] * np.cos(plantar) + (-L["ankle_h"]) * -np.sin(plantar) * 0 - 0.0,
                             -L["ankle_h"] * np.cos(plantar) + L["heel"] * np.sin(plantar)], axis=1)
    knee = ankle + L["shank"] * np.stack([np.sin(shank_lean), np.cos(shank_lean)], axis=1)
    hip = knee + L["thigh"] * np.stack([-np.sin(thigh_lean), np.cos(thigh_lean)], axis=1)
    shoulder = hip + L["trunk"] * np.stack([np.sin(trunk_lean), np.cos(trunk_lean)], axis=1)
    nose = shoulder + L["neck"] * np.stack([np.sin(trunk_lean) + 0.3, np.cos(trunk_lean)], axis=1)
    # Arm angle is measured from the trunk's downward direction, positive forward.
    arm_dir = trunk_lean + np.pi - arm_rad          # absolute direction of the upper arm
    elbow = shoulder + L["upper"] * np.stack([np.sin(arm_dir), np.cos(arm_dir)], axis=1)
    wrist = elbow + L["fore"] * np.stack([np.sin(arm_dir), np.cos(arm_dir)], axis=1)

    ground_px = spec.height * 0.88
    x0 = spec.width * 0.5

    # Distance to the camera: px_per_m is the scale at the start, then the figure comes closer.
    z0 = spec.focal_px / spec.px_per_m
    t_move = lead + 0.3
    moved = np.clip(t - t_move, 0.0, max(t_start - t_move, 0.0)) + np.clip(t - t_takeoff, 0.0, spec.flight_time)
    distance = z0 - spec.approach_speed * moved
    scale = spec.focal_px / distance
    horizon = ground_px - spec.camera_height * spec.px_per_m      # row of everything at the camera's height

    def to_px(point: np.ndarray, dx: float = 0.0) -> np.ndarray:
        x = x0 + spec.facing * (point[:, 0] - 0.1) * scale + dx
        y = horizon + (spec.camera_height - point[:, 1]) * scale
        return np.stack([x, y], axis=1)

    xy = np.zeros((n, N_LANDMARKS, 2))
    vis = np.full((n, N_LANDMARKS), 0.6)
    far = "left" if spec.near == "right" else "right"
    parts = dict(shoulder=shoulder, elbow=elbow, wrist=wrist, hip=hip, knee=knee, ankle=ankle,
                 heel=heel, foot_index=toe)
    for name, point in parts.items():
        xy[:, IDX[f"{spec.near}_{name}"]] = to_px(point)
        xy[:, IDX[f"{far}_{name}"]] = to_px(point, dx=3.0)   # far side almost on top of the near side
        vis[:, IDX[f"{spec.near}_{name}"]] = 0.98
        vis[:, IDX[f"{far}_{name}"]] = 0.55
    nose_px = to_px(nose)
    for i in range(0, 11):
        xy[:, i] = nose_px
    for hand in ("pinky", "index", "thumb"):
        xy[:, IDX[f"{spec.near}_{hand}"]] = xy[:, IDX[f"{spec.near}_wrist"]]
        xy[:, IDX[f"{far}_{hand}"]] = xy[:, IDX[f"{far}_wrist"]]

    if spec.noise_px > 0:
        rng = np.random.default_rng(spec.seed)
        xy = xy + rng.normal(0.0, spec.noise_px, xy.shape)

    z = np.zeros((n, N_LANDMARKS))
    for name in parts:
        z[:, IDX[f"{spec.near}_{name}"]] = -20.0
        z[:, IDX[f"{far}_{name}"]] = 20.0
    pose = PoseSeries(stream="synthetic", width=spec.width, height=spec.height, t=t + 100.0,
                      xy=xy, z=z, vis=vis, valid=np.ones(n, bool))

    i_low = int(np.argmax(q[t < t_takeoff]))
    truth = {
        "t_start": t_start + 100.0, "t_lowest": t_low + 100.0, "t_takeoff": t_takeoff + 100.0,
        "t_landing": t_land + 100.0,
        "flight_time": spec.flight_time,
        "jump_height_cm": 100.0 * spec.jump_height_m,
        "knee_min_deg": 180.0 - np.degrees(shank_lean[i_low] + thigh_lean[i_low]),
        "hip_min_deg": 180.0 - np.degrees(thigh_lean[i_low] + trunk_lean[i_low]),
        "cm_depth_cm": 100.0 * (hip[0, 1] - hip[i_low, 1]),
        "arm_takeoff_deg": spec.arm_takeoff,
        "arm_range_deg": spec.arm_takeoff - spec.arm_back,
        "px_per_m": spec.px_per_m,
        "distance_m": distance, "focal_px": spec.focal_px, "t": t + 100.0,
        "wrist_m": wrist[:, 1], "scale": scale, "horizon_y": horizon,
        # Body height that puts the eyes (drawn at the nose) at the standard 93.6 % of it.
        "body_height_m": float(nose[0, 1] / 0.936),
        "jump_reach_cm": 100.0 * float(wrist[air, 1].max()),
    }
    if spec.reach_before > 0:
        truth["standing_reach_cm"] = 100.0 * float(wrist[0, 1])
        truth["reach_gain_cm"] = truth["jump_reach_cm"] - truth["standing_reach_cm"]
        truth["t_reach_end"] = spec.reach_before + 100.0
    return pose, truth
