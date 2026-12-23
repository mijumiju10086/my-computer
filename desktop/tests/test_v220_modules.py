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


if __name__ == "__main__":
    unittest.main(verbosity=2)
