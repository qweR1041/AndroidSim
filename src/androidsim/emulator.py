"""Android Emulator (QEMU2/WHPX) lifecycle manager and authenticated console client."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Sequence

from .adb import AdbClient, posix_quote
from .config import AndroidSimConfig
from .network import NetworkManager
from .sandbox import SandboxEnforcer


class EmulatorConsole:
    """Pure-Python TCP client for the Android Emulator console (`127.0.0.1:5554`)."""

    def __init__(self, port: int = 5554, emulator_home: Path | None = None) -> None:
        self.port = port
        self.emulator_home = emulator_home

    def _find_auth_token(self) -> str | None:
        candidates: list[Path] = []
        if self.emulator_home:
            candidates.append(self.emulator_home / ".emulator_console_auth_token")
        user_home = Path.home()
        candidates.append(user_home / ".emulator_console_auth_token")
        for path in candidates:
            if path.is_file():
                token = path.read_text(encoding="utf-8", errors="ignore").strip()
                if token:
                    return token
        return None

    @staticmethod
    def _read_until_ok(sock: socket.socket, timeout: float = 3.0) -> str:
        sock.settimeout(timeout)
        chunks: list[bytes] = []
        while True:
            try:
                data = sock.recv(4096)
            except socket.timeout:
                break
            if not data:
                break
            chunks.append(data)
            text = b"".join(chunks).decode("utf-8", errors="replace")
            if text.endswith("OK\r\n") or text.endswith("OK\n") or "KO:" in text:
                break
        return b"".join(chunks).decode("utf-8", errors="replace").strip()

    def send_command(self, command: str, timeout: float = 4.0, port: int | None = None) -> str:
        return self.send_commands([command], timeout=timeout, port=port)[0]

    def send_commands(
        self,
        commands: Sequence[str],
        *,
        timeout: float = 4.0,
        port: int | None = None,
    ) -> list[str]:
        """Send one or more console commands over a single authenticated TCP session."""
        if not commands:
            return []
        target_port = port or self.port
        outputs: list[str] = []
        with socket.create_connection(("127.0.0.1", target_port), timeout=timeout) as sock:
            banner = self._read_until_ok(sock, timeout=1.5)
            if "Authentication required" in banner or "auth" in banner.lower():
                token = self._find_auth_token()
                if token:
                    sock.sendall(f"auth {token}\n".encode("utf-8"))
                    self._read_until_ok(sock, timeout=1.5)
            for cmd in commands:
                sock.sendall((cmd.strip() + "\n").encode("utf-8"))
                outputs.append(self._read_until_ok(sock, timeout=timeout))
            try:
                sock.sendall(b"quit\n")
            except OSError:
                pass
        return outputs


class EmulatorManager:
    """Starts, monitors, and stops the sandboxed AOSP QEMU2/WHPX Android Emulator."""

    def __init__(self, config: AndroidSimConfig) -> None:
        self.config = config
        self.adb = AdbClient(config.resolve_adb(), serial=config.device_serial)
        self.sandbox = SandboxEnforcer(config)
        self.network = NetworkManager(config)
        self.console = EmulatorConsole(config.console_port, config.emulator_home)
        self._process: subprocess.Popen[bytes] | None = None

    def avd_exists(self) -> bool:
        ini = self.config.avd_home / f"{self.config.avd_name}.ini"
        avd_dir = self.config.avd_home / f"{self.config.avd_name}.avd"
        return ini.is_file() or avd_dir.is_dir()

    def configure_avd_hardware(self) -> tuple[Path | None, bool]:
        """Apply resolution, RAM, CPU, ART heap, cache, and GPU settings to AVD config.ini.

        Returns `(config_path, changed)` so callers know whether to bypass stale snapshots.
        """
        avd_cfg = self.config.avd_home / f"{self.config.avd_name}.avd" / "config.ini"
        if not avd_cfg.is_file():
            return None, False
        old_text = avd_cfg.read_text(encoding="utf-8", errors="replace")
        lines = old_text.splitlines()
        kv: dict[str, str] = {}
        order: list[str] = []
        for line in lines:
            if "=" in line:
                k, v = line.split("=", 1)
                k = k.strip()
                if k not in kv:
                    order.append(k)
                kv[k] = v.strip()

        hw = self.config.hardware
        env_cfg = self.config.environment
        has_play = "yes" if "playstore" in self.config.system_image else kv.get("PlayStore.enabled", "no")
        cam_back = "virtualscene" if env_cfg.virtual_camera else "none"
        cam_front = "emulated" if env_cfg.virtual_camera else "none"
        gl_trans = hw.gl_transport if hw.gl_transport in {"asg", "pipe", "virtio-gpu-asg"} else "asg"

        updates = {
            "PlayStore.enabled": has_play,
            "hw.ramSize": str(hw.ram_mb),
            "hw.cpu.ncore": str(hw.cores),
            "vm.heapSize": f"{hw.vm_heap_mb}M",
            "disk.cachePartition.size": f"{hw.cache_partition_mb}MB",
            "hw.lcd.width": str(hw.screen_width),
            "hw.lcd.height": str(hw.screen_height),
            "hw.lcd.density": str(hw.screen_dpi),
            "hw.lcd.vsync": "60",
            "hw.gpu.enabled": "yes",
            "hw.gpu.mode": hw.gpu_mode,
            "hw.gltransport": gl_trans,
            "hw.gltransport.asg.dataRingSize": "131072",
            "hw.gltransport.asg.writeBufferSize": "2097152",
            "hw.gltransport.asg.writeStepSize": "8192",
            "hw.gltransport.drawFlushInterval": "10000",
            "hw.audioOutput": "no" if self.config.sandbox.disable_host_audio else "yes",
            "hw.audioInput": "no",
            "hw.camera.back": cam_back,
            "hw.camera.front": cam_front,
            "hw.gps": "yes" if env_cfg.gps_enabled else "no",
            "hw.battery": "yes",
            "hw.accelerometer": "yes",
            "hw.gyroscope": "yes",
            "hw.sensors.light": "yes",
            "hw.sensors.proximity": "yes",
            "hw.sensors.magnetic_field": "yes",
            "hw.sensors.pressure": "yes",
            "hw.sensors.orientation": "yes",
            "hw.screen": "multi-touch",
            "hw.keyboard": "yes",
            "hw.gsmModem": "yes",
            "hw.sdCard": "yes",
            "showDeviceFrame": "no",
            "disk.dataPartition.size": f"{hw.data_partition_mb}M",
            "sdcard.size": "4096M",
        }
        for k, v in updates.items():
            if k not in kv:
                order.append(k)
            kv[k] = v

        new_text = "\n".join(f"{k}={kv[k]}" for k in order) + "\n"
        changed = new_text != old_text
        if changed:
            avd_cfg.write_text(new_text, encoding="utf-8")
        return avd_cfg, changed

    def build_launch_command(
        self,
        *,
        headless: bool = False,
        phone_number: str | None = None,
        extra_args: list[str] | None = None,
    ) -> list[str]:
        emu_exe = self.config.resolve_emulator()
        hw = self.config.hardware
        # Android Emulator -accel only accepts: auto, on, off
        accel = hw.accel_mode.lower()
        if accel not in {"auto", "on", "off"}:
            accel = "auto"

        cmd = [
            str(emu_exe),
            "-avd",
            self.config.avd_name,
            "-gpu",
            hw.gpu_mode,
            "-accel",
            accel,
            "-memory",
            str(hw.ram_mb),
            "-cores",
            str(hw.cores),
            "-no-boot-anim",
            "-no-metrics",
            # Keep GLDirectMem & HardwareDecoder off to avoid c2.goldfish HEVC video black-screen/freeze
            # while disabling per-GL-call checksum for higher GPU throughput.
            "-feature",
            "-GLDirectMem,-GLPipeChecksum,-HardwareDecoder,NoDeviceFrame",
        ]
        if headless:
            # Prefer -qt-hide-window with host GPU so hardware OpenGL/Vulkan stays enabled
            # instead of downgrading to CPU SwiftShader/Lavapipe under -no-window
            if hw.gpu_mode.lower() == "host":
                cmd.append("-qt-hide-window")
            else:
                cmd.append("-no-window")
        if phone_number:
            # Emulator strictly requires all decimal digits (no '+', '-', or spaces)
            digits = "".join(ch for ch in phone_number if ch.isdigit())
            if digits:
                cmd.extend(["-phone-number", digits])

        if self.config.locale.timezone:
            cmd.extend(["-timezone", self.config.locale.timezone])

        cmd.extend(self.sandbox.build_emulator_flags())
        cmd.extend(self.network.build_emulator_flags())
        if extra_args:
            cmd.extend(extra_args)
        return cmd

    def _read_recent_log(self, log_path: Path, max_lines: int = 20) -> str:
        if not log_path.is_file():
            return ""
        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(lines[-max_lines:]).strip()

    def start(
        self,
        *,
        headless: bool = False,
        phone_number: str | None = None,
        wait_for_boot: bool = True,
        boot_timeout_sec: float = 180.0,
        extra_args: list[str] | None = None,
    ) -> dict[str, Any]:
        if self.adb.is_online():
            return {"status": "already_running", "serial": self.config.device_serial, "booted": True}

        emu_exe = self.config.resolve_emulator()
        if not emu_exe.exists():
            raise FileNotFoundError(
                f"Android emulator binary not found at '{emu_exe}'. Run scripts/setup_sdk.ps1 first."
            )
        if not self.avd_exists():
            raise FileNotFoundError(
                f"AVD '{self.config.avd_name}' not found under '{self.config.avd_home}'. "
                "Run 'androidsim setup-avd' or scripts/setup_sdk.ps1 first."
            )

        self.sandbox.prepare_isolated_directories()
        _, hw_changed = self.configure_avd_hardware()
        env = self.sandbox.build_isolated_env()
        launch_extra = list(extra_args or [])
        if hw_changed and "-no-snapshot-load" not in launch_extra and "-no-snapshot" not in launch_extra:
            # Hardware specs (RAM/CPU/heap/cache) changed -> cold boot once so stale snapshot doesn't override them
            launch_extra.append("-no-snapshot-load")
        cmd = self.build_launch_command(
            headless=headless,
            phone_number=phone_number,
            extra_args=launch_extra,
        )

        log_path = self.config.runtime_home / "emulator.log"
        with log_path.open("wb") as log_file:
            self._process = subprocess.Popen(
                cmd,
                env=env,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            )

        # Quick check for immediate startup failure (bad flags, missing hypervisor, etc.)
        time.sleep(1.0)
        rc = self._process.poll()
        if rc is not None:
            err_tail = self._read_recent_log(log_path)
            raise RuntimeError(f"模拟器进程启动后立即退出 (code={rc}):\n{err_tail or '(无日志输出)'}")

        if self.config.hardware.boost_host_priority:
            self.boost_host_emulator_priority()

        booted = True
        if wait_for_boot:
            booted = self.wait_until_booted(timeout_sec=boot_timeout_sec)
            if not booted:
                rc = self._process.poll()
                err_tail = self._read_recent_log(log_path)
                if rc is not None:
                    raise RuntimeError(f"模拟器在启动过程中异常退出 (code={rc}):\n{err_tail}")
                raise TimeoutError(f"等待模拟器启动超时 ({boot_timeout_sec:.0f}s)。最近日志:\n{err_tail}")
            self.sandbox.apply_runtime_isolation(self.adb)

        return {
            "status": "running" if booted else "starting",
            "pid": self._process.pid,
            "serial": self.config.device_serial,
            "headless": headless,
            "booted": booted,
            "log_path": str(log_path),
            "command": cmd,
        }

    def apply_locale_settings(self) -> dict[str, Any]:
        """Configure Android system locale (zh-CN), timezone (Asia/Shanghai), and 24-hour clock."""
        if not self.adb.is_online():
            return {"applied": False, "reason": "Emulator not online"}

        loc = self.config.locale
        tag = loc.locale_tag
        rooted = self.adb.try_root()
        cmds = [
            f"setprop persist.sys.timezone {posix_quote(loc.timezone)}",
            f"setprop persist.sys.locale {posix_quote(tag)}",
            f"setprop persist.sys.language {posix_quote(loc.language)}",
            f"setprop persist.sys.country {posix_quote(loc.country)}",
            f"settings put system system_locales {posix_quote(tag)}",
            f"settings put system time_12_24 {posix_quote('24' if loc.use_24_hour else '12')}",
            "settings put global auto_time 1",
            "settings put global auto_time_zone 0",
            f"service call alarm 3 s16 {posix_quote(loc.timezone)}",
        ]
        batch_res = self.adb.shell_batch(cmds, timeout=12.0)
        return {
            "applied": True,
            "adb_rooted": rooted,
            "locale": tag,
            "timezone": loc.timezone,
            "use_24_hour": loc.use_24_hour,
            "commands_ok": len(cmds) if batch_res.ok else 0,
        }

    def apply_performance_tuning(self) -> dict[str, Any]:
        """Tune Android runtime animation scales, fixed performance mode, and SurfaceFlinger pacing."""
        if not self.adb.is_online():
            return {"tuned": False, "reason": "Emulator not online"}

        self.adb.try_root()
        cores = max(2, self.config.hardware.cores)
        cmds = [
            "settings put global window_animation_scale 0.35",
            "settings put global transition_animation_scale 0.35",
            "settings put global animator_duration_scale 0.35",
            "settings put global verifier_verify_adb_installs 0",
            "settings put global package_verifier_enable 0",
            "settings put global cached_apps_freezer enabled",
            "settings put global wifi_scan_always_enabled 0",
            "settings put global ble_scan_always_enabled 0",
            "cmd power set-fixed-performance-mode-enabled true",
            "cmd thermalservice override-status 0",
            "setprop persist.traced.enable 0",
            "setprop persist.device_config.runtime_native.usap_pool_enabled true",
            "setprop debug.sf.latch_unsignaled 1",
            "setprop debug.sf.disable_backpressure 1",
            f"setprop dalvik.vm.dex2oat-threads {cores}",
        ]
        batch_res = self.adb.shell_batch(cmds, timeout=12.0)
        if self.config.hardware.boost_host_priority and self.adb.is_emulator:
            self.boost_host_emulator_priority()
        return {"tuned": True, "commands_ok": len(cmds) if batch_res.ok else 0}

    def apply_realistic_environment(self) -> dict[str, Any]:
        """Initialize realistic GPS coordinates, battery level/state, and soft-keyboard behavior."""
        if not self.adb.is_online():
            return {"applied": False, "reason": "Emulator not online"}

        env_cfg = self.config.environment
        applied: list[str] = []

        # Emulator console commands only apply when targeting an emulator instance
        if self.adb.is_emulator:
            port = self.adb.console_port or self.config.console_port
            console_cmds: list[str] = []
            if env_cfg.gps_enabled:
                console_cmds.append(
                    f"geo fix {env_cfg.longitude:.6f} {env_cfg.latitude:.6f} {env_cfg.altitude:.1f}"
                )
            ac_state = "on" if env_cfg.battery_charging else "off"
            bat_status = "charging" if env_cfg.battery_charging else "not-charging"
            console_cmds.extend(
                [
                    f"power capacity {env_cfg.battery_level}",
                    f"power ac {ac_state}",
                    f"power status {bat_status}",
                    "power health good",
                ]
            )
            try:
                self.console.send_commands(console_cmds, port=port)
                applied.extend(console_cmds)
            except OSError:
                for c_cmd in console_cmds:
                    self.adb.emu(c_cmd)

        ime_val = "1" if env_cfg.show_soft_keyboard else "0"
        if self.adb.shell(f"settings put secure show_ime_with_hard_keyboard {ime_val}").ok:
            applied.append("soft_keyboard")

        return {
            "applied": True,
            "location": {
                "city": env_cfg.location_city,
                "longitude": env_cfg.longitude,
                "latitude": env_cfg.latitude,
            },
            "battery_level": env_cfg.battery_level,
            "steps": applied,
        }

    def boost_host_emulator_priority(self) -> dict[str, Any]:
        """Raise Windows 11 priority & disable EcoQoS power throttling on emulator/QEMU processes."""
        if sys.platform != "win32":
            return {"boosted": 0}
        try:
            # Request 1ms high-resolution Windows scheduler timer for smooth 60fps frame pacing
            ctypes.WinDLL("winmm").timeBeginPeriod(1)
        except OSError:
            pass

        PROCESS_SET_INFORMATION = 0x0200
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        ABOVE_NORMAL_PRIORITY_CLASS = 0x00008000
        ProcessPowerThrottling = 4
        PROCESS_POWER_THROTTLING_CURRENT_VERSION = 1
        PROCESS_POWER_THROTTLING_EXECUTION_SPEED = 0x1

        class _POWER_THROTTLING_STATE(ctypes.Structure):
            _fields_ = [
                ("Version", wintypes.ULONG),
                ("ControlMask", wintypes.ULONG),
                ("StateMask", wintypes.ULONG),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        pids: set[int] = set()
        if self._process and self._process.poll() is None:
            pids.add(self._process.pid)

        # Also locate child qemu-system-x86_64.exe PIDs
        try:
            out = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    "Get-Process qemu-system-x86_64,emulator -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Id",
                ],
                capture_output=True,
                text=True,
                timeout=4.0,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            for tok in out.stdout.split():
                if tok.isdigit():
                    pids.add(int(tok))
        except Exception:
            pass

        boosted = 0
        state = _POWER_THROTTLING_STATE(
            PROCESS_POWER_THROTTLING_CURRENT_VERSION,
            PROCESS_POWER_THROTTLING_EXECUTION_SPEED,
            0,  # StateMask=0 explicitly disables Windows 11 EcoQoS throttling -> keeps QEMU on fast P-cores!
        )
        for pid in pids:
            h = kernel32.OpenProcess(PROCESS_SET_INFORMATION | PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not h:
                continue
            try:
                if kernel32.SetPriorityClass(h, ABOVE_NORMAL_PRIORITY_CLASS):
                    boosted += 1
                if hasattr(kernel32, "SetProcessInformation"):
                    kernel32.SetProcessInformation(
                        h,
                        ProcessPowerThrottling,
                        ctypes.byref(state),
                        ctypes.sizeof(state),
                    )
            finally:
                kernel32.CloseHandle(h)
        return {"boosted": boosted, "pids": sorted(pids)}

    def wait_until_booted(self, timeout_sec: float = 180.0) -> bool:
        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            if self._process is not None and self._process.poll() is not None:
                return False
            if self.adb.is_boot_completed():
                return True
            time.sleep(2.0)
        return False

    def stop(self) -> dict[str, Any]:
        if not self.adb.is_emulator:
            return {"stopped": False, "serial": self.adb.serial, "reason": "当前接管的是实体真机，不会对其执行模拟器关机指令"}
        stopped = False
        port = self.adb.console_port or self.config.console_port
        if self.adb.is_online():
            try:
                self.console.send_command("kill", port=port)
                stopped = True
            except OSError:
                res = self.adb.emu("kill")
                stopped = res.ok
        if self._process and self._process.poll() is None:
            self._process.terminate()
            try:
                self._process.wait(timeout=10.0)
            except subprocess.TimeoutExpired:
                self._process.kill()
            stopped = True
        return {"stopped": stopped, "serial": self.config.device_serial}

    def status(self) -> dict[str, Any]:
        online = self.adb.is_online()
        booted = self.adb.is_boot_completed() if online else False
        return {
            "serial": self.config.device_serial,
            "avd_name": self.config.avd_name,
            "avd_exists": self.avd_exists(),
            "emulator_binary_exists": self.config.resolve_emulator().exists(),
            "adb_path": str(self.config.resolve_adb()),
            "online": online,
            "boot_completed": booted,
            "pid": self._process.pid if self._process and self._process.poll() is None else None,
        }
