<#
.SYNOPSIS
    Configure a Windows 11 TAP-Windows adapter ('AndroidSimTAP') for independent bridged Wi-Fi
    networking (`-wifi-tap AndroidSimTAP`) in AndroidSim.
.DESCRIPTION
    Run in an Administrator PowerShell window.
    1. Checks whether OpenVPN TAP-Windows6 virtual adapter is installed (can auto-install via winget).
    2. Renames the TAP adapter to 'AndroidSimTAP' (or prints exact adapter name).
    3. Guides/enables bridging or ICS (Internet Connection Sharing) with your physical WLAN adapter
       so the Android emulator obtains its own independent LAN IP from your external Wi-Fi router.
#>
param(
    [string]$TapName = "AndroidSimTAP",
    [switch]$InstallTapDriver
)

$ErrorActionPreference = "Stop"
Write-Host "=== AndroidSim 独立无线桥接 (TAP-Windows) 配置助手 ===" -ForegroundColor Cyan

$tapAdapters = Get-NetAdapter -ErrorAction SilentlyContinue | Where-Object {
    $_.InterfaceDescription -match "TAP-Windows|OpenVPN"
}

if (-not $tapAdapters) {
    Write-Host "未检测到 TAP-Windows6 虚拟网卡驱动。" -ForegroundColor Yellow
    if ($InstallTapDriver) {
        Write-Host "正在尝试通过 winget 安装 OpenVPN TAP-Windows6..." -ForegroundColor Cyan
        winget install --id OpenVPNTechnologies.TAP-Windows --accept-package-agreements --accept-source-agreements
        $tapAdapters = Get-NetAdapter -ErrorAction SilentlyContinue | Where-Object {
            $_.InterfaceDescription -match "TAP-Windows|OpenVPN"
        }
    } else {
        Write-Host "请先运行以下管理员命令安装 TAP-Windows6 驱动后重试：" -ForegroundColor Yellow
        Write-Host "  powershell -ExecutionPolicy Bypass -File $PSCommandPath -InstallTapDriver" -ForegroundColor White
        exit 0
    }
}

$tap = $tapAdapters | Select-Object -First 1
if (-not $tap) {
    throw "仍未检测到 TAP-Windows 网卡，请重启后重试。"
}

if ($tap.Name -ne $TapName) {
    Write-Host "将 TAP 网卡 '$($tap.Name)' 重命名为 '$TapName'..." -ForegroundColor Cyan
    Rename-NetAdapter -Name $tap.Name -NewName $TapName
}

$wifi = Get-NetAdapter -ErrorAction SilentlyContinue | Where-Object {
    ($_.Status -eq "Up") -and ($_.Name -match "WLAN|Wi-Fi" -or $_.InterfaceDescription -match "Wireless|Wi-Fi|AX|802\.11")
} | Select-Object -First 1

Write-Host ""
Write-Host "已就绪的 TAP 网卡: $TapName" -ForegroundColor Green
if ($wifi) {
    Write-Host "检测到物理无线网卡: $($wifi.Name) ($($wifi.InterfaceDescription))" -ForegroundColor Green
}
Write-Host ""
Write-Host "最后一步（Windows 11 共享物理无线网络给 $TapName）：" -ForegroundColor Cyan
Write-Host "  1. 按 Win+R 输入 ncpa.cpl 打开“网络连接”"
Write-Host "  2. 右键物理无线网卡 ($($wifi.Name)) -> 属性 -> 共享"
Write-Host "  3. 勾选“允许其他网络用户通过此计算机的 Internet 连接来连接”，下拉选择 '$TapName' -> 确定"
Write-Host "     (注：若路由器与无线网卡支持二层桥接，也可以同时选中 '$($wifi.Name)' 与 '$TapName' 右键 -> 桥接)"
Write-Host "  4. 回到 AndroidSim 桌面窗口，将联网模式切换为【TAP 桥接独立外部无线网】，点击【应用模式并重启】即可。"
