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

        # Dynamic scan of JSON.stringify({...}) literal keys across HarmonyOS .ets sources
        ets_root = REPO_ROOT / "harmony/entry/src/main/ets"
        scanned_keys: set[str] = set()
        for ets_file in sorted(ets_root.rglob("*.ets")):
            src = ets_file.read_text(encoding="utf-8")
            for m in re.finditer(r"JSON\.stringify\(\s*\{([^}]*)\}\s*\)", src, re.DOTALL):
                body = m.group(1)
                for km in re.finditer(r"(?:^|,|\n)\s*([A-Za-z_][A-Za-z0-9_]*)\s*:", body):
                    scanned_keys.add(km.group(1))
        dyn_missing = sorted(scanned_keys - tokens)
        self.assertEqual(dyn_missing, [], f"JSON.stringify keys missing from obfuscation-rules.txt: {dyn_missing}")

    def test_h03_appstate_persists_tls_lock_across_clients(self) -> None:
        import server

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = pathlib.Path(tmp) / "config.json"
            with mock.patch.object(server, "CONFIG_DIR", tmp), mock.patch.object(server, "CONFIG_FILE", str(cfg_path)):
                st = server.AppState()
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

    def test_h03_android_all_requests_routed_through_open_conn(self) -> None:
        java = (REPO_ROOT / "android_tablet/src/com/pivotlink/tablet/TabletPointerReceiver.java").read_text(
            encoding="utf-8"
        )
        raw_http_urls = re.findall(r'new URL\("http://" \+ host \+ ":" \+ PHONE_HTTP_PORT', java)
        self.assertEqual(len(raw_http_urls), 1, f"only openPhoneHttpConnection should build raw http URL, got {raw_http_urls}")
        self.assertIn("recordPhoneTlsInfo(res);", java)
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

        st = server.AppState()
        self.assertFalse(st._udp_stop_event.is_set())
        with mock.patch.object(st, "close_ctrl_connection") as mock_close:
            st.shutdown()
        self.assertTrue(st._udp_stop_event.is_set())
        mock_close.assert_called_once()

    def test_l01_third_party_notices_no_local_paths(self) -> None:
        notices = (REPO_ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
        self.assertNotIn("D:\\Work", notices)
        self.assertNotIn("F:\\ai信息", notices)
        self.assertIn("tools/mc_adb_grab/", notices)

    def test_l02_server_csp_ignores_script_inside_js_body(self) -> None:
        import server_csp

        sample = '<html><script>const s = "<script>alert(1)</script>";</script></html>'
        out = server_csp.inject_script_nonces(sample, "NONCE123")
        self.assertIn('<script nonce="NONCE123">', out)
        self.assertIn('const s = "<script>alert(1)</script>";', out)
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

        cases = [
            '<html><script>const a = "</script><script>alert(1)</script>";</script></html>',
            "<html><script>const a = '</script><script>alert(1)</script>';</script></html>",
            "<html><script>const a = `</script><script>alert(1)</script>`;</script></html>",
            "<html><script>// </script><script>alert(1)</script>\nconst ok = 1;</script></html>",
            "<html><script>/* </script><script>alert(1)</script> */ const ok = 1;</script></html>",
        ]
        for idx, sample in enumerate(cases):
            out = server_csp.inject_script_nonces(sample, "NONCE999")
            self.assertEqual(
                out.count('nonce="NONCE999"'),
                1,
                f"case {idx} mis-injected nonce: {out}",
            )

    def test_20af61e_h03_phone_tls_config_persistence_and_mismatch(self) -> None:
        import server

        fp1 = "d" * 64
        fp2 = "e" * 64
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = pathlib.Path(tmp) / "config.json"
            with mock.patch.object(server, "CONFIG_DIR", tmp), mock.patch.object(server, "CONFIG_FILE", str(cfg_path)):
                st = server.AppState()
                st.host = "192.168.1.88"
                st.port = 19810
                st.token = "tok88"
                st._update_phone_tls("192.168.1.88", 19815, fp1)
                self.assertEqual(st.phone_tls_cert_sha256.upper(), fp1.upper())
                self.assertTrue(st.phone_tls_locked)

                # Fingerprint mismatch must be rejected
                with self.assertRaises(ValueError):
                    st._update_phone_tls("192.168.1.88", 19815, fp2)

                # Reload from disk preserves TLS lock fields
                st2 = server.AppState()
                st2.load_config()
                self.assertEqual(st2.phone_tls_port, 19815)
                self.assertEqual(st2.phone_tls_cert_sha256.upper(), fp1.upper())
                self.assertTrue(st2.phone_tls_locked)
                self.assertEqual(st2._phone_tls_host, "192.168.1.88")

                # Reset clears all TLS lock fields
                st2.reset_phone_tls()
                self.assertEqual(st2.phone_tls_port, 0)
                self.assertEqual(st2.phone_tls_cert_sha256, "")
                self.assertFalse(st2.phone_tls_locked)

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
        self.assertIn("!prevHost.equals(host)", m_saved.group(1))
        self.assertIn(".remove(KEY_TLS_LOCKED)", m_saved.group(1))

    def test_20af61e_m03_harmony_pair_requires_ca_path(self) -> None:
        ets = (REPO_ROOT / "harmony/entry/src/main/ets/pages/Index.ets").read_text(encoding="utf-8")
        self.assertIn("if (this.pcHttpsPort > 0 && this.pcTlsCaPath.length > 0)", ets)


if __name__ == "__main__":
    unittest.main()
