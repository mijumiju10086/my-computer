import gzip
import hashlib
import json
import os
import unittest
import urllib.request

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _service_alive(url: str) -> bool:
    try:
        with _NO_PROXY_OPENER.open(url, timeout=1.5) as r:
            return r.status == 200
    except Exception:
        return False


class TestUiGeometryRegression(unittest.TestCase):
    """Live HTTP gzip, version handshake, parity, and UI invariant checks for 19800/19801."""

    def test_live_gzip_version_and_ui_invariants(self):
        if not (_service_alive("http://127.0.0.1:19801/") and _service_alive("http://127.0.0.1:19800/")):
            self.skipTest("Local My Computer server (19800/19801) not running")

        # 1. Verify 19801 gzip compression, Vary header, and byte-exact parity with repo tablet.html
        req = urllib.request.Request(
            "http://127.0.0.1:19801/",
            headers={"Accept-Encoding": "gzip"},
        )
        with _NO_PROXY_OPENER.open(req, timeout=3) as resp:
            self.assertEqual(resp.headers.get("Content-Encoding"), "gzip")
            self.assertIn("Accept-Encoding", resp.headers.get("Vary", ""))
            raw_gz = resp.read()
            self.assertLess(len(raw_gz), 100_000)
            decompressed = gzip.decompress(raw_gz)
            csp_hdr = resp.headers.get("Content-Security-Policy", "")

        repo_tablet_path = os.path.join(REPO_ROOT, "desktop", "ui", "tablet.html")
        with open(repo_tablet_path, "rb") as f:
            repo_tablet = f.read()
        tablet_text = decompressed.decode("utf-8")
        # Live server injects a per-response CSP nonce into <script> tags
        import re as _re
        m_nonce = _re.search(r"'nonce-([^']+)'", csp_hdr)
        if m_nonce:
            nonce_val = m_nonce.group(1)
            self.assertIn(f'<script nonce="{nonce_val}">', tablet_text)
            normalized = _re.sub(
                rf'<script nonce="{_re.escape(nonce_val)}">',
                "<script>",
                tablet_text,
            ).encode("utf-8")
        else:
            normalized = decompressed
        self.assertEqual(
            hashlib.sha256(normalized).hexdigest(),
            hashlib.sha256(repo_tablet).hexdigest(),
        )
        for marker in (
            "connDiagCard",
            "connDiagLine",
            "renderConnDiagSummary",
            "btnCollapseMouseBtns",
            "portraitKbInput",
            "landscape-top-bar",
        ):
            self.assertIn(marker, tablet_text)

        # 2. Verify /api/info returns serverVersion
        with _NO_PROXY_OPENER.open("http://127.0.0.1:19801/api/info", timeout=3) as resp:
            info = json.loads(resp.read().decode("utf-8"))
            self.assertIn("serverVersion", info)
            self.assertRegex(info["serverVersion"], r"^\d+\.\d+\.\d+")

        # 3. Verify 19800 PC UI is live and retains 2-column QR grid
        with _NO_PROXY_OPENER.open("http://127.0.0.1:19800/", timeout=3) as resp:
            live_pc = resp.read().decode("utf-8", errors="ignore")
        self.assertGreater(len(live_pc), 100_000)
        self.assertIn("grid-template-columns", live_pc)
        self.assertIn("bgPresetGrid", live_pc)


if __name__ == "__main__":
    unittest.main()
