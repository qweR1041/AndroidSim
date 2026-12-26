"""Sandbox isolation policies and host-path guardrails."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .adb import AdbClient
from .config import AndroidSimConfig


class SandboxViolationError(ValueError):
    """Raised when an operation attempts to escape the designated sandbox boundary."""


@dataclass
class SandboxStatus:
    isolated_avd_home: bool
    avd_home: str
    emulator_home: str
    shared_dir: str
    bind_localhost_only: bool
    clipboard_isolated: bool
    audio_isolated: bool
    camera_isolated: bool
    ephemeral_snapshot: bool


class SandboxEnforcer:
    """Enforces host-guest sandbox isolation at launch and runtime."""

    def __init__(self, config: AndroidSimConfig) -> None:
        self.config = config
        self.sb = config.sandbox

    def prepare_isolated_directories(self) -> None:
        """Create isolated runtime directories so host %USERPROFILE%\\.android is untouched."""
        if self.sb.isolated_avd_home:
            self.config.runtime_home.mkdir(parents=True, exist_ok=True)
            self.config.avd_home.mkdir(parents=True, exist_ok=True)
            self.config.emulator_home.mkdir(parents=True, exist_ok=True)
        self.config.shared_dir.mkdir(parents=True, exist_ok=True)

    def build_isolated_env(self, base_env: dict[str, str] | None = None) -> dict[str, str]:
        """Return environment variables isolating AVD/emulator state inside runtime_home."""
        env = dict(base_env or os.environ)
        env["ANDROID_SDK_ROOT"] = str(self.config.sdk_root)
        env["ANDROID_HOME"] = str(self.config.sdk_root)
        if self.sb.isolated_avd_home:
            env["ANDROID_EMULATOR_HOME"] = str(self.config.emulator_home)
            env["ANDROID_AVD_HOME"] = str(self.config.avd_home)
            env["ANDROID_USER_HOME"] = str(self.config.emulator_home)
        if self.sb.bind_localhost_only:
            env["ANDROID_ADB_SERVER_ADDRESS"] = "127.0.0.1"
        return env

    def build_emulator_flags(self) -> list[str]:
        """Return QEMU2/Emulator CLI flags enforcing sandbox isolation."""
        flags: list[str] = []
        if self.sb.wipe_data_on_start:
            flags.append("-wipe-data")
        elif self.sb.ephemeral_snapshot:
            flags.extend(["-no-snapshot-save"])

        if self.sb.disable_host_audio:
            flags.append("-no-audio")

        if self.sb.disable_host_camera:
            # Keep host physical webcam strictly isolated while still exposing emulated Camera2 HAL
            # so QR-scan / camera-checking Android apps do not crash on missing camera features.
            if self.config.environment.virtual_camera:
                flags.extend(["-camera-back", "virtualscene", "-camera-front", "emulated"])
            else:
                flags.extend(["-camera-back", "none", "-camera-front", "none"])

        # Use -port (not -ports) so adb auto-discovers emulator-<port> on localhost
        flags.extend(["-port", str(self.config.console_port)])
        return flags

    def apply_runtime_isolation(self, adb: AdbClient) -> dict[str, bool]:
        """Apply Android-side sandbox restrictions after boot."""
        results: dict[str, bool] = {}
        if self.sb.disable_clipboard_sharing:
            # Disable host clipboard sync where supported and clear existing clipboard
            r1 = adb.shell("service call clipboard 1")
            results["clipboard_cleared"] = r1.ok
        # Ensure external storage shared folder exists inside sandbox
        r2 = adb.shell(f"mkdir -p {self.config.android_shared_dir}")
        results["android_shared_dir_ready"] = r2.ok
        return results

    def validate_shared_path(self, relative_path: str, *, check_extension: bool = True) -> Path:
        """Ensure a relative path stays strictly inside shared_dir and obeys extension/size policies."""
        if not relative_path or relative_path.strip() in {".", ".."}:
            raise SandboxViolationError("Empty or invalid relative path.")
        if Path(relative_path).is_absolute() or ":" in relative_path:
            raise SandboxViolationError(f"Absolute paths or drive letters are forbidden: {relative_path}")

        root = self.config.shared_dir.resolve()
        candidate = (root / relative_path).resolve()
        try:
            candidate.relative_to(root)
        except ValueError as exc:
            raise SandboxViolationError(f"Path traversal blocked: {relative_path}") from exc

        if check_extension:
            suffix = candidate.suffix.lower()
            blocked = {ext.lower() for ext in self.sb.blocked_extensions}
            if suffix in blocked:
                raise SandboxViolationError(f"Blocked file extension for sandbox safety: {suffix}")

        return candidate

    def validate_file_size(self, file_path: Path) -> None:
        max_bytes = self.sb.max_shared_file_mb * 1024 * 1024
        if file_path.exists() and file_path.stat().st_size > max_bytes:
            raise SandboxViolationError(
                f"File exceeds sandbox limit ({self.sb.max_shared_file_mb} MB): {file_path.name}"
            )

    def status(self) -> SandboxStatus:
        return SandboxStatus(
            isolated_avd_home=self.sb.isolated_avd_home,
            avd_home=str(self.config.avd_home),
            emulator_home=str(self.config.emulator_home),
            shared_dir=str(self.config.shared_dir),
            bind_localhost_only=self.sb.bind_localhost_only,
            clipboard_isolated=self.sb.disable_clipboard_sharing,
            audio_isolated=self.sb.disable_host_audio,
            camera_isolated=self.sb.disable_host_camera,
            ephemeral_snapshot=self.sb.ephemeral_snapshot,
        )
