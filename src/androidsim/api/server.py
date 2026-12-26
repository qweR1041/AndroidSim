"""HTTP REST + WebSocket Agent Control Server powered by Starlette & Uvicorn."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect

from ..automation.controller import DeviceController
from ..config import load_config
from ..sim.models import SimProfile

DASHBOARD_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<title>AndroidSim 控制台与 Agent 接口</title>
<style>
  body { font-family: system-ui, -apple-system, sans-serif; margin: 24px; background: #0f172a; color: #e2e8f0; }
  .grid { display: grid; grid-template-columns: 360px 1fr; gap: 20px; }
  .card { background: #1e293b; border: 1px solid #334155; border-radius: 12px; padding: 16px; margin-bottom: 16px; }
  button { background: #2563eb; color: #fff; border: none; padding: 8px 14px; border-radius: 8px; cursor: pointer; margin: 4px; }
  button.secondary { background: #475569; }
  img { max-width: 100%; border-radius: 8px; border: 1px solid #475569; cursor: crosshair; }
  pre { background: #020617; padding: 12px; border-radius: 8px; overflow-x: auto; font-size: 12px; }
  input { background: #0f172a; color: #e2e8f0; border: 1px solid #475569; padding: 6px 10px; border-radius: 6px; }
</style>
</head>
<body>
  <h2>AndroidSim — Windows 11 沙箱安卓模拟器 &amp; Agent 控制接口</h2>
  <div class="grid">
    <div class="card">
      <h3>实时屏幕 (点击可触发拟人化触控)</h3>
      <div>
        <button onclick="refreshScreen(false)">刷新截图</button>
        <button onclick="refreshScreen(true)">Set-of-Mark 标注</button>
        <button class="secondary" onclick="pressKey('HOME')">Home</button>
        <button class="secondary" onclick="pressKey('BACK')">Back</button>
      </div>
      <p><img id="screen" alt="设备未开机或未连接" /></p>
    </div>
    <div>
      <div class="card">
        <h3>设备与接口状态</h3>
        <button onclick="loadStatus()">刷新状态</button>
        <button onclick="apiPost('/emulator/start', {headless:false, wait_for_boot:false})">启动模拟器</button>
        <button class="secondary" onclick="apiPost('/emulator/stop', {})">停止模拟器</button>
        <button onclick="apiPost('/sim/physical/sync', {})">同步实体 SIM</button>
        <button onclick="apiPost('/shared/sync', {})">同步共享文件夹</button>
        <pre id="status">加载中...</pre>
      </div>
      <div class="card">
        <h3>拟人化文本输入</h3>
        <input id="txt" placeholder="输入文本（支持中文）" style="width:70%" />
        <button onclick="sendText()">发送输入</button>
      </div>
    </div>
  </div>
<script>
let lastW = 1080, lastH = 2400;
async function loadStatus(){
  const r = await fetch('/device/status');
  document.getElementById('status').textContent = JSON.stringify(await r.json(), null, 2);
}
function refreshScreen(annotate){
  const img = document.getElementById('screen');
  img.src = '/screen/screenshot?annotate=' + annotate + '&t=' + Date.now();
}
async function apiPost(url, body){
  const r = await fetch(url, {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(body)});
  alert(JSON.stringify(await r.json(), null, 2));
  loadStatus();
}
async function pressKey(key){ await apiPost('/input/key', {key}); setTimeout(()=>refreshScreen(false), 300); }
async function sendText(){ await apiPost('/input/type', {text: document.getElementById('txt').value}); }
document.getElementById('screen').addEventListener('click', async (e) => {
  const rect = e.target.getBoundingClientRect();
  const x = Math.round((e.clientX - rect.left) * (e.target.naturalWidth / rect.width));
  const y = Math.round((e.clientY - rect.top) * (e.target.naturalHeight / rect.height));
  await fetch('/input/tap', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({x, y})});
  setTimeout(()=>refreshScreen(false), 350);
});
loadStatus();
</script>
</body>
</html>"""


def _check_auth(request: Request, token: str) -> JSONResponse | None:
    if not token:
        return None
    header = request.headers.get("Authorization", "")
    if header == f"Bearer {token}" or request.headers.get("X-API-Token") == token:
        return None
    return JSONResponse({"error": "Unauthorized"}, status_code=401)


async def _json_body(request: Request) -> dict[str, Any]:
    raw = await request.body()
    if not raw:
        return {}
    return dict(json.loads(raw.decode("utf-8")))


def create_app(controller: DeviceController | None = None) -> Starlette:
    ctrl = controller or DeviceController(load_config())
    token = ctrl.config.api.api_token

    def wrap_err(fn):  # type: ignore[no-untyped-def]
        async def handler(request: Request) -> Response:
            auth_err = _check_auth(request, token)
            if auth_err is not None:
                return auth_err
            try:
                return await fn(request)
            except FileNotFoundError as exc:
                return JSONResponse({"error": str(exc)}, status_code=404)
            except LookupError as exc:
                return JSONResponse({"error": str(exc)}, status_code=404)
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)
            except Exception as exc:
                return JSONResponse({"error": str(exc)}, status_code=500)

        return handler

    async def index(_: Request) -> Response:
        return HTMLResponse(DASHBOARD_HTML)

    async def health(_: Request) -> Response:
        return JSONResponse({"ok": True, "service": "androidsim-api", "device_serial": ctrl.config.device_serial})

    @wrap_err
    async def device_status(_: Request) -> Response:
        return JSONResponse(await asyncio.to_thread(ctrl.full_status))

    @wrap_err
    async def emu_start(request: Request) -> Response:
        body = await _json_body(request)
        res = await asyncio.to_thread(
            ctrl.start_device,
            headless=bool(body.get("headless", False)),
            phone_number=body.get("phone_number"),
            wait_for_boot=bool(body.get("wait_for_boot", True)),
        )
        return JSONResponse(res)

    @wrap_err
    async def emu_stop(_: Request) -> Response:
        return JSONResponse(await asyncio.to_thread(ctrl.stop_device))

    @wrap_err
    async def screenshot(request: Request) -> Response:
        annotate = request.query_params.get("annotate", "false").lower() == "true"
        fmt = request.query_params.get("format", "png").lower()
        if fmt == "base64":
            b64 = await asyncio.to_thread(ctrl.screenshot_base64, annotate=annotate)
            return JSONResponse({"image_base64": b64, "annotated": annotate})
        png = await asyncio.to_thread(ctrl.screenshot_bytes, annotate=annotate)
        return Response(png, media_type="image/png")

    @wrap_err
    async def screen_perception(request: Request) -> Response:
        annotate = request.query_params.get("annotate", "true").lower() == "true"
        return JSONResponse(await asyncio.to_thread(ctrl.capture_perception, annotate=annotate))

    @wrap_err
    async def input_scroll(request: Request) -> Response:
        b = await _json_body(request)
        return JSONResponse(
            await asyncio.to_thread(
                ctrl.human.scroll,
                str(b.get("direction", "down")),  # type: ignore[arg-type]
                distance_ratio=float(b.get("distance_ratio", 0.52)),
                duration_ms=int(b.get("duration_ms", 380)),
            )
        )

    @wrap_err
    async def apps_open_url(request: Request) -> Response:
        b = await _json_body(request)
        return JSONResponse(await asyncio.to_thread(ctrl.apps.open_url, str(b["url"])))

    @wrap_err
    async def ui_tree(request: Request) -> Response:
        interactive_only = request.query_params.get("interactive_only", "false").lower() == "true"
        elements = await asyncio.to_thread(ctrl.get_ui_elements, interactive_only=interactive_only)
        return JSONResponse({"count": len(elements), "elements": [e.to_dict() for e in elements]})

    @wrap_err
    async def input_tap(request: Request) -> Response:
        b = await _json_body(request)
        return JSONResponse(
            await asyncio.to_thread(
                ctrl.human.tap,
                int(b["x"]),
                int(b["y"]),
                jitter_px=float(b.get("jitter_px", 3.0)),
            )
        )

    @wrap_err
    async def input_double_tap(request: Request) -> Response:
        b = await _json_body(request)
        return JSONResponse(await asyncio.to_thread(ctrl.human.double_tap, int(b["x"]), int(b["y"])))

    @wrap_err
    async def input_long_press(request: Request) -> Response:
        b = await _json_body(request)
        return JSONResponse(
            await asyncio.to_thread(
                ctrl.human.long_press, int(b["x"]), int(b["y"]), duration_ms=int(b.get("duration_ms", 850))
            )
        )

    @wrap_err
    async def input_swipe(request: Request) -> Response:
        b = await _json_body(request)
        return JSONResponse(
            await asyncio.to_thread(
                ctrl.human.swipe,
                int(b["x1"]),
                int(b["y1"]),
                int(b["x2"]),
                int(b["y2"]),
                duration_ms=int(b.get("duration_ms", 380)),
                human_curve=bool(b.get("human_curve", True)),
            )
        )

    @wrap_err
    async def input_type(request: Request) -> Response:
        b = await _json_body(request)
        return JSONResponse(
            await asyncio.to_thread(
                ctrl.human.type_text,
                str(b["text"]),
                clear_first=bool(b.get("clear_first", False)),
                wpm_delay=bool(b.get("wpm_delay", True)),
            )
        )

    @wrap_err
    async def input_key(request: Request) -> Response:
        b = await _json_body(request)
        return JSONResponse(await asyncio.to_thread(ctrl.human.press_key, b["key"]))

    @wrap_err
    async def input_click_element(request: Request) -> Response:
        b = await _json_body(request)
        return JSONResponse(
            await asyncio.to_thread(
                ctrl.click_element,
                mark_id=b.get("mark_id"),
                text=b.get("text"),
                resource_id=b.get("resource_id"),
                content_desc=b.get("content_desc"),
            )
        )

    @wrap_err
    async def input_sequence(request: Request) -> Response:
        b = await _json_body(request)
        return JSONResponse({"results": await asyncio.to_thread(ctrl.human.run_sequence, b.get("actions", []))})

    @wrap_err
    async def apps_list(request: Request) -> Response:
        third_party = request.query_params.get("third_party_only", "true").lower() == "true"
        pkgs = await asyncio.to_thread(ctrl.apps.list_packages, third_party_only=third_party)
        return JSONResponse({"packages": pkgs})

    @wrap_err
    async def apps_install(request: Request) -> Response:
        b = await _json_body(request)
        return JSONResponse(
            await asyncio.to_thread(
                ctrl.apps.install,
                b["path"],
                grant_permissions=bool(b.get("grant_permissions", True)),
            )
        )

    @wrap_err
    async def apps_launch(request: Request) -> Response:
        b = await _json_body(request)
        return JSONResponse(await asyncio.to_thread(ctrl.apps.launch, b["package"], activity=b.get("activity")))

    @wrap_err
    async def apps_stop(request: Request) -> Response:
        b = await _json_body(request)
        return JSONResponse(await asyncio.to_thread(ctrl.apps.stop, b["package"]))

    @wrap_err
    async def apps_uninstall(request: Request) -> Response:
        pkg = request.path_params["package"]
        return JSONResponse(await asyncio.to_thread(ctrl.apps.uninstall, pkg))

    @wrap_err
    async def shared_list(_: Request) -> Response:
        host_files = await asyncio.to_thread(ctrl.shared.list_host_files)
        android_files = await asyncio.to_thread(ctrl.shared.list_android_files)
        return JSONResponse({"host": host_files, "android": android_files})

    @wrap_err
    async def shared_push(request: Request) -> Response:
        b = await _json_body(request)
        return JSONResponse(await asyncio.to_thread(ctrl.shared.push_file, b["path"]))

    @wrap_err
    async def shared_pull(request: Request) -> Response:
        b = await _json_body(request)
        return JSONResponse(await asyncio.to_thread(ctrl.shared.pull_file, b["path"]))

    @wrap_err
    async def shared_sync(_: Request) -> Response:
        return JSONResponse(await asyncio.to_thread(ctrl.shared.sync_once))

    @wrap_err
    async def sim_status(_: Request) -> Response:
        return JSONResponse(await asyncio.to_thread(ctrl.sim.status))

    @wrap_err
    async def sim_profiles(_: Request) -> Response:
        profiles = await asyncio.to_thread(ctrl.sim.list_profiles)
        return JSONResponse({"profiles": [p.model_dump() for p in profiles]})

    @wrap_err
    async def sim_apply(request: Request) -> Response:
        b = await _json_body(request)
        if "profile_name" in b and len(b) == 1:
            profile = ctrl.sim.load_profile(str(b["profile_name"]))
        else:
            profile = SimProfile.model_validate(b)
        return JSONResponse(await asyncio.to_thread(ctrl.sim.apply_profile, profile))

    @wrap_err
    async def sim_sms(request: Request) -> Response:
        b = await _json_body(request)
        return JSONResponse(await asyncio.to_thread(ctrl.sim.send_virtual_sms, str(b["sender"]), str(b["text"])))

    @wrap_err
    async def sim_call(request: Request) -> Response:
        b = await _json_body(request)
        return JSONResponse(
            await asyncio.to_thread(ctrl.sim.simulate_call, str(b["action"]), str(b["phone_number"]))
        )

    @wrap_err
    async def sim_physical_readers(_: Request) -> Response:
        readers = await asyncio.to_thread(ctrl.sim.list_physical_readers)
        modems = await asyncio.to_thread(ctrl.sim.list_usb_modems)
        return JSONResponse(
            {
                "pcsc_readers": [r.model_dump() for r in readers],
                "usb_modems": [m.model_dump() for m in modems],
            }
        )

    @wrap_err
    async def sim_physical_sync(request: Request) -> Response:
        b = await _json_body(request)
        return JSONResponse(
            await asyncio.to_thread(ctrl.sim.sync_from_physical_sim, reader_index=int(b.get("reader_index", 0)))
        )

    @wrap_err
    async def sim_apdu(request: Request) -> Response:
        b = await _json_body(request)
        resp = await asyncio.to_thread(ctrl.sim.transmit_apdu, str(b["apdu_hex"]), reader_name=b.get("reader_name"))
        return JSONResponse(resp.model_dump())

    @wrap_err
    async def network_status(_: Request) -> Response:
        host = await asyncio.to_thread(ctrl.network.detect_host_network)
        guest = await asyncio.to_thread(ctrl.network.get_guest_network_status, ctrl.adb) if ctrl.adb.is_online() else {}
        return JSONResponse({"host": host.__dict__, "guest": guest})

    @wrap_err
    async def network_repair(_: Request) -> Response:
        return JSONResponse(await asyncio.to_thread(ctrl.network.repair_guest_connectivity, ctrl.adb))

    @wrap_err
    async def system_images_list(_: Request) -> Response:
        return JSONResponse({"images": await asyncio.to_thread(ctrl.devices.list_system_images)})

    @wrap_err
    async def system_images_install(request: Request) -> Response:
        b = await _json_body(request)
        res = await asyncio.to_thread(ctrl.devices.install_system_image, str(b["package_id"]))
        return JSONResponse(res)

    @wrap_err
    async def system_switch(request: Request) -> Response:
        b = await _json_body(request)
        if ctrl.adb.is_online() and ctrl.config.device_serial.startswith("emulator-"):
            await asyncio.to_thread(ctrl.stop_device)
        res = await asyncio.to_thread(
            ctrl.devices.switch_avd_system_image,
            str(b["system_image"]),
            avd_name=b.get("avd_name"),
            wipe_userdata=bool(b.get("wipe_userdata", True)),
        )
        return JSONResponse(res)

    @wrap_err
    async def devices_presets(_: Request) -> Response:
        return JSONResponse(
            {
                "presets": ctrl.devices.list_device_presets(),
                "locations": ctrl.devices.list_location_presets(),
            }
        )

    @wrap_err
    async def devices_preset_apply(request: Request) -> Response:
        b = await _json_body(request)
        return JSONResponse(await asyncio.to_thread(ctrl.devices.apply_preset_to_config, str(b["preset_id"])))

    @wrap_err
    async def devices_avds_list(_: Request) -> Response:
        return JSONResponse({"avds": await asyncio.to_thread(ctrl.devices.list_avds)})

    @wrap_err
    async def devices_avds_create(request: Request) -> Response:
        b = await _json_body(request)
        return JSONResponse(
            await asyncio.to_thread(
                ctrl.devices.create_avd,
                str(b["avd_name"]),
                str(b["system_image"]),
                preset_id=b.get("preset_id"),
                force=bool(b.get("force", False)),
            )
        )

    @wrap_err
    async def devices_avds_select(request: Request) -> Response:
        b = await _json_body(request)
        if ctrl.adb.is_online() and ctrl.config.device_serial.startswith("emulator-"):
            await asyncio.to_thread(ctrl.stop_device)
        res = await asyncio.to_thread(ctrl.devices.select_active_avd, str(b["avd_name"]))
        ctrl.switch_target_serial("")
        return JSONResponse(res)

    @wrap_err
    async def devices_avds_delete(request: Request) -> Response:
        name = request.path_params["name"]
        return JSONResponse(await asyncio.to_thread(ctrl.devices.delete_avd, name))

    @wrap_err
    async def devices_connected(_: Request) -> Response:
        return JSONResponse({"devices": await asyncio.to_thread(ctrl.devices.list_connected_devices)})

    @wrap_err
    async def devices_target(request: Request) -> Response:
        b = await _json_body(request)
        return JSONResponse(
            await asyncio.to_thread(
                ctrl.switch_target_serial,
                str(b.get("serial", "")),
                persist=bool(b.get("persist", False)),
            )
        )

    @wrap_err
    async def device_optimize(request: Request) -> Response:
        b = await _json_body(request)
        return JSONResponse(
            await asyncio.to_thread(ctrl.optimize_smoothness, compile_apps=bool(b.get("compile_apps", True)))
        )

    @wrap_err
    async def device_location(request: Request) -> Response:
        b = await _json_body(request)
        return JSONResponse(
            await asyncio.to_thread(
                ctrl.set_gps_location,
                city_id=b.get("city_id"),
                longitude=b.get("longitude"),
                latitude=b.get("latitude"),
                altitude=b.get("altitude"),
            )
        )

    async def ws_agent(websocket: WebSocket) -> None:
        await websocket.accept()
        try:
            while True:
                raw = await websocket.receive_text()
                msg = json.loads(raw)
                action = msg.get("action")
                if action == "screenshot":
                    b64 = await asyncio.to_thread(ctrl.screenshot_base64, annotate=bool(msg.get("annotate", False)))
                    await websocket.send_json({"event": "screenshot", "image_base64": b64})
                elif action == "tap":
                    res = await asyncio.to_thread(ctrl.human.tap, int(msg["x"]), int(msg["y"]))
                    await websocket.send_json({"event": "tap", "result": res})
                elif action == "swipe":
                    res = await asyncio.to_thread(
                        ctrl.human.swipe, int(msg["x1"]), int(msg["y1"]), int(msg["x2"]), int(msg["y2"])
                    )
                    await websocket.send_json({"event": "swipe", "result": res})
                elif action == "type":
                    res = await asyncio.to_thread(ctrl.human.type_text, str(msg["text"]))
                    await websocket.send_json({"event": "type", "result": res})
                elif action == "key":
                    res = await asyncio.to_thread(ctrl.human.press_key, str(msg["key"]))
                    await websocket.send_json({"event": "key", "result": res})
                else:
                    await websocket.send_json({"event": "error", "error": f"Unknown action: {action}"})
        except WebSocketDisconnect:
            return

    routes = [
        Route("/", index),
        Route("/health", health),
        Route("/device/status", device_status),
        Route("/emulator/start", emu_start, methods=["POST"]),
        Route("/emulator/stop", emu_stop, methods=["POST"]),
        Route("/screen/screenshot", screenshot),
        Route("/screen/perception", screen_perception),
        Route("/screen/ui-tree", ui_tree),
        Route("/input/tap", input_tap, methods=["POST"]),
        Route("/input/double-tap", input_double_tap, methods=["POST"]),
        Route("/input/long-press", input_long_press, methods=["POST"]),
        Route("/input/swipe", input_swipe, methods=["POST"]),
        Route("/input/scroll", input_scroll, methods=["POST"]),
        Route("/input/type", input_type, methods=["POST"]),
        Route("/input/key", input_key, methods=["POST"]),
        Route("/input/click-element", input_click_element, methods=["POST"]),
        Route("/input/sequence", input_sequence, methods=["POST"]),
        Route("/apps", apps_list),
        Route("/apps/install", apps_install, methods=["POST"]),
        Route("/apps/launch", apps_launch, methods=["POST"]),
        Route("/apps/open-url", apps_open_url, methods=["POST"]),
        Route("/apps/stop", apps_stop, methods=["POST"]),
        Route("/apps/{package}", apps_uninstall, methods=["DELETE"]),
        Route("/shared/files", shared_list),
        Route("/shared/push", shared_push, methods=["POST"]),
        Route("/shared/pull", shared_pull, methods=["POST"]),
        Route("/shared/sync", shared_sync, methods=["POST"]),
        Route("/sim/status", sim_status),
        Route("/sim/profiles", sim_profiles),
        Route("/sim/virtual/apply", sim_apply, methods=["POST"]),
        Route("/sim/virtual/sms", sim_sms, methods=["POST"]),
        Route("/sim/virtual/call", sim_call, methods=["POST"]),
        Route("/sim/physical/readers", sim_physical_readers),
        Route("/sim/physical/sync", sim_physical_sync, methods=["POST"]),
        Route("/sim/physical/apdu", sim_apdu, methods=["POST"]),
        Route("/network/status", network_status),
        Route("/network/repair", network_repair, methods=["POST"]),
        Route("/system/images", system_images_list),
        Route("/system/images/install", system_images_install, methods=["POST"]),
        Route("/system/switch", system_switch, methods=["POST"]),
        Route("/devices/presets", devices_presets),
        Route("/devices/presets/apply", devices_preset_apply, methods=["POST"]),
        Route("/devices/avds", devices_avds_list),
        Route("/devices/avds/create", devices_avds_create, methods=["POST"]),
        Route("/devices/avds/select", devices_avds_select, methods=["POST"]),
        Route("/devices/avds/{name}", devices_avds_delete, methods=["DELETE"]),
        Route("/devices/connected", devices_connected),
        Route("/devices/target", devices_target, methods=["POST"]),
        Route("/device/optimize", device_optimize, methods=["POST"]),
        Route("/device/location", device_location, methods=["POST"]),
        WebSocketRoute("/ws/agent", ws_agent),
    ]
    app = Starlette(routes=routes)
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
    return app


def run_cli() -> None:
    cfg = load_config()
    ctrl = DeviceController(cfg)
    app = create_app(ctrl)
    uvicorn.run(app, host=cfg.api.host, port=cfg.api.port)
