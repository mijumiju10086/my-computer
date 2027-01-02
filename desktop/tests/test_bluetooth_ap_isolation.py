import json
import os
import sys
import unittest
from unittest import mock

DESKTOP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
REPO_ROOT = os.path.abspath(os.path.join(DESKTOP_DIR, ".."))
if DESKTOP_DIR not in sys.path:
    sys.path.insert(0, DESKTOP_DIR)


class _MockBtSock:
    def __init__(self, chunks):
        self._chunks = list(chunks)
        self.sent = []
        self.closed = False

    def settimeout(self, _t):
        pass

    def recv(self, _n):
        if not self._chunks:
            return b""
        return self._chunks.pop(0)

    def sendall(self, data):
        self.sent.append(data)

    def close(self):
        self.closed = True


class BluetoothApIsolationTests(unittest.TestCase):
    def test_bt_bridge_batch_cmds_and_authed_broadcast(self) -> None:
        import bt_bridge

        valid_tokens = {"tok_bt_1"}
        clips = []
        executed = []
        srv = bt_bridge.BluetoothSppServer(
            verify_token=lambda t: t in valid_tokens,
            on_clipboard=lambda txt: clips.append(txt),
        )
        srv._running = True

        # 1. Batch cmds + clipboard incoming
        batch_msg = json.dumps({
            "token": "tok_bt_1",
            "type": "cmds",
            "cmds": [
                {"type": "move", "dx": 5, "dy": -3},
                {"type": "click", "button": "left"},
            ],
        }).encode("utf-8") + b"\n"
        clip_msg = json.dumps({
            "token": "tok_bt_1",
            "type": "clipboard",
            "text": "campus-bt-clip",
        }).encode("utf-8") + b"\n"
        bad_batch = json.dumps({
            "token": "tok_bt_1",
            "type": "cmds",
            "cmds": [],
        }).encode("utf-8") + b"\n"

        sock = _MockBtSock([batch_msg, clip_msg, bad_batch])
        with mock.patch.object(bt_bridge, "execute_pc_command", side_effect=lambda c: executed.append(c) or True), \
             mock.patch.object(bt_bridge, "set_clipboard_text", return_value=True):
            srv._handle_client(sock, "AA:BB:CC:DD:EE:FF")

        self.assertEqual(len(executed), 2)
        self.assertEqual(executed[0]["type"], "move")
        self.assertEqual(executed[1]["type"], "click")
        self.assertEqual(clips, ["campus-bt-clip"])
        replies = [json.loads(b.decode("utf-8")) for b in sock.sent]
        self.assertTrue(replies[0]["ok"])
        self.assertTrue(replies[1]["ok"])
        self.assertFalse(replies[2]["ok"])
        self.assertEqual(replies[2]["error"], "invalid_cmds")
        # After disconnect, authed count must drop back to 0
        self.assertEqual(srv.authenticated_client_count(), 0)
        self.assertEqual(srv.status()["authenticatedClients"], 0)

        # 2. broadcast_clipboard sends clipboard_push only to authenticated sockets
        live_sock = _MockBtSock([])
        with srv._lock:
            srv._authed_socks.add(live_sock)
        self.assertEqual(srv.authenticated_client_count(), 1)
        sent = srv.broadcast_clipboard("pc-copied-text")
        self.assertEqual(sent, 1)
        self.assertEqual(len(live_sock.sent), 1)
        pushed = json.loads(live_sock.sent[0].decode("utf-8"))
        self.assertEqual(pushed, {"type": "clipboard_push", "text": "pc-copied-text"})

        srv.stop()
        self.assertEqual(srv.authenticated_client_count(), 0)
        self.assertEqual(srv.broadcast_clipboard("after-stop"), 0)

    def test_desktop_server_and_ui_distinguish_bt_mode(self) -> None:
        with open(os.path.join(DESKTOP_DIR, "server.py"), "r", encoding="utf-8") as f:
            srv_src = f.read()
        self.assertIn('STATE.ctrl_transport == "offline" and BT_SERVER and BT_SERVER.authenticated_client_count() > 0', srv_src)
        self.assertIn("BT_SERVER.broadcast_clipboard(cur)", srv_src)
        self.assertIn("def _on_bt_clipboard(txt: str)", srv_src)

        with open(os.path.join(DESKTOP_DIR, "ui", "index.html"), "r", encoding="utf-8") as f:
            idx_html = f.read()
        self.assertIn("bluetooth: '蓝牙无网直连（键鼠/剪贴板）'", idx_html)
        self.assertIn("const btOnly = onlineTotal === 0 && btClients > 0;", idx_html)
        self.assertIn("蓝牙直连不支持文件传输", idx_html)

    def test_harmony_bluetooth_command_and_clipboard_routing(self) -> None:
        bt_path = os.path.join(REPO_ROOT, "harmony", "entry", "src", "main", "ets", "core", "BtSppClient.ets")
        ls_path = os.path.join(REPO_ROOT, "harmony", "entry", "src", "main", "ets", "core", "LinkServer.ets")
        idx_path = os.path.join(REPO_ROOT, "harmony", "entry", "src", "main", "ets", "pages", "Index.ets")

        with open(bt_path, "r", encoding="utf-8") as f:
            bt_ets = f.read()
        with open(ls_path, "r", encoding="utf-8") as f:
            ls_ets = f.read()
        with open(idx_path, "r", encoding="utf-8") as f:
            idx_ets = f.read()

        self.assertIn("public setOnDisconnect(", bt_ets)
        self.assertIn("public requestClipboard(", bt_ets)
        self.assertIn("public setBtCommandSender(", ls_ets)
        self.assertIn("if (this.btCmdSender !== null && this.btCmdSender(cmdJson))", ls_ets)
        self.assertIn("this.server.setBtCommandSender(", idx_ets)
        self.assertIn("private isPcControlReady(): boolean", idx_ets)
        self.assertIn("private applyIncomingBtClipboard(txt: string): void", idx_ets)
        self.assertIn("private pullPcClipboardOverBt(): void", idx_ets)
        self.assertIn("this.btClient.sendClipboard(curTok, txt)", idx_ets)
        self.assertIn("mtype === 'clipboard_push'", idx_ets)

    def test_android_tablet_html_and_java_bt_ap_isolation(self) -> None:
        th_path = os.path.join(DESKTOP_DIR, "ui", "tablet.html")
        ma_path = os.path.join(REPO_ROOT, "android_tablet", "src", "com", "pivotlink", "tablet", "MainActivity.java")
        with open(th_path, "r", encoding="utf-8") as f:
            th = f.read()
        with open(ma_path, "r", encoding="utf-8") as f:
            ma = f.read()

        # Stale serverBase bug must be gone; lanConnected + isBtOnlyMode must govern BT mode
        self.assertNotIn("btSppConnected && !cleanBase(serverBase)", th)
        self.assertIn("let lanConnected = false;", th)
        self.assertIn("const isBtOnlyMode = () => !!(btSppConnected && !lanConnected);", th)
        self.assertIn("const syncOfflineLocks = (isConn, isWarn, isBtOnly) =>", th)
        self.assertIn("type: 'cmds', cmds: batch", th)
        self.assertIn("msg.type === 'clipboard_push'", th)
        # Multi-channel fallback and handshake watchdog in MainActivity.java
        self.assertIn("int[] fallbackChannels = new int[] { 4, 5, 6, 3, 1 };", ma)
        self.assertIn("BtSppHandshakeWatchdog", ma)
        # Wave 2: Android in-band PIN pairing & disconnect state reset
        self.assertIn('token.startsWith("PIN:")', ma)
        self.assertIn('handshake.put("type", "pair")', ma)
        self.assertIn('obj.put("token", issuedToken)', ma)
        self.assertIn("authArg = 'PIN:' + pin;", th)
        self.assertIn("localStorage.setItem(KEY_TOKEN, token);", th)
        self.assertIn("lanConnected = false;", th)
        self.assertIn("detectAndAuth(true);", th)
        self.assertIn("蓝牙直连不支持文件列表，请改用 Wi-Fi 或 USB", th)

    def test_bt_bridge_inband_pin_pairing_and_harmony_handshake_guard(self) -> None:
        import bt_bridge

        issued_tokens = set()
        executed = []

        def fake_pair(pin: str, dev_name: str, dev_type: str):
            if pin != "123456":
                return {"ok": False, "error": "invalid_pin"}
            tok = "bt_issued_tok_99"
            issued_tokens.add(tok)
            return {"ok": True, "token": tok, "deviceId": "dev_bt_1"}

        srv = bt_bridge.BluetoothSppServer(
            verify_token=lambda t: t in issued_tokens,
            pair_with_pin=fake_pair,
        )
        srv._running = True

        bad_pair = json.dumps({"type": "pair", "pin": "000000", "deviceName": "Mate80"}).encode("utf-8") + b"\n"
        good_pair = json.dumps({"type": "pair", "pin": "123456", "deviceName": "Mate80"}).encode("utf-8") + b"\n"
        follow_cmd = json.dumps({"type": "cmd", "cmd": {"type": "click", "button": "left"}}).encode("utf-8") + b"\n"

        sock = _MockBtSock([bad_pair, good_pair, follow_cmd])
        with mock.patch.object(bt_bridge, "execute_pc_command", side_effect=lambda c: executed.append(c) or True):
            srv._handle_client(sock, "11:22:33:44:55:66")

        replies = [json.loads(b.decode("utf-8")) for b in sock.sent]
        self.assertFalse(replies[0]["ok"])
        self.assertEqual(replies[0]["error"], "invalid_pin")
        self.assertTrue(replies[1]["ok"])
        self.assertEqual(replies[1]["token"], "bt_issued_tok_99")
        self.assertEqual(replies[1]["deviceId"], "dev_bt_1")
        self.assertTrue(replies[2]["ok"])
        self.assertEqual(len(executed), 1)
        self.assertEqual(executed[0]["type"], "click")

        # Verify server.py wires pair_with_pin and HarmonyOS handshakeCompleted guard + OK_PAIR persistence
        with open(os.path.join(DESKTOP_DIR, "server.py"), "r", encoding="utf-8") as f:
            srv_src = f.read()
        self.assertIn("pair_with_pin=tablet_server.pair_over_bluetooth", srv_src)

        with open(os.path.join(REPO_ROOT, "harmony", "entry", "src", "main", "ets", "core", "BtSppClient.ets"), "r", encoding="utf-8") as f:
            bt_ets = f.read()
        self.assertIn("private handshakeCompleted: boolean = false;", bt_ets)
        self.assertIn("const wasConnected: boolean = this.connected && this.handshakeCompleted;", bt_ets)
        self.assertIn("OK_PAIR:${issuedTok}:${pcName}", bt_ets)

        with open(os.path.join(REPO_ROOT, "harmony", "entry", "src", "main", "ets", "pages", "Index.ets"), "r", encoding="utf-8") as f:
            idx_ets = f.read()
        self.assertIn("res.startsWith('OK_PAIR:')", idx_ets)
        self.assertIn("this.themePrefs.putSync('pcOutboundToken', issuedTok);", idx_ets)


if __name__ == "__main__":
    unittest.main()
