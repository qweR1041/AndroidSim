"""FastMCP Server exposing standardized Agent automation tools for AndroidSim."""

from __future__ import annotations

from typing import Any

from mcp.server.fastmcp import FastMCP

from ..automation.controller import DeviceController
from ..config import load_config
from ..sim.models import SimProfile


def create_mcp_server(controller: DeviceController | None = None) -> FastMCP:
    ctrl = controller or DeviceController(load_config())
    mcp = FastMCP(
        name="androidsim",
        instructions=(
            "Control a sandboxed Windows 11 Android Phone Emulator with humanized touch/typing, "
            "UI tree inspection, shared folder transfer, app lifecycle, and virtual/physical SIM control."
        ),
    )

    @mcp.tool()
    def get_device_status() -> dict[str, Any]:
        """Get emulator, sandbox, network gateway, shared folder, and SIM status."""
        return ctrl.full_status()

    @mcp.tool()
    def start_emulator(headless: bool = False, wait_for_boot: bool = True) -> dict[str, Any]:
        """Start the sandboxed Android phone emulator."""
        return ctrl.start_device(headless=headless, wait_for_boot=wait_for_boot)

    @mcp.tool()
    def stop_emulator() -> dict[str, Any]:
        """Stop the running Android emulator."""
        return ctrl.stop_device()

    @mcp.tool()
    def get_screen(annotate: bool = True) -> dict[str, Any]:
        """Single-pass screen capture returning base64 PNG, screen width/height, and matching Set-of-Mark UI elements."""
        return ctrl.capture_perception(annotate=annotate)

    @mcp.tool()
    def get_ui_elements(interactive_only: bool = True) -> list[dict[str, Any]]:
        """Dump current Android accessibility UI elements with bounds and center coordinates."""
        return [e.to_dict() for e in ctrl.get_ui_elements(interactive_only=interactive_only)]

    @mcp.tool()
    def tap(x: int, y: int) -> dict[str, int]:
        """Perform a humanized touch tap at screen coordinates (x, y)."""
        return ctrl.human.tap(x, y)

    @mcp.tool()
    def swipe(x1: int, y1: int, x2: int, y2: int, duration_ms: int = 380) -> dict[str, Any]:
        """Perform a Bezier-curved humanized swipe from (x1, y1) to (x2, y2)."""
        return ctrl.human.swipe(x1, y1, x2, y2, duration_ms=duration_ms, human_curve=True)

    @mcp.tool()
    def scroll(direction: str = "down", distance_ratio: float = 0.52) -> dict[str, Any]:
        """Resolution-adaptive humanized scroll in direction: 'down', 'up', 'left', or 'right'."""
        return ctrl.human.scroll(direction, distance_ratio=distance_ratio)  # type: ignore[arg-type]

    @mcp.tool()
    def click_element(
        mark_id: int | None = None,
        text: str | None = None,
        resource_id: str | None = None,
        content_desc: str | None = None,
    ) -> dict[str, Any]:
        """Find a UI element by mark_id, text, resource_id, or content_desc and tap it like a human."""
        return ctrl.click_element(mark_id=mark_id, text=text, resource_id=resource_id, content_desc=content_desc)

    @mcp.tool()
    def type_text(text: str, clear_first: bool = False) -> dict[str, Any]:
        """Type text (supports ASCII and Unicode/Chinese) into the currently focused field."""
        return ctrl.human.type_text(text, clear_first=clear_first)

    @mcp.tool()
    def press_key(key: str) -> dict[str, str]:
        """Press a hardware/navigation key: HOME, BACK, RECENT, ENTER, DEL, POWER, VOLUME_UP, VOLUME_DOWN."""
        return ctrl.human.press_key(key)

    @mcp.tool()
    def install_apk(path: str) -> dict[str, Any]:
        """Install an APK or split .apks/.xapk package into the emulator."""
        return ctrl.apps.install(path)

    @mcp.tool()
    def launch_app(package_name: str) -> dict[str, Any]:
        """Launch an installed Android application by package name."""
        return ctrl.apps.launch(package_name)

    @mcp.tool()
    def open_url(url: str) -> dict[str, Any]:
        """Open an HTTP(S) URL or custom app deep-link scheme on the Android device."""
        return ctrl.apps.open_url(url)

    @mcp.tool()
    def list_apps(third_party_only: bool = True) -> list[str]:
        """List installed Android packages."""
        return ctrl.apps.list_packages(third_party_only=third_party_only)

    @mcp.tool()
    def sync_shared_folder() -> dict[str, list[str]]:
        """Run bidirectional synchronization between host shared/ directory and Android /sdcard/AndroidSimShared."""
        return ctrl.shared.sync_once()

    @mcp.tool()
    def push_shared_file(relative_path: str) -> dict[str, Any]:
        """Push a file from host shared/ folder to Android /sdcard/AndroidSimShared."""
        return ctrl.shared.push_file(relative_path)

    @mcp.tool()
    def pull_shared_file(relative_path: str) -> dict[str, Any]:
        """Pull a file from Android /sdcard/AndroidSimShared to host shared/ folder."""
        return ctrl.shared.pull_file(relative_path)

    @mcp.tool()
    def apply_virtual_sim(
        profile_name: str = "china_mobile",
        mcc_mnc: str | None = None,
        operator_name: str | None = None,
        phone_number: str | None = None,
    ) -> dict[str, Any]:
        """Apply a virtual SIM profile (e.g. china_mobile, china_unicom, china_telecom) or override fields."""
        profile: SimProfile = ctrl.sim.load_profile(profile_name)
        updates: dict[str, Any] = {}
        if mcc_mnc:
            updates["mcc_mnc"] = mcc_mnc
        if operator_name:
            updates["operator_name"] = operator_name
        if phone_number:
            updates["phone_number"] = phone_number
        if updates:
            profile = profile.model_copy(update=updates)
        return ctrl.sim.apply_profile(profile)

    @mcp.tool()
    def send_virtual_sms(sender: str, text: str) -> dict[str, Any]:
        """Simulate an incoming SMS text message on the emulated phone."""
        return ctrl.sim.send_virtual_sms(sender, text)

    @mcp.tool()
    def simulate_incoming_call(phone_number: str, action: str = "call") -> dict[str, Any]:
        """Simulate an incoming voice call action: call, accept, cancel, hold, busy."""
        return ctrl.sim.simulate_call(action, phone_number)

    @mcp.tool()
    def sync_physical_sim(reader_index: int = 0) -> dict[str, Any]:
        """Read a physical SIM via Windows PC/SC CCID reader or USB 4G modem and sync to Android."""
        return ctrl.sim.sync_from_physical_sim(reader_index=reader_index)

    @mcp.tool()
    def transmit_sim_apdu(apdu_hex: str) -> dict[str, Any]:
        """Send a raw ISO 7816-4 APDU to the physical PC/SC SIM or SoftSIM fallback."""
        return ctrl.sim.transmit_apdu(apdu_hex).model_dump()

    @mcp.tool()
    def repair_network() -> dict[str, Any]:
        """Fix Android captive-portal validation and stale proxies when apps report no network connection."""
        return ctrl.network.repair_guest_connectivity(ctrl.adb)

    @mcp.tool()
    def list_system_images() -> list[dict[str, Any]]:
        """List official Android system images (Android 12-15, Google Play production vs Google APIs vs AOSP) and install state."""
        return ctrl.devices.list_system_images()

    @mcp.tool()
    def switch_system_image(system_image: str, wipe_userdata: bool = True) -> dict[str, Any]:
        """Switch the active AVD to another installed Android system image (stops emulator first if running)."""
        if ctrl.adb.is_online() and ctrl.config.device_serial.startswith("emulator-"):
            ctrl.stop_device()
        return ctrl.devices.switch_avd_system_image(system_image, wipe_userdata=wipe_userdata)

    @mcp.tool()
    def list_devices() -> dict[str, Any]:
        """List all configured AVD virtual devices, hardware presets, and currently connected ADB devices (including USB phones)."""
        return {
            "active_serial": ctrl.config.device_serial,
            "active_avd": ctrl.config.avd_name,
            "avds": ctrl.devices.list_avds(),
            "connected_adb": ctrl.devices.list_connected_devices(),
            "presets": ctrl.devices.list_device_presets(),
        }

    @mcp.tool()
    def switch_device(avd_name: str | None = None, target_serial: str | None = None) -> dict[str, Any]:
        """Switch active virtual AVD by name OR retarget control to a specific ADB serial (e.g. physical USB phone)."""
        if target_serial is not None:
            return ctrl.switch_target_serial(target_serial, persist=True)
        if avd_name:
            if ctrl.adb.is_online() and ctrl.config.device_serial.startswith("emulator-"):
                ctrl.stop_device()
            res = ctrl.devices.select_active_avd(avd_name)
            ctrl.switch_target_serial("")
            return res
        raise ValueError("Provide either avd_name or target_serial.")

    @mcp.tool()
    def apply_device_preset(preset_id: str) -> dict[str, Any]:
        """Apply a device hardware preset (e.g. flagship_smooth, xiaomi_14, pixel_8_pro, galaxy_s24, compact_light, tablet_pad)."""
        return ctrl.devices.apply_preset_to_config(preset_id)

    @mcp.tool()
    def optimize_smoothness(compile_apps: bool = True) -> dict[str, Any]:
        """Boost emulator process priority, disable Windows 11 EcoQoS throttling, tune Android animations/USAP, and AOT-compile apps."""
        return ctrl.optimize_smoothness(compile_apps=compile_apps)

    @mcp.tool()
    def set_gps_location(
        city_id: str | None = None,
        longitude: float | None = None,
        latitude: float | None = None,
    ) -> dict[str, Any]:
        """Set realistic GPS coordinates by city preset (beijing/shanghai/guangzhou/shenzhen/hangzhou/chengdu) or custom lon/lat."""
        return ctrl.set_gps_location(city_id=city_id, longitude=longitude, latitude=latitude)

    return mcp


def run_cli() -> None:
    server = create_mcp_server()
    server.run(transport="stdio")
