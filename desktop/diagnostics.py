"""
One-Click LAN / Port / Firewall / DXGI / Bluetooth / USB Self-Diagnostics for My Computer (v2.2.0).

Pure Python stdlib only. Produces structured green/yellow/red health checks with concise
Chinese remediation hints for desktop UI & tablet troubleshooting.
"""

from __future__ import annotations
import logging as _mc_logging
_mc_logger = _mc_logging.getLogger(__name__)

import ipaddress
import os
import platform
import socket
import subprocess
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

IS_WINDOWS: bool = platform.system() == "Windows"
CREATE_NO_WINDOW: int = 0x08000000 if IS_WINDOWS else 0
DEFAULT_PORTS: Tuple[int, ...] = (19800, 19801, 19802)


def is_rfc1918_ipv4(ip_str: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip_str)
        return isinstance(addr, ipaddress.IPv4Address) and addr.is_private and not addr.is_loopback and not addr.is_link_local
    except ValueError:
        return False


def check_local_port(port: int, host: str = "127.0.0.1", timeout: float = 0.25) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        return s.connect_ex((host, int(port))) == 0
    except Exception:
        return False
    finally:
        try:
            s.close()
        except Exception as _exc:
            _mc_logger.debug("suppressed %s at diagnostics.py:41: %s", type(_exc).__name__, _exc)


def discover_lan_ipv4s() -> List[str]:
    found: List[str] = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("10.255.255.255", 1))
            ip = s.getsockname()[0]
            if is_rfc1918_ipv4(ip) and ip not in found:
                found.append(ip)
        finally:
            s.close()
    except Exception as _exc:
        _mc_logger.debug("suppressed %s at diagnostics.py:56: %s", type(_exc).__name__, _exc)
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if is_rfc1918_ipv4(ip) and ip not in found:
                found.append(ip)
    except Exception as _exc:
        _mc_logger.debug("suppressed %s at diagnostics.py:63: %s", type(_exc).__name__, _exc)
    return found


def check_windows_firewall_rules(ports: Sequence[int] = DEFAULT_PORTS) -> Tuple[str, str]:
    if not IS_WINDOWS:
        return "yellow", "非 Windows 环境，跳过系统防火墙规则检测"
    try:
        sys32 = os.path.join(os.environ.get("SystemRoot", "").strip() or r"C:\Windows", "System32")
        try:
            import ctypes
            buf = ctypes.create_unicode_buffer(32768)
            n = ctypes.windll.kernel32.GetSystemDirectoryW(buf, len(buf))
            if 0 < n < len(buf) and buf.value.strip():
                sys32 = buf.value.strip()
        except Exception as _exc:
            _mc_logger.debug("suppressed %s at diagnostics.py:79: %s", type(_exc).__name__, _exc)
        netsh_exe = os.path.join(sys32, "netsh.exe")
        res = subprocess.run(
            [netsh_exe, "advfirewall", "firewall", "show", "rule", "name=all", "dir=in"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3,
            creationflags=CREATE_NO_WINDOW,
        )
        out = (res.stdout or "").lower()
        has_mycomputer = ("my computer" in out) or ("pivotlink" in out) or any(str(p) in out for p in ports)
        if has_mycomputer:
            return "green", "已检测到 My Computer 入站放行规则"
        return "yellow", "未检测到专用防火墙放行规则，若平板连不上请在 Windows 防火墙允许「专用网络」访问"
    except Exception:
        return "yellow", "无法读取防火墙规则（可能权限受限），如连不上请手动放行 19801/19802 端口"


def run_diagnostics(
    ports: Sequence[int] = DEFAULT_PORTS,
    port_checker: Optional[Callable[[int], bool]] = None,
    lan_ips: Optional[List[str]] = None,
    dxgi_probe: Optional[Callable[[], Tuple[bool, str]]] = None,
    bt_status: Optional[Dict[str, Any]] = None,
    usb_status: Optional[Dict[str, Any]] = None,
    firewall_probe: Optional[Callable[[], Tuple[str, str]]] = None,
) -> Dict[str, Any]:
    t0 = time.perf_counter()
    checks: List[Dict[str, Any]] = []

    p_check = port_checker or (lambda p: check_local_port(p))
    port_results = {int(p): bool(p_check(int(p))) for p in ports}
    all_ports_ok = all(port_results.values())
    any_port_ok = any(port_results.values())
    checks.append({
        "id": "ports",
        "title": "本地服务端口 (19800/19801/19802)",
        "level": "green" if all_ports_ok else ("yellow" if any_port_ok else "red"),
        "detail": ", ".join(f"{p}:{'正常' if ok else '未监听'}" for p, ok in port_results.items()),
        "hint": "" if all_ports_ok else "请确认 My Computer 电脑端服务已启动且端口未被其他程序占用。",
    })

    ips = lan_ips if lan_ips is not None else discover_lan_ipv4s()
    checks.append({
        "id": "lan",
        "title": "局域网 IPv4 (RFC1918)",
        "level": "green" if ips else "red",
        "detail": ", ".join(ips) if ips else "未检测到内网 IP",
        "hint": "" if ips else "电脑未连接 Wi-Fi/局域网；可改用 USB 有线直连或蓝牙无网通道。",
    })

    fw_level, fw_detail = firewall_probe() if firewall_probe else check_windows_firewall_rules(ports)
    checks.append({
        "id": "firewall",
        "title": "Windows 防火墙",
        "level": fw_level,
        "detail": fw_detail,
        "hint": "" if fw_level == "green" else "校园网或公共网络下建议把当前 Wi-Fi 设为「专用网络」并放行 19801/19802。",
    })

    if dxgi_probe is not None:
        dxgi_ok, dxgi_msg = dxgi_probe()
    else:
        try:
            from dxgi_capture import is_dxgi_available
            dxgi_ok, dxgi_msg = is_dxgi_available(0)
        except Exception as exc:
            dxgi_ok, dxgi_msg = False, f"DXGI 模块未加载 ({exc})"
    checks.append({
        "id": "dxgi",
        "title": "无线副屏抓屏引擎 (DXGI)",
        "level": "green" if dxgi_ok else "yellow",
        "detail": dxgi_msg,
        "hint": "" if dxgi_ok else "当前会自动回退到 GDI 兼容抓屏，不影响使用。",
    })

    if bt_status is not None:
        bt = bt_status
    else:
        bt_supported_fallback = False
        try:
            import bt_bridge
            bt_supported_fallback = bool(getattr(bt_bridge, "BT_SUPPORTED", False))
        except Exception as _exc:
            _mc_logger.debug("suppressed %s at diagnostics.py:165: %s", type(_exc).__name__, _exc)
        bt = {"supported": bt_supported_fallback, "running": False}
    bt_sup = bool(bt.get("supported"))
    bt_run = bool(bt.get("running"))
    checks.append({
        "id": "bluetooth",
        "title": "蓝牙无网通道 (SPP)",
        "level": "green" if bt_run else ("yellow" if bt_sup else "red"),
        "detail": (
            f"运行中 (通道 {bt.get('channel', '?')})" if bt_run
            else ("硬件支持，未开启" if bt_sup else "当前系统不支持蓝牙 SPP")
        ),
        "hint": "" if bt_run else ("校园网隔离时可在首页打开蓝牙开关做键鼠/剪贴板直连。" if bt_sup else "请确认电脑蓝牙已开启。"),
    })

    usb = usb_status or {"adbAvailable": False, "active": False, "devices": []}
    usb_active = bool(usb.get("active"))
    usb_adb = bool(usb.get("adbAvailable"))
    checks.append({
        "id": "usb",
        "title": "USB 有线直连 (adb reverse)",
        "level": "green" if usb_active else "yellow",
        "detail": (
            "已建立 127.0.0.1 有线隧道" if usb_active
            else ("adb 就绪，未连接设备或未开启隧道" if usb_adb else "未检测到 adb")
        ),
        "hint": "" if usb_active else "插上数据线并开启平板 USB 调试后，可一键切有线极速副屏。",
    })

    levels = [c["level"] for c in checks]
    overall = "red" if "red" in levels else ("yellow" if "yellow" in levels else "green")
    return {
        "ok": True,
        "overall": overall,
        "elapsedMs": round((time.perf_counter() - t0) * 1000.0, 2),
        "checks": checks,
    }
