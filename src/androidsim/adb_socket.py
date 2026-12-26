"""Direct ADB daemon TCP socket client (zero subprocess overhead) and persistent shell input."""

from __future__ import annotations

import socket
import struct
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path


@dataclass
class FramebufferFrame:
    pixels: bytes
    width: int
    height: int
    bpp: int
    red_offset: int
    blue_offset: int


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray(n)
    view = memoryview(buf)
    got = 0
    while got < n:
        chunk = sock.recv_into(view[got:], n - got)
        if chunk == 0:
            raise ConnectionError(f"Unexpected EOF from ADB socket ({got}/{n} bytes)")
        got += chunk
    return bytes(buf)


def _recv_all(sock: socket.socket) -> bytes:
    chunks: list[bytes] = []
    while True:
        data = sock.recv(65536)
        if not data:
            break
        chunks.append(data)
    return b"".join(chunks)


def parse_framebuffer_header(header_bytes: bytes) -> tuple[int, int, int, int, int, int, int]:
    """Parse ADB `framebuffer:` header (v1=52B, v2=56B). Returns (version, bpp, size, w, h, r_off, b_off)."""
    if len(header_bytes) < 52:
        raise ValueError("Framebuffer header too short")
    version = struct.unpack_from("<I", header_bytes, 0)[0]
    if version == 2:
        if len(header_bytes) < 56:
            raise ValueError("Framebuffer v2 header requires 56 bytes")
        (
            _ver,
            bpp,
            _color_space,
            size,
            width,
            height,
            red_offset,
            _red_len,
            blue_offset,
            _blue_len,
            _green_offset,
            _green_len,
            _alpha_offset,
            _alpha_len,
        ) = struct.unpack_from("<14I", header_bytes, 0)
        return version, bpp, size, width, height, red_offset, blue_offset
    if version == 1:
        (
            _ver,
            bpp,
            size,
            width,
            height,
            red_offset,
            _red_len,
            blue_offset,
            _blue_len,
            _green_offset,
            _green_len,
            _alpha_offset,
            _alpha_len,
        ) = struct.unpack_from("<13I", header_bytes, 0)
        return version, bpp, size, width, height, red_offset, blue_offset
    raise ValueError(f"Unsupported ADB framebuffer version: {version}")


class AdbSocketClient:
    """Speaks the ADB server TCP protocol (`127.0.0.1:5037`) directly without spawning adb.exe."""

    def __init__(self, serial: str = "emulator-5554", host: str = "127.0.0.1", port: int = 5037) -> None:
        self.serial = serial
        self.host = host
        self.port = port

    @staticmethod
    def _send_cmd(sock: socket.socket, cmd: str) -> None:
        payload = cmd.encode("utf-8")
        sock.sendall(f"{len(payload):04x}".encode("ascii") + payload)
        status = _recv_exact(sock, 4)
        if status != b"OKAY":
            msg = ""
            if status == b"FAIL":
                try:
                    msg_len = int(_recv_exact(sock, 4).decode("ascii"), 16)
                    msg = _recv_exact(sock, msg_len).decode("utf-8", errors="replace")
                except Exception:
                    pass
            raise RuntimeError(f"ADB command '{cmd}' failed: {status!r} {msg}")

    def _open_transport(self, timeout: float = 4.0) -> socket.socket:
        sock = socket.create_connection((self.host, self.port), timeout=timeout)
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self._send_cmd(sock, f"host:transport:{self.serial}")
            return sock
        except Exception:
            sock.close()
            raise

    def capture_framebuffer(self, timeout: float = 4.0) -> FramebufferFrame:
        """Capture one raw screen frame via ADB's native `framebuffer:` service."""
        with self._open_transport(timeout=timeout) as sock:
            self._send_cmd(sock, "framebuffer:")
            ver_bytes = _recv_exact(sock, 4)
            version = struct.unpack("<I", ver_bytes)[0]
            rest_len = 52 if version == 2 else 48
            header = ver_bytes + _recv_exact(sock, rest_len)
            _, bpp, size, w, h, r_off, b_off = parse_framebuffer_header(header)
            if w <= 0 or h <= 0 or size <= 0 or size > 64 * 1024 * 1024:
                raise ValueError(f"Invalid framebuffer geometry: {w}x{h} size={size}")
            # Send 1-byte trigger for older daemons if needed; modern adbd streams immediately,
            # so simply read exact `size` bytes directly.
            pixels = _recv_exact(sock, size)
            return FramebufferFrame(
                pixels=pixels,
                width=w,
                height=h,
                bpp=bpp,
                red_offset=r_off,
                blue_offset=b_off,
            )

    def exec_screencap(self, timeout: float = 4.0) -> bytes:
        """Stream raw `exec:screencap` over ADB socket with zero adb.exe process creation."""
        with self._open_transport(timeout=timeout) as sock:
            self._send_cmd(sock, "exec:screencap")
            return _recv_all(sock)

    def ping_online(self, timeout: float = 1.0) -> bool:
        try:
            with self._open_transport(timeout=timeout):
                return True
        except Exception:
            return False


class PersistentAdbShell:
    """Keeps a single persistent `adb shell` process open for <10ms touch/swipe/key input."""

    def __init__(self, adb_path: Path | str, serial: str = "emulator-5554") -> None:
        self.adb_path = str(adb_path)
        self.serial = serial
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None

    def _ensure_open(self) -> subprocess.Popen[bytes]:
        if self._proc is None or self._proc.poll() is not None:
            self._proc = subprocess.Popen(
                [self.adb_path, "-s", self.serial, "shell"],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        return self._proc

    def send(self, shell_command: str) -> None:
        line = (shell_command.strip() + "\n").encode("utf-8")
        with self._lock:
            for attempt in range(2):
                proc = self._ensure_open()
                try:
                    assert proc.stdin is not None
                    proc.stdin.write(line)
                    proc.stdin.flush()
                    return
                except OSError:
                    self.close_unlocked()
                    if attempt == 1:
                        raise

    def close_unlocked(self) -> None:
        if self._proc is not None:
            try:
                if self._proc.stdin:
                    self._proc.stdin.close()
                self._proc.terminate()
            except OSError:
                pass
            self._proc = None

    def close(self) -> None:
        with self._lock:
            self.close_unlocked()
