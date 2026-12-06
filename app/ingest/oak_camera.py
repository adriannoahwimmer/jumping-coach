"""Luxonis OAK-D Lite as a frame source (depthai v3).

Streams from one device, on one clock:
  "color"  the 13 MP colour camera, scaled to 720p, 30 fps, rolling shutter
  "mono"   one of the two global-shutter cameras, 640x480, 99 fps

The camera compresses every picture to JPEG itself, so receiving and buffering costs the
laptop almost nothing and its CPU stays free for the skeleton model. The camera's depth
pictures are not used in this version: with depth on, the global-shutter camera could
only run at 30 pictures per second, and the flight time is timed with it.
"""
from __future__ import annotations

import time

import depthai as dai

from app.config import CameraSettings
from app.ingest.frame_source import Frame, StreamInfo, rotated_size

JPEG_QUALITY = 92


class OakCamera:
    live = True

    def __init__(self, settings: CameraSettings):
        self.settings = settings
        self.streams: dict[str, StreamInfo] = {}
        self.device_name = ""
        self.usb_speed = ""
        self._pipeline: dai.Pipeline | None = None
        self._queues: dict[str, dai.MessageQueue] = {}

    def start(self) -> None:
        s = self.settings
        self.streams, self._queues = {}, {}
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
            mono_fps = float(s.mono_fps)
            mono = pipeline.create(dai.node.Camera).build(dai.CameraBoardSocket.CAM_B)
            mono.initialControl.setAutoExposureLimit(int(s.mono_max_exposure_us))
            out = mono.requestOutput(tuple(s.mono_size), type=dai.ImgFrame.Type.NV12, fps=mono_fps)
            self._queues["mono"] = self._encode(pipeline, out, mono_fps).createOutputQueue(maxSize=300, blocking=False)
            w, h = rotated_size(*s.mono_size, s.rotate)
            self.streams["mono"] = StreamInfo("mono", mono_fps, w, h, False)

        pipeline.start()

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
                t_device = msg.getTimestampDevice().total_seconds()
                frames.append(Frame(name, msg.getSequenceNum(), t_device,
                                    jpeg=bytes(msg.getData()), rotate=rotate, color=(name == "color")))
        if not frames:
            time.sleep(0.002)
            return frames
        frames.sort(key=lambda f: f.t)
        return frames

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
