import gzip
import os
import sys
import tempfile
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
DESKTOP_DIR = os.path.join(REPO_ROOT, "desktop")
if DESKTOP_DIR not in sys.path:
    sys.path.insert(0, DESKTOP_DIR)

from http_utils import GzipFileCache, SlidingWindowRateLimiter, read_app_version


class TestP1Hardening(unittest.TestCase):
    def test_gzip_file_cache_compression_and_invalidation(self):
        cache = GzipFileCache(min_bytes=128)
        with tempfile.TemporaryDirectory() as td:
            fp = os.path.join(td, "sample.html")
            payload1 = ("<html><body>" + "hello pivotlink " * 200 + "</body></html>").encode("utf-8")
            with open(fp, "wb") as f:
                f.write(payload1)

            raw1, gz1 = cache.get(fp, "gzip, deflate")
            self.assertTrue(gz1)
            self.assertLess(len(raw1), len(payload1))
            self.assertEqual(gzip.decompress(raw1), payload1)

            # Respect q=0 opt-out
            raw_no, gz_no = cache.get(fp, "gzip;q=0, identity")
            self.assertFalse(gz_no)
            self.assertEqual(raw_no, payload1)

            # Invalidate automatically when file content/size changes
            payload2 = ("<html><body>" + "updated content " * 260 + "</body></html>").encode("utf-8")
            with open(fp, "wb") as f:
                f.write(payload2)
            raw2, gz2 = cache.get(fp, "gzip")
            self.assertTrue(gz2)
            self.assertEqual(gzip.decompress(raw2), payload2)

    def test_sliding_window_rate_limiter_429_and_reset(self):
        limiter = SlidingWindowRateLimiter(max_requests=3, window_sec=60.0)
        t = 1000.0

        for _ in range(3):
            ok, retry = limiter.allow("10.0.0.5", now=t)
            self.assertTrue(ok)
            self.assertEqual(retry, 0)

        ok4, retry4 = limiter.allow("10.0.0.5", now=t)
        self.assertFalse(ok4)
        self.assertGreater(retry4, 0)

        # Different IP is unaffected
        ok_other, _ = limiter.allow("10.0.0.6", now=t)
        self.assertTrue(ok_other)

        # Reset clears bucket (used on successful pair)
        limiter.reset("10.0.0.5")
        ok_after_reset, _ = limiter.allow("10.0.0.5", now=t)
        self.assertTrue(ok_after_reset)

        # Advance window past expiry
        for _ in range(2):
            limiter.allow("10.0.0.5", now=t)
        ok_block, _ = limiter.allow("10.0.0.5", now=t)
        self.assertFalse(ok_block)
        ok_expired, _ = limiter.allow("10.0.0.5", now=t + 61.0)
        self.assertTrue(ok_expired)

    def test_read_app_version_matches_server(self):
        ver = read_app_version(DESKTOP_DIR)
        self.assertRegex(ver, r"^\d+\.\d+\.\d+")

    def test_tablet_server_wires_gzip_rate_limit_and_version(self):
        with open(os.path.join(DESKTOP_DIR, "tablet_server.py"), "r", encoding="utf-8") as f:
            src = f.read()
        self.assertIn("_HTML_GZIP_CACHE", src)
        self.assertIn("PAIR_RATE_LIMITER", src)
        self.assertIn('"serverVersion": SERVER_VERSION', src)
        self.assertIn("Content-Encoding", src)
        self.assertIn("429", src)

    def test_upload_streaming_and_transfer_status_invariants(self):
        with open(os.path.join(DESKTOP_DIR, "lan_client.py"), "r", encoding="utf-8") as f:
            lan_src = f.read()
        self.assertIn("f.read(262144)", lan_src)
        self.assertIn("upload_timeout = max(60.0", lan_src)

        with open(os.path.join(DESKTOP_DIR, "server.py"), "r", encoding="utf-8") as f:
            srv_src = f.read()
        for token in (
            "def start_transfer(",
            "def update_transfer(",
            "def get_transfers(",
            '"transfers": STATE.get_transfers()',
            '"remoteVerified"',
            "on_progress=_on_prog",
        ):
            self.assertIn(token, srv_src)

        with open(os.path.join(DESKTOP_DIR, "ui", "index.html"), "r", encoding="utf-8") as f:
            idx_src = f.read()
        for token in (
            "function renderTransferList(",
            "status.dataset.busy = '1'",
            "homeTransferList",
            "filesTransferList",
            "手机已确认接收",
            "escapeHtml(t.name)",
        ):
            self.assertIn(token, idx_src)
        self.assertNotIn("esc(t.name)", idx_src)

    def test_android_and_web_transfer_hardening(self):
        repo_root = os.path.abspath(os.path.join(DESKTOP_DIR, ".."))
        with open(os.path.join(repo_root, "android_tablet", "src", "com", "pivotlink", "tablet", "MainActivity.java"), "r", encoding="utf-8") as f:
            java_src = f.read()
        for token in (
            "computeTransferReadTimeoutMs(",
            "notifyWebUploadProgress(",
            "window.__onSharedUploadProgress",
            "new byte[262144]",
            "setReadTimeout(120000)",
        ):
            self.assertIn(token, java_src)
        self.assertGreaterEqual(java_src.count("new byte[262144]"), 6)
        self.assertGreaterEqual(java_src.count("canonOut.startsWith(canonDir + File.separator)"), 2)

        with open(os.path.join(DESKTOP_DIR, "ui", "tablet.html"), "r", encoding="utf-8") as f:
            tab_src = f.read()
        for token in (
            "let __uploadingToPc = false;",
            "uploadSingleFileXhr",
            "xhr.upload.onprogress",
            "window.__onSharedUploadProgress",
            "上传失败（0/",
            "电脑已确认保存",
        ):
            self.assertIn(token, tab_src)

        with open(os.path.join(DESKTOP_DIR, "tablet_server.py"), "r", encoding="utf-8") as f:
            ts_src = f.read()
        self.assertIn("self.rfile.read(min(524288, remaining))", ts_src)
        self.assertIn("chunk = f.read(524288)", ts_src)
        self.assertIn('"remoteVerified": True', ts_src)

    def test_latency_optimization_invariants(self):
        repo_root = os.path.abspath(os.path.join(DESKTOP_DIR, ".."))
        with open(os.path.join(DESKTOP_DIR, "dxgi_capture.py"), "r", encoding="utf-8") as f:
            dxgi_src = f.read()
        self.assertIn("SetStretchBltMode(self._hdc_clean, 3)", dxgi_src)
        self.assertNotIn("HALFTONE if quality >= 75", dxgi_src)
        self.assertIn("_cursor_state_unlocked", dxgi_src)
        self.assertIn("self._last_cursor_state", dxgi_src)

        with open(os.path.join(DESKTOP_DIR, "screen_stream.py"), "r", encoding="utf-8") as f:
            ss_src = f.read()
        self.assertIn("SetStretchBltMode(hdc_mem, COLORONCOLOR)", ss_src)
        self.assertNotIn("HALFTONE if qual >= 75", ss_src)
        self.assertIn("dx_timeout = 0 if", ss_src)

        with open(os.path.join(repo_root, "android_tablet", "src", "com", "pivotlink", "tablet", "MainActivity.java"), "r", encoding="utf-8") as f:
            java_src = f.read()
        self.assertIn("serializeCmdTask", java_src)
        self.assertIn('batchSb.append("{\\"cmds\\":[")', java_src)

    def test_cold_start_warmup_tail_latency_and_reconnect_invariants(self):
        repo_root = os.path.abspath(os.path.join(DESKTOP_DIR, ".."))
        with open(os.path.join(DESKTOP_DIR, "dxgi_capture.py"), "r", encoding="utf-8") as f:
            dxgi_src = f.read()
        for token in (
            "def warmup_dxgi(",
            "def _encode_from_staging_unlocked(",
            "self._staging_valid",
        ):
            self.assertIn(token, dxgi_src)

        with open(os.path.join(DESKTOP_DIR, "tablet_server.py"), "r", encoding="utf-8") as f:
            ts_src = f.read()
        for token in (
            "_bg_warmup_dxgi",
            "socket.SO_KEEPALIVE",
            "if write_ms > 45.0:",
            "self.connection.settimeout(2.0)",
        ):
            self.assertIn(token, ts_src)

        with open(os.path.join(DESKTOP_DIR, "ui", "tablet.html"), "r", encoding="utf-8") as f:
            tab_src = f.read()
        for token in (
            "dispCanvasWatchdog",
            "scheduleCanvasReconnect",
            "window.addEventListener('online'",
            "lastFrameTs",
        ):
            self.assertIn(token, tab_src)

        with open(os.path.join(repo_root, "android_tablet", "src", "com", "pivotlink", "tablet", "MainActivity.java"), "r", encoding="utf-8") as f:
            java_src = f.read()
        for token in (
            "final int maxAttempts = nonIdempotent ? 1 : 2;",
            "java.io.EOFException",
            "conn.setConnectTimeout(1200);",
            "conn.setReadTimeout(1500);",
        ):
            self.assertIn(token, java_src)


if __name__ == "__main__":
    unittest.main()
