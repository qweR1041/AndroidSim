"""Offscreen PyQt5 tests for AndroidSim desktop graphical window, raw screencap decoder, and mouse/keyboard events."""

from __future__ import annotations

import os
import struct
import unittest
from unittest.mock import MagicMock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5 import QtCore, QtGui, QtWidgets

from androidsim.adb import AdbResult
from androidsim.adb_socket import FramebufferFrame, parse_framebuffer_header
from androidsim.automation.controller import DeviceController
from androidsim.config import AndroidSimConfig
from androidsim.gui.main_window import AndroidSimMainWindow
from androidsim.gui.native_embed import compute_fitted_rect
from androidsim.gui.phone_canvas import PhoneScreenWidget, map_widget_to_device
from androidsim.gui.screen_capture import decode_framebuffer_frame, decode_raw_screencap


class TestGuiComponents(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def test_decode_raw_screencap_16byte_and_12byte_headers(self) -> None:
        w, h = 4, 6
        pixels = bytes([255, 0, 0, 255] * (w * h))

        raw16 = struct.pack("<IIII", w, h, 1, 0) + pixels
        res16 = decode_raw_screencap(raw16)
        self.assertIsNotNone(res16)
        assert res16 is not None
        img16, dw, dh = res16
        self.assertEqual((dw, dh), (4, 6))
        self.assertEqual((img16.width(), img16.height()), (4, 6))

        raw12 = struct.pack("<III", w, h, 1) + pixels
        res12 = decode_raw_screencap(raw12)
        self.assertIsNotNone(res12)

        self.assertIsNone(decode_raw_screencap(b"short"))

    def test_adb_framebuffer_v1_v2_header_and_decode(self) -> None:
        w, h = 4, 4
        size = w * h * 4
        hdr_v2 = struct.pack("<14I", 2, 32, 1, size, w, h, 0, 8, 16, 8, 8, 8, 24, 8)
        ver, bpp, sz, rw, rh, r_off, b_off = parse_framebuffer_header(hdr_v2)
        self.assertEqual((ver, bpp, sz, rw, rh, r_off, b_off), (2, 32, size, w, h, 0, 16))

        hdr_v1 = struct.pack("<13I", 1, 32, size, w, h, 16, 8, 0, 8, 8, 8, 24, 8)
        ver1, bpp1, sz1, rw1, rh1, r_off1, b_off1 = parse_framebuffer_header(hdr_v1)
        self.assertEqual((ver1, bpp1, sz1, rw1, rh1, r_off1, b_off1), (1, 32, size, w, h, 16, 0))

        fb = FramebufferFrame(pixels=bytes([10, 20, 30, 255] * 16), width=w, height=h, bpp=32, red_offset=0, blue_offset=16)
        decoded = decode_framebuffer_frame(fb)
        self.assertIsNotNone(decoded)
        assert decoded is not None
        self.assertEqual((decoded[1], decoded[2]), (4, 4))

    def test_coordinate_mapping(self) -> None:
        rect = QtCore.QRectF(100.0, 50.0, 200.0, 400.0)
        self.assertIsNone(map_widget_to_device(10.0, 10.0, rect, 1080, 2400))
        self.assertEqual(map_widget_to_device(100.0, 50.0, rect, 1080, 2400), (0, 0))
        self.assertEqual(map_widget_to_device(200.0, 250.0, rect, 1080, 2400), (540, 1200))

    def test_compute_fitted_rect_preserves_phone_aspect(self) -> None:
        x, y, w, h = compute_fitted_rect(100, 50, 600, 800, 720, 1600)
        self.assertEqual((y, h), (50, 800))
        self.assertEqual(w, 360)
        self.assertEqual(x, 100 + (600 - 360) // 2)

    def test_phone_canvas_mouse_and_keyboard_signals(self) -> None:
        canvas = PhoneScreenWidget()
        canvas.resize(400, 800)
        canvas._image_rect = QtCore.QRectF(50.0, 20.0, 300.0, 666.0)  # noqa: SLF001
        canvas._device_w, canvas._device_h = 1080, 2400  # noqa: SLF001

        taps: list[tuple[int, int]] = []
        swipes: list[tuple[int, int, int, int, int]] = []
        keys: list[str] = []
        texts: list[str] = []

        canvas.tap_requested.connect(lambda x, y: taps.append((x, y)))
        canvas.swipe_requested.connect(lambda x1, y1, x2, y2, d: swipes.append((x1, y1, x2, y2, d)))
        canvas.key_requested.connect(lambda k: keys.append(k))
        canvas.text_requested.connect(lambda t: texts.append(t))

        # Left click -> tap
        pos = QtCore.QPoint(200, 353)
        canvas.mousePressEvent(
            QtGui.QMouseEvent(QtCore.QEvent.MouseButtonPress, pos, QtCore.Qt.LeftButton, QtCore.Qt.LeftButton, QtCore.Qt.NoModifier)
        )
        canvas.mouseReleaseEvent(
            QtGui.QMouseEvent(QtCore.QEvent.MouseButtonRelease, pos, QtCore.Qt.LeftButton, QtCore.Qt.NoButton, QtCore.Qt.NoModifier)
        )
        self.assertEqual(len(taps), 1)
        self.assertAlmostEqual(taps[0][0], 540, delta=5)

        # Left drag -> swipe
        p1, p2 = QtCore.QPoint(200, 500), QtCore.QPoint(200, 200)
        canvas.mousePressEvent(
            QtGui.QMouseEvent(QtCore.QEvent.MouseButtonPress, p1, QtCore.Qt.LeftButton, QtCore.Qt.LeftButton, QtCore.Qt.NoModifier)
        )
        canvas.mouseMoveEvent(
            QtGui.QMouseEvent(QtCore.QEvent.MouseMove, p2, QtCore.Qt.NoButton, QtCore.Qt.LeftButton, QtCore.Qt.NoModifier)
        )
        canvas.mouseReleaseEvent(
            QtGui.QMouseEvent(QtCore.QEvent.MouseButtonRelease, p2, QtCore.Qt.LeftButton, QtCore.Qt.NoButton, QtCore.Qt.NoModifier)
        )
        self.assertEqual(len(swipes), 1)
        self.assertGreater(swipes[0][1], swipes[0][3])

        # Right click -> BACK
        canvas.mousePressEvent(
            QtGui.QMouseEvent(QtCore.QEvent.MouseButtonPress, pos, QtCore.Qt.RightButton, QtCore.Qt.RightButton, QtCore.Qt.NoModifier)
        )
        self.assertEqual(keys[-1], "BACK")

        # Keyboard Enter -> ENTER & IME commit -> text
        canvas.keyPressEvent(QtGui.QKeyEvent(QtCore.QEvent.KeyPress, QtCore.Qt.Key_Return, QtCore.Qt.NoModifier))
        self.assertEqual(keys[-1], "ENTER")
        ime_ev = QtGui.QInputMethodEvent()
        ime_ev.setCommitString("中文测试")
        canvas.inputMethodEvent(ime_ev)
        self.assertEqual(texts[-1], "中文测试")

    def test_main_window_instantiates_and_closes(self) -> None:
        cfg = AndroidSimConfig()
        ctrl = DeviceController(cfg)
        ctrl.adb = MagicMock()
        ctrl.adb.is_online.return_value = False
        ctrl.adb.shell.return_value = AdbResult(0, "", "")
        ctrl.emulator.adb = ctrl.adb
        ctrl.shared.adb = ctrl.adb
        ctrl.sim.adb = ctrl.adb
        ctrl.apps.adb = ctrl.adb
        ctrl.human.adb = ctrl.adb

        win = AndroidSimMainWindow(ctrl, auto_start=False, start_capture=False)
        self.assertEqual(win.tabs.count(), 5)
        self.assertEqual(win.screen_stack.count(), 2)
        self.assertFalse(win.native_host.is_embedded)
        win.close()


if __name__ == "__main__":
    unittest.main()
