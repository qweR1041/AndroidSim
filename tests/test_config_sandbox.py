"""Tests for configuration loading and SandboxEnforcer policies."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from androidsim.config import AndroidSimConfig, load_config
from androidsim.sandbox import SandboxEnforcer, SandboxViolationError


class TestConfigAndSandbox(unittest.TestCase):
    def test_load_default_config(self) -> None:
        cfg = load_config()
        self.assertEqual(cfg.avd_name, "AndroidSim_Phone")
        self.assertTrue(cfg.sandbox.isolated_avd_home)
        self.assertTrue(cfg.network.use_host_gateway)

    def test_isolated_env_overrides_avd_home(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = AndroidSimConfig(
                sdk_root=root / "sdk",
                runtime_home=root / "runtime",
                shared_dir=root / "shared",
            )
            sb = SandboxEnforcer(cfg)
            sb.prepare_isolated_directories()
            env = sb.build_isolated_env({})
            self.assertEqual(env["ANDROID_AVD_HOME"], str(cfg.avd_home))
            self.assertEqual(env["ANDROID_EMULATOR_HOME"], str(cfg.emulator_home))
            self.assertEqual(env["ANDROID_ADB_SERVER_ADDRESS"], "127.0.0.1")

            flags = sb.build_emulator_flags()
            self.assertNotIn("-no-audio", flags)
            self.assertIn("-camera-back", flags)
            self.assertEqual(flags[flags.index("-camera-back") + 1], "virtualscene")
            self.assertEqual(flags[flags.index("-camera-front") + 1], "emulated")
            self.assertIn("-port", flags)
            self.assertIn("5554", flags)

            cfg.environment.virtual_camera = False
            self.assertEqual(
                SandboxEnforcer(cfg).build_emulator_flags()[
                    SandboxEnforcer(cfg).build_emulator_flags().index("-camera-back") + 1
                ],
                "none",
            )

            cfg.sandbox.disable_host_audio = True
            self.assertIn("-no-audio", SandboxEnforcer(cfg).build_emulator_flags())

    def test_emulator_launch_command_sanitizes_phone_and_accel(self) -> None:
        from androidsim.emulator import EmulatorManager

        cfg = AndroidSimConfig()
        cfg.hardware.accel_mode = "whpx"
        mgr = EmulatorManager(cfg)
        cmd = mgr.build_launch_command(headless=True, phone_number="+86-138 0013 8000")
        self.assertIn("-phone-number", cmd)
        self.assertEqual(cmd[cmd.index("-phone-number") + 1], "8613800138000")
        self.assertEqual(cmd[cmd.index("-accel") + 1], "auto")
        self.assertEqual(cmd[cmd.index("-gpu") + 1], "host")
        self.assertEqual(cmd[cmd.index("-memory") + 1], "8192")
        self.assertEqual(cmd[cmd.index("-cores") + 1], "6")
        self.assertIn("-feature", cmd)
        self.assertIn("-GLDirectMem", cmd[cmd.index("-feature") + 1])
        self.assertIn("-GLPipeChecksum", cmd[cmd.index("-feature") + 1])
        self.assertIn("-HardwareDecoder", cmd[cmd.index("-feature") + 1])
        self.assertIn("-qt-hide-window", cmd)
        self.assertNotIn("-no-window", cmd)
        self.assertIn("-timezone", cmd)
        self.assertEqual(cmd[cmd.index("-timezone") + 1], "Asia/Shanghai")
        self.assertIn("-port", cmd)
        self.assertNotIn("-ports", cmd)

    def test_apply_locale_and_performance_tuning(self) -> None:
        from unittest.mock import MagicMock
        from androidsim.adb import AdbResult, posix_quote
        from androidsim.emulator import EmulatorManager

        # Verify POSIX single-quote escaping blocks shell expansion characters
        quoted = posix_quote("a'b$PATH`id`")
        self.assertEqual(quoted, "'a'\"'\"'b$PATH`id`'")

        cfg = AndroidSimConfig()
        mgr = EmulatorManager(cfg)
        mgr.adb = MagicMock()
        mgr.adb.is_online.return_value = True
        mgr.adb.is_emulator = False
        mgr.adb.try_root.return_value = True
        mgr.adb.shell.return_value = AdbResult(0, "", "")
        mgr.adb.shell_batch.return_value = AdbResult(0, "", "")

        res = mgr.apply_locale_settings()
        self.assertTrue(res["applied"])
        self.assertEqual(res["locale"], "zh-CN")
        self.assertEqual(res["timezone"], "Asia/Shanghai")
        self.assertTrue(res["use_24_hour"])
        self.assertGreaterEqual(res["commands_ok"], 8)

        perf = mgr.apply_performance_tuning()
        self.assertTrue(perf["tuned"])
        self.assertGreaterEqual(perf["commands_ok"], 10)

        # Physical device guard: stop() refuses to issue emulator kill on real phone
        stop_res = mgr.stop()
        self.assertFalse(stop_res["stopped"])

    def test_shared_path_traversal_and_extension_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = AndroidSimConfig(shared_dir=root / "shared")
            sb = SandboxEnforcer(cfg)
            sb.prepare_isolated_directories()

            with self.assertRaises(SandboxViolationError):
                sb.validate_shared_path("../secret.txt")

            with self.assertRaises(SandboxViolationError):
                sb.validate_shared_path("C:\\Windows\\system32\\cmd.exe")

            with self.assertRaises(SandboxViolationError):
                sb.validate_shared_path("payload.exe")

            valid = sb.validate_shared_path("docs/photo.png")
            self.assertTrue(str(valid).startswith(str((root / "shared").resolve())))


if __name__ == "__main__":
    unittest.main()
