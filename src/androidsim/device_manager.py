"""System image management, device hardware presets, multi-AVD lifecycle, and ADB device switching."""

from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable

from .adb import AdbClient
from .config import AndroidSimConfig, save_config
from .sandbox import SandboxEnforcer


@dataclass(frozen=True)
class SystemImageSpec:
    package_id: str
    api_level: int
    android_version: str
    tag_id: str
    abi: str
    display_name: str
    has_play_store: bool
    supports_32bit_arm: bool
    description: str

    def to_dict(self, installed: bool = False) -> dict[str, Any]:
        d = asdict(self)
        d["installed"] = installed
        return d


@dataclass(frozen=True)
class DevicePreset:
    preset_id: str
    display_name: str
    avd_device: str
    width: int
    height: int
    dpi: int
    ram_mb: int
    cores: int
    vm_heap_mb: int
    description: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class LocationPreset:
    city_id: str
    display_name: str
    longitude: float
    latitude: float
    altitude: float = 45.0


SYSTEM_IMAGE_CATALOG: list[SystemImageSpec] = [
    SystemImageSpec(
        package_id="system-images;android-35;google_apis_playstore;x86_64",
        api_level=35,
        android_version="Android 15",
        tag_id="google_apis_playstore",
        abi="x86_64",
        display_name="Android 15 (Google Play 官方正式版 · 推荐)",
        has_play_store=True,
        supports_32bit_arm=False,
        description="Google 正式签名 user/release-keys 镜像，内置 Play 商店与完整 GMS，最接近现代真机环境",
    ),
    SystemImageSpec(
        package_id="system-images;android-34;google_apis_playstore;x86_64",
        api_level=34,
        android_version="Android 14",
        tag_id="google_apis_playstore",
        abi="x86_64",
        display_name="Android 14 (Google Play 官方正式版 · 主流稳定)",
        has_play_store=True,
        supports_32bit_arm=False,
        description="主流稳定 Android 14 正式签名 user 镜像，内置 Play 服务与 ARM64 转译，App 兼容性极佳",
    ),
    SystemImageSpec(
        package_id="system-images;android-34;google_apis;x86_64",
        api_level=34,
        android_version="Android 14",
        tag_id="google_apis",
        abi="x86_64",
        display_name="Android 14 (Google APIs 开发者版 · 支持Root调试)",
        has_play_store=False,
        supports_32bit_arm=False,
        description="支持 adb root 深度属性调优与系统级自动化测试，适合开发与 Agent 调试",
    ),
    SystemImageSpec(
        package_id="system-images;android-33;google_apis_playstore;x86_64",
        api_level=33,
        android_version="Android 13",
        tag_id="google_apis_playstore",
        abi="x86_64",
        display_name="Android 13 (Google Play 官方正式版)",
        has_play_store=True,
        supports_32bit_arm=False,
        description="经典高兼容 Android 13 正式签名镜像，对部分未适配高版本权限的国产 App 更友好",
    ),
    SystemImageSpec(
        package_id="system-images;android-31;google_apis_playstore;x86_64",
        api_level=31,
        android_version="Android 12",
        tag_id="google_apis_playstore",
        abi="x86_64",
        display_name="Android 12 (Google Play 正式版 · 兼容32位+64位老App)",
        has_play_store=True,
        supports_32bit_arm=True,
        description="同时支持 32 位 armeabi-v7a 与 64 位 arm64-v8a 转译，解决仅 32 位老旧 APK 在新系统无法安装的问题",
    ),
    SystemImageSpec(
        package_id="system-images;android-34;default;x86_64",
        api_level=34,
        android_version="Android 14",
        tag_id="default",
        abi="x86_64",
        display_name="Android 14 (纯净 AOSP 极速轻量版)",
        has_play_store=False,
        supports_32bit_arm=False,
        description="无 Google 后台服务驻留，内存占用最低、冷启动与运行速度最快",
    ),
]

DEVICE_PRESETS: dict[str, DevicePreset] = {
    "flagship_smooth": DevicePreset(
        preset_id="flagship_smooth",
        display_name="极速流畅旗舰 (720×1600 · 8GB/6核 · 推荐)",
        avd_device="pixel_6",
        width=720,
        height=1600,
        dpi=320,
        ram_mb=8192,
        cores=6,
        vm_heap_mb=576,
        description="平衡真机 20:9 全面屏比例与最低 GPU 像素负载，流畅度最高",
    ),
    "xiaomi_14": DevicePreset(
        preset_id="xiaomi_14",
        display_name="国产主流旗舰 1080P (1080×2400 · 440dpi · 8GB/6核)",
        avd_device="pixel_6",
        width=1080,
        height=2400,
        dpi=440,
        ram_mb=8192,
        cores=6,
        vm_heap_mb=576,
        description="主流国产旗舰 1080P 分辨率与 440 DPI 布局，UI 排版与真机完全一致",
    ),
    "pixel_8_pro": DevicePreset(
        preset_id="pixel_8_pro",
        display_name="Pixel 8 Pro 旗舰规格 (1080×2400 · 420dpi · 8GB/6核)",
        avd_device="pixel_6",
        width=1080,
        height=2400,
        dpi=420,
        ram_mb=8192,
        cores=6,
        vm_heap_mb=576,
        description="Google 原生大屏旗舰显示比例与内存配额",
    ),
    "galaxy_s24": DevicePreset(
        preset_id="galaxy_s24",
        display_name="Galaxy S24 标准旗舰 (1080×2340 · 420dpi · 8GB/6核)",
        avd_device="pixel_6",
        width=1080,
        height=2340,
        dpi=420,
        ram_mb=8192,
        cores=6,
        vm_heap_mb=576,
        description="19.5:9 紧凑旗舰屏幕比例",
    ),
    "compact_light": DevicePreset(
        preset_id="compact_light",
        display_name="轻量省资源手机 (720×1280 · 280dpi · 4GB/4核)",
        avd_device="pixel_5",
        width=720,
        height=1280,
        dpi=280,
        ram_mb=4096,
        cores=4,
        vm_heap_mb=384,
        description="16:9 轻量尺寸，占用宿主机内存与显存最小，适合后台挂机",
    ),
    "tablet_pad": DevicePreset(
        preset_id="tablet_pad",
        display_name="高清安卓平板 (1600×2560 · 320dpi · 8GB/6核)",
        avd_device="pixel_6",
        width=1600,
        height=2560,
        dpi=320,
        ram_mb=8192,
        cores=6,
        vm_heap_mb=576,
        description="16:10 平板大屏比例，适合横竖屏大屏应用与平板模式测试",
    ),
}

LOCATION_PRESETS: dict[str, LocationPreset] = {
    "beijing": LocationPreset("beijing", "北京 (东城区天安门广场附近)", 116.3974, 39.9093, 44.0),
    "shanghai": LocationPreset("shanghai", "上海 (黄浦区人民广场附近)", 121.4737, 31.2304, 12.0),
    "guangzhou": LocationPreset("guangzhou", "广州 (天河区珠江新城)", 113.3245, 23.1291, 21.0),
    "shenzhen": LocationPreset("shenzhen", "深圳 (南山区科技园)", 113.9447, 22.5407, 18.0),
    "hangzhou": LocationPreset("hangzhou", "杭州 (西湖区武林广场)", 120.1614, 30.2741, 19.0),
    "chengdu": LocationPreset("chengdu", "成都 (锦江区天府广场)", 104.0657, 30.6574, 500.0),
}

_TAG_DISPLAY_MAP = {
    "google_apis_playstore": "Google Play",
    "google_apis": "Google APIs",
    "default": "Default Android System Image",
}


def parse_system_image_id(package_id: str) -> tuple[str, str, str]:
    """Parse `system-images;android-34;google_apis_playstore;x86_64` -> `('android-34', 'google_apis_playstore', 'x86_64')`."""
    parts = [p.strip() for p in package_id.split(";") if p.strip()]
    if len(parts) != 4 or parts[0] != "system-images":
        raise ValueError(f"非法系统镜像 ID 格式: {package_id}")
    return parts[1], parts[2], parts[3]


class DeviceAndSystemManager:
    """Manages Android OS images, AVD instances, hardware presets, and physical/virtual ADB switching."""

    def __init__(self, config: AndroidSimConfig, adb: AdbClient, sandbox: SandboxEnforcer) -> None:
        self.config = config
        self.adb = adb
        self.sandbox = sandbox

    # ------------------------------------------------------------------
    # System Image Discovery & Installation
    # ------------------------------------------------------------------
    def system_image_rel_dir(self, package_id: str) -> str:
        api_dir, tag_id, abi = parse_system_image_id(package_id)
        return f"system-images\\{api_dir}\\{tag_id}\\{abi}\\"

    def is_system_image_installed(self, package_id: str) -> bool:
        try:
            api_dir, tag_id, abi = parse_system_image_id(package_id)
        except ValueError:
            return False
        img_dir = self.config.sdk_root / "system-images" / api_dir / tag_id / abi
        return (img_dir / "system.img").is_file() or (img_dir / "source.properties").is_file()

    def list_installed_system_images(self) -> list[str]:
        base = self.config.sdk_root / "system-images"
        if not base.is_dir():
            return []
        found: list[str] = []
        for api_dir in sorted(base.iterdir()):
            if not api_dir.is_dir():
                continue
            for tag_dir in sorted(api_dir.iterdir()):
                if not tag_dir.is_dir():
                    continue
                for abi_dir in sorted(tag_dir.iterdir()):
                    if abi_dir.is_dir() and (
                        (abi_dir / "system.img").is_file() or (abi_dir / "source.properties").is_file()
                    ):
                        found.append(f"system-images;{api_dir.name};{tag_dir.name};{abi_dir.name}")
        return found

    def list_system_images(self) -> list[dict[str, Any]]:
        installed_set = set(self.list_installed_system_images())
        catalog_ids = {spec.package_id for spec in SYSTEM_IMAGE_CATALOG}
        result = [spec.to_dict(installed=(spec.package_id in installed_set)) for spec in SYSTEM_IMAGE_CATALOG]

        # Append any custom locally installed SDK images not in the curated catalog
        for pkg_id in sorted(installed_set - catalog_ids):
            api_s, tag_id, abi = parse_system_image_id(pkg_id)
            api_num = int(re.sub(r"\D", "", api_s) or "34")
            result.append(
                SystemImageSpec(
                    package_id=pkg_id,
                    api_level=api_num,
                    android_version=api_s,
                    tag_id=tag_id,
                    abi=abi,
                    display_name=f"{api_s} ({tag_id} / {abi})",
                    has_play_store=("playstore" in tag_id),
                    supports_32bit_arm=(api_num <= 31),
                    description="本地已安装的 SDK 系统镜像",
                ).to_dict(installed=True)
            )
        return result

    def install_system_image(
        self,
        package_id: str,
        *,
        on_output: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        """Download and install an official Google Android system image + matching platform via sdkmanager."""
        api_dir, _tag, _abi = parse_system_image_id(package_id)
        sdkmanager = self.config.sdk_root / "cmdline-tools" / "latest" / "bin" / "sdkmanager.bat"
        if not sdkmanager.is_file():
            raise FileNotFoundError(f"未找到 sdkmanager.bat: {sdkmanager}（请先运行 scripts/setup_sdk.ps1）")

        platform_pkg = f"platforms;{api_dir}"
        env = self.sandbox.build_isolated_env()
        cmd = [
            str(sdkmanager),
            f"--sdk_root={self.config.sdk_root}",
            platform_pkg,
            package_id,
        ]
        proc = subprocess.Popen(
            cmd,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        assert proc.stdin is not None
        assert proc.stdout is not None
        try:
            proc.stdin.write("y\n" * 20)
            proc.stdin.flush()
            proc.stdin.close()
        except OSError:
            pass

        tail: list[str] = []
        for raw_line in proc.stdout:
            line = raw_line.strip()
            if line:
                tail.append(line)
                if len(tail) > 30:
                    tail.pop(0)
                if on_output:
                    on_output(line)
        rc = proc.wait()
        if rc != 0 or not self.is_system_image_installed(package_id):
            raise RuntimeError(f"系统镜像安装失败 (code={rc}):\n" + "\n".join(tail[-12:]))
        return {"installed": True, "package_id": package_id, "platform": platform_pkg}

    # ------------------------------------------------------------------
    # Presets & Multi-AVD Management
    # ------------------------------------------------------------------
    @staticmethod
    def list_device_presets() -> list[dict[str, Any]]:
        return [preset.to_dict() for preset in DEVICE_PRESETS.values()]

    @staticmethod
    def list_location_presets() -> list[dict[str, Any]]:
        return [asdict(loc) for loc in LOCATION_PRESETS.values()]

    def list_avds(self) -> list[dict[str, Any]]:
        self.config.avd_home.mkdir(parents=True, exist_ok=True)
        avds: list[dict[str, Any]] = []
        for ini_path in sorted(self.config.avd_home.glob("*.ini")):
            name = ini_path.stem
            avd_dir = self.config.avd_home / f"{name}.avd"
            cfg_file = avd_dir / "config.ini"
            kv: dict[str, str] = {}
            if cfg_file.is_file():
                for ln in cfg_file.read_text(encoding="utf-8", errors="replace").splitlines():
                    if "=" in ln:
                        k, v = ln.split("=", 1)
                        kv[k.strip()] = v.strip()
            sysdir = kv.get("image.sysdir.1", "").strip("\\/").replace("/", "\\")
            parts = sysdir.split("\\")
            pkg_id = f"system-images;{parts[1]};{parts[2]};{parts[3]}" if len(parts) >= 4 else ""
            avds.append(
                {
                    "name": name,
                    "active": (name == self.config.avd_name),
                    "system_image": pkg_id,
                    "tag_id": kv.get("tag.id", ""),
                    "play_store": kv.get("PlayStore.enabled", "no") == "yes",
                    "width": int(kv.get("hw.lcd.width", "0") or 0),
                    "height": int(kv.get("hw.lcd.height", "0") or 0),
                    "dpi": int(kv.get("hw.lcd.density", "0") or 0),
                    "ram_mb": int(kv.get("hw.ramSize", "0") or 0),
                    "cores": int(kv.get("hw.cpu.ncore", "0") or 0),
                    "path": str(avd_dir),
                }
            )
        return avds

    def apply_preset_to_config(self, preset_id: str, *, persist: bool = True) -> dict[str, Any]:
        if preset_id not in DEVICE_PRESETS:
            raise KeyError(f"未知机型预设: {preset_id}")
        preset = DEVICE_PRESETS[preset_id]
        self.config.device_profile = preset.avd_device
        self.config.hardware.screen_width = preset.width
        self.config.hardware.screen_height = preset.height
        self.config.hardware.screen_dpi = preset.dpi
        self.config.hardware.ram_mb = preset.ram_mb
        self.config.hardware.cores = preset.cores
        self.config.hardware.vm_heap_mb = preset.vm_heap_mb
        if persist:
            save_config(self.config)
        return preset.to_dict()

    def create_avd(
        self,
        avd_name: str,
        system_image: str,
        *,
        preset_id: str | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        """Create a new isolated AVD instance using `avdmanager` (or pure-Python fallback if needed)."""
        if not re.match(r"^[A-Za-z0-9_.-]{2,48}$", avd_name):
            raise ValueError("设备名称仅允许字母、数字、下划线、点或短横线 (2-48 字符)")
        if not self.is_system_image_installed(system_image):
            raise FileNotFoundError(f"系统镜像尚未安装: {system_image}")

        self.sandbox.prepare_isolated_directories()
        preset = DEVICE_PRESETS.get(preset_id or "", DEVICE_PRESETS["flagship_smooth"])
        api_dir, tag_id, abi = parse_system_image_id(system_image)

        ini_file = self.config.avd_home / f"{avd_name}.ini"
        avd_dir = self.config.avd_home / f"{avd_name}.avd"
        if (ini_file.exists() or avd_dir.exists()) and not force:
            raise FileExistsError(f"虚拟设备 '{avd_name}' 已存在（如需覆盖请勾选强制重建）")

        avdmanager = self.config.sdk_root / "cmdline-tools" / "latest" / "bin" / "avdmanager.bat"
        created_via_cli = False
        if avdmanager.is_file():
            env = self.sandbox.build_isolated_env()
            cmd = [
                str(avdmanager),
                "create",
                "avd",
                "-n",
                avd_name,
                "-k",
                system_image,
                "-d",
                preset.avd_device,
            ]
            if force:
                cmd.append("--force")
            res = subprocess.run(
                cmd,
                env=env,
                input="no\n",
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60.0,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            created_via_cli = res.returncode == 0 and (avd_dir / "config.ini").is_file()

        if not created_via_cli:
            # Pure-Python deterministic AVD creation (works even without Java CLI)
            if avd_dir.exists() and force:
                shutil.rmtree(avd_dir, ignore_errors=True)
            avd_dir.mkdir(parents=True, exist_ok=True)
            ini_file.write_text(
                f"avd.ini.encoding=UTF-8\npath={avd_dir}\npath.rel=avd\\{avd_name}.avd\ntarget={api_dir}\n",
                encoding="utf-8",
            )
            has_play = "yes" if "playstore" in tag_id else "no"
            tag_disp = _TAG_DISPLAY_MAP.get(tag_id, tag_id)
            (avd_dir / "config.ini").write_text(
                "\n".join(
                    [
                        f"AvdId={avd_name}",
                        f"PlayStore.enabled={has_play}",
                        f"abi.type={abi}",
                        f"avd.ini.displayname={avd_name}",
                        "avd.ini.encoding=UTF-8",
                        "disk.dataPartition.size=10240M",
                        f"hw.cpu.arch={abi}",
                        f"hw.cpu.ncore={preset.cores}",
                        "hw.device.manufacturer=Google",
                        f"hw.device.name={preset.avd_device}",
                        "hw.gps=yes",
                        "hw.gpu.enabled=yes",
                        "hw.gpu.mode=host",
                        "hw.gsmModem=yes",
                        "hw.keyboard=yes",
                        f"hw.lcd.density={preset.dpi}",
                        f"hw.lcd.height={preset.height}",
                        f"hw.lcd.width={preset.width}",
                        f"hw.ramSize={preset.ram_mb}",
                        "hw.sdCard=yes",
                        f"image.sysdir.1=system-images\\{api_dir}\\{tag_id}\\{abi}\\",
                        "sdcard.size=2048M",
                        "showDeviceFrame=no",
                        f"tag.display={tag_disp}",
                        f"tag.id={tag_id}",
                        f"vm.heapSize={preset.vm_heap_mb}M",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

        return {"created": True, "avd_name": avd_name, "system_image": system_image, "preset": preset.preset_id}

    def switch_avd_system_image(
        self,
        system_image: str,
        *,
        avd_name: str | None = None,
        wipe_userdata: bool = True,
        persist: bool = True,
    ) -> dict[str, Any]:
        """Switch an existing AVD's Android OS image in-place and clear incompatible snapshots/userdata."""
        target_avd = avd_name or self.config.avd_name
        if not self.is_system_image_installed(system_image):
            raise FileNotFoundError(f"系统镜像尚未安装: {system_image}")

        api_dir, tag_id, abi = parse_system_image_id(system_image)
        ini_file = self.config.avd_home / f"{target_avd}.ini"
        avd_dir = self.config.avd_home / f"{target_avd}.avd"
        cfg_file = avd_dir / "config.ini"
        if not cfg_file.is_file():
            return self.create_avd(target_avd, system_image, force=True)

        # 1. Update <avd>.ini target API
        if ini_file.is_file():
            ini_lines = []
            for ln in ini_file.read_text(encoding="utf-8", errors="replace").splitlines():
                if ln.startswith("target="):
                    ini_lines.append(f"target={api_dir}")
                else:
                    ini_lines.append(ln)
            ini_file.write_text("\n".join(ini_lines) + "\n", encoding="utf-8")

        # 2. Update config.ini image.sysdir.1, PlayStore.enabled, tag.id, tag.display, abi
        kv: dict[str, str] = {}
        order: list[str] = []
        for ln in cfg_file.read_text(encoding="utf-8", errors="replace").splitlines():
            if "=" in ln:
                k, v = ln.split("=", 1)
                k = k.strip()
                if k not in kv:
                    order.append(k)
                kv[k] = v.strip()

        has_play = "yes" if "playstore" in tag_id else "no"
        updates = {
            "image.sysdir.1": f"system-images\\{api_dir}\\{tag_id}\\{abi}\\",
            "PlayStore.enabled": has_play,
            "tag.id": tag_id,
            "tag.display": _TAG_DISPLAY_MAP.get(tag_id, tag_id),
            "abi.type": abi,
            "hw.cpu.arch": abi,
        }
        for k, v in updates.items():
            if k not in kv:
                order.append(k)
            kv[k] = v
        cfg_file.write_text("\n".join(f"{k}={kv[k]}" for k in order) + "\n", encoding="utf-8")

        # 3. Clear snapshots (and optionally userdata when changing OS versions/flavors)
        snap_dir = avd_dir / "snapshots"
        if snap_dir.is_dir():
            shutil.rmtree(snap_dir, ignore_errors=True)
        if wipe_userdata:
            for pattern in ("userdata-qemu.img*", "cache.img*", "encryptionkey.img*", "multiinstance.lock"):
                for f in avd_dir.glob(pattern):
                    if f.is_file():
                        f.unlink(missing_ok=True)

        if target_avd == self.config.avd_name:
            self.config.system_image = system_image
            if persist:
                save_config(self.config)

        return {
            "switched": True,
            "avd_name": target_avd,
            "system_image": system_image,
            "play_store": has_play == "yes",
            "wiped_userdata": wipe_userdata,
        }

    def select_active_avd(self, avd_name: str, *, persist: bool = True) -> dict[str, Any]:
        """Switch the active virtual device profile in config to `avd_name`."""
        avd_dir = self.config.avd_home / f"{avd_name}.avd"
        cfg_file = avd_dir / "config.ini"
        if not cfg_file.is_file():
            raise FileNotFoundError(f"虚拟设备不存在: {avd_name}")

        kv: dict[str, str] = {}
        for ln in cfg_file.read_text(encoding="utf-8", errors="replace").splitlines():
            if "=" in ln:
                k, v = ln.split("=", 1)
                kv[k.strip()] = v.strip()

        self.config.avd_name = avd_name
        self.config.target_serial = ""
        if kv.get("hw.lcd.width"):
            self.config.hardware.screen_width = int(kv["hw.lcd.width"])
        if kv.get("hw.lcd.height"):
            self.config.hardware.screen_height = int(kv["hw.lcd.height"])
        if kv.get("hw.lcd.density"):
            self.config.hardware.screen_dpi = int(kv["hw.lcd.density"])
        if kv.get("hw.ramSize"):
            self.config.hardware.ram_mb = int(kv["hw.ramSize"])
        if kv.get("hw.cpu.ncore"):
            self.config.hardware.cores = int(kv["hw.cpu.ncore"])
        sysdir = kv.get("image.sysdir.1", "").strip("\\/").replace("/", "\\")
        parts = sysdir.split("\\")
        if len(parts) >= 4:
            self.config.system_image = f"system-images;{parts[1]};{parts[2]};{parts[3]}"

        if persist:
            save_config(self.config)
        return {"active_avd": avd_name, "system_image": self.config.system_image, "serial": self.config.device_serial}

    def delete_avd(self, avd_name: str) -> dict[str, Any]:
        if avd_name == self.config.avd_name and self.adb.is_online():
            raise RuntimeError("无法删除当前正在运行的虚拟设备，请先停止或切换到其它设备")
        ini_file = self.config.avd_home / f"{avd_name}.ini"
        avd_dir = self.config.avd_home / f"{avd_name}.avd"
        if not ini_file.exists() and not avd_dir.exists():
            raise FileNotFoundError(f"虚拟设备不存在: {avd_name}")
        if ini_file.is_file():
            ini_file.unlink(missing_ok=True)
        if avd_dir.is_dir():
            shutil.rmtree(avd_dir, ignore_errors=True)
        return {"deleted": True, "avd_name": avd_name}

    # ------------------------------------------------------------------
    # Connected ADB Devices (Emulators + USB/Wireless Physical Phones)
    # ------------------------------------------------------------------
    def list_connected_devices(self) -> list[dict[str, Any]]:
        raw_list = self.adb.devices()
        detailed: list[dict[str, Any]] = []
        for item in raw_list:
            serial = item["serial"]
            state = item["state"]
            is_emu = serial.startswith("emulator-")
            model = ""
            brand = ""
            android_ver = ""
            if state == "device":
                client = AdbClient(self.config.resolve_adb(), serial=serial)
                r_mod = client.shell("getprop ro.product.model", timeout=3.0)
                r_brd = client.shell("getprop ro.product.brand", timeout=3.0)
                r_ver = client.shell("getprop ro.build.version.release", timeout=3.0)
                model = r_mod.stdout if r_mod.ok else ""
                brand = r_brd.stdout if r_brd.ok else ""
                android_ver = r_ver.stdout if r_ver.ok else ""
            detailed.append(
                {
                    "serial": serial,
                    "state": state,
                    "kind": "emulator" if is_emu else "physical_or_remote",
                    "brand": brand,
                    "model": model,
                    "android_version": android_ver,
                    "active_target": (serial == self.config.device_serial),
                    "raw": item["raw"],
                }
            )
        return detailed
