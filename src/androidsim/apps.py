"""Android application lifecycle manager (APK, split APKS/XAPK, launch, stop, AOT compile, deep links)."""

from __future__ import annotations

import shutil
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from .adb import AdbClient, posix_quote


class AppManager:
    """Installs, launches, stops, AOT-compiles, and inspects Android applications over ADB."""

    def __init__(self, adb: AdbClient) -> None:
        self.adb = adb

    def install(
        self,
        package_path: str | Path,
        *,
        grant_permissions: bool = True,
        replace: bool = True,
        allow_downgrade: bool = False,
    ) -> dict[str, Any]:
        path = Path(package_path)
        if not path.is_file():
            raise FileNotFoundError(f"Package file not found: {path}")

        flags: list[str] = []
        if replace:
            flags.append("-r")
        if grant_permissions:
            flags.append("-g")
        if allow_downgrade:
            flags.append("-d")

        suffix = path.suffix.lower()
        if suffix in {".apks", ".xapk", ".zip"}:
            return self._install_split_bundle(path, flags)

        res = self.adb.run(["install", *flags, str(path)], timeout=180.0, check=True)
        return {"installed": True, "path": str(path), "output": res.stdout}

    def compile_package(self, package_name: str, *, mode: str = "speed") -> dict[str, Any]:
        """Run ahead-of-time (AOT) DEX compilation (`cmd package compile -m speed`) to eliminate JIT lag."""
        res = self.adb.shell(
            f"cmd package compile -m {posix_quote(mode)} -f {posix_quote(package_name)}",
            timeout=180.0,
        )
        return {"compiled": res.ok, "package": package_name, "mode": mode, "output": res.stdout or res.stderr}

    def compile_all_third_party(self, *, mode: str = "speed") -> dict[str, Any]:
        """AOT-compile all installed 3rd-party packages for maximum runtime smoothness."""
        pkgs = self.list_packages(third_party_only=True)
        ok_pkgs: list[str] = []
        for pkg in pkgs:
            r = self.compile_package(pkg, mode=mode)
            if r["compiled"]:
                ok_pkgs.append(pkg)
        return {"total": len(pkgs), "compiled_count": len(ok_pkgs), "packages": ok_pkgs, "mode": mode}

    def _install_split_bundle(self, bundle_path: Path, flags: list[str]) -> dict[str, Any]:
        tmp_dir = Path(tempfile.mkdtemp(prefix="androidsim_apks_"))
        try:
            with zipfile.ZipFile(bundle_path, "r") as zf:
                zf.extractall(tmp_dir)
            apks = sorted(str(p) for p in tmp_dir.rglob("*.apk"))
            if not apks:
                raise ValueError(f"No .apk files found inside split bundle: {bundle_path}")
            res = self.adb.run(["install-multiple", *flags, *apks], timeout=240.0, check=True)
            return {
                "installed": True,
                "path": str(bundle_path),
                "split_count": len(apks),
                "output": res.stdout,
            }
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def uninstall(self, package_name: str, *, keep_data: bool = False) -> dict[str, Any]:
        args = ["uninstall"]
        if keep_data:
            args.append("-k")
        args.append(package_name)
        res = self.adb.run(args, timeout=60.0, check=True)
        return {"uninstalled": True, "package": package_name, "output": res.stdout}

    def launch(self, package_name: str, activity: str | None = None) -> dict[str, Any]:
        if activity:
            component = activity if "/" in activity else f"{package_name}/{activity}"
            res = self.adb.shell(f"am start -n {posix_quote(component)}", check=True)
            return {"launched": True, "package": package_name, "component": component, "output": res.stdout}

        resolved = self.adb.shell(f"cmd package resolve-activity --brief {posix_quote(package_name)}")
        lines = [ln.strip() for ln in resolved.stdout.splitlines() if "/" in ln]
        if lines:
            component = lines[-1]
            res = self.adb.shell(f"am start -n {posix_quote(component)}", check=True)
            return {"launched": True, "package": package_name, "component": component, "output": res.stdout}

        res = self.adb.shell(
            f"monkey -p {posix_quote(package_name)} -c android.intent.category.LAUNCHER 1",
            check=True,
        )
        return {"launched": True, "package": package_name, "component": "monkey_launcher", "output": res.stdout}

    def open_url(self, url: str) -> dict[str, Any]:
        """Open an HTTP(S) URL or custom app deep-link (`weixin://`, `snssdk1128://`, etc.) on the device."""
        res = self.adb.shell(f"am start -a android.intent.action.VIEW -d {posix_quote(url)}", check=True)
        return {"opened": True, "url": url, "output": res.stdout}

    def stop(self, package_name: str) -> dict[str, Any]:
        res = self.adb.shell(f"am force-stop {posix_quote(package_name)}", check=True)
        return {"stopped": True, "package": package_name, "output": res.stdout}

    def list_packages(self, *, third_party_only: bool = True) -> list[str]:
        flag = "-3" if third_party_only else ""
        res = self.adb.shell(f"pm list packages {flag}".strip(), check=True)
        pkgs: list[str] = []
        for line in res.stdout.splitlines():
            line = line.strip()
            if line.startswith("package:"):
                pkgs.append(line.split("package:", 1)[1])
        return sorted(pkgs)

    def current_foreground(self) -> dict[str, str]:
        res = self.adb.shell("dumpsys window windows | grep -E 'mCurrentFocus|mFocusedApp'")
        return {"raw": res.stdout}
