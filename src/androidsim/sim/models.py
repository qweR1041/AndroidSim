"""SIM profiles, ISO 7816-4 BCD helpers, and in-memory SoftSIM APDU card."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, computed_field


class SimProfile(BaseModel):
    name: str = "custom"
    display_name: str = "Virtual SIM"
    mcc_mnc: str = "46000"
    country_iso: str = "cn"
    operator_name: str = "CMCC"
    spn: str = "中国移动"
    iccid: str = "89860072192000123456"
    imsi: str = "460001234567890"
    phone_number: str = "+8613800138000"
    network_type: Literal["gsm", "edge", "umts", "hsdpa", "lte", "5g", "full"] = "5g"
    signal_asu: int = Field(default=31, ge=0, le=31)
    roaming: bool = False
    source: Literal["virtual", "pcsc", "usb_modem"] = "virtual"


class PhysicalReaderInfo(BaseModel):
    reader_name: str
    card_present: bool = False
    atr_hex: str = ""
    iccid: str = ""
    imsi: str = ""
    mcc_mnc: str = ""
    error: str = ""


class UsbModemInfo(BaseModel):
    port: str
    manufacturer: str = ""
    model: str = ""
    iccid: str = ""
    imsi: str = ""
    operator: str = ""
    signal_asu: int | None = None
    phone_number: str = ""


class ApduResponse(BaseModel):
    data_hex: str
    sw1: int
    sw2: int
    source: str

    @computed_field
    @property
    def sw_hex(self) -> str:
        return f"{self.sw1:02X}{self.sw2:02X}"

    @computed_field
    @property
    def ok(self) -> bool:
        return self.sw1 == 0x90 and self.sw2 == 0x00


def encode_iccid_bcd(iccid: str) -> bytes:
    """Encode ICCID string into swapped-nibble BCD bytes (EF_ICCID 2FE2, 10 bytes)."""
    digits = "".join(ch for ch in iccid if ch.isdigit())
    if len(digits) % 2 == 1:
        digits += "F"
    out = bytearray()
    for i in range(0, len(digits), 2):
        lo = int(digits[i], 16)
        hi = 0xF if digits[i + 1] == "F" else int(digits[i + 1], 16)
        out.append((hi << 4) | lo)
    while len(out) < 10:
        out.append(0xFF)
    return bytes(out[:10])


def decode_iccid_bcd(data: bytes) -> str:
    """Decode EF_ICCID swapped-nibble BCD bytes into an ICCID string."""
    digits: list[str] = []
    for byte in data:
        lo = byte & 0x0F
        hi = (byte >> 4) & 0x0F
        if lo <= 9:
            digits.append(str(lo))
        elif lo == 0x0F:
            break
        if hi <= 9:
            digits.append(str(hi))
        elif hi == 0x0F:
            break
    return "".join(digits)


def encode_imsi_bcd(imsi: str) -> bytes:
    """Encode IMSI string into TS 31.102 EF_IMSI (6F07) format (length byte + swapped nibbles)."""
    digits = "".join(ch for ch in imsi if ch.isdigit())
    parity = 1 if len(digits) % 2 == 1 else 0
    first_byte = ((int(digits[0]) & 0x0F) << 4) | (parity << 3) | 0x01 if digits else 0x09
    out = bytearray([0, first_byte])
    rest = digits[1:]
    if len(rest) % 2 == 1:
        rest += "F"
    for i in range(0, len(rest), 2):
        lo = int(rest[i], 16)
        hi = 0xF if rest[i + 1] == "F" else int(rest[i + 1], 16)
        out.append((hi << 4) | lo)
    out[0] = len(out) - 1
    while len(out) < 9:
        out.append(0xFF)
    return bytes(out[:9])


def decode_imsi_bcd(data: bytes) -> str:
    """Decode TS 31.102 EF_IMSI (6F07) bytes into an IMSI string."""
    if len(data) < 2:
        return ""
    length = data[0]
    if length == 0 or length > len(data) - 1:
        length = len(data) - 1
    body = data[1 : 1 + length]
    if not body:
        return ""
    digits = [str((body[0] >> 4) & 0x0F)]
    for byte in body[1:]:
        lo = byte & 0x0F
        hi = (byte >> 4) & 0x0F
        if lo <= 9:
            digits.append(str(lo))
        if hi <= 9:
            digits.append(str(hi))
    return "".join(digits)


class SoftSimCard:
    """Pure-Python ISO 7816-4 software SIM responding to SELECT / READ BINARY / GET RESPONSE."""

    def __init__(self, profile: SimProfile) -> None:
        self.profile = profile
        self._selected_file = "3F00"
        self._last_response = b""
        self._files: dict[str, bytes] = {}
        self.update_profile(profile)

    def update_profile(self, profile: SimProfile) -> None:
        self.profile = profile
        spn_bytes = profile.spn.encode("utf-8")[:16].ljust(16, b"\xFF")
        self._files = {
            "2FE2": encode_iccid_bcd(profile.iccid),
            "6F07": encode_imsi_bcd(profile.imsi),
            "6F46": bytes([0x00]) + spn_bytes,
        }

    def transmit(self, apdu_hex: str) -> ApduResponse:
        raw = bytes.fromhex(apdu_hex.replace(" ", ""))
        if len(raw) < 4:
            return ApduResponse(data_hex="", sw1=0x67, sw2=0x00, source="softsim")
        _, ins, p1, p2 = raw[:4]
        lc = raw[4] if len(raw) > 4 else 0
        data = raw[5 : 5 + lc] if len(raw) >= 5 + lc else b""

        # SELECT (0xA4)
        if ins == 0xA4:
            file_id = data.hex().upper()
            if file_id in {"3F00", "7F20", "7FFF"} or file_id in self._files:
                self._selected_file = file_id
                self._last_response = b""
                return ApduResponse(data_hex="", sw1=0x90, sw2=0x00, source="softsim")
            return ApduResponse(data_hex="", sw1=0x6A, sw2=0x82, source="softsim")

        # READ BINARY (0xB0)
        if ins == 0xB0:
            content = self._files.get(self._selected_file)
            if content is None:
                return ApduResponse(data_hex="", sw1=0x69, sw2=0x86, source="softsim")
            offset = (p1 << 8) | p2
            le = raw[4] if len(raw) == 5 else len(content)
            if le == 0:
                le = len(content)
            chunk = content[offset : offset + le]
            return ApduResponse(data_hex=chunk.hex().upper(), sw1=0x90, sw2=0x00, source="softsim")

        # GET RESPONSE (0xC0)
        if ins == 0xC0:
            le = raw[4] if len(raw) >= 5 else len(self._last_response)
            chunk = self._last_response[:le]
            return ApduResponse(data_hex=chunk.hex().upper(), sw1=0x90, sw2=0x00, source="softsim")

        return ApduResponse(data_hex="", sw1=0x6D, sw2=0x00, source="softsim")
