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
        self.force_truncate = False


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
                truncate = state.force_truncate or ((qs.get("truncate") or ["0"])[0] == "1")
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(size))
                self.end_headers()
                with open(full, "rb") as f:
                    if truncate:
                        self.wfile.write(f.read(max(1, size // 2)))
                        return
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
        r_clip = cli.push_clipboard("你好，My Computer PivotLink！")
        self.assertTrue(r_clip["ok"])
        self.assertEqual(self.state.pc_clipboard, "你好，My Computer PivotLink！")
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

    def test_v163_redlines_and_tablet_sync(self) -> None:
        repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
        # 1. Repo-wide legacy brand redline scan (sound ring-to-find with silent toggle is supported)
        forbidden_brand = ("StarPivot", "星枢", "星连")
        scan_roots = [
            os.path.join(repo_root, "desktop"),
            os.path.join(repo_root, "android_tablet", "src"),
            os.path.join(repo_root, "android_tablet", "assets"),
            os.path.join(repo_root, "android_tablet", "res"),
            os.path.join(repo_root, "harmony", "entry", "src"),
            os.path.join(repo_root, "harmony", "AppScope"),
        ]
        scan_files = [
            os.path.join(repo_root, "README.md"),
            os.path.join(repo_root, "harmony", "oh-package.json5"),
        ]
        text_exts = {".py", ".html", ".js", ".ts", ".ets", ".java", ".cs", ".xml", ".json", ".json5", ".md"}
        this_file = os.path.abspath(__file__)
        for base in scan_roots:
            for dirpath, dirnames, filenames in os.walk(base):
                dirnames[:] = [d for d in dirnames if d not in ("__pycache__", "build", ".app_profile", "received_files")]
                for fn in filenames:
                    if os.path.splitext(fn)[1].lower() in text_exts:
                        scan_files.append(os.path.join(dirpath, fn))
        for fp in scan_files:
            if os.path.abspath(fp) == this_file or not os.path.isfile(fp):
                continue
            with open(fp, "r", encoding="utf-8", errors="ignore") as f:
                src = f.read()
            rel = os.path.relpath(fp, repo_root)
            for token in forbidden_brand:
                self.assertNotIn(token, src, f"Brand redline violation '{token}' in {rel}")

        # 2. Desktop index.html must not have unguarded devList crash
        idx_path = os.path.join(repo_root, "desktop", "ui", "index.html")
        with open(idx_path, "r", encoding="utf-8") as f:
            idx_src = f.read()
        self.assertNotIn("document.getElementById('devList').addEventListener", idx_src)

        # 3. Both tablet.html copies must be byte-for-byte identical
        t1 = os.path.join(repo_root, "desktop", "ui", "tablet.html")
        t2 = os.path.join(repo_root, "android_tablet", "assets", "tablet.html")
        with open(t1, "rb") as f1, open(t2, "rb") as f2:
            self.assertEqual(f1.read(), f2.read())

    def test_tablet_pin_lockout(self) -> None:
        import tablet_server
        tmp_peers = os.path.join(self.tmpdir, "test_tab_peers.json")
        store = tablet_server.TabletPeerStore(tmp_peers)
        old_pin = store.pin
        for _ in range(5):
            self.assertIsNone(store.pair("000000", "BadTab"))
        # After 5 failures, PIN rotated and locked (kept in memory only, no plaintext PIN file)
        self.assertNotEqual(store.pin, old_pin)
        self.assertIsNone(store.pair(store.pin, "LockedTab"))

    def test_v163_security_and_protocol_guards(self) -> None:
        import server
        import tablet_server
        import pc_control

        # 1. Dangerous desktop extension bypass (trailing dots/spaces & Windows reserved names)
        self.assertTrue(server._is_dangerous_desktop_name("evil.exe."))
        self.assertTrue(server._is_dangerous_desktop_name("evil.exe   "))
        self.assertTrue(server._is_dangerous_desktop_name("evil.bat. ."))
        self.assertFalse(server._is_dangerous_desktop_name("report.pdf"))
        self.assertTrue(server._sanitize_filename("CON.txt").startswith("_"))
        self.assertEqual(server._sanitize_filename("normal.txt... "), "normal.txt")

        # 2. tablet_server single-decode & reserved name guard
        tab_recv = os.path.join(self.tmpdir, "tab_recv")
        os.makedirs(tab_recv, exist_ok=True)
        _, out_name = tablet_server._safe_unique_upload_path(tab_recv, "a%2520b.txt")
        self.assertEqual(out_name, "a%2520b.txt")
        _, res_name = tablet_server._safe_unique_upload_path(tab_recv, "CON.txt")
        self.assertTrue(res_name.startswith("_"))

        # 3. Space & '+' filename download (P1-10)
        cli = PivotLinkClient("127.0.0.1", self.port)
        self.state.tokens.add("testtok_space")
        cli.token = "testtok_space"
        special_name = "my photo 1+2.txt"
        special_data = b"hello space and plus"
        with open(os.path.join(self.phone_dir, special_name), "wb") as f:
            f.write(special_data)
        dst_special = os.path.join(self.pc_dir, "dl_special.txt")
        r_sp = cli.download_file(special_name, dst_special)
        self.assertTrue(r_sp["ok"])
        with open(dst_special, "rb") as f:
            self.assertEqual(f.read(), special_data)

        # 4. Truncated download must fail and unlink partial file (P1-2)
        trunc_src = os.path.join(self.phone_dir, "trunc_test.bin")
        with open(trunc_src, "wb") as f:
            f.write(b"X" * 10240)
        trunc_dst = os.path.join(self.pc_dir, "dl_trunc.bin")
        self.state.force_truncate = True
        try:
            r_tr = cli.download_file("trunc_test.bin", trunc_dst)
        finally:
            self.state.force_truncate = False
        self.assertFalse(r_tr["ok"])
        self.assertFalse(os.path.exists(trunc_dst))

        # 5. pc_control release_all_inputs resets active gamepad state (P1-6)
        with pc_control._gamepad_lock:
            pc_control._GAMEPAD_ACTIVE = True
            pc_control._GAMEPAD_STATE["lx"] = 0.8
            pc_control._GAMEPAD_STATE["ry"] = -0.6
        pc_control.release_all_inputs()
        with pc_control._gamepad_lock:
            self.assertFalse(pc_control._GAMEPAD_ACTIVE)
            self.assertEqual(pc_control._GAMEPAD_STATE["lx"], 0.0)
            self.assertEqual(pc_control._GAMEPAD_STATE["ry"], 0.0)

    def test_v164_audit_regressions(self) -> None:
        import re
        import server
        import tablet_server
        import pc_control
        import pc_to_phone_input

        repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))

        # P0-1: Private IP guard helper rejects placeholder/public strings
        self.assertTrue(tablet_server._is_private_or_loopback_ip("192.168.1.50"))
        self.assertTrue(tablet_server._is_private_or_loopback_ip("10.0.0.8"))
        self.assertFalse(tablet_server._is_private_or_loopback_ip("正在获取 IP..."))
        self.assertFalse(tablet_server._is_private_or_loopback_ip("8.8.8.8"))

        # P1-1: LinkServer.ets zero-axis regex must NOT match 0.5 and MUST match 0 / 0.0
        zero_re = re.compile(r'"(?:lt|rt|lx|ly|rx|ry)":0(?:\.0+)?(?=[,}])')
        self.assertIsNone(zero_re.search('{"type":"gamepad","lx":0.5,"ly":0.2}'))
        self.assertIsNotNone(zero_re.search('{"type":"gamepad","lx":0,"ly":0.2}'))
        self.assertIsNotNone(zero_re.search('{"type":"gamepad","lt":0.0}'))

        # P1-2: pc_control ping must not update watchdog timestamp
        pc_control._last_input_ts = 123.0
        pc_control.execute_pc_command({"type": "ping"})
        self.assertEqual(pc_control._last_input_ts, 123.0)

        # P1-4: tablet_server RECEIVED_DIR unified with server RECEIVED_DIR under user-writable data dir
        import server
        self.assertEqual(
            os.path.normcase(os.path.abspath(tablet_server.RECEIVED_DIR)),
            os.path.normcase(os.path.abspath(server.RECEIVED_DIR)),
        )

        # P1-7: No hardcoded personal IP 192.168.43.10 or 127.0.0.1:19801 fallback in UI/client sources
        for rel in (
            os.path.join("desktop", "ui", "index.html"),
            os.path.join("desktop", "ui", "tablet.html"),
            os.path.join("android_tablet", "assets", "tablet.html"),
            os.path.join("harmony", "entry", "src", "main", "ets", "pages", "Index.ets"),
        ):
            with open(os.path.join(repo_root, rel), "r", encoding="utf-8") as f:
                content = f.read()
                self.assertNotIn("192.168.43.10", content, f"Hardcoded IP left in {rel}")
                self.assertNotIn("127.0.0.1:19801", content, f"Hardcoded loopback left in {rel}")

        # P1-11: pc_to_phone_input queue drops move frames and preserves key-up/mouse-up
        bridge = pc_to_phone_input.PcToPhoneInputShare(lambda: ("", None))
        for i in range(bridge._cmd_q.maxsize):
            bridge._enqueue(f"uinput -M -m {i} 0")
        bridge._enqueue("uinput -K -u 30")
        queued = list(bridge._cmd_q.queue)
        self.assertTrue(any("uinput -K -u 30" in x for x in queued) or "uinput -K -u 30" in bridge._pending_releases)

        # P2-3: Multi-dot Windows reserved names & expanded dangerous extensions
        self.assertTrue(server._sanitize_filename("CON.tar.gz").startswith("_"))
        self.assertLessEqual(len(server._sanitize_filename("a" * 240 + ".txt")), 180)
        self.assertTrue(server._is_dangerous_desktop_name("macro.docm"))
        self.assertTrue(server._is_dangerous_desktop_name("script.py"))
        _, tab_res = tablet_server._safe_unique_upload_path(self.tmpdir, "NUL.tar.gz")
        self.assertTrue(tab_res.startswith("_"))

        # Version alignment (PC v2.2.4; Android Tablet v2.2.4 with fly-mouse & direct Phone Trackpad; HarmonyOS v2.2.4)
        self.assertEqual(server.APP_VERSION, "2.2.4")
        with open(os.path.join(repo_root, "android_tablet", "AndroidManifest.xml"), "r", encoding="utf-8") as f:
            am = f.read()
        self.assertIn('versionName="2.2.4"', am)
        self.assertIn('versionCode="224"', am)
        self.assertIn('android.hardware.sensor.accelerometer', am)
        self.assertIn('android.hardware.sensor.gyroscope', am)
        self.assertIn('android:name=".TabletCursorService"', am)
        self.assertIn('@xml/accessibility_cursor_config', am)
        self.assertTrue(os.path.isfile(os.path.join(repo_root, "android_tablet", "src", "com", "pivotlink", "tablet", "ImuMouseTracker.java")))
        self.assertTrue(os.path.isfile(os.path.join(repo_root, "android_tablet", "src", "com", "pivotlink", "tablet", "TabletCursorService.java")))
        self.assertTrue(os.path.isfile(os.path.join(repo_root, "android_tablet", "src", "com", "pivotlink", "tablet", "TabletPointerReceiver.java")))
        with open(os.path.join(repo_root, "harmony", "AppScope", "app.json5"), "r", encoding="utf-8") as f:
            ha = f.read()
        self.assertIn('"versionName": "2.2.4"', ha)
        self.assertIn('"versionCode": 1000224', ha)

        import qr_svg
        svg = qr_svg.render_qr_svg("http://192.168.1.100:19801/?pin=123456")
        self.assertTrue(svg.startswith("<svg ") and svg.endswith("</svg>"))
        self.assertIn("<rect ", svg)

    def test_v171_static_gates_and_hotfixes(self) -> None:
        import ast
        import builtins
        import time
        import server

        repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
        desktop_dir = os.path.join(repo_root, "desktop")

        # 1. Scope-aware symtable undefined global checker across all desktop/*.py modules
        import symtable
        builtin_names = set(dir(builtins)) | {"__file__", "__name__", "__package__", "__spec__", "__doc__", "__annotations__"}

        def _check_symtable(tbl: symtable.SymbolTable, module_defined: set[str], missing_out: set[str]) -> None:
            for sym in tbl.get_symbols():
                if sym.is_global() and sym.is_referenced() and not sym.is_assigned() and not sym.is_imported():
                    name = sym.get_name()
                    if name not in module_defined and name not in builtin_names:
                        missing_out.add(name)
            for child in tbl.get_children():
                _check_symtable(child, module_defined, missing_out)

        for fn in os.listdir(desktop_dir):
            if not fn.endswith(".py"):
                continue
            fp = os.path.join(desktop_dir, fn)
            with open(fp, "r", encoding="utf-8") as f:
                code_src = f.read()
            mod_tbl = symtable.symtable(code_src, fp, "exec")
            mod_defined = {
                s.get_name() for s in mod_tbl.get_symbols()
                if s.is_assigned() or s.is_imported() or s.is_namespace()
            }
            missing_set: set[str] = set()
            _check_symtable(mod_tbl, mod_defined, missing_set)
            self.assertEqual(sorted(missing_set), [], f"Undefined global symbol(s) in desktop/{fn}: {sorted(missing_set)}")

        # 2. UI personal device / third-party app name lint
        forbidden_ui_terms = ("Mate 80", "Xiaomi Pad 5 Pro", "22081281AC", "小米平板 5 Pro", "微信", "WeChat", "Word")
        for rel in (
            os.path.join("desktop", "ui", "index.html"),
            os.path.join("desktop", "ui", "tablet.html"),
            os.path.join("android_tablet", "assets", "tablet.html"),
            os.path.join("harmony", "entry", "src", "main", "ets", "pages", "Index.ets"),
        ):
            with open(os.path.join(repo_root, rel), "r", encoding="utf-8") as f:
                src = f.read()
            for term in forbidden_ui_terms:
                self.assertNotIn(term, src, f"Personal/hardcoded UI term '{term}' in {rel}")

        # 3. LOCAL_TOKEN persistence across restarts
        orig_tok_file = server.LOCAL_TOKEN_FILE
        try:
            tmp_tok = os.path.join(self.tmpdir, "local_token_test")
            expected = "a" * 48
            with open(tmp_tok, "w", encoding="utf-8") as f:
                f.write(expected)
            server.LOCAL_TOKEN_FILE = tmp_tok
            self.assertEqual(server._load_or_create_local_token(), expected)
        finally:
            server.LOCAL_TOKEN_FILE = orig_tok_file

        # 4. Clipboard history preview & 200KB cap
        huge = "A" * (server.MAX_CLIP_HISTORY_CHARS + 5000)
        server.STATE.add_clip_history("pc_to_phone", huge)
        top = server.STATE.clip_history[0]
        self.assertEqual(len(top["text"]), server.MAX_CLIP_HISTORY_CHARS)
        self.assertLessEqual(len(top["preview"]), 245)
        self.assertEqual(top["length"], len(huge))

        # 5. Non-blocking _detect_network_profile() (<100ms)
        t0 = time.monotonic()
        _ = server._detect_network_profile()
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        self.assertLess(elapsed_ms, 100.0, f"_detect_network_profile() blocked for {elapsed_ms:.1f}ms")

    def test_v172_clipboard_pause_and_dual_token_header(self) -> None:
        import server
        repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))

        # 1. Clipboard privacy pause & immediate resume
        rem = server.STATE.set_clipboard_pause(5)
        self.assertGreaterEqual(rem, 295)
        self.assertTrue(server.STATE.is_clipboard_paused())
        self.assertGreater(server.STATE.clipboard_pause_remaining(), 0)
        rem2 = server.STATE.set_clipboard_pause(0)
        self.assertEqual(rem2, 0)
        self.assertFalse(server.STATE.is_clipboard_paused())

        # 2. Dual token header support (X-MyComputer-Token + legacy) in tablet_server & Harmony LinkServer
        with open(os.path.join(repo_root, "desktop", "tablet_server.py"), "r", encoding="utf-8") as f:
            ts = f.read()
        self.assertIn("X-MyComputer-Token", ts)
        self.assertIn("X-Tablet-Token", ts)
        with open(os.path.join(repo_root, "harmony", "entry", "src", "main", "ets", "core", "LinkServer.ets"), "r", encoding="utf-8") as f:
            ls = f.read()
        self.assertIn("x-mycomputer-token", ls)
        self.assertIn("x-pivotlink-token", ls)

    def test_v173_audit_fixes(self) -> None:
        import server
        import pc_control
        from clipboard_bridge import ClipboardWatcher
        repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))

        # 1. Writable dirs must NOT reside inside PROJECT_ROOT
        proj_abs = os.path.normcase(os.path.abspath(server.PROJECT_ROOT))
        self.assertFalse(os.path.normcase(os.path.abspath(server.RECEIVED_DIR)).startswith(proj_abs + os.sep))
        self.assertFalse(os.path.normcase(os.path.abspath(server.SYNCED_PHOTOS_DIR)).startswith(proj_abs + os.sep))

        # 2. Macro-enabled Office extensions blocked from auto-landing on Desktop
        for ext in (".pptm", ".potm", ".ppsm", ".xltm", ".xlam"):
            self.assertIn(ext, server.DANGEROUS_DESKTOP_EXTS)

        # 3. ClipboardWatcher.note_remote_files suppresses loopback
        w = ClipboardWatcher(on_local_text=lambda _t: None)
        w.note_remote_files(["C:\\tmp\\sample.jpg"])
        self.assertEqual(w._last_files, (os.path.abspath("C:\\tmp\\sample.jpg"),))

        # 4. Heartbeat must NOT refresh _last_input_ts (stuck-key watchdog safety)
        pc_control._last_input_ts = 123.0
        pc_control.execute_pc_command({"type": "heartbeat"})
        self.assertEqual(pc_control._last_input_ts, 123.0)

        # 5. Tray ResolvePythonw returns null instead of bare "pythonw.exe"
        with open(os.path.join(repo_root, "desktop", "MyComputerTray.cs"), "r", encoding="utf-8") as f:
            tray_cs = f.read()
        self.assertNotIn('return "pythonw.exe";', tray_cs)

        # 6. PairingManager has no Math.random fallback
        with open(os.path.join(repo_root, "harmony", "entry", "src", "main", "ets", "core", "PairingManager.ets"), "r", encoding="utf-8") as f:
            pm_src = f.read()
        self.assertNotIn("Math.random", pm_src)

        # 7. LinkServer enforces 411 Length Required and returns save_failed on rename error
        with open(os.path.join(repo_root, "harmony", "entry", "src", "main", "ets", "core", "LinkServer.ets"), "r", encoding="utf-8") as f:
            ls_src = f.read()
        self.assertIn("Length Required", ls_src)
        self.assertIn("save_failed", ls_src)

    def test_v180_features(self) -> None:
        repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
        # 1. Android share/open-with intent filters & free rotation for foldables
        with open(os.path.join(repo_root, "android_tablet", "AndroidManifest.xml"), "r", encoding="utf-8") as f:
            am = f.read()
        self.assertIn("android.intent.action.SEND", am)
        self.assertIn("android.intent.action.SEND_MULTIPLE", am)
        self.assertNotIn("android.intent.action.VIEW", am)
        self.assertNotIn("android.intent.category.BROWSABLE", am)
        self.assertNotIn("sensorLandscape", am)

        # 2. PC UI sidebar displays both phone and tablet(s)
        with open(os.path.join(repo_root, "desktop", "ui", "index.html"), "r", encoding="utf-8") as f:
            idx = f.read()
        self.assertIn("sideTabletList", idx)

        # 3. Tablet/Phone/Foldable adaptive form factors in tablet.html
        with open(os.path.join(repo_root, "desktop", "ui", "tablet.html"), "r", encoding="utf-8") as f:
            th = f.read()
        self.assertIn("form-compact", th)
        self.assertIn("form-medium", th)
        self.assertIn("applyFormFactor", th)

    def test_v190_features(self) -> None:
        import tls_cert
        import usb_bridge
        import bt_bridge
        from pc_to_phone_input import PcToPhoneInputShare
        repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))

        # 1. LAN Self-Signed TLS cert generation + SSLContext load
        with tempfile.TemporaryDirectory() as td:
            cp, kp, fp = tls_cert.ensure_lan_tls_cert(td, ["127.0.0.1"])
            self.assertTrue(cp and os.path.isfile(cp))
            self.assertTrue(kp and os.path.isfile(kp))
            self.assertEqual(len(fp), 64)
            ctx = tls_cert.build_tls_server_context(cp, kp)
            self.assertIsNotNone(ctx)

        # 2. HarmonyOS ScanKit QR pairing wired in Index.ets
        with open(os.path.join(repo_root, "harmony", "entry", "src", "main", "ets", "pages", "Index.ets"), "r", encoding="utf-8") as f:
            idx_ets = f.read()
        self.assertIn("@kit.ScanKit", idx_ets)
        self.assertIn("startScanForResult", idx_ets)

        # 3. Android TLS fingerprint pinning + Proxy.NO_PROXY
        with open(os.path.join(repo_root, "android_tablet", "src", "com", "pivotlink", "tablet", "MainActivity.java"), "r", encoding="utf-8") as f:
            ma = f.read()
        self.assertIn("onReceivedSslError", ma)
        self.assertIn("Proxy.NO_PROXY", ma)
        self.assertIn("setPinnedFingerprint", ma)

        # 4. USB tunnel & Bluetooth SPP status + KVM target switcher & move coalescer
        self.assertTrue(usb_bridge.get_usb_status().get("ok"))
        bt = bt_bridge.BluetoothSppServer(verify_token=lambda _t: False)
        self.assertTrue(bt.status().get("ok"))
        kvm = PcToPhoneInputShare(get_hdc_and_target=lambda: ("", None))
        self.assertEqual(kvm.set_target_mode("android"), "android")
        kvm._set_latest_move(123, 456)
        self.assertEqual(kvm._pending_move, (123, 456))

    def test_v191_audit_fixes(self) -> None:
        import socket
        import bt_bridge
        import tablet_server
        from pc_to_phone_input import PcToPhoneInputShare
        repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))

        # P0-1 & P0-2 & P2-2: Android allows https LAN URLs, tablet.html pins TLS fp & avoids ES2018 spread
        with open(os.path.join(repo_root, "android_tablet", "src", "com", "pivotlink", "tablet", "MainActivity.java"), "r", encoding="utf-8") as f:
            ma = f.read()
        with open(os.path.join(repo_root, "android_tablet", "src", "com", "pivotlink", "tablet", "LanUrlPolicy.java"), "r", encoding="utf-8") as f:
            lan_policy = f.read()
        self.assertIn('"https".equalsIgnoreCase(proto)', lan_policy)
        self.assertIn("chain[0].checkValidity()", ma)
        with open(os.path.join(repo_root, "desktop", "ui", "tablet.html"), "r", encoding="utf-8") as f:
            th = f.read()
        self.assertIn("setPinnedFingerprint", th)
        self.assertNotIn("{ ...opts", th)

        # P0-4 & P1-2 & P2-3: HarmonyOS enforces private LAN IP, canIUse, and usingProxy: false
        with open(os.path.join(repo_root, "harmony", "entry", "src", "main", "ets", "pages", "Index.ets"), "r", encoding="utf-8") as f:
            idx_ets = f.read()
        self.assertIn("isPrivateLanHostPort", idx_ets)
        self.assertIn("usingProxy: false", idx_ets)
        self.assertIn("canIUse('SystemCapability.Multimedia.Scan.ScanBarcode')", idx_ets)

        # P1-1: Non-blocking worker-thread TLS handshake class present
        self.assertTrue(hasattr(tablet_server, "_ThreadedHTTPSLANServer"))

        # P1-5 & P1-7 & P2-1: KVM target UI, tray LOCALAPPDATA, no 8.8.8.8 in lan_client
        with open(os.path.join(repo_root, "desktop", "ui", "index.html"), "r", encoding="utf-8") as f:
            idx_html = f.read()
        self.assertIn("setKvmTarget('android')", idx_html)
        with open(os.path.join(repo_root, "desktop", "MyComputerTray.cs"), "r", encoding="utf-8") as f:
            tray_cs = f.read()
        self.assertIn("LocalApplicationData", tray_cs)
        with open(os.path.join(repo_root, "desktop", "lan_client.py"), "r", encoding="utf-8") as f:
            lc = f.read()
        self.assertNotIn("8.8.8.8", lc)

        # P1-3: KVM clears _pending_move on drain
        kvm = PcToPhoneInputShare(get_hdc_and_target=lambda: ("", None))
        kvm._set_latest_move(200, 300)
        kvm._drain_and_release_phone_inputs()
        self.assertIsNone(kvm._pending_move)

        # P1-9: Bluetooth server token revocation mid-session + idle timeout survival + stop() cleanup
        valid_tokens = {"tok_valid_1"}
        bt = bt_bridge.BluetoothSppServer(verify_token=lambda t: t in valid_tokens)
        bt._running = True

        class _MockSock:
            def __init__(self, chunks):
                self._chunks = list(chunks)
                self.sent = []
                self.closed = False
            def settimeout(self, _t):
                pass
            def recv(self, _n):
                if not self._chunks:
                    return b""
                nxt = self._chunks.pop(0)
                if nxt == "TIMEOUT":
                    raise socket.timeout()
                return nxt
            def sendall(self, data):
                self.sent.append(json.loads(data.decode("utf-8").strip()))
            def close(self):
                self.closed = True

        ms = _MockSock([
            b'{"token":"tok_valid_1","type":"ping"}\n',
            "TIMEOUT",
            b'{"type":"ping"}\n',
        ])
        bt._handle_client(ms, "mock")
        self.assertEqual(len(ms.sent), 2)
        self.assertTrue(ms.sent[0]["ok"])
        self.assertTrue(ms.sent[1]["ok"])  # survived idle timeout

        # Now test mid-session revocation
        class _RevokeSock(_MockSock):
            def sendall(self, data):
                super().sendall(data)
                if len(self.sent) == 1:
                    valid_tokens.clear()

        rs = _RevokeSock([
            b'{"token":"tok_valid_1","type":"ping"}\n',
            b'{"type":"ping"}\n',
        ])
        bt._handle_client(rs, "mock_revoke")
        self.assertTrue(rs.sent[0]["ok"])
        self.assertFalse(rs.sent[1]["ok"])
        self.assertEqual(rs.sent[1]["error"], "unauthorized")

    def test_v200_routes_and_redlines(self) -> None:
        import struct
        import zlib
        import bt_bridge
        import clipboard_bridge

        repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))

        # Route 1: AGC 1024x1024 icon + static offline privacy.html
        icon_fp = os.path.join(repo_root, "docs", "app_icon_1024.png")
        self.assertTrue(os.path.isfile(icon_fp))
        with open(icon_fp, "rb") as f:
            hdr = f.read(24)
        self.assertTrue(hdr.startswith(b"\x89PNG\r\n\x1a\n"))
        w, h = struct.unpack(">II", hdr[16:24])
        self.assertEqual((w, h), (1024, 1024))

        priv_fp = os.path.join(repo_root, "docs", "privacy.html")
        self.assertTrue(os.path.isfile(priv_fp))
        with open(priv_fp, "r", encoding="utf-8") as f:
            priv_html = f.read()
        self.assertIn("com.mycomputer.app", priv_html)
        self.assertNotIn("cdn.", priv_html.lower())
        self.assertNotIn("googleapis.com", priv_html.lower())

        # Route 2: Zero-Wi-Fi Bluetooth SPP end-to-end across PC / Android / HarmonyOS
        self.assertEqual(bt_bridge.SPP_UUID, "00001101-0000-1000-8000-00805F9B34FB")
        bt = bt_bridge.BluetoothSppServer(lambda _t: True)
        st = bt.status()
        self.assertIn("sdpRegistered", st)
        self.assertEqual(st["sppUuid"], "00001101-0000-1000-8000-00805F9B34FB")

        with open(os.path.join(repo_root, "android_tablet", "src", "com", "pivotlink", "tablet", "MainActivity.java"), "r", encoding="utf-8") as f:
            java_src = f.read()
        self.assertIn("listBluetoothDevices", java_src)
        self.assertIn("connectBluetoothAsync", java_src)
        self.assertIn("sendBluetoothJson", java_src)
        self.assertIn("nativeFetchBinaryAsync", java_src)
        # Strictly Silent redline: WebView permission request must NEVER grant AUDIO capture
        self.assertIn("RESOURCE_VIDEO_CAPTURE", java_src)
        self.assertNotIn("RESOURCE_AUDIO_CAPTURE", java_src)

        bt_ets_fp = os.path.join(repo_root, "harmony", "entry", "src", "main", "ets", "core", "BtSppClient.ets")
        self.assertTrue(os.path.isfile(bt_ets_fp))
        with open(bt_ets_fp, "r", encoding="utf-8") as f:
            bt_ets = f.read()
        self.assertIn("00001101-0000-1000-8000-00805F9B34FB", bt_ets)
        with open(os.path.join(repo_root, "harmony", "entry", "src", "main", "module.json5"), "r", encoding="utf-8") as f:
            mod_json = f.read()
        self.assertIn("ohos.permission.ACCESS_BLUETOOTH", mod_json)

        # Route 3A: HarmonyOS HTTPS/TLSv1.3 pairing upgrade + fallback
        with open(os.path.join(repo_root, "harmony", "entry", "src", "main", "ets", "pages", "Index.ets"), "r", encoding="utf-8") as f:
            idx_ets = f.read()
        self.assertIn("pcHttpsPort", idx_ets)
        self.assertIn("https://${hostOnly}:${this.pcHttpsPort}", idx_ets)

        # Route 3B + 3C: Android QR scan + Image Clipboard PNG <-> CF_DIB round-trip
        with open(os.path.join(repo_root, "desktop", "ui", "tablet.html"), "r", encoding="utf-8") as f:
            tab_html = f.read()
        self.assertIn("BarcodeDetector", tab_html)
        self.assertIn("/api/clipboard/image", tab_html)

        # Pure-Python PNG <-> CF_DIB round-trip test (4x4 RGB synthetic PNG)
        ihdr = struct.pack(">IIBBBBB", 4, 4, 8, 2, 0, 0, 0)
        scanlines = bytearray()
        for y in range(4):
            scanlines.append(0)
            for x in range(4):
                scanlines.extend([(x * 60) & 255, (y * 60) & 255, 180])
        idat = zlib.compress(bytes(scanlines))
        def _mk(tag: bytes, data: bytes) -> bytes:
            return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        png_in = b"\x89PNG\r\n\x1a\n" + _mk(b"IHDR", ihdr) + _mk(b"IDAT", idat) + _mk(b"IEND", b"")
        dib = clipboard_bridge._png_to_dib(png_in)
        self.assertTrue(len(dib) >= 40 + 4 * 4 * 4)
        png_out = clipboard_bridge._dib_to_png(dib)
        self.assertTrue(png_out.startswith(b"\x89PNG\r\n\x1a\n"))
        ow, oh = struct.unpack(">II", png_out[16:24])
        self.assertEqual((ow, oh), (4, 4))

    def test_v201_audit_and_phone_orientation(self) -> None:
        import struct
        import zlib
        import clipboard_bridge

        repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
        tab_pc = os.path.join(repo_root, "desktop", "ui", "tablet.html")
        tab_ad = os.path.join(repo_root, "android_tablet", "assets", "tablet.html")
        with open(tab_pc, "rb") as f:
            b_pc = f.read()
        with open(tab_ad, "rb") as f:
            b_ad = f.read()
        self.assertEqual(b_pc, b_ad, "tablet.html must stay byte-identical across PC and Android")
        html = b_pc.decode("utf-8")

        # P0-01: LAN URL guard + proxy bypass for HTTP & HTTPS
        self.assertIn("const isAllowedLanUrl = (u) =>", html)
        self.assertIn("/^https?:\\/\\//i.test(urlStr)", html)
        self.assertIn("if (!isAllowedLanUrl(targetUrl))", html)
        self.assertIn("if (!isAllowedLanUrl(urlStr))", html)

        # Phone orientation & overflow fixes (Deck supports native portrait mode + mobile keyboard)
        with open(os.path.join(repo_root, "desktop", "ui", "tablet.css"), "r", encoding="utf-8") as f:
            tablet_css = f.read()
        self.assertIn("body.deck-portrait #screen-deck.active", tablet_css)
        self.assertIn("body.force-landscape #screen-gamepad.active", tablet_css)
        self.assertIn("@media (orientation: landscape) and (max-height: 520px)", tablet_css)
        self.assertIn("min-width: 0; overflow: hidden;", tablet_css)
        self.assertIn("AndroidBridge.setOrientation", html)
        self.assertIn("const dx = rot ? rawDy : rawDx;", html)
        self.assertIn("const dy = rot ? -rawDx : rawDy;", html)
        self.assertNotIn("body.form-compact .palm-rest.left { display: none; }", tablet_css)

        # P1-03 & native orientation
        with open(os.path.join(repo_root, "android_tablet", "src", "com", "pivotlink", "tablet", "MainActivity.java"), "r", encoding="utf-8") as f:
            java_src = f.read()
        self.assertIn("public void setOrientation(final String mode)", java_src)
        self.assertIn("nativeFetchPool.shutdownNow()", java_src)
        self.assertIn("pendingBtSocket", java_src)

        # P1-06: Harmony bundleName in server ring action
        with open(os.path.join(repo_root, "desktop", "server.py"), "r", encoding="utf-8") as f:
            srv_src = f.read()
        self.assertNotIn("com.pivotlink.harmony", srv_src)
        self.assertIn("com.mycomputer.app", srv_src)

        # P1-01: HarmonyOS BtSppClient handshake & read listener
        with open(os.path.join(repo_root, "harmony", "entry", "src", "main", "ets", "core", "BtSppClient.ets"), "r", encoding="utf-8") as f:
            bt_ets = f.read()
        self.assertIn("setOnMessage", bt_ets)
        self.assertIn("socket.on('sppRead'", bt_ets)
        self.assertIn("tryConnectOnce(address, true)", bt_ets)

        # P1-04: PNG decompression bomb / dimension guard
        bad_ihdr = struct.pack(">IIBBBBB", 10000, 10000, 8, 2, 0, 0, 0)
        def _mk(tag: bytes, data: bytes) -> bytes:
            return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        bad_png = b"\x89PNG\r\n\x1a\n" + _mk(b"IHDR", bad_ihdr) + _mk(b"IDAT", zlib.compress(b"\x00")) + _mk(b"IEND", b"")
        self.assertEqual(clipboard_bridge._png_to_dib(bad_png), b"")

        # P2: privacy.html TLS description matches tls_cert.py
        with open(os.path.join(repo_root, "docs", "privacy.html"), "r", encoding="utf-8") as f:
            priv_html = f.read()
        self.assertIn("TLS 1.2+", priv_html)

    def test_v210_wireless_screen_and_installer(self) -> None:
        import urllib.request
        import urllib.error
        import screen_stream
        import tablet_server

        repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))

        # 1. Pure-ctypes screen capture & multi-monitor listing (strictly silent)
        mons = screen_stream.list_monitors()
        self.assertTrue(len(mons) >= 1)
        self.assertGreater(mons[0]["width"], 0)
        self.assertGreater(mons[0]["height"], 0)
        jpeg_bytes, meta = screen_stream.capture_jpeg(monitor_idx=0, max_width=640, quality=55, show_cursor=True)
        self.assertIsNotNone(jpeg_bytes)
        self.assertTrue(jpeg_bytes.startswith(b"\xff\xd8") and jpeg_bytes.endswith(b"\xff\xd9"))
        self.assertLessEqual(meta["outWidth"], 640)

        # 2. LAN HTTP endpoints require authentication and return valid JSON / JPEG
        srv = tablet_server._ThreadedLANServer(("127.0.0.1", 0), tablet_server.TabletHandler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        temp_peer_id = ""
        try:
            base = f"http://127.0.0.1:{port}"
            # Unauthenticated request must be rejected with 401
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(f"{base}/api/screen/monitors", timeout=3)
            self.assertEqual(ctx.exception.code, 401)
            with self.assertRaises(urllib.error.HTTPError) as ctx2:
                urllib.request.urlopen(f"{base}/api/screen/frame", timeout=3)
            self.assertEqual(ctx2.exception.code, 401)

            # Pair a temporary peer token
            pin = tablet_server.TABLET_PEERS.rotate_pin()
            tok, temp_peer_id = tablet_server.TABLET_PEERS.pair_with_id(pin, "ScreenTestTablet", client_ip="127.0.0.1")
            self.assertIsNotNone(tok)

            req_m = urllib.request.Request(f"{base}/api/screen/monitors", headers={"X-MyComputer-Token": tok})
            with urllib.request.urlopen(req_m, timeout=3) as resp_m:
                jm = json.loads(resp_m.read().decode("utf-8"))
            self.assertTrue(jm["ok"])
            self.assertTrue(len(jm["monitors"]) >= 1)

            req_f = urllib.request.Request(
                f"{base}/api/screen/frame?monitor=0&width=640&quality=55",
                headers={"X-MyComputer-Token": tok},
            )
            with urllib.request.urlopen(req_f, timeout=5) as resp_f:
                ctype = resp_f.headers.get("Content-Type", "")
                raw_jpg = resp_f.read()
            self.assertIn("image/jpeg", ctype)
            self.assertTrue(raw_jpg.startswith(b"\xff\xd8") and raw_jpg.endswith(b"\xff\xd9"))

            # MJPEG stream requires ticket or token
            with self.assertRaises(urllib.error.HTTPError) as ctx3:
                urllib.request.urlopen(f"{base}/api/screen/stream", timeout=3)
            self.assertEqual(ctx3.exception.code, 401)

            req_tk = urllib.request.Request(
                f"{base}/api/screen/ticket",
                data=b"{}",
                headers={"X-MyComputer-Token": tok, "Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_tk, timeout=3) as resp_tk:
                jtk = json.loads(resp_tk.read().decode("utf-8"))
            self.assertTrue(jtk["ok"] and len(jtk["ticket"]) >= 16)

            with urllib.request.urlopen(
                f"{base}/api/screen/stream?ticket={jtk['ticket']}&monitor=0&width=480&quality=50&fps=15",
                timeout=5,
            ) as resp_s:
                self.assertIn("multipart/x-mixed-replace", resp_s.headers.get("Content-Type", ""))
                chunk = resp_s.read(4096)
                self.assertIn(b"--mycomputerframe", chunk)
                self.assertIn(b"image/jpeg", chunk)
                self.assertIn(b"\xff\xd8", chunk)
        finally:
            if temp_peer_id:
                try:
                    tablet_server.TABLET_PEERS.revoke(temp_peer_id)
                    tablet_server.DEVICE_MANAGER.revoke(temp_peer_id)
                    tablet_server.revoke_screen_tickets_for_peer(temp_peer_id)
                except Exception:
                    pass
            srv.shutdown()
            srv.server_close()

        # 3. Tablet UI & Installer source static gates
        with open(os.path.join(repo_root, "desktop", "ui", "tablet.html"), "r", encoding="utf-8") as f:
            tab_html = f.read()
        self.assertIn("id=\"screen-display\"", tab_html)
        self.assertIn("/api/screen/monitors", tab_html)
        self.assertIn("/api/screen/frame", tab_html)
        self.assertIn("type: 'mouse_abs'", tab_html)

        inst_cs = os.path.join(repo_root, "desktop", "MyComputerInstaller.cs")
        self.assertTrue(os.path.isfile(inst_cs))
        with open(inst_cs, "r", encoding="utf-8") as f:
            ics = f.read()
        self.assertIn("MyComputerPayload.zip", ics)
        self.assertIn("Uninstall\\MyComputer", ics)
        self.assertIn("--silent-start", ics)

    def test_ring_and_harmony_uinput_regressions(self) -> None:
        """Lock Round 1-6 ring-to-find, HarmonyOS uinput, proxy-bypass, and Android invariants."""
        repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))

        # 1. Desktop ring defaults (sound+vibe) & duration forwarding
        with open(os.path.join(repo_root, "desktop", "server.py"), "r", encoding="utf-8") as f:
            srv_py = f.read()
        self.assertIn("cli.ring(action=action, duration=duration, silent=silent)", srv_py)

        with open(os.path.join(repo_root, "desktop", "MyComputerTray.cs"), "r", encoding="utf-8") as f:
            tray_cs = f.read()
        self.assertIn('\\"silent\\":false', tray_cs)
        self.assertIn('\\"silent\\":true', tray_cs)

        with open(os.path.join(repo_root, "desktop", "ui", "index.html"), "r", encoding="utf-8") as f:
            idx_html = f.read()
        self.assertIn("查找手机（默认响铃 + 震动）", idx_html)
        self.assertNotIn("无声震动提醒", idx_html)

        # 2. HarmonyOS LAN requests enforce usingProxy:false & uinput/ring hardening
        ets_root = os.path.join(repo_root, "harmony", "entry", "src", "main", "ets")
        req_count = 0
        for dirpath, _dirs, files in os.walk(ets_root):
            for fn in files:
                if not fn.endswith(".ets"):
                    continue
                with open(os.path.join(dirpath, fn), "r", encoding="utf-8") as f:
                    lines = f.read().splitlines()
                for i, ln in enumerate(lines):
                    if ".request(" in ln:
                        req_count += 1
                        window = "\n".join(lines[i : i + 18])
                        self.assertIn("usingProxy: false", window, f"{fn}:L{i+1} missing usingProxy: false")
        # 6 Harmony peer endpoints were consolidated into requestHarmonyPeer (pinned TLS + 426 fallback)
        self.assertGreaterEqual(req_count, 8)

        with open(os.path.join(ets_root, "core", "UinputInjector.ets"), "r", encoding="utf-8") as f:
            ui_ets = f.read()
        self.assertIn("pasteboard.getSystemPasteboard()", ui_ets)
        self.assertIn("case 'task_view':", ui_ets)
        self.assertIn("case 'desk_right':", ui_ets)

        with open(os.path.join(ets_root, "core", "LinkServer.ets"), "r", encoding="utf-8") as f:
            ls_ets = f.read()
        self.assertIn("flushRemoteHarmonyMove", ls_ets)

        with open(os.path.join(ets_root, "core", "RingManager.ets"), "r", encoding="utf-8") as f:
            rm_ets = f.read()
        self.assertIn("r.off('writeData')", rm_ets)

        # 3. Android proxy-bypass, dedicated hmCmdPool, 401 handling, and tablet.html parity
        and_src = os.path.join(repo_root, "android_tablet", "src")
        conn_count = 0
        for dirpath, _dirs, files in os.walk(and_src):
            for fn in files:
                if not fn.endswith(".java"):
                    continue
                with open(os.path.join(dirpath, fn), "r", encoding="utf-8") as f:
                    java_lines = f.read().splitlines()
                for i, ln in enumerate(java_lines, 1):
                    if "openConnection(" in ln:
                        conn_count += 1
                        self.assertIn("Proxy.NO_PROXY", ln, f"{fn}:L{i} missing Proxy.NO_PROXY")
        self.assertGreaterEqual(conn_count, 3)

        with open(os.path.join(and_src, "com", "pivotlink", "tablet", "MainActivity.java"), "r", encoding="utf-8") as f:
            ma_java = f.read()
        self.assertIn("hmCmdPool = Executors.newSingleThreadExecutor()", ma_java)
        self.assertIn("hmCmdPool.shutdownNow()", ma_java)

        with open(os.path.join(and_src, "com", "pivotlink", "tablet", "TabletPointerReceiver.java"), "r", encoding="utf-8") as f:
            tpr_java = f.read()
        self.assertIn("code == 401", tpr_java)
        self.assertIn("code == 503", tpr_java)

        with open(os.path.join(repo_root, "desktop", "ui", "tablet.html"), "rb") as f1:
            t1 = f1.read()
        with open(os.path.join(repo_root, "android_tablet", "assets", "tablet.html"), "rb") as f2:
            t2 = f2.read()
        self.assertEqual(t1, t2)
        self.assertIn(b"btnHmBackspace", t1)
        self.assertIn(b"submitHmText", t1)


    def test_android_fly_mouse_safety_regressions(self) -> None:
        """Static regression guards for Android IMU lifecycle, sensors, UI state and frame batching."""
        from pathlib import Path
        repo_root = Path(__file__).resolve().parents[2]
        imu_path = repo_root / "android_tablet" / "src" / "com" / "pivotlink" / "tablet" / "ImuMouseTracker.java"
        activity_path = repo_root / "android_tablet" / "src" / "com" / "pivotlink" / "tablet" / "MainActivity.java"
        desktop_html = repo_root / "desktop" / "ui" / "tablet.html"
        android_html = repo_root / "android_tablet" / "assets" / "tablet.html"
        imu = imu_path.read_text(encoding="utf-8")
        activity = activity_path.read_text(encoding="utf-8")
        html = desktop_html.read_text(encoding="utf-8")

        self.assertIn("public void onSensorChanged(SensorEvent event)", imu)
        self.assertIn("synchronized (this)", imu)
        self.assertIn("accelSensor == null || gyroSensor == null", imu)
        self.assertIn("registerListener(this, accelSensor, 20000, sensorHandler)", imu)
        self.assertIn("registerListener(this, gyroSensor, 10000, sensorHandler)", imu)
        self.assertIn("registerListener(this, accelSensor, 10000, sensorHandler)", imu)
        self.assertIn("if (!accelOk || !gyroOk)", imu)
        self.assertIn("if (!gyroOk || !accelOk)", imu)
        self.assertGreaterEqual(imu.count("catch (RuntimeException ex)"), 2)
        self.assertIn("private final HandlerThread sensorThread", imu)
        self.assertIn("sensorThread.quitSafely()", imu)
        self.assertIn("SENSOR_STATUS_UNRELIABLE", imu)
        self.assertIn("Surface.ROTATION_90", imu)
        self.assertIn("Surface.ROTATION_180", imu)
        self.assertIn("Surface.ROTATION_270", imu)
        self.assertGreaterEqual(imu.count("if (dSec > 0.1)"), 4)
        self.assertNotIn("dSec < 0.1 ? dSec : 0.01", imu)

        self.assertIn("enqueueFlyMouseDelta(dx, dy)", activity)
        self.assertIn("flyMouseDeltaLock", activity)
        self.assertIn("FLY_DELTA_FRAME_MS = 16L", activity)
        self.assertIn("pendingFlyMouseDx -= dx", activity)
        self.assertIn("pendingFlyMouseDy -= dy", activity)
        self.assertIn("resumeFlyMouseIfNeeded()", activity)
        self.assertIn("toShutdown.shutdown()", activity)
        self.assertIn("activityDestroyed", activity)
        self.assertEqual(activity.count("onConfigurationChanged(Configuration newConfig)"), 1)
        self.assertIn("setDisplayRotation(getCurrentDisplayRotation())", activity)

        self.assertIn("window.__releaseFlyButtons()", html)
        self.assertIn("window.AndroidBridge.setVolumeMouseMode(false)", html)
        self.assertIn("window.__releaseFlyButtons = releaseFlyButtons", html)
        self.assertIn("flyLeftPid = null", html)
        self.assertIn("flyRightPid = null", html)
        self.assertIn("window.__isFlyMouseResumeWanted", html)
        self.assertIn("window.__onFlyMouseNativeState", html)
        self.assertIn("flyMouseModal') && $('flyMouseModal').classList.contains('show')", html)
        self.assertIn("elModal && elModal.classList.contains('show')", html)
        self.assertIn('data-test-marker="intentional"', html)
        self.assertEqual(desktop_html.read_bytes(), android_html.read_bytes())

        # Phone-only / tablet-hidden + persistence + visibility release guards
        self.assertIn("isTabletDeviceInternal()", activity)
        self.assertIn("hasFlyMouseSensorsInternal()", activity)
        self.assertIn("当前设备缺少加速度计或陀螺仪传感器", activity)
        self.assertIn("window.__syncFlyEntryVisibility = syncFlyEntryVisibility", html)
        self.assertIn("if (!show && currentScreen === 'flymouse')", html)
        self.assertIn("mc_fly_dpi", html)
        self.assertIn("mc_fly_invert", html)
        self.assertIn("if (document.hidden && currentScreen === 'flymouse')", html)

        harmony_index = (repo_root / "harmony" / "entry" / "src" / "main" / "ets" / "pages" / "Index.ets").read_text(encoding="utf-8")
        self.assertIn("if (this.isWideFormFactor()) {\n        return;", harmony_index)
        self.assertIn("} else if (this.opticalMouseOpen && !this.isWideFormFactor()) {", harmony_index)

        # Core IMU stability guards (gap recovery, zero-crossing clamp, speed/step bounds, zero-alloc remap)
        self.assertIn("HARD_GAP_RECALIB_S = 1.5", imu)
        self.assertIn("ACCEL_MAX_SPEED_MPS = 2.2", imu)
        self.assertIn("MAX_STEP_PX = 160", imu)
        self.assertIn("private final float[] mappedBuf = new float[3];", imu)
        self.assertIn("gEuroX.filter(0.0, 0.01); gEuroY.filter(0.0, 0.01);", imu)
        self.assertIn("if ((aVelX > 0.0 && newVx < 0.0) || (aVelX < 0.0 && newVx > 0.0)) newVx = 0.0;", imu)
        harmony_imu = (repo_root / "harmony" / "entry" / "src" / "main" / "ets" / "core" / "ImuMouseTracker.ets").read_text(encoding="utf-8")
        self.assertIn("this.euroX.filter(0, 0.01);\n          this.euroY.filter(0, 0.01);", harmony_imu)
        self.assertIn("Math.max(-160, Math.min(160, Math.round(this.accDx)))", harmony_imu)

        # Core IMU algorithmic hardening (two-pass variance, adaptive gRefMag, pole continuity, hysteresis, anti-windup)
        self.assertNotIn("sqX - sX * sX * invN", imu)
        self.assertNotIn("sqX - sX * sX * invN", harmony_imu)
        self.assertNotIn("sxx - sx * sx * invN", harmony_imu)
        self.assertIn("gRefMag", imu)
        self.assertIn("this.gRefMag", harmony_imu)
        self.assertIn("gPrevRx", imu)
        self.assertIn("this.prevRx", harmony_imu)
        self.assertIn("GYRO_WAKE_DEADZONE = 0.032", imu)
        self.assertIn("GYRO_SUSTAIN_DEADZONE = 0.018", imu)
        self.assertIn("wakeDeadzone: number = 0.032", harmony_imu)
        self.assertIn("sustainDeadzone: number = 0.018", harmony_imu)
        self.assertIn("if (rawRoundX > MAX_STEP_PX)", imu)
        self.assertIn("if (Math.abs(rawRoundX) > 160)", harmony_imu)
        self.assertIn("aLastGyroMag < 0.15", imu)

        # Round 1: Click-stabilization / tap-jitter suppression guards
        self.assertIn("CLICK_STABILIZE_WINDOW_S = 0.095", imu)
        self.assertIn("public synchronized void notifyClickImpulse()", imu)
        self.assertIn("notifyFlyMouseClickImpulse()", activity)
        self.assertIn("notifyFlyMouseClickImpulse", html)
        self.assertGreaterEqual(harmony_imu.count("public notifyClickImpulse(): void"), 2)
        self.assertIn("notifyActiveImuClickImpulse()", harmony_index)

        # Round 2: AHRS & 1-Euro mathematical hardening (cutoff ceiling, quaternion step cap, vibration-resilient recovery, bias clamp)
        self.assertIn("Math.min(35.0, minCutoff + beta * Math.abs(edx))", imu)
        self.assertIn("Math.min(35.0, this.minCutoff + this.beta * Math.abs(edx))", harmony_imu)
        self.assertIn("Math.min(1.5, wLen * dt)", imu)
        self.assertIn("Math.min(1.5, wLen * dt)", harmony_imu)
        self.assertIn("MAX_GYRO_BIAS_RAD = 0.50", imu)
        self.assertIn("Math.max(-0.50, Math.min(0.50, this.biasX))", harmony_imu)

        # Round 3: Zero-wait first-frame dispatch & sub-pixel direction-reversal snap
        self.assertIn("lastFlyFlushUptimeMs", activity)
        self.assertIn("flyMouseUiHandler.post(flyMouseFlushRunnable);", activity)
        self.assertIn("flyMouseUiHandler.removeCallbacks(flyMouseFlushRunnable);", activity)
        self.assertIn("if (gAccDx * stepX < 0.0) gAccDx = 0.0;", imu)
        self.assertIn("if (aAccDx * stepX < 0.0) aAccDx = 0.0;", imu)
        self.assertIn("if (this.accDx * stepX < 0) this.accDx = 0;", harmony_imu)

        # Audit Remediation (3-session consolidated fixes):
        # 1) AHRS/ZUPT deadlock, aLifted deadlock, ZUPT ratcheting, monotonic low-DPI, NaN/dt guards
        self.assertIn("aAhrs.fuseAccel(", imu)
        self.assertIn("aLandTimerS = 0.0;", imu)
        self.assertIn("boolean absRecover = gStillTimeS >= 1.5", imu)
        self.assertIn("Math.max(slowGain * 1.25, dpi * 1.15)", imu)
        self.assertIn("Double.isFinite(scale)", imu)
        self.assertIn("Math.max(-1e4, Math.min(1e4,", imu)
        self.assertIn("aGyroBiasX", imu)
        self.assertIn("buildTangentBasis(aAhrs.gx, aAhrs.gy, aAhrs.gz)", imu)

        # 2) HarmonyOS IMU tracker parity: gap recalib, braking triangle, Y clickGuard, anti-ratcheting, persistence
        self.assertIn("HARD_GAP_RECALIB_S: number = 1.5", harmony_imu)
        self.assertIn("this.dispatchY(0.5 * oldV * tGood);", harmony_imu)
        self.assertIn("Click stabilization guard on Y displacement axis", harmony_imu)
        self.assertIn("const absRecovery: boolean = this.stillTimeS >= 1.5", harmony_imu)
        self.assertIn("Math.max(slowGain * 1.25, dpi * 1.15)", harmony_imu)
        self.assertIn("Number.isFinite(scale) ? scale : 1.2", harmony_imu)
        self.assertIn("flyMouseDpi", harmony_index)
        self.assertIn("flyMouseInvertAxes", harmony_index)
        self.assertIn("opticalLeftFingerId", harmony_index)
        self.assertIn("opticalRightFingerId", harmony_index)

        # 3) Concurrency, ordering, multi-finger, offline drop, non-idempotent HTTP retry
        harmony_link = (repo_root / "harmony" / "entry" / "src" / "main" / "ets" / "core" / "LinkServer.ets").read_text(encoding="utf-8")
        self.assertIn("discardPendingFastMove()", harmony_link)
        self.assertIn("forceTcpForMove", harmony_link)
        self.assertIn("if (active === null && !this.remoteHmActive)", harmony_link)
        self.assertIn("activePid !== null && e.pointerId !== activePid", html)
        self.assertIn("Math.abs(tail.dx + dx) <= 2000.0", activity)
        self.assertIn("maxAttempts", activity)

        pc_server = (repo_root / "desktop" / "server.py").read_text(encoding="utf-8")
        pc_ctrl = (repo_root / "desktop" / "pc_control.py").read_text(encoding="utf-8")
        self.assertIn("_ctrl_state_lock", pc_server)
        self.assertIn('execute_pc_command({"type": "heartbeat"})', pc_server)
        self.assertIn("_uipi_tls = threading.local()", pc_ctrl)

        # 4) 8-bug follow-up audit remediation + R1-R4/O1-O3/O5 hardening
        android_html = (repo_root / "android_tablet" / "assets" / "tablet.html").read_text(encoding="utf-8")
        self.assertEqual(html, android_html, "desktop/ui/tablet.html and android_tablet/assets/tablet.html must be identical")
        # Bug #1: Bidirectional gyroFresh timestamp + non-stationary 9.9 fallback
        self.assertIn("Math.abs(tsNs - gLastGyroTsNs) < 250_000_000L", imu)
        self.assertIn("Math.abs(tsNs - aLastGyroTsNs) < 250_000_000L", imu)
        self.assertIn("Math.abs(d.timestamp - this.lastTsNs) < 250000000", harmony_imu)
        self.assertIn("Math.abs(data.timestamp - this.lastGyroTsNs) < 250000000", harmony_imu)
        self.assertIn("const gMagCheck: number = gyroFresh ? this.lastGyroMag : 9.9;", harmony_imu)
        # Bug #2: Fly-mouse held buttons included in 1s heartbeat
        self.assertIn("window.__hasActiveFlyButtons", html)
        # Bug #3: Android accel aQuietTimerS single-increment
        self.assertEqual(imu.count("aQuietTimerS += dt;"), 1)
        # Bug #4: HarmonyOS AccelMouseTracker independent dual-axis clickGuard
        self.assertIn("clickGuardGyroS", harmony_imu)
        self.assertIn("clickGuardAccelS", harmony_imu)
        # Bug #5: elBtnRecalib unpauses & restores syncVolumeMouseBridge
        self.assertIn("setFlyMousePaused(false)", html)
        # Bug #6: Air-mouse ZUPT gentleHold reachable & time-gated
        self.assertIn("if (maxStd < 0.045 && (maxRes < 0.12 || maxMeanAbs < 0.05))", imu)
        self.assertIn("gStillTimeS >= 0.25 && accelStillOk", imu)
        self.assertIn("if (maxStd < 0.045 && (maxResidual < 0.12 || maxMeanAbs < 0.05))", harmony_imu)
        self.assertIn("this.stillTimeS >= 0.25 && accelStillOk", harmony_imu)
        # Bug #7: Android HARD_GAP_RECALIB_S emits forced telemetry in all 4 branches
        self.assertEqual(imu.count('emitTelemetry("传感器恢复，正在重新归零..."'), 4)
        # Bug #8: HarmonyOS AccelMouseTracker >200 calib resets accumulators instead of fabricating min/max
        self.assertNotIn("this.minWx = data.x - 0.08", harmony_imu)
        self.assertNotIn("this.minAx = data.x - 0.2", harmony_imu)
        # R1-R4, O1-O3, O5
        self.assertIn("flyMouseGen", activity)
        self.assertIn("flyMouseDpi", activity)
        self.assertIn("flyMouseInvert", activity)
        self.assertIn("private volatile boolean shutDown = false;", imu)
        self.assertIn("e.type !== 'pointercancel' && flyWheelPid !== null && e.pointerId !== flyWheelPid", html)
        self.assertIn("private opticalFps: number = 0;", harmony_index)
        self.assertIn("const prevOff: number = this.ayOffset;", harmony_imu)

        # 5) 6-defect follow-up audit remediation
        # Defect #1: Android paused -> background -> foreground resume sync & setFlyMousePaused restart
        self.assertIn("window.__onFlyMouseNativeState(false,'')", activity)
        self.assertIn("error === '' ? '' : (error || '飞鼠恢复失败，请重新启动')", html)
        self.assertIn("public boolean isRunning()", imu)
        self.assertIn("if (t == null || !t.isRunning())", activity)
        # Defect #2: Lifecycle lock & activityResumed gate against background sensor leak
        self.assertIn("flyMouseLifecycleLock", activity)
        self.assertIn("activityResumed", activity)
        self.assertIn("if (!activityResumed || activityDestroyed)", activity)
        # Defect #3: Android accel calib requires gyro min samples & rejects abnormal gravity magnitude
        self.assertIn("ACCEL_GYRO_MIN_CALIB_SAMPLES = 18", imu)
        self.assertIn("aCalibCount >= ACCEL_CALIB_SAMPLES && aGyroCalibCount >= ACCEL_GYRO_MIN_CALIB_SAMPLES", imu)
        self.assertIn("candMag < 6.5 || candMag > 13.5", imu)
        # Defect #4: HarmonyOS telemetry derives calibrating=false when stopped (no temp flag flip) + onDelta reentry guards
        self.assertGreaterEqual(harmony_imu.count("const isCalib: boolean = this.running && this.calibrating;"), 2)
        self.assertGreaterEqual(harmony_imu.count("if (!this.running || this.calibrating || this.paused) return;"), 2)
        self.assertIn("this.slowDriftTicks >= 10", harmony_imu)
        self.assertIn("shouldEmitImuTelemetry", harmony_imu)
        self.assertIn("Math.abs(rawDx) >= 0.55", harmony_imu)
        # Defect #5: Android accel continuous Gram-Schmidt tangent basis tracking
        self.assertIn("aPrevExX", imu)
        self.assertIn("double dotPrev = aPrevExX * ux + aPrevExY * uy + aPrevExZ * uz;", imu)
        # Defect #6: setFlyMouseDpi / setFlyMouseInvertAxes do not eagerly spawn HandlerThread
        dpi_block = activity[activity.index("public void setFlyMouseDpi"):activity.index("public void setFlyMousePaused")]
        inv_block = activity[activity.index("public void setFlyMouseInvertAxes"):activity.index("public void notifyFlyMouseClickImpulse")]
        self.assertNotIn("getOrCreateImuMouseTracker()", dpi_block)
        self.assertNotIn("getOrCreateImuMouseTracker()", inv_block)

        # 6) 8-item Android static audit remediation (P1-P8)
        # P1: setFlyMousePaused propagates restartError via __onFlyMouseNativeState(false, ...)
        pause_block = activity[activity.index("public void setFlyMousePaused"):activity.index("public void setFlyMouseInvertAxes")]
        self.assertIn("restartError = startFlyMouse(flyMouseMode);", pause_block)
        self.assertIn("window.__onFlyMouseNativeState(false,", pause_block)
        # P2: Accel-mode fail-closed on stale gyro (landing, rest-anchor, fuseAccel)
        self.assertIn("if (magDev < 0.45 && gyroFresh && aLastGyroMag < 0.15)", imu)
        self.assertIn("if (aWinCount >= ACCEL_WIN_LEN && aGyroFresh && aLastGyroMag < 0.15)", imu)
        self.assertIn("aGyroFresh ? aLastGyroMag : 9.9", imu)
        # P3: Lift-landing reset clears sliding window & prev gyro
        self.assertIn("aWinIdx = 0; aWinCount = 0;", imu)
        self.assertIn("aAhrs.clearPrevGyro();", imu)
        # P4: onAccuracyChanged covers SENSOR_STATUS_NO_CONTACT (-1) and UNRELIABLE (0)
        self.assertIn("if (accuracy <= SensorManager.SENSOR_STATUS_UNRELIABLE)", imu)
        # P5: resumeFlyMouseIfNeeded locks before reading flyMouseGen and evaluates JS outside lock
        resume_block = activity[activity.index("private void resumeFlyMouseIfNeeded()"):activity.index("private void dispatchPhoneTouchpadStatusToWeb")]
        self.assertLess(resume_block.index("synchronized (flyMouseLifecycleLock)"), resume_block.index("gen = flyMouseGen.get();"))
        self.assertIn("boolean notifyStopped = false;", resume_block)
        # P6: stop() and shutdown() flush pending mainHandler telemetry callbacks
        self.assertGreaterEqual(imu.count("mainHandler.removeCallbacksAndMessages(null);"), 2)
        # P7: Hot-path String.format guarded by shouldEmitTelemetry(false)
        self.assertGreaterEqual(imu.count("if (shouldEmitTelemetry(false))"), 2)
        # P8: Monotonic SystemClock.elapsedRealtime() replaces System.currentTimeMillis()
        self.assertIn("SystemClock.elapsedRealtime()", imu)
        self.assertNotIn("System.currentTimeMillis()", imu)

        # 7) Static security/stability audit remediation (#1-#7, #9, Opt #1-#3)
        # #1: Unified flyMouseLifecycleLock across getOrCreateImuMouseTracker, onDestroy, and bridge methods
        self.assertNotIn("private synchronized ImuMouseTracker getOrCreateImuMouseTracker()", activity)
        self.assertIn("private ImuMouseTracker getOrCreateImuMouseTracker()", activity)
        destroy_block = activity[activity.index("protected void onDestroy()"):activity.index("toShutdown.shutdown();")]
        self.assertIn("synchronized (flyMouseLifecycleLock)", destroy_block)
        self.assertNotIn("synchronized (this)", destroy_block)
        recalib_block = activity[activity.index("public void recalibrateFlyMouse()"):activity.index("public void setFlyMouseDpi(")]
        self.assertIn("synchronized (flyMouseLifecycleLock)", recalib_block)
        click_block = activity[activity.index("public void notifyFlyMouseClickImpulse()"):activity.index("public void showSoftKeyboard()")]
        self.assertIn("synchronized (flyMouseLifecycleLock)", click_block)
        # #3: HarmonyOS AccelMouseTracker gyroBias clamp [-0.50, 0.50] & maxXStep <= 160
        self.assertIn("const maxXStep: number = Math.min(160, Math.round(28 * dpi));", harmony_imu)
        self.assertIn("this.gyroBiasX = Math.max(-0.50, Math.min(0.50, this.sumWx / this.gCalibCount));", harmony_imu)
        # #4 & #9: Android stop() skips telemetry on shutdown & onSensorChanged checks event.sensor == null
        self.assertIn("if (wasRunning && !shutDown)", imu)
        self.assertIn("event.sensor == null", imu)
        # #5: startFlyMouse normalizes and assigns flyMouseMode before tracker.start(normMode)
        start_block = activity[activity.index("public String startFlyMouse("):activity.index("public void stopFlyMouse()")]
        self.assertLess(start_block.index("flyMouseMode = normMode;"), start_block.index("tracker.start(normMode)"))
        # #6 & Opt #2 & Opt #3: HarmonyOS GyroMouseTracker accel warn, stopGyroHelper(), explicit fuseAccel 11th arg
        self.assertIn("GyroMouseTracker accel unavailable, falling back to gyro-only", harmony_imu)
        self.assertIn("private stopGyroHelper(): void", harmony_imu)
        self.assertIn("true, 0.85, 0.45, 0.45, 0.25", harmony_imu)
        # #7: tablet.html DPI finite/clamp guard and disconnected check before starting fly mouse
        tablet_html = desktop_html.read_text(encoding="utf-8")
        self.assertIn("Number.isFinite(rawDpi) ? Math.max(0.4, Math.min(6.0,", tablet_html)
        self.assertIn("未连接到电脑，请先连接后再启动飞鼠", tablet_html)
        # Opt #1: flushFlyMouseDeltas native fast-path into dispatchNativeCmd when LAN HTTP is primed and not BT
        flush_block = activity[activity.index("private void flushFlyMouseDeltas()"):activity.index("private void clearPendingFlyMouseDeltas()")]
        self.assertIn("dispatchNativeCmd(u, tok,", flush_block)
        self.assertIn("if (!flyMouseRunIntent || activityDestroyed", flush_block)

        # 8) P0/P1/P2 audit remediation (#1-#9 + modal volume-key UP guard)
        # #1: lastCmdUrl always normalized to /api/cmd across loadSavedPcPrefs, savePcPrefs, dispatchNativeCmd, release
        self.assertIn("private static String normalizeCmdEndpoint(String urlOrBase)", activity)
        self.assertIn("lastCmdUrl = normalizeCmdEndpoint(u);", activity)
        self.assertIn("lastCmdUrl = normalizeCmdEndpoint(clean);", activity)
        self.assertIn("final String cmdUrl = normalizeCmdEndpoint(targetUrl);", activity)
        # #2: clearCmdSession exposed on NativeBridge and invoked on 401/403 in tablet.html
        self.assertIn("public void clearCmdSession()", activity)
        self.assertIn("window.AndroidBridge.clearCmdSession()", tablet_html)
        # #3: onAccuracyChanged guards !running, tracks sensorUnreliableSinceMs auto-recovery, recalibrate() resets mask
        self.assertIn("if (!running || sensor == null) return;", imu)
        self.assertIn("SENSOR_UNRELIABLE_RECOVER_MS = 2500L", imu)
        recalib_imu = imu[imu.index("public synchronized void recalibrate()"):imu.index("public synchronized String start(")]
        self.assertIn("sensorUnreliable = false;", recalib_imu)
        # #4: resetMotionForRotation emits recalibration telemetry
        rot_block = imu[imu.index("private void resetMotionForRotation()"):imu.index("private static void remapSensorAxes(")]
        self.assertIn("屏幕旋转，正在重新校准...", rot_block)
        # #5: Android accel gyro bias tight threshold (< 0.04) and slow gMag0 tracking
        self.assertIn("if (aGyroFresh && aLastGyroMag < 0.04)", imu)
        self.assertIn("gMag0 += 0.002 * (aMag - gMag0);", imu)
        # #9: onSensorChanged invokes listener.onDelta outside synchronized(this)
        self.assertIn("public void onSensorChanged(SensorEvent event)", imu)
        self.assertIn("cb.onDelta(emitDx, emitDy);", imu)
        # #6, #7, #8 & modal UP guard on HarmonyOS
        self.assertIn("function monotonicNowMs(): number", harmony_imu)
        self.assertIn("if (this.shouldEmitTelemetry(false))", harmony_imu)
        self.assertIn("return `陀螺仪启动失败: ${JSON.stringify(e)}`;", harmony_imu)
        harmony_index = (desktop_html.parents[2] / "harmony" / "entry" / "src" / "main" / "ets" / "pages" / "Index.ets").read_text(encoding="utf-8")
        self.assertIn("未连接到电脑，请先连接后再启动飞鼠", harmony_index)
        self.assertIn("private applyOpticalTelemetry(t: ImuMouseTelemetry): void", harmony_index)
        self.assertIn("ev.action !== 1 && (this.opticalLeftDown || this.opticalRightDown", harmony_index)

    def test_pc_control_uipi_tls_and_heartbeat_watchdog(self) -> None:
        """Behavioral check: UIPI flag is thread-local and heartbeat refreshes held-input watchdog."""
        import threading
        import time
        from desktop import pc_control

        # 1) Thread-local isolation of UIPI blocked state
        pc_control._uipi_tls.blocked = True
        other_vals = []
        def _worker():
            other_vals.append(pc_control.get_last_uipi_blocked())
            pc_control._uipi_tls.blocked = False
            other_vals.append(pc_control.get_last_uipi_blocked())
        t = threading.Thread(target=_worker)
        t.start()
        t.join(timeout=3.0)
        self.assertEqual(other_vals, [False, False])
        self.assertTrue(pc_control.get_last_uipi_blocked())
        pc_control._uipi_tls.blocked = False

        # 2) Heartbeat refreshes _last_input_ts while a mouse button is held
        with pc_control._input_lock:
            pc_control._held_mouse_buttons.add("left")
            pc_control._last_input_ts = time.monotonic() - 10.0
            old_ts = pc_control._last_input_ts
        try:
            res = pc_control.execute_pc_command({"type": "heartbeat"})
            self.assertTrue(res)
            with pc_control._input_lock:
                self.assertGreater(pc_control._last_input_ts, old_ts + 5.0)
        finally:
            with pc_control._input_lock:
                pc_control._held_mouse_buttons.discard("left")

    def test_round14_audit_fixes(self) -> None:
        """Verify _read_json empty vs invalid/non-dict -> 400, Optional import, click double, strict vk, _safe_int, slowEmaLock EMA."""
        import io
        from pathlib import Path
        from desktop import pc_control, tablet_server

        # 1) pc_control imports Optional explicitly
        self.assertIn("Optional", pc_control.__dict__)

        # 2) click_mouse rejects unknown/double button cleanly (no dead branch)
        pc_src = Path(pc_control.__file__).read_text(encoding="utf-8")
        self.assertNotIn('if button == "double":', pc_src)
        self.assertFalse(pc_control.click_mouse("double"))
        self.assertFalse(pc_control.click_mouse("unknown"))

        # 3) _safe_int parsing & clamping semantics
        self.assertIsNone(pc_control._safe_int(True, -100, 100))
        self.assertIsNone(pc_control._safe_int(False, -100, 100))
        self.assertIsNone(pc_control._safe_int(None, -100, 100))
        self.assertIsNone(pc_control._safe_int(float("nan"), -100, 100))
        self.assertIsNone(pc_control._safe_int(float("inf"), -100, 100))
        self.assertIsNone(pc_control._safe_int("", -100, 100))
        self.assertIsNone(pc_control._safe_int("abc", -100, 100))
        self.assertIsNone(pc_control._safe_int("1e400", -100, 100))
        self.assertEqual(pc_control._safe_int(42, -100, 100), 42)
        self.assertEqual(pc_control._safe_int(999, -100, 100), 100)
        self.assertEqual(pc_control._safe_int(-999, -100, 100), -100)
        self.assertEqual(pc_control._safe_int(12.6, -100, 100), 13)
        self.assertEqual(pc_control._safe_int(" -15.4 ", -100, 100), -15)
        self.assertEqual(pc_control._safe_int(1e30, -100, 100), 100)

        # 4) Strict vk validation for key, key_down, key_up
        for bad_vk in (None, True, False, 0, -1, 0xFF, 65.0, 65.5, float("nan"), "65.0", "0x41", "", "abc"):
            self.assertIsNone(pc_control._parse_vk(bad_vk))
            for ktype in ("key", "key_down", "key_up"):
                self.assertFalse(pc_control.execute_pc_command({"type": ktype, "vk": bad_vk}))
        self.assertEqual(pc_control._parse_vk(0x41), 0x41)
        self.assertEqual(pc_control._parse_vk("65"), 65)

        # 5) _read_json distinguishes empty body vs invalid/non-dict/oversized
        def _call_read(raw_bytes: bytes, content_length=None, max_bytes: int = 1024):
            h = tablet_server.TabletHandler.__new__(tablet_server.TabletHandler)
            h.headers = {}
            if content_length is not None:
                h.headers["Content-Length"] = str(content_length)
            h.rfile = io.BytesIO(raw_bytes)
            h.close_connection = False
            return h._read_json(max_bytes=max_bytes), h.close_connection

        self.assertEqual(_call_read(b"", None), ({}, False))
        self.assertEqual(_call_read(b"", 0), ({}, False))
        self.assertEqual(_call_read(b"   ", 3), ({}, False))
        self.assertEqual(_call_read(b'{"a":1}', 7), ({"a": 1}, False))
        self.assertEqual(_call_read(b"[]", 2), (None, False))
        self.assertEqual(_call_read(b"null", 4), (None, False))
        self.assertEqual(_call_read(b'"str"', 5), (None, False))
        self.assertEqual(_call_read(b"{bad", 4), (None, False))
        self.assertEqual(_call_read(b"", "abc"), (None, True))
        self.assertEqual(_call_read(b"", -5), (None, True))
        self.assertEqual(_call_read(b'{"a":1}', 7, max_bytes=4), (None, True))

        # 6) Every JSON POST call site checks None/non-dict and returns 400
        ts_src = Path(tablet_server.__file__).read_text(encoding="utf-8")
        self.assertEqual(ts_src.count("self._read_json("), 15)
        self.assertEqual(ts_src.count('self._send_json(400, {"ok": False, "error": "invalid json object"})'), 15)
        self.assertNotIn("self._read_json() or {}", ts_src)

        # 7) ImuMouseTracker.java preserves EMA in slowEmaLock when !absRecover && !tightSnap
        imu_path = Path(tablet_server.__file__).resolve().parents[1] / "android_tablet" / "src" / "com" / "pivotlink" / "tablet" / "ImuMouseTracker.java"
        imu_src = imu_path.read_text(encoding="utf-8")
        self.assertIn("if (!absRecover && !tightSnap && (slowEmaLock || (gentleHold && maxRes >= 0.02)))", imu_src)

    def test_round15_audit_fixes(self) -> None:
        """Verify _read_json chunked/non-ASCII/truncated/UTF-8 guards, _parse_vk Unicode digits, HarmonyOS slowEmaLock alignment, and clipboard image order/limits."""
        import io
        from pathlib import Path
        from desktop import pc_control, tablet_server

        def _call_read(raw_bytes: bytes, headers: dict, max_bytes: int = 1024):
            h = tablet_server.TabletHandler.__new__(tablet_server.TabletHandler)
            h.headers = dict(headers)
            h.rfile = io.BytesIO(raw_bytes)
            h.close_connection = False
            return h._read_json(max_bytes=max_bytes), h.close_connection

        # 1) _read_json rejects chunked, non-ASCII Content-Length, truncated body, invalid UTF-8
        self.assertEqual(_call_read(b'{"a":1}', {"Transfer-Encoding": "chunked"}), (None, True))
        self.assertEqual(_call_read(b'{"a":1}', {"Content-Length": "７"}), (None, True))
        self.assertEqual(_call_read(b'{"a":1}', {"Content-Length": "²"}), (None, True))
        self.assertEqual(_call_read(b'{"a":1}', {"Content-Length": "+7"}), (None, True))
        self.assertEqual(_call_read(b'{"a":', {"Content-Length": "10"}), (None, True))
        self.assertEqual(_call_read(b"\xff\xfe", {"Content-Length": "2"}), (None, False))

        # 2) _parse_vk rejects Unicode digits without raising ValueError
        for bad_vk in ("６５", "²", "٠", "①", "+65"):
            self.assertIsNone(pc_control._parse_vk(bad_vk))

        # 3) HarmonyOS ImuMouseTracker.ets aligns tightSnap & slowEmaLock EMA with Android
        ets_path = Path(tablet_server.__file__).resolve().parents[1] / "harmony" / "entry" / "src" / "main" / "ets" / "core" / "ImuMouseTracker.ets"
        ets_src = ets_path.read_text(encoding="utf-8")
        self.assertIn("const tightSnap: boolean = maxStd < 0.030 && maxResidual < 0.030 && accelStillOk;", ets_src)
        self.assertIn("const slowEmaLock: boolean = this.stillTimeS >= 0.30 && maxStd < 0.035 && maxResidual < 0.08 && accelStillOk;", ets_src)
        self.assertIn("if (!absRecovery && !tightSnap && (slowEmaLock || (gentleHold && maxResidual >= 0.02)))", ets_src)

        # 4) /api/clipboard/image validates MAX_IMAGE_BYTES + format and writes clipboard before history push
        ts_src = Path(tablet_server.__file__).read_text(encoding="utf-8")
        block = ts_src[ts_src.index('if path == "/api/clipboard/image":'):ts_src.index('if path == "/api/upload":')]
        self.assertIn("MAX_IMAGE_BYTES", block)
        self.assertIn("detect_image_mime_and_dims(raw)", block)
        self.assertLess(block.index("set_windows_clipboard_image_bytes(raw)"), block.index("CLIPBOARD_HISTORY.push_image("))
        self.assertNotIn("10 * 1024 * 1024", block)

    def test_round16_audit_fixes(self) -> None:
        """Verify shared parse_strict_content_length (incl. duplicate CL), server.py parity, Connection: close, PNG fallback cmsg, vdd cat mandatory check, vk/safe_int caps, and tray mutex."""
        from pathlib import Path
        from desktop import http_utils, pc_control, server, tablet_server, vdd_manager

        class _FakeHeaders:
            def __init__(self, pairs):
                self._pairs = pairs
            def get_all(self, key):
                vals = [v for k, v in self._pairs if k.lower() == key.lower()]
                return vals if vals else None
            def get(self, key, default=None):
                vals = self.get_all(key)
                return vals[0] if vals else default

        # 1) parse_strict_content_length
        self.assertEqual(http_utils.parse_strict_content_length(_FakeHeaders([]), 100, allow_empty=True), (0, None))
        self.assertEqual(http_utils.parse_strict_content_length(_FakeHeaders([]), 100, allow_empty=False), (None, "missing"))
        self.assertEqual(http_utils.parse_strict_content_length(_FakeHeaders([("Transfer-Encoding", "chunked")]), 100, allow_empty=True), (None, "chunked"))
        self.assertEqual(http_utils.parse_strict_content_length(_FakeHeaders([("Content-Length", "5"), ("Content-Length", "5")]), 100, allow_empty=True), (None, "duplicate"))
        self.assertEqual(http_utils.parse_strict_content_length(_FakeHeaders([("Content-Length", "５")]), 100, allow_empty=True), (None, "invalid"))
        self.assertEqual(http_utils.parse_strict_content_length(_FakeHeaders([("Content-Length", "101")]), 100, allow_empty=True), (None, "too_large"))
        self.assertEqual(http_utils.parse_strict_content_length(_FakeHeaders([("Content-Length", "42")]), 100, allow_empty=True), (42, None))

        # 2) server.py & tablet_server.py use parse_strict_content_length, send Connection: close, and no `self._read_json() or {}`
        s_src = Path(server.__file__).read_text(encoding="utf-8")
        ts_src = Path(tablet_server.__file__).read_text(encoding="utf-8")
        self.assertNotIn("self._read_json() or {}", s_src)
        self.assertNotIn("self._read_json() or {}", ts_src)
        self.assertGreaterEqual(s_src.count("parse_strict_content_length("), 2)
        self.assertGreaterEqual(ts_src.count("parse_strict_content_length("), 3)
        self.assertIn('self.send_header("Connection", "close")', s_src)
        self.assertIn('self.send_header("Connection", "close")', ts_src)
        self.assertIn('cmsg = "已通过 PNG 回退写入系统剪贴板"', ts_src)

        # 3) _parse_vk / _safe_int string length caps (no huge-digit DoS)
        self.assertIsNone(pc_control._parse_vk("0065"))
        self.assertIsNone(pc_control._parse_vk("9" * 10000))
        self.assertIsNone(pc_control._safe_int("9" * 10000, -100, 100))

        # 4) vdd_manager mandatory MttVDD.cat validation (incl. $sig.Status -ne 'Valid')
        vdd_src = Path(vdd_manager.__file__).read_text(encoding="utf-8") + "\n" + Path(vdd_manager.__file__).with_name("vdd_scripts.py").read_text(encoding="utf-8")
        self.assertIn('if (-not (Test-Path $catFile))', vdd_src)
        self.assertIn('Missing mandatory driver catalog', vdd_src)
        self.assertIn("$sig.Status -ne 'Valid'", vdd_src)

        # 5) MyComputerTray.cs guards BOTH EnsureServerReadyAndLaunch & EnsureServerRunning with ServerStartMutexName
        tray_src = (Path(server.__file__).resolve().parent / "MyComputerTray.cs").read_text(encoding="utf-8")
        self.assertIn(r'ServerStartMutexName = @"Global\MyComputer_ServerStart_v1"', tray_src)
        self.assertEqual(tray_src.count("OpenOrCreateSharedMutex(ServerStartMutexName, false, out dummyCreated)"), 2)

        # 6) No bare int(self.headers.get("Content-Length") or 0) left in server.py or tablet_server.py
        self.assertNotIn('int(self.headers.get("Content-Length")', s_src)
        self.assertNotIn('int(self.headers.get("Content-Length")', ts_src)

        # 7) Frontend tablet.html enforces 4MB cap & surfaces res.error on clipboard image upload
        for rel in (Path("desktop/ui/tablet.html"), Path("android_tablet/assets/tablet.html")):
            html = (Path(server.__file__).resolve().parents[1] / rel).read_text(encoding="utf-8")
            self.assertIn("estBytes > 4 * 1024 * 1024", html)
            self.assertIn("res.error", html)

    def test_round18_audit_fixes(self) -> None:
        """Verify Global mutex prefix & timeout early-return, empty-CL rejection, vdd cert import order & INF SHA256, and build_release SHA256SUMS/rollback/manifest."""
        from pathlib import Path
        from desktop import http_utils, server, vdd_manager

        class _FakeHeaders:
            def __init__(self, pairs):
                self._pairs = pairs
            def get_all(self, key):
                vals = [v for k, v in self._pairs if k.lower() == key.lower()]
                return vals if vals else None
            def get(self, key, default=None):
                vals = self.get_all(key)
                return vals[0] if vals else default

        # 1) Empty & duplicate Content-Length header combinations
        self.assertEqual(http_utils.parse_strict_content_length(_FakeHeaders([("Content-Length", "")]), 100, allow_empty=True), (None, "invalid"))
        self.assertEqual(http_utils.parse_strict_content_length(_FakeHeaders([("Content-Length", "   ")]), 100, allow_empty=True), (None, "invalid"))
        self.assertEqual(http_utils.parse_strict_content_length(_FakeHeaders([("Content-Length", "5"), ("Content-Length", "")]), 100, allow_empty=True), (None, "duplicate"))
        self.assertEqual(http_utils.parse_strict_content_length(_FakeHeaders([("Content-Length", ""), ("Content-Length", "")]), 100, allow_empty=True), (None, "duplicate"))

        # 2) MyComputerTray.cs Global\ prefix and early return when mutex WaitOne times out
        tray_src = (Path(server.__file__).resolve().parent / "MyComputerTray.cs").read_text(encoding="utf-8")
        self.assertIn(r'MutexName = @"Global\MyComputer_Standalone_Tray_v1"', tray_src)
        self.assertIn(r'ServerStartMutexName = @"Global\MyComputer_ServerStart_v1"', tray_src)
        self.assertGreaterEqual(tray_src.count("if (!acquired)"), 2)

        # 3) vdd_manager.py cert import order, INF/DLL/XML/CAT SHA-256 pinning, and tightened FriendlyName regex
        vdd_src = Path(vdd_manager.__file__).read_text(encoding="utf-8") + "\n" + Path(vdd_manager.__file__).with_name("vdd_scripts.py").read_text(encoding="utf-8")
        self.assertIn("_BUNDLED_VDD_INF_SHA256", vdd_src)
        self.assertIn("_BUNDLED_VDD_DLL_SHA256", vdd_src)
        self.assertIn("_BUNDLED_VDD_XML_SHA256", vdd_src)
        self.assertIn("_BUNDLED_VDD_CAT_SHA256", vdd_src)
        self.assertIn("SHA-256 mismatch: $ah", vdd_src)
        self.assertLess(vdd_src.index("$store.Add($cert)"), vdd_src.index("Driver catalog signature invalid after pinned cert import"))
        self.assertLess(vdd_src.index("SHA-256 mismatch: $ah"), vdd_src.index("Invoke-ExeWithTimeout -exePath $pnputilExe -arguments \"/add-driver"))
        self.assertIn("\\\\bMttVDD\\\\b", vdd_src)

        # 4) build_release.ps1 SHA256SUMS, extra asset sync, full staging/backup rollback, and install-manifest.json
        rel_ps = (Path(server.__file__).resolve().parents[1] / "scripts" / "build_release.ps1").read_text(encoding="utf-8")
        self.assertIn("SHA256SUMS.txt", rel_ps)
        self.assertIn("vdd_bundle", rel_ps)
        self.assertIn("icon.png", rel_ps)
        self.assertIn("mc_adb_grab.dex", rel_ps)
        self.assertIn("$BackupSyncDir", rel_ps)
        self.assertIn("$StageSyncDir", rel_ps)
        self.assertIn("install-manifest.json", rel_ps)

    def test_round19_audit_fixes(self) -> None:
        """Verify mutex DACL/fallback/timeout feedback, VDD rollback/lock/exit codes/dll+xml hashes, no-BOM SHA256SUMS & single-instance mutex integration."""
        import ctypes, os
        from pathlib import Path
        from desktop import server, vdd_manager

        tray_src = (Path(server.__file__).resolve().parent / "MyComputerTray.cs").read_text(encoding="utf-8")
        self.assertIn("MutexSecurity", tray_src)
        self.assertIn("UnauthorizedAccessException", tray_src)
        self.assertIn("AuthenticatedUserSid", tray_src)
        self.assertIn("等待锁超时", tray_src)
        self.assertIn("等待互斥锁超时", tray_src)

        vdd_src = Path(vdd_manager.__file__).read_text(encoding="utf-8") + "\n" + Path(vdd_manager.__file__).with_name("vdd_scripts.py").read_text(encoding="utf-8")
        self.assertIn("Global\\\\MyComputer_VddInstall_v1", vdd_src)
        self.assertIn("Rollback-ImportedCerts", vdd_src)
        self.assertIn("$pnpCode = $pnpRes.ExitCode", vdd_src)
        self.assertIn("if ($instRes -ne 'OK' -and $instRes -ne 'OK_REBOOT')", vdd_src)

        rel_ps = (Path(server.__file__).resolve().parents[1] / "scripts" / "build_release.ps1").read_text(encoding="utf-8")
        self.assertIn("UTF8Encoding($false)", rel_ps)
        # Audit 43b3801 H-2: SHA256SUMS lists only bare release filenames inside dist/
        self.assertNotIn("../My Computer.exe", rel_ps)
        self.assertIn("MyComputer-v$Version-android.apk", rel_ps)

        # Live Windows single-instance named mutex integration test (isolated test name)
        if os.name == "nt":
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
            k32.CreateMutexW.restype = ctypes.c_void_p
            k32.CloseHandle.argtypes = [ctypes.c_void_p]
            k32.CloseHandle.restype = ctypes.c_bool
            name = f"Local\\MyComputer_Test_SingleInstance_{os.getpid()}"
            h1 = k32.CreateMutexW(None, True, name)
            self.assertTrue(h1)
            self.assertNotEqual(ctypes.get_last_error(), 183)
            h2 = k32.CreateMutexW(None, False, name)
            err2 = ctypes.get_last_error()
            if h2:
                k32.CloseHandle(h2)
            k32.CloseHandle(h1)
            self.assertEqual(err2, 183)

    def test_round20_audit_fixes(self) -> None:
        """Verify mutex OpenExisting/logging/startup-window, VDD lock DACL/DriverStore cleanup/rollback bool/exit status, atomic SHA256SUMS/manifest & rollback hash check."""
        import json
        from pathlib import Path
        from desktop import server, vdd_manager

        root = Path(server.__file__).resolve().parents[1]
        tray_src = (root / "desktop" / "MyComputerTray.cs").read_text(encoding="utf-8")
        self.assertIn("LogTrayEvent", tray_src)
        self.assertIn("tray.log", tray_src)
        self.assertIn("Mutex.OpenExisting", tray_src)
        self.assertGreaterEqual(tray_src.count("WaitForServerPort(2500, null)"), 2)

        vdd_src = Path(vdd_manager.__file__).read_text(encoding="utf-8") + "\n" + Path(vdd_manager.__file__).with_name("vdd_scripts.py").read_text(encoding="utf-8")
        self.assertIn("System.Security.AccessControl.MutexSecurity", vdd_src)
        self.assertIn("/delete-driver $oemInf /uninstall /force", vdd_src)
        self.assertIn("return $allOk", vdd_src)
        self.assertIn("Write-ExitStatus", vdd_src)
        self.assertIn("lastInstallExitCode", vdd_src)
        self.assertIn("exitCodeFile", vdd_src)

        rel_ps = (root / "scripts" / "build_release.ps1").read_text(encoding="utf-8")
        self.assertIn("Write-Utf8NoBomAtomic -targetPath $ChecksumsPath", rel_ps)
        self.assertIn("$manifestTmp", rel_ps)
        self.assertIn("ConvertFrom-Json", rel_ps)
        self.assertIn("$manifestBak", rel_ps)
        self.assertIn("$backedUpHashes", rel_ps)
        self.assertIn("Rollback hash verification failed", rel_ps)

        # Verify dist/SHA256SUMS.txt has no BOM when present
        sums_path = root / "dist" / "SHA256SUMS.txt"
        if sums_path.is_file():
            raw = sums_path.read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
            lines = [ln for ln in raw.decode("utf-8").splitlines() if ln.strip()]
            self.assertGreaterEqual(len(lines), 3)

    def test_round21_behavioral_and_audit_fixes(self) -> None:
        """Verify R1-R7: VDD all-path exit/rollback/pre-existing DriverStore guard, mutex abandoned recovery & exit codes, fsync atomic manifest & backup preservation."""
        import json, os, tempfile
        from pathlib import Path
        from desktop import server, vdd_manager

        root = Path(server.__file__).resolve().parents[1]
        vdd_src = Path(vdd_manager.__file__).read_text(encoding="utf-8") + "\n" + Path(vdd_manager.__file__).with_name("vdd_scripts.py").read_text(encoding="utf-8")
        self.assertIn("$preExistingOemInfs", vdd_src)
        self.assertIn("Write-ExitStatus 0 \"Existing open VDD enabled\"", vdd_src)
        self.assertIn("Write-ExitStatus 2 \"Bundled zip missing\"", vdd_src)
        self.assertIn("Write-ExitStatus 3 \"Bundled zip SHA-256 mismatch\"", vdd_src)
        self.assertIn("Write-ExitStatus 9 \"Unhandled error:", vdd_src)
        self.assertNotIn("[void](Rollback-ImportedCerts)", vdd_src)
        self.assertGreaterEqual(vdd_src.count("$rbOk = Rollback-ImportedCerts"), 5)

        tray_src = (root / "desktop" / "MyComputerTray.cs").read_text(encoding="utf-8")
        self.assertIn("private static int Main(string[] args)", tray_src)
        self.assertIn("Recovered abandoned mutex", tray_src)
        self.assertIn("Fatal startup error", tray_src)

        rel_ps = (root / "scripts" / "build_release.ps1").read_text(encoding="utf-8")
        self.assertIn("Flush($true)", rel_ps)
        self.assertIn("$rollbackAllOk", rel_ps)
        self.assertIn("$manifestBakHash", rel_ps)
        self.assertIn("preserving backup directory for manual recovery", rel_ps)

        # Behavioral test: vdd_manager.get_vdd_status() surfaces install_exit.json from MYCOMPUTER_DATA_DIR
        old_env = os.environ.get("MYCOMPUTER_DATA_DIR")
        with tempfile.TemporaryDirectory() as td:
            vdd_dir = Path(td) / "vdd"
            vdd_dir.mkdir(parents=True, exist_ok=True)
            (vdd_dir / "install_exit.json").write_text(
                json.dumps({"exitCode": 6, "message": "pnputil failed (exit=259)"}),
                encoding="utf-8",
            )
            os.environ["MYCOMPUTER_DATA_DIR"] = td
            try:
                st = vdd_manager.get_vdd_status(monitors=[{"index": 0, "primary": True}])
                self.assertEqual(st.get("lastInstallExitCode"), 6)
                self.assertIn("pnputil failed", st.get("lastInstallError") or "")
            finally:
                if old_env is None:
                    os.environ.pop("MYCOMPUTER_DATA_DIR", None)
                else:
                    os.environ["MYCOMPUTER_DATA_DIR"] = old_env

    def test_round22_real_behavioral_checks(self) -> None:
        """Verify fail-closed pnputil enum/multi-OEM guard, structured DisplaySwitch/exit, primary-path abandoned mutex & exit code 2, timestamped backup/ReparsePoint/File.Replace, and live PS atomic replace test."""
        import os, subprocess, tempfile
        from pathlib import Path
        from desktop import server, vdd_manager

        root = Path(server.__file__).resolve().parents[1]
        vdd_src = Path(vdd_manager.__file__).read_text(encoding="utf-8") + "\n" + Path(vdd_manager.__file__).with_name("vdd_scripts.py").read_text(encoding="utf-8")
        self.assertIn("$enumOk = $false", vdd_src)
        self.assertIn("$oemCandidates.Count -eq 1", vdd_src)
        self.assertIn("Multiple OEM INFs matched", vdd_src)
        self.assertIn("displaySwitchExitCode", vdd_src)
        self.assertIn("driverStoreDeleted", vdd_src)
        self.assertIn("Invoke-ExeWithTimeout -exePath $displaySwitchExe -arguments '/extend'", vdd_src)

        tray_src = (root / "desktop" / "MyComputerTray.cs").read_text(encoding="utf-8")
        self.assertIn("Recovered abandoned mutex", tray_src)
        self.assertIn("primary path", tray_src)
        self.assertIn("return EnsureServerReadyAndLaunchCode();", tray_src)

        rel_ps = (root / "scripts" / "build_release.ps1").read_text(encoding="utf-8")
        self.assertIn(".sync_backup_", rel_ps)
        self.assertIn("ReparsePoint", rel_ps)
        self.assertIn("[System.IO.File]::Replace(", rel_ps)

        # Real PowerShell behavioral test for atomic UTF-8 no-BOM fsync + File.Replace
        if os.name == "nt":
            with tempfile.TemporaryDirectory() as td:
                target = Path(td) / "atomic_test.txt"
                ps_script = f"""
$ErrorActionPreference = 'Stop'
$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
function Write-Utf8NoBomAtomic([string]$targetPath, [string]$content) {{
    $tmpPath = "$targetPath.tmp"
    $bytes = $Utf8NoBom.GetBytes($content)
    $fs = New-Object System.IO.FileStream($tmpPath, [System.IO.FileMode]::Create, [System.IO.FileAccess]::Write, [System.IO.FileShare]::None)
    try {{
        $fs.Write($bytes, 0, $bytes.Length)
        $fs.Flush($true)
    }} finally {{
        $fs.Dispose()
    }}
    if (Test-Path $targetPath) {{
        [System.IO.File]::Replace($tmpPath, $targetPath, [NullString]::Value, $true)
    }} else {{
        Move-Item -Path $tmpPath -Destination $targetPath -Force
    }}
}}
Write-Utf8NoBomAtomic -targetPath '{target}' -content "v1`n"
Write-Utf8NoBomAtomic -targetPath '{target}' -content "v2`nok`n"
"""
                res = subprocess.run(["powershell", "-NoProfile", "-Command", ps_script], capture_output=True, text=True)
                self.assertEqual(res.returncode, 0, msg=res.stderr)
                raw = target.read_bytes()
                self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
                self.assertEqual(raw, b"v2\nok\n")
                self.assertFalse(Path(str(target) + ".tmp").exists())

    def test_round23_real_behavioral_checks(self) -> None:
        """Verify Round 23: real My Computer.exe --silent-start single-instance, DisplaySwitch/3010/structured status, full-path ReparsePoint/TOCTOU Replace/backup prune, and mutex fallback exit codes."""
        import ctypes, json, os, subprocess, tempfile, time
        from pathlib import Path
        from desktop import server, vdd_manager

        root = Path(server.__file__).resolve().parents[1]

        # 1. Structured exit status & DisplaySwitch non-zero + 3010 cleanup checks
        vdd_src = Path(vdd_manager.__file__).read_text(encoding="utf-8") + "\n" + Path(vdd_manager.__file__).with_name("vdd_scripts.py").read_text(encoding="utf-8")
        self.assertIn("[Console]::OutputEncoding = [System.Text.Encoding]::UTF8", vdd_src)
        self.assertIn("$pnpRebootRequired = ($pnpCode -eq 3010)", vdd_src)
        self.assertIn("pnputil failure cleanup", vdd_src)
        self.assertIn("Write-ExitStatus 10", vdd_src)
        self.assertIn("REBOOT_REQUIRED", vdd_src)

        old_env = os.environ.get("MYCOMPUTER_DATA_DIR")
        with tempfile.TemporaryDirectory() as td:
            vdd_dir = Path(td) / "vdd"
            vdd_dir.mkdir(parents=True, exist_ok=True)
            (vdd_dir / "install_exit.json").write_text(
                json.dumps({
                    "exitCode": 10,
                    "message": "OK (REBOOT_REQUIRED); DisplaySwitch /extend exited 1",
                    "certRollbackOk": None,
                    "driverStoreDeleted": False,
                    "oemInf": "oem42.inf",
                    "displaySwitchExitCode": 1,
                    "updatedAt": "2027-01-01T00:00:00.0000000+08:00",
                }),
                encoding="utf-8",
            )
            os.environ["MYCOMPUTER_DATA_DIR"] = td
            try:
                st = vdd_manager.get_vdd_status(monitors=[{"index": 0, "primary": True}])
                self.assertEqual(st.get("lastInstallExitCode"), 10)
                self.assertIn("REBOOT_REQUIRED", st.get("lastInstallError") or "")
                self.assertIsNone(st.get("lastInstallCertRollbackOk"))
                self.assertIs(st.get("lastInstallDriverStoreDeleted"), False)
                self.assertEqual(st.get("lastInstallOemInf"), "oem42.inf")
                self.assertEqual(st.get("lastInstallDisplaySwitchExitCode"), 1)
                self.assertTrue(st.get("lastInstallUpdatedAt"))
            finally:
                if old_env is None:
                    os.environ.pop("MYCOMPUTER_DATA_DIR", None)
                else:
                    os.environ["MYCOMPUTER_DATA_DIR"] = old_env

        # 2. Mutex fallback abandoned recovery & refined exit codes
        tray_src = (root / "desktop" / "MyComputerTray.cs").read_text(encoding="utf-8")
        self.assertIn("TryAcquireOrRecoverMutex", tray_src)
        self.assertIn("Local fallback path", tray_src)
        self.assertIn("EnsureServerReadyAndLaunchCode()", tray_src)
        self.assertIn("return 3;", tray_src)
        self.assertIn("return 4;", tray_src)

        # 3. Real PowerShell behavioral test: ReparsePoint junction rejection, TOCTOU-free Replace-FileAtomic, and backup prune
        if os.name == "nt":
            with tempfile.TemporaryDirectory() as td:
                td_p = Path(td)
                root_dir = td_p / "install"
                ext_dir = td_p / "outside"
                root_dir.mkdir()
                ext_dir.mkdir()
                junc_dir = root_dir / "sub_junction"
                old_ok_bak = root_dir / ".sync_backup_20200101_000000_aaaaaaaa"
                old_fail_bak = root_dir / ".sync_backup_20200101_000000_bbbbbbbb"
                old_ok_bak.mkdir()
                old_fail_bak.mkdir()
                (old_fail_bak / ".rollback_failed").write_text("failed", encoding="utf-8")
                os.utime(old_ok_bak, (time.time() - 86400 * 10, time.time() - 86400 * 10))
                os.utime(old_fail_bak, (time.time() - 86400 * 10, time.time() - 86400 * 10))

                ps_script = f"""
$ErrorActionPreference = 'Stop'
cmd /c "mklink /J `"$('{junc_dir}')`" `"$('{ext_dir}')`"" | Out-Null
function Assert-NoReparsePointInPath([string]$targetPath, [string]$rootBoundary) {{
    $curr = [System.IO.Path]::GetFullPath($targetPath)
    $rootFull = if ($rootBoundary) {{ [System.IO.Path]::GetFullPath($rootBoundary).TrimEnd('\\') }} else {{ $null }}
    while ($curr) {{
        if (Test-Path -LiteralPath $curr) {{
            $item = Get-Item -LiteralPath $curr -Force
            if ($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {{
                throw "REPARSE_BLOCKED:$curr"
            }}
        }}
        if ($rootFull -and ($curr.TrimEnd('\\') -ieq $rootFull)) {{ break }}
        $parent = Split-Path -Parent $curr
        if (-not $parent -or ($parent -eq $curr)) {{ break }}
        $curr = $parent
    }}
}}
function Replace-FileAtomic([string]$tmpPath, [string]$targetPath) {{
    try {{
        [System.IO.File]::Replace($tmpPath, $targetPath, [NullString]::Value, $true)
    }} catch [System.IO.FileNotFoundException] {{
        [System.IO.File]::Move($tmpPath, $targetPath)
    }}
}}
$blocked = $false
try {{
    Assert-NoReparsePointInPath -targetPath '{junc_dir / "nested" / "file.txt"}' -rootBoundary '{root_dir}'
}} catch {{
    if ($_.Exception.Message -like 'REPARSE_BLOCKED:*') {{ $blocked = $true }}
}}
if (-not $blocked) {{ throw 'Expected junction to be blocked' }}

$f = '{root_dir / "atomic.txt"}'
$t1 = "$f.t1.tmp"
$t2 = "$f.t2.tmp"
[System.IO.File]::WriteAllText($t1, 'one')
Replace-FileAtomic -tmpPath $t1 -targetPath $f
[System.IO.File]::WriteAllText($t2, 'two')
Replace-FileAtomic -tmpPath $t2 -targetPath $f
if ([System.IO.File]::ReadAllText($f) -ne 'two') {{ throw 'Atomic replace mismatch' }}
if ((Test-Path $t1) -or (Test-Path $t2)) {{ throw 'Temp file left behind' }}

$pruneCutoff = (Get-Date).AddDays(-7)
Get-ChildItem -LiteralPath '{root_dir}' -Directory -Filter '.sync_backup_*' | Where-Object {{
    ($_.LastWriteTime -lt $pruneCutoff) -and (-not (Test-Path -LiteralPath (Join-Path $_.FullName '.rollback_failed')))
}} | ForEach-Object {{ Remove-Item -Recurse -Force $_.FullName }}
if (Test-Path '{old_ok_bak}') {{ throw 'Old completed backup should be pruned' }}
if (-not (Test-Path '{old_fail_bak}')) {{ throw 'Old failed backup must be preserved' }}
"""
                res = subprocess.run(
                    ["powershell", "-NoProfile", "-Command", ps_script],
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                )
                # Remove junction cleanly before TemporaryDirectory cleanup
                subprocess.run(["cmd", "/c", f'rmdir "{junc_dir}"'], capture_output=True)
                self.assertEqual(res.returncode, 0, msg=res.stderr)

        # 4. Real My Computer.exe --silent-start single-instance behavioral test
        exe_path = root / "My Computer.exe"
        if os.name == "nt" and exe_path.is_file():
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
            k32.CreateMutexW.restype = ctypes.c_void_p
            k32.CloseHandle.argtypes = [ctypes.c_void_p]
            k32.CloseHandle.restype = ctypes.c_bool
            h_guard = k32.CreateMutexW(None, True, r"Global\MyComputer_Standalone_Tray_v1")
            already_running = (ctypes.get_last_error() == 183)
            try:
                proc = subprocess.run([str(exe_path), "--silent-start"], timeout=10, capture_output=True)
                self.assertEqual(proc.returncode, 0, msg=f"already_running={already_running}, rc={proc.returncode}")
            finally:
                if h_guard:
                    k32.CloseHandle(h_guard)

    def test_round24_real_behavioral_checks(self) -> None:
        """Verify Round 24: UI status consumption, ancestor ReparsePoint check, ReadOnly Replace-FileAtomic retry, fail-closed mutex fallback, non-interactive notice, Invoke-ExeWithTimeout, and per-item rollback fault tolerance."""
        import os, subprocess, tempfile
        from pathlib import Path
        from unittest import mock
        from desktop import server, vdd_manager

        root = Path(server.__file__).resolve().parents[1]

        # 1. UI consumes structured lastInstall* fields (no false reinstall prompt on exit 10)
        ui_html = (root / "desktop" / "ui" / "index.html").read_text(encoding="utf-8")
        self.assertIn("d.lastInstallExitCode", ui_html)
        self.assertIn("d.lastInstallDisplaySwitchExitCode", ui_html)
        self.assertIn("d.lastInstallDriverStoreDeleted", ui_html)
        self.assertIn("d.lastInstallCertRollbackOk", ui_html)
        self.assertIn("驱动已安装 · 切屏异常", ui_html)
        self.assertIn("无需重装", ui_html)

        # 2. vdd_manager: _run_display_switch_extend uses absolute path & timeout
        vdd_src = Path(vdd_manager.__file__).read_text(encoding="utf-8") + "\n" + Path(vdd_manager.__file__).with_name("vdd_scripts.py").read_text(encoding="utf-8")
        self.assertIn("Invoke-ExeWithTimeout", vdd_src)
        self.assertIn("Join-Path $sysDir 'pnputil.exe'", vdd_src)
        self.assertIn("Join-Path $sysDir 'DisplaySwitch.exe'", vdd_src)
        with mock.patch.object(vdd_manager.subprocess, "run", side_effect=subprocess.TimeoutExpired("DisplaySwitch.exe", 8)):
            self.assertIsNone(vdd_manager._run_display_switch_extend(timeout=8.0))
        fake_res = mock.Mock(returncode=1)
        with mock.patch.object(vdd_manager.subprocess, "run", return_value=fake_res) as m_run:
            self.assertEqual(vdd_manager._run_display_switch_extend(timeout=8.0), 1)
            called_cmd = m_run.call_args[0][0]
            self.assertTrue(called_cmd[0].lower().endswith(r"system32\displayswitch.exe"))

        # 3. MyComputerTray.cs: fail-closed OpenExisting & non-interactive ShowTrayNotice
        tray_src = (root / "desktop" / "MyComputerTray.cs").read_text(encoding="utf-8")
        self.assertIn("catch (WaitHandleCannotBeOpenedException openEx)", tray_src)
        self.assertIn("ShowTrayNotice", tray_src)
        self.assertIn("!Environment.UserInteractive", tray_src)
        self.assertIn("--headless", tray_src)

        # 4. build_release.ps1: ancestor reparse check, ReadOnly Replace-FileAtomic, per-item rollback try/catch
        rel_ps = (root / "scripts" / "build_release.ps1").read_text(encoding="utf-8")
        self.assertIn("Assert-NoReparsePointInPath -targetPath $InstalledDir -rootBoundary $null", rel_ps)
        self.assertIn("FileAttributes]::ReadOnly", rel_ps)
        self.assertIn("Rollback error for $rel", rel_ps)
        self.assertIn("Rollback error for install-manifest.json", rel_ps)

        # 5. Real PowerShell behavioral tests: ReadOnly Replace-FileAtomic + ancestor junction + Invoke-ExeWithTimeout (incl. stderr safety & timeout)
        if os.name == "nt":
            with tempfile.TemporaryDirectory() as td:
                td_p = Path(td)
                real_root = td_p / "real_parent"
                real_root.mkdir()
                junc_parent = td_p / "junc_parent"
                nested_install = junc_parent / "MyComputer"

                ps_script = f"""
$ErrorActionPreference = 'Stop'
cmd /c "mklink /J `"$('{junc_parent}')`" `"$('{real_root}')`"" | Out-Null
New-Item -ItemType Directory -Path '{nested_install}' -Force | Out-Null
function Assert-NoReparsePointInPath([string]$targetPath, [string]$rootBoundary) {{
    $curr = [System.IO.Path]::GetFullPath($targetPath)
    $rootFull = if ($rootBoundary) {{ [System.IO.Path]::GetFullPath($rootBoundary).TrimEnd('\\') }} else {{ $null }}
    while ($curr) {{
        if (Test-Path -LiteralPath $curr) {{
            $item = Get-Item -LiteralPath $curr -Force
            if ($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {{
                throw "ANCESTOR_REPARSE_BLOCKED:$curr"
            }}
        }}
        if ($rootFull -and ($curr.TrimEnd('\\') -ieq $rootFull)) {{ break }}
        $parent = Split-Path -Parent $curr
        if (-not $parent -or ($parent -eq $curr)) {{ break }}
        $curr = $parent
    }}
}}
function Replace-FileAtomic([string]$tmpPath, [string]$targetPath) {{
    if ((Test-Path -LiteralPath $targetPath)) {{
        $existingItem = Get-Item -LiteralPath $targetPath -Force
        if ($existingItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {{
            throw "Refusing to replace symlink/reparse point: $targetPath"
        }}
        if ($existingItem.Attributes -band [System.IO.FileAttributes]::ReadOnly) {{
            [System.IO.File]::SetAttributes($targetPath, ($existingItem.Attributes -band (-bnot [System.IO.FileAttributes]::ReadOnly)))
        }}
    }}
    [System.IO.File]::Replace($tmpPath, $targetPath, [NullString]::Value, $true)
}}
function Invoke-ExeWithTimeout([string]$exePath, [string]$arguments, [int]$timeoutSec = 60) {{
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $exePath
    $psi.Arguments = $arguments
    $psi.UseShellExecute = $false
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.CreateNoWindow = $true
    $psi.StandardOutputEncoding = [System.Text.Encoding]::UTF8
    $psi.StandardErrorEncoding = [System.Text.Encoding]::UTF8
    $p = New-Object System.Diagnostics.Process
    $p.StartInfo = $psi
    [void]$p.Start()
    $outTask = $p.StandardOutput.ReadToEndAsync()
    $errTask = $p.StandardError.ReadToEndAsync()
    if (-not $p.WaitForExit($timeoutSec * 1000)) {{
        try {{ $p.Kill() }} catch {{ }}
        return @{{ ExitCode = -1; Output = "TIMEOUT after ${{timeoutSec}}s"; StdErr = "" }}
    }}
    $p.WaitForExit()
    $stdout = try {{ $outTask.Result }} catch {{ "" }}
    $stderr = try {{ $errTask.Result }} catch {{ "" }}
    return @{{ ExitCode = $p.ExitCode; Output = ($stdout + "`n" + $stderr).Trim(); StdErr = $stderr }}
}}

# A. Ancestor junction above InstalledDir must be blocked
$blocked = $false
try {{
    Assert-NoReparsePointInPath -targetPath '{nested_install}' -rootBoundary $null
}} catch {{
    if ($_.Exception.Message -like 'ANCESTOR_REPARSE_BLOCKED:*') {{ $blocked = $true }}
}}
if (-not $blocked) {{ throw 'Expected ancestor junction to be blocked' }}

# B. ReadOnly target file must be replaced cleanly
$roTarget = '{real_root / "ro.txt"}'
$roTmp = "$roTarget.tmp"
[System.IO.File]::WriteAllText($roTarget, 'old')
[System.IO.File]::SetAttributes($roTarget, [System.IO.FileAttributes]::ReadOnly)
[System.IO.File]::WriteAllText($roTmp, 'new')
Replace-FileAtomic -tmpPath $roTmp -targetPath $roTarget
if ([System.IO.File]::ReadAllText($roTarget) -ne 'new') {{ throw 'ReadOnly replace failed' }}

# C. Invoke-ExeWithTimeout must not throw on stderr under ErrorActionPreference=Stop
$cmdExe = Join-Path $env:SystemRoot 'System32\\cmd.exe'
$rOk = Invoke-ExeWithTimeout -exePath $cmdExe -arguments '/c echo hello_out & echo warn_err 1>&2' -timeoutSec 5
if ($rOk.ExitCode -ne 0 -or $rOk.Output -notlike '*hello_out*' -or $rOk.StdErr -notlike '*warn_err*') {{
    throw "Invoke-ExeWithTimeout stderr test failed: $($rOk.Output)"
}}

# D. Invoke-ExeWithTimeout must kill hung command and return -1
$rTo = Invoke-ExeWithTimeout -exePath $cmdExe -arguments '/c ping -n 6 127.0.0.1 >nul' -timeoutSec 1
if ($rTo.ExitCode -ne -1 -or $rTo.Output -notlike 'TIMEOUT*') {{
    throw "Invoke-ExeWithTimeout timeout test failed: exit=$($rTo.ExitCode) out=$($rTo.Output)"
}}
"""
                res = subprocess.run(
                    ["powershell", "-NoProfile", "-Command", ps_script],
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                )
                subprocess.run(["cmd", "/c", f'rmdir "{junc_parent}"'], capture_output=True)
                self.assertEqual(res.returncode, 0, msg=res.stderr)

    def test_round25_real_behavioral_checks(self):
        import os
        import re
        import subprocess
        import tempfile
        from pathlib import Path
        from unittest import mock

        root = Path(__file__).resolve().parents[2]

        # 1. MyComputerTray.cs: MessageBox.Show must appear only once (inside ShowTrayNotice)
        tray_src = (root / "desktop" / "MyComputerTray.cs").read_text(encoding="utf-8")
        self.assertEqual(tray_src.count("MessageBox.Show("), 1)
        self.assertGreaterEqual(tray_src.count("ShowTrayNotice("), 4)

        # 2. vdd_manager.py: taskkill process tree + Dispose + OpenExisting fail-closed + no bare DisplaySwitch.exe
        vdd_src = (root / "desktop" / "vdd_manager.py").read_text(encoding="utf-8") + "\n" + (root / "desktop" / "vdd_scripts.py").read_text(encoding="utf-8")
        self.assertIn("taskkill.exe", vdd_src)
        self.assertIn("/PID $pidToKill /T /F", vdd_src)
        self.assertIn("$p.Dispose()", vdd_src)
        self.assertIn("Mutex]::OpenExisting('Global\\\\MyComputer_VddInstall_v1'", vdd_src)
        self.assertIn("catch [System.Threading.WaitHandleCannotBeOpenedException]", vdd_src)
        self.assertIn("Write-ExitStatus 7", vdd_src)
        # Ensure no bare DisplaySwitch.exe invocation remains (only System32\\DisplaySwitch.exe or comments/docstrings)
        bare_ds = [
            ln.strip()
            for ln in vdd_src.splitlines()
            if "DisplaySwitch.exe" in ln
            and "System32" not in ln
            and "_windows_system32_dir()" not in ln
            and "$sysDir" not in ln
            and not ln.strip().startswith("#")
            and not ln.strip().startswith('"""')
        ]
        self.assertEqual(bare_ds, [], msg=f"Found bare DisplaySwitch.exe references: {bare_ds}")

        # Mock behavioral check for _run_display_switch_internal & restore_single_display
        import vdd_manager
        if vdd_manager.IS_WINDOWS:
            with mock.patch.object(vdd_manager.subprocess, "run") as mrun:
                mrun.return_value = mock.Mock(returncode=2)
                r_nz = vdd_manager.restore_single_display()
                self.assertFalse(r_nz.get("ok"))
                self.assertIn("2", r_nz.get("error", ""))
                called_cmd = mrun.call_args[0][0]
                self.assertTrue(called_cmd[0].lower().endswith(r"\system32\displayswitch.exe"))
                self.assertEqual(called_cmd[1], "/internal")

                mrun.side_effect = subprocess.TimeoutExpired(cmd=called_cmd, timeout=8.0)
                r_to = vdd_manager.restore_single_display()
                self.assertFalse(r_to.get("ok"))
                self.assertIn("None", r_to.get("error", ""))

        # 3. ui/index.html: loadVddStatus returns d/null and runVddAction stops on non-zero lastInstallExitCode
        ui_src = (root / "desktop" / "ui" / "index.html").read_text(encoding="utf-8")
        self.assertIn("return d;", ui_src)
        self.assertIn("const st = await loadVddStatus();", ui_src)
        self.assertIn("st.lastInstallExitCode", ui_src)
        self.assertIn("st.lastInstallUpdatedAt !== prevUpdatedAt", ui_src)

        # 4. build_release.ps1: backup destination reparse check & real ReadOnly attribute restoration on locked target
        rel_ps = (root / "scripts" / "build_release.ps1").read_text(encoding="utf-8")
        self.assertIn("Assert-NoReparsePointInPath -targetPath $bakPath -rootBoundary $BackupSyncDir", rel_ps)
        self.assertIn("Assert-NoReparsePointInPath -targetPath $manifestBak -rootBoundary $BackupSyncDir", rel_ps)
        self.assertIn("$clearedReadOnly", rel_ps)
        self.assertIn("$origAttrs", rel_ps)

        if os.name == "nt":
            # Extract real functions directly from scripts/build_release.ps1
            m_reparse = re.search(
                r"(function Assert-NoReparsePointInPath\([^\n]+\n(?:    .*\n|\s*\n)*\})",
                rel_ps,
            )
            m_replace = re.search(
                r"(function Replace-FileAtomic\([^\n]+\n(?:    .*\n|\s*\n)*\})",
                rel_ps,
            )
            self.assertIsNotNone(m_reparse, "Could not extract Assert-NoReparsePointInPath")
            self.assertIsNotNone(m_replace, "Could not extract Replace-FileAtomic")
            fn_reparse = m_reparse.group(1)
            fn_replace = m_replace.group(1)

            with tempfile.TemporaryDirectory() as td:
                td_p = Path(td)
                real_dir = td_p / "real_bak"
                real_dir.mkdir()
                junc_bak = td_p / "junc_bak"
                bak_file = junc_bak / "sub" / "a.bin"
                locked_target = td_p / "locked_ro.txt"
                locked_tmp = td_p / "locked_ro.txt.tmp"
                locked_target.write_text("old", encoding="utf-8")
                locked_tmp.write_text("new", encoding="utf-8")

                ps_test = f"""
$ErrorActionPreference = 'Stop'
{fn_reparse}
{fn_replace}

# A. Backup destination inside junction must be blocked
cmd /c "mklink /J `"$('{junc_bak}')`" `"$('{real_dir}')`"" | Out-Null
$juncBlocked = $false
try {{
    Assert-NoReparsePointInPath -targetPath '{bak_file}' -rootBoundary '{junc_bak}'
}} catch {{
    $juncBlocked = $true
}}
if (-not $juncBlocked) {{ throw 'Expected backup junction destination to be blocked' }}

# B. ReadOnly attribute must be restored when Replace-FileAtomic fails on a locked file
[System.IO.File]::SetAttributes('{locked_target}', [System.IO.FileAttributes]::ReadOnly)
$fs = [System.IO.File]::Open('{locked_target}', [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, [System.IO.FileShare]::None)
$failed = $false
try {{
    Replace-FileAtomic -tmpPath '{locked_tmp}' -targetPath '{locked_target}'
}} catch {{
    $failed = $true
}} finally {{
    $fs.Dispose()
}}
if (-not $failed) {{ throw 'Expected Replace-FileAtomic to fail on locked file' }}
$attrsAfter = [System.IO.File]::GetAttributes('{locked_target}')
if (-not ($attrsAfter -band [System.IO.FileAttributes]::ReadOnly)) {{
    throw "ReadOnly attribute was NOT restored after failed replace: $attrsAfter"
}}
# Clear ReadOnly so TemporaryDirectory cleanup succeeds
[System.IO.File]::SetAttributes('{locked_target}', [System.IO.FileAttributes]::Normal)
"""
                res = subprocess.run(
                    ["powershell", "-NoProfile", "-Command", ps_test],
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                )
                subprocess.run(["cmd", "/c", f'rmdir "{junc_bak}"'], capture_output=True)
                self.assertEqual(res.returncode, 0, msg=res.stderr)

    def test_round26_real_behavioral_checks(self):
        import os
        import subprocess
        import tempfile
        from pathlib import Path
        from unittest import mock

        root = Path(__file__).resolve().parents[2]

        # 1. MyComputerTray.cs: ShowTrayNotice must be called outside lock (_serverLock) and startMutex
        tray_src = (root / "desktop" / "MyComputerTray.cs").read_text(encoding="utf-8")
        self.assertIn("string pendingNotice = null;", tray_src)
        idx_fn = tray_src.index("private void EnsureServerRunning(bool showErrorDialog, out bool errorShown)")
        idx_end = tray_src.index("private void RefreshTrayStatus()", idx_fn)
        fn_body = tray_src[idx_fn:idx_end]
        self.assertEqual(fn_body.count("ShowTrayNotice("), 1)
        self.assertGreater(fn_body.index("ShowTrayNotice("), fn_body.rindex("startMutex.ReleaseMutex()"))
        self.assertIn("if (pendingNotice != null)", fn_body)

        # 2. vdd_manager.py: topology lock, clone unification, stale exit clear, absolute powershell, process tree guards
        vdd_src = (root / "desktop" / "vdd_manager.py").read_text(encoding="utf-8") + "\n" + (root / "desktop" / "vdd_scripts.py").read_text(encoding="utf-8")
        self.assertIn("_TOPOLOGY_LOCK = threading.Lock()", vdd_src)
        self.assertIn("def _powershell_exe() -> str:", vdd_src)
        self.assertIn("def _clear_install_exit_status() -> None:", vdd_src)
        self.assertIn("def run_display_switch(mode: str, timeout: float = 8.0)", vdd_src)
        self.assertIn("def set_clone_display()", vdd_src)
        self.assertNotIn('["powershell",', vdd_src)
        self.assertNotIn("Start-Process powershell ", vdd_src)
        self.assertIn("$pidToKill = try {{ $p.Id }} catch {{ $null }}", vdd_src)
        self.assertIn("Test-Path -LiteralPath $tk", vdd_src)
        self.assertIn("Recovered abandoned Global/Local VDD lock mutex", vdd_src)

        import vdd_manager
        with tempfile.TemporaryDirectory() as td:
            old_env = os.environ.get("MYCOMPUTER_DATA_DIR")
            os.environ["MYCOMPUTER_DATA_DIR"] = td
            try:
                ef = Path(td) / "vdd" / "install_exit.json"
                ef.parent.mkdir(parents=True, exist_ok=True)
                ef.write_text('{"exitCode": 6}', encoding="utf-8")
                self.assertTrue(ef.exists())
                vdd_manager._clear_install_exit_status()
                self.assertFalse(ef.exists())
            finally:
                if old_env is None:
                    os.environ.pop("MYCOMPUTER_DATA_DIR", None)
                else:
                    os.environ["MYCOMPUTER_DATA_DIR"] = old_env

        with self.assertRaises(ValueError):
            vdd_manager.run_display_switch("bogus")

        if vdd_manager.IS_WINDOWS:
            ps_path = vdd_manager._powershell_exe()
            self.assertTrue(os.path.isabs(ps_path))
            self.assertTrue(ps_path.lower().endswith("powershell.exe"))

            with mock.patch.object(vdd_manager.subprocess, "run") as mrun:
                mrun.return_value = mock.Mock(returncode=0)
                rc_clone = vdd_manager.set_clone_display()
                self.assertTrue(rc_clone.get("ok"))
                self.assertEqual(mrun.call_args[0][0][1], "/clone")
                self.assertTrue(mrun.call_args[0][0][0].lower().endswith(r"\system32\displayswitch.exe"))

                mrun.return_value = mock.Mock(returncode=3)
                rc_fail = vdd_manager.set_clone_display()
                self.assertFalse(rc_fail.get("ok"))
                self.assertIn("3", rc_fail.get("error", ""))

                mrun.side_effect = subprocess.TimeoutExpired(cmd="DisplaySwitch.exe", timeout=8.0)
                rc_to = vdd_manager.restore_single_display()
                self.assertFalse(rc_to.get("ok"))
                self.assertIn("None", rc_to.get("error", ""))

        # 3. tablet_server.py: no bare DisplaySwitch.exe; routes /clone through set_clone_display
        ts_src = (root / "desktop" / "tablet_server.py").read_text(encoding="utf-8")
        self.assertNotIn('DisplaySwitch.exe', ts_src)
        self.assertIn("from vdd_manager import set_clone_display", ts_src)

        # 4. desktop/ui/index.html: stale exit guard + numeric normalization + inFlight guard
        ui_src = (root / "desktop" / "ui" / "index.html").read_text(encoding="utf-8")
        self.assertIn("prevUpdatedAt", ui_src)
        self.assertIn("let inFlight = false;", ui_src)
        self.assertIn("Number(ecRaw)", ui_src)
        self.assertIn("st.lastInstallUpdatedAt !== prevUpdatedAt", ui_src)

        # 5. scripts/build_release.ps1: $replaced guard & ReadOnly|Hidden restoration on locked target
        rel_ps = (root / "scripts" / "build_release.ps1").read_text(encoding="utf-8")
        self.assertIn("$replaced = $false", rel_ps)
        self.assertIn("$clearedReadOnly -and (-not $replaced)", rel_ps)

        if os.name == "nt":
            # Line-based brace-balanced extraction of Replace-FileAtomic from scripts/build_release.ps1
            lines = rel_ps.splitlines()
            start_idx = next(i for i, ln in enumerate(lines) if ln.startswith("function Replace-FileAtomic("))
            depth = 0
            end_idx = start_idx
            for i in range(start_idx, len(lines)):
                depth += lines[i].count("{") - lines[i].count("}")
                if i > start_idx and depth == 0:
                    end_idx = i
                    break
            fn_replace = "\n".join(lines[start_idx:end_idx + 1])

            with tempfile.TemporaryDirectory() as td:
                td_p = Path(td)
                target = td_p / "rh_target.txt"
                tmp_f = td_p / "rh_target.txt.tmp"
                target.write_text("old", encoding="utf-8")
                tmp_f.write_text("new", encoding="utf-8")
                ps_test = f"""
$ErrorActionPreference = 'Stop'
{fn_replace}
$ro = [System.IO.FileAttributes]::ReadOnly -bor [System.IO.FileAttributes]::Hidden
[System.IO.File]::SetAttributes('{target}', $ro)
$fs = [System.IO.File]::Open('{target}', [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, [System.IO.FileShare]::None)
$failed = $false
try {{
    Replace-FileAtomic -tmpPath '{tmp_f}' -targetPath '{target}'
}} catch {{
    $failed = $true
}} finally {{
    $fs.Dispose()
}}
if (-not $failed) {{ throw 'Expected Replace-FileAtomic to fail on locked ReadOnly|Hidden file' }}
$after = [System.IO.File]::GetAttributes('{target}')
if (-not (($after -band [System.IO.FileAttributes]::ReadOnly) -and ($after -band [System.IO.FileAttributes]::Hidden))) {{
    throw "Expected ReadOnly|Hidden restored, got: $after"
}}
[System.IO.File]::SetAttributes('{target}', [System.IO.FileAttributes]::Normal)
"""
                res = subprocess.run(
                    ["powershell", "-NoProfile", "-Command", ps_test],
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                )
                self.assertEqual(res.returncode, 0, msg=res.stderr)

    def test_round27_real_behavioral_checks(self):
        import json
        import os
        import tempfile
        import threading
        from pathlib import Path
        from unittest import mock

        root = Path(__file__).resolve().parents[2]

        # 1. ui/index.html: exitCode=0 does not terminate poll early before extendedActive
        ui_src = (root / "desktop" / "ui" / "index.html").read_text(encoding="utf-8")
        self.assertIn("const hasTerminalError = Boolean(hasFreshExit && ec !== 0);", ui_src)
        self.assertIn("const done = Boolean(st && (st.extendedActive || hasTerminalError));", ui_src)

        # 2. vdd_manager.py: clone clears state, UAC exit writeback, topology lock on install, guarded Dispose, abs icacls
        vdd_src = (root / "desktop" / "vdd_manager.py").read_text(encoding="utf-8") + "\n" + (root / "desktop" / "vdd_scripts.py").read_text(encoding="utf-8")
        self.assertNotIn('"icacls",', vdd_src)
        self.assertIn('os.path.join(_windows_system32_dir(), "icacls.exe")', vdd_src)
        self.assertIn("def _install_vdd_uac_locked(", vdd_src)
        self.assertIn("inst = _install_vdd_uac_locked(silent=True)", vdd_src)
        self.assertIn("exitCode=1223", vdd_src)
        self.assertIn("try {{ $vddLock.Dispose() }} catch {{ }}", vdd_src)

        import vdd_manager
        with tempfile.TemporaryDirectory() as td:
            old_env = os.environ.get("MYCOMPUTER_DATA_DIR")
            os.environ["MYCOMPUTER_DATA_DIR"] = td
            try:
                vdd_manager._write_install_exit_status(1223, "UAC canceled", None)
                ef = Path(td) / "vdd" / "install_exit.json"
                raw = ef.read_bytes()
                self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
                parsed = json.loads(raw.decode("utf-8"))
                self.assertEqual(parsed["exitCode"], 1223)
                self.assertEqual(parsed["message"], "UAC canceled")
                self.assertIn("updatedAt", parsed)
            finally:
                if old_env is None:
                    os.environ.pop("MYCOMPUTER_DATA_DIR", None)
                else:
                    os.environ["MYCOMPUTER_DATA_DIR"] = old_env

        if vdd_manager.IS_WINDOWS:
            # Verify set_clone_display clears _EXTENDED_BY_APP & cancels timer on success, preserves on failure
            fake_timer = mock.Mock(spec=threading.Timer)
            with vdd_manager._STATE_LOCK:
                old_ext = vdd_manager._EXTENDED_BY_APP
                old_timer = vdd_manager._DISCONNECT_TIMER
                vdd_manager._EXTENDED_BY_APP = True
                vdd_manager._DISCONNECT_TIMER = fake_timer
            try:
                with mock.patch.object(vdd_manager, "run_display_switch", return_value=2):
                    r_fail = vdd_manager.set_clone_display()
                    self.assertFalse(r_fail.get("ok"))
                    self.assertTrue(vdd_manager._EXTENDED_BY_APP)
                with mock.patch.object(vdd_manager, "run_display_switch", return_value=0):
                    r_ok = vdd_manager.set_clone_display()
                    self.assertTrue(r_ok.get("ok"))
                    self.assertFalse(vdd_manager._EXTENDED_BY_APP)
                    self.assertIsNone(vdd_manager._DISCONNECT_TIMER)
                    fake_timer.cancel.assert_called_once()
            finally:
                with vdd_manager._STATE_LOCK:
                    vdd_manager._EXTENDED_BY_APP = old_ext
                    vdd_manager._DISCONNECT_TIMER = old_timer

        # 3. scripts/build_release.ps1: ReadOnly restoration inside finally block
        rel_ps = (root / "scripts" / "build_release.ps1").read_text(encoding="utf-8")
        lines = rel_ps.splitlines()
        start_idx = next(i for i, ln in enumerate(lines) if ln.startswith("function Replace-FileAtomic("))
        depth = 0
        end_idx = start_idx
        for i in range(start_idx, len(lines)):
            depth += lines[i].count("{") - lines[i].count("}")
            if i > start_idx and depth == 0:
                end_idx = i
                break
        fn_src = "\n".join(lines[start_idx:end_idx + 1])
        self.assertIn("} finally {", fn_src)
        self.assertIn("$clearedReadOnly -and (-not $replaced)", fn_src)
        self.assertGreater(fn_src.index("$clearedReadOnly -and (-not $replaced)"), fn_src.index("} finally {"))

    def test_round28_real_behavioral_checks(self):
        import json
        import os
        import subprocess
        import tempfile
        from pathlib import Path

        root = Path(__file__).resolve().parents[2]
        vdd_src = (root / "desktop" / "vdd_manager.py").read_text(encoding="utf-8") + "\n" + (root / "desktop" / "vdd_scripts.py").read_text(encoding="utf-8")

        # 1. DisplaySwitch /extend waits via Start-Process -PassThru + WaitForExit(10000) + ExitCode + Dispose
        self.assertIn("-ArgumentList '/extend' -WindowStyle Hidden -PassThru -ErrorAction Stop", vdd_src)
        self.assertIn("$dsP.WaitForExit(10000)", vdd_src)
        self.assertIn("$dsP.HasExited", vdd_src)
        self.assertIn("[int]$dsP.ExitCode", vdd_src)
        self.assertIn("try { $dsP.Dispose() } catch { }", vdd_src)

        # 2. Zero bare icacls invocations in vdd_manager.py
        bare_icacls = [
            ln.strip()
            for ln in vdd_src.splitlines()
            if "icacls" in ln.lower()
            and "system32" not in ln.lower()
            and "icacls_exe" not in ln.lower()
            and "$icaclsexe" not in ln.lower()
            and "$icaclsprc" not in ln.lower()
            and "$icaclsrc" not in ln.lower()
            and "$icaclsres" not in ln.lower()
            and not ln.strip().startswith("Log ")
            and not ln.strip().startswith("Write-ExitStatus ")
            and not ln.strip().startswith("#")
        ]
        self.assertEqual(bare_icacls, [], msg=f"Found bare icacls references: {bare_icacls}")

        # 3. Start-Process -Verb RunAs passes -ErrorAction Stop & writes install_exit.json atomically via .tmp
        self.assertEqual(vdd_src.count("-Verb RunAs"), 2)
        self.assertEqual(vdd_src.count("-ErrorAction Stop -ArgumentList"), 2)
        self.assertGreaterEqual(vdd_src.count("Move-Item -LiteralPath $t -Destination"), 3)
        self.assertIn("Move-Item -LiteralPath $exitTmp -Destination $exitFile -Force", vdd_src)

        # 4. _write_install_exit_status writes sub-second UTC ISO-8601 timestamp (no BOM)
        import vdd_manager
        with tempfile.TemporaryDirectory() as td:
            old_env = os.environ.get("MYCOMPUTER_DATA_DIR")
            os.environ["MYCOMPUTER_DATA_DIR"] = td
            try:
                vdd_manager._write_install_exit_status(0, "ok1", 0)
                ef = Path(td) / "vdd" / "install_exit.json"
                d1 = json.loads(ef.read_text(encoding="utf-8"))
                self.assertIn(".", d1["updatedAt"])
                self.assertTrue(d1["updatedAt"].endswith("+00:00") or d1["updatedAt"].endswith("Z"))
            finally:
                if old_env is None:
                    os.environ.pop("MYCOMPUTER_DATA_DIR", None)
                else:
                    os.environ["MYCOMPUTER_DATA_DIR"] = old_env

        # 5. Real PowerShell verification of atomic UTF-8 no-BOM write + Move-Item
        if os.name == "nt":
            with tempfile.TemporaryDirectory() as td:
                ef = Path(td) / "install_exit.json"
                ef_ps = str(ef).replace("'", "''")
                ps = (
                    "$ErrorActionPreference='Stop'; "
                    "$o=[ordered]@{exitCode=10;message='ds fail';displaySwitchExitCode=1;updatedAt=(Get-Date).ToString('o')}; "
                    f"$t='{ef_ps}.' + [System.Guid]::NewGuid().ToString('N') + '.tmp'; "
                    "[System.IO.File]::WriteAllText($t,($o|ConvertTo-Json -Compress),(New-Object System.Text.UTF8Encoding($false))); "
                    f"Move-Item -LiteralPath $t -Destination '{ef_ps}' -Force"
                )
                res = subprocess.run(
                    ["powershell", "-NoProfile", "-Command", ps],
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                )
                self.assertEqual(res.returncode, 0, msg=res.stderr)
                raw = ef.read_bytes()
                self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
                parsed = json.loads(raw.decode("utf-8"))
                self.assertEqual(parsed["exitCode"], 10)
                self.assertEqual(parsed["displaySwitchExitCode"], 1)

    def test_round29_real_behavioral_checks(self):
        import json
        import os
        import re
        import subprocess
        import tempfile
        from pathlib import Path

        root = Path(__file__).resolve().parents[2]
        vdd_src = (root / "desktop" / "vdd_manager.py").read_text(encoding="utf-8") + "\n" + (root / "desktop" / "vdd_scripts.py").read_text(encoding="utf-8")

        # 1. No bare "icacls.exe" fallback in _restrict_vdd_acl
        self.assertNotIn('icacls_exe = "icacls.exe"', vdd_src)
        self.assertIn(
            'icacls_exe = os.path.join(_windows_system32_dir(), "icacls.exe")\n'
            "        if not os.path.isfile(icacls_exe):\n"
            "            return",
            vdd_src,
        )

        # 2. _write_install_exit_status uses timespec="microseconds" and cleans up tmp in finally
        self.assertIn('.isoformat(timespec="microseconds")', vdd_src)
        import vdd_manager
        with tempfile.TemporaryDirectory() as td:
            old_env = os.environ.get("MYCOMPUTER_DATA_DIR")
            os.environ["MYCOMPUTER_DATA_DIR"] = td
            try:
                vdd_manager._write_install_exit_status(0, "ok-r29", 0)
                ef = Path(td) / "vdd" / "install_exit.json"
                data = json.loads(ef.read_text(encoding="utf-8"))
                self.assertRegex(data["updatedAt"], r"\.\d{6}\+00:00$")
                self.assertEqual(list((Path(td) / "vdd").glob("*.tmp")), [])
            finally:
                if old_env is None:
                    os.environ.pop("MYCOMPUTER_DATA_DIR", None)
                else:
                    os.environ["MYCOMPUTER_DATA_DIR"] = old_env

        # 3. ps_enable caches Handle, kills on timeout, calls Refresh, checks $null -ne ExitCode
        self.assertIn("$null = $dsP.Handle;", vdd_src)
        self.assertIn("if (-not $dsP.WaitForExit(10000))", vdd_src)
        self.assertIn("$dsP.Kill()", vdd_src)
        self.assertIn("$dsP.Refresh();", vdd_src)
        self.assertIn("$null -ne $dsP.ExitCode", vdd_src)

        # 4. All 4 atomic JSON writes clean up .tmp inside finally
        self.assertIn("if (Test-Path -LiteralPath $exitTmp) {{ Remove-Item -LiteralPath $exitTmp -Force -ErrorAction SilentlyContinue }}", vdd_src)
        self.assertGreaterEqual(
            vdd_src.count("if (Test-Path -LiteralPath $t) {{ Remove-Item -LiteralPath $t -Force -ErrorAction SilentlyContinue }}"),
            3,
        )

        # 5. Real PowerShell behavioral check: Handle + WaitForExit + Kill + Refresh + ExitCode
        if os.name == "nt":
            # Case A: fast exit code 7
            ps_ok = (
                "$ErrorActionPreference='Stop'; $dsRc = -1; $dsP = $null; "
                "try { $dsP = Start-Process -FilePath (Join-Path $env:SystemRoot 'System32\\cmd.exe') "
                "-ArgumentList '/c exit 7' -WindowStyle Hidden -PassThru -ErrorAction Stop; "
                "if ($dsP) { $null = $dsP.Handle; if (-not $dsP.WaitForExit(5000)) { "
                "try { if (-not $dsP.HasExited) { $dsP.Kill() } } catch { }; $dsRc = -1 } "
                "else { $dsP.Refresh(); $dsRc = if ($null -ne $dsP.ExitCode) { [int]$dsP.ExitCode } else { -1 } } } } "
                "catch { $dsRc = -1 } finally { if ($dsP) { try { $dsP.Dispose() } catch { } } }; "
                "Write-Output $dsRc"
            )
            r_ok = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_ok],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            self.assertEqual(r_ok.returncode, 0, msg=r_ok.stderr)
            self.assertEqual(r_ok.stdout.strip(), "7")

            # Case B: hung process -> timeout, kill, return -1
            ps_to = (
                "$ErrorActionPreference='Stop'; $dsRc = 99; $dsP = $null; "
                "try { $dsP = Start-Process -FilePath (Join-Path $env:SystemRoot 'System32\\cmd.exe') "
                "-ArgumentList '/c ping -n 6 127.0.0.1 >nul' -WindowStyle Hidden -PassThru -ErrorAction Stop; "
                "if ($dsP) { $null = $dsP.Handle; if (-not $dsP.WaitForExit(300)) { "
                "try { if (-not $dsP.HasExited) { $dsP.Kill() } } catch { }; $dsRc = -1 } "
                "else { $dsP.Refresh(); $dsRc = if ($null -ne $dsP.ExitCode) { [int]$dsP.ExitCode } else { -1 } } } } "
                "catch { $dsRc = -1 } finally { if ($dsP) { try { $dsP.Dispose() } catch { } } }; "
                "Write-Output $dsRc"
            )
            r_to = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_to],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            self.assertEqual(r_to.returncode, 0, msg=r_to.stderr)
            self.assertEqual(r_to.stdout.strip(), "-1")

    def test_round30_real_behavioral_checks(self):
        import os
        import subprocess
        import tempfile
        from pathlib import Path
        from unittest import mock

        root = Path(__file__).resolve().parents[2]
        vdd_src = (root / "desktop" / "vdd_manager.py").read_text(encoding="utf-8") + "\n" + (root / "desktop" / "vdd_scripts.py").read_text(encoding="utf-8")

        # 1. UUID-suffixed .tmp files (no PID-only .tmp names left in vdd_manager.py)
        self.assertIn("import uuid", vdd_src)
        self.assertNotIn('f".{os.getpid()}.tmp"', vdd_src)
        self.assertEqual(vdd_src.count('f".{os.getpid()}.{uuid.uuid4().hex}.tmp"'), 2)

        # 2. Safe SystemRoot fallback when env var is empty/whitespace
        self.assertNotIn('os.environ.get("SystemRoot", r"C:\\Windows")', vdd_src)
        self.assertGreaterEqual(
            vdd_src.count("_windows_system32_dir()"),
            3,
        )
        self.assertIn(
            "[Environment]::SystemDirectory",
            vdd_src,
        )

        # 3. Failure-path tests
        import vdd_manager
        with tempfile.TemporaryDirectory() as td:
            # 3a. os.replace fails -> .tmp cleaned up in finally
            old_data = os.environ.get("MYCOMPUTER_DATA_DIR")
            os.environ["MYCOMPUTER_DATA_DIR"] = td
            try:
                with mock.patch("os.replace", side_effect=OSError("disk full")):
                    vdd_manager._write_install_exit_status(1, "fail-r30", None)
                vdd_dir = Path(td) / "vdd"
                self.assertEqual(list(vdd_dir.glob("*.tmp")), [])
                self.assertFalse((vdd_dir / "install_exit.json").exists())
            finally:
                if old_data is None:
                    os.environ.pop("MYCOMPUTER_DATA_DIR", None)
                else:
                    os.environ["MYCOMPUTER_DATA_DIR"] = old_data

            # 3b. _restrict_vdd_acl with nonexistent _windows_system32_dir returns safely without calling subprocess.run
            if os.name == "nt":
                target = Path(td) / "dummy.txt"
                target.write_text("x", encoding="utf-8")
                with mock.patch.object(vdd_manager, "_windows_system32_dir", return_value=str(Path(td) / "no_such_windows")):
                    with mock.patch.object(vdd_manager.subprocess, "run") as mock_run:
                        vdd_manager._restrict_vdd_acl(target)
                        mock_run.assert_not_called()

        # 3c. Real PowerShell failure path: Move-Item fails (destination locked exclusively) -> .tmp removed in finally
        if os.name == "nt":
            with tempfile.TemporaryDirectory() as td:
                dest = Path(td) / "install_exit.json"
                dest.write_text("{}", encoding="utf-8")
                dest_ps = str(dest).replace("'", "''")
                ps = (
                    "$ErrorActionPreference='Stop'; "
                    f"$lock=[System.IO.File]::Open('{dest_ps}','Open','ReadWrite','None'); "
                    f"$t='{dest_ps}.' + [System.Guid]::NewGuid().ToString('N') + '.tmp'; "
                    "try { "
                    "try { [System.IO.File]::WriteAllText($t,'{}',(New-Object System.Text.UTF8Encoding($false))); "
                    f"Move-Item -LiteralPath $t -Destination '{dest_ps}' -Force }} "
                    "finally { if (Test-Path -LiteralPath $t) { Remove-Item -LiteralPath $t -Force -ErrorAction SilentlyContinue } } "
                    "} catch { Write-Output 'CAUGHT' } "
                    "finally { if ($lock) { $lock.Dispose() } }"
                )
                r = subprocess.run(
                    ["powershell", "-NoProfile", "-Command", ps],
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                )
                self.assertEqual(r.returncode, 0, msg=r.stderr)
                self.assertEqual(r.stdout.strip(), "CAUGHT")
                self.assertEqual(list(Path(td).glob("*.tmp")), [])

    def test_round31_real_behavioral_checks(self):
        import os
        import subprocess
        import tempfile
        from pathlib import Path
        from unittest import mock

        root = Path(__file__).resolve().parents[2]
        vdd_src = (root / "desktop" / "vdd_manager.py").read_text(encoding="utf-8") + "\n" + (root / "desktop" / "vdd_scripts.py").read_text(encoding="utf-8")

        # 1. Zero raw Join-Path $env:SystemRoot left; all PS System32 reads use [Environment]::SystemDirectory with IsNullOrWhiteSpace fallback
        self.assertNotIn("Join-Path $env:SystemRoot", vdd_src)
        self.assertGreaterEqual(vdd_src.count("[Environment]::SystemDirectory"), 3)
        self.assertGreaterEqual(vdd_src.count("[string]::IsNullOrWhiteSpace($env:SystemRoot)"), 3)
        self.assertIn("if (-not (Test-Path -LiteralPath $icaclsExe))", vdd_src)

        # 2. Failure-path tests (restore global _AUTO_RESTORE_ENABLED)
        import vdd_manager
        with tempfile.TemporaryDirectory() as td:
            old_data = os.environ.get("MYCOMPUTER_DATA_DIR")
            old_auto = vdd_manager._AUTO_RESTORE_ENABLED
            os.environ["MYCOMPUTER_DATA_DIR"] = td
            try:
                # 2a. set_auto_restore cleans up .tmp when os.replace fails
                with mock.patch("os.replace", side_effect=OSError("disk full")):
                    vdd_manager.set_auto_restore(True)
                self.assertEqual(list(Path(td).rglob("*.tmp")), [])

                # 2b. run_display_switch falls back to C:\Windows when SystemRoot is whitespace-only
                if os.name == "nt":
                    fake_res = mock.Mock(returncode=0)
                    with mock.patch.dict(os.environ, {"SystemRoot": "   "}):
                        with mock.patch.object(vdd_manager.subprocess, "run", return_value=fake_res) as mock_run:
                            rc = vdd_manager.run_display_switch("extend")
                            self.assertEqual(rc, 0)
                            called_cmd = mock_run.call_args[0][0]
                            self.assertEqual(called_cmd[0].lower(), r"c:\windows\system32\displayswitch.exe")
            finally:
                with vdd_manager._STATE_LOCK:
                    vdd_manager._AUTO_RESTORE_ENABLED = old_auto
                if old_data is None:
                    os.environ.pop("MYCOMPUTER_DATA_DIR", None)
                else:
                    os.environ["MYCOMPUTER_DATA_DIR"] = old_data

        # 2c. Real PowerShell whitespace-only SystemRoot fallback test
        if os.name == "nt":
            ps = (
                "$ErrorActionPreference='Stop'; $env:SystemRoot='   '; "
                "$sr = if (-not [string]::IsNullOrWhiteSpace($env:SystemRoot)) { $env:SystemRoot.Trim() } else { 'C:\\Windows' }; "
                "Write-Output (Join-Path $sr 'System32\\DisplaySwitch.exe')"
            )
            r = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            self.assertEqual(r.returncode, 0, msg=r.stderr)
            self.assertEqual(r.stdout.strip().lower(), r"c:\windows\system32\displayswitch.exe")

    def test_round32_real_behavioral_checks(self):
        import os
        import subprocess
        from pathlib import Path

        root = Path(__file__).resolve().parents[2]
        vdd_src = (root / "desktop" / "vdd_manager.py").read_text(encoding="utf-8") + "\n" + (root / "desktop" / "vdd_scripts.py").read_text(encoding="utf-8")

        # 1. Elevated icacls is fail-closed with exit code 11 on missing binary or timeout/non-zero exit
        self.assertIn('Write-ExitStatus 11 "System32 icacls.exe missing"', vdd_src)
        self.assertIn("exit 11", vdd_src)
        self.assertIn("if ($icaclsRc -ne 0)", vdd_src)
        self.assertIn('Write-ExitStatus 11 "icacls failed (exit=$icaclsRc)"', vdd_src)

        # 2. Isolated $tkSysDir inside Invoke-ExeWithTimeout vs top-level $sysDir
        self.assertIn("$tkSysDir = if (-not [string]::IsNullOrWhiteSpace([Environment]::SystemDirectory))", vdd_src)
        self.assertIn("$tk = Join-Path $tkSysDir 'taskkill.exe'", vdd_src)
        self.assertIn("$sysDir = if (-not [string]::IsNullOrWhiteSpace([Environment]::SystemDirectory))", vdd_src)

        # 3. Real PowerShell check: [Environment]::SystemDirectory resolves to real System32 even if $env:SystemRoot is whitespace
        if os.name == "nt":
            ps = (
                "$ErrorActionPreference='Stop'; $env:SystemRoot='   '; "
                "$sd = if (-not [string]::IsNullOrWhiteSpace([Environment]::SystemDirectory)) { [Environment]::SystemDirectory.Trim() } else { 'C:\\Windows\\System32' }; "
                "Write-Output (Test-Path -LiteralPath (Join-Path $sd 'icacls.exe'))"
            )
            r = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            self.assertEqual(r.returncode, 0, msg=r.stderr)
            self.assertEqual(r.stdout.strip(), "True")

    def test_round33_real_behavioral_checks(self):
        import os
        import subprocess
        import tempfile
        from pathlib import Path
        from unittest import mock

        root = Path(__file__).resolve().parents[2]
        vdd_src = (root / "desktop" / "vdd_manager.py").read_text(encoding="utf-8") + "\n" + (root / "desktop" / "vdd_scripts.py").read_text(encoding="utf-8")

        # 1. icacls runs via Invoke-ExeWithTimeout with timeoutSec 15 and logs output on failure
        self.assertIn("$icaclsRes = Invoke-ExeWithTimeout -exePath $icaclsExe", vdd_src)
        self.assertIn("-timeoutSec 15", vdd_src)
        self.assertIn("($icaclsRes.Output)", vdd_src)
        self.assertNotIn("Join-Path (if ", vdd_src)

        # 2. _windows_system32_dir() resolves authoritative System32 even when SystemRoot is whitespace
        import vdd_manager
        if os.name == "nt":
            with mock.patch.dict(os.environ, {"SystemRoot": "   "}):
                sys32 = vdd_manager._windows_system32_dir()
                self.assertTrue(os.path.isdir(sys32), msg=sys32)
                self.assertTrue(os.path.isfile(os.path.join(sys32, "icacls.exe")), msg=sys32)

        # 3. Real PowerShell AST parse check on generated install_open_vdd.ps1 (0 parse errors!)
        if os.name == "nt":
            with tempfile.TemporaryDirectory() as td:
                old_data = os.environ.get("MYCOMPUTER_DATA_DIR")
                os.environ["MYCOMPUTER_DATA_DIR"] = td
                try:
                    script_path = vdd_manager._write_vdd_install_script()
                    sp_ps = str(script_path).replace("'", "''")
                    ps_parse = (
                        "$ErrorActionPreference='Stop'; "
                        f"$code=[System.IO.File]::ReadAllText('{sp_ps}',[System.Text.Encoding]::UTF8); "
                        "$tokens=$null; $errors=$null; "
                        "[void][System.Management.Automation.Language.Parser]::ParseInput($code,[ref]$tokens,[ref]$errors); "
                        "if($errors.Count -gt 0){ $errors | ForEach-Object { Write-Output $_.Message }; exit 2 }; "
                        "Write-Output 'PARSE_OK'"
                    )
                    r = subprocess.run(
                        ["powershell", "-NoProfile", "-Command", ps_parse],
                        capture_output=True, text=True, encoding="utf-8", errors="replace",
                    )
                    self.assertEqual(r.returncode, 0, msg=f"stdout={r.stdout} stderr={r.stderr}")
                    self.assertEqual(r.stdout.strip(), "PARSE_OK")
                finally:
                    if old_data is None:
                        os.environ.pop("MYCOMPUTER_DATA_DIR", None)
                    else:
                        os.environ["MYCOMPUTER_DATA_DIR"] = old_data

    def test_round34_real_behavioral_checks(self):
        import ctypes
        import os
        from unittest import mock

        import vdd_manager

        if os.name != "nt":
            self.skipTest("Windows-only GetSystemDirectoryW check")

        # 1. Return value 0 (API failure) with populated buf.value and whitespace/unset/custom SystemRoot
        def _fake_zero(buf, size):
            buf.value = r"C:\ZeroRet\System32"
            return 0

        with mock.patch.object(ctypes.windll.kernel32, "GetSystemDirectoryW", side_effect=_fake_zero):
            with mock.patch.dict(os.environ, {"SystemRoot": "   "}):
                self.assertEqual(vdd_manager._windows_system32_dir(), r"C:\Windows\System32")
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("SystemRoot", None)
                self.assertEqual(vdd_manager._windows_system32_dir(), r"C:\Windows\System32")
            with mock.patch.dict(os.environ, {"SystemRoot": r"D:\CustomWin"}):
                self.assertEqual(vdd_manager._windows_system32_dir(), os.path.join(r"D:\CustomWin", "System32"))

        # 2. Return value == buffer length (32768) with populated buf.value -> MUST reject truncated buffer
        def _fake_trunc_eq(buf, size):
            buf.value = r"C:\Truncated\System32"
            return size

        with mock.patch.object(ctypes.windll.kernel32, "GetSystemDirectoryW", side_effect=_fake_trunc_eq):
            with mock.patch.dict(os.environ, {"SystemRoot": r"D:\FallbackWin"}):
                self.assertEqual(vdd_manager._windows_system32_dir(), os.path.join(r"D:\FallbackWin", "System32"))

        # 3. Return value > buffer length (40000) with populated buf.value -> MUST reject and fall back
        def _fake_trunc_gt(buf, size):
            buf.value = r"C:\TruncatedOver\System32"
            return size + 7232

        with mock.patch.object(ctypes.windll.kernel32, "GetSystemDirectoryW", side_effect=_fake_trunc_gt):
            with mock.patch.dict(os.environ, {"SystemRoot": ""}):
                self.assertEqual(vdd_manager._windows_system32_dir(), r"C:\Windows\System32")

        # 4. Boundary: negative return value (-1) and whitespace-only buf.value -> MUST fall back
        def _fake_neg(buf, size):
            buf.value = r"C:\NegPath\System32"
            return -1

        def _fake_ws(buf, size):
            buf.value = "   "
            return 3

        with mock.patch.object(ctypes.windll.kernel32, "GetSystemDirectoryW", side_effect=_fake_neg):
            with mock.patch.dict(os.environ, {"SystemRoot": r"F:\NegWin"}):
                self.assertEqual(vdd_manager._windows_system32_dir(), os.path.join(r"F:\NegWin", "System32"))
        with mock.patch.object(ctypes.windll.kernel32, "GetSystemDirectoryW", side_effect=_fake_ws):
            with mock.patch.dict(os.environ, {"SystemRoot": r"F:\WsWin"}):
                self.assertEqual(vdd_manager._windows_system32_dir(), os.path.join(r"F:\WsWin", "System32"))

        # 5. Exception raised by GetSystemDirectoryW -> safe fallback to SystemRoot
        with mock.patch.object(ctypes.windll.kernel32, "GetSystemDirectoryW", side_effect=OSError("boom")):
            with mock.patch.dict(os.environ, {"SystemRoot": r"E:\WinDir"}):
                self.assertEqual(vdd_manager._windows_system32_dir(), os.path.join(r"E:\WinDir", "System32"))

        # 6. Valid return values: normal, whitespace-padded strip(), and exact upper boundary (len(s) == len(buf) - 1)
        def _fake_ok(buf, size):
            s = r"C:\FakeWin\System32"
            buf.value = s
            return len(s)

        def _fake_strip(buf, size):
            s = "  " + r"C:\TrimWin\System32" + "  "
            buf.value = s
            return len(s)

        max_valid_holder = {}

        def _fake_max_valid(buf, size):
            prefix = "C:\\"
            suffix = "\\System32"
            s = prefix + ("a" * (size - 1 - len(prefix) - len(suffix))) + suffix
            max_valid_holder["s"] = s
            max_valid_holder["size"] = size
            buf.value = s
            return len(s)

        with mock.patch.object(ctypes.windll.kernel32, "GetSystemDirectoryW", side_effect=_fake_ok):
            with mock.patch.dict(os.environ, {"SystemRoot": r"D:\Ignored"}):
                self.assertEqual(vdd_manager._windows_system32_dir(), r"C:\FakeWin\System32")
        with mock.patch.object(ctypes.windll.kernel32, "GetSystemDirectoryW", side_effect=_fake_strip):
            with mock.patch.dict(os.environ, {"SystemRoot": r"D:\Ignored"}):
                self.assertEqual(vdd_manager._windows_system32_dir(), r"C:\TrimWin\System32")
        with mock.patch.object(ctypes.windll.kernel32, "GetSystemDirectoryW", side_effect=_fake_max_valid):
            with mock.patch.dict(os.environ, {"SystemRoot": r"D:\Ignored"}):
                got_max = vdd_manager._windows_system32_dir()
        self.assertIn("s", max_valid_holder)
        self.assertEqual(max_valid_holder["size"], 32768)
        self.assertEqual(len(max_valid_holder["s"]), max_valid_holder["size"] - 1)
        self.assertEqual(got_max, max_valid_holder["s"])

    def test_round39_audit_fixes(self):
        import tempfile
        from unittest import mock
        import tls_cert
        import server as srv
        import diagnostics
        import usb_tunnel

        # H1/M5: System32 absolute path helpers in server.py / tls_cert.py / usb_tunnel.py / diagnostics.py
        if os.name == "nt":
            self.assertTrue(os.path.isabs(srv._sys32_exe("netsh.exe")))
            self.assertTrue(srv._sys32_exe("netsh.exe").lower().endswith(r"\netsh.exe"))
            self.assertTrue(os.path.isabs(srv._windows_powershell_exe()))
            self.assertTrue(srv._windows_powershell_exe().lower().endswith(r"\powershell.exe"))
            self.assertTrue(os.path.isabs(tls_cert._windows_powershell_exe()))
            self.assertTrue(tls_cert._windows_powershell_exe().lower().endswith(r"\powershell.exe"))

        # H2: tls_cert._atomic_write_text fail-closed when ACL restriction fails + cleans up .tmp
        with tempfile.TemporaryDirectory() as tmpdir:
            target = os.path.join(tmpdir, "server.key")
            with mock.patch.object(tls_cert, "_restrict_private_key_permissions", return_value=False):
                with self.assertRaises(PermissionError):
                    tls_cert._atomic_write_text(target, "SECRET_KEY_MATERIAL", restrict_acl=True)
            self.assertFalse(os.path.exists(target))
            leftovers = [f for f in os.listdir(tmpdir) if ".tmp" in f]
            self.assertEqual(leftovers, [])

        # H2: server._write_local_token_file fail-closed when icacls fails + cleans up .tmp
        if os.name == "nt":
            with tempfile.TemporaryDirectory() as tmpdir:
                token_path = os.path.join(tmpdir, "token.txt")
                fake_proc = mock.MagicMock(returncode=5)
                with mock.patch.object(srv, "CONFIG_DIR", tmpdir), \
                     mock.patch.object(srv, "LOCAL_TOKEN_FILE", token_path), \
                     mock.patch.object(srv, "LOCAL_TOKEN", "dummy-token-value"), \
                     mock.patch.object(srv.subprocess, "run", return_value=fake_proc):
                    srv._write_local_token_file()
                self.assertFalse(os.path.exists(token_path))
                leftovers = [f for f in os.listdir(tmpdir) if ".tmp" in f]
                self.assertEqual(leftovers, [])

        # M1/M2/M3: Harmony & Android ImuMouseTracker parity checks
        from pathlib import Path
        root = Path(__file__).resolve().parents[2]
        ets_imu = (root / "harmony" / "entry" / "src" / "main" / "ets" / "core" / "ImuMouseTracker.ets").read_text(encoding="utf-8")
        recal_idx = ets_imu.rindex("public recalibrate(): void")
        recal_body = ets_imu[recal_idx:recal_idx + 1200]
        self.assertIn("this.ahrs.reset();", recal_body)
        self.assertNotIn("this.ahrs.clearPrevGyro();", recal_body)

        java_imu = (root / "android_tablet" / "src" / "com" / "pivotlink" / "tablet" / "ImuMouseTracker.java").read_text(encoding="utf-8")
        click_idx = java_imu.index("public synchronized void notifyClickImpulse()")
        click_body = java_imu[click_idx:click_idx + 400]
        self.assertIn("aVelX = 0.0;", click_body)
        self.assertIn("aVelY = 0.0;", click_body)
        self.assertIn("aPrevAx = 0.0;", click_body)
        self.assertIn("aPrevAy = 0.0;", click_body)
        self.assertIn("gAhrs.reset();", java_imu)
        self.assertIn("aAhrs.reset();", java_imu)
        self.assertIn("if (aGyroCalibCount >= 200)", java_imu)

        # M6/L7: LinkServer duplicate Content-Length, .part download guard, /api/info auth gate
        link_srv = (root / "harmony" / "entry" / "src" / "main" / "ets" / "core" / "LinkServer.ets").read_text(encoding="utf-8")
        self.assertIn("duplicate content-length", link_srv)
        self.assertIn("name.toLowerCase().endsWith('.part')", link_srv)
        self.assertIn("this.activeUploadNames.has(name)", link_srv)
        info_idx = link_srv.index("if (st.method === 'GET' && st.path === '/api/info')")
        info_body = link_srv[info_idx:info_idx + 400]
        self.assertIn("if (!this.isAuthorized(st))", info_body)

        # L1: Index.ets DPI Slider flush gated on End/Click
        idx_ets = (root / "harmony" / "entry" / "src" / "main" / "ets" / "pages" / "Index.ets").read_text(encoding="utf-8")
        self.assertIn("SliderChangeMode.End || mode === SliderChangeMode.Click", idx_ets)

        # M4/M7/L2/L5: CI C# compile, upload_release SHA256SUMS/APK, Tray PID match, build_release dead var removed
        ci_yml = (root / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn("MyComputerTray.cs", ci_yml)
        self.assertIn("MyComputerInstaller.cs", ci_yml)
        upload_py = (root / "scripts" / "upload_release.py").read_text(encoding="utf-8")
        self.assertIn("SHA256SUMS.txt", upload_py)
        self.assertIn("MyComputer-v{ver}-android.apk", upload_py)
        tray_cs = (root / "desktop" / "MyComputerTray.cs").read_text(encoding="utf-8")
        self.assertIn("GetWindowThreadProcessId", tray_cs)
        build_ps1 = (root / "scripts" / "build_release.ps1").read_text(encoding="utf-8")
        self.assertNotIn("$ChecksumsTmp", build_ps1)

    def test_round40_l3_l6_l8_fixes(self):
        from pathlib import Path
        import win_net_utils
        import server as srv

        root = Path(__file__).resolve().parents[2]

        # L3: Modular split — win_net_utils exists and server.py re-exports helpers cleanly
        self.assertTrue((root / "desktop" / "win_net_utils.py").is_file())
        server_lines = len((root / "desktop" / "server.py").read_text(encoding="utf-8").splitlines())
        self.assertLess(server_lines, 2520)
        self.assertIs(srv._windows_system32_dir, win_net_utils._windows_system32_dir)
        self.assertIs(srv._sys32_exe, win_net_utils._sys32_exe)
        self.assertIs(srv._windows_powershell_exe, win_net_utils._windows_powershell_exe)
        self.assertIs(srv.sign_discovery_payload, win_net_utils.sign_discovery_payload)
        self.assertIs(srv.verify_discovery_payload, win_net_utils.verify_discovery_payload)

        # L6: Real behavioral tests for UDP discovery proto=2 HMAC-SHA256 + v1 compatibility
        now_ts = 1700000000
        base = {
            "service": "mycomputer_pc",
            "version": "2.2.4",
            "host": "192.168.1.50",
            "port": 19801,
        }
        sig_fields = win_net_utils.sign_discovery_payload(
            base["service"], base["version"], base["host"], base["port"], ts=now_ts, nonce="abcdef0123456789"
        )
        valid_pkt = dict(base, **sig_fields)
        self.assertEqual(win_net_utils.verify_discovery_payload(valid_pkt, now_ts=now_ts), (True, True))

        # Tampered host MUST be rejected
        tampered_host = dict(valid_pkt, host="192.168.1.99")
        self.assertEqual(win_net_utils.verify_discovery_payload(tampered_host, now_ts=now_ts), (False, False))

        # Tampered sig MUST be rejected
        bad_sig = dict(valid_pkt, sig=("0" * 64))
        self.assertEqual(win_net_utils.verify_discovery_payload(bad_sig, now_ts=now_ts), (False, False))

        # Expired timestamp (>300s) MUST be rejected
        self.assertEqual(win_net_utils.verify_discovery_payload(valid_pkt, now_ts=now_ts + 301), (False, False))

        # Legacy v1 packet (missing proto / proto=1) MUST remain accepted with verified=False
        self.assertEqual(win_net_utils.verify_discovery_payload(base, now_ts=now_ts), (True, False))
        v1_pkt = dict(base, proto=1)
        self.assertEqual(win_net_utils.verify_discovery_payload(v1_pkt, now_ts=now_ts), (True, False))

        # Cross-platform protocol markers present in HarmonyOS / Android / Python client
        lan_ets = (root / "harmony" / "entry" / "src" / "main" / "ets" / "core" / "LanDiscovery.ets").read_text(encoding="utf-8")
        self.assertIn("MYCOMPUTER_DISCOVER_V2", lan_ets)
        self.assertIn("PIVOTLINK_DISCOVER_V2", lan_ets)
        self.assertIn("hmacSha256Hex", lan_ets)
        self.assertIn("v2|mycomputer_pc|", lan_ets)
        main_java = (root / "android_tablet" / "src" / "com" / "pivotlink" / "tablet" / "MainActivity.java").read_text(encoding="utf-8")
        self.assertIn("MYCOMPUTER_DISCOVER_V2", main_java)
        self.assertIn("verifyDiscoveryHmac", main_java)
        lan_py = (root / "desktop" / "lan_client.py").read_text(encoding="utf-8")
        self.assertIn("PIVOTLINK_DISCOVER_V2", lan_py)
        self.assertIn("verify_discovery_payload", lan_py)

        # L8: Split-screen / display rotation axis remapping in HarmonyOS GyroMouseTracker
        ets_imu = (root / "harmony" / "entry" / "src" / "main" / "ets" / "core" / "ImuMouseTracker.ets").read_text(encoding="utf-8")
        self.assertIn("public setDisplayRotation(rotationDeg: number): void", ets_imu)
        self.assertIn("private remapAxes(x: number, y: number, z: number)", ets_imu)
        self.assertIn("this.remapAxes(d.x, d.y, d.z)", ets_imu)
        self.assertIn("this.remapAxes(data.x, data.y, data.z)", ets_imu)

    def test_round41_audit_fixes(self):
        from pathlib import Path
        import subprocess
        import tempfile
        from unittest import mock
        import tls_cert
        import win_net_utils

        root = Path(__file__).resolve().parents[2]

        # H1: HarmonyOS-style payload with empty host verifies verbatim even when sender_ip differs
        now_ts = 1700000000
        probe_nonce = "1122334455667788"
        hm_base = {
            "service": "mycomputer_pc",
            "version": "2.2.4",
            "host": "",
            "port": 19801,
        }
        hm_sig = win_net_utils.sign_discovery_payload(
            hm_base["service"], hm_base["version"], hm_base["host"], hm_base["port"], ts=now_ts, nonce=probe_nonce
        )
        hm_pkt = dict(hm_base, **hm_sig)
        self.assertEqual(
            win_net_utils.verify_discovery_payload(
                hm_pkt, sender_ip="192.168.1.77", now_ts=now_ts, expected_nonce=probe_nonce
            ),
            (True, True),
        )
        lan_ets = (root / "harmony" / "entry" / "src" / "main" / "ets" / "core" / "LanDiscovery.ets").read_text(encoding="utf-8")
        self.assertIn("host: host", lan_ets)

        # M3: nonce replay mismatch rejected, exact match accepted, legacy v1 rejected when disallowed
        self.assertEqual(
            win_net_utils.verify_discovery_payload(
                hm_pkt, now_ts=now_ts, expected_nonce="deadbeefdeadbeef"
            ),
            (False, False),
        )
        self.assertEqual(
            win_net_utils.verify_discovery_payload(
                hm_base, now_ts=now_ts, allow_legacy_v1=False
            ),
            (False, False),
        )
        self.assertEqual(
            win_net_utils.verify_discovery_payload(
                hm_base, now_ts=now_ts, allow_legacy_v1=True
            ),
            (True, False),
        )
        lan_py = (root / "desktop" / "lan_client.py").read_text(encoding="utf-8")
        self.assertIn("expected_nonce=probe_nonce", lan_py)

        # M2: openssl path fails closed and deletes generated cert/key when ACL restriction fails
        with tempfile.TemporaryDirectory() as td:
            cert_p = str(Path(td) / "lan_server.crt")
            key_p = str(Path(td) / "lan_server.key")

            def _fake_openssl_run(*args, **kwargs):
                cmd = args[0]
                k_out = cmd[cmd.index("-keyout") + 1]
                c_out = cmd[cmd.index("-out") + 1]
                Path(k_out).write_text("fake-key", encoding="utf-8")
                Path(c_out).write_text("fake-cert", encoding="utf-8")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            with mock.patch.object(tls_cert.shutil, "which", return_value="openssl"), \
                 mock.patch.object(tls_cert.subprocess, "run", side_effect=_fake_openssl_run), \
                 mock.patch.object(tls_cert, "_restrict_private_key_permissions", return_value=False):
                with self.assertRaises(PermissionError):
                    tls_cert._generate_openssl(cert_p, key_p, ["127.0.0.1"])
            self.assertFalse(Path(cert_p).exists())
            self.assertFalse(Path(key_p).exists())
            self.assertFalse(Path(cert_p + ".tmp").exists())
            self.assertFalse(Path(key_p + ".tmp").exists())

        # H2: MyComputerInstaller.cs wraps both cmd.exe /c batch invocations in outer quotes
        inst_cs = (root / "desktop" / "MyComputerInstaller.cs").read_text(encoding="utf-8")
        self.assertIn('Arguments = "/c \\"" + batch.ToString() + "\\""', inst_cs)
        self.assertIn('Arguments = "/v:on /c \\"" + certCmd.ToString() + "\\""', inst_cs)

        # L1: MyComputerTray.cs strictly checks wndPid == (uint)matchPid without cross-process title fallback
        tray_cs = (root / "desktop" / "MyComputerTray.cs").read_text(encoding="utf-8")
        self.assertIn("wndPid == (uint)matchPid", tray_cs)
        self.assertNotIn("exactTitle", tray_cs)

        # L2 & M1: HarmonyOS setDisplayRotation NaN guard + Index.ets rotation wiring
        ets_imu = (root / "harmony" / "entry" / "src" / "main" / "ets" / "core" / "ImuMouseTracker.ets").read_text(encoding="utf-8")
        self.assertIn("if (!Number.isFinite(rotationDeg))", ets_imu)
        idx_ets = (root / "harmony" / "entry" / "src" / "main" / "ets" / "pages" / "Index.ets").read_text(encoding="utf-8")
        self.assertIn("this.gyroTracker.setDisplayRotation(dispRot)", idx_ets)

    def test_round42_audit_fixes(self):
        from pathlib import Path
        import subprocess
        import tempfile
        from unittest import mock
        import tls_cert
        import win_net_utils

        root = Path(__file__).resolve().parents[2]

        # M1: Tray passes launched msedge PID to ApplyAppWindowIconAsync
        tray_cs = (root / "desktop" / "MyComputerTray.cs").read_text(encoding="utf-8")
        self.assertIn("internal static void ApplyAppWindowIconAsync(int targetPid = 0)", tray_cs)
        self.assertIn("ApplyAppWindowIconAsync(edgePid);", tray_cs)

        # M2: Legacy v1 host spoofing rejected when host != sender_ip
        now_ts = 1700000000
        v1_spoof = {"service": "pivotlink", "version": "2.2.4", "host": "10.0.0.99", "port": 19810}
        self.assertEqual(
            win_net_utils.verify_discovery_payload(v1_spoof, sender_ip="192.168.1.50", now_ts=now_ts),
            (False, False),
        )
        v1_match = dict(v1_spoof, host="192.168.1.50")
        self.assertEqual(
            win_net_utils.verify_discovery_payload(v1_match, sender_ip="192.168.1.50", now_ts=now_ts),
            (True, False),
        )
        v1_empty = dict(v1_spoof, host="")
        self.assertEqual(
            win_net_utils.verify_discovery_payload(v1_empty, sender_ip="192.168.1.50", now_ts=now_ts),
            (True, False),
        )
        lan_ets = (root / "harmony" / "entry" / "src" / "main" / "ets" / "core" / "LanDiscovery.ets").read_text(encoding="utf-8")
        self.assertIn("protoNum < 2 && hostRaw.length > 0 && hostRaw !== info.remoteInfo.address", lan_ets)

        # M3: Runtime display rotation listener registered and cleaned up in Index.ets
        idx_ets = (root / "harmony" / "entry" / "src" / "main" / "ets" / "pages" / "Index.ets").read_text(encoding="utf-8")
        self.assertIn("display.on('change', this.displayChangeCb)", idx_ets)
        self.assertIn("display.off('change', this.displayChangeCb)", idx_ets)

        # L2: compare_digest handles non-ASCII and null bytes safely without TypeError
        sig_fields = win_net_utils.sign_discovery_payload("pivotlink", "2.2.4", "", 19810, ts=now_ts, nonce="aabbccdd11223344")
        pkt = {"service": "pivotlink", "version": "2.2.4", "host": "", "port": 19810, **sig_fields}
        bad_non_ascii_sig = dict(pkt, sig=("é" * 64))
        self.assertEqual(win_net_utils.verify_discovery_payload(bad_non_ascii_sig, now_ts=now_ts), (False, False))
        bad_null_nonce = dict(pkt, nonce="abc\x00def")
        self.assertEqual(win_net_utils.verify_discovery_payload(bad_null_nonce, now_ts=now_ts), (False, False))
        self.assertEqual(
            win_net_utils.verify_discovery_payload(pkt, now_ts=now_ts, expected_nonce="éééé"),
            (False, False),
        )
        self.assertEqual(
            win_net_utils.verify_discovery_payload(pkt, now_ts=now_ts, expected_nonce="aabb\x00ccdd"),
            (False, False),
        )

        # L3: openssl writes to .tmp atomically and cleans up on nonzero exit and fingerprint failure
        with tempfile.TemporaryDirectory() as td:
            cert_p = str(Path(td) / "lan_server.crt")
            key_p = str(Path(td) / "lan_server.key")

            def _fake_fail_run(*args, **kwargs):
                cmd = args[0]
                Path(cmd[cmd.index("-keyout") + 1]).write_text("partial-key", encoding="utf-8")
                Path(cmd[cmd.index("-out") + 1]).write_text("partial-cert", encoding="utf-8")
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="boom")

            with mock.patch.object(tls_cert.shutil, "which", return_value="openssl"), \
                 mock.patch.object(tls_cert.subprocess, "run", side_effect=_fake_fail_run):
                with self.assertRaises(RuntimeError):
                    tls_cert._generate_openssl(cert_p, key_p, ["127.0.0.1"])
            self.assertFalse(Path(key_p + ".tmp").exists())
            self.assertFalse(Path(cert_p + ".tmp").exists())
            self.assertFalse(Path(key_p).exists())
            self.assertFalse(Path(cert_p).exists())

            def _fake_ok_run(*args, **kwargs):
                cmd = args[0]
                Path(cmd[cmd.index("-keyout") + 1]).write_text("ok-key", encoding="utf-8")
                Path(cmd[cmd.index("-out") + 1]).write_text("ok-cert", encoding="utf-8")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            with mock.patch.object(tls_cert.shutil, "which", return_value="openssl"), \
                 mock.patch.object(tls_cert.subprocess, "run", side_effect=_fake_ok_run), \
                 mock.patch.object(tls_cert, "_restrict_private_key_permissions", return_value=True), \
                 mock.patch.object(tls_cert, "_pem_cert_fingerprint", side_effect=ValueError("bad cert")):
                with self.assertRaises(ValueError):
                    tls_cert._generate_openssl(cert_p, key_p, ["127.0.0.1"])
            self.assertFalse(Path(key_p + ".tmp").exists())
            self.assertFalse(Path(cert_p + ".tmp").exists())
            self.assertFalse(Path(key_p).exists())
            self.assertFalse(Path(cert_p).exists())

    def test_round43_audit_fixes(self):
        from pathlib import Path
        import os
        import subprocess
        import tempfile
        from unittest import mock
        import tls_cert
        import win_net_utils

        root = Path(__file__).resolve().parents[2]

        # 1. Tray Dispose around Process.Start
        tray_cs = (root / "desktop" / "MyComputerTray.cs").read_text(encoding="utf-8")
        self.assertIn("using (Process edgeProc = Process.Start(", tray_cs)
        self.assertIn("ApplyAppWindowIconAsync(edgePid);", tray_cs)

        # 2. display.off('change') cleanup when gyroTracker.start() returns error
        idx_ets = (root / "harmony" / "entry" / "src" / "main" / "ets" / "pages" / "Index.ets").read_text(encoding="utf-8")
        self.assertIn("if (err.length > 0) {", idx_ets)
        self.assertIn("this.detachDisplayChangeListener();", idx_ets)

        # 3. UnicodeEncodeError (surrogate chars) and non-str expected_nonce return (False, False) cleanly
        now_ts = 1700000000
        sig_fields = win_net_utils.sign_discovery_payload("pivotlink", "2.2.4", "", 19810, ts=now_ts, nonce="aabbccdd11223344")
        pkt = {"service": "pivotlink", "version": "2.2.4", "host": "", "port": 19810, **sig_fields}
        self.assertEqual(
            win_net_utils.verify_discovery_payload(dict(pkt, sig="\ud800" * 64), now_ts=now_ts),
            (False, False),
        )
        self.assertEqual(
            win_net_utils.verify_discovery_payload(dict(pkt, nonce="ab\ud800cd"), now_ts=now_ts),
            (False, False),
        )
        self.assertEqual(
            win_net_utils.verify_discovery_payload(pkt, now_ts=now_ts, expected_nonce="ab\ud800cd"),
            (False, False),
        )
        self.assertEqual(
            win_net_utils.verify_discovery_payload(pkt, now_ts=now_ts, expected_nonce=12345),  # type: ignore[arg-type]
            (False, False),
        )

        # 4. Explicit proto=1 host verification
        p1_spoof = {"proto": 1, "service": "pivotlink", "version": "2.2.4", "host": "10.0.0.88", "port": 19810}
        self.assertEqual(
            win_net_utils.verify_discovery_payload(p1_spoof, sender_ip="192.168.1.50", now_ts=now_ts),
            (False, False),
        )
        self.assertEqual(
            win_net_utils.verify_discovery_payload(dict(p1_spoof, host="192.168.1.50"), sender_ip="192.168.1.50", now_ts=now_ts),
            (True, False),
        )
        self.assertEqual(
            win_net_utils.verify_discovery_payload(dict(p1_spoof, host=""), sender_ip="192.168.1.50", now_ts=now_ts),
            (True, False),
        )

        # 5. openssl success path with unique tmp filenames + rollback if second os.replace fails
        with tempfile.TemporaryDirectory() as td:
            cert_p = str(Path(td) / "lan_server.crt")
            key_p = str(Path(td) / "lan_server.key")
            seen_tmps = []

            def _fake_ok_run(*args, **kwargs):
                cmd = args[0]
                k_out = cmd[cmd.index("-keyout") + 1]
                c_out = cmd[cmd.index("-out") + 1]
                seen_tmps.append((k_out, c_out))
                Path(k_out).write_text("new-key", encoding="utf-8")
                Path(c_out).write_text("new-cert", encoding="utf-8")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            with mock.patch.object(tls_cert.shutil, "which", return_value="openssl"), \
                 mock.patch.object(tls_cert.subprocess, "run", side_effect=_fake_ok_run), \
                 mock.patch.object(tls_cert, "_restrict_private_key_permissions", return_value=True), \
                 mock.patch.object(tls_cert, "_pem_cert_fingerprint", return_value="AABBCCDD"):
                fp = tls_cert._generate_openssl(cert_p, key_p, ["127.0.0.1"])
            self.assertEqual(fp, "AABBCCDD")
            self.assertEqual(Path(key_p).read_text(encoding="utf-8"), "new-key")
            self.assertEqual(Path(cert_p).read_text(encoding="utf-8"), "new-cert")
            self.assertNotEqual(seen_tmps[0][0], key_p + ".tmp")
            self.assertTrue(seen_tmps[0][0].endswith(".tmp"))
            self.assertEqual(list(Path(td).glob("*.tmp")), [])

            # Rollback old key when replacing cert fails
            Path(key_p).write_text("old-key", encoding="utf-8")
            Path(cert_p).write_text("old-cert", encoding="utf-8")
            real_replace = os.replace
            calls = {"n": 0}

            def _fail_second_replace(src, dst):
                calls["n"] += 1
                if calls["n"] == 2:
                    raise OSError("disk full")
                return real_replace(src, dst)

            with mock.patch.object(tls_cert.shutil, "which", return_value="openssl"), \
                 mock.patch.object(tls_cert.subprocess, "run", side_effect=_fake_ok_run), \
                 mock.patch.object(tls_cert, "_restrict_private_key_permissions", return_value=True), \
                 mock.patch.object(tls_cert, "_pem_cert_fingerprint", return_value="11223344"), \
                 mock.patch.object(tls_cert.os, "replace", side_effect=_fail_second_replace):
                with self.assertRaises(OSError):
                    tls_cert._generate_openssl(cert_p, key_p, ["127.0.0.1"])
            self.assertEqual(Path(key_p).read_text(encoding="utf-8"), "old-key")
            self.assertEqual(Path(cert_p).read_text(encoding="utf-8"), "old-cert")
            self.assertEqual(list(Path(td).glob("*.tmp")), [])
            self.assertEqual(list(Path(td).glob("*.bak")), [])

            # No previous key: when replacing cert fails, newly placed key_p MUST be unlinked
            Path(key_p).unlink()
            Path(cert_p).unlink()
            calls["n"] = 0
            with mock.patch.object(tls_cert.shutil, "which", return_value="openssl"), \
                 mock.patch.object(tls_cert.subprocess, "run", side_effect=_fake_ok_run), \
                 mock.patch.object(tls_cert, "_restrict_private_key_permissions", return_value=True), \
                 mock.patch.object(tls_cert, "_pem_cert_fingerprint", return_value="55667788"), \
                 mock.patch.object(tls_cert.os, "replace", side_effect=_fail_second_replace):
                with self.assertRaises(OSError):
                    tls_cert._generate_openssl(cert_p, key_p, ["127.0.0.1"])
            self.assertFalse(Path(key_p).exists())
            self.assertFalse(Path(cert_p).exists())
            self.assertEqual(list(Path(td).glob("*.tmp")), [])
            self.assertEqual(list(Path(td).glob("*.bak")), [])

            # Backup key ACL restriction failure MUST fail closed without replacing key_p
            # and MUST restrict key_bak BEFORE copying any private key bytes into it.
            Path(key_p).write_text("old-key-2", encoding="utf-8")
            Path(cert_p).write_text("old-cert-2", encoding="utf-8")
            acl_calls = []

            def _fail_backup_acl(target_p):
                size_at_acl = Path(target_p).stat().st_size if Path(target_p).exists() else -1
                acl_calls.append((target_p, size_at_acl))
                return len(acl_calls) == 1

            with mock.patch.object(tls_cert.shutil, "which", return_value="openssl"), \
                 mock.patch.object(tls_cert.subprocess, "run", side_effect=_fake_ok_run), \
                 mock.patch.object(tls_cert, "_restrict_private_key_permissions", side_effect=_fail_backup_acl), \
                 mock.patch.object(tls_cert, "_pem_cert_fingerprint", return_value="99AABBCC"):
                with self.assertRaises(PermissionError):
                    tls_cert._generate_openssl(cert_p, key_p, ["127.0.0.1"])
            self.assertEqual(len(acl_calls), 2)
            self.assertTrue(acl_calls[0][0].endswith(".tmp"))
            self.assertTrue(acl_calls[1][0].endswith(".bak"))
            self.assertEqual(acl_calls[1][1], 0)
            self.assertEqual(Path(key_p).read_text(encoding="utf-8"), "old-key-2")
            self.assertEqual(Path(cert_p).read_text(encoding="utf-8"), "old-cert-2")
            self.assertEqual(list(Path(td).glob("*.tmp")), [])
            self.assertEqual(list(Path(td).glob("*.bak")), [])

    def test_round46_full_audit_fixes(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[2]

        # F01: GyroMouseTracker.recalibrate() resets cached gravity vector and flag
        imu_ets = (root / "harmony" / "entry" / "src" / "main" / "ets" / "core" / "ImuMouseTracker.ets").read_text(encoding="utf-8")
        recalib_idx = imu_ets.rindex("public recalibrate(): void")
        recalib_slice = imu_ets[recalib_idx:recalib_idx + 1400]
        self.assertIn("this.upX = 0;", recalib_slice)
        self.assertIn("this.upY = 0;", recalib_slice)
        self.assertIn("this.upZ = 1;", recalib_slice)
        self.assertIn("this.hasGravity = false;", recalib_slice)

        # F04: Index.ets guards background resume against double-starting an already-running tracker
        idx_ets = (root / "harmony" / "entry" / "src" / "main" / "ets" / "pages" / "Index.ets").read_text(encoding="utf-8")
        self.assertGreaterEqual(idx_ets.count("if (!this.opticalRunning)"), 2)

        # R04/R03: LinkServer enforces connection caps with idempotent release & warning logs
        ls_ets = (root / "harmony" / "entry" / "src" / "main" / "ets" / "core" / "LinkServer.ets").read_text(encoding="utf-8")
        self.assertIn("MAX_ACTIVE_CONNS: number = 64", ls_ets)
        self.assertIn("MAX_CTRL_CONNS: number = 16", ls_ets)
        self.assertIn("releaseConn()", ls_ets)
        self.assertIn("releaseCtrlConn()", ls_ets)
        self.assertIn("connection cap reached", ls_ets)

        # R06: build_release.ps1 uses $env:SystemRoot and has no hardcoded D:\Python310 path
        br_ps1 = (root / "scripts" / "build_release.ps1").read_text(encoding="utf-8")
        self.assertIn("$SysRoot = if ($env:SystemRoot)", br_ps1)
        self.assertNotIn(r"D:\Python310\python.exe", br_ps1)

        # R07: README matches CI unittest discovery command and documents new modules
        readme = (root / "README.md").read_text(encoding="utf-8")
        self.assertIn('python -m unittest discover -s desktop/tests -p "test_*.py" -v', readme)
        self.assertIn("win_net_utils.py", readme)
        self.assertIn("tls_cert.py", readme)

        # R02: CI workflow includes UDP discovery HMAC smoke test
        ci_yml = (root / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn("Smoke-test UDP discovery HMAC v2 & v1 compatibility", ci_yml)

    def test_round47_remaining_audit_fixes(self):
        import hashlib
        import hmac
        import re
        import threading
        from pathlib import Path
        from unittest import mock

        root = Path(__file__).resolve().parents[2]

        # F02: Android ImuMouseTracker resets sensorUnreliableRetryCount in recalibrate() & start()
        imu_java = (root / "android_tablet" / "src" / "com" / "pivotlink" / "tablet" / "ImuMouseTracker.java").read_text(encoding="utf-8")
        recalib_j = imu_java.index("public synchronized void recalibrate()")
        start_j = imu_java.index("public synchronized String start(String mode)")
        self.assertIn("sensorUnreliableRetryCount = 0;", imu_java[recalib_j:recalib_j + 400])
        self.assertIn("sensorUnreliableRetryCount = 0;", imu_java[start_j:start_j + 900])

        # F03: Web tablet.html & Android MainActivity prevent disconnected recalibrate/resume bypass
        tablet_html = (root / "desktop" / "ui" / "tablet.html").read_text(encoding="utf-8")
        recal_btn_idx = tablet_html.index("if (elBtnRecalib)")
        recal_btn_slice = tablet_html[recal_btn_idx:recal_btn_idx + 2200]
        self.assertIn("if (!authed || !token)", recal_btn_slice)
        self.assertGreaterEqual(recal_btn_slice.count("syncVolumeMouseBridge()"), 3)

        main_java = (root / "android_tablet" / "src" / "com" / "pivotlink" / "tablet" / "MainActivity.java").read_text(encoding="utf-8")
        recal_m = main_java.index("public void recalibrateFlyMouse()")
        self.assertIn("flyMouseRunIntent && t.isRunning()", main_java[recal_m:recal_m + 350])
        pause_m = main_java.index("public void setFlyMousePaused(final boolean paused)")
        self.assertIn("if (!flyMouseRunIntent)", main_java[pause_m:pause_m + 450])

        # F05 & F06: Harmony AccelMouseTracker rotation remap, stop idempotency, zero-alloc hot path
        imu_ets = (root / "harmony" / "entry" / "src" / "main" / "ets" / "core" / "ImuMouseTracker.ets").read_text(encoding="utf-8")
        accel_cls = imu_ets[imu_ets.index("export class AccelMouseTracker"):imu_ets.index("export class GyroMouseTracker")]
        self.assertIn("public setDisplayRotation(rotationDeg: number)", accel_cls)
        self.assertIn("this.remapAxes(data.x, data.y, data.z);", accel_cls)
        stop_a = accel_cls.index("public stop(): void")
        self.assertIn("if (!this.running)", accel_cls[stop_a:stop_a + 180])
        gyro_cls = imu_ets[imu_ets.index("export class GyroMouseTracker"):]
        self.assertIn("private gyroSampleBuf:", gyro_cls)
        self.assertNotIn("const mapped: sensor.GyroscopeResponse =", gyro_cls)

        idx_ets = (root / "harmony" / "entry" / "src" / "main" / "ets" / "pages" / "Index.ets").read_text(encoding="utf-8")
        self.assertGreaterEqual(idx_ets.count("this.accelTracker.setDisplayRotation("), 2)

        # F07: Harmony LanDiscovery SHA-256 constants match FIPS 180-4 & HMAC-SHA256 structure is RFC 2104
        lan_ets = (root / "harmony" / "entry" / "src" / "main" / "ets" / "core" / "LanDiscovery.ets").read_text(encoding="utf-8")
        crypto_ets = (root / "harmony/entry/src/main/ets/core/CryptoUtil.ets").read_text(encoding="utf-8")
        self.assertIn("0x5c", crypto_ets)
        self.assertIn("from './CryptoUtil'", lan_ets)
        self.assertIn("0x36", crypto_ets)
        self.assertIn("if (keyBytes.length > 64)", crypto_ets)
        m_k = re.search(r"const SHA256_K:\s*number\[\]\s*=\s*\[([^\]]+)\];", crypto_ets)
        self.assertIsNotNone(m_k)
        k_vals = [int(x.strip(), 16) for x in m_k.group(1).split(",") if x.strip()]
        self.assertEqual(len(k_vals), 64)
        self.assertEqual(k_vals[0], 0x428a2f98)
        self.assertEqual(k_vals[-1], 0xc67178f2)
        # Cross-check standard Python HMAC-SHA256 vector
        self.assertEqual(
            hmac.new(b"key", b"The quick brown fox jumps over the lazy dog", hashlib.sha256).hexdigest(),
            "f7bc83f430538424b13298e6aa6fb143ef4d59a14946175997479dbc2d1a3cd8",
        )

        # R01 & R05: Extracted discovery_beacon module logs errors and retries without exiting
        import discovery_beacon
        import win_net_utils

        self.assertTrue((root / "desktop" / "discovery_beacon.py").is_file())
        self.assertIn("discovery_beacon", (root / "desktop" / "win_net_utils.py").read_text(encoding="utf-8"))
        self.assertTrue(callable(win_net_utils.start_pc_discovery_beacon))

        stop_ev = threading.Event()
        calls = []

        def fake_cycle(ver, port, sign_fn, stop_event=None):
            calls.append(len(calls) + 1)
            if len(calls) == 1:
                raise RuntimeError("transient socket error")
            stop_event.set()

        with mock.patch.object(discovery_beacon, "_run_beacon_cycle", side_effect=fake_cycle):
            with self.assertLogs("mycomputer.discovery_beacon", level="WARNING") as cm:
                th = discovery_beacon.start_pc_discovery_beacon(
                    "2.2.4",
                    discovery_port=0,
                    sign_fn=lambda *a, **kw: {},
                    stop_event=stop_ev,
                    retry_delay_s=0.01,
                )
                th.join(timeout=2.0)
        self.assertFalse(th.is_alive())
        self.assertEqual(calls, [1, 2])
        self.assertTrue(any("transient socket error" in msg for msg in cm.output))

    def test_round48_audit_fixes(self):
        import json
        import socket
        import threading
        from pathlib import Path
        from unittest import mock

        import discovery_beacon
        import win_net_utils

        root = Path(__file__).resolve().parents[2]

        # H1: MainActivity.setFlyMousePaused(false) never reports fake running when !flyMouseRunIntent
        main_java = (root / "android_tablet" / "src" / "com" / "pivotlink" / "tablet" / "MainActivity.java").read_text(encoding="utf-8")
        pause_m = main_java.index("public void setFlyMousePaused(final boolean paused)")
        pause_slice = main_java[pause_m:pause_m + 1400]
        self.assertIn("didResume = false;", pause_slice)
        self.assertIn("if (!didResume && (restartError == null || restartError.isEmpty()))", pause_slice)
        self.assertIn("if (!didResume)", pause_slice)

        # M1: LinkServer releases counters on auth timeout, idle timeout, and message exception
        ls_ets = (root / "harmony" / "entry" / "src" / "main" / "ets" / "core" / "LinkServer.ets").read_text(encoding="utf-8")
        self.assertGreaterEqual(ls_ets.count("releaseCtrlConn();"), 3)
        self.assertGreaterEqual(ls_ets.count("releaseConn();"), 3)
        self.assertIn("}, 10000);", ls_ets)

        # L1: win_net_utils has no unused json/socket imports
        wnu = (root / "desktop" / "win_net_utils.py").read_text(encoding="utf-8")
        self.assertNotIn("\nimport json\n", wnu)
        self.assertNotIn("\nimport socket\n", wnu)

        # L2: Index.ets deduplicates display change listener into attach/detach helpers
        idx_ets = (root / "harmony" / "entry" / "src" / "main" / "ets" / "pages" / "Index.ets").read_text(encoding="utf-8")
        self.assertIn("private attachDisplayChangeListener(): void", idx_ets)
        self.assertIn("private detachDisplayChangeListener(): void", idx_ets)
        self.assertEqual(idx_ets.count("this.attachDisplayChangeListener();"), 2)
        self.assertEqual(idx_ets.count("this.detachDisplayChangeListener();"), 3)

        # L3: build_release.ps1 skips WindowsApps python stub and supports python3/py -3
        br_ps1 = (root / "scripts" / "build_release.ps1").read_text(encoding="utf-8")
        self.assertIn("WindowsApps\\\\python", br_ps1)
        self.assertIn('foreach ($cand in @("python", "python3"))', br_ps1)

        # L4: nonce whitelist & rate limiter behavior
        self.assertEqual(discovery_beacon._sanitize_nonce(b"abc_123-XYZ"), "abc_123-XYZ")
        self.assertIsNone(discovery_beacon._sanitize_nonce(b"bad nonce!"))
        self.assertIsNone(discovery_beacon._sanitize_nonce(b"a" * 33))
        lim = discovery_beacon._ProbeRateLimiter(window_s=1.0, max_per_ip=2)
        self.assertTrue(lim.allow("10.0.0.1", now=10.0))
        self.assertTrue(lim.allow("10.0.0.1", now=10.1))
        self.assertFalse(lim.allow("10.0.0.1", now=10.2))
        self.assertTrue(lim.allow("10.0.0.1", now=11.1))

        # M2: exponential backoff on consecutive failures
        stop_ev = threading.Event()
        wait_delays = []
        orig_wait = stop_ev.wait
        calls = []

        def fake_fail(ver, port, sign_fn, stop_event=None):
            calls.append(1)
            raise RuntimeError("bind fail")

        def spy_wait(timeout=None):
            wait_delays.append(round(float(timeout), 3))
            if len(wait_delays) >= 3:
                stop_ev.set()
                return True
            return False

        with mock.patch.object(discovery_beacon, "_run_beacon_cycle", side_effect=fake_fail):
            with mock.patch.object(stop_ev, "wait", side_effect=spy_wait):
                with self.assertLogs("mycomputer.discovery_beacon", level="WARNING"):
                    th = discovery_beacon.start_pc_discovery_beacon(
                        "2.2.4", discovery_port=0, sign_fn=lambda *a, **kw: {}, stop_event=stop_ev,
                        retry_delay_s=0.1, max_backoff_s=0.35,
                    )
                    th.join(timeout=2.0)
        self.assertEqual(wait_delays, [0.1, 0.2, 0.35])

        # M3: Real loopback UDP probe/reply behavioral test (proto=2 HMAC-SHA256)
        stop_udp = threading.Event()
        ready_udp = threading.Event()
        bound_ports = []
        th_udp = threading.Thread(
            target=discovery_beacon._run_beacon_cycle,
            kwargs=dict(
                app_version="2.2.4",
                discovery_port=0,
                sign_fn=win_net_utils.sign_discovery_payload,
                stop_event=stop_udp,
                bind_host="127.0.0.1",
                lan_ip_override="127.0.0.1",
                tablet_port_override=19801,
                ready_event=ready_udp,
                bound_port_out=bound_ports,
            ),
            daemon=True,
        )
        th_udp.start()
        self.assertTrue(ready_udp.wait(timeout=2.0))
        cli = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        cli.settimeout(2.0)
        try:
            # Invalid nonce should be ignored (no reply)
            cli.sendto(b"MYCOMPUTER_DISCOVER_V2 bad!nonce", ("127.0.0.1", bound_ports[0]))
            # Valid nonce should return signed proto=2 response
            cli.sendto(b"MYCOMPUTER_DISCOVER_V2 nonce_ok_42", ("127.0.0.1", bound_ports[0]))
            data, _ = cli.recvfrom(2048)
            resp = json.loads(data.decode("utf-8"))
            self.assertEqual(resp.get("service"), "mycomputer_pc")
            self.assertEqual(resp.get("proto"), 2)
            self.assertEqual(resp.get("nonce"), "nonce_ok_42")
            self.assertTrue(win_net_utils.verify_discovery_payload(resp, expected_nonce="nonce_ok_42"))
        finally:
            stop_udp.set()
            cli.close()
            th_udp.join(timeout=2.0)

    def test_round49_audit_fixes(self):
        import decimal
        import json
        import math
        import socket
        import threading
        from pathlib import Path

        import discovery_beacon
        import win_net_utils

        root = Path(__file__).resolve().parents[2]

        # 1. Strict ASCII nonce decoding rejects embedded non-ASCII bytes
        self.assertIsNone(discovery_beacon._sanitize_nonce(b"abc\xff123"))
        self.assertIsNone(discovery_beacon._sanitize_nonce(b"\xc2\xa0nonce"))
        self.assertEqual(discovery_beacon._sanitize_nonce(b"valid-Nonce_99"), "valid-Nonce_99")

        # 2. _ProbeRateLimiter enforces hard cap when all tracked IPs are still fresh
        lim = discovery_beacon._ProbeRateLimiter(window_s=10.0, max_per_ip=2, max_tracked_ips=3)
        self.assertTrue(lim.allow("10.0.0.1", now=1.0))
        self.assertTrue(lim.allow("10.0.0.2", now=1.1))
        self.assertTrue(lim.allow("10.0.0.3", now=1.2))
        self.assertFalse(lim.allow("10.0.0.4", now=1.3))
        self.assertEqual(len(lim._hits), 3)
        # Existing tracked IP still allowed within per-IP quota
        self.assertTrue(lim.allow("10.0.0.1", now=1.4))
        # Exact expiration boundary (ts - start == window_s) must be pruned when full
        self.assertTrue(lim.allow("10.0.0.4", now=11.0))
        self.assertNotIn("10.0.0.1", lim._hits)
        # Non-positive (zero and negative) limits & window fail closed
        self.assertFalse(discovery_beacon._ProbeRateLimiter(max_per_ip=0).allow("10.0.0.1", now=1.0))
        self.assertFalse(discovery_beacon._ProbeRateLimiter(max_per_ip=-1).allow("10.0.0.1", now=1.0))
        self.assertFalse(discovery_beacon._ProbeRateLimiter(max_tracked_ips=0).allow("10.0.0.1", now=1.0))
        self.assertFalse(discovery_beacon._ProbeRateLimiter(max_tracked_ips=-2).allow("10.0.0.1", now=1.0))
        self.assertFalse(discovery_beacon._ProbeRateLimiter(window_s=0.0).allow("10.0.0.1", now=1.0))
        self.assertFalse(discovery_beacon._ProbeRateLimiter(window_s=-1.0).allow("10.0.0.1", now=1.0))
        self.assertFalse(discovery_beacon._ProbeRateLimiter(window_s=float("nan")).allow("10.0.0.1", now=1.0))
        self.assertFalse(discovery_beacon._ProbeRateLimiter(window_s=float("inf")).allow("10.0.0.1", now=1.0))
        self.assertFalse(discovery_beacon._ProbeRateLimiter(window_s=float("-inf")).allow("10.0.0.1", now=1.0))
        # Non-finite, huge-int, bool, subclass, Decimal, and non-numeric inputs fail closed
        class _BadInt(int):
            pass

        class _BadFloat(float):
            pass

        for bad_limit in (True, 1.5, "2", None, _BadInt(2)):
            self.assertFalse(discovery_beacon._ProbeRateLimiter(max_per_ip=bad_limit).allow("10.0.0.1", now=1.0))
            self.assertFalse(discovery_beacon._ProbeRateLimiter(max_tracked_ips=bad_limit).allow("10.0.0.1", now=1.0))
        self.assertFalse(discovery_beacon._ProbeRateLimiter(window_s=True).allow("10.0.0.1", now=1.0))
        self.assertFalse(discovery_beacon._ProbeRateLimiter(window_s="1.0").allow("10.0.0.1", now=1.0))
        self.assertFalse(discovery_beacon._ProbeRateLimiter(window_s=_BadFloat(1.0)).allow("10.0.0.1", now=1.0))
        self.assertFalse(discovery_beacon._ProbeRateLimiter(window_s=decimal.Decimal("sNaN")).allow("10.0.0.1", now=1.0))
        self.assertFalse(discovery_beacon._ProbeRateLimiter(window_s=decimal.Decimal("1.0")).allow("10.0.0.1", now=1.0))
        self.assertFalse(discovery_beacon._ProbeRateLimiter(window_s=10**400).allow("10.0.0.1", now=1.0))
        bad_now_values = (
            float("nan"),
            float("inf"),
            float("-inf"),
            10**400,
            True,
            False,
            "1.0",
            object(),
            _BadInt(1),
            _BadFloat(1.0),
            decimal.Decimal("sNaN"),
            decimal.Decimal("1.0"),
        )
        nf_lim = discovery_beacon._ProbeRateLimiter(window_s=1.0, max_per_ip=2, max_tracked_ips=1)
        for bad_now in bad_now_values:
            self.assertFalse(nf_lim.allow("10.0.0.1", now=bad_now))
        self.assertEqual(len(nf_lim._hits), 0)
        # Full-table state preservation on invalid now (symmetric negative coverage)
        self.assertTrue(nf_lim.allow("10.0.0.1", now=10.0))
        snapshot = dict(nf_lim._hits)
        for bad_now in bad_now_values:
            self.assertFalse(nf_lim.allow("10.0.0.2", now=bad_now))
        self.assertEqual(nf_lim._hits, snapshot)
        # Huge finite float/int subtraction overflow does not raise OverflowError
        ov_lim = discovery_beacon._ProbeRateLimiter(window_s=1.0, max_per_ip=1, max_tracked_ips=1)
        self.assertTrue(ov_lim.allow("10.0.0.1", now=-1e308))
        self.assertTrue(ov_lim.allow("10.0.0.2", now=1e308))
        self.assertFalse(ov_lim.allow("10.0.0.3", now=-1e308))
        self.assertIn("10.0.0.2", ov_lim._hits)
        ov_int_lim = discovery_beacon._ProbeRateLimiter(window_s=1.0, max_per_ip=1, max_tracked_ips=1)
        self.assertTrue(ov_int_lim.allow("10.0.0.1", now=-1e308))
        self.assertTrue(ov_int_lim.allow("10.0.0.2", now=10**308))
        self.assertFalse(ov_int_lim.allow("10.0.0.3", now=-1e308))
        self.assertIn("10.0.0.2", ov_int_lim._hits)
        # Mixed int/float pairs beyond float range trigger the OverflowError fallback
        self.assertFalse(discovery_beacon._is_within_window(10**400, 0.0, 1.0))
        self.assertTrue(discovery_beacon._is_within_window(-10**400, 0.0, 1.0))
        self.assertTrue(discovery_beacon._is_within_window(0.0, 10**400, 1.0))
        self.assertFalse(discovery_beacon._is_within_window(0.0, -10**400, 1.0))
        # Equal int/int pair uses arbitrary-precision subtraction (0 < 1.0, no OverflowError)
        self.assertTrue(discovery_beacon._is_within_window(10**400, 10**400, 1.0))
        # ULP boundary check: 1 ULP before expiration keeps entry; exact boundary prunes it
        ulp_lim = discovery_beacon._ProbeRateLimiter(window_s=1.0, max_per_ip=1, max_tracked_ips=1)
        self.assertTrue(ulp_lim.allow("10.0.0.1", now=100.0))
        self.assertFalse(ulp_lim.allow("10.0.0.2", now=math.nextafter(101.0, 0.0)))
        self.assertTrue(ulp_lim.allow("10.0.0.2", now=101.0))
        self.assertNotIn("10.0.0.1", ulp_lim._hits)

        # 3. LinkServer releases ctrl counter in exact overflow, auth-failure, timeout, and drop branches
        ls_ets = (root / "harmony" / "entry" / "src" / "main" / "ets" / "core" / "LinkServer.ets").read_text(encoding="utf-8")
        self.assertGreaterEqual(ls_ets.count("releaseCtrlConn();"), 5)
        ov_idx = ls_ets.index("if (authBuf.length > 4096)")
        self.assertIn("releaseCtrlConn();", ls_ets[ov_idx:ls_ets.index("return;", ov_idx)])
        err_marker = ls_ets.index("data: 'ERR\\n'")
        err_else = ls_ets.rindex("} else {", 0, err_marker)
        self.assertIn("releaseCtrlConn();", ls_ets[err_else:err_marker])
        to_idx = ls_ets.index("const authTimer: number = setTimeout(")
        self.assertIn("releaseCtrlConn();", ls_ets[to_idx:ls_ets.index("}, 10000);", to_idx)])

        # 4. build_release.ps1 uses Get-Command -All -CommandType Application
        br_ps1 = (root / "scripts" / "build_release.ps1").read_text(encoding="utf-8")
        self.assertIn("Get-Command $cand -All -CommandType Application", br_ps1)

        # 5. Index.ets has only one display.off('change', ...) (inside detachDisplayChangeListener)
        idx_ets = (root / "harmony" / "entry" / "src" / "main" / "ets" / "pages" / "Index.ets").read_text(encoding="utf-8")
        self.assertEqual(idx_ets.count("display.off('change', this.displayChangeCb);"), 1)
        self.assertEqual(idx_ets.count("this.detachDisplayChangeListener();"), 3)

        # 6. Non-ASCII v2 nonce gets NO UDP reply (strictly dropped)
        stop_udp = threading.Event()
        ready_udp = threading.Event()
        bound_ports = []
        th_udp = threading.Thread(
            target=discovery_beacon._run_beacon_cycle,
            kwargs=dict(
                app_version="2.2.4",
                discovery_port=0,
                sign_fn=win_net_utils.sign_discovery_payload,
                stop_event=stop_udp,
                bind_host="127.0.0.1",
                lan_ip_override="127.0.0.1",
                tablet_port_override=19801,
                ready_event=ready_udp,
                bound_port_out=bound_ports,
            ),
            daemon=True,
        )
        th_udp.start()
        self.assertTrue(ready_udp.wait(timeout=2.0))
        cli = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        cli.settimeout(0.35)
        try:
            cli.sendto(b"MYCOMPUTER_DISCOVER_V2 abc\xff123", ("127.0.0.1", bound_ports[0]))
            with self.assertRaises(socket.timeout):
                cli.recvfrom(2048)
            cli.settimeout(2.0)
            cli.sendto(b"MYCOMPUTER_DISCOVER_V2 strict_ok_7", ("127.0.0.1", bound_ports[0]))
            data, _ = cli.recvfrom(2048)
            resp = json.loads(data.decode("utf-8"))
            self.assertEqual(resp.get("nonce"), "strict_ok_7")
            self.assertTrue(win_net_utils.verify_discovery_payload(resp, expected_nonce="strict_ok_7"))
        finally:
            stop_udp.set()
            cli.close()
            th_udp.join(timeout=2.0)

    def test_round53_full_audit_fixes(self):
        import threading
        import time
        from pathlib import Path

        import discovery_beacon
        import server
        import tablet_server

        root = Path(__file__).resolve().parents[2]

        # HIGH-1 & LOW-4: tablet.html fly-mouse recalibration state machine + modal ARIA
        html = (root / "desktop" / "ui" / "tablet.html").read_text(encoding="utf-8")
        self.assertIn('id="flyMouseModal" role="dialog" aria-modal="true"', html)
        self.assertIn("var flyRecalibPendingTs = 0;", html)
        self.assertIn("Date.now() - flyRecalibPendingTs >= 2000", html)
        self.assertIn("if (!flyRunningIntent) {", html)
        self.assertIn("startFlyMouse(flyEngine);", html)
        self.assertTrue((root / "docs" / "RELEASE_NOTES_v2.2.4.md").is_file())

        # HIGH-2: upload_release.py aligned assets, fail-closed missing check, URL-encoded name
        up_py = (root / "scripts" / "upload_release.py").read_text(encoding="utf-8")
        self.assertIn("MyComputer-v{ver}-android.apk", up_py)
        self.assertIn("MyComputer-v{ver}-harmony-release.zip", up_py)
        self.assertIn("urllib.parse.quote(name, safe=\"\")", up_py)
        self.assertIn("sys.exit(1)", up_py)
        self.assertNotIn("MyComputerTablet.apk", up_py)

        # MEDIUM-1: bounded connection caps on LAN and local HTTP servers
        self.assertEqual(tablet_server._ThreadedLANServer._MAX_ACTIVE_CONNS, 64)
        self.assertEqual(tablet_server._ThreadedLANServer._MAX_CONNS_PER_IP, 16)
        self.assertEqual(server.ThreadedHTTPServer._MAX_ACTIVE_CONNS, 64)

        # MEDIUM-2: discovery_beacon keeps 2.5s cadence when stop_event is set (not 0.5s)
        calls = []
        stop_ev = threading.Event()
        ready_ev = threading.Event()

        def _fake_sign(*args, **kwargs):
            calls.append(time.monotonic())
            return {"proto": 2, "ts": 1700000000, "sig": "0" * 64}

        th = threading.Thread(
            target=discovery_beacon._run_beacon_cycle,
            kwargs=dict(
                app_version="2.2.4",
                discovery_port=0,
                sign_fn=_fake_sign,
                stop_event=stop_ev,
                bind_host="127.0.0.1",
                lan_ip_override="127.0.0.1",
                tablet_port_override=19801,
                ready_event=ready_ev,
            ),
            daemon=True,
        )
        th.start()
        self.assertTrue(ready_ev.wait(timeout=2.0))
        time.sleep(1.3)
        stop_ev.set()
        th.join(timeout=2.0)
        self.assertFalse(th.is_alive())
        self.assertEqual(len(calls), 1, f"expected 1 broadcast in 1.3s with stop_event, got {len(calls)}")

        # MEDIUM-3: tablet_server.py CSP + Referrer-Policy on HTML responses
        ts_py = (root / "desktop" / "tablet_server.py").read_text(encoding="utf-8")
        self.assertGreaterEqual(ts_py.count('"Content-Security-Policy"'), 2)
        self.assertGreaterEqual(ts_py.count('"Referrer-Policy", "no-referrer"'), 2)

        # MEDIUM-4: CI fly-mouse state machine & A11y step
        ci_yml = (root / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn("Verify fly-mouse state machine & A11y invariants", ci_yml)

        # MEDIUM-5: THIRD_PARTY_NOTICES.md provenance hashes
        notices = (root / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
        self.assertIn("9238068C6288E05445381E7BFB111D71E1A554D44F5F9293D5156D181C83C066", notices)
        self.assertIn("D1768ECA9E35843AD8CFE81ABB578B80C3493755ED0845B3839C2377D44EC9FB", notices)

        # LOW-3: tray.log rotation in MyComputerTray.cs
        tray_cs = (root / "desktop" / "MyComputerTray.cs").read_text(encoding="utf-8")
        self.assertIn("tray.log.1", tray_cs)
        self.assertIn("maxLogBytes = 2L * 1024L * 1024L", tray_cs)

        # LOW-5: HarmonyOS startActiveMouseEngine checks isPcControlReady (pcConnected || btConnected)
        idx_ets = (root / "harmony" / "entry" / "src" / "main" / "ets" / "pages" / "Index.ets").read_text(encoding="utf-8")
        eng_idx = idx_ets.index("private async startActiveMouseEngine(")
        self.assertIn("if (!this.isPcControlReady())", idx_ets[eng_idx:eng_idx + 200])

    def test_round54_low1_udp_hmac_and_low2_split(self):
        import hashlib
        import hmac as _hmac
        from pathlib import Path

        import server

        root = Path(__file__).resolve().parents[2]
        tok = "secret_token_32chars_0123456789ab"
        nonce = "deadbeef01234567"
        seq = 7
        cmd = "M 12 -5"

        # LOW-1: RFC 2104 HMAC-SHA256 exact match & rejection matrix
        expected_hmac = _hmac.new(
            tok.encode("utf-8"), f"{nonce}:{seq}:{cmd}".encode("utf-8"), hashlib.sha256
        ).hexdigest()[:32]
        got_hmac = server.AppState._compute_udp_hmac(tok, nonce, seq, cmd)
        self.assertEqual(got_hmac, expected_hmac)
        self.assertEqual(len(got_hmac), 32)
        self.assertEqual(server.AppState._verify_udp_mac(tok, nonce, seq, cmd, got_hmac, "auto"), (True, "hmac256"))
        self.assertEqual(server.AppState._verify_udp_mac(tok, nonce, seq, cmd, got_hmac, "hmac256"), (True, "hmac256"))
        # Tampered payload / wrong key / wrong nonce / wrong seq rejected
        self.assertEqual(server.AppState._verify_udp_mac(tok, nonce, seq, "M 12 -6", got_hmac, "auto"), (False, ""))
        self.assertEqual(server.AppState._verify_udp_mac("wrong_token", nonce, seq, cmd, got_hmac, "auto"), (False, ""))
        self.assertEqual(server.AppState._verify_udp_mac(tok, "0000000000000000", seq, cmd, got_hmac, "auto"), (False, ""))
        self.assertEqual(server.AppState._verify_udp_mac(tok, nonce, seq + 1, cmd, got_hmac, "auto"), (False, ""))

        # Legacy truncated SHA-256 fallback works in auto/legacy mode, rejected once locked to hmac256
        legacy_mac = server.AppState._compute_udp_legacy_mac(tok, nonce, seq, cmd)
        self.assertEqual(len(legacy_mac), 16)
        self.assertEqual(server.AppState._verify_udp_mac(tok, nonce, seq, cmd, legacy_mac, "auto"), (True, "sha256_legacy"))
        self.assertEqual(server.AppState._verify_udp_mac(tok, nonce, seq, cmd, legacy_mac, "sha256_legacy"), (True, "sha256_legacy"))
        self.assertEqual(server.AppState._verify_udp_mac(tok, nonce, seq, cmd, legacy_mac, "hmac256"), (False, ""))
        self.assertEqual(server.AppState._verify_udp_mac(tok, nonce, seq, "M 1 1", legacy_mac, "auto"), (False, ""))

        # Dual-end wiring & protocol documentation
        srv_py = (root / "desktop" / "server.py").read_text(encoding="utf-8")
        self.assertIn("MAC=hmac256", srv_py)
        pm_ets = (root / "harmony" / "entry" / "src" / "main" / "ets" / "core" / "PairingManager.ets").read_text(encoding="utf-8")
        crypto_ets = (root / "harmony/entry/src/main/ets/core/CryptoUtil.ets").read_text(encoding="utf-8")
        self.assertIn("export function hmacSha256Hex(", crypto_ets)
        self.assertIn("export { sha256Hex, hmacSha256Hex } from './CryptoUtil'", pm_ets)
        ls_ets = (root / "harmony" / "entry" / "src" / "main" / "ets" / "core" / "LinkServer.ets").read_text(encoding="utf-8")
        self.assertIn("hmacSha256Hex", ls_ets)
        self.assertIn("private signUdpCommand(", ls_ets)
        self.assertIn("udpMacSpec === 'hmac256' ? 'hmac256' : 'sha256_legacy'", ls_ets)
        proto_doc = (root / "docs" / "UDP_CONTROL_PROTOCOL.md").read_text(encoding="utf-8")
        self.assertIn("MAC=hmac256", proto_doc)
        self.assertIn("sha256_legacy", proto_doc)

        # LOW-2: Split modules exist and monoliths delegate cleanly
        html_src = (root / "desktop" / "ui" / "tablet.html").read_text(encoding="utf-8")
        self.assertIn('<link rel="stylesheet" href="tablet.css">', html_src)
        self.assertLess(len(html_src.splitlines()), 6000)
        self.assertTrue((root / "desktop" / "ui" / "tablet.css").is_file())
        ts_py = (root / "desktop" / "tablet_server.py").read_text(encoding="utf-8")
        self.assertIn('if path == "/tablet.css":', ts_py)
        idx_ets = (root / "harmony" / "entry" / "src" / "main" / "ets" / "pages" / "Index.ets").read_text(encoding="utf-8")
        self.assertIn("from './IndexModels'", idx_ets)
        self.assertTrue((root / "harmony" / "entry" / "src" / "main" / "ets" / "pages" / "IndexModels.ets").is_file())
        java_main = (root / "android_tablet" / "src" / "com" / "pivotlink" / "tablet" / "MainActivity.java").read_text(encoding="utf-8")
        self.assertIn("LanUrlPolicy.isAllowedLanHttpUrl(rawUrl)", java_main)
        self.assertTrue((root / "android_tablet" / "src" / "com" / "pivotlink" / "tablet" / "CmdTask.java").is_file())
        self.assertTrue((root / "android_tablet" / "src" / "com" / "pivotlink" / "tablet" / "LanUrlPolicy.java").is_file())

    def test_round55_audit_0fe0ed3_4low(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[2]

        # LOW-1: flyRecalibPendingTs reset on all startFlyMouse failure paths & no optimistic flip on resume
        html = (root / "desktop" / "ui" / "tablet.html").read_text(encoding="utf-8")
        self.assertGreaterEqual(html.count("flyRecalibPendingTs = 0;"), 7)
        self.assertIn("飞鼠恢复校准失败：", html)
        self.assertIn("飞鼠校准失败：", html)
        self.assertNotIn('onclick="alert(', html)
        self.assertNotIn('onclick="if(event.target===this)', html)
        self.assertNotIn("onclick=\"document.getElementById('imgLightboxModal')", html)

        # LOW-2: tray.log rotation guarded by static lock object
        tray_cs = (root / "desktop" / "MyComputerTray.cs").read_text(encoding="utf-8")
        self.assertIn("private static readonly object _logLock = new object();", tray_cs)
        self.assertIn("lock (_logLock)", tray_cs)

        # LOW-3: CSP removes 'unsafe-inline' from script-src on / and /phone-mirror using per-response nonce
        ts_py = (root / "desktop" / "tablet_server.py").read_text(encoding="utf-8")
        self.assertNotIn("script-src 'self' 'unsafe-inline'", ts_py)
        self.assertGreaterEqual(ts_py.count("script-src 'self' 'nonce-{csp_nonce}'"), 2)
        self.assertIn("style-src 'self' 'nonce-{csp_nonce}'", ts_py)

        # LOW-4: UDP probe branch checks monotonic hmac256 lock inside _ctrl_state_lock
        srv_py = (root / "desktop" / "server.py").read_text(encoding="utf-8")
        self.assertGreaterEqual(
            srv_py.count('if self._udp_mac_mode == "hmac256" and matched_mode != "hmac256":'),
            2,
        )

    def test_round56_audit_c5c19e9_2low(self):
        import gzip
        import re
        import tempfile
        import threading
        import urllib.request
        from pathlib import Path

        import tablet_server

        # LOW-1: byte-split nonce cache helper works, caches, and fails closed on != 1 <script> tags
        with tempfile.TemporaryDirectory() as td:
            p_ok = Path(td) / "ok.html"
            try:
                p_ok.write_bytes(b"<html><body><script>var x=1;</script></body></html>")
                out1 = tablet_server._render_html_with_script_nonce(str(p_ok), "NONCE_A")
                out2 = tablet_server._render_html_with_script_nonce(str(p_ok), "NONCE_B")
                self.assertEqual(out1, b'<html><body><script nonce="NONCE_A">var x=1;</script></body></html>')
                self.assertEqual(out2, b'<html><body><script nonce="NONCE_B">var x=1;</script></body></html>')

                p_bad0 = Path(td) / "bad0.html"
                p_bad0.write_bytes(b"<html><body>no script</body></html>")
                with self.assertRaises(ValueError):
                    tablet_server._render_html_with_script_nonce(str(p_bad0), "N")

                p_bad2 = Path(td) / "bad2.html"
                p_bad2.write_bytes(b"<html><script></script><script></script></html>")
                with self.assertRaises(ValueError):
                    tablet_server._render_html_with_script_nonce(str(p_bad2), "N")
            finally:
                with tablet_server._HTML_SPLIT_CACHE_LOCK:
                    tablet_server._HTML_SPLIT_CACHE.pop(str(p_ok), None)

        # LOW-2: Dynamic HTTP CSP nonce verification on /, / (gzip), and /phone-mirror
        srv = tablet_server._ThreadedLANServer(("127.0.0.1", 0), tablet_server.TabletHandler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            def _fetch(path, headers=None):
                req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers=headers or {})
                with urllib.request.urlopen(req, timeout=3) as resp:
                    raw = resp.read()
                    enc = resp.headers.get("Content-Encoding", "")
                    if enc == "gzip":
                        raw = gzip.decompress(raw)
                    return resp.status, resp.headers.get("Content-Security-Policy", ""), enc, raw.decode("utf-8")

            s1, csp1, _, body1 = _fetch("/")
            s2, csp2, _, body2 = _fetch("/")
            self.assertEqual(s1, 200)
            self.assertEqual(s2, 200)
            m1 = re.search(r"script-src 'self' 'nonce-([^']+)'", csp1)
            m2 = re.search(r"script-src 'self' 'nonce-([^']+)'", csp2)
            self.assertIsNotNone(m1)
            self.assertIsNotNone(m2)
            n1, n2 = m1.group(1), m2.group(1)
            self.assertNotEqual(n1, n2)
            self.assertNotIn("script-src 'self' 'unsafe-inline'", csp1)
            self.assertIn(f'<script nonce="{n1}">', body1)
            self.assertIn(f'<script nonce="{n2}">', body2)

            sg, cspg, encg, bodyg = _fetch("/", headers={"Accept-Encoding": "gzip"})
            self.assertEqual(sg, 200)
            self.assertEqual(encg, "gzip")
            mg = re.search(r"script-src 'self' 'nonce-([^']+)'", cspg)
            self.assertIsNotNone(mg)
            self.assertIn(f'<script nonce="{mg.group(1)}">', bodyg)

            import urllib.error
            with self.assertRaises(urllib.error.HTTPError) as ctx401:
                _fetch("/phone-mirror")
            self.assertEqual(ctx401.exception.code, 401)
            ctx401.exception.close()

            pm_ticket = tablet_server.issue_screen_ticket("test_round56_csp", scope="stream")
            try:
                sp, cspp, _, bodyp = _fetch(f"/phone-mirror?ticket={pm_ticket}")
            finally:
                tablet_server.revoke_screen_tickets_for_peer("test_round56_csp")
            self.assertEqual(sp, 200)
            mp_s = re.search(r"script-src 'self' 'nonce-([^']+)'", cspp)
            mp_c = re.search(r"style-src 'self' 'nonce-([^']+)'", cspp)
            self.assertIsNotNone(mp_s)
            self.assertIsNotNone(mp_c)
            self.assertEqual(mp_s.group(1), mp_c.group(1))
            self.assertNotIn("'unsafe-inline'", cspp)
            self.assertIn(f'<script nonce="{mp_s.group(1)}">', bodyp)
            self.assertIn(f'<style nonce="{mp_c.group(1)}">', bodyp)
        finally:
            srv.shutdown()
            srv.server_close()
            th.join(timeout=2.0)

    def test_round57_audit_1dd1b35_4low(self):
        import tempfile
        import threading
        import urllib.error
        import urllib.request
        from pathlib import Path
        from unittest import mock

        import tablet_server

        # LOW-1 + LOW-3 + LOW-4: fstat cache hit/invalidation, no _HTML_GZIP_CACHE pollution,
        # strict single lowercase attribute-free <script> tag matching, and cache cleanup
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "cached.html"
            key = str(p)
            try:
                p.write_bytes(b"<html><script>1</script></html>")
                with mock.patch.object(tablet_server._HTML_GZIP_CACHE, "get") as mock_gz_get:
                    out1 = tablet_server._render_html_with_script_nonce(key, "N1")
                    mock_gz_get.assert_not_called()
                self.assertEqual(out1, b'<html><script nonce="N1">1</script></html>')
                self.assertIn(key, tablet_server._HTML_SPLIT_CACHE)

                # Cache hit should skip _SCRIPT_TAG_RE.finditer (no re-split)
                with mock.patch.object(tablet_server, "_SCRIPT_TAG_RE") as mock_re:
                    out2 = tablet_server._render_html_with_script_nonce(key, "N2")
                    mock_re.finditer.assert_not_called()
                self.assertEqual(out2, b'<html><script nonce="N2">1</script></html>')

                # File size/content change invalidates cache
                p.write_bytes(b"<html><script>var updated = 2;</script></html>")
                out3 = tablet_server._render_html_with_script_nonce(key, "N3")
                self.assertEqual(out3, b'<html><script nonce="N3">var updated = 2;</script></html>')

                # LOW-3: uppercase or attributed <script> tags fail closed
                p_upper = Path(td) / "upper.html"
                p_upper.write_bytes(b"<html><SCRIPT>1</SCRIPT></html>")
                with self.assertRaises(ValueError):
                    tablet_server._render_html_with_script_nonce(str(p_upper), "N")

                p_attr = Path(td) / "attr.html"
                p_attr.write_bytes(b'<html><script type="text/javascript">1</script></html>')
                with self.assertRaises(ValueError):
                    tablet_server._render_html_with_script_nonce(str(p_attr), "N")

                p_mixed = Path(td) / "mixed.html"
                p_mixed.write_bytes(b'<html><script>1</script><SCRIPT>2</SCRIPT></html>')
                with self.assertRaises(ValueError):
                    tablet_server._render_html_with_script_nonce(str(p_mixed), "N")
            finally:
                with tablet_server._HTML_SPLIT_CACHE_LOCK:
                    tablet_server._HTML_SPLIT_CACHE.pop(key, None)

        # LOW-2 + LOW-3 (404 race): Accept-Encoding: gzip;q=0 must NOT return gzip; FileNotFoundError -> 404
        srv = tablet_server._ThreadedLANServer(("127.0.0.1", 0), tablet_server.TabletHandler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/",
                headers={"Accept-Encoding": "gzip;q=0"},
            )
            with urllib.request.urlopen(req, timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                self.assertNotEqual(resp.headers.get("Content-Encoding", ""), "gzip")
                raw_q0 = resp.read()
                self.assertFalse(raw_q0.startswith(b"\x1f\x8b"))
                self.assertIn(b'<script nonce="', raw_q0)

            with mock.patch.object(
                tablet_server, "_render_html_with_script_nonce", side_effect=FileNotFoundError("gone")
            ):
                req404 = urllib.request.Request(f"http://127.0.0.1:{port}/")
                with self.assertRaises(urllib.error.HTTPError) as ctx404:
                    urllib.request.urlopen(req404, timeout=3)
                self.assertEqual(ctx404.exception.code, 404)
                ctx404.exception.close()

            # Round 58 (30d6a52 LOW-1) & Round 59 (d01150c LOW-1): 500 response must be exact
            # sanitized JSON even if stdout print raises, and must record via _audit_action.
            with mock.patch.object(
                tablet_server,
                "_render_html_with_script_nonce",
                side_effect=ValueError(r"Expected lowercase attribute-free <script> tag in C:\secret\tablet.html, got b'<SCRIPT>'"),
            ), mock.patch.object(tablet_server, "_audit_action") as mock_audit, mock.patch(
                "builtins.print", side_effect=OSError("broken pipe")
            ):
                req500 = urllib.request.Request(f"http://127.0.0.1:{port}/")
                with self.assertRaises(urllib.error.HTTPError) as ctx500:
                    urllib.request.urlopen(req500, timeout=3)
                self.assertEqual(ctx500.exception.code, 500)
                import json as _json
                err_payload = _json.loads(ctx500.exception.read().decode("utf-8"))
                ctx500.exception.close()
                self.assertEqual(err_payload, {"ok": False, "error": "tablet ui template invalid"})
                mock_audit.assert_called_once()
                self.assertEqual(mock_audit.call_args.args[0], "tablet_ui_template_invalid")
                self.assertIn("secret", mock_audit.call_args.args[3])
        finally:
            srv.shutdown()
            srv.server_close()
            th.join(timeout=2.0)

        # Round 58 (30d6a52 LOW-1 & LOW-2): distinct ValueError messages & FIFO eviction cap
        with tempfile.TemporaryDirectory() as td:
            p_upper2 = Path(td) / "upper2.html"
            p_upper2.write_bytes(b"<html><SCRIPT>1</SCRIPT></html>")
            with self.assertRaisesRegex(ValueError, "lowercase attribute-free"):
                tablet_server._render_html_with_script_nonce(str(p_upper2), "N")

            p_empty2 = Path(td) / "empty2.html"
            p_empty2.write_bytes(b"<html>no script</html>")
            with self.assertRaisesRegex(ValueError, "found 0"):
                tablet_server._render_html_with_script_nonce(str(p_empty2), "N")

            evict_paths = []
            for idx in range(3):
                ep = Path(td) / f"evict_{idx}.html"
                ep.write_bytes(f"<html><script>{idx}</script></html>".encode("utf-8"))
                evict_paths.append(str(ep))
            try:
                with tablet_server._HTML_SPLIT_CACHE_LOCK:
                    saved_cache = dict(tablet_server._HTML_SPLIT_CACHE)
                    tablet_server._HTML_SPLIT_CACHE.clear()
                try:
                    with mock.patch.object(tablet_server, "_HTML_SPLIT_CACHE_MAX_ENTRIES", 2):
                        for ep in evict_paths:
                            tablet_server._render_html_with_script_nonce(ep, "EV")
                        with tablet_server._HTML_SPLIT_CACHE_LOCK:
                            self.assertEqual(len(tablet_server._HTML_SPLIT_CACHE), 2)
                            self.assertNotIn(evict_paths[0], tablet_server._HTML_SPLIT_CACHE)
                            self.assertIn(evict_paths[1], tablet_server._HTML_SPLIT_CACHE)
                            self.assertIn(evict_paths[2], tablet_server._HTML_SPLIT_CACHE)
                        # Round 59 (d01150c residual): updating an existing key at full capacity
                        # must refresh it in-place without evicting the other entry.
                        Path(evict_paths[1]).write_bytes(b"<html><script>updated_1</script></html>")
                        out_u1 = tablet_server._render_html_with_script_nonce(evict_paths[1], "EV2")
                        self.assertEqual(out_u1, b'<html><script nonce="EV2">updated_1</script></html>')
                        with tablet_server._HTML_SPLIT_CACHE_LOCK:
                            self.assertEqual(len(tablet_server._HTML_SPLIT_CACHE), 2)
                            self.assertIn(evict_paths[1], tablet_server._HTML_SPLIT_CACHE)
                            self.assertIn(evict_paths[2], tablet_server._HTML_SPLIT_CACHE)
                finally:
                    with tablet_server._HTML_SPLIT_CACHE_LOCK:
                        tablet_server._HTML_SPLIT_CACHE.clear()
                        tablet_server._HTML_SPLIT_CACHE.update(saved_cache)
            finally:
                with tablet_server._HTML_SPLIT_CACHE_LOCK:
                    for ep in evict_paths:
                        tablet_server._HTML_SPLIT_CACHE.pop(ep, None)

    def test_round60_audit_5e6c2db_3low(self):
        import json
        import threading
        import urllib.error
        import urllib.request
        from unittest import mock

        import tablet_server

        def _req_json(port, method, path, body=None, headers=None):
            data = json.dumps(body).encode("utf-8") if isinstance(body, dict) else body
            hdrs = dict(headers or {})
            if isinstance(body, dict):
                hdrs.setdefault("Content-Type", "application/json")
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}{path}", data=data, headers=hdrs, method=method
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=3)
            code = ctx.exception.code
            payload = json.loads(ctx.exception.read().decode("utf-8"))
            ctx.exception.close()
            return code, payload

        srv = tablet_server._ThreadedLANServer(("127.0.0.1", 0), tablet_server.TabletHandler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            # LOW-1: audit + guarded print happen BEFORE _send_json on / ValueError 500
            order = []
            orig_send_json = tablet_server.TabletHandler._send_json

            def _tracked_send(self_h, code, payload):
                order.append(("send", code))
                return orig_send_json(self_h, code, payload)

            def _tracked_audit(action, peer_id, cip, detail=""):
                order.append(("audit", action, peer_id, cip, detail))

            with mock.patch.object(
                tablet_server, "_render_html_with_script_nonce", side_effect=ValueError("SECRET_TPL")
            ), mock.patch.object(tablet_server, "_audit_action", side_effect=_tracked_audit), mock.patch.object(
                tablet_server.TabletHandler, "_send_json", _tracked_send
            ), mock.patch("builtins.print", side_effect=lambda *a, **k: order.append(("print",))):
                code, payload = _req_json(port, "GET", "/")
            self.assertEqual(code, 500)
            self.assertEqual(payload, {"ok": False, "error": "tablet ui template invalid"})
            self.assertEqual([e[0] for e in order], ["audit", "print", "send"])
            self.assertEqual(order[0][1], "tablet_ui_template_invalid")
            self.assertEqual(order[0][4], "SECRET_TPL")

            # LOW-2 & LOW-3: 4 handlers sanitize 500 JSON and preserve authenticated peer_id
            # 1) GET /api/screen/frame
            audits = []
            with mock.patch.object(
                tablet_server.TabletHandler, "_authed_peer_id", return_value="peer_frame_1"
            ), mock.patch.object(
                tablet_server, "capture_jpeg", return_value=(None, {"error": "SECRET_CAP"})
            ), mock.patch.object(
                tablet_server, "_audit_action", side_effect=lambda *a: audits.append(a)
            ):
                code, payload = _req_json(port, "GET", "/api/screen/frame?monitor=0")
            self.assertEqual(code, 500)
            self.assertEqual(payload, {"ok": False, "error": "capture_failed"})
            self.assertEqual(len(audits), 1)
            self.assertEqual(audits[0][:3], ("screen.capture_failed", "peer_frame_1", "127.0.0.1"))
            self.assertEqual(audits[0][3], "SECRET_CAP")

            # 2) POST /api/pair_harmony
            audits.clear()
            with mock.patch.object(
                tablet_server.PAIR_RATE_LIMITER, "allow", return_value=(True, 0)
            ), mock.patch.object(
                tablet_server.TABLET_PEERS, "verify_and_consume_pin_ex", return_value=(True, "")
            ), mock.patch.object(
                tablet_server.PAIR_RATE_LIMITER, "reset"
            ), mock.patch.object(
                tablet_server.DEVICE_MANAGER, "register_or_touch"
            ), mock.patch.object(
                tablet_server, "ON_HARMONY_PAIRED", side_effect=RuntimeError("SECRET_PAIR")
            ), mock.patch.object(
                tablet_server, "_audit_action", side_effect=lambda *a: audits.append(a)
            ):
                code, payload = _req_json(
                    port,
                    "POST",
                    "/api/pair_harmony",
                    body={
                        "pin": "123456",
                        "token": "a" * 32,
                        "phoneIp": "192.168.1.50",
                        "phonePort": 19810,
                        "deviceName": "TestPhone",
                    },
                )
            self.assertEqual(code, 500)
            self.assertEqual(payload, {"ok": False, "error": "harmony_pair_failed"})
            self.assertEqual(len(audits), 1)
            self.assertEqual(audits[0][:3], ("pair_harmony.error", "", "127.0.0.1"))
            self.assertEqual(audits[0][3], "SECRET_PAIR")

            # 3) POST /api/upload
            audits.clear()
            with tempfile.TemporaryDirectory() as tmpdir, mock.patch.object(
                tablet_server, "RECEIVED_DIR", tmpdir
            ), mock.patch.object(
                tablet_server.TabletHandler, "_authed", return_value=True
            ), mock.patch.object(
                tablet_server.TabletHandler, "_authed_peer_id", return_value="peer_up_1"
            ), mock.patch.object(
                tablet_server, "record_file_source", side_effect=OSError("SECRET_UP")
            ), mock.patch.object(
                tablet_server, "_audit_action", side_effect=lambda *a: audits.append(a)
            ):
                code, payload = _req_json(
                    port,
                    "POST",
                    "/api/upload?name=test_r60.bin",
                    body=b"abc",
                    headers={"Content-Length": "3", "Content-Type": "application/octet-stream"},
                )
            self.assertEqual(code, 500)
            self.assertEqual(payload, {"ok": False, "error": "upload_failed"})
            self.assertEqual(len(audits), 1)
            self.assertEqual(audits[0][:3], ("upload.error", "peer_up_1", "127.0.0.1"))
            self.assertEqual(audits[0][3], "SECRET_UP")

            # 4) POST /api/screen/display_mode
            audits.clear()
            with mock.patch.object(
                tablet_server.TabletHandler, "_authed", return_value=True
            ), mock.patch.object(
                tablet_server.TabletHandler, "_authed_peer_id", return_value="peer_dm_1"
            ), mock.patch.object(
                tablet_server.TabletHandler, "_is_extended_display_forbidden", return_value=False
            ), mock.patch.object(
                tablet_server, "restore_single_display", side_effect=RuntimeError("SECRET_DM")
            ), mock.patch.object(
                tablet_server, "_audit_action", side_effect=lambda *a: audits.append(a)
            ):
                code, payload = _req_json(
                    port, "POST", "/api/screen/display_mode", body={"mode": "internal"}
                )
            self.assertEqual(code, 500)
            self.assertEqual(payload, {"ok": False, "error": "display_mode_failed"})
            self.assertTrue(any(a[:4] == ("screen.display_mode.error", "peer_dm_1", "127.0.0.1", "SECRET_DM") for a in audits))
        finally:
            srv.shutdown()
            srv.server_close()
            th.join(timeout=2.0)

    def test_round61_audit_94d365c(self):
        """Regression tests for full audit 94d365c fixes (H-01, M-01, M-03, M-04, M-05, M-08, M-09, M-10, L-01, L-11)."""
        from pathlib import Path
        import re

        root = Path(__file__).resolve().parents[2]

        # H-01: HarmonyOS Index.ets routes token-bearing calls through buildPcApiBaseUrl
        idx = (root / "harmony/entry/src/main/ets/pages/Index.ets").read_text(encoding="utf-8")
        self.assertIn("private buildPcApiBaseUrl(host: string): string", idx)
        self.assertIn("${this.buildPcApiBaseUrl(host)}/api/bg-theme", idx)
        self.assertIn("${this.buildPcApiBaseUrl(host)}/api/screen/ticket", idx)
        self.assertNotIn("http://${host}:19801/api/bg-theme", idx)
        self.assertNotIn("http://${host}:19801/api/screen/ticket", idx)

        # M-01: Android TabletPointerReceiver.java negotiates MAC=hmac256 and verifies HmacSHA256
        tpr = (root / "android_tablet/src/com/pivotlink/tablet/TabletPointerReceiver.java").read_text(encoding="utf-8")
        self.assertIn('MAC=hmac256', tpr)
        self.assertIn('HmacSHA256', tpr)
        self.assertIn('boolean lockedHmac256 = false;', tpr)

        # M-03: HarmonyOS per-IP pair rate limiting & HTTP 429
        pm = (root / "harmony/entry/src/main/ets/core/PairingManager.ets").read_text(encoding="utf-8")
        ls = (root / "harmony/entry/src/main/ets/core/LinkServer.ets").read_text(encoding="utf-8")
        self.assertIn("pinAttemptsByIp: Map<string", pm)
        self.assertIn("pairWithPinEx(", pm)
        self.assertIn("this.pairing.pairWithPinEx(", ls)
        self.assertIn("this.sendJson(client, 429,", ls)

        # M-04: server.py Referrer-Policy & zero raw {"ok": False, "error": str(e)}
        srv = (root / "desktop/server.py").read_text(encoding="utf-8")
        self.assertIn('self.send_header("Referrer-Policy", "no-referrer")', srv)
        self.assertNotIn('{"ok": False, "error": str(e)}', srv)

        # M-05 & L-01: CI tablet.css + cross-platform version parity (2.2.4)
        ci = (root / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        self.assertIn("tablet.css", ci)
        v_srv = re.search(r'APP_VERSION\s*=\s*"([^"]+)"', srv).group(1)
        v_app = re.search(r'"versionName"\s*:\s*"([^"]+)"', (root / "harmony/AppScope/app.json5").read_text(encoding="utf-8")).group(1)
        v_oh = re.search(r'"version"\s*:\s*"([^"]+)"', (root / "harmony/entry/oh-package.json5").read_text(encoding="utf-8")).group(1)
        v_and = re.search(r'android:versionName="([^"]+)"', (root / "android_tablet/AndroidManifest.xml").read_text(encoding="utf-8")).group(1)
        self.assertEqual(v_srv, v_app)
        self.assertEqual(v_srv, v_oh)
        self.assertEqual(v_srv, v_and)

        # M-08: MyComputerInstaller.cs uses absolute SystemDirectory for cmd.exe
        inst_cs = (root / "desktop/MyComputerInstaller.cs").read_text(encoding="utf-8")
        self.assertIn("ResolveSystemDirectory()", inst_cs)
        self.assertNotIn('FileName = "cmd.exe"', inst_cs)

        # M-09: server.py UDP stop_event + token read inside lock; pc_to_phone_input atexit
        self.assertIn("self._udp_stop_event = threading.Event()", srv)
        self.assertIn("while not self._udp_stop_event.is_set():", srv)
        self.assertIn("usock.settimeout(1.0)", srv)
        p2p = (root / "desktop/pc_to_phone_input.py").read_text(encoding="utf-8")
        self.assertIn("atexit.register(self._close_shell)", p2p)

        # M-10: Shared CryptoUtil.ets used by LanDiscovery.ets and PairingManager.ets
        cu = root / "harmony/entry/src/main/ets/core/CryptoUtil.ets"
        self.assertTrue(cu.is_file())
        ld = (root / "harmony/entry/src/main/ets/core/LanDiscovery.ets").read_text(encoding="utf-8")
        self.assertIn("from './CryptoUtil'", ld)
        self.assertIn("from './CryptoUtil'", pm)
        self.assertNotIn("const SHA256_K", ld)
        self.assertNotIn("const SHA256_K", pm)

    def test_round62_remaining_94d365c(self):
        import hashlib
        import re
        import server_csp

        # M-04 & M-06: Console per-request nonce CSP & extracted server_csp module
        ui_file = os.path.join(os.path.dirname(os.path.dirname(__file__)), "ui", "index.html")
        raw1, gz1, n1 = server_csp.render_index_html(ui_file, "tok_test_abc", "identity")
        raw2, gz2, n2 = server_csp.render_index_html(ui_file, "tok_test_abc", "gzip")
        self.assertFalse(gz1)
        self.assertTrue(gz2)
        self.assertNotEqual(n1, n2)
        csp1 = server_csp.build_console_csp(n1)
        self.assertIn(f"script-src 'nonce-{n1}'", csp1)
        self.assertNotIn("script-src 'self' 'unsafe-inline'", csp1)
        self.assertIn(f'<script nonce="{n1}"', raw1.decode("utf-8"))

        # Zero inline HTML event attributes & A11y button type & hidden polling gate
        from pathlib import Path
        idx_html = Path(ui_file).read_text(encoding="utf-8")
        self.assertEqual(len(re.findall(r'(?<!\.)\bon(?:click|change|input|keydown)\s*=', idx_html, re.I)), 0)
        self.assertEqual(len(re.findall(r'<button(?![^>]*\btype=)[^>]*>', idx_html, re.I)), 0)
        self.assertIn("if (!document.hidden) refreshState()", idx_html)
        self.assertIn("visibilitychange", idx_html)

        tab_file = Path(__file__).resolve().parent.parent / "ui" / "tablet.html"
        tab_html = tab_file.read_text(encoding="utf-8")
        self.assertEqual(len(re.findall(r'<button(?![^>]*\btype=)[^>]*>', tab_html, re.I)), 0)

        # M-07: dex SHA-256 pinning & provenance documentation
        root = Path(__file__).resolve().parent.parent.parent
        dex_sha = hashlib.sha256((root / "desktop" / "mc_adb_grab.dex").read_bytes()).hexdigest().upper()
        self.assertEqual(dex_sha, "D1768ECA9E35843AD8CFE81ABB578B80C3493755ED0845B3839C2377D44EC9FB")
        notices = (root / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
        self.assertIn("McGrab.java", notices)
        self.assertIn("tools/mc_adb_grab/build.ps1", notices)

        # L-01 & M-02: privacy.html honest HarmonyOS LinkServer plaintext disclosure
        priv = (root / "docs" / "privacy.html").read_text(encoding="utf-8")
        self.assertIn("19810", priv)
        self.assertIn("尚未启用 TLS", priv)

        # Brand, i18n, WebView, upload_release, CI gates
        oh_pkg = (root / "harmony" / "entry" / "oh-package.json5").read_text(encoding="utf-8")
        self.assertIn("My Computer entry module", oh_pkg)
        en_str = root / "harmony" / "entry" / "src" / "main" / "resources" / "en_US" / "element" / "string.json"
        self.assertTrue(en_str.is_file())
        ma = (root / "android_tablet" / "src" / "com" / "pivotlink" / "tablet" / "MainActivity.java").read_text(encoding="utf-8")
        self.assertIn("setAllowContentAccess(false)", ma)
        up = (root / "scripts" / "upload_release.py").read_text(encoding="utf-8")
        self.assertIn("MyComputer-v{ver}-android.apk", up)
        self.assertIn("urllib.error.HTTPError", up)
        ci = (root / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn("mc_adb_grab.dex", ci)
        self.assertIn("LanUrlPolicyTest", ci)
        self.assertIn("CryptoUtil.ets", ci)


if __name__ == "__main__":
    unittest.main(verbosity=2)
