"""Interactive smartphone screen widget with mouse, touch-drag, wheel, keyboard, IME, and file drop."""

from __future__ import annotations

import time
from pathlib import Path

from PyQt5 import QtCore, QtGui, QtWidgets


def map_widget_to_device(
    wx: float,
    wy: float,
    image_rect: QtCore.QRectF,
    device_width: int,
    device_height: int,
) -> tuple[int, int] | None:
    """Map widget coordinates to Android framebuffer coordinates; return None if outside screen."""
    if image_rect.width() <= 0 or image_rect.height() <= 0 or device_width <= 0 or device_height <= 0:
        return None
    if not image_rect.contains(wx, wy):
        return None
    rx = (wx - image_rect.left()) / image_rect.width()
    ry = (wy - image_rect.top()) / image_rect.height()
    dx = int(round(rx * (device_width - 1)))
    dy = int(round(ry * (device_height - 1)))
    dx = max(0, min(device_width - 1, dx))
    dy = max(0, min(device_height - 1, dy))
    return dx, dy


class PhoneScreenWidget(QtWidgets.QWidget):
    """Renders live Android screen and translates PC mouse/keyboard/file-drop events into device signals."""

    tap_requested = QtCore.pyqtSignal(int, int)
    long_press_requested = QtCore.pyqtSignal(int, int, int)
    swipe_requested = QtCore.pyqtSignal(int, int, int, int, int)
    key_requested = QtCore.pyqtSignal(str)
    text_requested = QtCore.pyqtSignal(str)
    file_dropped = QtCore.pyqtSignal(str)

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._frame: QtGui.QImage | None = None
        self._device_w = 1080
        self._device_h = 2400
        self._image_rect = QtCore.QRectF()
        self._placeholder = "模拟器未运行\n点击右侧【启动模拟器】开始预览与键鼠控制"

        self._press_pos_widget: QtCore.QPointF | None = None
        self._press_pos_device: tuple[int, int] | None = None
        self._current_drag_widget: QtCore.QPointF | None = None
        self._press_time = 0.0

        self._text_buffer = ""
        self._text_flush_timer = QtCore.QTimer(self)
        self._text_flush_timer.setSingleShot(True)
        self._text_flush_timer.setInterval(110)
        self._text_flush_timer.timeout.connect(self._flush_text_buffer)

        self.setMinimumSize(320, 620)
        self.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding)
        self.setFocusPolicy(QtCore.Qt.StrongFocus)
        self.setAttribute(QtCore.Qt.WA_InputMethodEnabled, True)
        self.setAcceptDrops(True)
        self.setCursor(QtCore.Qt.PointingHandCursor)

    @property
    def device_size(self) -> tuple[int, int]:
        return self._device_w, self._device_h

    def set_placeholder(self, text: str) -> None:
        self._placeholder = text
        if self._frame is None:
            self.update()

    def clear_frame(self, message: str = "模拟器已停止") -> None:
        self._frame = None
        self._placeholder = message
        self.update()

    @QtCore.pyqtSlot(QtGui.QImage, int, int, float)
    def update_frame(self, image: QtGui.QImage, device_w: int, device_h: int, _fps: float = 0.0) -> None:
        self._frame = image
        self._device_w = max(1, device_w)
        self._device_h = max(1, device_h)
        self.update()

    def _compute_image_rect(self) -> QtCore.QRectF:
        margin = 10.0
        avail_w = max(1.0, self.width() - margin * 2)
        avail_h = max(1.0, self.height() - margin * 2)
        aspect = self._device_w / max(1, self._device_h)
        if avail_w / avail_h > aspect:
            h = avail_h
            w = h * aspect
        else:
            w = avail_w
            h = w / aspect
        left = (self.width() - w) / 2.0
        top = (self.height() - h) / 2.0
        return QtCore.QRectF(left, top, w, h)

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.Antialiasing, True)
        painter.setRenderHint(QtGui.QPainter.SmoothPixmapTransform, True)

        painter.fillRect(self.rect(), QtGui.QColor("#0b1220"))
        self._image_rect = self._compute_image_rect()

        # Phone bezel border
        bezel = self._image_rect.adjusted(-6, -6, 6, 6)
        border_color = QtGui.QColor("#38bdf8") if self.hasFocus() else QtGui.QColor("#334155")
        painter.setPen(QtGui.QPen(border_color, 2.0))
        painter.setBrush(QtGui.QColor("#020617"))
        painter.drawRoundedRect(bezel, 16, 16)

        if self._frame is not None and not self._frame.isNull():
            painter.drawImage(self._image_rect, self._frame)
        else:
            painter.setPen(QtGui.QColor("#94a3b8"))
            font = painter.font()
            font.setPointSize(11)
            painter.setFont(font)
            painter.drawText(self._image_rect, QtCore.Qt.AlignCenter | QtCore.Qt.TextWordWrap, self._placeholder)

        # Draw live drag gesture indicator
        if self._press_pos_widget is not None and self._current_drag_widget is not None:
            pen = QtGui.QPen(QtGui.QColor(56, 189, 248, 210), 3.0)
            painter.setPen(pen)
            painter.drawLine(self._press_pos_widget, self._current_drag_widget)
            painter.setBrush(QtGui.QColor(56, 189, 248, 180))
            painter.drawEllipse(self._current_drag_widget, 6, 6)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        self.setFocus()
        if event.button() == QtCore.Qt.RightButton:
            self.key_requested.emit("BACK")
            return
        if event.button() == QtCore.Qt.MiddleButton:
            self.key_requested.emit("HOME")
            return
        if event.button() != QtCore.Qt.LeftButton:
            return

        pt = QtCore.QPointF(event.pos())
        mapped = map_widget_to_device(pt.x(), pt.y(), self._image_rect, self._device_w, self._device_h)
        if mapped is None:
            return
        self._press_pos_widget = pt
        self._current_drag_widget = pt
        self._press_pos_device = mapped
        self._press_time = time.monotonic()
        self.update()

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        if self._press_pos_widget is not None and (event.buttons() & QtCore.Qt.LeftButton):
            self._current_drag_widget = QtCore.QPointF(event.pos())
            self.update()

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        if event.button() != QtCore.Qt.LeftButton or self._press_pos_device is None or self._press_pos_widget is None:
            return
        end_widget = QtCore.QPointF(event.pos())
        # Clamp release point to screen edge if dragged slightly outside
        clamped_x = max(self._image_rect.left(), min(self._image_rect.right() - 0.1, end_widget.x()))
        clamped_y = max(self._image_rect.top(), min(self._image_rect.bottom() - 0.1, end_widget.y()))
        end_dev = map_widget_to_device(clamped_x, clamped_y, self._image_rect, self._device_w, self._device_h)
        start_dev = self._press_pos_device
        elapsed_ms = int((time.monotonic() - self._press_time) * 1000)

        dist_widget = QtCore.QLineF(self._press_pos_widget, end_widget).length()
        self._press_pos_widget = None
        self._current_drag_widget = None
        self._press_pos_device = None
        self.update()

        if end_dev is None:
            return

        if dist_widget >= 12.0:
            dur = max(150, min(900, elapsed_ms if elapsed_ms > 120 else 300))
            self.swipe_requested.emit(start_dev[0], start_dev[1], end_dev[0], end_dev[1], dur)
        elif elapsed_ms >= 450:
            self.long_press_requested.emit(start_dev[0], start_dev[1], min(2000, elapsed_ms))
        else:
            self.tap_requested.emit(start_dev[0], start_dev[1])

    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:  # noqa: N802
        delta = event.angleDelta().y()
        if delta == 0:
            return
        pt = QtCore.QPointF(event.pos())
        mapped = map_widget_to_device(pt.x(), pt.y(), self._image_rect, self._device_w, self._device_h)
        cx, cy = mapped if mapped else (self._device_w // 2, self._device_h // 2)
        step = max(180, int(self._device_h * 0.22))
        if delta > 0:
            # Scroll up -> drag finger down
            y1 = max(60, cy - step // 2)
            y2 = min(self._device_h - 60, cy + step // 2)
        else:
            # Scroll down -> drag finger up
            y1 = min(self._device_h - 60, cy + step // 2)
            y2 = max(60, cy - step // 2)
        self.swipe_requested.emit(cx, y1, cx, y2, 240)

    def _flush_text_buffer(self) -> None:
        if self._text_buffer:
            txt = self._text_buffer
            self._text_buffer = ""
            self.text_requested.emit(txt)

    def inputMethodEvent(self, event: QtGui.QInputMethodEvent) -> None:  # noqa: N802
        commit = event.commitString()
        if commit:
            self._flush_text_buffer()
            self.text_requested.emit(commit)
        event.accept()

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:  # noqa: N802
        key = event.key()
        mods = event.modifiers()

        # Clipboard paste shortcut Ctrl+V -> supports Chinese/Unicode pasting directly into Android!
        if (mods & QtCore.Qt.ControlModifier) and key == QtCore.Qt.Key_V:
            self._flush_text_buffer()
            clip = QtWidgets.QApplication.clipboard().text()
            if clip:
                self.text_requested.emit(clip)
            return

        if (mods & QtCore.Qt.ControlModifier) and key == QtCore.Qt.Key_A:
            self._flush_text_buffer()
            self.key_requested.emit("KEYCODE_CTRL_A")
            return

        special_map = {
            QtCore.Qt.Key_Backspace: "DEL",
            QtCore.Qt.Key_Delete: "KEYCODE_FORWARD_DEL",
            QtCore.Qt.Key_Return: "ENTER",
            QtCore.Qt.Key_Enter: "ENTER",
            QtCore.Qt.Key_Escape: "BACK",
            QtCore.Qt.Key_Home: "HOME",
            QtCore.Qt.Key_Tab: "TAB",
            QtCore.Qt.Key_Up: "KEYCODE_DPAD_UP",
            QtCore.Qt.Key_Down: "KEYCODE_DPAD_DOWN",
            QtCore.Qt.Key_Left: "KEYCODE_DPAD_LEFT",
            QtCore.Qt.Key_Right: "KEYCODE_DPAD_RIGHT",
            QtCore.Qt.Key_PageUp: "KEYCODE_PAGE_UP",
            QtCore.Qt.Key_PageDown: "KEYCODE_PAGE_DOWN",
        }
        if key in special_map:
            self._flush_text_buffer()
            self.key_requested.emit(special_map[key])
            return

        text = event.text()
        if text and text.isprintable():
            self._text_buffer += text
            self._text_flush_timer.start()
            return

        super().keyPressEvent(event)

    def dragEnterEvent(self, event: QtGui.QDragEnterEvent) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event: QtGui.QDropEvent) -> None:  # noqa: N802
        for url in event.mimeData().urls():
            local = url.toLocalFile()
            if local and Path(local).is_file():
                self.file_dropped.emit(local)
        event.acceptProposedAction()
