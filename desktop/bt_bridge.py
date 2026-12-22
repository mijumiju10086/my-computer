"""
Zero-Wi-Fi Bluetooth SPP (RFCOMM) Companion Channel for My Computer.
Designed for campus/corporate networks with AP isolation or completely offline environments.
- Uses Windows 10/11 native Python `socket.AF_BLUETOOTH` + `socket.BTPROTO_RFCOMM` (zero drivers).
- Supports authenticated newline-delimited JSON for clipboard sync and PC mouse/keyboard control.
"""

from __future__ import annotations

import json
import socket
import threading
from typing import Any, Callable, Dict, Optional

from clipboard_bridge import get_clipboard_text, set_clipboard_text
from pc_control import execute_pc_command

BT_SUPPORTED: bool = hasattr(socket, "AF_BLUETOOTH") and hasattr(socket, "BTPROTO_RFCOMM")
BT_ANY_ADDR: str = getattr(socket, "BDADDR_ANY", "00:00:00:00:00:00")


class BluetoothSppServer:
    def __init__(
        self,
        verify_token: Callable[[str], bool],
        on_clipboard: Optional[Callable[[str], None]] = None,
        on_log: Optional[Callable[[str], None]] = None,
    ) -> None:
        self._verify_token = verify_token
        self._on_clipboard = on_clipboard
        self._on_log = on_log
        self._lock = threading.Lock()
        self._sock: Optional[socket.socket] = None
        self._running: bool = False
        self._channel: int = 0
        self._error: str = ""
        self._clients: int = 0

    def _log(self, msg: str) -> None:
        if self._on_log:
            try:
                self._on_log(msg)
            except Exception:
                pass

    def status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "ok": True,
                "supported": BT_SUPPORTED,
                "running": self._running,
                "channel": self._channel,
                "connectedClients": self._clients,
                "error": self._error,
            }

    def start(self, preferred_channel: int = 4) -> Dict[str, Any]:
        if not BT_SUPPORTED:
            with self._lock:
                self._error = "当前系统 Python 不支持原生蓝牙 RFCOMM"
            return self.status()
        with self._lock:
            if self._running:
                return self.status()
        last_err = ""
        channels = [preferred_channel] + [c for c in range(1, 30) if c != preferred_channel]
        srv: Optional[socket.socket] = None
        bound_ch = 0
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
                    except Exception:
                        pass
        if srv is None:
            with self._lock:
                self._error = f"未检测到可用蓝牙适配器或端口绑定失败: {last_err}"
            return self.status()

        with self._lock:
            self._sock = srv
            self._running = True
            self._channel = bound_ch
            self._error = ""
        threading.Thread(target=self._accept_loop, daemon=True, name="BtSppAccept").start()
        self._log(f"蓝牙无网通道已开启（RFCOMM 通道 {bound_ch}，支持剪贴板与键鼠控制）")
        return self.status()

    def stop(self) -> None:
        with self._lock:
            self._running = False
            s = self._sock
            self._sock = None
            self._channel = 0
            conns = list(getattr(self, "_client_socks", set()))
            if hasattr(self, "_client_socks"):
                self._client_socks.clear()
        if s is not None:
            try:
                s.close()
            except Exception:
                pass
        for c in conns:
            try:
                c.close()
            except Exception:
                pass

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
                    tok = str(msg.get("token", "")).strip() or authed_token
                    if not tok or not self._verify_token(tok):
                        authed_token = ""
                        self._send(conn, {"ok": False, "error": "unauthorized"})
                        continue
                    authed_token = tok
                    mtype = str(msg.get("type", ""))
                    if mtype == "ping":
                        self._send(conn, {"ok": True, "pcName": socket.gethostname()})
                    elif mtype == "clipboard":
                        clip = str(msg.get("text", ""))
                        if clip:
                            if self._on_clipboard:
                                try:
                                    self._on_clipboard(clip)
                                except Exception:
                                    pass
                            set_clipboard_text(clip)
                        self._send(conn, {"ok": True})
                    elif mtype == "clipboard_get":
                        self._send(conn, {"ok": True, "text": get_clipboard_text() or ""})
                    elif mtype == "cmd":
                        cmd_obj = msg.get("cmd")
                        ok = isinstance(cmd_obj, dict) and execute_pc_command(cmd_obj)
                        self._send(conn, {"ok": bool(ok)})
                    else:
                        self._send(conn, {"ok": False, "error": "unknown_type"})
        except Exception:
            pass
        finally:
            try:
                conn.close()
            except Exception:
                pass
            with self._lock:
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
        except Exception:
            pass
