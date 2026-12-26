"""ADB command wrapper with safe POSIX quoting, root state caching, batched shell, and binary output."""

from __future__ import annotations

import asyncio
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence


def posix_quote(value: str) -> str:
    """Safely single-quote a string for Android's POSIX `/system/bin/sh` (prevents `$` / backtick expansion)."""
    return "'" + value.replace("'", "'\"'\"'") + "'"


@dataclass
class AdbResult:
    returncode: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.returncode == 0


class AdbError(RuntimeError):
    """Raised when an ADB command fails."""


class AdbClient:
    """Thin, deterministic wrapper around Android Debug Bridge (`adb.exe`)."""

    def __init__(self, adb_path: Path | str, serial: str = "emulator-5554") -> None:
        self.adb_path = str(adb_path)
        self._serial = serial
        self._root_cache: dict[str, bool] = {}

    @property
    def serial(self) -> str:
        return self._serial

    @serial.setter
    def serial(self, value: str) -> None:
        self._serial = value

    @property
    def is_emulator(self) -> bool:
        return self._serial.startswith("emulator-")

    @property
    def console_port(self) -> int | None:
        m = re.match(r"^emulator-(\d+)$", self._serial)
        return int(m.group(1)) if m else None

    def _base_cmd(self, include_serial: bool = True) -> list[str]:
        cmd = [self.adb_path]
        if include_serial and self._serial:
            cmd.extend(["-s", self._serial])
        return cmd

    def run(
        self,
        args: Sequence[str],
        *,
        include_serial: bool = True,
        timeout: float = 30.0,
        check: bool = False,
    ) -> AdbResult:
        cmd = self._base_cmd(include_serial=include_serial) + list(args)
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        res = AdbResult(proc.returncode, proc.stdout.strip(), proc.stderr.strip())
        if check and not res.ok:
            raise AdbError(f"ADB failed ({res.returncode}): {' '.join(cmd)} -> {res.stderr or res.stdout}")
        return res

    def run_bytes(
        self,
        args: Sequence[str],
        *,
        include_serial: bool = True,
        timeout: float = 30.0,
    ) -> bytes:
        cmd = self._base_cmd(include_serial=include_serial) + list(args)
        proc = subprocess.run(
            cmd,
            capture_output=True,
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", errors="replace").strip()
            raise AdbError(f"ADB binary command failed ({proc.returncode}): {err}")
        return proc.stdout

    async def arun(
        self,
        args: Sequence[str],
        *,
        include_serial: bool = True,
        timeout: float = 30.0,
        check: bool = False,
    ) -> AdbResult:
        return await asyncio.to_thread(
            self.run, args, include_serial=include_serial, timeout=timeout, check=check
        )

    def shell(self, command: str, *, timeout: float = 30.0, check: bool = False) -> AdbResult:
        return self.run(["shell", command], timeout=timeout, check=check)

    def shell_batch(self, commands: Sequence[str], *, timeout: float = 30.0) -> AdbResult:
        """Execute multiple shell statements in a single ADB roundtrip to avoid process spawn overhead."""
        cleaned = [c.strip() for c in commands if c and c.strip()]
        if not cleaned:
            return AdbResult(0, "", "")
        script = "; ".join(cleaned)
        return self.shell(script, timeout=timeout, check=False)

    def exec_out_bytes(self, args: Sequence[str], *, timeout: float = 30.0) -> bytes:
        return self.run_bytes(["exec-out", *args], timeout=timeout)

    def is_online(self) -> bool:
        res = self.run(["get-state"], timeout=5.0)
        return res.ok and res.stdout == "device"

    def wait_until_online(self, timeout: float = 8.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.is_online():
                return True
            time.sleep(0.25)
        return False

    def is_boot_completed(self) -> bool:
        if not self.is_online():
            return False
        res = self.shell("getprop sys.boot_completed", timeout=5.0)
        return res.ok and res.stdout.strip() == "1"

    def get_screen_size(self, default: tuple[int, int] = (720, 1600)) -> tuple[int, int]:
        """Query live physical/override screen resolution (`wm size`) taking orientation if needed."""
        res = self.shell("wm size", timeout=5.0)
        if res.ok and res.stdout:
            matches = re.findall(r"(\d+)x(\d+)", res.stdout)
            if matches:
                w, h = int(matches[-1][0]), int(matches[-1][1])
                if w > 0 and h > 0:
                    return w, h
        return default

    def try_root(self) -> bool:
        """Attempt `adb root` once per serial, waiting for `adbd` reconnect if it restarts."""
        if self._serial in self._root_cache:
            return self._root_cache[self._serial]

        res = self.run(["root"], timeout=10.0)
        combined = (res.stdout + " " + res.stderr).lower()
        if not res.ok or "cannot run as root" in combined or "unable to connect" in combined:
            self._root_cache[self._serial] = False
            return False

        if "restarting adbd as root" in combined:
            self.run(["wait-for-device"], timeout=8.0)
            self.wait_until_online(timeout=5.0)

        self._root_cache[self._serial] = True
        return True

    def clear_root_cache(self) -> None:
        self._root_cache.pop(self._serial, None)

    def emu(self, command: str, *, timeout: float = 10.0) -> AdbResult:
        return self.run(["emu", *command.split()], timeout=timeout)

    def push(self, local_path: Path | str, remote_path: str, *, timeout: float = 120.0) -> AdbResult:
        return self.run(["push", str(local_path), remote_path], timeout=timeout, check=True)

    def pull(self, remote_path: str, local_path: Path | str, *, timeout: float = 120.0) -> AdbResult:
        Path(local_path).parent.mkdir(parents=True, exist_ok=True)
        return self.run(["pull", remote_path, str(local_path)], timeout=timeout, check=True)

    def devices(self) -> list[dict[str, str]]:
        res = self.run(["devices", "-l"], include_serial=False, timeout=10.0)
        items: list[dict[str, str]] = []
        for line in res.stdout.splitlines()[1:]:
            line = line.strip()
            if not line:
                continue
            parts = line.split()
            items.append({"serial": parts[0], "state": parts[1] if len(parts) > 1 else "unknown", "raw": line})
        return items
