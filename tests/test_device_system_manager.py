"""Tests for DeviceAndSystemManager: OS image switching, multi-AVD management, presets, and ADB serial retargeting."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from androidsim.adb import AdbResult
from androidsim.automation.controller import DeviceController
from androidsim.config import AndroidSimConfig, load_config, save_config
from androidsim.device_manager import DeviceAndSystemManager, parse_system_image_id
from androidsim.sandbox import SandboxEnforcer


class TestDeviceAndSystemManager(unittest.TestCase):
    def test_parse_system_image_id(self) -> None:
        api, tag, abi = parse_system_image_id("system-images;android-35;google_apis_playstore;x86_64")
        self.assertEqual((api, tag, abi), ("android-35", "google_apis_playstore", "x86_64"))
        with self.assertRaises(ValueError):
            parse_system_image_id("invalid-package")

    def test_multi_avd_create_switch_system_select_and_delete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sdk = root / "sdk"
            runtime = root / "runtime"
            # Fake two installed system images on disk
            img34 = sdk / "system-images" / "android-34" / "google_apis" / "x86_64"
            img35_play = sdk / "system-images" / "android-35" / "google_apis_playstore" / "x86_64"
            img34.mkdir(parents=True)
            img35_play.mkdir(parents=True)
            (img34 / "system.img").write_bytes(b"0")
            (img35_play / "system.img").write_bytes(b"0")

            cfg = AndroidSimConfig(sdk_root=sdk, runtime_home=runtime, shared_dir=root / "shared")
            adb = MagicMock()
            adb.is_online.return_value = False
            sb = SandboxEnforcer(cfg)
            mgr = DeviceAndSystemManager(cfg, adb, sb)

            # Verify installed detection
            images = {i["package_id"]: i for i in mgr.list_system_images()}
            self.assertTrue(images["system-images;android-34;google_apis;x86_64"]["installed"])
            self.assertTrue(images["system-images;android-35;google_apis_playstore;x86_64"]["installed"])

            # Create two AVDs with different presets
            r1 = mgr.create_avd(
                "AndroidSim_Phone",
                "system-images;android-34;google_apis;x86_64",
                preset_id="flagship_smooth",
            )
            self.assertTrue(r1["created"])
            r2 = mgr.create_avd(
                "Phone_Play15",
                "system-images;android-35;google_apis_playstore;x86_64",
                preset_id="xiaomi_14",
            )
            self.assertTrue(r2["created"])

            avds = {a["name"]: a for a in mgr.list_avds()}
            self.assertEqual(len(avds), 2)
            self.assertTrue(avds["Phone_Play15"]["play_store"])
            self.assertEqual(avds["Phone_Play15"]["width"], 1080)

            # Switch AndroidSim_Phone in-place to Android 15 Google Play
            snap_dir = cfg.avd_home / "AndroidSim_Phone.avd" / "snapshots"
            snap_dir.mkdir(parents=True)
            (snap_dir / "old.bin").write_bytes(b"stale")
            sw = mgr.switch_avd_system_image(
                "system-images;android-35;google_apis_playstore;x86_64",
                avd_name="AndroidSim_Phone",
                wipe_userdata=True,
                persist=False,
            )
            self.assertTrue(sw["switched"])
            self.assertTrue(sw["play_store"])
            self.assertFalse(snap_dir.exists())

            # Select active AVD & delete inactive AVD
            sel = mgr.select_active_avd("Phone_Play15", persist=False)
            self.assertEqual(sel["active_avd"], "Phone_Play15")
            self.assertEqual(cfg.hardware.screen_width, 1080)

            deleted = mgr.delete_avd("AndroidSim_Phone")
            self.assertTrue(deleted["deleted"])
            self.assertEqual(len(mgr.list_avds()), 1)

    def test_save_config_and_target_serial_switching(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "cfg.json"
            cfg = AndroidSimConfig()
            ctrl = DeviceController(cfg)
            ctrl.adb = MagicMock()
            ctrl.adb.is_online.return_value = True
            ctrl.adb.shell.return_value = AdbResult(0, "", "")
            ctrl.emulator.adb = ctrl.adb

            t_res = ctrl.switch_target_serial("R58M123456A", persist=False)
            self.assertEqual(t_res["active_serial"], "R58M123456A")
            self.assertFalse(t_res["is_emulator"])
            self.assertEqual(ctrl.adb.serial, "R58M123456A")

            save_config(cfg, cfg_file)
            reloaded = load_config(cfg_file)
            self.assertEqual(reloaded.device_serial, "R58M123456A")


if __name__ == "__main__":
    unittest.main()
