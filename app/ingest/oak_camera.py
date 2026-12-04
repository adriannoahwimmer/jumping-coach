"""Luxonis OAK-D Lite as a frame source (depthai v3).

Two streams from one device, on one clock:
  "color"  the 13 MP colour camera, scaled to 720p, 30 fps, rolling shutter
  "mono"   one of the two global-shutter cameras, 640x480, 99 fps

The skeleton is computed on the laptop; the camera only delivers timestamped frames.
"""
from __future__ import annotations

import time

import depthai as dai

from app.config import CameraSettings
from app.ingest.frame_source import Frame, StreamInfo, rotate_image, rotated_size


class OakCamera:
    live = True

    def __init__(self, settings: CameraSettings):
        self.settings = settings
        self.streams: dict[str, StreamInfo] = {}
        self.device_name = ""
        self.usb_speed = ""
        self._pipeline: dai.Pipeline | None = None
        self._queues: dict[str, dai.MessageQueue] = {}
        self._seq: dict[str, int] = {}

    def start(self) -> None:
        s = self.settings
        pipeline = dai.Pipeline()
        device = pipeline.getDefaultDevice()
        self.device_name = device.getDeviceName()
        self.usb_speed = str(device.getUsbSpeed()).split(".")[-1]

        color = pipeline.create(dai.node.Camera).build(dai.CameraBoardSocket.CAM_A)
        color.initialControl.setAutoExposureLimit(int(s.color_max_exposure_us))
        # Focus once at start, then hold: continuous autofocus could hunt during a jump.
        color.initialControl.setAutoFocusMode(dai.CameraControl.AutoFocusMode.AUTO)
        color.initialControl.setAutoFocusTrigger()
        out = color.requestOutput(tuple(s.color_size), type=dai.ImgFrame.Type.NV12, fps=s.color_fps)
        self._queues["color"] = out.createOutputQueue(maxSize=16, blocking=False)
        w, h = rotated_size(*s.color_size, s.rotate)
        self.streams["color"] = StreamInfo("color", s.color_fps, w, h, True)

        if s.use_mono:
            mono = pipeline.create(dai.node.Camera).build(dai.CameraBoardSocket.CAM_B)
            mono.initialControl.setAutoExposureLimit(int(s.mono_max_exposure_us))
            out = mono.requestOutput(tuple(s.mono_size), type=dai.ImgFrame.Type.GRAY8, fps=s.mono_fps)
            self._queues["mono"] = out.createOutputQueue(maxSize=64, blocking=False)
            w, h = rotated_size(*s.mono_size, s.rotate)
            self.streams["mono"] = StreamInfo("mono", s.mono_fps, w, h, False)

        self._seq = {name: 0 for name in self._queues}
        pipeline.start()
        self._pipeline = pipeline

    def read(self) -> list[Frame]:
        frames: list[Frame] = []
        for name, queue in self._queues.items():
            for msg in queue.tryGetAll():
                image = rotate_image(msg.getCvFrame(), self.settings.rotate)
                # The device's own frame counter, so dropped frames show up as gaps.
                frames.append(Frame(name, msg.getSequenceNum(), msg.getTimestampDevice().total_seconds(), image))
        if not frames:
            time.sleep(0.002)
            return frames
        frames.sort(key=lambda f: f.t)
        return frames

    def stop(self) -> None:
        if self._pipeline is not None:
            try:
                self._pipeline.stop()
                self._pipeline.close()
            except Exception:
                pass
            self._pipeline = None
            self._queues.clear()
