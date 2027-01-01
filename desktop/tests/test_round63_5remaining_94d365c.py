"""Regression tests for the 5 remaining audit 94d365c items (M-02, M-06, M-07, L-02, L-04)."""
from __future__ import annotations

import ast
import pathlib
import subprocess
import sys
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
DESKTOP_DIR = REPO_ROOT / "desktop"
if str(DESKTOP_DIR) not in sys.path:
    sys.path.insert(0, str(DESKTOP_DIR))


class TestRound63FiveRemaining94d365c(unittest.TestCase):
    def test_m02_desktop_tls_upgrade_and_anti_downgrade(self) -> None:
        import lan_client

        self.assertEqual(lan_client.DEFAULT_TLS_PORT, 19815)
        cli = lan_client.PivotLinkClient(host="127.0.0.1", port=19810, token="t")
        fp1 = "a" * 64
        fp2 = "b" * 64
        cli._record_tls_info({"tlsPort": 19815, "tlsCertSha256": fp1})
        self.assertEqual(cli.tls_port, 19815)
        self.assertEqual(cli.tls_cert_sha256, fp1.upper())
        self.assertTrue(cli.tls_locked)

        # Fingerprint change must be rejected (anti-MITM)
        with self.assertRaises(Exception):
            cli._record_tls_info({"tlsPort": 19815, "tlsCertSha256": fp2})

        # Dropping TLS after lock must be rejected (anti-downgrade)
        with self.assertRaises(Exception):
            cli._record_tls_info({"ok": True, "service": "pivotlink"})

    def test_m02_harmony_and_android_tls_markers(self) -> None:
        link_ets = (REPO_ROOT / "harmony/entry/src/main/ets/core/LinkServer.ets").read_text(encoding="utf-8")
        self.assertIn("DEFAULT_TLS_HTTP_PORT: number = 19815", link_ets)
        self.assertIn("DEFAULT_TLS_CTRL_PORT: number = 19816", link_ets)
        self.assertIn("public configureTls(", link_ets)
        self.assertIn("tlsCertSha256", link_ets)

        tab_java = (REPO_ROOT / "android_tablet/src/com/pivotlink/tablet/TabletPointerReceiver.java").read_text(
            encoding="utf-8"
        )
        self.assertIn("openPhoneHttpConnection", tab_java)
        self.assertIn("openPairHttpConnection", tab_java)
        self.assertIn("buildPinnedSocketFactory", tab_java)
        self.assertIn("KEY_TLS_LOCKED", tab_java)

    def test_m06_vdd_manager_split(self) -> None:
        import vdd_manager
        import vdd_scripts

        self.assertTrue(callable(vdd_scripts.build_vdd_install_script))
        self.assertTrue(callable(vdd_manager._write_vdd_install_script))
        vdd_lines = len((DESKTOP_DIR / "vdd_manager.py").read_text(encoding="utf-8").splitlines())
        self.assertLess(vdd_lines, 900, f"expected vdd_manager.py split below 900 lines, got {vdd_lines}")

    def test_m07_mc_adb_grab_reproducible_source(self) -> None:
        tool_dir = REPO_ROOT / "tools/mc_adb_grab"
        self.assertTrue((tool_dir / "McGrab.java").is_file())
        self.assertTrue((tool_dir / "build.ps1").is_file())
        verify_py = tool_dir / "verify_equivalence.py"
        self.assertTrue(verify_py.is_file())
        proc = subprocess.run(
            [sys.executable, str(verify_py)],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("equivalence OK", proc.stdout)

    def test_l02_obfuscation_enabled_and_arkts_fixes(self) -> None:
        bp = (REPO_ROOT / "harmony/entry/build-profile.json5").read_text(encoding="utf-8")
        self.assertIn('"enable": true', bp)
        pm = (REPO_ROOT / "harmony/entry/src/main/ets/core/PairingManager.ets").read_text(encoding="utf-8")
        self.assertIn("export interface PinAttemptEntry", pm)
        self.assertIn("export interface PairPinResult", pm)
        ld = (REPO_ROOT / "harmony/entry/src/main/ets/core/LanDiscovery.ets").read_text(encoding="utf-8")
        self.assertIn("import { util } from '@kit.ArkTS';", ld)
        ls = (REPO_ROOT / "harmony/entry/src/main/ets/core/LinkServer.ets").read_text(encoding="utf-8")
        self.assertIn("const injector = this.uinput;", ls)

    def test_l04_no_silent_except_pass_in_desktop(self) -> None:
        silent_hits = []
        for p in sorted(DESKTOP_DIR.glob("*.py")):
            tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
            for node in ast.walk(tree):
                if isinstance(node, ast.ExceptHandler):
                    if len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
                        exc_name = ast.unparse(node.type) if node.type else "<bare>"
                        if exc_name != "KeyboardInterrupt":
                            silent_hits.append((p.name, node.lineno, exc_name))
        self.assertEqual(silent_hits, [], f"unexpected silent except:pass: {silent_hits}")


if __name__ == "__main__":
    unittest.main()
