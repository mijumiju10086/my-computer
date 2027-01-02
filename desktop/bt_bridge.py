"""
Zero-Wi-Fi Bluetooth SPP (RFCOMM) Companion Channel for My Computer.
Designed for campus/corporate networks with AP isolation or completely offline environments.
- Uses Windows 10/11 native Python `socket.AF_BLUETOOTH` + `socket.BTPROTO_RFCOMM` (zero drivers).
- Supports authenticated newline-delimited JSON for clipboard sync and PC mouse/keyboard control.
"""

from __future__ import annotations
import logging as _mc_logging
_mc_logger = _mc_logging.getLogger(__name__)

import ctypes
import json
import platform
import socket
import threading
from typing import Any, Callable, Dict, Optional

from clipboard_bridge import get_clipboard_text, set_clipboard_text
from pc_control import execute_pc_command

BT_SUPPORTED: bool = hasattr(socket, "AF_BLUETOOTH") and hasattr(socket, "BTPROTO_RFCOMM")
BT_ANY_ADDR: str = getattr(socket, "BDADDR_ANY", "00:00:00:00:00:00")
SPP_UUID: str = "00001101-0000-1000-8000-00805F9B34FB"
IS_WINDOWS: bool = platform.system() == "Windows"


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class _SOCKADDR_BTH(ctypes.Structure):
    _pack_ = 1
    _fields_ = [
        ("addressFamily", ctypes.c_ushort),
        ("btAddr", ctypes.c_uint64),
        ("serviceClassId", _GUID),
        ("port", ctypes.c_uint32),
    ]


class _SOCKET_ADDRESS(ctypes.Structure):
    _fields_ = [
        ("lpSockaddr", ctypes.c_void_p),
        ("iSockaddrLength", ctypes.c_int),
    ]


class _CSADDR_INFO(ctypes.Structure):
    _fields_ = [
        ("LocalAddr", _SOCKET_ADDRESS),
        ("RemoteAddr", _SOCKET_ADDRESS),
        ("iSocketType", ctypes.c_int),
        ("iProtocol", ctypes.c_int),
    ]


class _WSAQUERYSETW(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.c_uint32),
        ("lpszServiceInstanceName", ctypes.c_wchar_p),
        ("lpServiceClassId", ctypes.POINTER(_GUID)),
        ("lpVersion", ctypes.c_void_p),
        ("lpszComment", ctypes.c_wchar_p),
        ("dwNameSpace", ctypes.c_uint32),
        ("lpNSProviderId", ctypes.c_void_p),
        ("lpszContext", ctypes.c_wchar_p),
        ("dwNumberOfProtocols", ctypes.c_uint32),
        ("lpafpProtocols", ctypes.c_void_p),
        ("lpszQueryString", ctypes.c_wchar_p),
        ("dwNumberOfCsAddrs", ctypes.c_uint32),
        ("lpcsaBuffer", ctypes.POINTER(_CSADDR_INFO)),
        ("dwOutputFlags", ctypes.c_uint32),
        ("lpBlob", ctypes.c_void_p),
    ]


def _make_spp_guid() -> _GUID:
    return _GUID(
        0x00001101,
        0x0000,
        0x1000,
        (ctypes.c_ubyte * 8)(0x80, 0x00, 0x00, 0x80, 0x5F, 0x9B, 0x34, 0xFB),
    )


def _register_win32_spp_sdp(channel: int) -> Optional[tuple]:
    """Advertise standard Bluetooth SPP UUID (00001101-...) in Windows SDP so Android & HarmonyOS can connect by UUID."""
    if not IS_WINDOWS or channel <= 0:
        return None
    try:
        ws2 = ctypes.windll.ws2_32
        ws2.WSASetServiceW.argtypes = [ctypes.POINTER(_WSAQUERYSETW), ctypes.c_int, ctypes.c_uint32]
        ws2.WSASetServiceW.restype = ctypes.c_int

        guid = _make_spp_guid()
        sa = _SOCKADDR_BTH()
        sa.addressFamily = 32  # AF_BTH
        sa.btAddr = 0
        sa.serviceClassId = guid
        sa.port = int(channel)

        csaddr = _CSADDR_INFO()
        csaddr.LocalAddr.lpSockaddr = ctypes.addressof(sa)
        csaddr.LocalAddr.iSockaddrLength = ctypes.sizeof(sa)
        csaddr.RemoteAddr.lpSockaddr = ctypes.addressof(sa)
        csaddr.RemoteAddr.iSockaddrLength = ctypes.sizeof(sa)
        csaddr.iSocketType = socket.SOCK_STREAM
        csaddr.iProtocol = 3  # BTHPROTO_RFCOMM

        qs = _WSAQUERYSETW()
        qs.dwSize = ctypes.sizeof(_WSAQUERYSETW)
        qs.lpszServiceInstanceName = "My Computer SPP"
        qs.lpServiceClassId = ctypes.pointer(guid)
        qs.lpszComment = "My Computer Zero-Wi-Fi Bluetooth SPP Channel"
        qs.dwNameSpace = 16  # NS_BTH
        qs.dwNumberOfCsAddrs = 1
        qs.lpcsaBuffer = ctypes.pointer(csaddr)

        rc = ws2.WSASetServiceW(ctypes.byref(qs), 0, 0)  # RNRSERVICE_REGISTER = 0
        if rc == 0:
            return (ws2, qs, guid, sa, csaddr)
    except Exception as _exc:
        _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
    return None


def _unregister_win32_spp_sdp(state: Optional[tuple]) -> None:
    if not state:
        return
    try:
        ws2, qs, _guid, _sa, _csaddr = state
        ws2.WSASetServiceW(ctypes.byref(qs), 2, 0)  # RNRSERVICE_DELETE = 2
    except Exception as _exc:
        _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)


class BluetoothSppServer:
    def __init__(
        self,
        verify_token: Callable[[str], bool],
        on_clipboard: Optional[Callable[[str], None]] = None,
        on_log: Optional[Callable[[str], None]] = None,
        pair_with_pin: Optional[Callable[[str, str, str], Dict[str, Any]]] = None,
    ) -> None:
        self._verify_token = verify_token
        self._on_clipboard = on_clipboard
        self._on_log = on_log
        self._pair_with_pin = pair_with_pin
        self._lock = threading.Lock()
        self._sock: Optional[socket.socket] = None
        self._running: bool = False
        self._starting: bool = False
        self._channel: int = 0
        self._error: str = ""
        self._clients: int = 0
        self._sdp_state: Optional[tuple] = None
        self._sdp_registered: bool = False
        self._authed_socks: set = set()

    def _log(self, msg: str) -> None:
        if self._on_log:
            try:
                self._on_log(msg)
            except Exception as _exc:
                _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)

    def authenticated_client_count(self) -> int:
        with self._lock:
            return len(self._authed_socks)

    def broadcast_clipboard(self, text: str) -> int:
        if not text:
            return 0
        with self._lock:
            if not self._running:
                return 0
            targets = list(self._authed_socks)
        if not targets:
            return 0
        raw = (json.dumps({"type": "clipboard_push", "text": text}, ensure_ascii=False) + "\n").encode("utf-8")
        sent = 0
        for c in targets:
            try:
                c.sendall(raw)
                sent += 1
            except Exception as _exc:
                _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
        return sent

    def status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "ok": True,
                "supported": BT_SUPPORTED,
                "running": self._running,
                "channel": self._channel,
                "connectedClients": self._clients,
                "authenticatedClients": len(self._authed_socks),
                "sdpRegistered": self._sdp_registered,
                "sppUuid": SPP_UUID,
                "error": self._error,
            }

    def start(self, preferred_channel: int = 4) -> Dict[str, Any]:
        if not BT_SUPPORTED:
            with self._lock:
                self._error = "当前系统 Python 不支持原生蓝牙 RFCOMM"
            return self.status()
        with self._lock:
            if self._running or self._starting:
                return self.status()
            self._starting = True
        last_err = ""
        channels = [preferred_channel] + [c for c in range(1, 30) if c != preferred_channel]
        srv: Optional[socket.socket] = None
        bound_ch = 0
        try:
            for ch in channels:
                s = None
                try:
                    s = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
                    s.bind((BT_ANY_ADDR, ch))
                    s.listen(4)
                    s.settimeout(1.0)
                    srv = s
                    bound_ch = ch
                    break
                except OSError as e:
                    last_err = str(e)
                    if s is not None:
                        try:
                            s.close()
                        except Exception as _exc:
                            _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
            if srv is None:
                with self._lock:
                    self._error = f"未检测到可用蓝牙适配器或端口绑定失败: {last_err}"
                return self.status()

            sdp_state = _register_win32_spp_sdp(bound_ch)
            with self._lock:
                self._sock = srv
                self._running = True
                self._channel = bound_ch
                self._sdp_state = sdp_state
                self._sdp_registered = sdp_state is not None
                self._error = ""
            threading.Thread(target=self._accept_loop, daemon=True, name="BtSppAccept").start()
            sdp_note = "SDP 已广播" if sdp_state is not None else "仅 RFCOMM 端口监听"
            self._log(f"蓝牙无网通道已开启（RFCOMM 通道 {bound_ch}，{sdp_note}，支持剪贴板与键鼠控制）")
            return self.status()
        finally:
            with self._lock:
                self._starting = False

    def stop(self) -> None:
        with self._lock:
            self._running = False
            s = self._sock
            self._sock = None
            self._channel = 0
            sdp_state = self._sdp_state
            self._sdp_state = None
            self._sdp_registered = False
            conns = list(getattr(self, "_client_socks", set()))
            if hasattr(self, "_client_socks"):
                self._client_socks.clear()
            self._authed_socks.clear()
        _unregister_win32_spp_sdp(sdp_state)
        if s is not None:
            try:
                s.close()
            except Exception as _exc:
                _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
        for c in conns:
            try:
                c.close()
            except Exception as _exc:
                _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)

    def _accept_loop(self) -> None:
        while True:
            with self._lock:
                if not self._running or self._sock is None:
                    break
                srv = self._sock
            try:
                conn, addr = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                with self._lock:
                    was_running = self._running
                    self._running = False
                    s = self._sock
                    self._sock = None
                    self._channel = 0
                    sdp_state = self._sdp_state
                    self._sdp_state = None
                    self._sdp_registered = False
                    if was_running:
                        self._error = "蓝牙适配器已关闭或监听中断"
                if s is not None:
                    try:
                        s.close()
                    except Exception as _exc:
                        _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
                _unregister_win32_spp_sdp(sdp_state)
                break
            threading.Thread(
                target=self._handle_client,
                args=(conn, str(addr)),
                daemon=True,
                name="BtSppClient",
            ).start()

    def _handle_client(self, conn: socket.socket, peer: str) -> None:
        with self._lock:
            if not hasattr(self, "_client_socks"):
                self._client_socks = set()
            self._client_socks.add(conn)
            self._clients = len(self._client_socks)
        authed_token = ""
        buf = b""
        try:
            conn.settimeout(5.0)
            while True:
                with self._lock:
                    if not self._running:
                        break
                try:
                    chunk = conn.recv(4096)
                except socket.timeout:
                    continue
                if not chunk:
                    break
                buf += chunk
                if len(buf) > 512 * 1024:
                    break
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    text = line.decode("utf-8", errors="replace").strip()
                    if not text:
                        continue
                    try:
                        msg = json.loads(text)
                    except Exception:
                        self._send(conn, {"ok": False, "error": "invalid_json"})
                        continue
                    if not isinstance(msg, dict):
                        continue
                    mtype = str(msg.get("type", ""))
                    if mtype == "pair":
                        if not self._pair_with_pin:
                            self._send(conn, {"ok": False, "error": "pair_unsupported"})
                            continue
                        pin = str(msg.get("pin", "")).strip()
                        dev_name = str(msg.get("deviceName", "")).strip()[:64] or "蓝牙设备"
                        dev_type = str(msg.get("deviceType", "")).strip()[:24] or "phone"
                        try:
                            pres = self._pair_with_pin(pin, dev_name, dev_type) or {}
                        except Exception as _pe:
                            pres = {"ok": False, "error": str(_pe)}
                        if pres.get("ok") and pres.get("token"):
                            authed_token = str(pres["token"]).strip()
                            with self._lock:
                                self._authed_socks.add(conn)
                            self._send(conn, {
                                "ok": True,
                                "token": authed_token,
                                "deviceId": str(pres.get("deviceId", "")),
                                "pcName": socket.gethostname(),
                            })
                        else:
                            self._send(conn, {"ok": False, "error": str(pres.get("error") or "配对码错误，请核对电脑端 6 位配对码")})
                        continue
                    tok = str(msg.get("token", "")).strip() or authed_token
                    if not tok or not self._verify_token(tok):
                        authed_token = ""
                        with self._lock:
                            self._authed_socks.discard(conn)
                        self._send(conn, {"ok": False, "error": "unauthorized"})
                        continue
                    authed_token = tok
                    with self._lock:
                        self._authed_socks.add(conn)
                    if mtype == "ping":
                        self._send(conn, {"ok": True, "pcName": socket.gethostname()})
                    elif mtype == "clipboard":
                        clip = str(msg.get("text", ""))
                        if clip:
                            if self._on_clipboard:
                                try:
                                    self._on_clipboard(clip)
                                except Exception as _exc:
                                    _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
                            set_clipboard_text(clip)
                        self._send(conn, {"ok": True})
                    elif mtype == "clipboard_get":
                        self._send(conn, {"ok": True, "text": get_clipboard_text() or ""})
                    elif mtype == "cmd":
                        cmd_obj = msg.get("cmd")
                        ok = isinstance(cmd_obj, dict) and execute_pc_command(cmd_obj)
                        self._send(conn, {"ok": bool(ok)})
                    elif mtype == "cmds":
                        items = msg.get("cmds")
                        if isinstance(items, list) and items:
                            ok_any = False
                            for item in items[:32]:
                                if isinstance(item, dict) and execute_pc_command(item):
                                    ok_any = True
                            self._send(conn, {"ok": ok_any})
                        else:
                            self._send(conn, {"ok": False, "error": "invalid_cmds"})
                    else:
                        self._send(conn, {"ok": False, "error": "unknown_type"})
        except Exception as _exc:
            _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
        finally:
            try:
                conn.close()
            except Exception as _exc:
                _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
            with self._lock:
                self._authed_socks.discard(conn)
                if hasattr(self, "_client_socks"):
                    self._client_socks.discard(conn)
                    self._clients = len(self._client_socks)
                else:
                    self._clients = max(0, self._clients - 1)

    @staticmethod
    def _send(conn: socket.socket, obj: Dict[str, Any]) -> None:
        try:
            raw = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
            conn.sendall(raw)
        except Exception as _exc:
            _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
