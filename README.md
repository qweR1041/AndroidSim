# AndroidSim

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Platform: Windows 11](https://img.shields.io/badge/Platform-Windows%2011-0078D4.svg)](#2-环境要求与快速开始)
[![Python: 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](pyproject.toml)
[![MCP: 31 Tools](https://img.shields.io/badge/MCP-31%20Tools-10B981.svg)](AGENT_DOCS.md)

**AndroidSim** 是一套专为 **Windows 11** 打造的沙箱隔离安卓手机模拟器及 AI Agent 自动化控制平台。  
它基于 **AOSP Android Emulator (QEMU2 + WHPX 硬件加速 + 独显直出)**，集成 **单窗口 60 FPS 桌面图形客户端、本机沙箱隔离、多模式无线联网、双向共享文件夹互传、混合 SIM 卡子系统（虚拟 SIM + Windows PC/SC 读卡器实体 SIM + USB 4G 模块）**，并内置面向 AI Agent 的 **拟人化操控接口（FastMCP Server + HTTP REST / WebSocket + Set-of-Mark 视觉标注）**。

> **AI Agent 专用接口与架构文档**：请直接阅读 [`AGENT_DOCS.md`](AGENT_DOCS.md)。

---

## 1. 核心特性

| 模块 | 功能亮点 | 核心源码 |
| :--- | :--- | :--- |
| **60 FPS 单窗口桌面端** | PyQt5 桌面控制台 + Win32 无边框从属窗口融合（`GWLP_HWNDPARENT`），保留独显 60 FPS 硬件交换链；支持键鼠直控、滚轮翻页、中文输入法/剪贴板粘贴、拖放 APK 即装、拖放文件即传 | [`src/androidsim/gui/`](src/androidsim/gui/) |
| **系统修改与多设备切换** | 一键下载并切换 **Android 12–15 官方系统镜像**（含 **Google Play 正式签名 `user/release-keys` 版**、32+64 位兼容版、轻量 AOSP 版）；支持多虚拟实例管理、6 套主流真机规格预设，以及**一键接管 USB / 无线实体真机** | [`src/androidsim/device_manager.py`](src/androidsim/device_manager.py) |
| **本机沙箱隔离** | 独立 `ANDROID_AVD_HOME` / `ANDROID_EMULATOR_HOME`（位于 `runtime/`，不污染 `%USERPROFILE%\.android`）；仅绑定本地回环端口；隔离宿主机物理麦克风与摄像头；共享目录强制路径穿越校验、文件大小预检与高危可执行扩展名拦截 | [`src/androidsim/sandbox.py`](src/androidsim/sandbox.py) |
| **双向共享文件夹** | `watchdog` 实时监听宿主机 `shared/` 与安卓 `/sdcard/AndroidSimShared` 双向增量同步，持久化同步指纹，推送后自动触发 Android `MEDIA_SCANNER` | [`src/androidsim/shared_folder.py`](src/androidsim/shared_folder.py) |
| **4 种无线联网模式** | 支持 **直连物理无线网关 (`direct_nat`)**（自动修复国内 Captive Portal `NET_CAPABILITY_VALIDATED` 误报无网络）、**TAP 桥接独立外部无线网 (`-wifi-tap`)**、**USB 无线网卡硬件直通 (`-usb-passthrough`)** 及 **系统代理 (`proxy_nat`)** | [`src/androidsim/network.py`](src/androidsim/network.py), [`scripts/setup_wifi_bridge.ps1`](scripts/setup_wifi_bridge.ps1) |
| **混合 SIM 子系统** | 内置软件虚拟 SIM（移动/联通/电信 5G NR 预设、虚拟短信注入、模拟来电）+ 零 C++ 编译依赖 `ctypes` 绑定 Windows `winscard.dll` 读取物理 CCID 读卡器实体 SIM (ICCID/IMSI/APDU) + USB 4G 模块 AT 串口识别 + `SoftSimCard` | [`src/androidsim/sim/`](src/androidsim/sim/) |
| **真机级环境与深度流畅度** | 虚拟前后双摄（`virtualscene` + `emulated`，不访问宿主摄像头但满足扫码/相机特性校验）、全套传感器、国内城市 GPS 定位、自然电池状态；启用 ASG 零拷贝图形环、解除 Win11 EcoQoS 后台降频、USAP 预热池与一键全量 App AOT 机器码编译 | [`src/androidsim/emulator.py`](src/androidsim/emulator.py), [`scripts/optimize_windows_perf.ps1`](scripts/optimize_windows_perf.ps1) |
| **Agent 拟人化自动化接口** | **FastMCP (`stdio`, 31 个工具)** + **HTTP REST & WebSocket API**；提供单趟原子 Set-of-Mark 标注截图 + UI 树、高斯微抖动点击、三次贝塞尔曲线滑动、分辨率自适应滚动、中文输入与 DeepLink 唤起 | [`src/androidsim/automation/`](src/androidsim/automation/), [`src/androidsim/mcp/`](src/androidsim/mcp/), [`src/androidsim/api/`](src/androidsim/api/) |

---

## 2. 环境要求与快速开始

### 前置条件
1. **Windows 11 (x64)**，BIOS 开启虚拟化（VT-x / AMD-V），并在管理员 PowerShell 中启用 **Windows 虚拟机监控程序平台 (WHPX)**：
   ```powershell
   Enable-WindowsOptionalFeature -Online -FeatureName HypervisorPlatform -All
   ```
   *(首次开启后请按提示重启电脑。)*
2. **Python 3.10+** 与 **JDK 17+**（Android `sdkmanager` 需要 Java 17+）。

### 第一步：克隆仓库并一键初始化 SDK 与默认沙箱设备
```powershell
git clone https://github.com/qweR1041/AndroidSim.git
cd AndroidSim

# 环境体检
powershell -ExecutionPolicy Bypass -File .\scripts\check_env.ps1

# 自动安装 Python 依赖、下载官方 Android Emulator 与系统镜像，并创建隔离虚拟手机
powershell -ExecutionPolicy Bypass -File .\scripts\setup_sdk.ps1
```

*(可选，强烈推荐)* 在管理员 PowerShell 运行一次宿主机性能优化脚本（将 `runtime/` 与 `sdk/` 加入 Windows Defender 排除列表以消除虚拟磁盘扫描卡顿，并将 QEMU 绑定至高性能独显）：
```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\optimize_windows_perf.ps1
```

### 第二步：启动 60 FPS 桌面图形窗口
直接双击 [`scripts\launch_gui.bat`](scripts/launch_gui.bat)，或运行：
```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\launch_gui.ps1 -AutoStart
```

---

## 3. Agent 接入指南（MCP & HTTP/WebSocket）

### A. 挂载 FastMCP Server（Claude Desktop / Cursor / Antigravity 等）
```json
{
  "mcpServers": {
    "androidsim": {
      "command": "python",
      "args": ["-m", "androidsim.cli", "mcp"],
      "env": {
        "PYTHONPATH": "C:\\path\\to\\AndroidSim\\src"
      }
    }
  }
}
```

### B. 启动独立 HTTP REST + WebSocket 服务（默认 `http://127.0.0.1:8765`）
```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\start_emulator.ps1 -Headless
```
常用接口示例：
- `GET /screen/perception?annotate=true` — 单趟获取 Set-of-Mark 标注截图 + 可交互控件树 + 屏幕宽高
- `POST /input/click-element` `{"mark_id": 3}` 或 `{"text": "设置"}` — 拟人化点击目标控件
- `POST /input/scroll` `{"direction": "down"}` — 分辨率自适应拟人化滚动
- `POST /input/type` `{"text": "你好 AndroidSim"}` — 拟人化输入（原生兼容中文）
- `POST /apps/install` `{"path": "C:\\path\\demo.apk"}`（支持 `.apk` / `.apks` / `.xapk`）
- `POST /system/switch` / `POST /devices/target` — 切换 Android 系统版本或接管 USB 实体真机

完整的 31 个 MCP 工具签名、全部 REST 路由表与 WebSocket 协议请参阅 **[`AGENT_DOCS.md`](AGENT_DOCS.md)**。

---

## 4. 运行单元测试

项目包含 28 项离线单元测试（覆盖沙箱路径防护、远程文件预检、SIM BCD/SoftSIM APDU/PC-SC、拟人化轨迹、SoM 视觉标注、多设备与系统切换、PyQt5 离屏 GUI、HTTP API 与 MCP 注册）：

```powershell
$env:PYTHONPATH = "$PWD\src"
python -m unittest discover -s tests -v
```

---

## 5. 致谢与参考开源生态
- **AOSP Android Emulator (QEMU2 / Goldfish / Ranchu / gfxstream)** & **Android SDK Command-Line Tools**
- **AOSP `reference-ril` & ISO/IEC 7816-4 智能卡规范**
- **UIAutomator / Set-of-Mark (SoM) 视觉提示方法 / Model Context Protocol (`mcp` Python SDK)**

---

## 6. License

本项目基于 [MIT License](LICENSE) 开源。
