"""
End-to-end integration tests for PivotLink desktop LAN client & protocol contract.
Spins up a local mock HarmonyOS PivotLink HTTP server and verifies:
1. /api/info public metadata
2. 6-digit PIN pairing, invalid PIN rejection, and one-time PIN rotation
3. 401 rejection on unauthenticated calls
4. Bidirectional clipboard push & pull
5. Find-My-Phone ring start & stop
6. 4MB binary streaming file upload (>3MB cap!) & streaming download with SHA-256 verification
7. Geek Mode 403 gate when disabled
"""
from __future__ import annotations

import hashlib
import http.server
import json
import os
import secrets
import shutil
import socketserver
import sys
import tempfile
import threading
import unittest
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from lan_client import PivotLinkClient


class MockHarmonyPhoneState:
    def __init__(self, workdir: str) -> None:
        self.workdir = workdir
        self.pin = "246810"
        self.tokens: set[str] = set()
        self.ringing = False
        self.pc_clipboard = ""
        self.phone_clipboard = {"text": "来自鸿蒙手机的剪贴板", "seq": 1, "updatedAt": 1700000000000}
        self.geek_mode = False


def make_handler(state: MockHarmonyPhoneState):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def _send_json(self, code: int, obj: dict) -> None:
            raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _auth(self) -> bool:
            tok = self.headers.get("X-PivotLink-Token", "")
            return tok in state.tokens

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path == "/api/info":
                self._send_json(200, {
                    "ok": True,
                    "service": "pivotlink",
                    "version": "0.1.0",
                    "device": "Mock Mate 80",
                    "geekMode": state.geek_mode,
                    "ringing": state.ringing,
                })
                return
            if not self._auth():
                self._send_json(401, {"ok": False, "error": "unauthorized"})
                return
            if parsed.path == "/api/clipboard/latest":
                self._send_json(200, {"ok": True, **state.phone_clipboard})
                return
            if parsed.path == "/api/files/list":
                files = []
                for name in os.listdir(state.workdir):
                    p = os.path.join(state.workdir, name)
                    if os.path.isfile(p):
                        st = os.stat(p)
                        files.append({"name": name, "size": st.st_size, "mtime": int(st.st_mtime * 1000)})
                self._send_json(200, {"ok": True, "files": files})
                return
            if parsed.path == "/api/files/download":
                qs = urllib.parse.parse_qs(parsed.query)
                name = os.path.basename((qs.get("name") or [""])[0])
                full = os.path.join(state.workdir, name)
                if not os.path.isfile(full):
                    self._send_json(404, {"ok": False, "error": "file not found"})
                    return
                size = os.path.getsize(full)
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(size))
                self.end_headers()
                with open(full, "rb") as f:
                    while True:
                        chunk = f.read(65536)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                return
            if parsed.path == "/api/media/list":
                if not state.geek_mode:
                    self._send_json(403, {"ok": False, "code": "geek_mode_required"})
                else:
                    self._send_json(200, {"ok": True, "items": []})
                return
            self._send_json(404, {"ok": False, "error": "not found"})

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            length = int(self.headers.get("Content-Length") or 0)
            if parsed.path == "/api/pair":
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                if body.get("pin") != state.pin:
                    self._send_json(403, {"ok": False, "error": "invalid pin"})
                    return
                tok = secrets.token_hex(16)
                state.tokens.add(tok)
                state.pin = "999999"  # rotate PIN
                self._send_json(200, {"ok": True, "token": tok, "device": "Mock Mate 80"})
                return
            if not self._auth():
                self._send_json(401, {"ok": False, "error": "unauthorized"})
                return
            if parsed.path == "/api/files/upload":
                name = os.path.basename(urllib.parse.unquote(self.headers.get("X-Filename") or "file.bin"))
                dest = os.path.join(state.workdir, name)
                rem = length
                with open(dest, "wb") as f:
                    while rem > 0:
                        chunk = self.rfile.read(min(65536, rem))
                        if not chunk:
                            break
                        f.write(chunk)
                        rem -= len(chunk)
                self._send_json(200, {"ok": True, "name": name, "size": length})
                return
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}
            if parsed.path == "/api/clipboard":
                state.pc_clipboard = body.get("text", "")
                self._send_json(200, {"ok": True, "length": len(state.pc_clipboard)})
                return
            if parsed.path == "/api/ring":
                state.ringing = body.get("action") != "stop"
                self._send_json(200, {"ok": True, "ringing": state.ringing})
                return
            self._send_json(404, {"ok": False, "error": "not found"})

    return Handler


class PivotLinkIntegrationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmpdir = tempfile.mkdtemp(prefix="pivotlink_test_")
        cls.phone_dir = os.path.join(cls.tmpdir, "phone")
        cls.pc_dir = os.path.join(cls.tmpdir, "pc")
        os.makedirs(cls.phone_dir, exist_ok=True)
        os.makedirs(cls.pc_dir, exist_ok=True)
        cls.state = MockHarmonyPhoneState(cls.phone_dir)
        cls.server = socketserver.TCPServer(("127.0.0.1", 0), make_handler(cls.state))
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        shutil.rmtree(cls.tmpdir, ignore_errors=True)

    def test_full_protocol_flow(self) -> None:
        cli = PivotLinkClient("127.0.0.1", self.port)

        # 1. Info
        info = cli.get_info()
        self.assertTrue(info["ok"])
        self.assertEqual(info["service"], "pivotlink")

        # 2. Unauthenticated blocked
        unauth = cli.list_files()
        self.assertEqual(unauth["_http_status"], 401)

        # 3. Wrong PIN rejected
        bad_pair = cli.pair("000000")
        self.assertEqual(bad_pair["_http_status"], 403)

        # 4. Valid PIN succeeds & rotates PIN
        ok_pair = cli.pair("246810", "TestPC")
        self.assertTrue(ok_pair["ok"])
        self.assertTrue(len(cli.token) >= 16)
        # Reusing old PIN must fail
        reuse = PivotLinkClient("127.0.0.1", self.port).pair("246810")
        self.assertEqual(reuse["_http_status"], 403)

        # 5. Bidirectional clipboard
        r_clip = cli.push_clipboard("你好，星连 PivotLink！")
        self.assertTrue(r_clip["ok"])
        self.assertEqual(self.state.pc_clipboard, "你好，星连 PivotLink！")
        pulled = cli.pull_clipboard()
        self.assertEqual(pulled["text"], "来自鸿蒙手机的剪贴板")

        # 6. Find My Phone ring start & stop
        self.assertTrue(cli.ring("start")["ringing"])
        self.assertFalse(cli.ring("stop")["ringing"])

        # 7. 4MB binary streaming upload (>3MB!) & streaming download with SHA-256 check
        src_path = os.path.join(self.pc_dir, "big_sample_4mb.bin")
        payload = os.urandom(4 * 1024 * 1024)
        expected_sha = hashlib.sha256(payload).hexdigest()
        with open(src_path, "wb") as f:
            f.write(payload)

        up = cli.upload_file(src_path)
        self.assertTrue(up["ok"])
        self.assertEqual(up["size"], len(payload))

        listed = cli.list_files()
        names = [x["name"] for x in listed["files"]]
        self.assertIn("big_sample_4mb.bin", names)

        dl_path = os.path.join(self.pc_dir, "downloaded_4mb.bin")
        dl = cli.download_file("big_sample_4mb.bin", dl_path)
        self.assertTrue(dl["ok"])
        with open(dl_path, "rb") as f:
            actual_sha = hashlib.sha256(f.read()).hexdigest()
        self.assertEqual(actual_sha, expected_sha)

        # 8. Geek mode gate
        media = cli.list_media()
        self.assertEqual(media["_http_status"], 403)
        self.assertEqual(media["code"], "geek_mode_required")

    def test_v162_redlines_and_tablet_sync(self) -> None:
        repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
        # 1. Hard silent redline: zero AudioRenderer / AVPlayer / MediaPlayer in RingManager.ets
        ring_path = os.path.join(repo_root, "harmony", "entry", "src", "main", "ets", "core", "RingManager.ets")
        with open(ring_path, "r", encoding="utf-8") as f:
            ring_src = f.read()
        for forbidden in ("AudioRenderer", "AudioKit", "AVPlayer", "MediaPlayer", "startAudioAlarm"):
            self.assertNotIn(forbidden, ring_src)

        # 2. Desktop index.html must not have audible ring button or unguarded devList crash
        idx_path = os.path.join(repo_root, "desktop", "ui", "index.html")
        with open(idx_path, "r", encoding="utf-8") as f:
            idx_src = f.read()
        self.assertNotIn("triggerRing('start', false)", idx_src)
        self.assertNotIn("document.getElementById('devList').addEventListener", idx_src)

        # 3. Both tablet.html copies must be byte-for-byte identical
        t1 = os.path.join(repo_root, "desktop", "ui", "tablet.html")
        t2 = os.path.join(repo_root, "android_tablet", "assets", "tablet.html")
        with open(t1, "rb") as f1, open(t2, "rb") as f2:
            self.assertEqual(f1.read(), f2.read())

        # 4. Zero StarPivot / 星枢 residual in README
        readme_path = os.path.join(repo_root, "README.md")
        with open(readme_path, "r", encoding="utf-8") as f:
            readme_src = f.read()
        self.assertNotIn("星枢", readme_src)
        self.assertNotIn("StarPivot", readme_src)

    def test_tablet_pin_lockout(self) -> None:
        import tablet_server
        tmp_peers = os.path.join(self.tmpdir, "test_tab_peers.json")
        store = tablet_server.TabletPeerStore(tmp_peers)
        old_pin = store.pin
        for _ in range(5):
            self.assertIsNone(store.pair("000000", "BadTab"))
        # After 5 failures, PIN rotated and locked
        self.assertNotEqual(store.pin, old_pin)
        self.assertIsNone(store.pair(store.pin, "LockedTab"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
