"""Hybrid Virtual + Physical SIM manager bridging Emulator Console, ADB, PC/SC, and USB Modems."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..adb import AdbClient, posix_quote
from ..config import AndroidSimConfig, SIM_PROFILES_DIR
from .models import ApduResponse, PhysicalReaderInfo, SimProfile, SoftSimCard, UsbModemInfo
from .pcsc_bridge import PcscBridge
from .usb_modem import UsbModemBridge


class HybridSimManager:
    """Manages virtual SIM profiles, telephony simulation, and physical SIM hardware sync."""

    def __init__(self, config: AndroidSimConfig, adb: AdbClient, emulator_console: Any = None) -> None:
        self.config = config
        self.adb = adb
        self.console = emulator_console
        self.pcsc = PcscBridge()
        self.usb_modem = UsbModemBridge()
        self.active_profile = self.load_profile(config.sim.default_profile)
        self.soft_sim = SoftSimCard(self.active_profile)

    def list_profiles(self) -> list[SimProfile]:
        profiles: list[SimProfile] = []
        if SIM_PROFILES_DIR.exists():
            for path in sorted(SIM_PROFILES_DIR.glob("*.json")):
                profiles.append(SimProfile.model_validate_json(path.read_text(encoding="utf-8")))
        return profiles

    def load_profile(self, name: str) -> SimProfile:
        path = SIM_PROFILES_DIR / f"{name}.json"
        if path.exists():
            return SimProfile.model_validate_json(path.read_text(encoding="utf-8"))
        return SimProfile(name=name)

    def save_profile(self, profile: SimProfile) -> Path:
        SIM_PROFILES_DIR.mkdir(parents=True, exist_ok=True)
        path = SIM_PROFILES_DIR / f"{profile.name}.json"
        path.write_text(json.dumps(profile.model_dump(), ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    def _run_console(self, command: str) -> str:
        if not self.adb.is_emulator:
            raise RuntimeError("虚拟基带控制台指令仅适用于模拟器，不支持对已接管的实体真机执行。")
        port = self.adb.console_port or self.config.console_port
        if self.console is not None:
            return str(self.console.send_command(command, port=port))
        res = self.adb.emu(command)
        return res.stdout

    def apply_profile(self, profile: SimProfile) -> dict[str, Any]:
        """Apply virtual or physical-synced SIM profile to running Android Emulator."""
        self.active_profile = profile
        self.soft_sim.update_profile(profile)
        results: dict[str, Any] = {"profile": profile.model_dump(), "applied": []}

        if not self.adb.is_online():
            results["warning"] = "Emulator is not online; profile saved as active pending boot."
            return results
        if not self.adb.is_emulator:
            results["warning"] = "Target is a physical device; virtual baseband override skipped."
            return results

        # 1. Emulator Console telephony state (batched over single TCP session when possible)
        voice_state = "roaming" if profile.roaming else "home"
        console_cmds = [
            f"gsm voice {voice_state}",
            f"gsm data {voice_state}",
            f"gsm signal {profile.signal_asu} 0",
            f"network speed {profile.network_type}",
        ]
        port = self.adb.console_port or self.config.console_port
        if self.console is not None and hasattr(self.console, "send_commands"):
            outs = self.console.send_commands(console_cmds, port=port)
            for cmd, out in zip(console_cmds, outs):
                results["applied"].append({"console": cmd, "output": out})
        else:
            for cmd in console_cmds:
                results["applied"].append({"console": cmd, "output": self._run_console(cmd)})

        # 2. Batch preferred network mode + Android Radio/Telephony properties in one ADB roundtrip
        rooted = self.adb.try_root()
        pref_mode = 26 if profile.network_type == "5g" else (9 if profile.network_type == "lte" else 0)
        props = {
            "gsm.sim.operator.numeric": profile.mcc_mnc,
            "gsm.operator.numeric": profile.mcc_mnc,
            "gsm.sim.operator.alpha": profile.operator_name,
            "gsm.operator.alpha": profile.operator_name,
            "gsm.sim.operator.iso-country": profile.country_iso,
            "gsm.operator.iso-country": profile.country_iso,
            "gsm.sim.state": "READY",
            "persist.radio.sim.iccid": profile.iccid,
            "persist.radio.sim.imsi": profile.imsi,
            "persist.radio.sim.spn": profile.spn,
            "persist.radio.sim.msisdn": profile.phone_number,
        }
        batch_cmds = [
            f"settings put global preferred_network_mode {pref_mode}",
            f"settings put global preferred_network_mode1 {pref_mode}",
            *[f"setprop {k} {posix_quote(v)}" for k, v in props.items()],
        ]
        b_res = self.adb.shell_batch(batch_cmds, timeout=10.0)
        results["adb_rooted"] = rooted
        results["properties_applied"] = len(props) if b_res.ok else 0
        return results

    def send_virtual_sms(self, sender: str, text: str) -> dict[str, Any]:
        """Inject an incoming SMS into the Android Emulator."""
        if not self.adb.is_online():
            raise RuntimeError("Emulator is not online.")
        if not self.adb.is_emulator:
            raise RuntimeError("虚拟短信注入仅适用于模拟器，不支持实体真机。")
        clean_sender = "".join(ch for ch in sender if ch.isdigit() or ch == "+").lstrip("+") or "10086"
        clean_text = text.replace("\r", " ").replace("\n", " ")
        port = self.adb.console_port or self.config.console_port
        if self.console is not None:
            out = self.console.send_command(f"sms send {clean_sender} {clean_text}", port=port)
        else:
            out = self.adb.run(["emu", "sms", "send", clean_sender, clean_text]).stdout
        return {"sender": clean_sender, "text": clean_text, "output": out}

    def simulate_call(self, action: str, phone_number: str) -> dict[str, Any]:
        """Simulate voice call actions: call, accept, cancel, hold, busy."""
        valid = {"call", "accept", "cancel", "hold", "busy"}
        if action not in valid:
            raise ValueError(f"Unsupported call action '{action}'. Must be one of {sorted(valid)}")
        if not self.adb.is_online():
            raise RuntimeError("Emulator is not online.")
        out = self._run_console(f"gsm {action} {phone_number}")
        return {"action": action, "phone_number": phone_number, "output": out}

    def list_physical_readers(self) -> list[PhysicalReaderInfo]:
        return self.pcsc.scan_all()

    def list_usb_modems(self) -> list[UsbModemInfo]:
        return self.usb_modem.scan_modems()

    def sync_from_physical_sim(self, reader_index: int = 0) -> dict[str, Any]:
        """Detect an inserted physical SIM (PC/SC CCID first, then USB 4G modem) and sync into Android."""
        readers = self.list_physical_readers()
        for idx, r in enumerate(readers):
            if idx == reader_index and r.card_present and (r.iccid or r.imsi):
                mcc_mnc = r.mcc_mnc or (r.imsi[:5] if len(r.imsi) >= 5 else self.active_profile.mcc_mnc)
                profile = self.active_profile.model_copy(
                    update={
                        "name": "physical_pcsc",
                        "display_name": f"Physical SIM ({r.reader_name})",
                        "iccid": r.iccid or self.active_profile.iccid,
                        "imsi": r.imsi or self.active_profile.imsi,
                        "mcc_mnc": mcc_mnc,
                        "source": "pcsc",
                    }
                )
                applied = self.apply_profile(profile)
                return {"synced": True, "hardware": "pcsc", "reader": r.model_dump(), "result": applied}

        modems = self.list_usb_modems()
        if modems:
            m = modems[0]
            mcc_mnc = m.imsi[:5] if len(m.imsi) >= 5 else self.active_profile.mcc_mnc
            profile = self.active_profile.model_copy(
                update={
                    "name": "physical_usb_modem",
                    "display_name": f"USB Modem SIM ({m.port})",
                    "iccid": m.iccid or self.active_profile.iccid,
                    "imsi": m.imsi or self.active_profile.imsi,
                    "operator_name": m.operator or self.active_profile.operator_name,
                    "mcc_mnc": mcc_mnc,
                    "signal_asu": m.signal_asu if m.signal_asu is not None else self.active_profile.signal_asu,
                    "source": "usb_modem",
                }
            )
            applied = self.apply_profile(profile)
            return {"synced": True, "hardware": "usb_modem", "modem": m.model_dump(), "result": applied}

        return {
            "synced": False,
            "reason": "No physical SIM detected in PC/SC CCID readers or USB AT modems; staying on virtual SIM.",
            "pcsc_readers": [r.model_dump() for r in readers],
            "usb_modems": [],
        }

    def transmit_apdu(self, apdu_hex: str, reader_name: str | None = None) -> ApduResponse:
        """Forward APDU to physical PC/SC SIM if present, else SoftSIM card."""
        if reader_name:
            return self.pcsc.transmit_apdu(reader_name, apdu_hex)
        readers = self.pcsc.list_readers()
        if readers and self.config.sim.mode in {"physical", "hybrid"}:
            try:
                return self.pcsc.transmit_apdu(readers[0], apdu_hex)
            except Exception:
                if self.config.sim.mode == "physical":
                    raise
        return self.soft_sim.transmit(apdu_hex)

    def status(self) -> dict[str, Any]:
        guest_props: dict[str, str] = {}
        if self.adb.is_online():
            for key in ("gsm.sim.state", "gsm.sim.operator.numeric", "gsm.sim.operator.alpha", "persist.radio.sim.iccid"):
                res = self.adb.shell(f"getprop {key}")
                guest_props[key] = res.stdout if res.ok else ""
        return {
            "mode": self.config.sim.mode,
            "active_profile": self.active_profile.model_dump(),
            "pcsc_available": self.pcsc.available,
            "pcsc_readers": self.pcsc.list_readers(),
            "guest_properties": guest_props,
        }
