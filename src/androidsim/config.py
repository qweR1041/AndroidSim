"""Configuration schema, persistence, and portable path resolution for AndroidSim."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config" / "default.json"
SIM_PROFILES_DIR = PROJECT_ROOT / "config" / "sim_profiles"


def _resolve_project_path(p: Path) -> Path:
    if not str(p):
        return Path("")
    if p.is_absolute():
        return p
    return (PROJECT_ROOT / p).resolve()


class HardwareConfig(BaseModel):
    ram_mb: int = 8192
    cores: int = 6
    vm_heap_mb: int = 576
    cache_partition_mb: int = 512
    screen_width: int = 720
    screen_height: int = 1600
    screen_dpi: int = 320
    gpu_mode: str = "host"
    gl_transport: str = "asg"
    accel_mode: str = "auto"
    data_partition_mb: int = 12288
    performance_tuning: bool = True
    boost_host_priority: bool = True


class LocaleConfig(BaseModel):
    timezone: str = "Asia/Shanghai"
    language: str = "zh"
    country: str = "CN"
    use_24_hour: bool = True
    auto_apply_on_boot: bool = True

    @property
    def locale_tag(self) -> str:
        return f"{self.language}-{self.country}"


class EnvironmentConfig(BaseModel):
    """Real-phone peripheral, camera, GPS location, and battery simulation settings."""

    virtual_camera: bool = True
    gps_enabled: bool = True
    location_city: str = "beijing"
    longitude: float = 116.3974
    latitude: float = 39.9093
    altitude: float = 44.0
    battery_level: int = Field(default=86, ge=5, le=100)
    battery_charging: bool = False
    show_soft_keyboard: bool = True


class SandboxConfig(BaseModel):
    isolated_avd_home: bool = True
    ephemeral_snapshot: bool = False
    wipe_data_on_start: bool = False
    disable_clipboard_sharing: bool = True
    disable_host_audio: bool = False
    disable_host_camera: bool = True
    bind_localhost_only: bool = True
    max_shared_file_mb: int = 512
    blocked_extensions: list[str] = Field(
        default_factory=lambda: [".exe", ".bat", ".cmd", ".ps1", ".vbs", ".msi", ".dll", ".scr"]
    )


class NetworkConfig(BaseModel):
    mode: Literal["direct_nat", "proxy_nat", "wifi_tap_bridge", "usb_wifi"] = "direct_nat"
    use_host_gateway: bool = True
    auto_detect_dns: bool = True
    auto_detect_proxy: bool = False
    disable_ipv6: bool = True
    auto_repair_captive_portal: bool = True
    custom_dns_servers: list[str] = Field(default_factory=lambda: ["223.5.5.5", "119.29.29.29", "8.8.8.8"])
    http_proxy: str = ""
    wifi_tap_interface: str = "AndroidSimTAP"
    usb_wifi_vid_pid: str = ""
    speed: str = "5g"
    delay: str = "none"


class SimConfig(BaseModel):
    mode: Literal["virtual", "physical", "hybrid"] = "hybrid"
    default_profile: str = "china_mobile"
    auto_sync_physical_pcsc: bool = True
    physical_poll_interval_sec: float = 3.0


class ApiConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8765
    api_token: str = ""


class AndroidSimConfig(BaseModel):
    avd_name: str = "AndroidSim_Phone"
    target_serial: str = ""
    system_image: str = "system-images;android-34;google_apis;x86_64"
    device_profile: str = "pixel_6"
    sdk_root: Path = PROJECT_ROOT / "sdk"
    runtime_home: Path = PROJECT_ROOT / "runtime"
    adb_path: str = ""
    shared_dir: Path = PROJECT_ROOT / "shared"
    android_shared_dir: str = "/sdcard/AndroidSimShared"
    console_port: int = 5554
    adb_port: int = 5555
    hardware: HardwareConfig = Field(default_factory=HardwareConfig)
    locale: LocaleConfig = Field(default_factory=LocaleConfig)
    environment: EnvironmentConfig = Field(default_factory=EnvironmentConfig)
    sandbox: SandboxConfig = Field(default_factory=SandboxConfig)
    network: NetworkConfig = Field(default_factory=NetworkConfig)
    sim: SimConfig = Field(default_factory=SimConfig)
    api: ApiConfig = Field(default_factory=ApiConfig)

    def model_post_init(self, __context: Any) -> None:
        self.sdk_root = _resolve_project_path(self.sdk_root)
        self.runtime_home = _resolve_project_path(self.runtime_home)
        self.shared_dir = _resolve_project_path(self.shared_dir)

    @property
    def device_serial(self) -> str:
        if self.target_serial.strip():
            return self.target_serial.strip()
        return f"emulator-{self.console_port}"

    @property
    def avd_home(self) -> Path:
        return self.runtime_home / "avd"

    @property
    def emulator_home(self) -> Path:
        return self.runtime_home / "emulator_home"

    def resolve_adb(self) -> Path:
        """Return an existing adb executable path from SDK, config, PATH, or sibling platform-tools."""
        sdk_adb = self.sdk_root / "platform-tools" / "adb.exe"
        if sdk_adb.exists():
            return sdk_adb
        if self.adb_path.strip():
            custom = _resolve_project_path(Path(self.adb_path.strip()))
            if custom.exists():
                return custom
        which_adb = shutil.which("adb")
        if which_adb:
            return Path(which_adb)
        env_sdk = os.environ.get("ANDROID_SDK_ROOT") or os.environ.get("ANDROID_HOME")
        if env_sdk:
            candidate = Path(env_sdk) / "platform-tools" / "adb.exe"
            if candidate.exists():
                return candidate
        sibling = PROJECT_ROOT.parent / "platform-tools" / "adb.exe"
        if sibling.exists():
            return sibling
        return Path("adb")

    def resolve_emulator(self) -> Path:
        """Return the AOSP emulator.exe path under sdk_root or ANDROID_SDK_ROOT."""
        emu = self.sdk_root / "emulator" / "emulator.exe"
        if emu.exists():
            return emu
        env_sdk = os.environ.get("ANDROID_SDK_ROOT") or os.environ.get("ANDROID_HOME")
        if env_sdk:
            candidate = Path(env_sdk) / "emulator" / "emulator.exe"
            if candidate.exists():
                return candidate
        return Path("emulator")


def load_config(path: str | Path | None = None) -> AndroidSimConfig:
    """Load configuration from JSON file or return defaults."""
    target = Path(path) if path else DEFAULT_CONFIG_PATH
    if target.exists():
        data = json.loads(target.read_text(encoding="utf-8"))
        return AndroidSimConfig.model_validate(data)
    return AndroidSimConfig()


def _relativize_if_under_root(p_str: str) -> str:
    if not p_str:
        return ""
    try:
        rel = Path(p_str).resolve().relative_to(PROJECT_ROOT.resolve())
        return rel.as_posix()
    except ValueError:
        return p_str


def save_config(config: AndroidSimConfig, path: str | Path | None = None) -> Path:
    """Persist configuration back to JSON file (preserving portable relative paths under PROJECT_ROOT)."""
    target = Path(path) if path else DEFAULT_CONFIG_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = config.model_dump(mode="json")
    for key in ("sdk_root", "runtime_home", "shared_dir"):
        if isinstance(payload.get(key), str):
            payload[key] = _relativize_if_under_root(payload[key])
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return target
