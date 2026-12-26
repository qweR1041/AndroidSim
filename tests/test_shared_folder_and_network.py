"""Tests for SharedFolderBridge bidirectional sync and NetworkManager proxy/gateway mapping."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from androidsim.adb import AdbResult
from androidsim.config import AndroidSimConfig
from androidsim.network import NetworkManager
from androidsim.sandbox import SandboxEnforcer
from androidsim.shared_folder import SharedFolderBridge


class TestSharedFolderAndNetwork(unittest.TestCase):
    def test_shared_folder_bidirectional_sync(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = AndroidSimConfig(shared_dir=root / "shared", runtime_home=root / "runtime")
            (root / "shared").mkdir(parents=True, exist_ok=True)
            (root / "shared" / "hello.txt").write_text("from host", encoding="utf-8")

            adb = MagicMock()
            adb.is_online.return_value = True
            adb.shell.side_effect = [
                AdbResult(0, "", ""),  # ensure_ready mkdir
                AdbResult(0, "", ""),  # list_android_files (empty initially)
                AdbResult(0, "", ""),  # push mkdir
                AdbResult(0, "", ""),  # media scanner broadcast
                # list_android_files after push: includes hello.txt + a new remote file note.txt
                AdbResult(
                    0,
                    "9|1700000000|/sdcard/AndroidSimShared/hello.txt\n"
                    "12|1700000001|/sdcard/AndroidSimShared/note.txt",
                    "",
                ),
                AdbResult(0, "12", ""),  # precheck_remote_file_size stat for note.txt
            ]

            def fake_pull(remote: str, local: Path) -> AdbResult:
                local.parent.mkdir(parents=True, exist_ok=True)
                local.write_text("from android", encoding="utf-8")
                return AdbResult(0, "", "")

            adb.pull.side_effect = fake_pull
            sb = SandboxEnforcer(cfg)
            bridge = SharedFolderBridge(cfg, adb, sb)

            res = bridge.sync_once()
            self.assertEqual(res["pushed"], ["hello.txt"])
            self.assertEqual(res["pulled"], ["note.txt"])
            self.assertEqual((root / "shared" / "note.txt").read_text(encoding="utf-8"), "from android")
            self.assertTrue((root / "runtime" / "shared_sync_state.json").is_file())

    def test_pull_file_blocks_oversized_remote_file_before_download(self) -> None:
        from androidsim.sandbox import SandboxViolationError

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = AndroidSimConfig(shared_dir=root / "shared", runtime_home=root / "runtime")
            cfg.sandbox.max_shared_file_mb = 1
            adb = MagicMock()
            adb.shell.return_value = AdbResult(0, str(5 * 1024 * 1024), "")
            bridge = SharedFolderBridge(cfg, adb, SandboxEnforcer(cfg))

            with self.assertRaises(SandboxViolationError):
                bridge.pull_file("huge.bin")
            adb.pull.assert_not_called()

    def test_network_proxy_normalized_for_host_emulator(self) -> None:
        mapped = NetworkManager._normalize_proxy_for_emulator("http=127.0.0.1:7890;https=127.0.0.1:7890")
        self.assertEqual(mapped, "http://127.0.0.1:7890")
        mapped2 = NetworkManager._normalize_proxy_for_emulator("localhost:8080")
        self.assertEqual(mapped2, "http://127.0.0.1:8080")

    def test_network_modes_build_correct_flags(self) -> None:
        # 1. direct_nat: no forced -http-proxy, ipv6=off, real DNS, 5G cellular speed
        cfg_direct = AndroidSimConfig()
        cfg_direct.network.mode = "direct_nat"
        flags_direct = NetworkManager(cfg_direct).build_emulator_flags()
        self.assertNotIn("-http-proxy", flags_direct)
        self.assertIn("-wifi-user-mode-options", flags_direct)
        self.assertIn("ipv6=off", flags_direct)
        self.assertIn("-dns-server", flags_direct)
        self.assertIn("-netspeed", flags_direct)
        self.assertEqual(flags_direct[flags_direct.index("-netspeed") + 1], "5g")

        # 2. wifi_tap_bridge: uses -wifi-tap without conflicting -dns-server/-http-proxy
        cfg_tap = AndroidSimConfig()
        cfg_tap.network.mode = "wifi_tap_bridge"
        cfg_tap.network.wifi_tap_interface = "AndroidSimTAP"
        flags_tap = NetworkManager(cfg_tap).build_emulator_flags()
        self.assertEqual(flags_tap, ["-wifi-tap", "AndroidSimTAP"])

        # 3. usb_wifi: passes -usb-passthrough
        cfg_usb = AndroidSimConfig()
        cfg_usb.network.mode = "usb_wifi"
        cfg_usb.network.usb_wifi_vid_pid = "0bda:b812"
        flags_usb = NetworkManager(cfg_usb).build_emulator_flags()
        self.assertIn("-usb-passthrough", flags_usb)
        self.assertIn("vendorid=0x0bda,productid=0xb812", flags_usb)

    def test_repair_guest_connectivity_runs_captive_portal_fix(self) -> None:
        cfg = AndroidSimConfig()
        mgr = NetworkManager(cfg)
        adb = MagicMock()
        adb.is_online.return_value = True
        adb.shell_batch.return_value = AdbResult(0, "", "")
        adb.shell.side_effect = lambda cmd, **kw: AdbResult(
            0,
            "NetworkAgentInfo [WIFI () - 100] VALIDATED" if "dumpsys connectivity" in cmd else "223.5.5.5",
            "",
        )
        res = mgr.repair_guest_connectivity(adb)
        self.assertTrue(res["repaired"])
        self.assertTrue(res["diagnosis"]["android_validated"])
        self.assertGreaterEqual(res["applied_count"], 8)


if __name__ == "__main__":
    unittest.main()
