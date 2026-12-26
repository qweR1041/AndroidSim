"""Tests for HTTP REST API and FastMCP Server tool registration."""

from __future__ import annotations

import io
import unittest
from unittest.mock import MagicMock

from PIL import Image
from starlette.testclient import TestClient

from androidsim.adb import AdbResult
from androidsim.api.server import create_app
from androidsim.automation.controller import DeviceController
from androidsim.config import AndroidSimConfig
from androidsim.mcp.server import create_mcp_server


class TestApiAndMcp(unittest.TestCase):
    def _make_mock_controller(self) -> DeviceController:
        cfg = AndroidSimConfig()
        ctrl = DeviceController(cfg)
        ctrl.adb = MagicMock()
        ctrl.adb.is_online.return_value = True
        ctrl.adb.is_boot_completed.return_value = True
        ctrl.adb.is_emulator = True
        ctrl.adb.console_port = 5554
        ctrl.adb.get_screen_size.return_value = (720, 1600)
        ctrl.adb.try_root.return_value = True
        ctrl.adb.shell.return_value = AdbResult(0, "<hierarchy rotation='0'></hierarchy>", "")
        ctrl.adb.shell_batch.return_value = AdbResult(0, "", "")
        ctrl.adb.emu.return_value = AdbResult(0, "OK", "")

        img = Image.new("RGB", (100, 200), color=(30, 144, 255))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        ctrl.adb.exec_out_bytes.return_value = buf.getvalue()

        # Re-bind subcomponents to mocked adb
        ctrl.human.adb = ctrl.adb
        ctrl.apps.adb = ctrl.adb
        ctrl.shared.adb = ctrl.adb
        ctrl.sim.adb = ctrl.adb
        ctrl.sim.console = MagicMock()
        ctrl.sim.console.send_command.return_value = "OK"
        ctrl.emulator.adb = ctrl.adb
        return ctrl

    def test_http_endpoints(self) -> None:
        ctrl = self._make_mock_controller()
        client = TestClient(create_app(ctrl))

        r_health = client.get("/health")
        self.assertEqual(r_health.status_code, 200)
        self.assertTrue(r_health.json()["ok"])

        r_profiles = client.get("/sim/profiles")
        self.assertEqual(r_profiles.status_code, 200)
        names = {p["name"] for p in r_profiles.json()["profiles"]}
        self.assertIn("china_mobile", names)

        r_tap = client.post("/input/tap", json={"x": 200, "y": 300})
        self.assertEqual(r_tap.status_code, 200)

        r_shot = client.get("/screen/screenshot?annotate=false")
        self.assertEqual(r_shot.status_code, 200)
        self.assertEqual(r_shot.headers["content-type"], "image/png")

        # Verify single-pass atomic perception endpoint
        ctrl.adb.shell.reset_mock()
        r_perc = client.get("/screen/perception?annotate=true")
        self.assertEqual(r_perc.status_code, 200)
        self.assertEqual(r_perc.json()["width"], 100)
        self.assertEqual(ctrl.adb.shell.call_count, 1)

        r_scroll = client.post("/input/scroll", json={"direction": "down"})
        self.assertEqual(r_scroll.status_code, 200)

        r_apdu = client.post("/sim/physical/apdu", json={"apdu_hex": "00 A4 00 04 02 2F E2"})
        self.assertEqual(r_apdu.status_code, 200)
        self.assertTrue(r_apdu.json()["ok"])

        r_imgs = client.get("/system/images")
        self.assertEqual(r_imgs.status_code, 200)
        self.assertGreaterEqual(len(r_imgs.json()["images"]), 6)

        r_presets = client.get("/devices/presets")
        self.assertEqual(r_presets.status_code, 200)
        self.assertGreaterEqual(len(r_presets.json()["presets"]), 5)

        r_target = client.post("/devices/target", json={"serial": "emulator-5554"})
        self.assertEqual(r_target.status_code, 200)
        self.assertEqual(r_target.json()["active_serial"], "emulator-5554")

    def test_mcp_server_registers_tools(self) -> None:
        ctrl = self._make_mock_controller()
        mcp_srv = create_mcp_server(ctrl)
        tool_names = set(mcp_srv._tool_manager._tools.keys())  # noqa: SLF001
        expected = {
            "get_device_status",
            "get_screen",
            "get_ui_elements",
            "tap",
            "swipe",
            "scroll",
            "click_element",
            "type_text",
            "press_key",
            "install_apk",
            "launch_app",
            "open_url",
            "sync_shared_folder",
            "apply_virtual_sim",
            "send_virtual_sms",
            "sync_physical_sim",
            "transmit_sim_apdu",
            "repair_network",
            "list_system_images",
            "switch_system_image",
            "list_devices",
            "switch_device",
            "apply_device_preset",
            "optimize_smoothness",
            "set_gps_location",
        }
        self.assertTrue(expected.issubset(tool_names))


if __name__ == "__main__":
    unittest.main()
