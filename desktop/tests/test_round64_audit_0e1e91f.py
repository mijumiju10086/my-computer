"""Behavioral regression tests for all 11 findings from audit 0e1e91f (3H+4M+4L)."""
from __future__ import annotations

import inspect
import io
import os
import pathlib
import re
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
DESKTOP_DIR = REPO_ROOT / "desktop"
if str(DESKTOP_DIR) not in sys.path:
    sys.path.insert(0, str(DESKTOP_DIR))


class TestRound64Audit0e1e91f(unittest.TestCase):
    def test_h01_index_ev_handlers_use_this_dataset(self) -> None:
        html = (DESKTOP_DIR / "ui/index.html").read_text(encoding="utf-8")
        for key in ("copyHistory", "repushHistory", "selectBgPreset"):
            m = re.search(rf"{key}\s*:\s*([^\n,]+)", html)
            self.assertIsNotNone(m, f"missing _EV_HANDLERS.{key}")
            body = m.group(1)
            self.assertIn("function()", body, f"{key} must use function() for `this` binding")
            self.assertIn("this.dataset.evArg", body, f"{key} must read this.dataset.evArg")
            self.assertNotIn("el.dataset.evArg", body, f"{key} must not treat event arg as DOM element")

    @staticmethod
    def _scan_json_stringify_keys(src: str) -> set[str]:
        regex_kw = {"return", "case", "typeof", "void", "delete", "in", "of", "new", "throw", "yield", "await"}
        keys: set[str] = set()
        for m in re.finditer(r"JSON\.stringify\(\s*\{", src):
            start = m.end() - 1
            depth = 0
            end = start
            state: list[tuple[str, int]] = []  # ("'", 0) / ('"', 0) / ("`", depth) / ("/", 0)
            in_char_class = False
            clean_chars: list[str] = []
            while end < len(src):
                ch = src[end]
                nxt = src[end + 1] if end + 1 < len(src) else ""
                if state and state[-1][0] in ("'", '"', "`"):
                    q = state[-1][0]
                    if ch == "\\":
                        end += 2
                        continue
                    if q == "`" and ch == "$" and nxt == "{":
                        state.append(("${", depth))
                        depth += 1
                        end += 2
                        continue
                    if ch == q:
                        state.pop()
                    end += 1
                    continue
                if state and state[-1][0] == "/":
                    if ch == "\\":
                        end += 2
                        continue
                    if ch == "[":
                        in_char_class = True
                    elif ch == "]":
                        in_char_class = False
                    elif ch == "/" and not in_char_class:
                        state.pop()
                    end += 1
                    continue
                if ch == "/" and nxt == "/":
                    nl = src.find("\n", end + 2)
                    end = len(src) if nl == -1 else nl + 1
                    clean_chars.append("\n")
                    continue
                if ch == "/" and nxt == "*":
                    close = src.find("*/", end + 2)
                    end = len(src) if close == -1 else close + 2
                    clean_chars.append(" ")
                    continue
                if ch in ("'", '"', "`"):
                    state.append((ch, depth))
                    clean_chars.append('""')
                    end += 1
                    continue
                if ch == "/":
                    prev_idx = end - 1
                    while prev_idx >= 0 and src[prev_idx] in " \t\r\n":
                        prev_idx -= 1
                    is_regex = prev_idx >= 0 and src[prev_idx] in "=(,:[!&|?{};~"
                    if not is_regex and prev_idx >= 0 and src[prev_idx].isalnum():
                        ws = prev_idx
                        while ws >= 0 and (src[ws].isalnum() or src[ws] == "_"):
                            ws -= 1
                        if src[ws + 1 : prev_idx + 1] in regex_kw:
                            dot_idx = ws
                            while dot_idx >= 0 and src[dot_idx] in " \t\r\n":
                                dot_idx -= 1
                            if dot_idx < 0 or src[dot_idx] != ".":
                                is_regex = True
                    if is_regex:
                        state.append(("/", depth))
                        in_char_class = False
                        end += 1
                        continue
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if state and state[-1][0] == "${" and depth == state[-1][1]:
                        state.pop()
                        end += 1
                        continue
                    if depth == 0:
                        clean_chars.append("}")
                        break
                clean_chars.append(ch)
                end += 1
            body = "".join(clean_chars[1:-1])
            for km in re.finditer(r"(?:^|,|\n)\s*([A-Za-z_][A-Za-z0-9_]*)\s*:", body):
                keys.add(km.group(1))
        return keys

    def test_h02_obfuscation_rules_complete_whitelist(self) -> None:
        rules = (REPO_ROOT / "harmony/entry/obfuscation-rules.txt").read_text(encoding="utf-8")
        self.assertIn("enable=true", rules.splitlines()[0])
        required = {
            "pin", "name", "text", "action", "duration", "silent",
            "size", "mtime", "direction", "updatedAt", "seq", "id",
            "tokenHash", "pairedAt", "pcName", "seenAt", "verified",
            "device", "battery", "charging", "geekMode", "pairedCount",
            "ringing", "ringSilentDefault", "uinputReady",
            "tlsPort", "tlsCertSha256", "tlsRequired",
            "fails", "lockedUntil", "peer", "locked", "type",
        }
        tokens = set(re.findall(r"^[A-Za-z_][A-Za-z0-9_]*$", rules, re.MULTILINE))
        missing = sorted(required - tokens)
        self.assertEqual(missing, [], f"missing obfuscation keep names: {missing}")

        # Dynamic string/comment/regex/template-aware brace-balanced scan of JSON.stringify({...}) literal keys
        ets_root = REPO_ROOT / "harmony/entry/src/main/ets"
        scanned_keys: set[str] = set()
        for ets_file in sorted(ets_root.rglob("*.ets")):
            scanned_keys |= self._scan_json_stringify_keys(ets_file.read_text(encoding="utf-8"))
        dyn_missing = sorted(scanned_keys - tokens)
        self.assertEqual(dyn_missing, [], f"JSON.stringify keys missing from obfuscation-rules.txt: {dyn_missing}")

    def test_h03_appstate_persists_tls_lock_across_clients(self) -> None:
        import server

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = pathlib.Path(tmp) / "config.json"
            legacy_path = pathlib.Path(tmp) / "legacy.json"
            with (
                mock.patch.object(server, "CONFIG_DIR", tmp),
                mock.patch.object(server, "CONFIG_FILE", str(cfg_path)),
                mock.patch.object(server, "LEGACY_CONFIG_FILE", str(legacy_path)),
            ):
                st = server.AppState()
                try:
                    st.host = "192.168.1.50"
                    st.port = 19810
                    st.token = "tok"
                    fp = "c" * 64
                    c1 = st.client()
                    self.assertIsNotNone(c1)
                    self.assertFalse(c1.tls_locked)
                    c1._record_tls_info({"tlsPort": 19815, "tlsCertSha256": fp})

                    c2 = st.client()
                    self.assertIsNotNone(c2)
                    self.assertTrue(c2.tls_locked)
                    self.assertEqual(c2.tls_port, 19815)
                    self.assertEqual(c2.tls_cert_sha256, fp.upper())
                    with self.assertRaises(Exception):
                        c2._record_tls_info({"ok": True})

                    # Host change resets TLS lock
                    st.host = "192.168.1.51"
                    c3 = st.client()
                    self.assertFalse(c3.tls_locked)
                    self.assertEqual(c3.tls_port, 0)
                finally:
                    st.shutdown()

    def test_h03_android_all_requests_routed_through_open_conn(self) -> None:
        java = (REPO_ROOT / "android_tablet/src/com/pivotlink/tablet/TabletPointerReceiver.java").read_text(
            encoding="utf-8"
        )
        raw_http_urls = re.findall(r'new URL\("http://" \+ host \+ ":" \+ PHONE_HTTP_PORT', java)
        self.assertEqual(
            len(raw_http_urls),
            2,
            f"only openPhoneHttpConnection and openPairHttpConnection should build raw http URL, got {raw_http_urls}",
        )
        self.assertIn("openPairHttpConnection", java)
        self.assertIn("putBoolean(KEY_TLS_LOCKED, true)", java)
        self.assertIn(".remove(KEY_TLS_LOCKED)", java)

    def test_m01_upload_file_no_duplicate_host_header(self) -> None:
        import lan_client

        recorded_headers = []

        class FakeResp:
            status = 200
            def read(self):
                return b'{"ok": true}'

        class FakeConn:
            def putrequest(self, method, path, skip_host=False):
                if not skip_host:
                    recorded_headers.append(("Host", "auto"))
            def putheader(self, k, v):
                recorded_headers.append((k, v))
            def endheaders(self):
                pass
            def send(self, data):
                pass
            def getresponse(self):
                return FakeResp()
            def close(self):
                pass

        with tempfile.NamedTemporaryFile(delete=False) as tf:
            tf.write(b"hello")
            tmp_path = tf.name
        try:
            cli = lan_client.PivotLinkClient("127.0.0.1", 19810, "tok")
            with mock.patch.object(cli, "_open_conn", return_value=FakeConn()):
                res = cli.upload_file(tmp_path)
            self.assertTrue(res.get("ok"))
            host_headers = [h for h in recorded_headers if h[0].lower() == "host"]
            self.assertEqual(len(host_headers), 1, f"duplicate Host headers: {host_headers}")
        finally:
            os.unlink(tmp_path)

    def test_m02_harmony_pc_https_requires_ca_path(self) -> None:
        ets = (REPO_ROOT / "harmony/entry/src/main/ets/pages/Index.ets").read_text(encoding="utf-8")
        self.assertIn("this.pcTlsActive && this.pcHttpsPort > 0 && this.pcTlsCaPath.length > 0", ets)
        self.assertGreaterEqual(ets.count("caPath: this.pcTlsCaPath.length > 0 ? this.pcTlsCaPath : undefined"), 3)

    def test_m03_mcgrab_cleanup_and_overflow_guards(self) -> None:
        java = (REPO_ROOT / "tools/mc_adb_grab/McGrab.java").read_text(encoding="utf-8")
        self.assertIn("finally {", java)
        self.assertIn("proc.destroy();", java)
        self.assertIn("in.close();", java)
        self.assertIn("MAX_DIMENSION", java)
        self.assertIn("MAX_PIXEL_BYTES", java)
        self.assertIn("(long) width * (long) height * 4L", java)

    def test_m04_server_udp_stop_event_wired(self) -> None:
        import server

        src = (DESKTOP_DIR / "server.py").read_text(encoding="utf-8")
        self.assertIn("atexit.register(STATE.shutdown)", src)
        self.assertIn("STATE.shutdown()", src)

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = pathlib.Path(tmp) / "config.json"
            legacy_path = pathlib.Path(tmp) / "legacy.json"
            with (
                mock.patch.object(server, "CONFIG_DIR", tmp),
                mock.patch.object(server, "CONFIG_FILE", str(cfg_path)),
                mock.patch.object(server, "LEGACY_CONFIG_FILE", str(legacy_path)),
            ):
                st = server.AppState()
                try:
                    self.assertFalse(st._udp_stop_event.is_set())
                    with mock.patch.object(st, "close_ctrl_connection") as mock_close:
                        st.shutdown()
                    self.assertTrue(st._udp_stop_event.is_set())
                    mock_close.assert_called_once()
                finally:
                    st.shutdown()

    def test_l01_third_party_notices_no_local_paths(self) -> None:
        notices = (REPO_ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
        self.assertNotIn("D:\\Work", notices)
        self.assertNotIn("F:\\ai信息", notices)
        self.assertIn("tools/mc_adb_grab/", notices)

    def test_l02_server_csp_ignores_script_inside_js_body(self) -> None:
        import server_csp

        sample = '<html><script>const s = "<script>alert(1)<\\/script>";</script></html>'
        out = server_csp.inject_script_nonces(sample, "NONCE123")
        self.assertIn('<script nonce="NONCE123">', out)
        self.assertIn('const s = "<script>alert(1)<\\/script>";', out)
        self.assertEqual(out.count('nonce="NONCE123"'), 1)

        src = (DESKTOP_DIR / "server_csp.py").read_text(encoding="utf-8")
        self.assertIn("compresslevel=1", src)

    def test_l04_vdd_scripts_type_and_no_hardcoded_log_lines(self) -> None:
        import vdd_scripts

        sig = inspect.signature(vdd_scripts.build_vdd_install_script)
        ann = str(sig.parameters["cert_thumbprints"].annotation)
        self.assertIn("Iterable", ann)
        for p in sorted(DESKTOP_DIR.glob("*.py")):
            if p.name.startswith("test_"):
                continue
            txt = p.read_text(encoding="utf-8")
            self.assertNotIn('_mc_logger.debug("suppressed %s at ', txt, f"stale hardcoded lineno in {p.name}")


    def test_20af61e_m04_server_csp_js_aware_scanner(self) -> None:
        import server_csp

        # HTML5-aligned script nonce injection: skip HTML comments, handle regex/template literals & tag boundaries
        cases = [
            ('<html><script>const r = /\x27/g;</script><script>alert(2)</script></html>', 2),
            ('<html><script>const r = /http:\\/\\/ /;</script><script>alert(2)</script></html>', 2),
            ('<html><script>const t = `a ${fn("`")} b`;</script><script>alert(2)</script></html>', 2),
            ('<html><!-- <script> --><script>alert(2)</script></html>', 1),
            ('<html><script>const x = "</scriptfoo>";</script><script>alert(2)</script></html>', 2),
            ('<html><script data-x=">">ok()</script></html>', 1),
        ]
        for idx, (sample, expected) in enumerate(cases):
            out = server_csp.inject_script_nonces(sample, "NONCE999")
            self.assertEqual(
                out.count('nonce="NONCE999"'),
                expected,
                f"case {idx} mis-injected nonce (got {out.count('NONCE999')}, want {expected}): {out}",
            )

    def test_20af61e_h03_phone_tls_config_persistence_and_mismatch(self) -> None:
        import server

        fp1 = "d" * 64
        fp2 = "e" * 64
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = pathlib.Path(tmp) / "config.json"
            legacy_path = pathlib.Path(tmp) / "legacy.json"
            with (
                mock.patch.object(server, "CONFIG_DIR", tmp),
                mock.patch.object(server, "CONFIG_FILE", str(cfg_path)),
                mock.patch.object(server, "LEGACY_CONFIG_FILE", str(legacy_path)),
            ):
                st = server.AppState()
                st2 = None
                try:
                    st.host = "192.168.1.88"
                    st.port = 19810
                    st.token = "tok88"
                    st._update_phone_tls("192.168.1.88", 19815, fp1)
                    self.assertEqual(st.phone_tls_cert_sha256, fp1.upper())
                    self.assertTrue(st.phone_tls_locked)

                    # Fingerprint normalization: colon-separated lowercase matches uppercase lock
                    colon_fp = ":".join(fp1[i : i + 2] for i in range(0, 64, 2))
                    st._update_phone_tls("192.168.1.88", 19815, colon_fp)

                    # Fingerprint mismatch must be rejected
                    with self.assertRaises(ValueError):
                        st._update_phone_tls("192.168.1.88", 19815, fp2)

                    # Reload from disk preserves TLS lock fields
                    st2 = server.AppState()
                    st2.load_config()
                    self.assertEqual(st2.phone_tls_port, 19815)
                    self.assertEqual(st2.phone_tls_cert_sha256, fp1.upper())
                    self.assertTrue(st2.phone_tls_locked)
                    self.assertEqual(st2._phone_tls_host, "192.168.1.88")

                    # Reset clears all TLS lock fields
                    st2.reset_phone_tls(save=True)
                    self.assertEqual(st2.phone_tls_port, 0)
                    self.assertEqual(st2.phone_tls_cert_sha256, "")
                    self.assertFalse(st2.phone_tls_locked)
                finally:
                    st.shutdown()
                    if st2 is not None:
                        st2.shutdown()

    def test_f9c0aa9_h02_android_pair_preserves_pin_on_failure(self) -> None:
        java = (REPO_ROOT / "android_tablet/src/com/pivotlink/tablet/TabletPointerReceiver.java").read_text(
            encoding="utf-8"
        )
        m_pair = re.search(r"public void pairAndConnect\(.*?\n    \}", java, re.DOTALL)
        self.assertIsNotNone(m_pair)
        pair_body = m_pair.group(0)
        self.assertIn("openPairHttpConnection(host, \"/api/pair\")", pair_body)
        before_call = pair_body.split("openPairHttpConnection")[0]
        self.assertNotIn("remove(KEY_TLS_LOCKED)", before_call, "must not erase TLS pin before pair succeeds")

    def test_f9c0aa9_h03_harmony_pair_returns_tls_fields(self) -> None:
        ets = (REPO_ROOT / "harmony/entry/src/main/ets/core/LinkServer.ets").read_text(encoding="utf-8")
        self.assertIn("tlsPort: this.tlsPort,", ets)
        self.assertIn("tlsCertSha256: this.tlsCertSha256,", ets)
        self.assertIn("tlsRequired: true", ets)

    def test_f9c0aa9_m02_phone_tls_state_normalization(self) -> None:
        import phone_tls_state

        fp = "ab" * 32
        colon = ":".join(fp[i : i + 2] for i in range(0, 64, 2))
        self.assertEqual(phone_tls_state.normalize_tls_fingerprint(colon), fp.upper())
        self.assertEqual(phone_tls_state.normalize_tls_fingerprint("not-hex"), "")
        self.assertEqual(phone_tls_state.normalize_tls_port(70000), 0)
        self.assertEqual(phone_tls_state.normalize_tls_port(-1), 0)
        self.assertEqual(phone_tls_state.normalize_tls_port(19815), 19815)

    def test_f9c0aa9_m03_harmony_post_pair_passes_ca_path(self) -> None:
        ets = (REPO_ROOT / "harmony/entry/src/main/ets/pages/Index.ets").read_text(encoding="utf-8")
        m_fn = re.search(r"private async postPairHarmony\(.*?\n  \}", ets, re.DOTALL)
        self.assertIsNotNone(m_fn)
        self.assertIn("caPath: this.pcTlsCaPath.length > 0 ? this.pcTlsCaPath : undefined", m_fn.group(0))

    def test_f9c0aa9_l02_revoke_saves_when_only_tls_present(self) -> None:
        src = (DESKTOP_DIR / "server.py").read_text(encoding="utf-8")
        self.assertIn("if had_session or had_tls:", src)
        self.assertIn("self._apply_phone_tls_locked(", src)
        self.assertIn("if self._pair_gen != cur_gen:", src)

    def test_20af61e_h02_android_tls_pin_lifecycle(self) -> None:
        java = (REPO_ROOT / "android_tablet/src/com/pivotlink/tablet/TabletPointerReceiver.java").read_text(
            encoding="utf-8"
        )
        m_disc = re.search(r"public void disconnect\(\)\s*\{([^}]*)\}", java, re.DOTALL)
        self.assertIsNotNone(m_disc)
        self.assertNotIn("KEY_TLS_LOCKED", m_disc.group(1), "disconnect() must not erase TLS pin")
        self.assertNotIn("KEY_TLS_SHA256", m_disc.group(1), "disconnect() must not erase TLS pin")

        m_saved = re.search(r"public void connectSaved\(final String rawHost\)\s*\{(.*?)\n    \}", java, re.DOTALL)
        self.assertIsNotNone(m_saved)
        self.assertNotIn(".remove(KEY_TLS_LOCKED)", m_saved.group(1))
        self.assertNotIn(".remove(KEY_TLS_SHA256)", m_saved.group(1))

    def test_20af61e_m03_harmony_pair_requires_ca_path(self) -> None:
        ets = (REPO_ROOT / "harmony/entry/src/main/ets/pages/Index.ets").read_text(encoding="utf-8")
        self.assertIn("if (this.pcHttpsPort > 0 && this.pcTlsCaPath.length > 0)", ets)

    def test_3f25898_m01_tls_normalization_and_lock_invariants(self) -> None:
        import lan_client
        import phone_tls_state

        dumped = phone_tls_state.dump_phone_tls_fields(70000, "bad", True, "192.168.1.50")
        self.assertEqual(dumped["phone_tls_port"], 0)
        self.assertEqual(dumped["phone_tls_cert_sha256"], "")
        self.assertFalse(dumped["phone_tls_locked"])

        cli = lan_client.PivotLinkClient("192.168.1.50", 19810, "tok")
        cli._record_tls_info({"tlsPort": 70000, "tlsCertSha256": "a" * 64})
        self.assertFalse(cli.tls_locked)
        self.assertEqual(cli.tls_port, 0)
        cli._record_tls_info({"tlsPort": 19815, "tlsCertSha256": "g" * 64})
        self.assertFalse(cli.tls_locked)
        self.assertEqual(cli.tls_cert_sha256, "")

    def test_3f25898_m02_check_or_lock_empty_and_padded_host(self) -> None:
        import phone_tls_state

        with self.assertRaises(ValueError):
            phone_tls_state.check_or_lock_phone_tls(
                "", 19815, "a" * 64, True, "192.168.1.50", 19815, "b" * 64
            )
        with self.assertRaises(ValueError):
            phone_tls_state.check_or_lock_phone_tls(
                " 192.168.1.50 ", 19815, "a" * 64, True, "192.168.1.50", 19815, "b" * 64
            )

    def test_3f25898_m03_server_csp_quote_aware_tags(self) -> None:
        import server_csp

        out_src = server_csp.inject_script_nonces(
            '<html><script data-x=">" src="/app.js"></script></html>', "NONCE_T"
        )
        self.assertEqual(out_src.count('nonce="NONCE_T"'), 0)

        out_existing = server_csp.inject_script_nonces(
            '<html><script data-x=">" nonce="OLD">ok()</script></html>', "NONCE_T"
        )
        self.assertEqual(out_existing.count('nonce="NONCE_T"'), 0)
        self.assertIn('nonce="OLD"', out_existing)

        div_sample = '<html><div title="<script>evil()</script>"></div></html>'
        out_div = server_csp.inject_script_nonces(div_sample, "NONCE_T")
        self.assertEqual(out_div, div_sample)

    def test_3f25898_l01_l02_l03_revoke_tls_only_and_pair_fallback(self) -> None:
        import server

        src = (DESKTOP_DIR / "server.py").read_text(encoding="utf-8")
        self.assertIn('probe_cli = PivotLinkClient(host, port, "")', src)
        self.assertNotIn("elif snap_tls_locked:", src)

        java = (REPO_ROOT / "android_tablet/src/com/pivotlink/tablet/TabletPointerReceiver.java").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("recordPhoneTlsInfo(", java)

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = pathlib.Path(tmp) / "config.json"
            legacy_path = pathlib.Path(tmp) / "legacy.json"
            with (
                mock.patch.object(server, "CONFIG_DIR", tmp),
                mock.patch.object(server, "CONFIG_FILE", str(cfg_path)),
                mock.patch.object(server, "LEGACY_CONFIG_FILE", str(legacy_path)),
            ):
                st = server.AppState()
                try:
                    st.host = "192.168.1.90"
                    st.port = 19810
                    st.token = ""
                    st._update_phone_tls("192.168.1.90", 19815, "f" * 64)
                    self.assertTrue(st.phone_tls_locked)
                    with (
                        mock.patch.object(server, "STATE", st),
                        mock.patch.object(st, "save_config") as mock_save,
                    ):
                        res = server._revoke_harmony_session()
                    self.assertFalse(res)
                    self.assertFalse(st.phone_tls_locked)
                    self.assertEqual(st.phone_tls_port, 0)
                    mock_save.assert_called_once()
                finally:
                    st.shutdown()

    def test_6f346a0_m01_htmlparser_csp_edge_cases(self) -> None:
        import server_csp

        cases = [
            ('<style>/* <script> */</style><script>real()</script>', 1),
            ("<textarea><script>x</script></textarea><script>ok()</script>", 1),
            ("<title><script>x</script></title><script>ok()</script>", 1),
            ("<div title=it's><script>ok()</script></div>", 1),
            ("<script data-x=a'b>ok()</script><script>second()</script>", 2),
            ('<script data-x=a"b src="/a.js"></script><script>second()</script>', 1),
            ("<!--><script>ok()</script>", 1),
            ("<!---><script>ok()</script>", 1),
            ("<p>x<y's value</p><script>ok()</script>", 1),
        ]
        for idx, (sample, want) in enumerate(cases):
            out = server_csp.inject_script_nonces(sample, "NONCE_HP")
            self.assertEqual(
                out.count('nonce="NONCE_HP"'),
                want,
                f"HTMLParser case {idx} failed (want {want}): {out}",
            )

    def test_6f346a0_m02_l01_constructor_and_bool_port(self) -> None:
        import lan_client
        import phone_tls_state

        self.assertEqual(phone_tls_state.normalize_tls_port(True), 0)
        self.assertEqual(phone_tls_state.normalize_tls_port(False), 0)

        c_bad_port = lan_client.PivotLinkClient(
            "192.168.1.50", 19810, "tok", tls_port=70000, tls_cert_sha256="a" * 64
        )
        self.assertEqual(c_bad_port.tls_port, 0)
        self.assertFalse(c_bad_port.tls_locked)

        c_bad_fp = lan_client.PivotLinkClient(
            "192.168.1.50", 19810, "tok", tls_port=19815, tls_cert_sha256="g" * 64
        )
        self.assertEqual(c_bad_fp.tls_cert_sha256, "")
        self.assertFalse(c_bad_fp.tls_locked)

        c_bool_port = lan_client.PivotLinkClient(
            "192.168.1.50", 19810, "tok", tls_port=True, tls_cert_sha256="a" * 64
        )
        self.assertEqual(c_bool_port.tls_port, 0)
        self.assertFalse(c_bool_port.tls_locked)

    def test_6f346a0_l02_l04_roaming_and_pair_tls_locked_flag(self) -> None:
        import server

        src = (DESKTOP_DIR / "server.py").read_text(encoding="utf-8")
        self.assertIn("pair /api/info TLS probe failed", src)
        self.assertIn('"tlsLocked": tls_locked_now', src)
        self.assertIn("self._phone_tls_host.strip() == host.strip()", src)

        fp1 = "a" * 64
        fp2 = "b" * 64
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = pathlib.Path(tmp) / "config.json"
            legacy_path = pathlib.Path(tmp) / "legacy.json"
            with (
                mock.patch.object(server, "CONFIG_DIR", tmp),
                mock.patch.object(server, "CONFIG_FILE", str(cfg_path)),
                mock.patch.object(server, "LEGACY_CONFIG_FILE", str(legacy_path)),
            ):
                st = server.AppState()
                try:
                    st.host = "192.168.1.50"
                    st._apply_phone_tls_locked(" 192.168.1.50 ", 19815, fp1)
                    self.assertEqual(st._phone_tls_host, "192.168.1.50")
                    self.assertTrue(st.phone_tls_locked)

                    # Roaming to new IP with same fingerprint succeeds and updates host
                    st._apply_phone_tls_locked("192.168.1.99", 19815, fp1, allow_host_change=True)
                    self.assertEqual(st._phone_tls_host, "192.168.1.99")
                    self.assertEqual(st.phone_tls_cert_sha256, fp1.upper())

                    # Roaming to new IP with mismatched fingerprint is blocked
                    with self.assertRaises(ValueError):
                        st._apply_phone_tls_locked("192.168.1.100", 19815, fp2, allow_host_change=True)
                    self.assertEqual(st._phone_tls_host, "192.168.1.99")
                finally:
                    st.shutdown()

    def test_26c777a_l01_l02_l03_l04_l05(self) -> None:
        import json
        import phone_tls_state
        import server
        import server_csp

        # L1: noembed / noframes / iframe / plaintext raw text elements
        for sample, want in [
            ("<noembed><script>x</script></noembed><script>real()</script>", 1),
            ("<noframes><script>x</script></noframes><script>real()</script>", 1),
            ("<iframe><script>x</script></iframe><script>real()</script>", 1),
            ("<plaintext><script>x</script>", 0),
        ]:
            out = server_csp.inject_script_nonces(sample, "N_RAW")
            self.assertEqual(out.count('nonce="N_RAW"'), want, f"L1 failed: {out}")

        # L2: _load_index_template caches insert_positions and render_index_html skips re-parsing on hit
        with tempfile.NamedTemporaryFile("w", suffix=".html", encoding="utf-8", delete=False) as tf:
            tf.write('<html><head><meta charset="UTF-8"></head><body><script>1</script></body></html>')
            tmp_html = tf.name
        try:
            _, p1 = server_csp._load_index_template(tmp_html, "TOK")
            self.assertEqual(len(p1), 1)
            with mock.patch.object(server_csp, "_compute_script_insert_positions") as mock_parse:
                raw, _, nonce = server_csp.render_index_html(tmp_html, "TOK", "")
            mock_parse.assert_not_called()
            self.assertIn(f'nonce="{nonce}"'.encode("utf-8"), raw)
        finally:
            os.unlink(tmp_html)

        # L3: reject float, non-ASCII digits, and overly long digit strings; allow leading zeros
        self.assertEqual(phone_tls_state.normalize_tls_port(19815.9), 0)
        self.assertEqual(phone_tls_state.normalize_tls_port("١٢٣"), 0)
        self.assertEqual(phone_tls_state.normalize_tls_port("9" * 5000), 0)
        self.assertEqual(phone_tls_state.normalize_tls_port("0" * 10000 + "80"), 0)
        self.assertEqual(phone_tls_state.normalize_tls_port("00080"), 80)
        self.assertEqual(phone_tls_state.normalize_tls_port("19815"), 19815)

        # L4 (4453d9a): synthetic dot-prefixed member access division vs keyword-preceded regex literal
        div_sample = "JSON.stringify({ ratio: obj.delete / 2, tailKey: 1 })"
        self.assertEqual(self._scan_json_stringify_keys(div_sample), {"ratio", "tailKey"})
        kw_sample = "JSON.stringify({ fn: () => { return /}/; }, afterKey: 2 })"
        self.assertEqual(self._scan_json_stringify_keys(kw_sample), {"fn", "afterKey"})

        # L4: AppState.client() and _update_phone_tls strip hosts consistently
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = pathlib.Path(tmp) / "config.json"
            legacy_path = pathlib.Path(tmp) / "legacy.json"
            with (
                mock.patch.object(server, "CONFIG_DIR", tmp),
                mock.patch.object(server, "CONFIG_FILE", str(cfg_path)),
                mock.patch.object(server, "LEGACY_CONFIG_FILE", str(legacy_path)),
            ):
                st = server.AppState()
                try:
                    st.host = " 192.168.1.50 "
                    st._update_phone_tls("  192.168.1.50  ", 19815, "a" * 64)
                    self.assertEqual(st._phone_tls_host, "192.168.1.50")
                    self.assertTrue(st.phone_tls_locked)
                    cli = st.client()
                    self.assertEqual(cli.host, "192.168.1.50")
                    self.assertTrue(cli.tls_locked)
                    self.assertEqual(cli.tls_port, 19815)
                finally:
                    st.shutdown()

        # L5: behavioral mocked /api/pair fallback probe failure logs warning and returns tlsLocked=False
        captured: list[tuple[int, dict]] = []

        class FakePairCli:
            def __init__(self, host, port, token="x"):
                self.host = host
                self.port = port
                self.token = token
                self.tls_port = 0
                self.tls_cert_sha256 = ""
                self.tls_locked = False

            def pair(self, pin):
                self.token = "new-tok"
                return {"ok": True, "device": "Phone"}

            def get_info(self):
                raise OSError("probe timeout")

        h = object.__new__(server.PivotLinkHandler)
        h.path = "/api/pair"
        h.headers = {"Host": "127.0.0.1:19800"}
        h.client_address = ("127.0.0.1", 50000)
        h._is_valid_host_and_origin = lambda: True
        h._is_authorized = lambda qs: True
        h._is_local_authorized = lambda: True
        h._read_json = lambda: {"host": "192.168.1.77", "port": 19810, "pin": "123456"}
        h._send_json = lambda code, obj: captured.append((code, obj))

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = pathlib.Path(tmp) / "config.json"
            legacy_path = pathlib.Path(tmp) / "legacy.json"
            with (
                mock.patch.object(server, "CONFIG_DIR", tmp),
                mock.patch.object(server, "CONFIG_FILE", str(cfg_path)),
                mock.patch.object(server, "LEGACY_CONFIG_FILE", str(legacy_path)),
            ):
                st = server.AppState()
                try:
                    with (
                        mock.patch.object(server, "STATE", st),
                        mock.patch.object(server, "PivotLinkClient", FakePairCli),
                        mock.patch.object(server._mc_logger, "warning") as mock_warn,
                    ):
                        h.do_POST()
                    mock_warn.assert_called_once()
                    self.assertEqual(len(captured), 1)
                    self.assertEqual(captured[0][0], 200)
                    self.assertIs(captured[0][1].get("tlsLocked"), False)
                finally:
                    st.shutdown()

        # L4 UI: index.html surfaces tlsLocked === false
        ui_html = (DESKTOP_DIR / "ui/index.html").read_text(encoding="utf-8")
        self.assertIn("d.tlsLocked === false", ui_html)

    def test_3ea7c9a_l01_l02_l03_host_norm_and_port_bounds(self) -> None:
        import json
        import phone_tls_state
        import server
        from unittest import mock

        # L1 (3ea7c9a): behavioral host normalization for load_config (null and padded)
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = pathlib.Path(tmp) / "config.json"
            legacy_path = pathlib.Path(tmp) / "legacy.json"
            with (
                mock.patch.object(server, "CONFIG_DIR", tmp),
                mock.patch.object(server, "CONFIG_FILE", str(cfg_path)),
                mock.patch.object(server, "LEGACY_CONFIG_FILE", str(legacy_path)),
            ):
                cfg_path.write_text('{"host": null, "port": 19810}', encoding="utf-8")
                st = server.AppState()
                try:
                    self.assertEqual(st.host, "")
                finally:
                    st.shutdown()

                cfg_path.write_text('{"host": "  192.168.1.1  ", "port": 19810}', encoding="utf-8")
                st = server.AppState()
                try:
                    self.assertEqual(st.host, "192.168.1.1")
                finally:
                    st.shutdown()

                # LOW-3 (fcb3912): LEGACY_CONFIG_FILE fallback branch
                cfg_path.unlink()
                legacy_path.write_text('{"host": "  192.168.1.2  ", "port": 19810}', encoding="utf-8")
                st = server.AppState()
                try:
                    self.assertEqual(st.host, "192.168.1.2")
                finally:
                    st.shutdown()

        # L1/L2/待确认-1/待确认-2 (fcb3912): _on_harmony_paired validates host, resets TLS lock,
        # persists config outside STATE.lock, and closes ctrl connection outside STATE.lock
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = pathlib.Path(tmp) / "config.json"
            legacy_path = pathlib.Path(tmp) / "legacy.json"
            with (
                mock.patch.object(server, "CONFIG_DIR", tmp),
                mock.patch.object(server, "CONFIG_FILE", str(cfg_path)),
                mock.patch.object(server, "LEGACY_CONFIG_FILE", str(legacy_path)),
            ):
                st = server.AppState()
                try:
                    # Seed a locked TLS state from a previous pairing
                    st._apply_phone_tls_locked("192.168.1.10", 19815, "a" * 64)
                    self.assertTrue(st.phone_tls_locked)

                    lock_held_during_io: list[bool] = []
                    orig_write = st.write_config_dict
                    orig_close = st.close_ctrl_connection

                    def _is_lock_held_by_current_thread() -> bool:
                        import threading as _th
                        result = [False]
                        def _probe() -> None:
                            acq = st.lock.acquire(blocking=False)
                            if acq:
                                st.lock.release()
                            result[0] = not acq
                        t = _th.Thread(target=_probe)
                        t.start()
                        t.join(timeout=2)
                        return result[0]

                    def spy_write(cfg):
                        lock_held_during_io.append(_is_lock_held_by_current_thread())
                        return orig_write(cfg)

                    def spy_close():
                        lock_held_during_io.append(_is_lock_held_by_current_thread())
                        return orig_close()

                    with (
                        mock.patch.object(server, "STATE", st),
                        mock.patch.object(st, "write_config_dict", spy_write),
                        mock.patch.object(st, "close_ctrl_connection", spy_close),
                        mock.patch.object(server._mc_logger, "warning") as mock_warn,
                    ):
                        server._on_harmony_paired("  192.168.1.88  ", 19810, "tok-1", "Mate")
                        self.assertEqual(st.host, "192.168.1.88")
                        self.assertTrue(st.online)
                        self.assertFalse(st.phone_tls_locked)
                        self.assertEqual(st.phone_tls_port, 0)
                        self.assertEqual(st.phone_tls_cert_sha256, "")
                        self.assertEqual(lock_held_during_io, [False, False])
                        self.assertTrue(any("192.168.1.88:19810" in m and "  192.168.1.88  " not in m for m in st.logs))
                        saved = json.loads(cfg_path.read_text(encoding="utf-8"))
                        self.assertEqual(saved["host"], "192.168.1.88")
                        self.assertFalse(saved.get("phone_tls_locked", False))

                        # Reject invalid hosts: None, "", whitespace, control chars, int
                        for bad in (None, "", "   ", "192.168.1.9\n", "192.168.1.9\r", 123):
                            st.online = False
                            mock_warn.reset_mock()
                            server._on_harmony_paired(bad, 19810, "tok-bad", "Bad")
                            self.assertEqual(st.host, "192.168.1.88")
                            self.assertEqual(st.token, "tok-1")
                            self.assertFalse(st.online)
                            mock_warn.assert_called_once()
                finally:
                    st.shutdown()

        # L1 (3ea7c9a): behavioral /api/pair strips incoming host
        captured: list[tuple[int, dict]] = []

        class FakePairCli:
            def __init__(self, host, port, token="x"):
                self.host = host
                self.port = port
                self.token = token
                self.tls_port = 0
                self.tls_cert_sha256 = ""
                self.tls_locked = False

            def pair(self, pin):
                self.token = "new-tok"
                return {"ok": True, "device": "Phone"}

            def get_info(self):
                raise OSError("skip probe")

        h = object.__new__(server.PivotLinkHandler)
        h.path = "/api/pair"
        h.headers = {"Host": "127.0.0.1:19800"}
        h.client_address = ("127.0.0.1", 50000)
        h._is_valid_host_and_origin = lambda: True
        h._is_authorized = lambda qs: True
        h._is_local_authorized = lambda: True
        h._read_json = lambda: {"host": "  192.168.1.77  ", "port": 19810, "pin": "123456"}
        h._send_json = lambda code, obj: captured.append((code, obj))

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = pathlib.Path(tmp) / "config.json"
            legacy_path = pathlib.Path(tmp) / "legacy.json"
            with (
                mock.patch.object(server, "CONFIG_DIR", tmp),
                mock.patch.object(server, "CONFIG_FILE", str(cfg_path)),
                mock.patch.object(server, "LEGACY_CONFIG_FILE", str(legacy_path)),
            ):
                st = server.AppState()
                try:
                    with (
                        mock.patch.object(server, "STATE", st),
                        mock.patch.object(server, "PivotLinkClient", FakePairCli),
                    ):
                        h.do_POST()
                    self.assertEqual(st.host, "192.168.1.77")
                    self.assertEqual(captured[0][0], 200)
                finally:
                    st.shutdown()

        # L3 (3ea7c9a): normalize_tls_port exact 16 / 17 raw-length boundary + docstring
        self.assertIn("16 characters", phone_tls_state.normalize_tls_port.__doc__ or "")
        self.assertEqual(phone_tls_state.normalize_tls_port(" " * 11 + "19815"), 19815)
        self.assertEqual(phone_tls_state.normalize_tls_port(" " * 12 + "19815"), 0)
        self.assertEqual(phone_tls_state.normalize_tls_port(" " * 20 + "19815"), 0)

    def test_43b3801_audit_regressions(self) -> None:
        import hashlib
        import importlib.util
        import threading
        import tablet_server

        # H-3: _ThreadedHTTPSLANServer TLS handshake failure must release _conn_sem & _ip_counts
        class FailingSslCtx:
            def wrap_socket(self, sock, server_side=True, do_handshake_on_connect=False):
                raise OSError("simulated bad TLS ClientHello")

        class FakeSock:
            def __init__(self):
                self.closed = False

            def settimeout(self, t):
                pass

            def close(self):
                self.closed = True

        srv = object.__new__(tablet_server._ThreadedHTTPSLANServer)
        srv._ssl_ctx = FailingSslCtx()
        srv._conn_sem = threading.BoundedSemaphore(64)
        srv._ip_lock = threading.Lock()
        srv._ip_counts = {}
        srv._MAX_CONNS_PER_IP = 16

        for _ in range(70):
            assert srv._conn_sem.acquire(blocking=False)
            with srv._ip_lock:
                srv._ip_counts["192.168.1.5"] = srv._ip_counts.get("192.168.1.5", 0) + 1
            sock = FakeSock()
            srv.process_request_thread(sock, ("192.168.1.5", 50000))
            self.assertTrue(sock.closed)
        self.assertEqual(srv._ip_counts, {})
        # All 64 semaphore slots must still be acquirable (no leak)
        acquired = 0
        while srv._conn_sem.acquire(blocking=False):
            acquired += 1
        self.assertEqual(acquired, 64)

        # M-1 (PC side): roaming refuses plaintext HTTP token send when tls_locked is False
        server_src = (DESKTOP_DIR / "server.py").read_text(encoding="utf-8")
        self.assertIn("refusing to send token over plaintext HTTP", server_src)

        # M-2 (Android source): TabletPointerReceiver uses PHONE_TLS_CTRL_PORT when locked and keeps pin across IP change
        tpr_src = (
            REPO_ROOT / "android_tablet" / "src" / "com" / "pivotlink" / "tablet" / "TabletPointerReceiver.java"
        ).read_text(encoding="utf-8")
        self.assertIn("PHONE_TLS_CTRL_PORT", tpr_src.split("void runControlLoop(")[1])
        self.assertNotIn(".remove(KEY_TLS_SHA256)", tpr_src.split("connectSaved")[1].split("startConnect")[0])

        # M-3: scripts/upload_release.py verify_checksums_file validates matching & catches mismatch/missing
        spec = importlib.util.spec_from_file_location("upload_release", REPO_ROOT / "scripts" / "upload_release.py")
        ur = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ur)
        with tempfile.TemporaryDirectory() as tmp:
            td = pathlib.Path(tmp)
            (td / "a.zip").write_bytes(b"hello")
            good_hash = hashlib.sha256(b"hello").hexdigest().upper()
            (td / "SHA256SUMS.txt").write_text(f"{good_hash}  a.zip\n", encoding="utf-8")
            ur.verify_checksums_file(td, ["a.zip", "SHA256SUMS.txt"])
            (td / "a.zip").write_bytes(b"tampered")
            with self.assertRaises(RuntimeError):
                ur.verify_checksums_file(td, ["a.zip", "SHA256SUMS.txt"])
            with self.assertRaises(RuntimeError):
                ur.verify_checksums_file(td, ["a.zip", "missing.apk", "SHA256SUMS.txt"])

        # M-5: MyComputerInstaller.cs runs certutil & MessageBox BEFORE cmd rmdir self-delete
        inst_src = (DESKTOP_DIR / "MyComputerInstaller.cs").read_text(encoding="utf-8")
        self.assertLess(inst_src.index("certutil.exe"), inst_src.index("rmdir /s /q"))
        self.assertLess(inst_src.index('"My Computer 已成功卸载。"'), inst_src.index("rmdir /s /q"))
        self.assertLess(inst_src.index("MessageBox.Show(doneMsg"), inst_src.index("rmdir /s /q"))

        # H-2: build_release.ps1 SHA256SUMS uses release asset names & omits ../My Computer.exe
        br_src = (REPO_ROOT / "scripts" / "build_release.ps1").read_text(encoding="utf-8")
        self.assertIn("MyComputer-v$Version-android.apk", br_src)
        self.assertIn("MyComputer-v$Version-harmony-release.zip", br_src)
        self.assertNotIn("../My Computer.exe", br_src)
        self.assertIn("AllowStaleApk", br_src)

    def test_0f30c69_subagent_audit_regressions(self) -> None:
        import hashlib
        import importlib.util
        import json
        import re
        import subprocess
        import lan_client
        import win_net_utils

        # 1. upload_release.py: reject duplicate entries, non-64-hex digests, and path traversal
        spec = importlib.util.spec_from_file_location("upload_release_v2", REPO_ROOT / "scripts" / "upload_release.py")
        ur = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ur)
        good_hash = hashlib.sha256(b"payload").hexdigest().upper()
        with tempfile.TemporaryDirectory() as tmp:
            td = pathlib.Path(tmp)
            (td / "a.zip").write_bytes(b"payload")
            # Duplicate entry rejected
            (td / "SHA256SUMS.txt").write_text(f"{good_hash}  a.zip\n{good_hash}  a.zip\n", encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "Duplicate"):
                ur.verify_checksums_file(td, ["a.zip", "SHA256SUMS.txt"])
            # Non-64-hex digest rejected
            (td / "SHA256SUMS.txt").write_text("NOT_A_HEX_HASH  a.zip\n", encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "Invalid SHA256"):
                ur.verify_checksums_file(td, ["a.zip", "SHA256SUMS.txt"])
            # Path traversal rejected
            (td / "SHA256SUMS.txt").write_text(f"{good_hash}  ../a.zip\n", encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "Invalid asset name"):
                ur.verify_checksums_file(td, ["../a.zip", "SHA256SUMS.txt"])

        # 2. upload_release.py: verify_git_release_state against temporary git repo
        with tempfile.TemporaryDirectory() as tmp:
            repo = pathlib.Path(tmp)
            git_env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
            subprocess.check_call(["git", "init", "-q"], cwd=str(repo), env=git_env)
            (repo / "f.txt").write_text("v1\n", encoding="utf-8")
            subprocess.check_call(["git", "add", "f.txt"], cwd=str(repo), env=git_env)
            subprocess.check_call(["git", "commit", "-q", "-m", "init"], cwd=str(repo), env=git_env)
            # Missing tag fails
            with self.assertRaisesRegex(RuntimeError, "does not exist"):
                ur.verify_git_release_state(repo, "9.9.9")
            # Matching tag on clean repo succeeds
            subprocess.check_call(["git", "tag", "v9.9.9"], cwd=str(repo), env=git_env)
            ur.verify_git_release_state(repo, "9.9.9")
            # Dirty working tree fails
            (repo / "f.txt").write_text("dirty\n", encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "not clean"):
                ur.verify_git_release_state(repo, "9.9.9")
            # Commit ahead of tag fails
            subprocess.check_call(["git", "add", "f.txt"], cwd=str(repo), env=git_env)
            subprocess.check_call(["git", "commit", "-q", "-m", "v2"], cwd=str(repo), env=git_env)
            with self.assertRaisesRegex(RuntimeError, "does not match tag"):
                ur.verify_git_release_state(repo, "9.9.9")

        # 3. Privacy policy parity: every declared Android <uses-permission> & HarmonyOS permission must appear in both docs
        manifest_xml = (REPO_ROOT / "android_tablet" / "AndroidManifest.xml").read_text(encoding="utf-8")
        android_perms = sorted(set(re.findall(r'<uses-permission[^>]+android:name="(android\.permission\.[A-Z0-9_]+)"', manifest_xml)))
        self.assertGreaterEqual(len(android_perms), 8)
        mod_json = json.loads((REPO_ROOT / "harmony" / "entry" / "src" / "main" / "module.json5").read_text(encoding="utf-8"))
        harmony_perms = sorted({p["name"] for p in mod_json["module"].get("requestPermissions", [])})
        self.assertGreaterEqual(len(harmony_perms), 7)
        for doc_rel in ("docs/隐私政策.md", "docs/privacy.html"):
            doc_text = (REPO_ROOT / doc_rel).read_text(encoding="utf-8")
            for perm in android_perms + harmony_perms:
                self.assertIn(perm, doc_text, f"{perm} missing from {doc_rel}")

        # 4. tablet.html: only a single window 'online' listener (no duplicate detectAndAuth race)
        tablet_html = (DESKTOP_DIR / "ui" / "tablet.html").read_text(encoding="utf-8")
        self.assertEqual(len(re.findall(r"addEventListener\(\s*['\"]online['\"]", tablet_html)), 1)

        # 5. lan_client.py: _request_json caps oversized response bodies at 2 MiB
        class OversizedResp:
            status = 200

            def read(self, n=-1):
                return b"x" * (2 * 1024 * 1024 + 1) if n < 0 else b"x" * n

        class FakeConn:
            def request(self, *a, **kw):
                pass

            def getresponse(self):
                return OversizedResp()

            def close(self):
                pass

        cli = lan_client.PivotLinkClient("192.168.1.9", 19810, token="tok")
        with mock.patch.object(cli, "_open_conn", return_value=FakeConn()):
            res = cli._request_json("GET", "/api/ping")
        self.assertFalse(res.get("ok"))
        self.assertEqual(res.get("error"), "response_too_large")

        # 6. Concurrency, TLS & installer/tray hardening invariants
        self.assertTrue(hasattr(win_net_utils, "_net_profile_lock"))
        inst_src = (DESKTOP_DIR / "MyComputerInstaller.cs").read_text(encoding="utf-8")
        self.assertIn("MainModule.FileName", inst_src)
        self.assertIn("certWarn", inst_src)
        tray_src = (DESKTOP_DIR / "MyComputerTray.cs").read_text(encoding="utf-8")
        self.assertIn("_serverProc.WaitForExit(1500)", tray_src)
        br_src = (REPO_ROOT / "scripts" / "build_release.ps1").read_text(encoding="utf-8")
        self.assertIn("InvalidDataException", br_src)
        self.assertIn("*My Computer.bat", br_src)
        tpr_src = (REPO_ROOT / "android_tablet" / "src" / "com" / "pivotlink" / "tablet" / "TabletPointerReceiver.java").read_text(encoding="utf-8")
        self.assertIn("myGen == connGen", tpr_src)
        self.assertIn("backoffMs", tpr_src)
        ls_src = (REPO_ROOT / "harmony" / "entry" / "src" / "main" / "ets" / "core" / "LinkServer.ets").read_text(encoding="utf-8")
        self.assertIn("x-tablet-token", ls_src)
        self.assertIn("Too Many Requests", ls_src)

        # 7. Wave-2 polish & upload/installer hardening behavioral checks
        import shutil
        import tablet_server
        # Verify upload concurrency cap (429) and disk-space guard (507)
        captured_up = []
        h_up = object.__new__(tablet_server.TabletHandler)
        h_up.path = "/api/upload?name=big.bin"
        h_up.headers = {"Content-Length": "1048576"}
        h_up.client_address = ("127.0.0.1", 50001)
        h_up._authed = lambda screen_ticket_scope=None: True
        h_up._check_origin = lambda: True
        h_up._check_rate_limit = lambda: True
        h_up._send_json = lambda code, obj: captured_up.append((code, obj))
        # Exhaust all 4 upload semaphore slots -> 429
        acquired_slots = 0
        while tablet_server._UPLOAD_SEM.acquire(blocking=False):
            acquired_slots += 1
        try:
            h_up.do_POST()
            self.assertEqual(captured_up[-1][0], 429)
            self.assertEqual(captured_up[-1][1].get("error"), "too_many_concurrent_uploads")
        finally:
            for _ in range(acquired_slots):
                tablet_server._UPLOAD_SEM.release()
        # Simulate low disk space -> 507
        fake_usage = shutil._ntuple_diskusage(100 * 1024 * 1024, 99 * 1024 * 1024, 1024 * 1024)
        with mock.patch.object(tablet_server.shutil, "disk_usage", return_value=fake_usage):
            h_up.do_POST()
        self.assertEqual(captured_up[-1][0], 507)
        self.assertEqual(captured_up[-1][1].get("error"), "insufficient_storage")
        # Installer staging/rollback & /v:on certutil exit tracking
        inst_src2 = (DESKTOP_DIR / "MyComputerInstaller.cs").read_text(encoding="utf-8")
        self.assertIn("stagingDir", inst_src2)
        self.assertIn("backedUpRelFiles", inst_src2)
        self.assertIn("/v:on /c", inst_src2)
        # Docs include bluetoothInteraction
        for doc_rel in ("docs/隐私政策.md", "docs/privacy.html"):
            self.assertIn("bluetoothInteraction", (REPO_ROOT / doc_rel).read_text(encoding="utf-8"))
        # upload_release.py non-idempotent POST protection
        ur_src = (REPO_ROOT / "scripts" / "upload_release.py").read_text(encoding="utf-8")
        self.assertIn("retry_on_ambiguous_timeout=False", ur_src)

        # 8. Wave-3 deep-scan fixes: clipboard_history RAM cap & hdib try/finally, device_manager caps, index.html guards
        import clipboard_history
        import device_manager
        import struct
        # Build minimal valid PNG headers with distinct payloads to verify max_total_bytes eviction
        def _fake_png(tag: bytes, size: int) -> bytes:
            hdr = b"\x89PNG\r\n\x1a\n" + struct.pack(">I4sII", 13, b"IHDR", 10, 10) + b"\x08\x02\x00\x00\x00" + b"\x00\x00\x00\x00"
            pad = (tag * ((size // len(tag)) + 1))[: max(0, size - len(hdr))]
            return hdr + pad
        store = clipboard_history.ClipboardHistoryStore(max_items=20, max_total_bytes=clipboard_history.MAX_IMAGE_BYTES + 1024)
        for i in range(4):
            ent, msg = store.push_image(_fake_png(f"IMG{i}".encode(), 2 * 1024 * 1024), source="tablet")
            self.assertIsNotNone(ent, msg)
        self.assertLessEqual(sum(len(b) for b in store._blobs.values()), store._max_total_bytes)
        clip_src = (DESKTOP_DIR / "clipboard_history.py").read_text(encoding="utf-8")
        self.assertIn("hdib_owned = False", clip_src)
        self.assertIn("if not hdc:", clip_src)

        # DeviceManager: empty revoke ignored, _revoked_ids & _devices bounded
        dm = device_manager.DeviceManager()
        self.assertFalse(dm.revoke_device("")["ok"])
        self.assertFalse(dm.is_revoked(""))
        for i in range(device_manager.DeviceManager.MAX_REVOKED_IDS + 20):
            dm.revoke_device(f"rev-{i}")
        self.assertLessEqual(len(dm._revoked_ids), device_manager.DeviceManager.MAX_REVOKED_IDS)
        for i in range(device_manager.DeviceManager.MAX_DEVICES + 10):
            dm.register_or_touch(f"dev-{i}", name=f"D{i}")
        self.assertLessEqual(len(dm._devices), device_manager.DeviceManager.MAX_DEVICES)

        # index.html: polling in-flight guard, logs dirty-check, mirror sequence guard
        idx_src = (DESKTOP_DIR / "ui" / "index.html").read_text(encoding="utf-8")
        self.assertIn("_statePollInFlight", idx_src)
        self.assertIn("lastLogsKey", idx_src)
        self.assertIn("_mirrorReqSeq", idx_src)

        # 9. Wave-4/5 fixes: HarmonyOS TLSSocketServer + strict TLS enforcement, PC TLS ctrl channel, CI dex/APK verification, HarmonyOS staleness gate
        tls_helper_ets = (REPO_ROOT / "harmony" / "entry" / "src" / "main" / "ets" / "core" / "TlsCertHelper.ets").read_text(encoding="utf-8")
        self.assertIn("export async function ensureSelfSignedTlsCert", tls_helper_ets)
        link_ets = (REPO_ROOT / "harmony" / "entry" / "src" / "main" / "ets" / "core" / "LinkServer.ets").read_text(encoding="utf-8")
        self.assertIn("constructTLSSocketServerInstance()", link_ets)
        self.assertIn("this.configureTls(DEFAULT_TLS_HTTP_PORT, bundle.certSha256, DEFAULT_TLS_CTRL_PORT)", link_ets)
        self.assertIn("await this.startTlsServers(filesDir)", link_ets)
        self.assertIn("readonly isTls: boolean;", link_ets)
        self.assertIn("ERR TLS_REQUIRED\\n", link_ets)
        self.assertIn("error: 'tls_required'", link_ets)
        self.assertIn("unauthInfo['tlsRequired'] = false;", link_ets)
        self.assertIn("postRemoteHarmonyCmdPinnedTls", link_ets)
        self.assertIn("constructTLSSocketInstance()", link_ets)
        self.assertIn("getRemoteCertificate()", link_ets)

        ci_yml = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        uses_refs = re.findall(r"uses:\s*([^\s#]+)", ci_yml)
        self.assertGreaterEqual(len(uses_refs), 4)
        for ref in uses_refs:
            self.assertRegex(ref, r"@[0-9a-f]{40}$", f"CI action not pinned to 40-char SHA: {ref}")
        self.assertIn("Build & verify mc_adb_grab.dex and Android APK (unsigned)", ci_yml)
        self.assertIn("python tools/mc_adb_grab/verify_equivalence.py", ci_yml)
        self.assertIn("zf.writestr('classes.dex', apk_dex)", ci_yml)
        self.assertIn("assets/tablet.css", ci_yml)
        self.assertIn("TLS control port locked", ci_yml)

        br_ps1 = (REPO_ROOT / "scripts" / "build_release.ps1").read_text(encoding="utf-8")
        self.assertIn('Rel = "Uninstall.exe"', br_ps1)
        self.assertIn("[switch]$AllowStaleHarmony", br_ps1)
        self.assertIn("Stale or missing HarmonyOS release package detected", br_ps1)

    def test_wave5_pinned_tls_ctrl_socket_behavior(self) -> None:
        """HIGH-3 behavioral test: connect_pinned_tls_socket enforces SHA-256 pinning and rejects wrong/empty fingerprints."""
        import socket as _sock
        import ssl as _ssl
        import tempfile
        import threading
        import lan_client
        import tls_cert

        with tempfile.TemporaryDirectory() as td:
            cert_path, key_path, fp = tls_cert.ensure_lan_tls_cert(td, ["127.0.0.1"])
            self.assertEqual(len(fp), 64)
            srv_ctx = _ssl.SSLContext(_ssl.PROTOCOL_TLS_SERVER)
            srv_ctx.minimum_version = _ssl.TLSVersion.TLSv1_2
            srv_ctx.load_cert_chain(certfile=cert_path, keyfile=key_path)

            srv = _sock.socket(_sock.AF_INET, _sock.SOCK_STREAM)
            srv.setsockopt(_sock.SOL_SOCKET, _sock.SO_REUSEADDR, 1)
            srv.bind(("127.0.0.1", 0))
            port = srv.getsockname()[1]
            srv.listen(4)
            srv.settimeout(3.0)

            received: list[str] = []

            def _accept_loop() -> None:
                for _ in range(2):
                    try:
                        conn, _ = srv.accept()
                    except OSError:
                        break
                    try:
                        with srv_ctx.wrap_socket(conn, server_side=True) as tls_c:
                            tls_c.settimeout(2.0)
                            data = tls_c.recv(1024).decode("utf-8", errors="replace").strip()
                            if data:
                                received.append(data)
                                tls_c.sendall(b"OK\n")
                    except Exception:
                        try:
                            conn.close()
                        except Exception:
                            pass

            t = threading.Thread(target=_accept_loop, daemon=True)
            t.start()
            try:
                # 1) Empty/malformed fingerprint rejected before connecting
                with self.assertRaises(_ssl.SSLError):
                    lan_client.connect_pinned_tls_socket("127.0.0.1", port, "", timeout=2.0)
                # 2) Valid matching fingerprint succeeds and exchanges AUTH/OK
                with lan_client.connect_pinned_tls_socket("127.0.0.1", port, fp, timeout=2.0) as cs:
                    cs.sendall(b"AUTH tok123 UDP=OFF\n")
                    reply = cs.recv(64).decode("utf-8").strip()
                    self.assertEqual(reply, "OK")
                # 3) Mismatched fingerprint fails closed with SSLError
                wrong_fp = ("0" if fp[0] != "0" else "1") + fp[1:]
                with self.assertRaises(_ssl.SSLError):
                    lan_client.connect_pinned_tls_socket("127.0.0.1", port, wrong_fp, timeout=2.0)
            finally:
                srv.close()
                t.join(timeout=2.0)
            self.assertEqual(received, ["AUTH tok123 UDP=OFF"])

        # Verify server.py wires CTRL_TLS_STREAM_PORT (19816) and connect_pinned_tls_socket in _pc_control_loop
        srv_src = (DESKTOP_DIR / "server.py").read_text(encoding="utf-8")
        self.assertIn("CTRL_TLS_STREAM_PORT = 19816", srv_src)
        self.assertIn("connect_pinned_tls_socket(connect_host, ctrl_port, tls_fp", srv_src)

    def test_wave6_harmony_peer_direct_endpoints_pinned_tls(self) -> None:
        """Wave 6 MEDIUM fix: all 6 Harmony-to-Harmony direct endpoints route via pinned TLS + 426 upgrade."""
        ls_src = (REPO_ROOT / "harmony" / "entry" / "src" / "main" / "ets" / "core" / "LinkServer.ets").read_text(
            encoding="utf-8"
        )
        self.assertIn("export interface PinnedTlsHttpResponse", ls_src)
        self.assertIn("public async requestPinnedTlsHttp(", ls_src)
        req_idx = ls_src.index("public async requestPinnedTlsHttp(")
        req_body = ls_src[req_idx:req_idx + 4500]
        self.assertIn("getRemoteCertificate()", req_body)
        self.assertIn("constantTimeHexEqual(actualFp, cleanFp)", req_body)
        self.assertLess(
            req_body.index("constantTimeHexEqual(actualFp, cleanFp)"),
            req_body.index("X-MyComputer-Token:"),
        )

        idx_src = (REPO_ROOT / "harmony" / "entry" / "src" / "main" / "ets" / "pages" / "Index.ets").read_text(
            encoding="utf-8"
        )
        self.assertIn("private async requestHarmonyPeer(", idx_src)
        helper_idx = idx_src.index("private async requestHarmonyPeer(")
        ring_idx = idx_src.index("private async ringHarmonyPeer(")
        helper_body = idx_src[helper_idx:ring_idx]
        self.assertIn("this.hmPeerTlsPort > 0 && this.hmPeerTlsSha256.length === 64", helper_body)
        self.assertIn("this.server.requestPinnedTlsHttp(", helper_body)
        self.assertIn("resp.responseCode === 426", helper_body)
        self.assertIn("refreshHarmonyPeerTlsFromInfo()", helper_body)

        # None of the 6 Harmony peer business methods may hardcode plaintext http://${this.hmPeerHost}
        six_methods = [
            "private async ringHarmonyPeer(",
            "private async pullHarmonyPeerClipboard(",
            "private async pushHarmonyPeerClipboard(",
            "private async refreshHarmonyPeerFiles(",
            "private async downloadHarmonyPeerFile(",
            "private async sendFileToHarmonyPeer(",
        ]
        end_marker = idx_src.index("private refreshBtDevices(")
        for i, sig in enumerate(six_methods):
            start = idx_src.index(sig)
            end = idx_src.index(six_methods[i + 1]) if i + 1 < len(six_methods) else end_marker
            body = idx_src[start:end]
            self.assertIn("this.requestHarmonyPeer(", body, f"{sig} must use requestHarmonyPeer")
            self.assertNotIn(
                "http://${this.hmPeerHost}",
                body,
                f"{sig} must not hardcode plaintext http://${{this.hmPeerHost}}",
            )

    def test_dist_hygiene_and_upload_release_whitelist(self) -> None:
        """Pre-release audit MEDIUM: dist/ hygiene whitelist + build_release archival + upload_release gate."""
        import hashlib
        import importlib.util
        import pathlib
        import tempfile

        spec = importlib.util.spec_from_file_location("upload_release_hygiene", REPO_ROOT / "scripts" / "upload_release.py")
        ur = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ur)

        ver = ur._read_version()
        allowed = [
            f"MyComputer-v{ver}-win64.zip",
            f"MyComputer-Setup-v{ver}-win64.exe",
            f"MyComputer-v{ver}-android.apk",
            f"MyComputer-v{ver}-harmony-release.zip",
            "SHA256SUMS.txt",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            td = pathlib.Path(tmp)
            (td / "archive").mkdir()
            (td / "archive" / "old.zip").write_bytes(b"old")
            lines = []
            for name in allowed:
                if name == "SHA256SUMS.txt":
                    continue
                (td / name).write_bytes(name.encode("utf-8"))
                lines.append(f"{hashlib.sha256(name.encode('utf-8')).hexdigest().upper()}  {name}")
            (td / "SHA256SUMS.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")

            # Clean dist passes both hygiene and checksum gates
            ur.verify_dist_hygiene(td, allowed)
            ur.verify_checksums_file(td, allowed)

            # Stray old-version zip or .app/.hap must be rejected
            stray = td / "MyComputer-v2.2.3-win64.zip"
            stray.write_bytes(b"stale")
            with self.assertRaises(RuntimeError):
                ur.verify_dist_hygiene(td, allowed)
            stray.unlink()

            stray_hap = td / "entry-default-signed.hap"
            stray_hap.write_bytes(b"hap")
            with self.assertRaises(RuntimeError):
                ur.verify_dist_hygiene(td, allowed)
            stray_hap.unlink()

            # Extra unwhitelisted entry in SHA256SUMS.txt must be rejected
            extra_hash = hashlib.sha256(b"extra").hexdigest().upper()
            (td / "SHA256SUMS.txt").write_text(
                "\n".join(lines + [f"{extra_hash}  MyComputer-v2.2.3-win64.zip"]) + "\n",
                encoding="utf-8",
            )
            with self.assertRaises(RuntimeError):
                ur.verify_checksums_file(td, allowed)

        # Static checks on build_release.ps1 and upload_release.py
        build_ps1 = (REPO_ROOT / "scripts" / "build_release.ps1").read_text(encoding="utf-8")
        self.assertIn("$AllowedDistFiles", build_ps1)
        self.assertIn("Archived stray dist file", build_ps1)
        upload_py = (REPO_ROOT / "scripts" / "upload_release.py").read_text(encoding="utf-8")
        self.assertIn("verify_dist_hygiene(dist_dir, asset_names)", upload_py)

        # Live repo dist/ hygiene gate when SHA256SUMS.txt exists
        repo_dist = REPO_ROOT / "dist"
        if (repo_dist / "SHA256SUMS.txt").is_file():
            ur.verify_dist_hygiene(repo_dist, allowed)


if __name__ == "__main__":
    unittest.main()
