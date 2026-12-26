"""Windows Win32 native 60FPS GPU Emulator window integration (borderless owned-window merge)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import sys
from dataclasses import dataclass

from PyQt5 import QtCore, QtGui, QtWidgets

GWL_STYLE = -16
GWL_EXSTYLE = -20
GWLP_HWNDPARENT = -8

WS_VISIBLE = 0x10000000
WS_CLIPSIBLINGS = 0x04000000
WS_CLIPCHILDREN = 0x02000000
WS_POPUP = 0x80000000
WS_CAPTION = 0x00C00000
WS_THICKFRAME = 0x00040000
WS_MINIMIZEBOX = 0x00020000
WS_MAXIMIZEBOX = 0x00010000
WS_SYSMENU = 0x00080000
WS_BORDER = 0x00800000
WS_DLGFRAME = 0x00400000

WS_EX_APPWINDOW = 0x00040000
WS_EX_WINDOWEDGE = 0x00000100
WS_EX_DLGMODALFRAME = 0x00000001
WS_EX_TOOLWINDOW = 0x00000080

SW_HIDE = 0
SW_SHOW = 5
SW_SHOWNA = 8
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
SWP_SHOWWINDOW = 0x0040

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


@dataclass
class EmulatorWindowGroup:
    main_hwnd: int
    pid: int
    title: str
    sibling_hwnds: list[int]


def _get_user32() -> ctypes.WinDLL:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    ptr_t = ctypes.c_ssize_t
    if ctypes.sizeof(ctypes.c_void_p) == 8:
        user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetWindowLongPtrW.restype = ptr_t
        user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ptr_t]
        user32.SetWindowLongPtrW.restype = ptr_t
    else:
        user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetWindowLongW.restype = ctypes.c_long
        user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
        user32.SetWindowLongW.restype = ctypes.c_long
    user32.SetWindowPos.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    user32.SetWindowPos.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(_RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    return user32


def _get_window_long(user32: ctypes.WinDLL, hwnd: int, index: int) -> int:
    if ctypes.sizeof(ctypes.c_void_p) == 8:
        return int(user32.GetWindowLongPtrW(hwnd, index))
    return int(user32.GetWindowLongW(hwnd, index))


def _set_window_long(user32: ctypes.WinDLL, hwnd: int, index: int, value: int) -> int:
    if ctypes.sizeof(ctypes.c_void_p) == 8:
        return int(user32.SetWindowLongPtrW(hwnd, index, value))
    return int(user32.SetWindowLongW(hwnd, index, value))


def _get_process_image_name(pid: int) -> str:
    if sys.platform != "win32" or pid <= 0:
        return ""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL

    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(512)
        buf = ctypes.create_unicode_buffer(512)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return buf.value
        return ""
    finally:
        kernel32.CloseHandle(handle)


def _window_area(user32: ctypes.WinDLL, hwnd: int) -> int:
    rect = _RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return 0
    return max(0, rect.right - rect.left) * max(0, rect.bottom - rect.top)


def compute_fitted_rect(
    container_left: int,
    container_top: int,
    container_width: int,
    container_height: int,
    aspect_w: int = 720,
    aspect_h: int = 1600,
) -> tuple[int, int, int, int]:
    """Compute an aspect-ratio-preserving centered (x, y, w, h) inside the container rect."""
    if container_width <= 0 or container_height <= 0 or aspect_w <= 0 or aspect_h <= 0:
        return container_left, container_top, max(1, container_width), max(1, container_height)
    aspect = aspect_w / aspect_h
    if container_width / container_height > aspect:
        h = container_height
        w = max(1, int(round(h * aspect)))
    else:
        w = container_width
        h = max(1, int(round(w / aspect)))
    x = container_left + (container_width - w) // 2
    y = container_top + (container_height - h) // 2
    return x, y, w, h


def find_emulator_window_group(avd_name: str, console_port: int = 5554) -> EmulatorWindowGroup | None:
    """Locate the main native Android Emulator GPU window and any sibling floating toolbars."""
    if sys.platform != "win32":
        return None
    user32 = _get_user32()
    title_targets = (
        f"android emulator - {avd_name}:{console_port}".lower(),
        f"{avd_name}:{console_port}".lower(),
        f"android emulator - {avd_name}".lower(),
    )

    all_top: list[tuple[int, int, str, int]] = []
    enum_proc_t = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        pid_val = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
        pid = int(pid_val.value)
        length = user32.GetWindowTextLengthW(hwnd)
        title = ""
        if length > 0:
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value
        area = _window_area(user32, hwnd)
        all_top.append((int(hwnd), pid, title, area))
        return True

    user32.EnumWindows(enum_proc_t(_cb), 0)

    matched_pid: int | None = None
    main_hwnd: int | None = None
    main_title = ""
    for hwnd, pid, title, area in sorted(all_top, key=lambda x: x[3], reverse=True):
        low = title.lower()
        if any(t in low for t in title_targets) and "androidsim 桌面模拟器" not in low:
            main_hwnd = hwnd
            matched_pid = pid
            main_title = title
            break

    if main_hwnd is None:
        qemu_candidates: list[tuple[int, int, str, int]] = []
        seen_pids: dict[int, bool] = {}
        for hwnd, pid, title, area in all_top:
            if area < 10000:
                continue
            if pid not in seen_pids:
                img = _get_process_image_name(pid).lower()
                seen_pids[pid] = ("qemu-system" in img) or img.endswith("emulator.exe")
            if seen_pids[pid]:
                qemu_candidates.append((hwnd, pid, title, area))
        if qemu_candidates:
            qemu_candidates.sort(key=lambda x: x[3], reverse=True)
            main_hwnd, matched_pid, main_title, _ = qemu_candidates[0]

    if main_hwnd is None or matched_pid is None:
        return None

    siblings = [hwnd for hwnd, pid, _t, _a in all_top if pid == matched_pid and hwnd != main_hwnd]
    return EmulatorWindowGroup(main_hwnd=main_hwnd, pid=matched_pid, title=main_title, sibling_hwnds=siblings)


def find_emulator_window(avd_name: str, console_port: int = 5554) -> int | None:
    grp = find_emulator_window_group(avd_name, console_port)
    return grp.main_hwnd if grp else None


def is_window_alive(hwnd: int | None) -> bool:
    if sys.platform != "win32" or not hwnd:
        return False
    user32 = _get_user32()
    return bool(user32.IsWindow(hwnd))


class NativeEmulatorHostWidget(QtWidgets.QWidget):
    """Visually merges the native 60FPS OpenGL/Vulkan QEMU window inside this widget's rect.

    Uses a borderless Win32 owned window (`GWLP_HWNDPARENT`, NOT `SetParent`) so the foreign
    NVIDIA OpenGL/Vulkan DWM swapchain stays 100% intact at 60 FPS without turning black,
    while disappearing from the taskbar and tracking this widget's exact screen coordinates.
    """

    def __init__(self, aspect_w: int = 720, aspect_h: int = 1600, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._aspect_w = max(1, aspect_w)
        self._aspect_h = max(1, aspect_h)
        self._embedded_hwnd: int | None = None
        self._embedded_pid: int | None = None
        self._orig_style: int = 0
        self._orig_exstyle: int = 0
        self._hidden_siblings: list[int] = []
        self._overlay_hidden = False
        self.setAttribute(QtCore.Qt.WA_NativeWindow, True)
        self.setMinimumSize(320, 620)
        self.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding)
        self.setStyleSheet("background-color: #0b1220; border: 1px solid #334155; border-radius: 12px;")

    @property
    def is_embedded(self) -> bool:
        return self._embedded_hwnd is not None and is_window_alive(self._embedded_hwnd)

    @property
    def embedded_hwnd(self) -> int | None:
        return self._embedded_hwnd

    def set_aspect(self, w: int, h: int) -> None:
        if w > 0 and h > 0:
            self._aspect_w = w
            self._aspect_h = h
            self.sync_geometry(force=True)

    def attach(self, group: EmulatorWindowGroup) -> bool:
        """Strip borders/taskbar icon, set owner to our top-level window, and pin to our viewport."""
        if sys.platform != "win32" or not is_window_alive(group.main_hwnd):
            return False
        if self._embedded_hwnd == group.main_hwnd and is_window_alive(self._embedded_hwnd):
            self.sync_geometry(force=True)
            return True

        self.detach()
        user32 = _get_user32()
        hwnd = group.main_hwnd

        # Hide floating QEMU side toolbars
        self._hidden_siblings = []
        for sib in group.sibling_hwnds:
            if is_window_alive(sib):
                user32.ShowWindow(sib, SW_HIDE)
                self._hidden_siblings.append(sib)

        self._orig_style = _get_window_long(user32, hwnd, GWL_STYLE)
        self._orig_exstyle = _get_window_long(user32, hwnd, GWL_EXSTYLE)

        # Keep as borderless top-level WS_POPUP (never WS_CHILD/SetParent) to preserve RTX GPU rendering
        strip_mask = (
            WS_CAPTION
            | WS_THICKFRAME
            | WS_MINIMIZEBOX
            | WS_MAXIMIZEBOX
            | WS_SYSMENU
            | WS_BORDER
            | WS_DLGFRAME
        )
        new_style = (self._orig_style & ~strip_mask) | WS_POPUP | WS_VISIBLE | WS_CLIPSIBLINGS | WS_CLIPCHILDREN
        new_exstyle = (self._orig_exstyle & ~(WS_EX_APPWINDOW | WS_EX_WINDOWEDGE | WS_EX_DLGMODALFRAME)) | WS_EX_TOOLWINDOW

        # Hide briefly while changing EXSTYLE so Windows Shell immediately removes the duplicate taskbar button
        user32.ShowWindow(hwnd, SW_HIDE)
        _set_window_long(user32, hwnd, GWL_STYLE, new_style)
        _set_window_long(user32, hwnd, GWL_EXSTYLE, new_exstyle)

        owner_hwnd = int(self.window().winId())
        _set_window_long(user32, hwnd, GWLP_HWNDPARENT, owner_hwnd)

        self._embedded_hwnd = hwnd
        self._embedded_pid = group.pid
        self._overlay_hidden = False
        self.sync_geometry(force=True)
        return True

    def set_overlay_visible(self, visible: bool) -> None:
        self._overlay_hidden = not visible
        if sys.platform != "win32" or not self._embedded_hwnd or not is_window_alive(self._embedded_hwnd):
            return
        user32 = _get_user32()
        if visible:
            self.sync_geometry(force=True)
        else:
            user32.ShowWindow(self._embedded_hwnd, SW_HIDE)

    def sync_geometry(self, *, force: bool = False) -> None:
        """Pin the borderless GPU window to the exact Win32 physical screen rect of this widget."""
        if sys.platform != "win32" or not self._embedded_hwnd or not is_window_alive(self._embedded_hwnd):
            return
        if self._overlay_hidden or not self.isVisible() or self.window().isMinimized():
            return

        user32 = _get_user32()
        host_rect = _RECT()
        if not user32.GetWindowRect(int(self.winId()), ctypes.byref(host_rect)):
            return
        pad = 6
        c_left = host_rect.left + pad
        c_top = host_rect.top + pad
        c_w = max(1, (host_rect.right - host_rect.left) - pad * 2)
        c_h = max(1, (host_rect.bottom - host_rect.top) - pad * 2)
        if c_w < 50 or c_h < 50:
            return

        x, y, w, h = compute_fitted_rect(c_left, c_top, c_w, c_h, self._aspect_w, self._aspect_h)

        if not force:
            cur = _RECT()
            if user32.GetWindowRect(self._embedded_hwnd, ctypes.byref(cur)) and user32.IsWindowVisible(self._embedded_hwnd):
                cur_w = cur.right - cur.left
                cur_h = cur.bottom - cur.top
                if abs(cur.left - x) <= 2 and abs(cur.top - y) <= 2 and abs(cur_w - w) <= 4 and abs(cur_h - h) <= 4:
                    return

        flags = SWP_NOZORDER | SWP_NOACTIVATE | SWP_SHOWWINDOW
        if force:
            flags |= SWP_FRAMECHANGED
        user32.SetWindowPos(self._embedded_hwnd, 0, x, y, w, h, flags)

    def hide_new_siblings(self) -> int:
        """Hide any delayed floating toolbars spawned by the same QEMU emulator PID."""
        if sys.platform != "win32" or not self._embedded_pid or not self._embedded_hwnd:
            return 0
        user32 = _get_user32()
        hidden = 0
        enum_proc_t = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _cb(hwnd: int, _lparam: int) -> bool:
            nonlocal hidden
            if int(hwnd) == self._embedded_hwnd or not user32.IsWindowVisible(hwnd):
                return True
            pid_val = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
            if int(pid_val.value) == self._embedded_pid:
                user32.ShowWindow(hwnd, SW_HIDE)
                if int(hwnd) not in self._hidden_siblings:
                    self._hidden_siblings.append(int(hwnd))
                hidden += 1
            return True

        user32.EnumWindows(enum_proc_t(_cb), 0)
        return hidden

    def detach(self, *, restore_window: bool = False) -> None:
        """Release the owned GPU window (optionally restoring its native frame & toolbar)."""
        if sys.platform != "win32":
            self._embedded_hwnd = None
            return
        user32 = _get_user32()
        if self._embedded_hwnd and is_window_alive(self._embedded_hwnd):
            if restore_window:
                user32.ShowWindow(self._embedded_hwnd, SW_HIDE)
                _set_window_long(user32, self._embedded_hwnd, GWLP_HWNDPARENT, 0)
                if self._orig_style:
                    _set_window_long(user32, self._embedded_hwnd, GWL_STYLE, self._orig_style)
                if self._orig_exstyle:
                    _set_window_long(user32, self._embedded_hwnd, GWL_EXSTYLE, self._orig_exstyle)
                user32.SetWindowPos(
                    self._embedded_hwnd,
                    0,
                    80,
                    80,
                    400,
                    840,
                    SWP_NOZORDER | SWP_FRAMECHANGED | SWP_SHOWWINDOW,
                )
        if restore_window:
            for sib in self._hidden_siblings:
                if is_window_alive(sib):
                    user32.ShowWindow(sib, SW_SHOW)
        self._embedded_hwnd = None
        self._embedded_pid = None
        self._hidden_siblings = []
        self._overlay_hidden = False

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.sync_geometry()

    def moveEvent(self, event: QtGui.QMoveEvent) -> None:  # noqa: N802
        super().moveEvent(event)
        self.sync_geometry()

    def showEvent(self, event: QtGui.QShowEvent) -> None:  # noqa: N802
        super().showEvent(event)
        self.sync_geometry(force=True)
