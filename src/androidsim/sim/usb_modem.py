"""Windows COM-port USB 4G/LTE cellular modem detector and AT-command SIM reader."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import re
import sys
import time

from .models import UsbModemInfo

GENERIC_READ_WRITE = 0xC0000000
OPEN_EXISTING = 3
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


class DCB(ctypes.Structure):
    _fields_ = [
        ("DCBlength", wintypes.DWORD),
        ("BaudRate", wintypes.DWORD),
        ("fBits", wintypes.DWORD),
        ("wReserved", wintypes.WORD),
        ("XonLim", wintypes.WORD),
        ("XoffLim", wintypes.WORD),
        ("ByteSize", wintypes.BYTE),
        ("Parity", wintypes.BYTE),
        ("StopBits", wintypes.BYTE),
        ("XonChar", ctypes.c_char),
        ("XoffChar", ctypes.c_char),
        ("ErrorChar", ctypes.c_char),
        ("EofChar", ctypes.c_char),
        ("EvtChar", ctypes.c_char),
        ("wReserved1", wintypes.WORD),
    ]


class COMMTIMEOUTS(ctypes.Structure):
    _fields_ = [
        ("ReadIntervalTimeout", wintypes.DWORD),
        ("ReadTotalTimeoutMultiplier", wintypes.DWORD),
        ("ReadTotalTimeoutConstant", wintypes.DWORD),
        ("WriteTotalTimeoutMultiplier", wintypes.DWORD),
        ("WriteTotalTimeoutConstant", wintypes.DWORD),
    ]


class UsbModemBridge:
    """Queries physical USB cellular dongles (Quectel/Huawei/Fibocom) over Windows COM ports."""

    @staticmethod
    def list_serial_ports() -> list[str]:
        if sys.platform != "win32":
            return []
        import winreg

        ports: list[str] = []
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DEVICEMAP\SERIALCOMM") as key:
                idx = 0
                while True:
                    try:
                        _, value, _ = winreg.EnumValue(key, idx)
                        ports.append(str(value))
                        idx += 1
                    except OSError:
                        break
        except OSError:
            return []
        return sorted(set(ports))

    @staticmethod
    def send_at_command(port: str, command: str, baudrate: int = 115200, timeout_ms: int = 800) -> str:
        if sys.platform != "win32":
            return ""
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        path = f"\\\\.\\{port}" if not port.startswith("\\\\.\\") else port
        handle = kernel32.CreateFileW(path, GENERIC_READ_WRITE, 0, None, OPEN_EXISTING, 0, None)
        if handle == INVALID_HANDLE_VALUE or handle == 0:
            raise OSError(f"Cannot open COM port {port}")
        try:
            dcb = DCB()
            dcb.DCBlength = ctypes.sizeof(DCB)
            kernel32.GetCommState(handle, ctypes.byref(dcb))
            dcb.BaudRate = baudrate
            dcb.ByteSize = 8
            dcb.Parity = 0
            dcb.StopBits = 0
            kernel32.SetCommState(handle, ctypes.byref(dcb))

            timeouts = COMMTIMEOUTS(50, 10, timeout_ms, 10, timeout_ms)
            kernel32.SetCommTimeouts(handle, ctypes.byref(timeouts))

            payload = (command.strip() + "\r\n").encode("ascii")
            written = wintypes.DWORD(0)
            kernel32.WriteFile(handle, payload, len(payload), ctypes.byref(written), None)
            time.sleep(0.15)

            buf = ctypes.create_string_buffer(2048)
            read_bytes = wintypes.DWORD(0)
            kernel32.ReadFile(handle, buf, 2048, ctypes.byref(read_bytes), None)
            return buf.raw[: read_bytes.value].decode("utf-8", errors="replace")
        finally:
            kernel32.CloseHandle(handle)

    def probe_modem(self, port: str) -> UsbModemInfo | None:
        try:
            resp = self.send_at_command(port, "ATI")
        except OSError:
            return None
        if "OK" not in resp:
            return None

        info = UsbModemInfo(port=port)
        lines = [ln.strip() for ln in resp.splitlines() if ln.strip() and ln.strip() not in {"ATI", "OK"}]
        if lines:
            info.manufacturer = lines[0]
        if len(lines) > 1:
            info.model = lines[1]

        for cmd in ("AT+QCCID", "AT+CCID"):
            out = self.send_at_command(port, cmd)
            m = re.search(r"(\d{18,22})", out)
            if m:
                info.iccid = m.group(1)
                break

        cimi = self.send_at_command(port, "AT+CIMI")
        m_imsi = re.search(r"\b(\d{14,15})\b", cimi)
        if m_imsi:
            info.imsi = m_imsi.group(1)

        cops = self.send_at_command(port, "AT+COPS?")
        m_op = re.search(r'"([^"]+)"', cops)
        if m_op:
            info.operator = m_op.group(1)

        csq = self.send_at_command(port, "AT+CSQ")
        m_csq = re.search(r"\+CSQ:\s*(\d+),", csq)
        if m_csq:
            info.signal_asu = int(m_csq.group(1))

        return info

    def scan_modems(self) -> list[UsbModemInfo]:
        found: list[UsbModemInfo] = []
        for port in self.list_serial_ports():
            modem = self.probe_modem(port)
            if modem:
                found.append(modem)
        return found
