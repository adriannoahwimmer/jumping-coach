"""Luxonis OAK-D Lite as a frame source (depthai v3).

Streams from one device, on one clock:
  "color"  the 13 MP colour camera, scaled to 720p, 30 fps, rolling shutter
  "mono"   one of the two global-shutter cameras, 640x480, 99 fps
  depth    distance per pixel in millimetres, computed by the camera from its two
           global-shutter cameras and laid over the colour picture, about 16 per second

The camera compresses every picture to JPEG itself, so receiving and buffering costs the
laptop almost nothing and its CPU stays free for the skeleton model. Depth pictures cannot
be compressed that way; they arrive raw and are halved in size here.

If the camera does not start with depth switched on, it is started again without it: the
colour and high-speed streams matter more than the depth.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

import depthai as dai
import numpy as np

from app.config import CameraSettings
from app.ingest.frame_source import Frame, StreamInfo, rotate_image, rotated_size

JPEG_QUALITY = 92

# Runs on the camera: passes every n-th pair of left/right pictures on to the depth
# computation, so the high-speed stream keeps its full rate and the depth costs little.
_PAIR_SCRIPT = """
n = 0
while True:
    left = node.inputs["left"].get()
    right = node.inputs["right"].get()
    while left.getSequenceNum() < right.getSequenceNum():
        left = node.inputs["left"].get()
    while right.getSequenceNum() < left.getSequenceNum():
        right = node.inputs["right"].get()
    n += 1
    if n % EVERY == 0:
        node.outputs["left_out"].send(left)
        node.outputs["right_out"].send(right)
"""


@dataclass(slots=True)
class DepthFrame:
    seq: int
    t: float              # seconds on the camera's clock, the same clock as the pictures
    mm: np.ndarray        # distance per pixel in millimetres (0 = unknown), rotated like the pictures


class OakCamera:
    live = True

    def __init__(self, settings: CameraSettings):
        self.settings = settings
        self.streams: dict[str, StreamInfo] = {}
        self.device_name = ""
        self.usb_speed = ""
        self.depth_on = False
        self.depth_error: str | None = None
        self.depth_info: dict | None = None      # size and rate of the depth pictures, focal length of the colour picture
        self._pipeline: dai.Pipeline | None = None
        self._queues: dict[str, dai.MessageQueue] = {}
        self._depth_queue = None

    def start(self) -> None:
        want_depth = bool(getattr(self.settings, "use_depth", False)) and self.settings.use_mono
        if want_depth:
            try:
                self._build(depth=True)
                self.depth_on = True
                return
            except Exception as exc:
                self.depth_error = f"{type(exc).__name__}: {exc}"
                self.stop()
                time.sleep(1.5)
        self._build(depth=False)

    def _build(self, depth: bool) -> None:
        s = self.settings
        self.streams, self._queues, self._depth_queue, self.depth_info = {}, {}, None, None
        pipeline = dai.Pipeline()
        self._pipeline = pipeline
        device = pipeline.getDefaultDevice()
        self.device_name = device.getDeviceName()
        self.usb_speed = str(device.getUsbSpeed()).split(".")[-1]

        color = pipeline.create(dai.node.Camera).build(dai.CameraBoardSocket.CAM_A)
        color.initialControl.setAutoExposureLimit(int(s.color_max_exposure_us))
        # Focus once at start, then hold: continuous autofocus could hunt during a jump.
        color.initialControl.setAutoFocusMode(dai.CameraControl.AutoFocusMode.AUTO)
        color.initialControl.setAutoFocusTrigger()
        color_out = color.requestOutput(tuple(s.color_size), type=dai.ImgFrame.Type.NV12, fps=s.color_fps)
        self._queues["color"] = self._encode(pipeline, color_out, s.color_fps).createOutputQueue(maxSize=90, blocking=False)
        w, h = rotated_size(*s.color_size, s.rotate)
        self.streams["color"] = StreamInfo("color", s.color_fps, w, h, True)

        if s.use_mono:
            mono = pipeline.create(dai.node.Camera).build(dai.CameraBoardSocket.CAM_B)
            mono.initialControl.setAutoExposureLimit(int(s.mono_max_exposure_us))
            out = mono.requestOutput(tuple(s.mono_size), type=dai.ImgFrame.Type.NV12, fps=s.mono_fps)
            self._queues["mono"] = self._encode(pipeline, out, s.mono_fps).createOutputQueue(maxSize=300, blocking=False)
            w, h = rotated_size(*s.mono_size, s.rotate)
            self.streams["mono"] = StreamInfo("mono", s.mono_fps, w, h, False)

            if depth:
                right = pipeline.create(dai.node.Camera).build(dai.CameraBoardSocket.CAM_C)
                right.initialControl.setAutoExposureLimit(int(s.mono_max_exposure_us))
                left_out = mono.requestOutput(tuple(s.mono_size), fps=s.mono_fps)
                right_out = right.requestOutput(tuple(s.mono_size), fps=s.mono_fps)
                every = max(1, int(s.depth_every))
                pairs = pipeline.create(dai.node.Script)
                pairs.setScript(_PAIR_SCRIPT.replace("EVERY", str(every)))
                left_out.link(pairs.inputs["left"])
                right_out.link(pairs.inputs["right"])
                stereo = pipeline.create(dai.node.StereoDepth)
                # (Inputs and outputs of a script share one list of names, so they differ.)
                pairs.outputs["left_out"].link(stereo.left)
                pairs.outputs["right_out"].link(stereo.right)
                stereo.setLeftRightCheck(True)       # drops pixels the two cameras disagree on
                stereo.setSubpixel(True)             # finer distance steps, needed beyond 2 m
                try:
                    stereo.setSubpixelFractionalBits(5)
                except Exception:
                    pass
                # Depth laid over the colour picture, at half its size: a full-size depth picture
                # is 1.8 MB, too much for a USB 2 connection next to the two video streams.
                small = color.requestOutput((int(s.color_size[0]) // 2, int(s.color_size[1]) // 2), fps=s.color_fps)
                small.link(stereo.inputAlignTo)
                self._depth_queue = stereo.depth.createOutputQueue(maxSize=6, blocking=False)
                self.depth_info = {"fps": round(s.mono_fps / every, 1), **self._focal(device, s)}

        pipeline.start()

    @staticmethod
    def _focal(device, s: CameraSettings) -> dict:
        """Focal length of the colour picture in pixels, for the picture as it is stored
        (after rotation): the vertical one turns picture rows into metres."""
        try:
            k = device.readCalibration().getCameraIntrinsics(dai.CameraBoardSocket.CAM_A, int(s.color_size[0]),
                                                             int(s.color_size[1]))
            fx, fy = float(k[0][0]), float(k[1][1])
        except Exception:
            return {}
        upright = int(s.rotate) % 180 == 90
        return {"focal_px": fx if upright else fy, "focal_across_px": fy if upright else fx}

    @staticmethod
    def _encode(pipeline: dai.Pipeline, output, fps: float):
        encoder = pipeline.create(dai.node.VideoEncoder).build(
            output, frameRate=fps, profile=dai.VideoEncoderProperties.Profile.MJPEG, quality=JPEG_QUALITY)
        return encoder.out

    def read(self) -> list[Frame]:
        frames: list[Frame] = []
        rotate = self.settings.rotate
        for name, queue in self._queues.items():
            for msg in queue.tryGetAll():
                # seq is the device's own frame counter, so dropped frames show up as gaps.
                frames.append(Frame(name, msg.getSequenceNum(), msg.getTimestampDevice().total_seconds(),
                                    jpeg=bytes(msg.getData()), rotate=rotate, color=(name == "color")))
        if not frames:
            time.sleep(0.002)
            return frames
        frames.sort(key=lambda f: f.t)
        return frames

    def read_depth(self) -> list[DepthFrame]:
        """Depth pictures that arrived since the last call, rotated like the pictures."""
        if self._depth_queue is None:
            return []
        out = []
        for msg in self._depth_queue.tryGetAll():
            mm = msg.getFrame()
            if mm.shape[1] > 800:                      # the camera sent it full size after all
                mm = mm[::2, ::2]
            mm = np.ascontiguousarray(rotate_image(mm, self.settings.rotate))
            out.append(DepthFrame(msg.getSequenceNum(), msg.getTimestampDevice().total_seconds(), mm))
            if self.depth_info is not None and "width" not in self.depth_info:
                self.depth_info.update(width=int(mm.shape[1]), height=int(mm.shape[0]))
        return out

    def stop(self) -> None:
        if self._pipeline is not None:
            try:
                self._pipeline.stop()
            except Exception:
                pass
            try:
                self._pipeline.close()
            except Exception:
                pass
            self._pipeline = None
            self._queues.clear()
            self._depth_queue = None
