"""Native Windows PC/SC (winscard.dll) CCID physical SIM card reader & APDU bridge."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import sys

from .models import ApduResponse, PhysicalReaderInfo, decode_iccid_bcd, decode_imsi_bcd

SCARD_SCOPE_USER = 0
SCARD_SHARE_SHARED = 2
SCARD_PROTOCOL_T0 = 0x0001
SCARD_PROTOCOL_T1 = 0x0002
SCARD_LEAVE_CARD = 0
SCARD_S_SUCCESS = 0
SCARD_E_NO_READERS_AVAILABLE = 0x8010002E


class SCARD_IO_REQUEST(ctypes.Structure):
    _fields_ = [("dwProtocol", wintypes.DWORD), ("cbPciLength", wintypes.DWORD)]


SCARD_PCI_T0 = SCARD_IO_REQUEST(SCARD_PROTOCOL_T0, ctypes.sizeof(SCARD_IO_REQUEST))
SCARD_PCI_T1 = SCARD_IO_REQUEST(SCARD_PROTOCOL_T1, ctypes.sizeof(SCARD_IO_REQUEST))


class PcscBridge:
    """Zero-dependency Windows PC/SC smart card bridge using winscard.dll via ctypes."""

    def __init__(self) -> None:
        self._winscard = None
        if sys.platform == "win32":
            try:
                dll = ctypes.WinDLL("winscard")
                self._configure_dll(dll)
                self._winscard = dll
            except OSError:
                self._winscard = None

    @staticmethod
    def _configure_dll(dll: ctypes.WinDLL) -> None:
        scard_ctx = ctypes.c_size_t
        scard_handle = ctypes.c_size_t

        dll.SCardEstablishContext.argtypes = [
            wintypes.DWORD,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.POINTER(scard_ctx),
        ]
        dll.SCardEstablishContext.restype = ctypes.c_uint32

        dll.SCardReleaseContext.argtypes = [scard_ctx]
        dll.SCardReleaseContext.restype = ctypes.c_uint32

        dll.SCardListReadersW.argtypes = [
            scard_ctx,
            wintypes.LPCWSTR,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        dll.SCardListReadersW.restype = ctypes.c_uint32

        dll.SCardConnectW.argtypes = [
            scard_ctx,
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.POINTER(scard_handle),
            ctypes.POINTER(wintypes.DWORD),
        ]
        dll.SCardConnectW.restype = ctypes.c_uint32

        dll.SCardDisconnect.argtypes = [scard_handle, wintypes.DWORD]
        dll.SCardDisconnect.restype = ctypes.c_uint32

        dll.SCardStatusW.argtypes = [
            scard_handle,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(ctypes.c_ubyte),
            ctypes.POINTER(wintypes.DWORD),
        ]
        dll.SCardStatusW.restype = ctypes.c_uint32

        dll.SCardTransmit.argtypes = [
            scard_handle,
            ctypes.POINTER(SCARD_IO_REQUEST),
            ctypes.POINTER(ctypes.c_ubyte),
            wintypes.DWORD,
            ctypes.POINTER(SCARD_IO_REQUEST),
            ctypes.POINTER(ctypes.c_ubyte),
            ctypes.POINTER(wintypes.DWORD),
        ]
        dll.SCardTransmit.restype = ctypes.c_uint32

    @property
    def available(self) -> bool:
        return self._winscard is not None

    def list_readers(self) -> list[str]:
        if not self._winscard:
            return []
        ctx = ctypes.c_size_t()
        rc = self._winscard.SCardEstablishContext(SCARD_SCOPE_USER, None, None, ctypes.byref(ctx))
        if rc != SCARD_S_SUCCESS:
            return []
        try:
            length = wintypes.DWORD(0)
            rc = self._winscard.SCardListReadersW(ctx, None, None, ctypes.byref(length))
            if rc == SCARD_E_NO_READERS_AVAILABLE or rc != SCARD_S_SUCCESS or length.value == 0:
                return []
            buf = ctypes.create_unicode_buffer(length.value)
            rc = self._winscard.SCardListReadersW(ctx, None, buf, ctypes.byref(length))
            if rc != SCARD_S_SUCCESS:
                return []
            raw = ctypes.wstring_at(buf, length.value)
            return [name for name in raw.split("\x00") if name]
        finally:
            self._winscard.SCardReleaseContext(ctx)

    def _connect_and_run(self, reader_name: str, fn):  # type: ignore[no-untyped-def]
        if not self._winscard:
            raise RuntimeError("winscard.dll is only available on Windows.")
        ctx = ctypes.c_size_t()
        rc = self._winscard.SCardEstablishContext(SCARD_SCOPE_USER, None, None, ctypes.byref(ctx))
        if rc != SCARD_S_SUCCESS:
            raise RuntimeError(f"SCardEstablishContext failed: 0x{rc:08X}")
        card = ctypes.c_size_t()
        proto = wintypes.DWORD(0)
        try:
            rc = self._winscard.SCardConnectW(
                ctx,
                reader_name,
                SCARD_SHARE_SHARED,
                SCARD_PROTOCOL_T0 | SCARD_PROTOCOL_T1,
                ctypes.byref(card),
                ctypes.byref(proto),
            )
            if rc != SCARD_S_SUCCESS:
                raise RuntimeError(f"SCardConnectW failed on '{reader_name}': 0x{rc:08X}")
            try:
                return fn(card, proto.value)
            finally:
                self._winscard.SCardDisconnect(card, SCARD_LEAVE_CARD)
        finally:
            self._winscard.SCardReleaseContext(ctx)

    def _transmit_raw(self, card: ctypes.c_size_t, proto: int, apdu: bytes) -> tuple[bytes, int, int]:
        assert self._winscard is not None
        pci = SCARD_PCI_T1 if proto == SCARD_PROTOCOL_T1 else SCARD_PCI_T0
        send_buf = (ctypes.c_ubyte * len(apdu))(*apdu)
        recv_buf = (ctypes.c_ubyte * 260)()
        recv_len = wintypes.DWORD(260)
        rc = self._winscard.SCardTransmit(
            card,
            ctypes.byref(pci),
            send_buf,
            len(apdu),
            None,
            recv_buf,
            ctypes.byref(recv_len),
        )
        if rc != SCARD_S_SUCCESS:
            raise RuntimeError(f"SCardTransmit failed: 0x{rc:08X}")
        out = bytes(recv_buf[: recv_len.value])
        if len(out) < 2:
            raise RuntimeError("Invalid short APDU response")
        data, sw1, sw2 = out[:-2], out[-2], out[-1]
        if sw1 == 0x61:
            # Handle T=0 GET RESPONSE automatically
            get_resp = bytes([0x00, 0xC0, 0x00, 0x00, sw2])
            return self._transmit_raw(card, proto, get_resp)
        return data, sw1, sw2

    def transmit_apdu(self, reader_name: str, apdu_hex: str) -> ApduResponse:
        apdu = bytes.fromhex(apdu_hex.replace(" ", ""))

        def _op(card: ctypes.c_size_t, proto: int) -> ApduResponse:
            data, sw1, sw2 = self._transmit_raw(card, proto, apdu)
            return ApduResponse(data_hex=data.hex().upper(), sw1=sw1, sw2=sw2, source=f"pcsc:{reader_name}")

        return self._connect_and_run(reader_name, _op)

    def read_sim_info(self, reader_name: str) -> PhysicalReaderInfo:
        info = PhysicalReaderInfo(reader_name=reader_name)
        try:
            def _op(card: ctypes.c_size_t, proto: int) -> PhysicalReaderInfo:
                assert self._winscard is not None
                reader_len = wintypes.DWORD(256)
                reader_buf = ctypes.create_unicode_buffer(256)
                state = wintypes.DWORD(0)
                active_proto = wintypes.DWORD(0)
                atr_buf = (ctypes.c_ubyte * 64)()
                atr_len = wintypes.DWORD(64)
                rc = self._winscard.SCardStatusW(
                    card,
                    reader_buf,
                    ctypes.byref(reader_len),
                    ctypes.byref(state),
                    ctypes.byref(active_proto),
                    atr_buf,
                    ctypes.byref(atr_len),
                )
                if rc == SCARD_S_SUCCESS:
                    info.card_present = True
                    info.atr_hex = bytes(atr_buf[: atr_len.value]).hex().upper()

                # Try GSM / USIM SELECT MF (3F00) -> EF_ICCID (2FE2)
                for cla in (0x00, 0xA0):
                    p2 = 0x04 if cla == 0x00 else 0x00
                    _, sw1, sw2 = self._transmit_raw(card, proto, bytes([cla, 0xA4, 0x00, p2, 0x02, 0x3F, 0x00]))
                    if sw1 != 0x90:
                        continue
                    _, sw1, sw2 = self._transmit_raw(card, proto, bytes([cla, 0xA4, 0x00, p2, 0x02, 0x2F, 0xE2]))
                    if sw1 == 0x90:
                        iccid_bytes, r1, _ = self._transmit_raw(card, proto, bytes([cla, 0xB0, 0x00, 0x00, 0x0A]))
                        if r1 == 0x90:
                            info.iccid = decode_iccid_bcd(iccid_bytes)

                    # Try DF_GSM (7F20) -> EF_IMSI (6F07)
                    _, sw1, _ = self._transmit_raw(card, proto, bytes([cla, 0xA4, 0x00, p2, 0x02, 0x7F, 0x20]))
                    if sw1 == 0x90:
                        _, sw1, _ = self._transmit_raw(card, proto, bytes([cla, 0xA4, 0x00, p2, 0x02, 0x6F, 0x07]))
                        if sw1 == 0x90:
                            imsi_bytes, r1, _ = self._transmit_raw(card, proto, bytes([cla, 0xB0, 0x00, 0x00, 0x09]))
                            if r1 == 0x90:
                                info.imsi = decode_imsi_bcd(imsi_bytes)
                                if len(info.imsi) >= 5:
                                    info.mcc_mnc = info.imsi[:5]
                    if info.iccid or info.imsi:
                        break
                return info

            return self._connect_and_run(reader_name, _op)
        except Exception as exc:
            info.error = str(exc)
            return info

    def scan_all(self) -> list[PhysicalReaderInfo]:
        return [self.read_sim_info(name) for name in self.list_readers()]
