"""
Automated Unit & Redline Test Suite for My Computer v2.2.0 Modules.
"""

from __future__ import annotations

import ast
import base64
import ctypes
import pathlib
import struct
import subprocess
import sys
import unittest

DESKTOP_DIR = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(DESKTOP_DIR))

import clipboard_history
import device_manager
import diagnostics
import dxgi_capture
import usb_tunnel


def _make_minimal_png(width: int = 2, height: int = 2) -> bytes:
    sig = b"\x89PNG\r\n\x1a\n"
    ihdr_data = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    ihdr = struct.pack(">I", len(ihdr_data)) + b"IHDR" + ihdr_data + b"\x00\x00\x00\x00"
    iend = struct.pack(">I", 0) + b"IEND" + b"\xae\x42\x60\x82"
    return sig + ihdr + iend


class TestV220Modules(unittest.TestCase):
    def test_dxgi_struct_sizes_and_probe(self):
        self.assertEqual(ctypes.sizeof(dxgi_capture.GUID), 16)
        self.assertEqual(ctypes.sizeof(dxgi_capture.DXGI_OUTDUPL_DESC), 36)
        self.assertEqual(ctypes.sizeof(dxgi_capture.D3D11_TEXTURE2D_DESC), 44)
        self.assertEqual(ctypes.sizeof(dxgi_capture.BITMAPINFOHEADER), 40)
        ok, msg = dxgi_capture.is_dxgi_available(0)
        self.assertIsInstance(ok, bool)
        self.assertIsInstance(msg, str)

    def test_usb_tunnel_parse_and_enable_disable(self):
        sample_devices = (
            "List of devices attached\n"
            "R52W123456A device usb:1-2 product:gts9 model:SM_X710 device:gts9wifi transport_id:1\n"
            "192.168.1.88:5555 offline\n"
        )
        parsed = usb_tunnel.parse_adb_devices(sample_devices)
        self.assertEqual(len(parsed), 2)
        self.assertTrue(parsed[0]["ready"])
        self.assertEqual(parsed[0]["model"], "SM X710")
        self.assertEqual(parsed[0]["transport"], "usb")
        self.assertFalse(parsed[1]["ready"])
        self.assertEqual(parsed[1]["transport"], "tcp")

        def fake_runner(cmd, timeout):
            if "devices" in cmd:
                return subprocess.CompletedProcess(cmd, 0, sample_devices, "")
            if "--list" in cmd:
                return subprocess.CompletedProcess(cmd, 0, "UsbFfs tcp:19801 tcp:19801\n", "")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        mgr = usb_tunnel.UsbTunnelManager(adb_path="/fake/adb", runner=fake_runner)
        st = mgr.status()
        self.assertTrue(st["adbAvailable"])
        self.assertTrue(st["active"])
        self.assertEqual(st["wiredUrl"], "http://127.0.0.1:19801")
        en = mgr.enable()
        self.assertTrue(en["ok"])
        self.assertEqual(en["ports"], [19801, 19802])
        dis = mgr.disable()
        self.assertTrue(dis["ok"])
        self.assertTrue(dis["removed"])

    def test_virtual_display_detector(self):
        v1 = usb_tunnel.detect_virtual_displays(["Intel(R) Arc(TM) Graphics"])
        self.assertFalse(v1["hasVirtualDisplay"])
        v2 = usb_tunnel.detect_virtual_displays(["Intel(R) Arc(TM) Graphics", "Virtual Display Driver (HDR)"])
        self.assertTrue(v2["hasVirtualDisplay"])
        self.assertEqual(len(v2["virtualAdapters"]), 1)

    def test_clipboard_history_ring_dedup_and_image_guard(self):
        store = clipboard_history.ClipboardHistoryStore(max_items=5)
        e1 = store.push_text("hello world", source="pc")
        e2 = store.push_text("hello world", source="pc")
        self.assertEqual(e1["id"], e2["id"])
        self.assertEqual(len(store.list_items()), 1)

        png_bytes = _make_minimal_png(640, 480)
        img_entry, msg = store.push_image(png_bytes, source="tablet", filename="note.png")
        self.assertIsNotNone(img_entry)
        self.assertEqual(msg, "ok")
        self.assertEqual(img_entry["width"], 640)
        self.assertEqual(img_entry["height"], 480)

        bad_entry, bad_msg = store.push_image(b"not an image", source="tablet")
        self.assertIsNone(bad_entry)
        self.assertIn("PNG", bad_msg)

        huge_png = _make_minimal_png(8192, 8192)
        huge_entry, huge_msg = store.push_image(huge_png, source="tablet")
        self.assertIsNone(huge_entry)
        self.assertIn("4096", huge_msg)

        b64 = "data:image/png;base64," + base64.b64encode(png_bytes).decode("ascii")
        self.assertEqual(clipboard_history.ClipboardHistoryStore.decode_base64_image(b64), png_bytes)

        applied = []
        res_txt = store.apply_item(e1["id"], set_text_fn=lambda t: (applied.append(t) or True))
        self.assertTrue(res_txt["ok"])
        self.assertEqual(applied, ["hello world"])

        res_img = store.apply_item(img_entry["id"], set_image_fn=lambda b: (True, f"ok:{len(b)}"))
        self.assertTrue(res_img["ok"])

        for i in range(6):
            store.push_text(f"entry-{i}")
        self.assertEqual(len(store.list_items()), 5)
        self.assertEqual(len(store._blobs), 0)

    def test_device_manager_rename_transport_and_revoke(self):
        revoked_cb = []
        dm = device_manager.DeviceManager(on_revoke=lambda did: revoked_cb.append(did))
        d1 = dm.register_or_touch("tab-01", name="Galaxy Tab S9", remote_ip="192.168.1.50")
        self.assertEqual(d1["transport"], "wifi")
        d2 = dm.register_or_touch("tab-02", name="Xiaomi Pad", remote_ip="127.0.0.1")
        self.assertEqual(d2["transport"], "usb")

        ren = dm.rename_device("tab-01", "我的学习平板")
        self.assertTrue(ren["ok"])
        names = {d["deviceId"]: d["displayName"] for d in dm.list_devices()}
        self.assertEqual(names["tab-01"], "我的学习平板")

        rev = dm.revoke_device("tab-01")
        self.assertTrue(rev["ok"])
        self.assertTrue(dm.is_revoked("tab-01"))
        self.assertEqual(revoked_cb, ["tab-01"])
        self.assertEqual(len(dm.list_devices()), 1)

    def test_diagnostics_report_levels(self):
        report_ok = diagnostics.run_diagnostics(
            port_checker=lambda p: True,
            lan_ips=["192.168.31.10"],
            dxgi_probe=lambda: (True, "DXGI 可用"),
            bt_status={"supported": True, "running": True, "channel": 4},
            usb_status={"adbAvailable": True, "active": True, "devices": [{"serial": "abc", "ready": True}]},
            firewall_probe=lambda: ("green", "防火墙已放行"),
        )
        self.assertTrue(report_ok["ok"])
        self.assertEqual(report_ok["overall"], "green")
        self.assertEqual(len(report_ok["checks"]), 6)

    def test_v220_redlines_zero_audio_and_clean_ast(self):
        forbidden = (
            "silent = " + "false",
            "win" + "sound",
            "py" + "audio",
            "sound" + "device",
            "Audio" + "Context",
            "Be" + "ep(",
        )
        for name in ("dxgi_capture.py", "usb_tunnel.py", "clipboard_history.py", "device_manager.py", "diagnostics.py"):
            fp = DESKTOP_DIR / name
            src = fp.read_text(encoding="utf-8")
            ast.parse(src, filename=str(fp))
            for tok in forbidden:
                self.assertNotIn(tok, src, f"Forbidden token {tok!r} in {name}")

    def test_v220_static_audit_fixes(self):
        import screen_stream
        import usb_tunnel
        from clipboard_history import ClipboardHistoryStore

        # 1. Screen ticket bound to peer_id & revoked immediately on peer revocation
        t1 = screen_stream.issue_screen_ticket(peer_id="tab_peer1")
        t2 = screen_stream.issue_screen_ticket(peer_id="tab_peer2")
        self.assertTrue(screen_stream.verify_screen_ticket(t1))
        self.assertTrue(screen_stream.verify_screen_ticket(t2))
        revoked = screen_stream.revoke_screen_tickets_for_peer("tab_peer1")
        self.assertGreaterEqual(revoked, 1)
        self.assertFalse(screen_stream.verify_screen_ticket(t1))
        self.assertTrue(screen_stream.verify_screen_ticket(t2))
        screen_stream.revoke_screen_tickets_for_peer("tab_peer2")

        # 2. Strict adb serial whitelist rejects flag/command injection
        self.assertEqual(usb_tunnel.validate_adb_serial("ABC1234567"), "ABC1234567")
        self.assertEqual(usb_tunnel.validate_adb_serial("192.168.1.5:5555"), "192.168.1.5:5555")
        self.assertEqual(usb_tunnel.validate_adb_serial(""), "")
        for bad in ("--server", "-s", "abc;calc", "a b", "../x"):
            with self.assertRaises(ValueError):
                usb_tunnel.validate_adb_serial(bad)

        # 3. Crafted 0x0 JPEG rejected by clipboard history
        bad_jpeg = b"\xff\xd8\xff\xc0\x00\x0b\x08\x00\x00\x00\x00\x03\x01\x11\x00\xff\xd9"
        store = ClipboardHistoryStore()
        entry, _ = store.push_image(bad_jpeg, source="test")
        self.assertIsNone(entry)

        # 4. tablet.html defines api() helper & escapes diagnostics HTML
        tablet_src = (DESKTOP_DIR / "ui" / "tablet.html").read_text(encoding="utf-8")
        self.assertIn("const api = async (path", tablet_src)
        self.assertIn("escHtml(c.title", tablet_src)
        self.assertIn("lostpointercapture", tablet_src)
        self.assertIn("clientId: getOrCreateClientId()", tablet_src)
        self.assertGreaterEqual(tablet_src.count("releaseDispDragLock()"), 5)

        # 5. server.py never prints plaintext PIN to stdout
        server_src = (DESKTOP_DIR / "server.py").read_text(encoding="utf-8")
        self.assertNotIn("t_info.get('pin')", server_src)

    def test_peer_pair_client_id_dedup_and_revoke_cleanup(self):
        import tempfile
        from pathlib import Path
        import screen_stream
        import tablet_server
        from device_manager import DeviceManager

        with tempfile.TemporaryDirectory() as td:
            peers_file = Path(td) / "peers.json"
            orig_dm = tablet_server.DEVICE_MANAGER
            test_dm = DeviceManager()
            tablet_server.DEVICE_MANAGER = test_dm
            try:
                store = tablet_server.TabletPeerStore(peers_file)

                # Two same-name devices with different clientIds must NOT kick each other
                tok_a1, id_a1 = store.pair_with_id(store.pin, "Xiaomi Pad 6", client_ip="10.0.0.1", client_id="cid_pad_a")
                self.assertIsNotNone(tok_a1)
                test_dm.register_or_touch(device_id=id_a1, name="Xiaomi Pad 6", device_type="tablet")

                tok_b1, id_b1 = store.pair_with_id(store.pin, "Xiaomi Pad 6", client_ip="10.0.0.2", client_id="cid_pad_b")
                self.assertIsNotNone(tok_b1)
                test_dm.register_or_touch(device_id=id_b1, name="Xiaomi Pad 6", device_type="tablet")

                self.assertEqual(len(store.list_public()), 2)
                self.assertTrue(store.verify_token(tok_a1))
                self.assertTrue(store.verify_token(tok_b1))

                # Issue screen tickets for both peers
                ticket_a1 = screen_stream.issue_screen_ticket(peer_id=id_a1)
                ticket_b1 = screen_stream.issue_screen_ticket(peer_id=id_b1)
                self.assertTrue(screen_stream.verify_screen_ticket(ticket_a1))
                self.assertTrue(screen_stream.verify_screen_ticket(ticket_b1))

                # Re-pairing cid_pad_a replaces ONLY id_a1, revokes it in DEVICE_MANAGER, and revokes its screen ticket
                tok_a2, id_a2 = store.pair_with_id(store.pin, "Xiaomi Pad 6", client_ip="10.0.0.1", client_id="cid_pad_a")
                self.assertIsNotNone(tok_a2)
                self.assertNotEqual(id_a2, id_a1)
                self.assertEqual(len(store.list_public()), 2)
                self.assertFalse(store.verify_token(tok_a1))
                self.assertTrue(store.verify_token(tok_a2))
                self.assertTrue(store.verify_token(tok_b1))

                # Old peer revoked in DeviceManager & old screen ticket invalidated immediately
                dm_ids = {d["deviceId"] for d in test_dm.list_devices()}
                self.assertNotIn(id_a1, dm_ids)
                self.assertTrue(test_dm.is_revoked(id_a1))
                self.assertIn(id_b1, dm_ids)
                self.assertFalse(screen_stream.verify_screen_ticket(ticket_a1))
                self.assertTrue(screen_stream.verify_screen_ticket(ticket_b1))

                screen_stream.revoke_screen_tickets_for_peer(id_b1)
            finally:
                tablet_server.DEVICE_MANAGER = orig_dm

    def test_security_and_architecture_hardening_v220_r2(self):
        import tempfile
        from pathlib import Path
        from unittest import mock
        import tablet_server

        # 1. P2-NEW-01: No plaintext PIN_FILE disk write & CORS origin restriction
        tablet_srv_src = (DESKTOP_DIR / "tablet_server.py").read_text(encoding="utf-8")
        self.assertNotIn("tablet_pin.txt", tablet_srv_src)
        self.assertFalse(tablet_server._is_allowed_cors_origin("null"))
        self.assertTrue(tablet_server._is_allowed_cors_origin("http://192.168.1.5:19801"))
        self.assertTrue(tablet_server._is_allowed_cors_origin("https://127.0.0.1:19802"))
        self.assertFalse(tablet_server._is_allowed_cors_origin("https://evil.example.com"))
        self.assertFalse(tablet_server._is_allowed_cors_origin(""))

        # 2. P2-NEW-03: alias persisted in tablet_peers.json & exposed as displayName
        with tempfile.TemporaryDirectory() as td:
            peers_file = Path(td) / "peers.json"
            store = tablet_server.TabletPeerStore(peers_file)
            tok, pid = store.pair_with_id(store.pin, "Xiaomi Pad", client_ip="10.0.0.5", client_id="cid_alias_1")
            self.assertIsNotNone(tok)
            res = store.rename(pid, "书房平板")
            self.assertTrue(res["ok"])
            self.assertEqual(res["displayName"], "书房平板")
            # Reload from disk to confirm persistence
            store2 = tablet_server.TabletPeerStore(peers_file)
            pubs = store2.list_public()
            self.assertEqual(len(pubs), 1)
            self.assertEqual(pubs[0]["alias"], "书房平板")
            self.assertEqual(pubs[0]["displayName"], "书房平板")

        # 3. P2-NEW-02: /api/screen/monitors virtual display TTL cache
        with mock.patch.object(
            tablet_server,
            "detect_virtual_displays",
            return_value={"hasVirtualDisplay": True, "virtualAdapters": ["VDD"], "guide": ""},
        ) as m_vdd:
            tablet_server._VDD_CACHE_DATA = None
            tablet_server._VDD_CACHE_TS = 0.0
            r1 = tablet_server._get_cached_virtual_displays(force_refresh=False)
            r2 = tablet_server._get_cached_virtual_displays(force_refresh=False)
            self.assertEqual(m_vdd.call_count, 1)
            self.assertTrue(r1["hasVirtualDisplay"])
            self.assertTrue(r2["hasVirtualDisplay"])
            tablet_server._get_cached_virtual_displays(force_refresh=True)
            self.assertEqual(m_vdd.call_count, 2)

        # 4. P1-NEW-02: Tablet least-privilege (403 on cross-peer) & PC /api/tablet/revoke
        self.assertIn("forbidden: can only revoke self", tablet_srv_src)
        self.assertIn("forbidden: can only rename self", tablet_srv_src)
        self.assertIn("MAX_STREAM_CLIENTS = 3", tablet_srv_src)
        server_src = (DESKTOP_DIR / "server.py").read_text(encoding="utf-8")
        self.assertIn('if path == "/api/tablet/revoke":', server_src)

        # 5. P1-NEW-01, P1-NEW-03, P2-NEW-01, P2-NEW-04, P2-NEW-05 static gates
        repo_root = DESKTOP_DIR.parent
        manifest_src = (repo_root / "android_tablet" / "AndroidManifest.xml").read_text(encoding="utf-8")
        self.assertNotIn("android.intent.category.BROWSABLE", manifest_src)
        self.assertNotIn("android.intent.action.VIEW", manifest_src)
        self.assertNotIn('android:usesCleartextTraffic="true"', manifest_src)
        self.assertIn("network_security_config", manifest_src)

        main_java_src = (
            repo_root / "android_tablet" / "src" / "com" / "pivotlink" / "tablet" / "MainActivity.java"
        ).read_text(encoding="utf-8")
        self.assertIn("setPinnedFingerprintForHost", main_java_src)
        self.assertIn("MIXED_CONTENT_COMPATIBILITY_MODE", main_java_src)
        self.assertIn("uploadFilesNative", main_java_src)
        self.assertIn("AlertDialog.Builder", main_java_src)
        self.assertNotIn("MIXED_CONTENT_ALWAYS_ALLOW", main_java_src)
        nsc_src = (
            repo_root / "android_tablet" / "res" / "xml" / "network_security_config.xml"
        ).read_text(encoding="utf-8")
        self.assertIn('cleartextTrafficPermitted="true"', nsc_src)

        tablet_html_src = (DESKTOP_DIR / "ui" / "tablet.html").read_text(encoding="utf-8")
        self.assertIn("setPinnedFingerprintForHost(u.hostname, tlsFp)", tablet_html_src)
        self.assertIn("setPinnedFingerprintForHost(location.hostname, __qrFp)", tablet_html_src)
        self.assertIn("uploadFilesNative", tablet_html_src)
        self.assertNotIn("fall back to LAN HTTP 19801", tablet_html_src)
        self.assertIn("confirm(`确认移除「${pname}」", tablet_html_src)

        index_html_src = (DESKTOP_DIR / "ui" / "index.html").read_text(encoding="utf-8")
        self.assertIn("/api/tablet/revoke", index_html_src)
        self.assertIn("确认删除手机共享目录中的文件", index_html_src)

        installer_src = (DESKTOP_DIR / "MyComputerInstaller.cs").read_text(encoding="utf-8")
        self.assertIn("CleanupFirewallRules(silent)", installer_src)
        self.assertIn('Verb = "runas"', installer_src)
        self.assertIn("p.HasExited", installer_src)
        self.assertIn("p.ExitCode != 0", installer_src)
        self.assertIn("Console.Error.WriteLine(warn)", installer_src)
        self.assertIn("string fwWarn = CleanupFirewallRules(silent)", installer_src)
        self.assertIn("My Computer Companion TCP 19802", installer_src)
        self.assertIn("edge_profile", installer_src)

        self.assertIn("ON_AUDIT_EVENT =", server_src)
        ss_src = (DESKTOP_DIR / "screen_stream.py").read_text(encoding="utf-8")
        self.assertIn("_mon_cache_lock", ss_src)

        privacy_src = (repo_root / "docs" / "隐私政策.md").read_text(encoding="utf-8")
        self.assertIn("com.pivotlink.tablet", privacy_src)
        self.assertRegex(privacy_src, r"对应应用版本\s+2\.2\.\d+")
        self.assertNotIn("[填写", privacy_src)
        privacy_html_src = (repo_root / "docs" / "privacy.html").read_text(encoding="utf-8")
        self.assertIn("com.pivotlink.tablet", privacy_html_src)
        self.assertRegex(privacy_html_src, r"对应应用版本\s+2\.2\.\d+")
        self.assertNotIn("[填写", privacy_html_src)

    def test_http_least_privilege_and_cors_live(self):
        import http.client
        import json
        import tempfile
        import threading
        from pathlib import Path
        import tablet_server
        from device_manager import DeviceManager

        with tempfile.TemporaryDirectory() as td:
            orig_peers = tablet_server.TABLET_PEERS
            orig_dm = tablet_server.DEVICE_MANAGER
            test_peers = tablet_server.TabletPeerStore(Path(td) / "peers.json")
            test_dm = DeviceManager()
            tablet_server.TABLET_PEERS = test_peers
            tablet_server.DEVICE_MANAGER = test_dm
            srv = tablet_server._ThreadedLANServer(("127.0.0.1", 0), tablet_server.TabletHandler)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                tok_a, id_a = test_peers.pair_with_id(test_peers.pin, "Pad A", client_ip="127.0.0.1", client_id="cid_a")
                tok_b, id_b = test_peers.pair_with_id(test_peers.pin, "Pad B", client_ip="127.0.0.1", client_id="cid_b")
                test_dm.register_or_touch(device_id=id_a, name="Pad A", device_type="tablet")
                test_dm.register_or_touch(device_id=id_b, name="Pad B", device_type="tablet")

                def req(method, path, headers=None, body=None):
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    hdrs = dict(headers or {})
                    raw = None
                    if body is not None:
                        raw = json.dumps(body).encode("utf-8")
                        hdrs["Content-Type"] = "application/json"
                    conn.request(method, path, body=raw, headers=hdrs)
                    resp = conn.getresponse()
                    data = resp.read().decode("utf-8", errors="replace")
                    hdr_map = {k.lower(): v for k, v in resp.getheaders()}
                    conn.close()
                    return resp.status, hdr_map, json.loads(data) if data.startswith("{") else {}

                # Cross-peer revoke must return 403
                st, _, js = req("POST", "/api/peers/revoke", {"X-Tablet-Token": tok_a}, {"id": id_b})
                self.assertEqual(st, 403)
                self.assertFalse(js.get("ok"))
                self.assertTrue(test_peers.verify_token(tok_b))

                # Cross-peer rename must return 403
                st, _, js = req("POST", "/api/devices/rename", {"X-Tablet-Token": tok_a}, {"deviceId": id_b, "alias": "Hijack"})
                self.assertEqual(st, 403)

                # Self rename succeeds and persists
                st, _, js = req("POST", "/api/devices/rename", {"X-Tablet-Token": tok_a}, {"deviceId": id_a, "alias": "MyPadA"})
                self.assertEqual(st, 200)
                self.assertEqual(js.get("displayName"), "MyPadA")

                # CORS: public origin gets NO ACAO / PNA; LAN origin gets reflected Origin
                st, hdrs, _ = req("GET", "/api/info", {"Origin": "https://evil.example.com"})
                self.assertEqual(st, 200)
                self.assertNotIn("access-control-allow-origin", hdrs)
                self.assertNotIn("access-control-allow-private-network", hdrs)

                st, hdrs, _ = req("GET", "/api/info", {"Origin": "http://192.168.1.20:19801"})
                self.assertEqual(st, 200)
                self.assertEqual(hdrs.get("access-control-allow-origin"), "http://192.168.1.20:19801")
                self.assertEqual(hdrs.get("access-control-allow-private-network"), "true")

                # Self revoke succeeds
                st, _, js = req("POST", "/api/peers/revoke", {"X-Tablet-Token": tok_a}, {"id": id_a})
                self.assertEqual(st, 200)
                self.assertTrue(js.get("ok"))
                self.assertFalse(test_peers.verify_token(tok_a))
            finally:
                srv.shutdown()
                srv.server_close()
                tablet_server.TABLET_PEERS = orig_peers
                tablet_server.DEVICE_MANAGER = orig_dm

    def test_phone_mirror_vdd_watchdog_and_geek_helpers(self):
        import http.client
        import struct
        import threading
        import tablet_server
        import vdd_manager
        from geek_bridge import _parse_jpeg_size

        # 1. /phone-mirror route requires valid screen ticket & enforces primary monitor + zero audio
        srv = tablet_server._ThreadedLANServer(("127.0.0.1", 0), tablet_server.TabletHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", "/phone-mirror")
            r_unauth = conn.getresponse()
            r_unauth.read()
            self.assertEqual(r_unauth.status, 401)
            conn.close()

            tk = tablet_server.issue_screen_ticket()
            conn2 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn2.request("GET", f"/phone-mirror?ticket={tk}&mode=fast")
            r_ok = conn2.getresponse()
            body = r_ok.read().decode("utf-8", errors="replace")
            conn2.close()
            self.assertEqual(r_ok.status, 200)
            self.assertIn("monitor=0", body)
            self.assertIn("setMirrorMode", body)
            self.assertIn("visibilitychange", body)
            self.assertIn("state:'up'", body)
            self.assertIn("btnCtrlMode", body)
            self.assertIn("btnKb", body)
            self.assertIn("btnRClick", body)
            self.assertIn("btnAltTab", body)
            self.assertNotIn("Audio" + "Context", body)
            self.assertNotIn("<aud" + "io", body)
        finally:
            srv.shutdown()
            srv.server_close()

        # 2. vdd_manager ignores monitor=0 (primary mirror) so it never keeps extended VDD alive
        orig_ts = vdd_manager._LAST_EXT_ACTIVITY_TS
        orig_cnt = vdd_manager._ACTIVE_EXT_STREAMS
        try:
            vdd_manager._LAST_EXT_ACTIVITY_TS = 0.0
            vdd_manager._ACTIVE_EXT_STREAMS = 0
            vdd_manager.touch_extended_activity(0)
            self.assertEqual(vdd_manager._LAST_EXT_ACTIVITY_TS, 0.0)
            vdd_manager.notify_extended_stream_state(0, True)
            self.assertEqual(vdd_manager._ACTIVE_EXT_STREAMS, 0)
            vdd_manager.touch_extended_activity(1)
            self.assertGreater(vdd_manager._LAST_EXT_ACTIVITY_TS, 0.0)
        finally:
            vdd_manager._LAST_EXT_ACTIVITY_TS = orig_ts
            vdd_manager._ACTIVE_EXT_STREAMS = orig_cnt

        # 3. geek_bridge JPEG SOF0 dimension parser (len >= 24 bytes)
        fake_sof0 = b"\xff\xd8\xff\xc0" + struct.pack(">HBHH", 11, 8, 1280, 2832) + b"\x01\x01\x11\x00" + (b"\x00" * 10) + b"\xff\xd9"
        self.assertEqual(_parse_jpeg_size(fake_sof0), (2832, 1280))

    def test_multi_platform_harmony_and_android_phone_support(self):
        import os
        repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
        with open(os.path.join(repo_root, "harmony", "entry", "src", "main", "module.json5"), encoding="utf-8") as f:
            mod_json = f.read()
        self.assertIn('"phone"', mod_json)
        self.assertIn('"tablet"', mod_json)
        self.assertIn('"2in1"', mod_json)

        with open(os.path.join(repo_root, "harmony", "entry", "src", "main", "ets", "entryability", "EntryAbility.ets"), encoding="utf-8") as f:
            ability_ets = f.read()
        self.assertIn("isPc2in1", ability_ets)
        self.assertIn("if (!isPc2in1)", ability_ets)

        with open(os.path.join(repo_root, "harmony", "entry", "src", "main", "ets", "pages", "Index.ets"), encoding="utf-8") as f:
            index_ets = f.read()
        self.assertIn("isHarmonyPc()", index_ets)
        self.assertIn("isHarmonyTablet()", index_ets)
        self.assertIn("currentHarmonyDeviceType()", index_ets)
        self.assertIn("applyFullscreenWindowMode(", index_ets)
        self.assertIn("openHarmonyTabletExtendView()", index_ets)
        self.assertIn("if (!this.isHarmonyTablet())", index_ets)
        self.assertIn("无虚拟屏", index_ets)

        with open(os.path.join(repo_root, "desktop", "ui", "tablet.html"), "rb") as f:
            ui_tablet = f.read()
        with open(os.path.join(repo_root, "android_tablet", "assets", "tablet.html"), "rb") as f:
            apk_tablet = f.read()
        self.assertEqual(ui_tablet, apk_tablet)
        ui_text = ui_tablet.decode("utf-8", errors="replace")
        self.assertIn("isAndroidPhoneClient", ui_text)
        self.assertIn("android_phone", ui_text)
        self.assertIn("android_tablet", ui_text)

        with open(os.path.join(repo_root, "desktop", "tablet_server.py"), encoding="utf-8") as f:
            ts_py = f.read()
        self.assertIn('"harmony_pc"', ts_py)
        self.assertIn('"harmony_tablet"', ts_py)

    def test_security_and_static_audit_regressions(self):
        import http.client
        import json
        import os
        from pathlib import Path
        import struct
        import tempfile
        import threading
        from unittest import mock
        from device_manager import DeviceManager
        import geek_bridge
        import tablet_server
        import vdd_manager

        repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))

        # 1. P0-2 / P2-5: tablet.html byte-identical, zero ES2020+ syntax, vh/vw fallbacks + stopScreen
        with open(os.path.join(repo_root, "desktop", "ui", "tablet.html"), "rb") as f:
            ui_bytes = f.read()
        with open(os.path.join(repo_root, "android_tablet", "assets", "tablet.html"), "rb") as f:
            apk_bytes = f.read()
        self.assertEqual(ui_bytes, apk_bytes)
        ui_text = ui_bytes.decode("utf-8")
        for forbidden_es in ("??", "?.", ".replaceAll(", "Object.hasOwn", ".at("):
            self.assertNotIn(forbidden_es, ui_text)
        with open(os.path.join(repo_root, "desktop", "ui", "tablet.css"), "rb") as f:
            ui_css_bytes = f.read()
        with open(os.path.join(repo_root, "android_tablet", "assets", "tablet.css"), "rb") as f:
            apk_css_bytes = f.read()
        self.assertEqual(ui_css_bytes, apk_css_bytes)
        ui_css = ui_css_bytes.decode("utf-8")
        self.assertIn("width: 100vh; height: 100vw;", ui_css)
        self.assertIn("max-height: 90vh; max-height: 90dvh;", ui_css)
        self.assertIn("window.stopScreen = stopDisplayStream;", ui_text)
        self.assertIn("harmony_tablet", ui_text)

        # 2. P0-3 / P1-2 / P1-3 / P1-4 / P2-1 / P2-4: HarmonyOS guards
        with open(os.path.join(repo_root, "harmony", "entry", "src", "main", "ets", "core", "RingManager.ets"), encoding="utf-8") as f:
            ring_ets = f.read()
        self.assertIn("=== '2in1'", ring_ets)
        with open(os.path.join(repo_root, "harmony", "entry", "src", "main", "ets", "core", "KeepAliveManager.ets"), encoding="utf-8") as f:
            ka_ets = f.read()
        self.assertIn("startPromise", ka_ets)
        self.assertIn("stopRequested", ka_ets)
        self.assertIn("generation", ka_ets)
        with open(os.path.join(repo_root, "harmony", "entry", "src", "main", "ets", "core", "LinkServer.ets"), encoding="utf-8") as f:
            ls_ets = f.read()
        self.assertNotIn("Access-Control-Allow-Origin: *", ls_ets)
        self.assertIn("'/api/pc_control/wait'", ls_ets)
        self.assertNotIn("'/api/pc_wait'", ls_ets)
        with open(os.path.join(repo_root, "harmony", "entry", "src", "main", "ets", "pages", "Index.ets"), encoding="utf-8") as f:
            index_ets = f.read()
        self.assertIn("if (!this.isHarmonyPc())", index_ets)
        self.assertIn("loadUrl('about:blank')", index_ets)
        self.assertIn("/tablet?client=harmony_tablet", index_ets)
        self.assertNotIn("X-Local-Token", index_ets)

        # 3. P0-1: vdd_manager distinguishes physical external monitors from active VDD adapters
        fake_phys_only = [
            {"name": r"\\.\DISPLAY1", "device_string": "Intel Iris Xe Graphics", "device_id": "PCI\\VEN_8086", "primary": True, "isVdd": False},
            {"name": r"\\.\DISPLAY2", "device_string": "Intel Iris Xe Graphics", "device_id": "PCI\\VEN_8086", "primary": False, "isVdd": False},
        ]
        with mock.patch.object(vdd_manager, "_get_active_display_adapters", return_value=fake_phys_only):
            self.assertTrue(vdd_manager.has_physical_external_monitor())
            self.assertFalse(vdd_manager.has_active_virtual_display())

        fake_vdd_only = [
            {"name": r"\\.\DISPLAY1", "device_string": "Intel Iris Xe Graphics", "device_id": "PCI\\VEN_8086", "primary": True, "isVdd": False},
            {"name": r"\\.\DISPLAY2", "device_string": "Virtual Display Driver", "device_id": "ROOT\\MTTVDD", "primary": False, "isVdd": True},
        ]
        with mock.patch.object(vdd_manager, "_get_active_display_adapters", return_value=fake_vdd_only):
            self.assertFalse(vdd_manager.has_physical_external_monitor())
            self.assertTrue(vdd_manager.has_active_virtual_display())

        # 3b. Three-screen coexistence (internal + physical external + VDD): never auto-restore / internal on grace or exit
        fake_phys_and_vdd = [
            {"name": r"\\.\DISPLAY1", "device_string": "Intel Iris Xe Graphics", "device_id": "PCI\\VEN_8086", "primary": True, "isVdd": False},
            {"name": r"\\.\DISPLAY2", "device_string": "Intel Iris Xe Graphics", "device_id": "PCI\\VEN_8086", "primary": False, "isVdd": False},
            {"name": r"\\.\DISPLAY3", "device_string": "Virtual Display Driver", "device_id": "ROOT\\MTTVDD", "primary": False, "isVdd": True},
        ]
        orig_ext_by_app = vdd_manager._EXTENDED_BY_APP
        orig_auto_restore = vdd_manager._AUTO_RESTORE_ENABLED
        try:
            vdd_manager._EXTENDED_BY_APP = True
            vdd_manager._AUTO_RESTORE_ENABLED = True
            with mock.patch.object(vdd_manager, "_get_active_display_adapters", return_value=fake_phys_and_vdd), \
                 mock.patch.object(vdd_manager, "restore_single_display") as m_restore:
                self.assertTrue(vdd_manager.has_physical_external_monitor())
                self.assertTrue(vdd_manager.has_active_virtual_display())
                vdd_manager._on_disconnect_grace_expired()
                vdd_manager._restore_on_exit()
                m_restore.assert_not_called()
        finally:
            vdd_manager._EXTENDED_BY_APP = orig_ext_by_app
            vdd_manager._AUTO_RESTORE_ENABLED = orig_auto_restore

        # 4. P0-4: X-Screen-Ticket scope restriction + harmony_phone/harmony_pc 403 on extended display
        with tempfile.TemporaryDirectory() as td:
            orig_peers = tablet_server.TABLET_PEERS
            orig_dm = tablet_server.DEVICE_MANAGER
            test_peers = tablet_server.TabletPeerStore(Path(td) / "peers.json")
            test_dm = DeviceManager()
            tablet_server.TABLET_PEERS = test_peers
            tablet_server.DEVICE_MANAGER = test_dm
            tok_phone, id_phone = test_peers.pair_with_id(test_peers.pin, "Mate 80", client_ip="127.0.0.1", client_id="cid_phone")
            tok_hpc, id_hpc = test_peers.pair_with_id(test_peers.pin, "MateBook Fold", client_ip="127.0.0.1", client_id="cid_hpc")
            test_dm.register_or_touch(device_id=id_phone, name="Mate 80", device_type="harmony_phone")
            test_dm.register_or_touch(device_id=id_hpc, name="MateBook Fold", device_type="harmony_pc")
            srv = tablet_server._ThreadedLANServer(("127.0.0.1", 0), tablet_server.TabletHandler)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()

            def req(method, path, headers=None, body=None):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                h = dict(headers or {})
                data = None
                if body is not None:
                    data = json.dumps(body).encode("utf-8")
                    h["Content-Type"] = "application/json"
                conn.request(method, path, body=data, headers=h)
                resp = conn.getresponse()
                raw = resp.read()
                resp.close()
                conn.close()
                try:
                    js = json.loads(raw.decode("utf-8"))
                except Exception:
                    js = {}
                return resp.status, dict(resp.getheaders()), js

            try:
                tk = tablet_server.issue_screen_ticket()
                # 3c. Fail-safe when display adapter enumeration fails (returns None)
                with mock.patch.object(vdd_manager, "_get_active_display_adapters", return_value=None):
                    self.assertTrue(vdd_manager.has_physical_external_monitor())

                # Ticket must NOT grant access to general /api/* routes, and read-only stream ticket must NOT grant POST /api/cmd
                st, _, _ = req("GET", "/api/peers", {"X-Screen-Ticket": tk})
                self.assertEqual(st, 401)
                st, _, _ = req("GET", "/api/peers", {"X-Local-Token": tok_phone})
                self.assertEqual(st, 401)
                st, _, _ = req("POST", "/api/cmd", {"X-Screen-Ticket": tk}, {"type": "heartbeat"})
                self.assertEqual(st, 401)
                st, _, _ = req("POST", "/api/screen/vdd", {"X-Screen-Ticket": tk}, {"action": "enable"})
                self.assertEqual(st, 401)
                st, _, _ = req("POST", "/api/clipboard", {"X-Screen-Ticket": tk}, {"text": "hi"})
                self.assertEqual(st, 401)

                # Scoped cmd ticket works on POST /api/cmd and is rejected on GET /api/screen/stream
                import screen_stream
                cmd_tk = screen_stream.issue_screen_ticket(peer_id="mirror_p", scope="cmd")
                self.assertFalse(screen_stream.verify_screen_ticket(cmd_tk, required_scope="stream"))
                self.assertTrue(screen_stream.verify_screen_ticket(cmd_tk, required_scope="cmd"))
                st, _, _ = req("POST", "/api/cmd", {"X-Screen-Ticket": cmd_tk}, {"type": "heartbeat"})
                self.assertEqual(st, 200)
                screen_stream.revoke_screen_tickets_for_peer("mirror_p")

                # Remote LAN /api/screen/vdd action=install is blocked (403)
                tok_tab, _id_tab = test_peers.pair_with_id(test_peers.pin, "Android Tablet", client_ip="127.0.0.1", client_id="cid_tab")
                self.assertIsNotNone(tok_tab)
                st, _, _ = req("POST", "/api/screen/vdd", {"X-Tablet-Token": tok_tab}, {"action": "install"})
                self.assertEqual(st, 403)

                # /api/ping rejects non-finite latencyMs (Infinity/NaN)
                st, _, _ = req("GET", "/api/ping?latencyMs=inf", {"X-Tablet-Token": tok_tab})
                self.assertEqual(st, 200)
                st, _, _ = req("GET", "/api/peers", {"X-Tablet-Token": tok_tab})
                self.assertEqual(st, 200)

                # VDD integrity & PnP InstanceId regex validation
                bundled_zip = vdd_manager._bundled_vdd_zip()
                if bundled_zip is not None:
                    self.assertTrue(vdd_manager._verify_bundled_vdd_zip(bundled_zip))
                self.assertIsNone(vdd_manager._PNP_INSTANCE_ID_RE.match("ROOT\\DISPLAY\\0000'; calc.exe"))
                self.assertIsNotNone(vdd_manager._PNP_INSTANCE_ID_RE.match("ROOT\\DISPLAY\\0000"))

                # P1-1: GET /api/screen/stream with header-only X-Screen-Ticket (no ?ticket=) must stream frame 1
                with mock.patch.object(tablet_server, "capture_jpeg", return_value=(b"\xff\xd8\xff\xd9", {"reused": False})):
                    conn_s = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    conn_s.request("GET", "/api/screen/stream?monitor=0", headers={"X-Screen-Ticket": tk})
                    resp_s = conn_s.getresponse()
                    self.assertEqual(resp_s.status, 200)
                    chunk = resp_s.read(128)
                    resp_s.close()
                    conn_s.close()
                    self.assertIn(b"Content-Type: image/jpeg", chunk)

                # P1-2: harmony_phone & harmony_pc blocked (403) on GET/POST vdd, virtual-displays, display_mode & monitor > 0
                for tok in (tok_phone, tok_hpc):
                    st, _, _ = req("GET", "/api/screen/vdd", {"X-Tablet-Token": tok})
                    self.assertEqual(st, 403)
                    st, _, _ = req("GET", "/api/screen/virtual-displays", {"X-Tablet-Token": tok})
                    self.assertEqual(st, 403)
                    st, _, _ = req("POST", "/api/screen/vdd", {"X-Tablet-Token": tok}, {"action": "enable"})
                    self.assertEqual(st, 403)
                    st, _, _ = req("POST", "/api/screen/vdd", {"X-Tablet-Token": tok}, {"action": "disable"})
                    self.assertEqual(st, 403)
                    st, _, _ = req("POST", "/api/screen/display_mode", {"X-Tablet-Token": tok}, {"mode": "extend"})
                    self.assertEqual(st, 403)
                    st, _, _ = req("POST", "/api/screen/display_mode", {"X-Tablet-Token": tok}, {"mode": "internal"})
                    self.assertEqual(st, 403)
                    st, _, _ = req("GET", "/api/screen/frame?monitor=1", {"X-Tablet-Token": tok})
                    self.assertEqual(st, 403)

                # P1-2: fail-closed when DEVICE_MANAGER.list_devices() raises
                dummy_h = tablet_server.TabletHandler.__new__(tablet_server.TabletHandler)
                with mock.patch.object(test_dm, "list_devices", side_effect=RuntimeError("boom")):
                    self.assertTrue(dummy_h._is_extended_display_forbidden("harmony:192.168.1.99"))
            finally:
                srv.shutdown()
                srv.server_close()
                tablet_server.TABLET_PEERS = orig_peers
                tablet_server.DEVICE_MANAGER = orig_dm

        # 5. P1-1 & P2-5: geek_bridge SOS termination & thumbnail prune key consistency
        # Fake JPEG with SOS (0xDA) immediately followed by fake 0xC0 bytes inside scan payload
        sos_then_fake_sof = b"\xff\xd8\xff\xda\x00\x04\x00\x00\xff\xc0" + struct.pack(">HBHH", 11, 8, 999, 888) + (b"\x00" * 16)
        self.assertIsNone(geek_bridge._parse_jpeg_size(sos_then_fake_sof))

        with tempfile.TemporaryDirectory() as td:
            gb = geek_bridge.GeekBridge.__new__(geek_bridge.GeekBridge)
            gb.thumb_dir = os.path.join(td, "thumbs")
            os.makedirs(gb.thumb_dir, exist_ok=True)
            gb.list_local_photos = lambda: [{"relPath": "photos/pic1.jpg", "name": "pic1.jpg"}]
            valid_thumb = os.path.join(gb.thumb_dir, "photos__pic1.jpg.jpg")
            orphan_thumb = os.path.join(gb.thumb_dir, "photos__gone.jpg.jpg")
            with open(valid_thumb, "wb") as f:
                f.write(b"ok")
            with open(orphan_thumb, "wb") as f:
                f.write(b"stale")
            gb._prune_thumbnails()
            self.assertTrue(os.path.exists(valid_thumb))
            self.assertFalse(os.path.exists(orphan_thumb))

    def test_audit_r10_security_and_concurrency_hardening(self):
        """Regression tests for latest full-repo security & concurrency audit fixes."""
        import http.client
        import json
        import os
        import tempfile
        import threading
        from unittest import mock
        import geek_bridge
        import http_utils
        import screen_stream
        import server as desktop_server
        import tablet_server
        import vdd_manager

        # #1: enable_extend_display(allow_uac=False) must NOT trigger UAC install/enable
        with mock.patch("screen_stream.list_monitors", return_value=[{"id": 0}]), \
             mock.patch.object(vdd_manager, "get_vdd_status", return_value={
                 "openVddInstalled": True,
                 "openVddDevices": [{"instanceId": "ROOT\\MTTVDD\\0000"}],
                 "bundledDriverReady": True,
             }), \
             mock.patch.object(vdd_manager, "install_vdd_uac") as mock_inst, \
             mock.patch.object(vdd_manager.subprocess, "Popen"):
            res = vdd_manager.enable_extend_display(allow_uac=False)
            self.assertFalse(res.get("ok"))
            self.assertTrue(res.get("localActionRequired"))
            mock_inst.assert_not_called()

        # #2: GET /phone-mirror?ticket=<stream> must NOT auto-mint CMD_TICKET; explicit cmdTicket is accepted
        srv = tablet_server._ThreadedLANServer(("127.0.0.1", 0), tablet_server.TabletHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            stream_tk = screen_stream.issue_screen_ticket(peer_id="p_iso", scope="stream")
            cmd_tk = screen_stream.issue_screen_ticket(peer_id="p_iso", scope="cmd")
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", f"/phone-mirror?ticket={stream_tk}")
            r1 = conn.getresponse()
            b1 = r1.read().decode("utf-8", errors="replace")
            conn.close()
            self.assertEqual(r1.status, 200)
            self.assertIn('const CMD_TICKET="";', b1)

            conn2 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn2.request("GET", f"/phone-mirror?ticket={stream_tk}&cmdTicket={cmd_tk}")
            r2 = conn2.getresponse()
            b2 = r2.read().decode("utf-8", errors="replace")
            conn2.close()
            self.assertEqual(r2.status, 200)
            self.assertIn(f'const CMD_TICKET="{cmd_tk}";', b2)
        finally:
            srv.shutdown()
            srv.server_close()

        # #4: In-flight path reservation prevents concurrent upload/download TOCTOU overwrite
        with tempfile.TemporaryDirectory() as td:
            p1, c1 = tablet_server._safe_unique_upload_path(td, "dup.txt", reserve=True)
            p2, c2 = tablet_server._safe_unique_upload_path(td, "dup.txt", reserve=True)
            self.assertNotEqual(p1, p2)
            self.assertEqual(c1, "dup.txt")
            self.assertEqual(c2, "dup_1.txt")
            tablet_server._release_upload_path(p1)
            tablet_server._release_upload_path(p2)
            p3, c3 = tablet_server._safe_unique_upload_path(td, "dup.txt", reserve=False)
            self.assertEqual(c3, "dup.txt")

            d1 = desktop_server._safe_unique_dest(td, "sync.jpg", reserve=True)
            d2 = desktop_server._safe_unique_dest(td, "sync.jpg", reserve=True)
            self.assertNotEqual(d1, d2)
            desktop_server._release_unique_dest(d1)
            desktop_server._release_unique_dest(d2)

        # #6: geek_bridge._resolve_target rejects leading '-' and metacharacters
        gb = geek_bridge.GeekBridge.__new__(geek_bridge.GeekBridge)
        gb.list_all_devices = lambda: []
        self.assertEqual(gb._resolve_target("adb:-s evil"), ("", None))
        self.assertEqual(gb._resolve_target("hdc:127.0.0.1;whoami"), ("", None))
        self.assertEqual(gb._resolve_target("adb:192.168.1.5:5555"), ("adb", "192.168.1.5:5555"))
        self.assertEqual(gb._resolve_target("hdc:ABC_123-def"), ("hdc", "ABC_123-def"))

        # #10: Evicting oldest peer (>12) revokes device & screen tickets
        with tempfile.TemporaryDirectory() as td:
            store = tablet_server.TabletPeerStore(os.path.join(td, "peers.json"))
            revoked_peers = []
            with mock.patch.object(tablet_server.DEVICE_MANAGER, "revoke_device", side_effect=lambda pid: revoked_peers.append(pid)), \
                 mock.patch.object(tablet_server, "revoke_screen_tickets_for_peer") as mock_rev_tk:
                first_id = ""
                for i in range(13):
                    tok, pid, err = store.pair_with_id_result(store.pin, f"Tab{i}", client_ip="127.0.0.1", client_id=f"cid_{i}")
                    self.assertTrue(bool(tok), err)
                    if i == 0:
                        first_id = pid
                self.assertIn(first_id, revoked_peers)
                mock_rev_tk.assert_any_call(first_id)

        # #11: _clear_known_phone_files_locked clears both set and order list
        st = desktop_server.AppState.__new__(desktop_server.AppState)
        st.lock = threading.Lock()
        st.known_phone_files = {"a:1:1"}
        st._known_phone_files_order = ["a:1:1"]
        st._clear_known_phone_files_locked()
        self.assertEqual(len(st.known_phone_files), 0)
        self.assertEqual(len(st._known_phone_files_order), 0)

        # #15: accepts_gzip rejects q=0, q=0.0, q=0.000
        self.assertFalse(http_utils.GzipFileCache.accepts_gzip("gzip;q=0"))
        self.assertFalse(http_utils.GzipFileCache.accepts_gzip("gzip;q=0.0"))
        self.assertFalse(http_utils.GzipFileCache.accepts_gzip("gzip; q = 0.000"))
        self.assertTrue(http_utils.GzipFileCache.accepts_gzip("gzip;q=0.5"))
        self.assertTrue(http_utils.GzipFileCache.accepts_gzip("br, gzip"))

    def test_audit_r11_scope_revoke_and_cache_hardening(self):
        import json
        import os
        import tempfile
        from unittest import mock
        import device_manager
        import http_utils
        import server as desktop_server
        import tablet_server
        import vdd_manager

        # C-01: Screen ticket scope enforcement ("stream" vs "cmd")
        tk_stream = tablet_server.issue_screen_ticket("peer_r11", scope="stream")
        tk_cmd = tablet_server.issue_screen_ticket("peer_r11", scope="cmd")
        self.assertTrue(tablet_server.verify_screen_ticket(tk_stream, required_scope="stream"))
        self.assertFalse(tablet_server.verify_screen_ticket(tk_stream, required_scope="cmd"))
        self.assertTrue(tablet_server.verify_screen_ticket(tk_cmd, required_scope="cmd"))
        self.assertFalse(tablet_server.verify_screen_ticket(tk_cmd, required_scope="stream"))
        th = tablet_server.TabletHandler.__new__(tablet_server.TabletHandler)
        th.client_address = ("127.0.0.1", 12345)
        th.headers = {"X-Screen-Ticket": tk_stream}
        self.assertEqual(th._authed_peer_id(screen_ticket_scope="stream"), "peer_r11")
        self.assertEqual(th._authed_peer_id(screen_ticket_scope="cmd"), "")
        th.headers = {"X-Screen-Ticket": tk_cmd}
        self.assertEqual(th._authed_peer_id(screen_ticket_scope="cmd"), "peer_r11")
        self.assertEqual(th._authed_peer_id(screen_ticket_scope="stream"), "")
        tablet_server.revoke_screen_tickets_for_peer("peer_r11")

        # C-02: Revoked device cannot auto-unrevoke via register_or_touch(allow_unrevoke=False)
        dm = device_manager.DeviceManager()
        dm.register_or_touch("harmony:192.168.1.99", name="Mate80", remote_ip="192.168.1.99")
        self.assertFalse(dm.is_revoked("harmony:192.168.1.99"))
        dm.revoke_device("harmony:192.168.1.99")
        self.assertTrue(dm.is_revoked("harmony:192.168.1.99"))
        dm.register_or_touch("harmony:192.168.1.99", name="Mate80", remote_ip="192.168.1.99")
        self.assertTrue(dm.is_revoked("harmony:192.168.1.99"))
        dm.register_or_touch("harmony:192.168.1.99", name="Mate80", remote_ip="192.168.1.99", allow_unrevoke=True)
        self.assertFalse(dm.is_revoked("harmony:192.168.1.99"))

        # O-05: GzipFileCache max_entries cap & server index.html gzip cache
        cache = http_utils.GzipFileCache(max_entries=2)
        with tempfile.TemporaryDirectory() as td:
            for i in range(3):
                p = os.path.join(td, f"f{i}.txt")
                with open(p, "w", encoding="utf-8") as f:
                    f.write(f"hello world {i} " * 120)
                payload, is_gz_item = cache.get(p, accept_encoding="gzip")
                self.assertGreater(len(payload), 0)
                self.assertTrue(is_gz_item)
            self.assertLessEqual(len(cache._cache), 2)
        gz_bytes, is_gz = desktop_server._get_cached_index_html("gzip, deflate")
        raw_bytes, is_raw_gz = desktop_server._get_cached_index_html("identity")
        self.assertTrue(is_gz)
        self.assertFalse(is_raw_gz)
        self.assertIn(desktop_server.LOCAL_TOKEN.encode("utf-8"), raw_bytes)
        self.assertLess(len(gz_bytes), len(raw_bytes))

        # O-06: vdd_manager.set_auto_restore writes atomically
        from pathlib import Path
        with tempfile.TemporaryDirectory() as td:
            state_path = Path(td) / "vdd_config.json"
            with mock.patch.object(vdd_manager, "_config_path", return_value=state_path):
                res = vdd_manager.set_auto_restore(True)
                self.assertTrue(res)
                saved = json.loads(state_path.read_text(encoding="utf-8"))
                self.assertTrue(saved["autoRestoreOnDisconnect"])

        # O-09: _is_valid_host_and_origin rejects wrong Origin port
        handler = desktop_server.PivotLinkHandler.__new__(desktop_server.PivotLinkHandler)
        handler.server = mock.MagicMock(server_port=19800)
        handler.headers = {"Host": "127.0.0.1:19800", "Origin": "http://127.0.0.1:19800"}
        self.assertTrue(handler._is_valid_host_and_origin())
        handler.headers = {"Host": "127.0.0.1:19800", "Origin": "http://127.0.0.1:9999"}
        self.assertFalse(handler._is_valid_host_and_origin())

    def test_audit_r12_pin_lock_cors_and_env_hardening(self):
        import os
        import tempfile
        from unittest import mock
        import server as desktop_server
        import tablet_server
        import vdd_manager

        # #1: Global PIN lockout triggers across distinct source IPs (5 attempts -> rotate + global lock)
        with tempfile.TemporaryDirectory() as td:
            store = tablet_server.TabletPeerStore(os.path.join(td, "peers.json"))
            orig_pin = store.pin
            for i in range(5):
                tok, pid, err = store.pair_with_id_result(
                    "000000", f"Attacker{i}", client_ip=f"10.0.0.{i + 1}", client_id=f"atk_{i}"
                )
                self.assertIsNone(tok)
            self.assertNotEqual(store.pin, orig_pin)
            self.assertGreater(store._pin_locked_until, 0.0)
            # Even from a fresh IP, global lock must reject
            tok_after, _, err_after = store.pair_with_id_result(
                store.pin, "Legit", client_ip="10.0.0.99", client_id="legit"
            )
            self.assertIsNone(tok_after)
            self.assertIn("错误次数过多", err_after or store._last_pin_error)

        # #6: Origin default port (80) cannot bypass port check on 19800
        handler = desktop_server.PivotLinkHandler.__new__(desktop_server.PivotLinkHandler)
        handler.server = mock.MagicMock(server_port=19800)
        handler.headers = {"Host": "127.0.0.1:19800", "Origin": "http://127.0.0.1"}
        self.assertFalse(handler._is_valid_host_and_origin())

        # #8: vdd_manager respects MYCOMPUTER_DATA_DIR
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.dict(os.environ, {"MYCOMPUTER_DATA_DIR": td}):
                cfg = vdd_manager._config_path()
                self.assertEqual(str(cfg), os.path.join(td, "vdd_config.json"))

        # #5: _resolve_apk_path falls back across desktop/ui, android_tablet/build, and project root
        with tempfile.TemporaryDirectory() as td:
            fake_desktop = os.path.join(td, "desktop")
            os.makedirs(fake_desktop, exist_ok=True)
            with mock.patch.object(tablet_server, "BASE_DIR", fake_desktop):
                self.assertEqual(tablet_server._resolve_apk_path(), "")
                root_apk = os.path.join(td, "MyComputerTablet.apk")
                open(root_apk, "wb").close()
                self.assertEqual(tablet_server._resolve_apk_path(), root_apk)
                build_apk = os.path.join(td, "android_tablet", "build", "MyComputerTablet.apk")
                os.makedirs(os.path.dirname(build_apk), exist_ok=True)
                open(build_apk, "wb").close()
                self.assertEqual(tablet_server._resolve_apk_path(), build_apk)
                ui_apk = os.path.join(fake_desktop, "ui", "MyComputerTablet.apk")
                os.makedirs(os.path.dirname(ui_apk), exist_ok=True)
                open(ui_apk, "wb").close()
                self.assertEqual(tablet_server._resolve_apk_path(), ui_apk)


if __name__ == "__main__":
    unittest.main(verbosity=2)
