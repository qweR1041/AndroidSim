"""Unified DeviceController aggregating emulator, sandbox, network, shared folder, SIM, apps, and automation."""

from __future__ import annotations

import base64
import io
import time
from typing import Any

from PIL import Image

from ..apps import AppManager
from ..config import AndroidSimConfig, load_config, save_config
from ..device_manager import LOCATION_PRESETS, DeviceAndSystemManager
from ..emulator import EmulatorManager
from ..network import NetworkManager
from ..sandbox import SandboxEnforcer
from ..shared_folder import SharedFolderBridge
from ..sim.virtual_sim import HybridSimManager
from .humanizer import Humanizer
from .ui_tree import UiElement, annotate_screenshot_som, parse_ui_xml


class DeviceController:
    """Single facade used by the HTTP API, MCP server, and CLI."""

    def __init__(self, config: AndroidSimConfig | None = None) -> None:
        self.config = config or load_config()
        self.emulator = EmulatorManager(self.config)
        self.adb = self.emulator.adb
        self.sandbox = self.emulator.sandbox
        self.network = self.emulator.network
        self.shared = SharedFolderBridge(self.config, self.adb, self.sandbox)
        self.sim = HybridSimManager(self.config, self.adb, self.emulator.console)
        self.apps = AppManager(self.adb)
        self.human = Humanizer(self.adb)
        self.devices = DeviceAndSystemManager(self.config, self.adb, self.sandbox)

    def start_device(
        self,
        *,
        headless: bool = False,
        phone_number: str | None = None,
        wait_for_boot: bool = True,
        start_shared_sync: bool = True,
    ) -> dict[str, Any]:
        num = phone_number or self.sim.active_profile.phone_number
        res = self.emulator.start(headless=headless, phone_number=num, wait_for_boot=wait_for_boot)
        if res.get("booted") or res.get("status") == "already_running":
            self.shared.ensure_ready()
            if start_shared_sync:
                self.shared.start_background_sync()
            if self.config.sim.mode in {"physical", "hybrid"} and self.config.sim.auto_sync_physical_pcsc:
                sync_res = self.sim.sync_from_physical_sim()
                if not sync_res.get("synced"):
                    self.sim.apply_profile(self.sim.active_profile)
            else:
                self.sim.apply_profile(self.sim.active_profile)
            if self.config.network.auto_repair_captive_portal:
                res["network_repair"] = self.network.repair_guest_connectivity(self.adb)
            if self.config.locale.auto_apply_on_boot:
                res["locale"] = self.emulator.apply_locale_settings()
            if self.config.hardware.performance_tuning:
                res["performance_tuning"] = self.emulator.apply_performance_tuning()
            res["environment"] = self.emulator.apply_realistic_environment()
        return res

    def switch_target_serial(self, serial: str, *, persist: bool = False) -> dict[str, Any]:
        """Dynamically retarget ADB/automation to another emulator or physical USB/Wi-Fi Android device."""
        clean = serial.strip()
        self.config.target_serial = clean
        effective = self.config.device_serial
        self.adb.serial = effective
        self.adb.clear_root_cache()
        if self.adb.console_port is not None:
            self.emulator.console.port = self.adb.console_port
        if persist:
            save_config(self.config)
        return {
            "active_serial": effective,
            "online": self.adb.is_online(),
            "is_emulator": effective.startswith("emulator-"),
        }

    def set_gps_location(
        self,
        *,
        city_id: str | None = None,
        longitude: float | None = None,
        latitude: float | None = None,
        altitude: float | None = None,
        persist: bool = True,
    ) -> dict[str, Any]:
        if city_id and city_id in LOCATION_PRESETS:
            loc = LOCATION_PRESETS[city_id]
            self.config.environment.location_city = loc.city_id
            self.config.environment.longitude = loc.longitude
            self.config.environment.latitude = loc.latitude
            self.config.environment.altitude = loc.altitude
        if longitude is not None and latitude is not None:
            self.config.environment.longitude = float(longitude)
            self.config.environment.latitude = float(latitude)
            if altitude is not None:
                self.config.environment.altitude = float(altitude)
            if not city_id:
                self.config.environment.location_city = "custom"
        if persist:
            save_config(self.config)
        return self.emulator.apply_realistic_environment()

    def optimize_smoothness(self, *, compile_apps: bool = True) -> dict[str, Any]:
        """Run full runtime smoothness tuning: host priority boost, Android animations/USAP/SF, and AOT DEX compile."""
        perf = self.emulator.apply_performance_tuning()
        aot = self.apps.compile_all_third_party(mode="speed") if (compile_apps and self.adb.is_online()) else {}
        return {"performance_tuning": perf, "aot_compilation": aot}

    def stop_device(self) -> dict[str, Any]:
        self.shared.stop_background_sync()
        return self.emulator.stop()

    def full_status(self) -> dict[str, Any]:
        emu = self.emulator.status()
        return {
            "active_serial": self.config.device_serial,
            "system_image": self.config.system_image,
            "emulator": emu,
            "environment": self.config.environment.model_dump(),
            "sandbox": self.sandbox.status().__dict__,
            "sim": self.sim.status(),
            "network": self.network.get_guest_network_status(self.adb)
            if emu.get("online")
            else {"host": self.network.detect_host_network().__dict__},
            "shared": {
                "host_dir": str(self.config.shared_dir),
                "android_dir": self.config.android_shared_dir,
                "host_file_count": len(self.shared.list_host_files()),
            },
        }

    def screenshot_bytes(self, *, annotate: bool = False, elements: list[UiElement] | None = None) -> bytes:
        png = self.adb.exec_out_bytes(["screencap", "-p"], timeout=15.0)
        if annotate:
            els = elements if elements is not None else self.get_ui_elements(interactive_only=True)
            png = annotate_screenshot_som(png, els)
        return png

    def screenshot_base64(self, *, annotate: bool = False) -> str:
        return base64.b64encode(self.screenshot_bytes(annotate=annotate)).decode("ascii")

    def capture_perception(self, *, annotate: bool = True) -> dict[str, Any]:
        """Single-pass atomic Agent perception: dumps UI tree ONCE and annotates screenshot with identical mark_ids."""
        elements = self.get_ui_elements(interactive_only=True) if annotate else []
        png = self.screenshot_bytes(annotate=annotate, elements=elements)
        width, height = self.config.hardware.screen_width, self.config.hardware.screen_height
        try:
            with Image.open(io.BytesIO(png)) as im:
                width, height = im.size
        except Exception:
            pass
        return {
            "image_base64_png": base64.b64encode(png).decode("ascii"),
            "width": width,
            "height": height,
            "annotated": annotate,
            "interactive_elements": [e.to_dict() for e in elements],
        }

    def get_ui_xml(self) -> str:
        remote_tmp = "/data/local/tmp/androidsim_ui.xml"
        res = self.adb.shell(
            f"uiautomator dump {remote_tmp} >/dev/null 2>&1 && cat {remote_tmp}",
            timeout=15.0,
            check=True,
        )
        return res.stdout

    def get_ui_elements(self, *, interactive_only: bool = False) -> list[UiElement]:
        xml_text = self.get_ui_xml()
        return parse_ui_xml(xml_text, interactive_only=interactive_only)

    def find_elements(
        self,
        *,
        text: str | None = None,
        resource_id: str | None = None,
        content_desc: str | None = None,
        interactive_only: bool = False,
    ) -> list[UiElement]:
        elements = self.get_ui_elements(interactive_only=interactive_only)
        matched: list[UiElement] = []
        for el in elements:
            if text and text.lower() not in el.text.lower():
                continue
            if resource_id and resource_id.lower() not in el.resource_id.lower():
                continue
            if content_desc and content_desc.lower() not in el.content_desc.lower():
                continue
            matched.append(el)
        return matched

    def click_element(
        self,
        *,
        mark_id: int | None = None,
        text: str | None = None,
        resource_id: str | None = None,
        content_desc: str | None = None,
    ) -> dict[str, Any]:
        elements = self.get_ui_elements(interactive_only=(mark_id is not None))
        target: UiElement | None = None
        if mark_id is not None:
            for el in elements:
                if el.mark_id == mark_id:
                    target = el
                    break
        else:
            for el in elements:
                if text and text.lower() not in el.text.lower():
                    continue
                if resource_id and resource_id.lower() not in el.resource_id.lower():
                    continue
                if content_desc and content_desc.lower() not in el.content_desc.lower():
                    continue
                target = el
                break
        if not target:
            raise LookupError("Target UI element not found on current screen.")
        tap_res = self.human.tap(target.center[0], target.center[1])
        return {"element": target.to_dict(), "tap": tap_res}

    def wait_for_text(self, text: str, *, timeout_sec: float = 15.0, poll_sec: float = 1.0) -> UiElement | None:
        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            found = self.find_elements(text=text)
            if found:
                return found[0]
            time.sleep(poll_sec)
        return None
