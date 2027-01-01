"""
PivotLink Desktop LAN Client (zero third-party dependencies, strict NO_PROXY direct TCP/UDP).
Supports:
- UDP 19811 LAN broadcast discovery
- 6-digit PIN pairing & X-PivotLink-Token auth
- Streaming binary file upload/download (no 3MB cap, no base64 overhead)
- Bidirectional clipboard sync
- Find-My-Phone ring trigger
"""
from __future__ import annotations

import http.client
import json
import os
import secrets
import socket
import time
import urllib.parse
from typing import Any, Callable, Dict, List, Optional

DISCOVERY_PORT = 19811
DEFAULT_HTTP_PORT = 19810


def discover_devices(timeout: float = 1.2) -> List[Dict[str, Any]]:
    """Broadcast PIVOTLINK_DISCOVER_V2 on UDP 19811 (v1 compatible) and verify proto=2 HMAC-SHA256 replies."""
    from win_net_utils import verify_discovery_payload

    found: Dict[str, Dict[str, Any]] = {}
    probe_nonce = secrets.token_hex(8)
    probe_bytes = f"PIVOTLINK_DISCOVER_V2 {probe_nonce}".encode("utf-8")
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(0.25)
        targets = ["255.255.255.255", "127.0.0.1"]
        try:
            probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                probe.connect(("192.168.0.1", 1))
                local_ip = probe.getsockname()[0]
                parts = local_ip.split(".")
                if len(parts) == 4:
                    targets.append(f"{parts[0]}.{parts[1]}.{parts[2]}.255")
            finally:
                probe.close()
        except OSError:
            pass
        for host in targets:
            try:
                sock.sendto(probe_bytes, (host, DISCOVERY_PORT))
            except OSError:
                pass

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                data, addr = sock.recvfrom(4096)
                payload = json.loads(data.decode("utf-8", errors="replace"))
                if payload.get("service") == "pivotlink":
                    ip = addr[0]
                    accepted, verified = verify_discovery_payload(
                        payload, sender_ip=ip, expected_nonce=probe_nonce
                    )
                    if not accepted:
                        continue
                    port = int(payload.get("port", DEFAULT_HTTP_PORT))
                    key = f"{ip}:{port}"
                    found[key] = {
                        "ip": ip,
                        "port": port,
                        "device": payload.get("device", "HarmonyOS Phone"),
                        "version": payload.get("version", "0.1.0"),
                        "geekMode": bool(payload.get("geekMode", False)),
                        "proto": int(payload.get("proto", 1) or 1),
                        "verified": bool(verified),
                    }
            except socket.timeout:
                continue
            except Exception:
                continue
    finally:
        sock.close()
    return list(found.values())


class PivotLinkClient:
    """Direct-socket HTTP/1.1 client (bypasses Windows/macOS/Linux system proxies)."""

    def __init__(self, host: str, port: int = DEFAULT_HTTP_PORT, token: str = "", timeout: float = 8.0) -> None:
        self.host = host.strip()
        self.port = int(port)
        self.token = token.strip()
        self.timeout = timeout

    def _headers(self, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        h: Dict[str, str] = {"Connection": "close"}
        if self.token:
            h["X-PivotLink-Token"] = self.token
        if extra:
            h.update(extra)
        return h

    def _request_json(
        self,
        method: str,
        path: str,
        payload: Optional[Dict[str, Any]] = None,
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout or self.timeout)
        try:
            body_bytes = b""
            headers = self._headers()
            if payload is not None:
                body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                headers["Content-Type"] = "application/json; charset=utf-8"
                headers["Content-Length"] = str(len(body_bytes))
            conn.request(method, path, body=body_bytes if body_bytes else None, headers=headers)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                data = json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                data = {"ok": False, "raw": raw}
            data["_http_status"] = resp.status
            return data
        finally:
            conn.close()

    def get_info(self) -> Dict[str, Any]:
        return self._request_json("GET", "/api/info")

    def pair(self, pin: str, desktop_name: Optional[str] = None) -> Dict[str, Any]:
        name = desktop_name or socket.gethostname()
        res = self._request_json("POST", "/api/pair", {"pin": pin.strip(), "name": name})
        if res.get("ok") and res.get("token"):
            self.token = str(res["token"])
        return res

    def push_clipboard(self, text: str) -> Dict[str, Any]:
        return self._request_json("POST", "/api/clipboard", {"text": text})

    def pull_clipboard(self) -> Dict[str, Any]:
        return self._request_json("GET", "/api/clipboard/latest")

    def ring(self, action: str = "start", duration: int = 25, silent: bool = False) -> Dict[str, Any]:
        return self._request_json("POST", "/api/ring", {"action": action, "duration": duration, "silent": bool(silent)})

    def list_files(self) -> Dict[str, Any]:
        return self._request_json("GET", "/api/files/list")

    def delete_file(self, name: str) -> Dict[str, Any]:
        return self._request_json("POST", "/api/files/delete", {"name": name})

    def wait_pc_control(self, timeout: float = 11.0) -> Dict[str, Any]:
        return self._request_json("GET", "/api/pc_control/wait", timeout=timeout)

    def upload_file(
        self,
        local_path: str,
        remote_name: Optional[str] = None,
        on_progress: Optional[Callable[[int, int], None]] = None,
    ) -> Dict[str, Any]:
        """Stream a local file of arbitrary size to /api/files/upload in 256KB chunks."""
        size = os.path.getsize(local_path)
        filename = remote_name or os.path.basename(local_path)
        encoded_name = urllib.parse.quote(filename)
        # Scale timeout for large files over slower Wi-Fi/hotspot links (60s–600s)
        upload_timeout = max(60.0, min(600.0, size / (256 * 1024) + 30.0))
        conn = http.client.HTTPConnection(self.host, self.port, timeout=upload_timeout)
        try:
            conn.putrequest("POST", "/api/files/upload")
            conn.putheader("Host", f"{self.host}:{self.port}")
            conn.putheader("Connection", "close")
            conn.putheader("Content-Type", "application/octet-stream")
            conn.putheader("Content-Length", str(size))
            conn.putheader("X-Filename", encoded_name)
            if self.token:
                conn.putheader("X-PivotLink-Token", self.token)
            conn.endheaders()

            sent = 0
            with open(local_path, "rb") as f:
                while True:
                    chunk = f.read(262144)
                    if not chunk:
                        break
                    conn.send(chunk)
                    sent += len(chunk)
                    if on_progress:
                        on_progress(sent, size)

            resp = conn.getresponse()
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                data = json.loads(raw) if raw else {}
                if not isinstance(data, dict):
                    data = {"ok": False, "error": raw[:200]}
            except json.JSONDecodeError:
                data = {"ok": False, "error": f"invalid json response (HTTP {resp.status})"}
            data["_http_status"] = resp.status
            return data
        finally:
            conn.close()

    def download_file(
        self,
        remote_name: str,
        dest_path: str,
        on_progress: Optional[Callable[[int, int], None]] = None,
    ) -> Dict[str, Any]:
        """Stream a file from /api/files/download?name=... directly to local disk."""
        encoded_name = urllib.parse.quote(remote_name, safe="")
        conn = http.client.HTTPConnection(self.host, self.port, timeout=60.0)
        try:
            conn.request("GET", f"/api/files/download?name={encoded_name}", headers=self._headers())
            resp = conn.getresponse()
            if resp.status != 200:
                body = resp.read().decode("utf-8", errors="replace")
                return {"ok": False, "_http_status": resp.status, "error": body}
            raw_cl = resp.getheader("Content-Length")
            try:
                total = int(raw_cl) if raw_cl is not None else -1
            except (ValueError, TypeError):
                total = -1
            os.makedirs(os.path.dirname(os.path.abspath(dest_path)), exist_ok=True)
            got = 0
            with open(dest_path, "wb") as out:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    out.write(chunk)
                    got += len(chunk)
                    if on_progress:
                        on_progress(got, max(0, total))
            if total > 0 and got != total:
                try:
                    if os.path.exists(dest_path):
                        os.unlink(dest_path)
                except OSError:
                    pass
                return {
                    "ok": False,
                    "error": f"incomplete download ({got}/{total} bytes)",
                    "size": got,
                    "expected": total,
                    "_http_status": 200,
                }
            return {"ok": True, "path": dest_path, "size": got, "_http_status": 200}
        finally:
            conn.close()

    def list_media(self) -> Dict[str, Any]:
        return self._request_json("GET", "/api/media/list")
