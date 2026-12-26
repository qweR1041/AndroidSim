"""Tests for Hybrid SIM subsystem: BCD codecs, SoftSIM APDU engine, PC/SC bridge, and HybridSimManager."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock

from androidsim.adb import AdbResult
from androidsim.config import AndroidSimConfig
from androidsim.sim.models import (
    SimProfile,
    SoftSimCard,
    decode_iccid_bcd,
    decode_imsi_bcd,
    encode_iccid_bcd,
    encode_imsi_bcd,
)
from androidsim.sim.pcsc_bridge import PcscBridge
from androidsim.sim.virtual_sim import HybridSimManager


class TestSimSubsystem(unittest.TestCase):
    def test_iccid_and_imsi_bcd_roundtrip(self) -> None:
        iccid = "89860072192000123456"
        raw_iccid = encode_iccid_bcd(iccid)
        self.assertEqual(len(raw_iccid), 10)
        self.assertEqual(decode_iccid_bcd(raw_iccid), iccid)

        imsi = "460001234567890"
        raw_imsi = encode_imsi_bcd(imsi)
        self.assertEqual(len(raw_imsi), 9)
        self.assertEqual(decode_imsi_bcd(raw_imsi), imsi)

    def test_softsim_apdu_select_and_read_binary(self) -> None:
        profile = SimProfile(iccid="89860072192000123456", imsi="460001234567890")
        card = SoftSimCard(profile)

        sel_mf = card.transmit("00 A4 00 04 02 3F 00")
        self.assertTrue(sel_mf.ok)

        sel_iccid = card.transmit("00 A4 00 04 02 2F E2")
        self.assertTrue(sel_iccid.ok)

        read_iccid = card.transmit("00 B0 00 00 0A")
        self.assertTrue(read_iccid.ok)
        self.assertEqual(decode_iccid_bcd(bytes.fromhex(read_iccid.data_hex)), "89860072192000123456")

        sel_imsi = card.transmit("00 A4 00 04 02 6F 07")
        self.assertTrue(sel_imsi.ok)
        read_imsi = card.transmit("00 B0 00 00 09")
        self.assertTrue(read_imsi.ok)
        self.assertEqual(decode_imsi_bcd(bytes.fromhex(read_imsi.data_hex)), "460001234567890")

    def test_pcsc_bridge_enumeration_safe_on_windows(self) -> None:
        bridge = PcscBridge()
        readers = bridge.list_readers()
        self.assertIsInstance(readers, list)

    def test_hybrid_sim_manager_apply_and_apdu_fallback(self) -> None:
        cfg = AndroidSimConfig()
        adb = MagicMock()
        adb.is_online.return_value = True
        adb.is_emulator = True
        adb.console_port = 5554
        adb.try_root.return_value = True
        adb.shell.return_value = AdbResult(0, "", "")
        adb.shell_batch.return_value = AdbResult(0, "", "")
        console = MagicMock()
        console.send_command.return_value = "OK"
        console.send_commands.return_value = ["OK", "OK", "OK", "OK"]

        mgr = HybridSimManager(cfg, adb, console)
        profile = mgr.load_profile("china_unicom")
        res = mgr.apply_profile(profile)
        self.assertEqual(res["profile"]["mcc_mnc"], "46001")
        self.assertTrue(res["adb_rooted"])
        self.assertGreaterEqual(res["properties_applied"], 10)

        # APDU falls back to SoftSIM when no physical reader is attached
        mgr.pcsc.list_readers = MagicMock(return_value=[])  # type: ignore[method-assign]
        self.assertTrue(mgr.transmit_apdu("00 A4 00 04 02 2F E2").ok)
        apdu_res = mgr.transmit_apdu("00 B0 00 00 0A")
        self.assertEqual(decode_iccid_bcd(bytes.fromhex(apdu_res.data_hex)), profile.iccid)


if __name__ == "__main__":
    unittest.main()
