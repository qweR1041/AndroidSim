"""High-speed background screen capture thread using direct ADB TCP socket framebuffer."""

from __future__ import annotations

import struct
import time

from PyQt5 import QtCore, QtGui

from ..adb_socket import AdbSocketClient, FramebufferFrame
from ..automation.controller import DeviceController


def decode_raw_screencap(raw: bytes) -> tuple[QtGui.QImage, int, int] | None:
    """Decode Android `screencap` uncompressed RGBA_8888/RGBX_8888 output into a QImage."""
    if len(raw) < 16:
        return None
    w, h, fmt = struct.unpack_from("<III", raw, 0)
    if w <= 0 or h <= 0 or w > 8192 or h > 8192:
        return None
    if fmt not in (1, 2):
        return None
    pixel_bytes = w * h * 4
    header_size = len(raw) - pixel_bytes
    if header_size not in (12, 16):
        return None
    payload = raw[header_size : header_size + pixel_bytes]
    img_fmt = QtGui.QImage.Format_RGBA8888 if fmt == 1 else QtGui.QImage.Format_RGBX8888
    qimg = QtGui.QImage(payload, w, h, w * 4, img_fmt)
    if qimg.isNull():
        return None
    return qimg.copy(), w, h


def decode_framebuffer_frame(fb: FramebufferFrame) -> tuple[QtGui.QImage, int, int] | None:
    """Convert raw ADB `framebuffer:` RGBA/BGRA bytes into a QImage."""
    if fb.bpp != 32 or len(fb.pixels) < fb.width * fb.height * 4:
        return None
    img_fmt = QtGui.QImage.Format_RGBA8888 if fb.red_offset == 0 else QtGui.QImage.Format_ARGB32
    qimg = QtGui.QImage(fb.pixels, fb.width, fb.height, fb.width * 4, img_fmt)
    if qimg.isNull():
        return None
    return qimg.copy(), fb.width, fb.height


class ScreenCaptureThread(QtCore.QThread):
    """Continuously captures frames via direct ADB TCP socket (zero subprocess spawn overhead)."""

    frame_ready = QtCore.pyqtSignal(QtGui.QImage, int, int, float)
    status_changed = QtCore.pyqtSignal(str, bool)

    def __init__(self, controller: DeviceController, target_fps: float = 30.0, parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self.ctrl = controller
        self.adb_sock = AdbSocketClient(serial=controller.config.device_serial)
        self.target_fps = max(1.0, min(60.0, target_fps))
        self.annotate_som = False
        self.paused = False
        self._running = True
        self._mode = "framebuffer"
        self._ema_fps = 0.0

    def stop(self) -> None:
        self._running = False
        self.wait(2500)

    def _capture_one(self) -> tuple[QtGui.QImage, int, int] | None:
        if self.annotate_som:
            png = self.ctrl.screenshot_bytes(annotate=True)
            qimg = QtGui.QImage.fromData(png, "PNG")
            return (qimg, qimg.width(), qimg.height()) if not qimg.isNull() else None

        if self._mode == "framebuffer":
            try:
                fb = self.adb_sock.capture_framebuffer(timeout=3.0)
                decoded = decode_framebuffer_frame(fb)
                if decoded is not None:
                    return decoded
                self._mode = "socket_screencap"
            except Exception:
                self._mode = "socket_screencap"

        if self._mode == "socket_screencap":
            try:
                raw = self.adb_sock.exec_screencap(timeout=3.0)
                decoded = decode_raw_screencap(raw)
                if decoded is not None:
                    return decoded
                self._mode = "subprocess_png"
            except Exception:
                self._mode = "subprocess_png"

        png = self.ctrl.screenshot_bytes(annotate=False)
        qimg = QtGui.QImage.fromData(png, "PNG")
        return (qimg, qimg.width(), qimg.height()) if not qimg.isNull() else None

    def run(self) -> None:
        was_online = False
        while self._running:
            if self.paused:
                self.msleep(200)
                continue

            t0 = time.monotonic()
            try:
                online = self.adb_sock.ping_online(timeout=0.8) or self.ctrl.adb.is_online()
                if not online:
                    if was_online:
                        self.status_changed.emit("模拟器未连接（点击右侧“启动模拟器”）", False)
                        was_online = False
                        self._mode = "framebuffer"
                    self.msleep(600)
                    continue

                if not was_online:
                    booted = self.ctrl.adb.is_boot_completed()
                    self.status_changed.emit("已连接" if booted else "系统启动中...", True)
                    if booted:
                        was_online = True
                        self._mode = "framebuffer"

                result = self._capture_one()
                if result is not None:
                    qimg, dw, dh = result
                    dt = max(0.001, time.monotonic() - t0)
                    inst_fps = 1.0 / dt
                    self._ema_fps = inst_fps if self._ema_fps <= 0 else (self._ema_fps * 0.7 + inst_fps * 0.3)
                    self.frame_ready.emit(qimg, dw, dh, self._ema_fps)
                    was_online = True
            except Exception as exc:
                self.status_changed.emit(f"画面采集等待中: {exc}", False)
                was_online = False
                self._mode = "framebuffer"
                self.msleep(500)
                continue

            min_period = 1.0 / max(1.0, self.target_fps)
            elapsed = time.monotonic() - t0
            sleep_ms = int(max(0.0, min_period - elapsed) * 1000)
            if sleep_ms > 0:
                self.msleep(sleep_ms)
