"""Command-line interface for AndroidSim."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path
from typing import Any

import uvicorn

from .api.server import create_app
from .automation.controller import DeviceController
from .config import load_config
from .mcp.server import create_mcp_server


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="androidsim", description="Sandboxed Windows 11 Android Emulator & Agent API")
    parser.add_argument("--config", help="Path to config JSON", default=None)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("doctor", help="Inspect host readiness (ADB, SDK, emulator, network, PC/SC readers)")

    p_avd = sub.add_parser("setup-avd", help="Create isolated AVD inside runtime/avd")
    p_avd.add_argument("--force", action="store_true", help="Overwrite existing AVD")

    p_start = sub.add_parser("start", help="Start the sandboxed Android emulator")
    p_start.add_argument("--headless", action="store_true", help="Run without GUI window")
    p_start.add_argument("--no-wait", action="store_true", help="Do not wait for boot completion")
    p_start.add_argument("--phone-number", default=None, help="Override virtual SIM phone number")

    sub.add_parser("stop", help="Stop the running emulator")
    sub.add_parser("status", help="Show full emulator, sandbox, network, shared folder, and SIM status")

    p_serve = sub.add_parser("serve", help="Start HTTP REST + WebSocket API server (and background shared sync)")
    p_serve.add_argument("--host", default=None)
    p_serve.add_argument("--port", type=int, default=None)
    p_serve.add_argument("--no-sync", action="store_true", help="Do not start background shared folder sync")

    sub.add_parser("mcp", help="Run MCP server over stdio for AI agents")

    p_gui = sub.add_parser("gui", help="Launch PyQt5 desktop window for live preview and mouse/keyboard control")
    p_gui.add_argument("--auto-start", action="store_true", help="Automatically start emulator on window open")

    p_sim = sub.add_parser("sim", help="Manage virtual and physical SIM cards")
    sim_sub = p_sim.add_subparsers(dest="sim_cmd", required=True)
    sim_sub.add_parser("status")
    sim_sub.add_parser("readers")
    sim_sub.add_parser("sync-physical")
    p_sim_apply = sim_sub.add_parser("apply")
    p_sim_apply.add_argument("profile", help="Profile name (e.g. china_mobile, china_unicom, china_telecom)")
    p_sim_sms = sim_sub.add_parser("sms")
    p_sim_sms.add_argument("sender")
    p_sim_sms.add_argument("text")

    p_shared = sub.add_parser("shared", help="Shared folder operations")
    sh_sub = p_shared.add_subparsers(dest="shared_cmd", required=True)
    sh_sub.add_parser("sync")
    sh_sub.add_parser("list")
    p_sh_push = sh_sub.add_parser("push")
    p_sh_push.add_argument("path")
    p_sh_pull = sh_sub.add_parser("pull")
    p_sh_pull.add_argument("path")

    p_app = sub.add_parser("app", help="Install, launch, compile, or list Android apps")
    app_sub = p_app.add_subparsers(dest="app_cmd", required=True)
    app_sub.add_parser("list")
    app_sub.add_parser("compile-all", help="AOT-compile all 3rd-party apps for smoothness")
    p_app_inst = app_sub.add_parser("install")
    p_app_inst.add_argument("path")
    p_app_launch = app_sub.add_parser("launch")
    p_app_launch.add_argument("package")

    p_sys = sub.add_parser("system", help="List, download, or switch Android OS system images")
    sys_sub = p_sys.add_subparsers(dest="sys_cmd", required=True)
    sys_sub.add_parser("images")
    p_sys_inst = sys_sub.add_parser("install")
    p_sys_inst.add_argument("package_id")
    p_sys_sw = sys_sub.add_parser("switch")
    p_sys_sw.add_argument("package_id")
    p_sys_sw.add_argument("--keep-data", action="store_true")

    p_dev = sub.add_parser("device", help="Manage AVD instances, hardware presets, GPS, smoothness, and USB device targets")
    dev_sub = p_dev.add_subparsers(dest="dev_cmd", required=True)
    dev_sub.add_parser("list")
    dev_sub.add_parser("presets")
    dev_sub.add_parser("optimize")
    p_dev_preset = dev_sub.add_parser("apply-preset")
    p_dev_preset.add_argument("preset_id")
    p_dev_create = dev_sub.add_parser("create")
    p_dev_create.add_argument("name")
    p_dev_create.add_argument("--image", default=None)
    p_dev_create.add_argument("--preset", default="flagship_smooth")
    p_dev_create.add_argument("--force", action="store_true")
    p_dev_sel = dev_sub.add_parser("select")
    p_dev_sel.add_argument("name")
    p_dev_target = dev_sub.add_parser("target")
    p_dev_target.add_argument("serial", help="ADB serial (or 'emulator' to reset to default AVD)")

    args = parser.parse_args(argv)
    cfg = load_config(args.config)
    ctrl = DeviceController(cfg)

    if args.command == "doctor":
        readers = ctrl.sim.list_physical_readers()
        host_net = ctrl.network.detect_host_network()
        _print_json(
            {
                "sdk_root": str(cfg.sdk_root),
                "sdk_exists": cfg.sdk_root.exists(),
                "emulator_exe": str(cfg.resolve_emulator()),
                "emulator_exists": cfg.resolve_emulator().exists(),
                "adb_exe": str(cfg.resolve_adb()),
                "adb_exists": cfg.resolve_adb().exists(),
                "avd_home": str(cfg.avd_home),
                "avd_exists": ctrl.emulator.avd_exists(),
                "host_network": host_net.__dict__,
                "pcsc_available": ctrl.sim.pcsc.available,
                "pcsc_readers": [r.model_dump() for r in readers],
            }
        )
        return 0

    if args.command == "setup-avd":
        ctrl.sandbox.prepare_isolated_directories()
        avdmanager = cfg.sdk_root / "cmdline-tools" / "latest" / "bin" / "avdmanager.bat"
        if not avdmanager.exists():
            raise FileNotFoundError(f"avdmanager.bat not found at {avdmanager}. Run scripts/setup_sdk.ps1 first.")
        env = ctrl.sandbox.build_isolated_env()
        cmd = [
            str(avdmanager),
            "create",
            "avd",
            "-n",
            cfg.avd_name,
            "-k",
            cfg.system_image,
            "-d",
            cfg.device_profile,
        ]
        if args.force:
            cmd.append("--force")
        subprocess.run(cmd, env=env, input="no\n", text=True, check=True)
        cfg_ini, _ = ctrl.emulator.configure_avd_hardware()
        _print_json({"created": True, "avd_name": cfg.avd_name, "config_ini": str(cfg_ini)})
        return 0

    if args.command == "start":
        _print_json(
            ctrl.start_device(
                headless=args.headless,
                phone_number=args.phone_number,
                wait_for_boot=not args.no_wait,
            )
        )
        return 0

    if args.command == "stop":
        _print_json(ctrl.stop_device())
        return 0

    if args.command == "status":
        _print_json(ctrl.full_status())
        return 0

    if args.command == "serve":
        if not args.no_sync:
            ctrl.shared.start_background_sync()
        app = create_app(ctrl)
        uvicorn.run(app, host=args.host or cfg.api.host, port=args.port or cfg.api.port)
        return 0

    if args.command == "mcp":
        mcp_srv = create_mcp_server(ctrl)
        mcp_srv.run(transport="stdio")
        return 0

    if args.command == "gui":
        from .gui.main_window import launch_gui

        return launch_gui(args.config, auto_start=args.auto_start)

    if args.command == "sim":
        if args.sim_cmd == "status":
            _print_json(ctrl.sim.status())
        elif args.sim_cmd == "readers":
            _print_json(
                {
                    "pcsc_readers": [r.model_dump() for r in ctrl.sim.list_physical_readers()],
                    "usb_modems": [m.model_dump() for m in ctrl.sim.list_usb_modems()],
                }
            )
        elif args.sim_cmd == "sync-physical":
            _print_json(ctrl.sim.sync_from_physical_sim())
        elif args.sim_cmd == "apply":
            prof = ctrl.sim.load_profile(args.profile)
            _print_json(ctrl.sim.apply_profile(prof))
        elif args.sim_cmd == "sms":
            _print_json(ctrl.sim.send_virtual_sms(args.sender, args.text))
        return 0

    if args.command == "shared":
        if args.shared_cmd == "sync":
            _print_json(ctrl.shared.sync_once())
        elif args.shared_cmd == "list":
            _print_json({"host": ctrl.shared.list_host_files(), "android": ctrl.shared.list_android_files()})
        elif args.shared_cmd == "push":
            _print_json(ctrl.shared.push_file(args.path))
        elif args.shared_cmd == "pull":
            _print_json(ctrl.shared.pull_file(args.path))
        return 0

    if args.command == "app":
        if args.app_cmd == "list":
            _print_json({"packages": ctrl.apps.list_packages()})
        elif args.app_cmd == "compile-all":
            _print_json(ctrl.apps.compile_all_third_party())
        elif args.app_cmd == "install":
            _print_json(ctrl.apps.install(Path(args.path)))
        elif args.app_cmd == "launch":
            _print_json(ctrl.apps.launch(args.package))
        return 0

    if args.command == "system":
        if args.sys_cmd == "images":
            _print_json({"images": ctrl.devices.list_system_images()})
        elif args.sys_cmd == "install":
            _print_json(ctrl.devices.install_system_image(args.package_id, on_output=print))
        elif args.sys_cmd == "switch":
            if ctrl.adb.is_online() and cfg.device_serial.startswith("emulator-"):
                ctrl.stop_device()
            _print_json(
                ctrl.devices.switch_avd_system_image(args.package_id, wipe_userdata=not args.keep_data)
            )
        return 0

    if args.command == "device":
        if args.dev_cmd == "list":
            _print_json(
                {
                    "active_avd": cfg.avd_name,
                    "active_serial": cfg.device_serial,
                    "avds": ctrl.devices.list_avds(),
                    "connected": ctrl.devices.list_connected_devices(),
                }
            )
        elif args.dev_cmd == "presets":
            _print_json({"presets": ctrl.devices.list_device_presets()})
        elif args.dev_cmd == "optimize":
            _print_json(ctrl.optimize_smoothness())
        elif args.dev_cmd == "apply-preset":
            _print_json(ctrl.devices.apply_preset_to_config(args.preset_id))
        elif args.dev_cmd == "create":
            img = args.image or cfg.system_image
            _print_json(ctrl.devices.create_avd(args.name, img, preset_id=args.preset, force=args.force))
        elif args.dev_cmd == "select":
            if ctrl.adb.is_online() and cfg.device_serial.startswith("emulator-"):
                ctrl.stop_device()
            _print_json(ctrl.devices.select_active_avd(args.name))
        elif args.dev_cmd == "target":
            serial = "" if args.serial == "emulator" else args.serial
            _print_json(ctrl.switch_target_serial(serial, persist=True))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
