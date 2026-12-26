# AndroidSim Agent Technical Reference (`AGENT_DOCS.md`)

> **Target Audience**: Autonomous AI Agents, LLM Tool-Use Orchestrators, Coding Agents, and Automation Pipelines.  
> **Repository Root**: `<repo_root>` (where `pyproject.toml` and `config/default.json` reside)  
> **Host OS**: Windows 11 (`x86_64`, WHPX / Hyper-V, Python 3.10+)  
> **Guest OS**: Android 12–15 (`x86_64` with ARM64 `libndk_translation`, default Android 14 API 34, 5G NR radio, `zh-CN`, `Asia/Shanghai`)

---

## 1. System Architecture & Data Flow

```text
+-----------------------------------------------------------------------------+
| External AI Agents (Claude / Cursor / Antigravity / Custom Python Agents)   |
|   ├── MCP over stdio  (`python -m androidsim.cli mcp`)                      |
|   ├── HTTP REST API   (`http://127.0.0.1:8765/...`)                         |
|   ├── WebSocket       (`ws://127.0.0.1:8765/ws/agent`)                      |
|   └── Python Facade   (`androidsim.automation.controller.DeviceController`) |
+--------------------------------------+--------------------------------------+
                                       v
+-----------------------------------------------------------------------------+
| AndroidSim Control Plane (`<repo_root>/src/androidsim/`)                    |
|  - DeviceController (unified facade)                                        |
|  - Humanizer (Gaussian tap jitter, cubic Bezier swipe, chunked/Unicode type)|
|  - UiTree + Set-of-Mark (uiautomator XML parser + PIL numbered bbox overlay)|
|  - EmulatorManager + EmulatorConsole (QEMU2/WHPX lifecycle + TCP console)   |
|  - SandboxEnforcer (isolated AVD home, localhost ports, shared path guard)  |
|  - NetworkManager (direct_nat / wifi_tap_bridge / usb_wifi / proxy_nat)     |
|  - SharedFolderBridge (watchdog host <-> /sdcard/AndroidSimShared sync)     |
|  - HybridSimManager (Virtual SIM + winscard.dll PC/SC + USB AT + SoftSIM)   |
|  - AppManager (.apk / split .apks / .xapk install, launch, stop, uninstall) |
|  - Desktop GUI (`PyQt5` + borderless Win32 `GWLP_HWNDPARENT` 60FPS merge)   |
+--------------------------------------+--------------------------------------+
                                       v
+-----------------------------------------------------------------------------+
| Isolated Runtime (`<repo_root>/runtime/`)                                   |
|  - `sdk/emulator/emulator.exe` (QEMU2 + WHPX + RTX GPU `-gpu host`)         |
|  - `sdk/platform-tools/adb.exe` (localhost:5037 -> `emulator-5554`)         |
|  - `runtime/avd/AndroidSim_Phone.avd` (6GB RAM, 6 vCPU, 512MB heap, 720p)   |
|  - `shared/` <-> Android `/sdcard/AndroidSimShared`                         |
+-----------------------------------------------------------------------------+
```

---

## 2. Repository Map

| Path | Responsibility |
| :--- | :--- |
| `config/default.json` | Single source of truth for hardware, locale, sandbox, network, SIM, and API settings. |
| `config/sim_profiles/*.json` | Built-in virtual SIM profiles (`china_mobile`, `china_unicom`, `china_telecom`, `custom_default`). |
| `src/androidsim/config.py` | Pydantic v2 schemas (`AndroidSimConfig`, `HardwareConfig`, `LocaleConfig`, `SandboxConfig`, `NetworkConfig`, `SimConfig`, `ApiConfig`). |
| `src/androidsim/adb.py` | Subprocess ADB wrapper (`AdbClient`). |
| `src/androidsim/adb_socket.py` | Zero-subprocess ADB TCP client (`127.0.0.1:5037`, `framebuffer:` v1/v2, `exec:screencap`) and `PersistentAdbShell`. |
| `src/androidsim/device_manager.py` | `DeviceAndSystemManager` — Android 12–15 / Google Play system image catalog & installer, multi-AVD lifecycle, phone/tablet presets, GPS city presets, and ADB serial discovery. |
| `src/androidsim/emulator.py` | `EmulatorManager` (AVD `config.ini` sync with ASG zero-copy GL ring, virtual Camera2, sensors, Win11 anti-EcoQoS priority boost, locale & performance tuning) and `EmulatorConsole`. |
| `src/androidsim/sandbox.py` | `SandboxEnforcer` (env isolation, path traversal & blocked extension checks, file size limit). |
| `src/androidsim/network.py` | `NetworkManager` (Windows adapter discovery, 4 networking modes, Android Captive Portal & DNS connectivity repair). |
| `src/androidsim/shared_folder.py` | `SharedFolderBridge` (bidirectional host <-> guest file sync + Android `MEDIA_SCANNER` trigger). |
| `src/androidsim/apps.py` | `AppManager` (APK + split `.apks`/`.xapk` installer and activity launcher). |
| `src/androidsim/sim/models.py` | `SimProfile`, `ApduResponse`, ISO 7816-4 BCD codecs (`EF_ICCID`/`EF_IMSI`), `SoftSimCard`. |
| `src/androidsim/sim/pcsc_bridge.py` | Native Windows `winscard.dll` (`ctypes`) PC/SC CCID physical SIM reader & APDU bridge. |
| `src/androidsim/sim/usb_modem.py` | Native Windows Win32 COM serial AT-command USB 4G modem reader. |
| `src/androidsim/sim/virtual_sim.py` | `HybridSimManager` orchestrating virtual SIM, telephony SMS/calls, physical SIM sync, and APDU fallback. |
| `src/androidsim/automation/humanizer.py` | `Humanizer` (Gaussian tap jitter, Bezier swipe via `input motionevent`, ASCII chunk typing, Unicode/Chinese clipboard/ADBKeyBoard input). |
| `src/androidsim/automation/ui_tree.py` | `uiautomator dump` XML parser (`UiElement`) and PIL Set-of-Mark (`annotate_screenshot_som`) image annotator. |
| `src/androidsim/automation/controller.py` | `DeviceController` — unified facade for MCP, HTTP/WS API, GUI, and Python callers. |
| `src/androidsim/api/server.py` | Starlette + Uvicorn HTTP REST + WebSocket (`/ws/agent`) server and lightweight HTML inspector (`GET /`). |
| `src/androidsim/mcp/server.py` | `FastMCP` server (`stdio` transport) exposing 22 automation tools. |
| `src/androidsim/gui/` | PyQt5 desktop GUI (`main_window.py`, `phone_canvas.py`, `screen_capture.py`, `native_embed.py`). |
| `src/androidsim/cli.py` | Unified CLI (`doctor`, `setup-avd`, `start`, `stop`, `status`, `serve`, `mcp`, `gui`, `sim`, `shared`, `app`). |
| `scripts/*.ps1`, `scripts/launch_gui.bat` | Environment check, SDK/AVD bootstrap, GUI launch, Wi-Fi TAP bridge helper, and Windows Defender/GPU optimization. |
| `tests/*.py` | 24 offline unit tests covering all subsystems (`unittest`). |

---

## 3. Environment & Bootstrapping Commands

Always set `PYTHONPATH=<repo_root>\src` if running directly from source without editable install (`pip install -e .`).

```powershell
# Run full unit test suite (28 tests, offline, mocked ADB)
$env:PYTHONPATH="$PWD\src"
python -m unittest discover -s tests -v

# Check host readiness (SDK, emulator, ADB, AVD, host gateway, PC/SC readers)
python -m androidsim.cli doctor

# Start emulator headless (keeps discrete GPU via -qt-hide-window) + wait for boot
python -m androidsim.cli start --headless

# Start HTTP REST + WebSocket API server + background shared folder sync (127.0.0.1:8765)
python -m androidsim.cli serve

# Start MCP Server over stdio
python -m androidsim.cli mcp

# Launch Desktop GUI (60 FPS merged GPU window)
powershell -ExecutionPolicy Bypass -File .\scripts\launch_gui.ps1 -AutoStart
```

---

## 4. Interface A: MCP Server (`stdio`)

### Client Registration Config
```json
{
  "mcpServers": {
    "androidsim": {
      "command": "python",
      "args": ["-m", "androidsim.cli", "mcp"],
      "env": {
        "PYTHONPATH": "<repo_root>\\src"
      }
    }
  }
}
```

### Complete MCP Tool Inventory (31 Tools)

| Category | Tool Name | Signature & Defaults | Returns / Behavior |
| :--- | :--- | :--- | :--- |
| **Lifecycle** | `get_device_status` | `()` | Full dict: `emulator`, `sandbox`, `sim`, `network`, `shared`. |
| | `start_emulator` | `(headless: bool = False, wait_for_boot: bool = True)` | Starts AVD, applies sandbox, SIM, captive-portal repair, locale, perf tuning, and shared sync. |
| | `stop_emulator` | `()` | Stops background sync and terminates emulator via console `kill`. |
| **Perception** | `get_screen` | `(annotate: bool = True)` | Single-pass atomic capture: `{"image_base64_png": str, "width": int, "height": int, "annotated": bool, "interactive_elements": list[dict]}` (dumps UI tree only once, 100% `mark_id` match). |
| | `get_ui_elements` | `(interactive_only: bool = True)` | List of `UiElement` dicts: `mark_id`, `text`, `content_desc`, `resource_id`, `class_name`, `package`, `bounds=[x1,y1,x2,y2]`, `center=[cx,cy]`, `clickable`, `scrollable`, `editable`, `enabled`, `checked`, `focused`. |
| **Input** | `tap` | `(x: int, y: int)` | Humanized tap (Gaussian micro-jitter + 45–95ms hold). Coordinates are in device pixels (default `720x1600`). |
| | `swipe` | `(x1: int, y1: int, x2: int, y2: int, duration_ms: int = 380)` | Cubic Bezier curved swipe via `input motionevent` (falls back to linear `input touchscreen swipe`). |
| | `scroll` | `(direction: str = "down", distance_ratio: float = 0.52)` | Resolution-adaptive humanized scroll (`down`, `up`, `left`, `right`) auto-scaled via `wm size`. |
| | `click_element` | `(mark_id: int \| None = None, text: str \| None = None, resource_id: str \| None = None, content_desc: str \| None = None)` | Locates element (substring match, case-insensitive, or exact `mark_id`) and performs humanized tap at `center`. |
| | `type_text` | `(text: str, clear_first: bool = False)` | ASCII uses chunked `input text` with human delays; Unicode/Chinese tries `ADB_INPUT_TEXT` broadcast then `cmd clipboard set text` + `KEYCODE_PASTE`. |
| | `press_key` | `(key: str)` | Accepts aliases `HOME`, `BACK`, `RECENT`, `ENTER`, `DEL`, `POWER`, `VOLUME_UP`, `VOLUME_DOWN`, `ESCAPE`, `MENU`, `TAB`, or any `KEYCODE_*` / int keycode. |
| **Apps** | `install_apk` | `(path: str)` | Installs `.apk` or extracts and runs `adb install-multiple` for `.apks`/`.xapk`/`.zip`. |
| | `launch_app` | `(package_name: str)` | Resolves main launcher activity via `cmd package resolve-activity` (falls back to `monkey`). |
| | `open_url` | `(url: str)` | Opens HTTP(S) URL or custom app deep-link (`weixin://`, `snssdk1128://`, etc.) via `ACTION_VIEW`. |
| | `list_apps` | `(third_party_only: bool = True)` | Sorted list of package names. |
| **Shared Files** | `sync_shared_folder` | `()` | Runs one bidirectional reconciliation pass (`{"pushed": [...], "pulled": [...], "skipped": [...]}`). |
| | `push_shared_file` | `(relative_path: str)` | Pushes `shared/<relative_path>` -> `/sdcard/AndroidSimShared/<relative_path>` + triggers `MEDIA_SCANNER`. |
| | `pull_shared_file` | `(relative_path: str)` | Pulls `/sdcard/AndroidSimShared/<relative_path>` -> `shared/<relative_path>` (sandbox-checked). |
| **Hybrid SIM** | `apply_virtual_sim` | `(profile_name: str = "china_mobile", mcc_mnc: str \| None = None, operator_name: str \| None = None, phone_number: str \| None = None)` | Applies carrier profile (`5g`/`lte`), console `gsm`/`network speed`, and `gsm.sim.*` / `persist.radio.sim.*` props. |
| | `send_virtual_sms` | `(sender: str, text: str)` | Injects incoming SMS via emulator console (`sms send`). Local simulation only. |
| | `simulate_incoming_call` | `(phone_number: str, action: str = "call")` | `action` in `{"call", "accept", "cancel", "hold", "busy"}`. |
| | `sync_physical_sim` | `(reader_index: int = 0)` | Reads physical SIM from Windows PC/SC CCID reader (`winscard.dll`) or USB 4G COM modem and syncs ICCID/IMSI/MCC+MNC to Android. |
| | `transmit_sim_apdu` | `(apdu_hex: str)` | Forwards raw ISO 7816-4 APDU hex string to physical PC/SC reader if present, else `SoftSimCard`. Returns `{data_hex, sw1, sw2, sw_hex, ok, source}`. |
| **Network** | `repair_network` | `()` | Fixes Android Captive Portal (`NET_CAPABILITY_VALIDATED`), disables private DNS, clears stale proxies, cycles Wi-Fi, and returns connectivity diagnosis. |
| **System & Device** | `list_system_images` | `()` | Lists curated + installed official Android 12–15 system images (`google_apis_playstore`, `google_apis`, `default`). |
| | `switch_system_image` | `(system_image: str, wipe_userdata: bool = True)` | Stops emulator if running and switches active AVD's Android OS image in-place. |
| | `list_devices` | `()` | Returns `active_serial`, `active_avd`, `avds`, `connected_adb` (emulators + physical USB/Wi-Fi phones), and `presets`. |
| | `switch_device` | `(avd_name: str \| None = None, target_serial: str \| None = None)` | Switches active AVD instance OR retargets control to a physical USB/Wi-Fi Android device serial. |
| | `apply_device_preset` | `(preset_id: str)` | Applies hardware preset (`flagship_smooth`, `xiaomi_14`, `pixel_8_pro`, `galaxy_s24`, `compact_light`, `tablet_pad`). |
| | `optimize_smoothness` | `(compile_apps: bool = True)` | Raises Windows process priority, disables Win11 EcoQoS throttling, enables USAP Zygote pool, and AOT-compiles 3rd-party apps (`cmd package compile -m speed`). |
| | `set_gps_location` | `(city_id: str \| None = None, longitude: float \| None = None, latitude: float \| None = None)` | Sets domestic city GPS preset (`beijing`/`shanghai`/`guangzhou`/`shenzhen`/`hangzhou`/`chengdu`) or custom coordinates. |

---

## 5. Interface B: HTTP REST & WebSocket API

- **Base URL**: `http://127.0.0.1:8765` (configurable in `config/default.json` -> `api.host`, `api.port`).
- **Authentication**: Disabled when `api.api_token` is `""`. If set, send either `Authorization: Bearer <token>` or `X-API-Token: <token>`.
- **Error Format**: Non-2xx responses return `{"error": "<message>"}` (`400` ValueError/SandboxViolation, `401` Unauthorized, `404` FileNotFound/ElementNotFound, `500` Internal/ADB error).

### HTTP Endpoints

| Method | Path | Request Body / Query Params | Response |
| :--- | :--- | :--- | :--- |
| `GET` | `/health` | — | `{"ok": true, "service": "androidsim-api", "device_serial": "emulator-5554"}` |
| `GET` | `/device/status` | — | Full system status JSON |
| `POST` | `/emulator/start` | `{"headless": false, "phone_number": null, "wait_for_boot": true}` | Boot result JSON |
| `POST` | `/emulator/stop` | `{}` | `{"stopped": true, "serial": "..."}` |
| `GET` | `/screen/screenshot` | `?annotate=true\|false&format=png\|base64` | Raw `image/png` bytes or `{"image_base64": "...", "annotated": bool}` |
| `GET` | `/screen/perception` | `?annotate=true\|false` | Single-pass `{"image_base64_png", "width", "height", "annotated", "interactive_elements"}` |
| `GET` | `/screen/ui-tree` | `?interactive_only=true\|false` | `{"count": int, "elements": [UiElement...]}` |
| `POST` | `/input/tap` | `{"x": 360, "y": 800, "jitter_px": 3.0}` | `{"x": int, "y": int, "hold_ms": int}` |
| `POST` | `/input/double-tap` | `{"x": 360, "y": 800}` | `{"x": int, "y": int}` |
| `POST` | `/input/long-press` | `{"x": 360, "y": 800, "duration_ms": 850}` | `{"x": int, "y": int, "duration_ms": int}` |
| `POST` | `/input/swipe` | `{"x1": 360, "y1": 1200, "x2": 360, "y2": 400, "duration_ms": 380, "human_curve": true}` | `{"points": [[x,y]...], "duration_ms": int}` |
| `POST` | `/input/scroll` | `{"direction": "down", "distance_ratio": 0.52, "duration_ms": 380}` | Resolution-adaptive scroll result |
| `POST` | `/input/type` | `{"text": "你好", "clear_first": false, "wpm_delay": true}` | `{"method": str, "length": int}` |
| `POST` | `/input/key` | `{"key": "HOME"}` | `{"keycode": "KEYCODE_HOME"}` |
| `POST` | `/input/click-element` | `{"mark_id": 3}` or `{"text": "设置", "resource_id": null, "content_desc": null}` | `{"element": UiElement, "tap": {...}}` |
| `POST` | `/input/sequence` | `{"actions": [{"type": "tap", "x": 100, "y": 200}, {"type": "wait", "seconds": 0.5}, {"type": "type", "text": "abc"}]}` | `{"results": [...]}` |
| `GET` | `/apps` | `?third_party_only=true\|false` | `{"packages": [str...]}` |
| `POST` | `/apps/install` | `{"path": "D:\\path\\app.apk", "grant_permissions": true}` | Install result JSON |
| `POST` | `/apps/launch` | `{"package": "com.example.app", "activity": null}` | Launch result JSON |
| `POST` | `/apps/stop` | `{"package": "com.example.app"}` | Stop result JSON |
| `DELETE` | `/apps/{package}` | — | Uninstall result JSON |
| `GET` | `/shared/files` | — | `{"host": [...], "android": [...]}` |
| `POST` | `/shared/push` | `{"path": "relative/file.png"}` | Transfer result JSON |
| `POST` | `/shared/pull` | `{"path": "relative/file.png"}` | Transfer result JSON |
| `POST` | `/shared/sync` | `{}` | `{"pushed": [...], "pulled": [...], "skipped": [...]}` |
| `GET` | `/sim/status` | — | Active profile, PC/SC readers, guest `gsm.*` props |
| `GET` | `/sim/profiles` | — | `{"profiles": [SimProfile...]}` |
| `POST` | `/sim/virtual/apply` | `{"profile_name": "china_mobile"}` or full `SimProfile` JSON | Applied SIM result |
| `POST` | `/sim/virtual/sms` | `{"sender": "10086", "text": "Code 123456"}` | Console output |
| `POST` | `/sim/virtual/call` | `{"action": "call", "phone_number": "13800138000"}` | Console output |
| `GET` | `/sim/physical/readers` | — | `{"pcsc_readers": [...], "usb_modems": [...]}` |
| `POST` | `/sim/physical/sync` | `{"reader_index": 0}` | Physical sync result |
| `POST` | `/sim/physical/apdu` | `{"apdu_hex": "00 A4 00 04 02 2F E2", "reader_name": null}` | `ApduResponse` JSON (`ok`, `sw_hex`, `data_hex`) |
| `GET` | `/network/status` | — | `{"host": {...}, "guest": {...}}` |
| `POST` | `/network/repair` | `{}` | Repair & connectivity diagnosis JSON |
| `GET` | `/system/images` | — | `{"images": [SystemImageSpec...]}` |
| `POST` | `/system/images/install` | `{"package_id": "system-images;android-35;google_apis_playstore;x86_64"}` | Downloads & installs SDK image |
| `POST` | `/system/switch` | `{"system_image": "...", "avd_name": null, "wipe_userdata": true}` | Switches AVD OS image |
| `GET` | `/devices/presets` | — | `{"presets": [...], "locations": [...]}` |
| `POST` | `/devices/presets/apply` | `{"preset_id": "xiaomi_14"}` | Updates hardware dimensions/RAM/DPI |
| `GET` | `/devices/avds` | — | `{"avds": [...]}` |
| `POST` | `/devices/avds/create` | `{"avd_name": "Phone_Play15", "system_image": "...", "preset_id": "flagship_smooth", "force": false}` | Creates isolated AVD |
| `POST` | `/devices/avds/select` | `{"avd_name": "Phone_Play15"}` | Switches active AVD |
| `DELETE` | `/devices/avds/{name}` | — | Deletes inactive AVD |
| `GET` | `/devices/connected` | — | Lists online ADB emulators & physical USB/wireless phones |
| `POST` | `/devices/target` | `{"serial": "R58M...", "persist": false}` | Retargets controller to physical phone or emulator |
| `POST` | `/device/optimize` | `{"compile_apps": true}` | Runs Win11 anti-EcoQoS + Android perf + AOT `speed` compilation |
| `POST` | `/device/location` | `{"city_id": "shanghai"}` or `{"longitude": 121.47, "latitude": 31.23}` | Updates GPS fix & battery environment |

### WebSocket Protocol (`ws://127.0.0.1:8765/ws/agent`)
Send JSON messages; server replies with `{"event": "<action>", ...}`:
- `{"action": "screenshot", "annotate": true}` → `{"event": "screenshot", "image_base64": "..."}`
- `{"action": "tap", "x": 360, "y": 800}` → `{"event": "tap", "result": {...}}`
- `{"action": "swipe", "x1": 360, "y1": 1200, "x2": 360, "y2": 400}` → `{"event": "swipe", "result": {...}}`
- `{"action": "type", "text": "hello"}` → `{"event": "type", "result": {...}}`
- `{"action": "key", "key": "BACK"}` → `{"event": "key", "result": {...}}`

---

## 6. Recommended Agent Control Loop (Best Practices)

For reliable, low-error GUI automation, agents should follow this **Observe → Decide → Act → Verify** loop:

1. **Check readiness**: Call `get_device_status()`. Ensure `emulator.boot_completed == true`. If `false`, call `start_emulator(headless=True, wait_for_boot=True)`.
2. **Observe with Set-of-Mark**: Call `get_screen(annotate=True)`.
   - You receive BOTH the visual PNG with numbered bounding boxes `[1]`, `[2]`, ... AND the structured `interactive_elements` list with exact `text`, `content_desc`, `resource_id`, `bounds`, and `center`.
3. **Prefer semantic/mark targeting over raw coordinates**:
   - First choice: `click_element(mark_id=N)` (or `click_element(text="...")` / `resource_id="..."`).
   - Second choice: `tap(x, y)` using `center` coordinates (default viewport is `720×1600`; always read actual screen dimensions from the screenshot or `bounds` in case orientation rotated to landscape).
4. **Focus before typing**: Tap the target `EditText` element first, wait ~300ms, then call `type_text("...", clear_first=False)`.
   - For Chinese/Unicode strings, `type_text` uses clipboard paste (`cmd clipboard set text` + `KEYCODE_PASTE`) if ADBKeyBoard is not installed. Ensure the target field has focus before calling `type_text`.
5. **Scroll to reveal off-screen controls**: Use `swipe(360, 1250, 360, 450, duration_ms=420)` to scroll down on a `720×1600` portrait screen.
6. **File handoff**: To pass an image/document into an Android app, write it under `<repo_root>\shared\<name>` and call `push_shared_file("<name>")` (appears in `/sdcard/AndroidSimShared/<name>` and Android Gallery/Files). Never use absolute paths or `..` traversal in `relative_path`.

### Minimal Python SDK Example
```python
from androidsim.automation.controller import DeviceController

ctrl = DeviceController()
if not ctrl.adb.is_boot_completed():
    ctrl.start_device(headless=True, wait_for_boot=True)

elements = ctrl.get_ui_elements(interactive_only=True)
ctrl.click_element(text="设置")
png_bytes = ctrl.screenshot_bytes(annotate=True)
```

---

## 7. Configuration Reference & Operational Invariants

### Key Settings (`config/default.json`)
- **Hardware**: `ram_mb: 6144`, `cores: 6`, `vm_heap_mb: 512`, `cache_partition_mb: 512`, `screen_width: 720`, `screen_height: 1600`, `screen_dpi: 320`, `gpu_mode: "host"`, `accel_mode: "auto"`, `data_partition_mb: 10240`, `performance_tuning: true`.
- **Locale**: `timezone: "Asia/Shanghai"`, `language: "zh"`, `country: "CN"`, `use_24_hour: true`, `auto_apply_on_boot: true`.
- **Sandbox**:
  - `isolated_avd_home: true` (`ANDROID_AVD_HOME=<repo_root>\runtime\avd`, `ANDROID_EMULATOR_HOME=<repo_root>\runtime\emulator_home`).
  - `bind_localhost_only: true` (`-port 5554`, `ANDROID_ADB_SERVER_ADDRESS=127.0.0.1`).
  - `disable_host_audio: false` (virtual speaker enabled so Android `AudioTrack` video playback clock works; host microphone remains isolated via `hw.audioInput=no` and omitting `-allow-host-audio`).
  - `disable_host_camera: true` (`-camera-back none -camera-front none`).
  - `max_shared_file_mb: 512`, `blocked_extensions: [".exe", ".bat", ".cmd", ".ps1", ".vbs", ".msi", ".dll", ".scr"]`.
- **Network**:
  - `mode`: `"direct_nat"` (default; no `-http-proxy`, passes `-wifi-user-mode-options ipv6=off`, `-dns-server 223.5.5.5,119.29.29.29,8.8.8.8`, `-netspeed 5g`, and runs `repair_guest_connectivity()` on boot).
  - Other modes: `"wifi_tap_bridge"` (`-wifi-tap AndroidSimTAP`), `"usb_wifi"` (`-usb-passthrough vendorid=...,productid=...`), `"proxy_nat"` (`-http-proxy`).
- **SIM**: `mode: "hybrid"`, `default_profile: "china_mobile"` (`network_type: "5g"`).

### Critical Invariants (Do Not Break When Extending)
1. **Emulator CLI flag rules (Emulator 37.3+)**:
   - `-phone-number` MUST contain decimal digits only (strip `+`, `-`, spaces).
   - `-accel` ONLY accepts `auto`, `on`, or `off` (never `whpx`).
   - Use `-port 5554` (NEVER `-ports 5554,5555`, which breaks ADB auto-discovery).
   - When `gpu_mode == "host"` and `headless == True`, use `-qt-hide-window` (NOT `-no-window`, which downgrades RTX GPU to CPU SwiftShader/Lavapipe).
   - Keep `-feature -GLDirectMem,-GLPipeChecksum,-HardwareDecoder,NoDeviceFrame` so Android 14 HEVC/H.265 video playback does not freeze/black-screen on `c2.goldfish`.
   - When `configure_avd_hardware()` modifies `config.ini`, launch once with `-no-snapshot-load` so stale QuickBoot snapshots do not mask new RAM/CPU/heap settings.
2. **Win32 GUI Merge**:
   - Never use cross-process `SetParent` + `WS_CHILD` on `qemu-system-x86_64.exe` (breaks NVIDIA OpenGL/Vulkan DWM swapchain -> blank viewport). Always use borderless `WS_POPUP` + `WS_EX_TOOLWINDOW` + `GWLP_HWNDPARENT` owner binding (`NativeEmulatorHostWidget`).
3. **Known Platform Boundaries**:
   - `AndroidWifi` (`VirtioWifi`) reports 2.4 GHz channel metadata in AOSP even though actual throughput runs at host 5GHz/LAN speed; true 5GHz Wi-Fi scanning requires physical USB Wi-Fi passthrough (`usb_wifi` mode).
   - Virtual SMS (`send_virtual_sms`) is local simulation only and cannot receive carrier OTP SMS.
   - Commercial apps with strict server-side device integrity / anti-emulator checks (e.g., Douyin login) may reject standard AOSP `x86_64` `google_apis` emulators. To target a physical USB-connected Android device instead, point `AdbClient.serial` / `DeviceController` to the physical device serial (`adb devices`).
