"""Main PyQt5 desktop GUI window for AndroidSim."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import threading
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

import uvicorn
from PyQt5 import QtCore, QtGui, QtWidgets

from ..adb_socket import PersistentAdbShell
from ..api.server import create_app
from ..automation.controller import DeviceController
from ..config import AndroidSimConfig, load_config
from .native_embed import NativeEmulatorHostWidget, find_emulator_window_group, is_window_alive
from .phone_canvas import PhoneScreenWidget
from .screen_capture import ScreenCaptureThread

DARK_STYLESHEET = """
QMainWindow, QWidget {
    background-color: #0f172a;
    color: #e2e8f0;
    font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
    font-size: 13px;
}
QGroupBox {
    border: 1px solid #334155;
    border-radius: 8px;
    margin-top: 10px;
    padding: 10px;
    font-weight: 600;
    color: #93c5fd;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 4px;
}
QPushButton {
    background-color: #2563eb;
    color: #ffffff;
    border: none;
    border-radius: 6px;
    padding: 7px 12px;
    font-weight: 500;
}
QPushButton:hover { background-color: #1d4ed8; }
QPushButton:pressed { background-color: #1e40af; }
QPushButton:disabled { background-color: #334155; color: #94a3b8; }
QPushButton[variant="secondary"] { background-color: #334155; color: #e2e8f0; }
QPushButton[variant="secondary"]:hover { background-color: #475569; }
QPushButton[variant="danger"] { background-color: #dc2626; }
QPushButton[variant="danger"]:hover { background-color: #b91c1c; }
QPushButton[variant="success"] { background-color: #059669; }
QPushButton[variant="success"]:hover { background-color: #047857; }
QLineEdit, QComboBox, QSpinBox, QListWidget, QPlainTextEdit {
    background-color: #020617;
    color: #e2e8f0;
    border: 1px solid #334155;
    border-radius: 6px;
    padding: 5px 8px;
}
QTabWidget::pane {
    border: 1px solid #334155;
    border-radius: 8px;
    background-color: #1e293b;
}
QTabBar::tab {
    background-color: #0f172a;
    color: #94a3b8;
    border: 1px solid #334155;
    border-bottom: none;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    padding: 7px 14px;
    margin-right: 2px;
}
QTabBar::tab:selected {
    background-color: #1e293b;
    color: #38bdf8;
    font-weight: 600;
}
QLabel[badge="online"] {
    background-color: #064e3b;
    color: #34d399;
    border-radius: 10px;
    padding: 3px 10px;
    font-weight: 600;
}
QLabel[badge="offline"] {
    background-color: #334155;
    color: #cbd5e1;
    border-radius: 10px;
    padding: 3px 10px;
    font-weight: 600;
}
"""


class _EmbeddedApiServer:
    """Runs the Starlette/Uvicorn Agent HTTP+WS server cleanly inside a background thread."""

    def __init__(self, controller: DeviceController) -> None:
        self.ctrl = controller
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> str:
        if self.is_running:
            return f"http://{self.ctrl.config.api.host}:{self.ctrl.config.api.port}"
        app = create_app(self.ctrl)
        uv_cfg = uvicorn.Config(
            app,
            host=self.ctrl.config.api.host,
            port=self.ctrl.config.api.port,
            log_level="warning",
        )
        self._server = uvicorn.Server(uv_cfg)

        def _run() -> None:
            asyncio.run(self._server.serve())  # type: ignore[union-attr]

        self._thread = threading.Thread(target=_run, name="AndroidSim-EmbeddedAPI", daemon=True)
        self._thread.start()
        return f"http://{self.ctrl.config.api.host}:{self.ctrl.config.api.port}"

    def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None
        self._server = None


class _UiSignals(QtCore.QObject):
    log_message = QtCore.pyqtSignal(str)
    task_done = QtCore.pyqtSignal(str, object)
    task_failed = QtCore.pyqtSignal(str, str)


class AndroidSimMainWindow(QtWidgets.QMainWindow):
    """Desktop graphical window for live Android preview, PC mouse/keyboard control, and device management."""

    def __init__(
        self,
        controller: DeviceController | None = None,
        *,
        auto_start: bool = False,
        start_capture: bool = True,
    ) -> None:
        super().__init__()
        self.ctrl = controller or DeviceController(load_config())
        self.api_server = _EmbeddedApiServer(self.ctrl)
        self._fast_shell = PersistentAdbShell(self.ctrl.config.resolve_adb(), serial=self.ctrl.config.device_serial)
        self._executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="AndroidSim-UI")
        self._input_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="AndroidSim-Input")
        self._signals = _UiSignals()
        self._signals.log_message.connect(self._append_log)
        self._signals.task_done.connect(self._on_task_done)
        self._signals.task_failed.connect(self._on_task_failed)

        self._capture: ScreenCaptureThread | None = None
        self._user_popped_out = False
        self._embed_attached_at = 0.0

        self.setWindowTitle(f"AndroidSim 桌面模拟器 — {self.ctrl.config.avd_name}")
        self.resize(1120, 840)
        self.setStyleSheet(DARK_STYLESHEET)

        self._build_ui()
        self._connect_canvas_signals()
        self._refresh_status_async()
        self._refresh_shared_lists_async()
        self._refresh_system_and_devices_async()

        # Auto-merge native 60FPS GPU window as soon as it appears (during boot or if already running)
        self._embed_timer = QtCore.QTimer(self)
        self._embed_timer.setInterval(350)
        self._embed_timer.timeout.connect(self._poll_auto_embed)
        if start_capture:
            self._capture = ScreenCaptureThread(self.ctrl, target_fps=30.0, parent=self)
            self._capture.frame_ready.connect(self._on_frame_ready)
            self._capture.status_changed.connect(self._on_capture_status)
            self._capture.start()
            self._embed_timer.start()

        if auto_start:
            QtCore.QTimer.singleShot(300, self._on_start_emulator)

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        central = QtWidgets.QWidget(self)
        self.setCentralWidget(central)
        root_layout = QtWidgets.QHBoxLayout(central)
        root_layout.setContentsMargins(12, 12, 12, 12)
        root_layout.setSpacing(12)

        # === LEFT PANEL: Live Phone Preview + Navigation + Quick Input ===
        left_panel = QtWidgets.QWidget()
        left_layout = QtWidgets.QVBoxLayout(left_panel)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(8)

        # Top telemetry bar
        top_bar = QtWidgets.QHBoxLayout()
        self.badge_status = QtWidgets.QLabel("未连接")
        self.badge_status.setProperty("badge", "offline")
        self.lbl_res_fps = QtWidgets.QLabel("1080×2400 | 0.0 FPS")
        self.lbl_res_fps.setStyleSheet("color: #94a3b8;")

        self.chk_human_input = QtWidgets.QCheckBox("拟人化输入")
        self.chk_human_input.setToolTip("勾选后将使用微抖动与贝塞尔曲线轨迹；取消勾选可获得最低延迟的直连键鼠体验")
        self.chk_som = QtWidgets.QCheckBox("SoM 标注")
        self.chk_som.setToolTip("在预览画面叠加 Agent Set-of-Mark 可交互控件编号")
        self.chk_som.toggled.connect(self._on_som_toggled)

        self.spin_fps = QtWidgets.QSpinBox()
        self.spin_fps.setRange(5, 60)
        self.spin_fps.setValue(30)
        self.spin_fps.setSuffix(" FPS")
        self.spin_fps.valueChanged.connect(self._on_fps_changed)

        top_bar.addWidget(self.badge_status)
        top_bar.addWidget(self.lbl_res_fps)
        top_bar.addStretch(1)
        top_bar.addWidget(self.chk_human_input)
        top_bar.addWidget(self.chk_som)
        top_bar.addWidget(self.spin_fps)
        left_layout.addLayout(top_bar)

        # Center row: Stacked phone screen canvas (merged native 60FPS GPU OR ADB fast stream) + side rail
        screen_row = QtWidgets.QHBoxLayout()
        screen_row.setSpacing(8)
        self.screen_stack = QtWidgets.QStackedWidget(self)
        self.canvas = PhoneScreenWidget(self)
        self.native_host = NativeEmulatorHostWidget(
            self.ctrl.config.hardware.screen_width,
            self.ctrl.config.hardware.screen_height,
            self,
        )
        self.screen_stack.addWidget(self.canvas)
        self.screen_stack.addWidget(self.native_host)
        screen_row.addWidget(self.screen_stack, 1)

        hw_rail = QtWidgets.QVBoxLayout()
        hw_rail.setSpacing(6)
        hw_buttons = [
            ("电源", "POWER"),
            ("音量+", "VOLUME_UP"),
            ("音量-", "VOLUME_DOWN"),
            ("通知栏", "__NOTIF__"),
            ("截屏", "__SCREENSHOT__"),
        ]
        for label, key in hw_buttons:
            btn = QtWidgets.QPushButton(label)
            btn.setProperty("variant", "secondary")
            btn.setFixedWidth(68)
            if key == "__SCREENSHOT__":
                btn.clicked.connect(self._on_save_screenshot)
            elif key == "__NOTIF__":
                btn.clicked.connect(self._on_pull_notifications)
            else:
                btn.clicked.connect(lambda _chk=False, k=key: self._dispatch_key(k))
            hw_rail.addWidget(btn)
        hw_rail.addStretch(1)
        screen_row.addLayout(hw_rail)
        left_layout.addLayout(screen_row, 1)

        # Bottom Android navigation bar
        nav_row = QtWidgets.QHBoxLayout()
        for label, key in [("◁ 返回 (右键)", "BACK"), ("○ 主页 (中键)", "HOME"), ("▢ 多任务", "RECENT")]:
            btn = QtWidgets.QPushButton(label)
            btn.setProperty("variant", "secondary")
            btn.clicked.connect(lambda _chk=False, k=key: self._dispatch_key(k))
            nav_row.addWidget(btn)
        left_layout.addLayout(nav_row)

        # Quick text input bar (ideal for Chinese / long strings)
        input_row = QtWidgets.QHBoxLayout()
        self.txt_quick_input = QtWidgets.QLineEdit()
        self.txt_quick_input.setPlaceholderText("在此输入中文/英文按回车发送，或直接点击手机画面用键盘打字 / Ctrl+V 粘贴...")
        self.txt_quick_input.returnPressed.connect(self._on_send_quick_text)
        btn_send_txt = QtWidgets.QPushButton("发送到手机")
        btn_send_txt.clicked.connect(self._on_send_quick_text)
        input_row.addWidget(self.txt_quick_input, 1)
        input_row.addWidget(btn_send_txt)
        left_layout.addLayout(input_row)

        hint_lbl = QtWidgets.QLabel(
            "键鼠提示：左键点击/长按/拖拽滑动 · 滚轮上下滚动 · 右键返回 · 中键主页 · 支持直接拖放 APK 安装或拖放文件到共享目录"
        )
        hint_lbl.setStyleSheet("color: #64748b; font-size: 11px;")
        hint_lbl.setWordWrap(True)
        left_layout.addWidget(hint_lbl)

        # === RIGHT PANEL: Tabbed Device / Apps / Shared / SIM + Log ===
        right_panel = QtWidgets.QWidget()
        right_panel.setMinimumWidth(430)
        right_panel.setMaximumWidth(540)
        right_layout = QtWidgets.QVBoxLayout(right_panel)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(8)

        self.tabs = QtWidgets.QTabWidget()
        self.tabs.addTab(self._build_device_tab(), "设备与网关")
        self.tabs.addTab(self._build_system_device_tab(), "系统与切换")
        self.tabs.addTab(self._build_apps_tab(), "应用管理")
        self.tabs.addTab(self._build_shared_tab(), "共享文件夹")
        self.tabs.addTab(self._build_sim_tab(), "虚拟/实体 SIM")
        right_layout.addWidget(self.tabs, 1)

        log_group = QtWidgets.QGroupBox("运行日志")
        log_layout = QtWidgets.QVBoxLayout(log_group)
        self.txt_log = QtWidgets.QPlainTextEdit()
        self.txt_log.setReadOnly(True)
        self.txt_log.setMaximumBlockCount(300)
        self.txt_log.setFixedHeight(150)
        log_layout.addWidget(self.txt_log)
        right_layout.addWidget(log_group)

        root_layout.addWidget(left_panel, 3)
        root_layout.addWidget(right_panel, 2)

    def _build_device_tab(self) -> QtWidgets.QWidget:
        tab = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(tab)

        # Emulator power & GPU render mode group
        grp_emu = QtWidgets.QGroupBox("模拟器生命周期与 GPU 渲染（沙箱隔离）")
        v_emu = QtWidgets.QVBoxLayout(grp_emu)

        mode_row = QtWidgets.QHBoxLayout()
        mode_row.addWidget(QtWidgets.QLabel("显示模式:"))
        self.cmb_render_mode = QtWidgets.QComboBox()
        self.cmb_render_mode.addItem("⚡ 原生 GPU 60FPS 合并单窗口（RTX 4060 直出，推荐）", "native_gpu")
        self.cmb_render_mode.addItem("🚀 单窗口内嵌高速流（隐藏原生窗 + ADB Socket）", "embedded_stream")
        mode_row.addWidget(self.cmb_render_mode, 1)
        v_emu.addLayout(mode_row)

        btn_row = QtWidgets.QHBoxLayout()
        self.btn_start_emu = QtWidgets.QPushButton("启动模拟器")
        self.btn_start_emu.setProperty("variant", "success")
        self.btn_start_emu.clicked.connect(self._on_start_emulator)

        self.btn_restart_emu = QtWidgets.QPushButton("重启应用GPU")
        self.btn_restart_emu.setProperty("variant", "secondary")
        self.btn_restart_emu.setToolTip("停止旧实例并以当前 RTX 4060 / 720p 高帧率配置重新启动")
        self.btn_restart_emu.clicked.connect(self._on_restart_emulator)

        self.btn_stop_emu = QtWidgets.QPushButton("停止")
        self.btn_stop_emu.setProperty("variant", "danger")
        self.btn_stop_emu.clicked.connect(self._on_stop_emulator)

        btn_refresh = QtWidgets.QPushButton("刷新")
        btn_refresh.setProperty("variant", "secondary")
        btn_refresh.clicked.connect(self._refresh_status_async)

        btn_row.addWidget(self.btn_start_emu)
        btn_row.addWidget(self.btn_restart_emu)
        btn_row.addWidget(self.btn_stop_emu)
        btn_row.addWidget(btn_refresh)
        v_emu.addLayout(btn_row)

        win_row = QtWidgets.QHBoxLayout()
        self.btn_toggle_embed = QtWidgets.QPushButton("立即合并 60FPS 窗口")
        self.btn_toggle_embed.setProperty("variant", "secondary")
        self.btn_toggle_embed.clicked.connect(self._on_toggle_embed_native)
        self.chk_stop_on_close = QtWidgets.QCheckBox("关闭程序时自动停止模拟器")
        self.chk_stop_on_close.setChecked(True)
        win_row.addWidget(self.btn_toggle_embed)
        win_row.addWidget(self.chk_stop_on_close)
        v_emu.addLayout(win_row)
        layout.addWidget(grp_emu)

        # Wireless networking mode & instant repair group
        grp_net = QtWidgets.QGroupBox("无线联网方式与 App 无网络修复")
        v_net = QtWidgets.QVBoxLayout(grp_net)

        net_mode_row = QtWidgets.QHBoxLayout()
        net_mode_row.addWidget(QtWidgets.QLabel("联网模式:"))
        self.cmb_net_mode = QtWidgets.QComboBox()
        self.cmb_net_mode.addItem("🌐 直连物理无线网关（推荐，修复App无网络）", "direct_nat")
        self.cmb_net_mode.addItem("📡 TAP 桥接独立外部无线网（独立局域网IP）", "wifi_tap_bridge")
        self.cmb_net_mode.addItem("📶 USB 无线网卡硬件直通（独立连Wi-Fi）", "usb_wifi")
        self.cmb_net_mode.addItem("🔀 走本机系统代理（HTTP Proxy）", "proxy_nat")
        idx = self.cmb_net_mode.findData(self.ctrl.config.network.mode)
        if idx >= 0:
            self.cmb_net_mode.setCurrentIndex(idx)
        net_mode_row.addWidget(self.cmb_net_mode, 1)
        v_net.addLayout(net_mode_row)

        net_param_row = QtWidgets.QHBoxLayout()
        self.edt_net_param = QtWidgets.QLineEdit(self.ctrl.config.network.wifi_tap_interface)
        self.edt_net_param.setPlaceholderText("TAP网卡名(如 AndroidSimTAP) 或 USB VID:PID(如 0bda:b812)")
        btn_repair_net = QtWidgets.QPushButton("一键修复App无网络")
        btn_repair_net.setProperty("variant", "success")
        btn_repair_net.setToolTip("立即修复 Android Captive Portal 验证与 DNS，无需重启模拟器")
        btn_repair_net.clicked.connect(self._on_repair_network)
        btn_apply_net = QtWidgets.QPushButton("应用模式并重启")
        btn_apply_net.setProperty("variant", "secondary")
        btn_apply_net.clicked.connect(self._on_apply_network_and_restart)
        net_param_row.addWidget(self.edt_net_param, 1)
        net_param_row.addWidget(btn_repair_net)
        net_param_row.addWidget(btn_apply_net)
        v_net.addLayout(net_param_row)
        layout.addWidget(grp_net)

        # Agent API group
        grp_api = QtWidgets.QGroupBox("Agent 自动化控制接口 (HTTP / WebSocket / MCP)")
        v_api = QtWidgets.QVBoxLayout(grp_api)
        api_row = QtWidgets.QHBoxLayout()
        self.btn_toggle_api = QtWidgets.QPushButton("启动 Agent HTTP/WS 服务")
        self.btn_toggle_api.clicked.connect(self._on_toggle_api_server)
        btn_open_web = QtWidgets.QPushButton("打开 Web 调试页")
        btn_open_web.setProperty("variant", "secondary")
        btn_open_web.clicked.connect(
            lambda: webbrowser.open(f"http://{self.ctrl.config.api.host}:{self.ctrl.config.api.port}/")
        )
        api_row.addWidget(self.btn_toggle_api)
        api_row.addWidget(btn_open_web)
        v_api.addLayout(api_row)

        self.lbl_api_info = QtWidgets.QLabel(
            f"接口地址: http://{self.ctrl.config.api.host}:{self.ctrl.config.api.port}  |  MCP: python -m androidsim.cli mcp"
        )
        self.lbl_api_info.setStyleSheet("color: #94a3b8; font-size: 12px;")
        self.lbl_api_info.setWordWrap(True)
        v_api.addWidget(self.lbl_api_info)
        layout.addWidget(grp_api)

        # Status readout
        grp_info = QtWidgets.QGroupBox("沙箱与宿主机网关状态")
        v_info = QtWidgets.QVBoxLayout(grp_info)
        self.txt_status = QtWidgets.QPlainTextEdit()
        self.txt_status.setReadOnly(True)
        v_info.addWidget(self.txt_status)
        layout.addWidget(grp_info, 1)
        return tab

    def _build_system_device_tab(self) -> QtWidgets.QWidget:
        tab = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(tab)
        layout.setSpacing(6)

        # 1. System Image Modification (OS Version & Google Play Production vs AOSP)
        grp_sys = QtWidgets.QGroupBox("修改系统（Android 版本 / Google Play 官方正式版镜像）")
        v_sys = QtWidgets.QVBoxLayout(grp_sys)
        self.cmb_sys_image = QtWidgets.QComboBox()
        self.cmb_sys_image.currentIndexChanged.connect(self._on_sys_image_combo_changed)
        v_sys.addWidget(self.cmb_sys_image)

        self.lbl_sys_desc = QtWidgets.QLabel("加载系统镜像列表中...")
        self.lbl_sys_desc.setStyleSheet("color: #94a3b8; font-size: 11px;")
        self.lbl_sys_desc.setWordWrap(True)
        v_sys.addWidget(self.lbl_sys_desc)

        sys_btn_row = QtWidgets.QHBoxLayout()
        self.btn_dl_image = QtWidgets.QPushButton("下载安装所选系统")
        self.btn_dl_image.setProperty("variant", "secondary")
        self.btn_dl_image.clicked.connect(self._on_install_system_image)
        self.btn_sw_image = QtWidgets.QPushButton("切换当前设备到此系统")
        self.btn_sw_image.setProperty("variant", "success")
        self.btn_sw_image.clicked.connect(self._on_switch_system_image)
        sys_btn_row.addWidget(self.btn_dl_image)
        sys_btn_row.addWidget(self.btn_sw_image)
        v_sys.addLayout(sys_btn_row)
        layout.addWidget(grp_sys)

        # 2. Virtual Device Instances & Hardware Model Presets
        grp_avd = QtWidgets.QGroupBox("切换虚拟设备与真机规格预设（多实例管理）")
        v_avd = QtWidgets.QVBoxLayout(grp_avd)

        avd_row = QtWidgets.QHBoxLayout()
        self.cmb_avds = QtWidgets.QComboBox()
        btn_sel_avd = QtWidgets.QPushButton("切换设备")
        btn_sel_avd.clicked.connect(self._on_select_avd)
        btn_new_avd = QtWidgets.QPushButton("新建...")
        btn_new_avd.setProperty("variant", "success")
        btn_new_avd.clicked.connect(self._on_create_avd_dialog)
        btn_del_avd = QtWidgets.QPushButton("删除")
        btn_del_avd.setProperty("variant", "danger")
        btn_del_avd.clicked.connect(self._on_delete_avd)
        avd_row.addWidget(self.cmb_avds, 1)
        avd_row.addWidget(btn_sel_avd)
        avd_row.addWidget(btn_new_avd)
        avd_row.addWidget(btn_del_avd)
        v_avd.addLayout(avd_row)

        preset_row = QtWidgets.QHBoxLayout()
        self.cmb_hw_preset = QtWidgets.QComboBox()
        for p in self.ctrl.devices.list_device_presets():
            self.cmb_hw_preset.addItem(p["display_name"], p["preset_id"])
        btn_apply_preset = QtWidgets.QPushButton("应用机型规格")
        btn_apply_preset.setProperty("variant", "secondary")
        btn_apply_preset.clicked.connect(self._on_apply_hw_preset)
        preset_row.addWidget(self.cmb_hw_preset, 1)
        preset_row.addWidget(btn_apply_preset)
        v_avd.addLayout(preset_row)
        layout.addWidget(grp_avd)

        # 3. Switch Active Target (Emulator <-> Real USB/Wireless Phone)
        grp_adb = QtWidgets.QGroupBox("在线设备接管（支持一键切换控制 USB / 无线实体真机）")
        v_adb = QtWidgets.QVBoxLayout(grp_adb)
        adb_row = QtWidgets.QHBoxLayout()
        self.cmb_adb_targets = QtWidgets.QComboBox()
        btn_scan_adb = QtWidgets.QPushButton("扫描在线设备")
        btn_scan_adb.setProperty("variant", "secondary")
        btn_scan_adb.clicked.connect(self._refresh_system_and_devices_async)
        btn_use_adb = QtWidgets.QPushButton("接管所选设备")
        btn_use_adb.clicked.connect(self._on_switch_adb_target)
        adb_row.addWidget(self.cmb_adb_targets, 1)
        adb_row.addWidget(btn_scan_adb)
        adb_row.addWidget(btn_use_adb)
        v_adb.addLayout(adb_row)
        layout.addWidget(grp_adb)

        # 4. Real-Phone GPS Location & Full Smoothness Optimization
        grp_env = QtWidgets.QGroupBox("真机环境定位与深度流畅度加速")
        v_env = QtWidgets.QVBoxLayout(grp_env)
        loc_row = QtWidgets.QHBoxLayout()
        loc_row.addWidget(QtWidgets.QLabel("GPS定位:"))
        self.cmb_gps_city = QtWidgets.QComboBox()
        for loc in self.ctrl.devices.list_location_presets():
            self.cmb_gps_city.addItem(loc["display_name"], loc["city_id"])
        c_idx = self.cmb_gps_city.findData(self.ctrl.config.environment.location_city)
        if c_idx >= 0:
            self.cmb_gps_city.setCurrentIndex(c_idx)
        btn_gps = QtWidgets.QPushButton("更新定位")
        btn_gps.setProperty("variant", "secondary")
        btn_gps.clicked.connect(self._on_apply_gps_city)
        loc_row.addWidget(self.cmb_gps_city, 1)
        loc_row.addWidget(btn_gps)
        v_env.addLayout(loc_row)

        btn_boost = QtWidgets.QPushButton("⚡ 一键深度流畅度加速（关闭Win11降频 + 内存/渲染调优 + 全量App预编译）")
        btn_boost.setProperty("variant", "success")
        btn_boost.clicked.connect(self._on_optimize_smoothness)
        v_env.addWidget(btn_boost)
        layout.addWidget(grp_env)
        layout.addStretch(1)
        return tab

    def _build_apps_tab(self) -> QtWidgets.QWidget:
        tab = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(tab)

        top = QtWidgets.QHBoxLayout()
        btn_inst = QtWidgets.QPushButton("安装 APK / XAPK...")
        btn_inst.setProperty("variant", "success")
        btn_inst.clicked.connect(self._on_install_apk_dialog)
        btn_aot = QtWidgets.QPushButton("⚡ AOT极速编译")
        btn_aot.setToolTip("将已安装应用预编译为 x86_64 原生机器码，大幅消除滑动与启动 JIT 卡顿")
        btn_aot.clicked.connect(self._on_optimize_smoothness)
        btn_ref = QtWidgets.QPushButton("刷新列表")
        btn_ref.setProperty("variant", "secondary")
        btn_ref.clicked.connect(self._refresh_apps_async)
        top.addWidget(btn_inst)
        top.addWidget(btn_aot)
        top.addWidget(btn_ref)
        layout.addLayout(top)

        self.list_apps = QtWidgets.QListWidget()
        self.list_apps.itemDoubleClicked.connect(lambda _item: self._on_launch_selected_app())
        layout.addWidget(self.list_apps, 1)

        act_row = QtWidgets.QHBoxLayout()
        btn_launch = QtWidgets.QPushButton("启动应用")
        btn_launch.clicked.connect(self._on_launch_selected_app)
        btn_stop = QtWidgets.QPushButton("强制停止")
        btn_stop.setProperty("variant", "secondary")
        btn_stop.clicked.connect(self._on_stop_selected_app)
        btn_uninst = QtWidgets.QPushButton("卸载")
        btn_uninst.setProperty("variant", "danger")
        btn_uninst.clicked.connect(self._on_uninstall_selected_app)
        act_row.addWidget(btn_launch)
        act_row.addWidget(btn_stop)
        act_row.addWidget(btn_uninst)
        layout.addLayout(act_row)
        return tab

    def _build_shared_tab(self) -> QtWidgets.QWidget:
        tab = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(tab)

        bar = QtWidgets.QHBoxLayout()
        btn_open = QtWidgets.QPushButton("打开宿主机共享目录")
        btn_open.setProperty("variant", "secondary")
        btn_open.clicked.connect(self._on_open_shared_dir)
        btn_sync = QtWidgets.QPushButton("立即双向同步")
        btn_sync.setProperty("variant", "success")
        btn_sync.clicked.connect(self._on_sync_shared)
        btn_push = QtWidgets.QPushButton("添加并推送文件...")
        btn_push.clicked.connect(self._on_push_file_dialog)
        bar.addWidget(btn_open)
        bar.addWidget(btn_sync)
        bar.addWidget(btn_push)
        layout.addLayout(bar)

        self.chk_auto_sync = QtWidgets.QCheckBox("后台自动双向同步 (shared/ <-> /sdcard/AndroidSimShared)")
        self.chk_auto_sync.toggled.connect(self._on_toggle_auto_sync)
        layout.addWidget(self.chk_auto_sync)

        layout.addWidget(QtWidgets.QLabel("宿主机 shared/ 文件："))
        self.list_host_files = QtWidgets.QListWidget()
        layout.addWidget(self.list_host_files, 1)

        layout.addWidget(QtWidgets.QLabel("手机 /sdcard/AndroidSimShared 文件（双击拉取到电脑）："))
        self.list_android_files = QtWidgets.QListWidget()
        self.list_android_files.itemDoubleClicked.connect(self._on_pull_android_item)
        layout.addWidget(self.list_android_files, 1)
        return tab

    def _build_sim_tab(self) -> QtWidgets.QWidget:
        tab = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(tab)

        # Virtual SIM profile group
        grp_vsim = QtWidgets.QGroupBox("软件虚拟 SIM 配置")
        form = QtWidgets.QFormLayout(grp_vsim)
        self.cmb_sim_profile = QtWidgets.QComboBox()
        for prof in self.ctrl.sim.list_profiles():
            self.cmb_sim_profile.addItem(f"{prof.display_name} ({prof.mcc_mnc})", prof.name)
        self.cmb_sim_profile.currentIndexChanged.connect(self._on_sim_profile_selected)

        self.edt_sim_number = QtWidgets.QLineEdit(self.ctrl.sim.active_profile.phone_number)
        self.edt_sim_mccmnc = QtWidgets.QLineEdit(self.ctrl.sim.active_profile.mcc_mnc)
        self.cmb_sim_net_type = QtWidgets.QComboBox()
        for label, val in [("5G (NR)", "5g"), ("4G (LTE)", "lte"), ("3G (HSDPA)", "hsdpa"), ("3G (UMTS)", "umts")]:
            self.cmb_sim_net_type.addItem(label, val)
        nt_idx = self.cmb_sim_net_type.findData(self.ctrl.sim.active_profile.network_type)
        if nt_idx >= 0:
            self.cmb_sim_net_type.setCurrentIndex(nt_idx)
        self.spin_sim_signal = QtWidgets.QSpinBox()
        self.spin_sim_signal.setRange(0, 31)
        self.spin_sim_signal.setValue(self.ctrl.sim.active_profile.signal_asu)

        form.addRow("运营商预设:", self.cmb_sim_profile)
        form.addRow("手机号码:", self.edt_sim_number)
        form.addRow("MCC+MNC:", self.edt_sim_mccmnc)
        form.addRow("蜂窝制式:", self.cmb_sim_net_type)
        form.addRow("信号强度 (0-31):", self.spin_sim_signal)

        btn_apply_sim = QtWidgets.QPushButton("应用虚拟 SIM 配置")
        btn_apply_sim.clicked.connect(self._on_apply_virtual_sim)
        form.addRow(btn_apply_sim)
        layout.addWidget(grp_vsim)

        # SMS & Call simulation
        grp_tel = QtWidgets.QGroupBox("模拟短信与来电")
        v_tel = QtWidgets.QVBoxLayout(grp_tel)
        sms_row = QtWidgets.QHBoxLayout()
        self.edt_sms_sender = QtWidgets.QLineEdit("10086")
        self.edt_sms_sender.setFixedWidth(100)
        self.edt_sms_body = QtWidgets.QLineEdit()
        self.edt_sms_body.setPlaceholderText("输入模拟短信内容，例如：验证码 839201")
        btn_sms = QtWidgets.QPushButton("发送短信")
        btn_sms.clicked.connect(self._on_send_virtual_sms)
        sms_row.addWidget(self.edt_sms_sender)
        sms_row.addWidget(self.edt_sms_body, 1)
        sms_row.addWidget(btn_sms)
        v_tel.addLayout(sms_row)

        call_row = QtWidgets.QHBoxLayout()
        self.edt_call_num = QtWidgets.QLineEdit("13800138000")
        btn_call_in = QtWidgets.QPushButton("呼入来电")
        btn_call_in.setProperty("variant", "success")
        btn_call_in.clicked.connect(lambda: self._on_sim_call("call"))
        btn_call_acc = QtWidgets.QPushButton("接听")
        btn_call_acc.setProperty("variant", "secondary")
        btn_call_acc.clicked.connect(lambda: self._on_sim_call("accept"))
        btn_call_end = QtWidgets.QPushButton("挂断")
        btn_call_end.setProperty("variant", "danger")
        btn_call_end.clicked.connect(lambda: self._on_sim_call("cancel"))
        call_row.addWidget(self.edt_call_num, 1)
        call_row.addWidget(btn_call_in)
        call_row.addWidget(btn_call_acc)
        call_row.addWidget(btn_call_end)
        v_tel.addLayout(call_row)
        layout.addWidget(grp_tel)

        # Physical SIM hardware bridge
        grp_phys = QtWidgets.QGroupBox("实体 SIM 识别（Windows PC/SC 读卡器 / USB 4G 模块）")
        v_phys = QtWidgets.QVBoxLayout(grp_phys)
        p_row = QtWidgets.QHBoxLayout()
        btn_scan = QtWidgets.QPushButton("扫描物理读卡器/模块")
        btn_scan.setProperty("variant", "secondary")
        btn_scan.clicked.connect(self._on_scan_physical_sim)
        btn_sync_phys = QtWidgets.QPushButton("读取实体 SIM 并同步到手机")
        btn_sync_phys.clicked.connect(self._on_sync_physical_sim)
        p_row.addWidget(btn_scan)
        p_row.addWidget(btn_sync_phys)
        v_phys.addLayout(p_row)
        self.lbl_phys_status = QtWidgets.QLabel("点击扫描检测本机已接入的 CCID 读卡器或 USB 4G 网卡")
        self.lbl_phys_status.setStyleSheet("color: #94a3b8; font-size: 12px;")
        self.lbl_phys_status.setWordWrap(True)
        v_phys.addWidget(self.lbl_phys_status)
        layout.addWidget(grp_phys)
        layout.addStretch(1)
        return tab

    # ------------------------------------------------------------------
    # Canvas & Input Dispatch
    # ------------------------------------------------------------------
    def _connect_canvas_signals(self) -> None:
        self.canvas.tap_requested.connect(self._dispatch_tap)
        self.canvas.long_press_requested.connect(self._dispatch_long_press)
        self.canvas.swipe_requested.connect(self._dispatch_swipe)
        self.canvas.key_requested.connect(self._dispatch_key)
        self.canvas.text_requested.connect(self._dispatch_text)
        self.canvas.file_dropped.connect(self._on_file_dropped)

    def _run_input(self, desc: str, fn: Callable[[], Any]) -> None:
        def _worker() -> None:
            try:
                fn()
            except Exception as exc:
                self._signals.log_message.emit(f"[输入失败] {desc}: {exc}")

        self._input_executor.submit(_worker)

    def _run_bg(self, name: str, fn: Callable[[], Any]) -> None:
        def _worker() -> None:
            try:
                res = fn()
                self._signals.task_done.emit(name, res)
            except Exception as exc:
                self._signals.task_failed.emit(name, str(exc))

        self._executor.submit(_worker)

    def _fast_shell_or_adb(self, cmd: str) -> None:
        try:
            self._fast_shell.send(cmd)
        except Exception:
            self.ctrl.adb.shell(cmd, check=True)

    def _dispatch_tap(self, x: int, y: int) -> None:
        human = self.chk_human_input.isChecked()
        self._append_log(f"点击 ({x}, {y})" + (" [拟人化]" if human else ""))
        if human:
            self._run_input(f"tap({x},{y})", lambda: self.ctrl.human.tap(x, y, pre_delay_ms=0))
        else:
            self._run_input(f"tap({x},{y})", lambda: self._fast_shell_or_adb(f"input tap {x} {y}"))

    def _dispatch_long_press(self, x: int, y: int, duration_ms: int) -> None:
        self._append_log(f"长按 ({x}, {y}) {duration_ms}ms")
        self._run_input(
            f"long_press({x},{y})",
            lambda: self._fast_shell_or_adb(f"input touchscreen swipe {x} {y} {x} {y} {duration_ms}"),
        )

    def _dispatch_swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int) -> None:
        human = self.chk_human_input.isChecked()
        self._append_log(f"滑动 ({x1},{y1}) -> ({x2},{y2}) {duration_ms}ms")
        if human:
            self._run_input(
                "human_swipe",
                lambda: self.ctrl.human.swipe(x1, y1, x2, y2, duration_ms=duration_ms, human_curve=True),
            )
        else:
            self._run_input(
                "swipe",
                lambda: self._fast_shell_or_adb(f"input touchscreen swipe {x1} {y1} {x2} {y2} {duration_ms}"),
            )

    def _dispatch_key(self, key: str) -> None:
        self._append_log(f"按键: {key}")
        if self.chk_human_input.isChecked():
            self._run_input(f"key({key})", lambda: self.ctrl.human.press_key(key))
        else:
            aliases = {"HOME": "KEYCODE_HOME", "BACK": "KEYCODE_BACK", "RECENT": "KEYCODE_APP_SWITCH", "ENTER": "KEYCODE_ENTER", "DEL": "KEYCODE_DEL"}
            kc = aliases.get(key.upper(), key.upper() if key.upper().startswith("KEYCODE_") else f"KEYCODE_{key.upper()}")
            self._run_input(f"key({key})", lambda: self._fast_shell_or_adb(f"input keyevent {kc}"))

    def _dispatch_text(self, text: str) -> None:
        self._append_log(f"输入文本: {text}")
        self._run_input("type_text", lambda: self.ctrl.human.type_text(text, wpm_delay=self.chk_human_input.isChecked()))

    # ------------------------------------------------------------------
    # Slots & Actions
    # ------------------------------------------------------------------
    @QtCore.pyqtSlot(QtGui.QImage, int, int, float)
    def _on_frame_ready(self, image: QtGui.QImage, dw: int, dh: int, fps: float) -> None:
        self.canvas.update_frame(image, dw, dh, fps)
        self.lbl_res_fps.setText(f"{dw}×{dh} | {fps:.1f} FPS")
        if self.badge_status.property("badge") != "online":
            self._set_badge("已连接", True)

    @QtCore.pyqtSlot(str, bool)
    def _on_capture_status(self, message: str, online: bool) -> None:
        self._set_badge("已连接" if online else "未连接", online)
        if not online:
            self.canvas.set_placeholder(message)

    def _set_badge(self, text: str, online: bool) -> None:
        self.badge_status.setText(text)
        self.badge_status.setProperty("badge", "online" if online else "offline")
        self.badge_status.style().unpolish(self.badge_status)
        self.badge_status.style().polish(self.badge_status)

    def _on_som_toggled(self, checked: bool) -> None:
        if self._capture:
            self._capture.annotate_som = checked
        if checked:
            # Hide native GPU overlay temporarily so SoM annotated canvas underneath is visible
            self.native_host.set_overlay_visible(False)
            self.screen_stack.setCurrentWidget(self.canvas)
            if self._capture:
                self._capture.paused = False
            self._append_log("已开启 Set-of-Mark 控件标注预览")
        else:
            if self.native_host.is_embedded:
                self.screen_stack.setCurrentWidget(self.native_host)
                self.native_host.set_overlay_visible(True)
                if self._capture:
                    self._capture.paused = True
            self._append_log("已关闭 Set-of-Mark 标注预览")

    def _on_fps_changed(self, value: int) -> None:
        if self._capture:
            self._capture.target_fps = float(value)

    def _on_send_quick_text(self) -> None:
        txt = self.txt_quick_input.text().strip()
        if not txt:
            return
        self.txt_quick_input.clear()
        self._dispatch_text(txt)

    def _on_pull_notifications(self) -> None:
        w, h = self.canvas.device_size
        self._dispatch_swipe(w // 2, 20, w // 2, h // 2, 260)

    def _on_save_screenshot(self) -> None:
        default_name = f"screenshot_{int(time.time())}.png"
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "保存手机截屏", str(self.ctrl.config.shared_dir / default_name), "PNG Images (*.png)"
        )
        if not path:
            return

        def _save() -> str:
            data = self.ctrl.screenshot_bytes(annotate=self.chk_som.isChecked())
            Path(path).write_bytes(data)
            return path

        self._run_bg("save_screenshot", _save)

    def _poll_auto_embed(self) -> None:
        if str(self.cmb_render_mode.currentData()) != "native_gpu":
            return
        if self.native_host.is_embedded:
            # Suppress delayed QEMU side toolbars for 15s after attach, then idle cheaply
            if time.monotonic() - self._embed_attached_at < 15.0:
                self.native_host.hide_new_siblings()
            elif self._embed_timer.interval() < 1500:
                self._embed_timer.setInterval(1500)
            self.native_host.sync_geometry()
            return
        if self._embed_timer.interval() != 350:
            self._embed_timer.setInterval(350)
        if self._user_popped_out:
            return
        group = find_emulator_window_group(self.ctrl.config.avd_name, self.ctrl.config.console_port)
        if group is None:
            if self.screen_stack.currentWidget() is self.native_host:
                self.screen_stack.setCurrentWidget(self.canvas)
                self.btn_toggle_embed.setText("立即合并 60FPS 窗口")
            return
        self._attach_native_group(group)

    def _attach_native_group(self, group: Any) -> bool:
        # Switch stack page FIRST so native_host has a valid visible Win32 rect before attaching
        if not self.chk_som.isChecked():
            self.screen_stack.setCurrentWidget(self.native_host)
            QtWidgets.QApplication.processEvents()
        if not self.native_host.attach(group):
            return False
        self._user_popped_out = False
        self._embed_attached_at = time.monotonic()
        if self.chk_som.isChecked():
            self.native_host.set_overlay_visible(False)
        elif self._capture:
            self._capture.paused = True
        self.native_host.sync_geometry(force=True)
        QtCore.QTimer.singleShot(250, lambda: self.native_host.sync_geometry(force=True))
        self._set_badge("60FPS GPU 已合并", True)
        self.lbl_res_fps.setText("RTX GPU 直出 | 60 FPS")
        self.btn_toggle_embed.setText("弹出为独立窗口")
        self._append_log(
            f"已自动将原生 60FPS GPU 窗口合并入程序内 (HWND={group.main_hwnd}, 已隐藏浮动工具栏 {len(group.sibling_hwnds)} 个)"
        )
        return True

    def _on_toggle_embed_native(self) -> None:
        if self.native_host.is_embedded:
            self._user_popped_out = True
            self.native_host.detach(restore_window=True)
            self.screen_stack.setCurrentWidget(self.canvas)
            if self._capture:
                self._capture.paused = False
            self.btn_toggle_embed.setText("重新合并 60FPS 窗口")
            self._append_log("已将原生 GPU 窗口弹出为独立窗口")
            return

        self._user_popped_out = False
        group = find_emulator_window_group(self.ctrl.config.avd_name, self.ctrl.config.console_port)
        if not group:
            self._append_log("未检测到原生 GPU 模拟器窗口（请确认以“原生 GPU 60FPS 合并单窗口”模式启动）")
            return
        self._attach_native_group(group)

    def _apply_selected_network_mode(self) -> None:
        mode = str(self.cmb_net_mode.currentData() or "direct_nat")
        param = self.edt_net_param.text().strip()
        self.ctrl.config.network.mode = mode  # type: ignore[assignment]
        if mode == "wifi_tap_bridge" and param:
            self.ctrl.config.network.wifi_tap_interface = param
        elif mode == "usb_wifi" and param:
            self.ctrl.config.network.usb_wifi_vid_pid = param

    def _on_repair_network(self) -> None:
        self._append_log("正在修复 Android 连通性校验 (Captive Portal / DNS / Wi-Fi)...")
        self._run_bg("repair_network", lambda: self.ctrl.network.repair_guest_connectivity(self.ctrl.adb))

    def _on_apply_network_and_restart(self) -> None:
        self._apply_selected_network_mode()
        self._append_log(f"已切换联网模式为: {self.ctrl.config.network.mode}，正在重启模拟器生效...")
        self._on_restart_emulator()

    def _on_start_emulator(self) -> None:
        self._apply_selected_network_mode()
        mode = str(self.cmb_render_mode.currentData() or "native_gpu")
        headless = mode != "native_gpu"
        self._user_popped_out = False
        self.btn_start_emu.setEnabled(False)
        self.canvas.set_placeholder(
            "正在以 RTX 4060 硬件 GPU 启动模拟器（画面就绪后将自动合并入本窗口）..."
            if not headless
            else "正在以 GPU 隐藏窗 + 高速流模式启动模拟器..."
        )
        self._append_log(f"正在启动模拟器 (mode={mode}, gpu={self.ctrl.config.hardware.gpu_mode})...")
        self._run_bg(
            "start_emulator",
            lambda: self.ctrl.start_device(headless=headless, wait_for_boot=True, start_shared_sync=True),
        )

    def _on_restart_emulator(self) -> None:
        mode = str(self.cmb_render_mode.currentData() or "native_gpu")
        headless = mode != "native_gpu"
        self._user_popped_out = False
        self.native_host.detach(restore_window=False)
        self.screen_stack.setCurrentWidget(self.canvas)
        if self._capture:
            self._capture.paused = False
        self.btn_start_emu.setEnabled(False)
        self.canvas.set_placeholder("正在停止旧实例并以 RTX 4060 硬件 GPU 重新启动...")
        self._append_log("正在重启模拟器以应用最新 GPU 硬件加速与 720x1600 高帧率配置...")

        def _restart() -> dict[str, Any]:
            self.ctrl.stop_device()
            time.sleep(2.5)
            return self.ctrl.start_device(headless=headless, wait_for_boot=True, start_shared_sync=True)

        self._run_bg("start_emulator", _restart)

    def _on_stop_emulator(self) -> None:
        self.native_host.detach(restore_window=False)
        self.screen_stack.setCurrentWidget(self.canvas)
        self.btn_toggle_embed.setText("立即合并 60FPS 窗口")
        if self._capture:
            self._capture.paused = False
        self._fast_shell.close()
        self._append_log("正在停止模拟器...")
        self._run_bg("stop_emulator", self.ctrl.stop_device)

    def _on_toggle_api_server(self) -> None:
        if self.api_server.is_running:
            self.api_server.stop()
            self.btn_toggle_api.setText("启动 Agent HTTP/WS 服务")
            self._append_log("Agent HTTP/WS 控制服务已停止")
        else:
            url = self.api_server.start()
            self.btn_toggle_api.setText("停止 Agent HTTP/WS 服务")
            self._append_log(f"Agent HTTP/WS 控制服务已启动: {url}")

    def _refresh_status_async(self) -> None:
        self._run_bg("full_status", self.ctrl.full_status)

    def _refresh_apps_async(self) -> None:
        self._run_bg("list_apps", lambda: self.ctrl.apps.list_packages(third_party_only=True))

    def _on_install_apk_dialog(self) -> None:
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "选择安卓安装包", str(self.ctrl.config.shared_dir), "Android Packages (*.apk *.apks *.xapk *.zip)"
        )
        if not path:
            return
        self._append_log(f"正在安装应用: {Path(path).name} ...")
        self._run_bg("install_apk", lambda: self.ctrl.apps.install(path))

    def _on_file_dropped(self, file_path: str) -> None:
        p = Path(file_path)
        if p.suffix.lower() in {".apk", ".apks", ".xapk"}:
            self._append_log(f"检测到拖放安装包，开始安装: {p.name}")
            self._run_bg("install_apk", lambda: self.ctrl.apps.install(p))
            return

        def _copy_and_push() -> dict[str, Any]:
            self.ctrl.config.shared_dir.mkdir(parents=True, exist_ok=True)
            dest = self.ctrl.config.shared_dir / p.name
            if p.resolve() != dest.resolve():
                shutil.copy2(p, dest)
            return self.ctrl.shared.push_file(p.name)

        self._append_log(f"检测到拖放文件，正在推送至共享文件夹: {p.name}")
        self._run_bg("push_file", _copy_and_push)

    def _selected_package(self) -> str | None:
        item = self.list_apps.currentItem()
        return item.text().strip() if item else None

    def _on_launch_selected_app(self) -> None:
        pkg = self._selected_package()
        if pkg:
            self._append_log(f"正在启动应用: {pkg}")
            self._run_bg("launch_app", lambda: self.ctrl.apps.launch(pkg))

    def _on_stop_selected_app(self) -> None:
        pkg = self._selected_package()
        if pkg:
            self._run_bg("stop_app", lambda: self.ctrl.apps.stop(pkg))

    def _on_uninstall_selected_app(self) -> None:
        pkg = self._selected_package()
        if pkg:
            self._run_bg("uninstall_app", lambda: self.ctrl.apps.uninstall(pkg))

    def _on_open_shared_dir(self) -> None:
        self.ctrl.config.shared_dir.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(str(self.ctrl.config.shared_dir))  # type: ignore[attr-defined]

    def _on_toggle_auto_sync(self, checked: bool) -> None:
        if checked:
            self.ctrl.shared.start_background_sync()
            self._append_log("已开启共享文件夹后台自动双向同步")
        else:
            self.ctrl.shared.stop_background_sync()
            self._append_log("已关闭共享文件夹后台自动双向同步")

    def _on_sync_shared(self) -> None:
        self._append_log("正在执行共享文件夹双向同步...")
        self._run_bg("sync_shared", self.ctrl.shared.sync_once)

    def _on_push_file_dialog(self) -> None:
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "选择要推送到手机的文件")
        if path:
            self._on_file_dropped(path)

    def _on_pull_android_item(self, item: QtWidgets.QListWidgetItem) -> None:
        rel = item.text().split("  (", 1)[0].strip()
        if rel:
            self._append_log(f"正在拉取手机文件到宿主机 shared/: {rel}")
            self._run_bg("pull_file", lambda: self.ctrl.shared.pull_file(rel))

    def _refresh_shared_lists_async(self) -> None:
        def _fetch() -> dict[str, Any]:
            return {
                "host": self.ctrl.shared.list_host_files(),
                "android": self.ctrl.shared.list_android_files(),
            }

        self._run_bg("shared_lists", _fetch)

    def _on_sim_profile_selected(self) -> None:
        name = self.cmb_sim_profile.currentData()
        if not name:
            return
        prof = self.ctrl.sim.load_profile(str(name))
        self.edt_sim_number.setText(prof.phone_number)
        self.edt_sim_mccmnc.setText(prof.mcc_mnc)
        nt_idx = self.cmb_sim_net_type.findData(prof.network_type)
        if nt_idx >= 0:
            self.cmb_sim_net_type.setCurrentIndex(nt_idx)
        self.spin_sim_signal.setValue(prof.signal_asu)

    def _on_apply_virtual_sim(self) -> None:
        name = str(self.cmb_sim_profile.currentData() or "china_mobile")
        net_type = str(self.cmb_sim_net_type.currentData() or "5g")
        prof = self.ctrl.sim.load_profile(name).model_copy(
            update={
                "phone_number": self.edt_sim_number.text().strip(),
                "mcc_mnc": self.edt_sim_mccmnc.text().strip(),
                "network_type": net_type,
                "signal_asu": self.spin_sim_signal.value(),
            }
        )
        self._append_log(f"正在应用虚拟 SIM: {prof.display_name} ({prof.mcc_mnc}, {net_type.upper()})")
        self._run_bg("apply_sim", lambda: self.ctrl.sim.apply_profile(prof))

    def _on_send_virtual_sms(self) -> None:
        sender = self.edt_sms_sender.text().strip() or "10086"
        body = self.edt_sms_body.text().strip()
        if not body:
            return
        self._append_log(f"发送虚拟短信 [{sender}]: {body}")
        self._run_bg("send_sms", lambda: self.ctrl.sim.send_virtual_sms(sender, body))

    def _on_sim_call(self, action: str) -> None:
        num = self.edt_call_num.text().strip() or "13800138000"
        self._append_log(f"模拟通话操作 [{action}] -> {num}")
        self._run_bg("sim_call", lambda: self.ctrl.sim.simulate_call(action, num))

    def _on_scan_physical_sim(self) -> None:
        self._run_bg(
            "scan_physical_sim",
            lambda: {
                "pcsc": [r.model_dump() for r in self.ctrl.sim.list_physical_readers()],
                "modems": [m.model_dump() for m in self.ctrl.sim.list_usb_modems()],
            },
        )

    def _on_sync_physical_sim(self) -> None:
        self._append_log("正在读取物理 SIM 并同步到模拟器...")
        self._run_bg("sync_physical_sim", self.ctrl.sim.sync_from_physical_sim)

    # ------------------------------------------------------------------
    # System Image, Multi-Device & Smoothness Actions
    # ------------------------------------------------------------------
    def _refresh_system_and_devices_async(self) -> None:
        def _fetch() -> dict[str, Any]:
            return {
                "images": self.ctrl.devices.list_system_images(),
                "avds": self.ctrl.devices.list_avds(),
                "connected": self.ctrl.devices.list_connected_devices(),
                "active_avd": self.ctrl.config.avd_name,
                "active_serial": self.ctrl.config.device_serial,
                "active_image": self.ctrl.config.system_image,
            }

        self._run_bg("sys_and_devices", _fetch)

    def _on_sys_image_combo_changed(self) -> None:
        data = self.cmb_sys_image.currentData()
        if isinstance(data, dict):
            status_txt = "已安装，可直接切换或新建设备" if data.get("installed") else "尚未下载，请先点击【下载安装所选系统】"
            self.lbl_sys_desc.setText(f"[{status_txt}] {data.get('description', '')}")

    def _on_install_system_image(self) -> None:
        data = self.cmb_sys_image.currentData()
        if not isinstance(data, dict):
            return
        pkg_id = str(data["package_id"])
        self.btn_dl_image.setEnabled(False)
        self._append_log(f"开始通过 sdkmanager 下载系统镜像: {pkg_id}（约 1-1.6 GB，请留意日志进度）...")
        self._run_bg(
            "install_sys_image",
            lambda: self.ctrl.devices.install_system_image(
                pkg_id,
                on_output=lambda ln: self._signals.log_message.emit(f"[SDK] {ln}"),
            ),
        )

    def _on_switch_system_image(self) -> None:
        data = self.cmb_sys_image.currentData()
        if not isinstance(data, dict):
            return
        pkg_id = str(data["package_id"])
        if not data.get("installed"):
            QtWidgets.QMessageBox.information(self, "系统尚未安装", "该系统镜像尚未下载到本地，请先点击【下载安装所选系统】。")
            return
        ans = QtWidgets.QMessageBox.question(
            self,
            "确认切换系统镜像",
            f"即将把设备 [{self.ctrl.config.avd_name}] 的系统切换为：\n{data.get('display_name')}\n\n"
            "切换不同 Android 版本将自动清空旧系统分区缓存与用户数据以避免启动冲突，是否继续？",
        )
        if ans != QtWidgets.QMessageBox.Yes:
            return
        self.native_host.detach(restore_window=False)
        self.screen_stack.setCurrentWidget(self.canvas)
        self._append_log(f"正在切换系统镜像至: {pkg_id} ...")

        def _do_switch() -> dict[str, Any]:
            if self.ctrl.adb.is_online() and self.ctrl.config.device_serial.startswith("emulator-"):
                self.ctrl.stop_device()
                time.sleep(2.0)
            return self.ctrl.devices.switch_avd_system_image(pkg_id, wipe_userdata=True)

        self._run_bg("switch_sys_image", _do_switch)

    def _on_select_avd(self) -> None:
        avd_name = self.cmb_avds.currentData()
        if not avd_name:
            return
        self.native_host.detach(restore_window=False)
        self.screen_stack.setCurrentWidget(self.canvas)
        self._append_log(f"正在切换到虚拟设备: {avd_name} ...")

        def _do_sel() -> dict[str, Any]:
            if self.ctrl.adb.is_online() and self.ctrl.config.device_serial.startswith("emulator-"):
                self.ctrl.stop_device()
                time.sleep(2.0)
            res = self.ctrl.devices.select_active_avd(str(avd_name))
            self.ctrl.switch_target_serial("")
            return res

        self._run_bg("select_avd", _do_sel)

    def _on_create_avd_dialog(self) -> None:
        data = self.cmb_sys_image.currentData()
        if not isinstance(data, dict) or not data.get("installed"):
            QtWidgets.QMessageBox.information(self, "请先选择已安装系统", "请先在上方下拉框选择一个标记为 [已安装] 的系统镜像。")
            return
        name, ok = QtWidgets.QInputDialog.getText(
            self,
            "新建独立沙箱虚拟手机",
            "输入新虚拟设备名称（仅限英文字母/数字/下划线，如 Phone_Play15）：",
            QtWidgets.QLineEdit.Normal,
            "AndroidSim_Play",
        )
        if not ok or not name.strip():
            return
        preset_id = str(self.cmb_hw_preset.currentData() or "flagship_smooth")
        pkg_id = str(data["package_id"])
        self._append_log(f"正在创建新虚拟设备: {name.strip()} ({pkg_id}, preset={preset_id})...")
        self._run_bg(
            "create_avd",
            lambda: self.ctrl.devices.create_avd(name.strip(), pkg_id, preset_id=preset_id, force=True),
        )

    def _on_delete_avd(self) -> None:
        avd_name = self.cmb_avds.currentData()
        if not avd_name:
            return
        if str(avd_name) == self.ctrl.config.avd_name:
            QtWidgets.QMessageBox.warning(self, "提示", "不能直接删除当前激活的设备，请先切换到另一台设备。")
            return
        ans = QtWidgets.QMessageBox.question(self, "确认删除", f"确定永久删除虚拟设备 [{avd_name}] 及其沙箱磁盘吗？")
        if ans == QtWidgets.QMessageBox.Yes:
            self._run_bg("delete_avd", lambda: self.ctrl.devices.delete_avd(str(avd_name)))

    def _on_apply_hw_preset(self) -> None:
        preset_id = str(self.cmb_hw_preset.currentData() or "flagship_smooth")
        self._append_log(f"正在应用机型硬件预设: {preset_id}")
        res = self.ctrl.devices.apply_preset_to_config(preset_id)
        self.native_host.set_aspect(int(res["width"]), int(res["height"]))
        self._append_log(
            f"机型预设已保存 ({res['width']}×{res['height']} / {res['dpi']}dpi / {res['ram_mb']}MB RAM) — 点击【重启应用GPU】即可冷启动生效"
        )

    def _on_switch_adb_target(self) -> None:
        serial = str(self.cmb_adb_targets.currentData() or "").strip()
        if not serial:
            return
        res = self.ctrl.switch_target_serial(serial, persist=False)
        self._fast_shell.close()
        self._fast_shell.serial = res["active_serial"]
        if self._capture:
            self._capture.adb_sock.serial = res["active_serial"]
        if not res["is_emulator"]:
            # Physical USB/Wireless phone -> switch viewport to direct ADB socket fast stream!
            self.native_host.set_overlay_visible(False)
            self.screen_stack.setCurrentWidget(self.canvas)
            if self._capture:
                self._capture.paused = False
            self.setWindowTitle(f"AndroidSim 真机直控 — {res['active_serial']}")
            self._append_log(f"已接管实体真机/远程设备: {res['active_serial']}（使用直连 ADB Socket 高速画面流）")
        else:
            self.setWindowTitle(f"AndroidSim 桌面模拟器 — {self.ctrl.config.avd_name}")
            self._append_log(f"已切回模拟器目标: {res['active_serial']}")
        self._refresh_status_async()
        self._refresh_apps_async()

    def _on_apply_gps_city(self) -> None:
        city_id = str(self.cmb_gps_city.currentData() or "beijing")
        self._append_log(f"正在更新模拟 GPS 位置至: {city_id} ...")
        self._run_bg("set_gps", lambda: self.ctrl.set_gps_location(city_id=city_id))

    def _on_optimize_smoothness(self) -> None:
        self._append_log("正在执行深度流畅度加速（宿主机进程提权 + 关闭Win11降频 + 系统渲染调优 + 全量App AOT机器码编译）...")
        self._run_bg("optimize_smoothness", lambda: self.ctrl.optimize_smoothness(compile_apps=True))

    # ------------------------------------------------------------------
    # Background Task Callbacks & Cleanup
    # ------------------------------------------------------------------
    @QtCore.pyqtSlot(str, object)
    def _on_task_done(self, name: str, result: Any) -> None:
        if name == "start_emulator":
            self.btn_start_emu.setEnabled(True)
            self.chk_auto_sync.setChecked(True)
            self._append_log(f"模拟器启动完成: {result.get('status')} (serial={result.get('serial')})")
            if str(self.cmb_render_mode.currentData()) == "native_gpu":
                QtCore.QTimer.singleShot(200, self._poll_auto_embed)
            self._refresh_status_async()
            self._refresh_apps_async()
            self._refresh_shared_lists_async()
        elif name == "stop_emulator":
            self.canvas.clear_frame("模拟器已停止")
            self._set_badge("未连接", False)
            self._append_log("模拟器已停止")
            self._refresh_status_async()
        elif name == "full_status":
            self.txt_status.setPlainText(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        elif name == "list_apps":
            self.list_apps.clear()
            for pkg in result:
                self.list_apps.addItem(pkg)
            self._append_log(f"已刷新第三方应用列表 ({len(result)} 个)")
        elif name in {"install_apk", "uninstall_app"}:
            self._append_log(f"{name} 完成: {result}")
            self._refresh_apps_async()
        elif name in {"sync_shared", "push_file", "pull_file"}:
            self._append_log(f"{name} 完成: {result}")
            self._refresh_shared_lists_async()
        elif name == "shared_lists":
            self.list_host_files.clear()
            for f in result.get("host", []):
                self.list_host_files.addItem(f"{f['path']}  ({f['size']} B)")
            self.list_android_files.clear()
            for f in result.get("android", []):
                self.list_android_files.addItem(f"{f['path']}  ({f['size']} B)")
        elif name == "scan_physical_sim":
            pcsc_cnt = len(result.get("pcsc", []))
            modem_cnt = len(result.get("modems", []))
            self.lbl_phys_status.setText(f"检测到 PC/SC 读卡器 {pcsc_cnt} 个，USB 4G 模块 {modem_cnt} 个")
            self._append_log(f"物理 SIM 扫描结果: {json.dumps(result, ensure_ascii=False)}")
        elif name == "sync_physical_sim":
            self.lbl_phys_status.setText(
                "已同步实体 SIM！" if result.get("synced") else str(result.get("reason", "未检测到实体 SIM"))
            )
            self._append_log(f"实体 SIM 同步结果: {result}")
        elif name == "save_screenshot":
            self._append_log(f"截屏已保存到: {result}")
        elif name == "repair_network":
            diag = result.get("diagnosis", {}) if isinstance(result, dict) else {}
            self._append_log(
                f"网络修复完成: validated={diag.get('android_validated')}, "
                f"ping_223={diag.get('ping_223_5_5_5')}, ping_baidu={diag.get('ping_baidu_dns')}"
            )
            self._refresh_status_async()
        elif name == "sys_and_devices":
            self.cmb_sys_image.blockSignals(True)
            self.cmb_sys_image.clear()
            active_img = result.get("active_image", "")
            sel_img_idx = 0
            for idx, img in enumerate(result.get("images", [])):
                tag = "[已安装]" if img.get("installed") else "[可下载]"
                self.cmb_sys_image.addItem(f"{tag} {img['display_name']}", img)
                if img["package_id"] == active_img:
                    sel_img_idx = idx
            if self.cmb_sys_image.count() > 0:
                self.cmb_sys_image.setCurrentIndex(sel_img_idx)
            self.cmb_sys_image.blockSignals(False)
            self._on_sys_image_combo_changed()

            self.cmb_avds.clear()
            sel_avd_idx = 0
            for idx, avd in enumerate(result.get("avds", [])):
                mark = "★ " if avd.get("active") else ""
                play = "Play正式版" if avd.get("play_store") else (avd.get("tag_id") or "AOSP")
                label = f"{mark}{avd['name']} ({play} · {avd['width']}×{avd['height']})"
                self.cmb_avds.addItem(label, avd["name"])
                if avd.get("active"):
                    sel_avd_idx = idx
            if self.cmb_avds.count() > 0:
                self.cmb_avds.setCurrentIndex(sel_avd_idx)

            self.cmb_adb_targets.clear()
            connected = result.get("connected", [])
            if not connected:
                self.cmb_adb_targets.addItem(f"默认模拟器 ({result.get('active_serial')})", f"emulator-{self.ctrl.config.console_port}")
            else:
                for dev in connected:
                    kind = "模拟器" if dev["kind"] == "emulator" else "真机/远程"
                    desc = f"{dev['brand']} {dev['model']} Android {dev['android_version']}".strip()
                    self.cmb_adb_targets.addItem(
                        f"[{kind}] {dev['serial']} {f'({desc})' if desc else ''} - {dev['state']}",
                        dev["serial"],
                    )
        elif name == "install_sys_image":
            self.btn_dl_image.setEnabled(True)
            self._append_log(f"系统镜像下载安装完成: {result.get('package_id')}！")
            self._refresh_system_and_devices_async()
        elif name in {"switch_sys_image", "select_avd", "create_avd", "delete_avd"}:
            self.setWindowTitle(f"AndroidSim 桌面模拟器 — {self.ctrl.config.avd_name}")
            self.native_host.set_aspect(
                self.ctrl.config.hardware.screen_width,
                self.ctrl.config.hardware.screen_height,
            )
            self._append_log(f"{name} 完成: {result}（点击【启动模拟器】即可进入）")
            self._refresh_system_and_devices_async()
            self._refresh_status_async()
        elif name == "optimize_smoothness":
            aot = result.get("aot_compilation", {}) if isinstance(result, dict) else {}
            self._append_log(
                f"深度流畅度加速完成！已预编译第三方 App: {aot.get('compiled_count', 0)}/{aot.get('total', 0)} 个"
            )
        elif name == "set_gps":
            self._append_log(f"GPS 定位已更新: {result.get('location')}")
        else:
            self._append_log(f"{name} 完成: {result}")

    @QtCore.pyqtSlot(str, str)
    def _on_task_failed(self, name: str, err: str) -> None:
        if name == "start_emulator":
            self.btn_start_emu.setEnabled(True)
            self.canvas.set_placeholder(f"启动失败：{err}")
        elif name == "install_sys_image":
            self.btn_dl_image.setEnabled(True)
        self._append_log(f"[错误] {name}: {err}")

    @QtCore.pyqtSlot(str)
    def _append_log(self, msg: str) -> None:
        ts = time.strftime("%H:%M:%S")
        self.txt_log.appendPlainText(f"[{ts}] {msg}")

    def moveEvent(self, event: QtGui.QMoveEvent) -> None:  # noqa: N802
        super().moveEvent(event)
        if hasattr(self, "native_host") and self.native_host.is_embedded:
            self.native_host.sync_geometry()

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        if hasattr(self, "native_host") and self.native_host.is_embedded:
            self.native_host.sync_geometry()

    def changeEvent(self, event: QtCore.QEvent) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QtCore.QEvent.WindowStateChange and hasattr(self, "native_host") and self.native_host.is_embedded:
            if self.isMinimized():
                self.native_host.set_overlay_visible(False)
            elif not self.chk_som.isChecked():
                QtCore.QTimer.singleShot(120, lambda: self.native_host.set_overlay_visible(True))

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:  # noqa: N802
        self._embed_timer.stop()
        was_embedded = self.native_host.is_embedded
        if self.chk_stop_on_close.isChecked() and (was_embedded or self.ctrl.adb.is_online()):
            self.native_host.detach(restore_window=False)
            try:
                self.ctrl.stop_device()
            except Exception:
                pass
        else:
            self.native_host.detach(restore_window=True)
        if self._capture:
            self._capture.stop()
        self._fast_shell.close()
        self.ctrl.shared.stop_background_sync()
        self.api_server.stop()
        self._executor.shutdown(wait=False)
        self._input_executor.shutdown(wait=False)
        super().closeEvent(event)


def launch_gui(config_path: str | None = None, *, auto_start: bool = False) -> int:
    QtWidgets.QApplication.setAttribute(QtCore.Qt.AA_EnableHighDpiScaling, True)
    QtWidgets.QApplication.setAttribute(QtCore.Qt.AA_UseHighDpiPixmaps, True)
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
    ctrl = DeviceController(load_config(config_path))
    win = AndroidSimMainWindow(ctrl, auto_start=auto_start)
    win.show()
    return int(app.exec_())
