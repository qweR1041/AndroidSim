"""Multi-mode wireless networking, host adapter inspection, and Android connectivity repair."""

from __future__ import annotations

import ipaddress
import json
import subprocess
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Any

from .adb import AdbClient
from .config import AndroidSimConfig


@dataclass
class HostAdapterInfo:
    name: str
    description: str
    interface_type: str
    status: str
    ipv4: str | None = None
    gateway: str | None = None
    dns_servers: list[str] = field(default_factory=list)
    is_tap: bool = False
    is_wireless: bool = False


@dataclass
class HostNetworkInfo:
    default_gateway: str | None = None
    interface_alias: str | None = None
    host_ip: str | None = None
    dns_servers: list[str] = field(default_factory=list)
    http_proxy: str | None = None
    wireless_adapter: str | None = None
    tap_adapters: list[str] = field(default_factory=list)


class NetworkManager:
    """Manages Emulator networking modes: Direct NAT, Proxy NAT, TAP Wi-Fi Bridge, and USB Wi-Fi Passthrough."""

    def __init__(self, config: AndroidSimConfig) -> None:
        self.config = config
        self.net_cfg = config.network

    def list_host_adapters(self) -> list[HostAdapterInfo]:
        """Enumerate Windows 11 network adapters including physical Wi-Fi and TAP-Windows adapters."""
        ps_script = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$out = @()
foreach ($nic in [System.Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces()) {
    if ($nic.NetworkInterfaceType -eq 'Loopback') { continue }
    $props = $nic.GetIPProperties()
    $gw = $props.GatewayAddresses | ForEach-Object { $_.Address.ToString() } | Where-Object { $_ -match '^\d+\.\d+\.\d+\.\d+$' } | Select-Object -First 1
    $ip = $props.UnicastAddresses | ForEach-Object { $_.Address.ToString() } | Where-Object { $_ -match '^\d+\.\d+\.\d+\.\d+$' } | Select-Object -First 1
    $dns = @($props.DnsAddresses | ForEach-Object { $_.Address.ToString() } | Where-Object { $_ -match '^\d+\.\d+\.\d+\.\d+$' })
    $out += [PSCustomObject]@{
        name = $nic.Name
        description = $nic.Description
        interface_type = $nic.NetworkInterfaceType.ToString()
        status = $nic.OperationalStatus.ToString()
        ipv4 = $ip
        gateway = $gw
        dns_servers = $dns
    }
}
$out | ConvertTo-Json -Compress
"""
        adapters: list[HostAdapterInfo] = []
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_script],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=8.0,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if proc.returncode == 0 and proc.stdout.strip():
                raw = json.loads(proc.stdout.strip())
                if isinstance(raw, dict):
                    raw = [raw]
                for item in raw:
                    name = str(item.get("name", ""))
                    desc = str(item.get("description", ""))
                    itype = str(item.get("interface_type", ""))
                    dns_raw = item.get("dns_servers") or []
                    if isinstance(dns_raw, str):
                        dns_raw = [dns_raw]
                    low = (name + " " + desc).lower()
                    is_tap = "tap-windows" in low or "tap" in name.lower() or "openvpn" in low
                    is_wifi = "wireless" in itype.lower() or "wi-fi" in low or "wlan" in low
                    adapters.append(
                        HostAdapterInfo(
                            name=name,
                            description=desc,
                            interface_type=itype,
                            status=str(item.get("status", "")),
                            ipv4=item.get("ipv4"),
                            gateway=item.get("gateway"),
                            dns_servers=[d for d in dns_raw if self._is_valid_ipv4(d)],
                            is_tap=is_tap,
                            is_wireless=is_wifi,
                        )
                    )
        except Exception:
            pass
        return adapters

    def detect_host_network(self) -> HostNetworkInfo:
        """Inspect active Windows 11 wireless/LAN gateway, DNS, TAP interfaces, and WinINET proxy."""
        info = HostNetworkInfo()
        adapters = self.list_host_adapters()
        info.tap_adapters = [a.name for a in adapters if a.is_tap]

        up_with_gw = [a for a in adapters if a.status == "Up" and a.gateway]
        # Prefer real physical wireless / ethernet over synthetic TUN (198.18.x.x fake-IP)
        physical = [
            a
            for a in up_with_gw
            if not (a.gateway and a.gateway.startswith("198.18."))
            and "mihomo" not in a.name.lower()
            and "clash" not in a.name.lower()
        ]
        chosen = physical[0] if physical else (up_with_gw[0] if up_with_gw else None)
        wifi_up = [a for a in adapters if a.is_wireless and a.status == "Up"]
        if wifi_up:
            info.wireless_adapter = wifi_up[0].name

        if chosen:
            info.default_gateway = chosen.gateway
            info.interface_alias = chosen.name
            info.host_ip = chosen.ipv4
            info.dns_servers = [d for d in chosen.dns_servers if not d.startswith("198.18.")]

        # Read Windows WinINET proxy
        try:
            proc = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    "$i=Get-ItemProperty -Path 'HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Internet Settings' -ErrorAction SilentlyContinue; if($i -and $i.ProxyEnable -eq 1){$i.ProxyServer}",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=4.0,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if proc.returncode == 0 and proc.stdout.strip():
                info.http_proxy = self._normalize_proxy_for_emulator(proc.stdout.strip())
        except Exception:
            pass

        if not info.dns_servers:
            info.dns_servers = ["223.5.5.5", "119.29.29.29", "8.8.8.8"]
        return info

    @staticmethod
    def _is_valid_ipv4(addr: str) -> bool:
        try:
            ipaddress.IPv4Address(addr)
            return True
        except ValueError:
            return False

    @staticmethod
    def _normalize_proxy_for_emulator(proxy_str: str) -> str:
        """Normalize Windows WinINET proxy string for host-side `emulator -http-proxy`."""
        if "=" in proxy_str and ";" in proxy_str:
            parts = dict(item.split("=", 1) for item in proxy_str.split(";") if "=" in item)
            proxy_str = parts.get("http") or parts.get("https") or next(iter(parts.values()), "")
        if "://" not in proxy_str:
            proxy_str = f"http://{proxy_str}"
        parsed = urllib.parse.urlparse(proxy_str)
        host = parsed.hostname or ""
        if host in {"localhost", "::1"}:
            netloc = f"127.0.0.1:{parsed.port}" if parsed.port else "127.0.0.1"
            return urllib.parse.urlunparse(parsed._replace(netloc=netloc))
        return proxy_str

    @staticmethod
    def _parse_usb_vid_pid(vid_pid: str) -> tuple[str, str] | None:
        raw = vid_pid.strip().lower().replace("0x", "")
        if ":" not in raw:
            return None
        vid, pid = raw.split(":", 1)
        if len(vid) == 4 and len(pid) == 4:
            try:
                int(vid, 16)
                int(pid, 16)
                return f"0x{vid}", f"0x{pid}"
            except ValueError:
                return None
        return None

    def build_emulator_flags(self) -> list[str]:
        """Generate Emulator CLI flags for the selected networking mode."""
        flags: list[str] = []
        mode = self.net_cfg.mode

        # Mode 1: Bridged TAP interface for Virtio Wi-Fi (independent DHCP LAN IP on external router!)
        if mode == "wifi_tap_bridge":
            tap_name = self.net_cfg.wifi_tap_interface.strip()
            if tap_name:
                flags.extend(["-wifi-tap", tap_name])
                return flags

        # Mode 2: Physical USB Wi-Fi dongle passthrough
        if mode == "usb_wifi":
            parsed = self._parse_usb_vid_pid(self.net_cfg.usb_wifi_vid_pid)
            if parsed:
                vid, pid = parsed
                flags.extend(["-usb-passthrough", f"vendorid={vid},productid={pid}"])

        # Modes: direct_nat / proxy_nat (and fallback)
        host_net = self.detect_host_network()

        if self.net_cfg.disable_ipv6:
            flags.extend(["-wifi-user-mode-options", "ipv6=off"])

        dns_list = [d for d in self.net_cfg.custom_dns_servers if self._is_valid_ipv4(d)]
        if not dns_list and self.net_cfg.auto_detect_dns:
            dns_list = host_net.dns_servers[:4]
        if dns_list:
            flags.extend(["-dns-server", ",".join(dns_list[:4])])

        # Only enable -http-proxy when explicitly in proxy_nat mode (prevents UDP/QUIC drops in direct_nat!)
        if mode == "proxy_nat":
            proxy = self.net_cfg.http_proxy.strip()
            if not proxy and host_net.http_proxy:
                proxy = host_net.http_proxy
            if proxy:
                flags.extend(["-http-proxy", proxy])
        elif self.net_cfg.auto_detect_proxy and self.net_cfg.http_proxy.strip():
            flags.extend(["-http-proxy", self.net_cfg.http_proxy.strip()])

        if self.net_cfg.speed and self.net_cfg.speed != "full":
            flags.extend(["-netspeed", self.net_cfg.speed])
        if self.net_cfg.delay and self.net_cfg.delay != "none":
            flags.extend(["-netdelay", self.net_cfg.delay])
        return flags

    def repair_guest_connectivity(self, adb: AdbClient) -> dict[str, Any]:
        """Fix Android 'Connected, no internet' (NET_CAPABILITY_VALIDATED) and clear stale proxies."""
        if not adb.is_online():
            return {"repaired": False, "reason": "模拟器未在线"}

        commands = [
            # Use reachable 204 endpoints so ConnectivityManager validates wlan0 instead of failing on gstatic
            "settings put global captive_portal_mode 0",
            "settings put global captive_portal_detection_enabled 0",
            "settings put global captive_portal_http_url http://connect.rom.miui.com/generate_204",
            "settings put global captive_portal_https_url https://connect.rom.miui.com/generate_204",
            "settings put global captive_portal_fallback_url http://connect.rom.miui.com/generate_204",
            "settings put global private_dns_mode off",
            "settings delete global http_proxy",
            "settings delete global global_http_proxy_host",
            "settings delete global global_http_proxy_port",
            "svc data enable",
        ]
        batch_res = adb.shell_batch(commands, timeout=12.0)

        # Cycle Wi-Fi once so Android re-evaluates NetworkCapabilities with validated internet state
        adb.shell("svc wifi disable && sleep 1 && svc wifi enable", timeout=10.0)
        time.sleep(1.5)

        diag = self.diagnose_guest_connectivity(adb)
        return {
            "repaired": True,
            "applied_count": len(commands) if batch_res.ok else 0,
            "diagnosis": diag,
        }

    def diagnose_guest_connectivity(self, adb: AdbClient) -> dict[str, Any]:
        """Verify DNS resolution, Android NetworkCapabilities validation, and external HTTP reachability."""
        if not adb.is_online():
            return {"online": False}
        caps = adb.shell("dumpsys connectivity | grep -E 'VALIDATED|WIFI|CELLULAR|LinkAddresses' | head -n 12")
        ping_ip = adb.shell("ping -c 1 -W 3 223.5.5.5", timeout=8.0)
        ping_domain = adb.shell("ping -c 1 -W 3 www.baidu.com", timeout=8.0)
        dns1 = adb.shell("getprop net.dns1")
        dns2 = adb.shell("getprop net.dns2")
        validated = "VALIDATED" in (caps.stdout or "")
        return {
            "online": True,
            "android_validated": validated,
            "dns1": dns1.stdout if dns1.ok else "",
            "dns2": dns2.stdout if dns2.ok else "",
            "ping_223_5_5_5": ping_ip.ok,
            "ping_baidu_dns": ping_domain.ok,
            "connectivity_summary": caps.stdout if caps.ok else "",
        }

    def get_guest_network_status(self, adb: AdbClient) -> dict[str, object]:
        """Inspect Android-side routes, DNS, mode, and external reachability."""
        host_info = self.detect_host_network()
        ip_route = adb.shell("ip route")
        wifi_ip = adb.shell("ip -4 addr show wlan0")
        eth_ip = adb.shell("ip -4 addr show eth0")
        dns_prop = adb.shell("getprop net.dns1")
        ping_gw = adb.shell("ping -c 1 -W 2 10.0.2.2")
        return {
            "mode": self.net_cfg.mode,
            "wifi_tap_interface": self.net_cfg.wifi_tap_interface,
            "host_gateway": host_info.default_gateway,
            "host_interface": host_info.interface_alias,
            "host_wireless_adapter": host_info.wireless_adapter,
            "host_tap_adapters": host_info.tap_adapters,
            "host_ip": host_info.host_ip,
            "host_dns": host_info.dns_servers,
            "host_proxy_detected": host_info.http_proxy,
            "guest_routes": ip_route.stdout if ip_route.ok else "",
            "guest_wlan0": wifi_ip.stdout if wifi_ip.ok else "",
            "guest_eth0": eth_ip.stdout if eth_ip.ok else "",
            "guest_dns1": dns_prop.stdout if dns_prop.ok else "",
            "slirp_gateway_reachable": ping_gw.ok,
        }
