"""
PivotLink Geek Enhancement Bridge (Optional HDC Module — Default OFF).
Provides power-user capabilities when USB or Wireless HDC is available:
- Automatic HDC binary & target detection (USB + Wireless TCP)
- One-click USB -> Wireless HDC switch (tmode port 5555 + tconn)
- Incremental photo & screenshot sync via HarmonyOS `mediatool`
- Live screen preview (`snapshot_display`) + mouse/touch/keyboard remote control (`uinput`)
"""
from __future__ import annotations
import logging as _mc_logging
_mc_logger = _mc_logging.getLogger(__name__)

import atexit
import base64
import io
import os
import re
import shutil
import struct
import subprocess
import tempfile
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from usb_bridge import find_adb, list_adb_devices

_HARMONY_TO_ANDROID_KEY: Dict[int, int] = {
    2: 4,      # Back
    1: 3,      # Home
    18: 26,    # Power
    2078: 187, # Recents / Menu (KEYCODE_APP_SWITCH)
    2054: 66,  # Enter
    2055: 67,  # Backspace
}

try:
    from PIL import Image
except Exception:
    Image = None  # type: ignore

CANDIDATE_HDC_PATHS = [
    r"D:\Apps\HarmonyOS-CLT\toolchains\hdc.EXE",
    r"D:\Program Files\Huawei\DevEco Studio\sdk\default\openharmony\toolchains\hdc.exe",
    r"C:\Program Files\Huawei\DevEco Studio\sdk\default\openharmony\toolchains\hdc.exe",
]

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"}
_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _shq(s: str) -> str:
    """POSIX single-quote escaping safe for remote /bin/sh."""
    return "'" + str(s).replace("'", "'\"'\"'") + "'"


def find_hdc() -> str:
    for p in CANDIDATE_HDC_PATHS:
        if os.path.exists(p):
            return p
    found = shutil.which("hdc")
    return found or ""


def _parse_jpeg_size(data: bytes) -> Optional[Tuple[int, int]]:
    """Parse width and height from JPEG SOF0/SOF1/SOF2 markers without external deps."""
    n = len(data)
    if n < 24 or data[0] != 0xFF or data[1] != 0xD8:
        return None
    i = 2
    while i + 8 < n:
        if data[i] != 0xFF:
            i += 1
            continue
        while i < n and data[i] == 0xFF:
            i += 1
        if i >= n:
            break
        marker = data[i]
        i += 1
        if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
            continue
        if i + 2 > n:
            break
        seg_len = (data[i] << 8) | data[i + 1]
        if seg_len < 2 or i + seg_len > n:
            break
        if marker == 0xDA:
            break
        if marker in (0xC0, 0xC1, 0xC2) and seg_len >= 7:
            h = (data[i + 3] << 8) | data[i + 4]
            w = (data[i + 5] << 8) | data[i + 6]
            if 64 <= w <= 8192 and 64 <= h <= 8192:
                return w, h
            return None
        i += seg_len
    return None


class _StreamSession:
    """Per-device independent screen stream session (allows concurrent multi-device popout windows)."""
    def __init__(self, backend: str, target: str) -> None:
        self.backend = backend
        self.target = target
        self.dev_key = f"{backend}:{target}"
        self.lock = threading.Lock()
        self.frame_cond = threading.Condition(self.lock)
        self.proc: Optional[subprocess.Popen] = None
        self.thread: Optional[threading.Thread] = None
        self.mode: str = ""
        self.seq: int = 0
        self.last_frame: Optional[bytes] = None
        self.last_frame_ts: float = 0.0
        self.last_use: float = time.time()
        self.stop_flag: bool = False


class GeekBridge:
    def __init__(self, synced_photos_dir: str) -> None:
        self.hdc_path: str = find_hdc()
        self.adb_path: str = find_adb()
        self.synced_photos_dir = synced_photos_dir
        self.thumb_dir = os.path.join(synced_photos_dir, ".thumbs")
        try:
            os.makedirs(self.synced_photos_dir, exist_ok=True)
            os.makedirs(self.thumb_dir, exist_ok=True)
        except OSError:
            import tempfile
            self.synced_photos_dir = os.path.join(tempfile.gettempdir(), "MyComputer", "synced_photos")
            self.thumb_dir = os.path.join(self.synced_photos_dir, ".thumbs")
            os.makedirs(self.synced_photos_dir, exist_ok=True)
            os.makedirs(self.thumb_dir, exist_ok=True)

        self._lock = threading.Lock()
        self._screen_lock = threading.Lock()
        self.screen_width: int = 1280
        self.screen_height: int = 2832
        self._device_sizes: Dict[str, Tuple[int, int]] = {}
        self._last_frame: Optional[bytes] = None
        self._last_frame_ts: float = 0.0
        self._cached_target: Optional[str] = None
        self._cached_backend: str = ""
        self._cached_target_ts: float = 0.0
        self._selected_device_id: str = ""
        self._last_wireless_hdc_addr: str = ""
        self._last_auto_hdc_probe_ts: float = 0.0
        self._shell_lock = threading.Lock()
        self._shell_proc: Optional[subprocess.Popen] = None
        self._shell_key: Tuple[str, str] = ("", "")
        # Per-device screen stream sessions (allows concurrent phone + tablet windows without killing each other)
        self._sessions_lock = threading.Lock()
        self._sessions: Dict[str, _StreamSession] = {}
        self._quality_mode: str = "fast"
        self._pushed_dex_targets: set = set()
        self._dex_push_lock = threading.Lock()
        atexit.register(self.close)

    def _run(self, args: List[str], timeout: float = 15.0) -> Tuple[int, str, str]:
        if not self.hdc_path:
            self.hdc_path = find_hdc()
        if not self.hdc_path:
            return -1, "", "未找到 hdc 工具"
        try:
            res = subprocess.run(
                [self.hdc_path, *args],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                creationflags=_CREATE_NO_WINDOW,
            )
            return res.returncode, res.stdout.strip(), res.stderr.strip()
        except subprocess.TimeoutExpired:
            return -2, "", "HDC 命令超时"
        except Exception as e:
            return -3, "", str(e)

    def _run_adb(self, args: List[str], timeout: float = 15.0) -> Tuple[int, str, str]:
        if not self.adb_path:
            self.adb_path = find_adb()
        if not self.adb_path:
            return -1, "", "未找到 adb 工具"
        try:
            res = subprocess.run(
                [self.adb_path, *args],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                creationflags=_CREATE_NO_WINDOW,
            )
            return res.returncode, res.stdout.strip(), res.stderr.strip()
        except subprocess.TimeoutExpired:
            return -2, "", "ADB 命令超时"
        except Exception as e:
            return -3, "", str(e)

    def list_targets(self) -> List[str]:
        rc, out, _ = self._run(["list", "targets"], timeout=6.0)
        if rc != 0:
            return []
        return [
            line.strip()
            for line in out.splitlines()
            if line.strip() and line.strip() != "[Empty]"
        ]

    def list_adb_targets(self) -> List[str]:
        if not self.adb_path:
            self.adb_path = find_adb()
        if not self.adb_path:
            return []
        return list_adb_devices(self.adb_path)

    def list_all_devices(self) -> List[Dict[str, str]]:
        out: List[Dict[str, str]] = []
        for t in self.list_targets():
            mode = "无线" if ":" in t else "USB"
            out.append({
                "id": f"hdc:{t}",
                "backend": "hdc",
                "serial": t,
                "label": f"鸿蒙设备 · {t} ({mode} HDC)",
            })
        for t in self.list_adb_targets():
            mode = "无线" if ":" in t else "USB"
            out.append({
                "id": f"adb:{t}",
                "backend": "adb",
                "serial": t,
                "label": f"安卓平板/手机 · {t} ({mode} ADB)",
            })
        return out

    def _detach_shell_locked(self) -> Optional[subprocess.Popen]:
        proc = self._shell_proc
        self._shell_proc = None
        self._shell_key = ("", "")
        return proc

    @classmethod
    def _close_shell_proc(cls, proc: Optional[subprocess.Popen]) -> None:
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except Exception as _exc:
            _mc_logger.debug("suppressed %s at geek_bridge.py:248: %s", type(_exc).__name__, _exc)
        cls._terminate_proc(proc)

    @staticmethod
    def _terminate_proc(proc: Optional[subprocess.Popen]) -> None:
        if proc is None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
                proc.wait(timeout=1.0)
            except Exception as _exc:
                _mc_logger.debug("suppressed %s at geek_bridge.py:263: %s", type(_exc).__name__, _exc)
        except Exception as _exc:
            _mc_logger.debug("suppressed %s at geek_bridge.py:265: %s", type(_exc).__name__, _exc)

    def _get_session(self, backend: str, target: str) -> _StreamSession:
        dev_key = f"{backend}:{target}"
        with self._sessions_lock:
            sess = self._sessions.get(dev_key)
            if sess is None:
                sess = _StreamSession(backend, target)
                self._sessions[dev_key] = sess
            return sess

    def _stop_session(self, sess: _StreamSession) -> None:
        with sess.lock:
            sess.stop_flag = True
            proc = sess.proc
            sess.proc = None
            sess.mode = ""
            sess.frame_cond.notify_all()
        self._terminate_proc(proc)

    def _stop_all_sessions(self) -> None:
        with self._sessions_lock:
            sessions = list(self._sessions.values())
        for sess in sessions:
            self._stop_session(sess)

    def close(self) -> None:
        with self._shell_lock:
            proc = self._detach_shell_locked()
        self._close_shell_proc(proc)
        self._stop_all_sessions()

    def _restore_device_size(self, backend: str, serial: Optional[str]) -> None:
        if not serial:
            return
        dev_id = f"{backend}:{serial}"
        cached = self._device_sizes.get(dev_id)
        if cached:
            self.screen_width, self.screen_height = cached
        elif backend == "adb":
            self.screen_width, self.screen_height = 2560, 1600
        else:
            self.screen_width, self.screen_height = 1280, 2832

    def invalidate_target_cache(self) -> None:
        self._cached_target = None
        self._cached_backend = ""
        self._cached_target_ts = 0.0
        with self._shell_lock:
            proc = self._detach_shell_locked()
        self._close_shell_proc(proc)
        self._stop_all_sessions()

    def select_device(self, device_id: str) -> Dict[str, Any]:
        self._selected_device_id = str(device_id or "").strip()
        self.invalidate_target_cache()
        backend, serial = self.active_device(force_refresh=True)
        return {
            "ok": bool(serial),
            "activeBackend": backend,
            "activeTarget": serial,
            "activeDeviceId": f"{backend}:{serial}" if serial else "",
        }

    def active_device(self, force_refresh: bool = False) -> Tuple[str, Optional[str]]:
        now = time.time()
        if not force_refresh and self._cached_target and (now - self._cached_target_ts) < 20.0:
            return self._cached_backend, self._cached_target
        devices = self.list_all_devices()
        if not devices:
            self._cached_target = None
            self._cached_backend = ""
            self._cached_target_ts = now
            return "", None
        chosen = None
        if self._selected_device_id:
            for d in devices:
                if d["id"] == self._selected_device_id or d["serial"] == self._selected_device_id:
                    chosen = d
                    break
        if chosen is None:
            # Prefer USB over Wi-Fi, then HDC / ADB
            usb_devs = [d for d in devices if ":" not in d["serial"]]
            chosen = usb_devs[0] if usb_devs else devices[0]
        self._cached_backend = chosen["backend"]
        self._cached_target = chosen["serial"]
        self._cached_target_ts = now
        self._restore_device_size(self._cached_backend, self._cached_target)
        return self._cached_backend, self._cached_target

    def active_target(self, force_refresh: bool = False) -> Optional[str]:
        _, target = self.active_device(force_refresh=force_refresh)
        return target

    def _tcp_port_open(self, host: str, port: int, timeout: float = 0.28) -> bool:
        import socket
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(timeout)
        try:
            return s.connect_ex((host, port)) == 0
        except Exception:
            return False
        finally:
            try:
                s.close()
            except Exception as _exc:
                _mc_logger.debug("suppressed %s at geek_bridge.py:371: %s", type(_exc).__name__, _exc)

    def auto_connect_hdc_wireless(self, fallback_ip: str = "", force: bool = False) -> Optional[str]:
        now = time.time()
        if not force and (now - self._last_auto_hdc_probe_ts) < 6.0:
            return None
        self._last_auto_hdc_probe_ts = now
        candidates: List[str] = []
        if self._last_wireless_hdc_addr:
            candidates.append(self._last_wireless_hdc_addr)
        ip_clean = str(fallback_ip or "").strip()
        if ip_clean and re.match(r"^\d{1,3}(\.\d{1,3}){3}$", ip_clean):
            addr5555 = f"{ip_clean}:5555"
            if addr5555 not in candidates:
                candidates.append(addr5555)
        for addr in candidates:
            if ":" not in addr:
                continue
            h, p_str = addr.rsplit(":", 1)
            try:
                p_num = int(p_str)
            except ValueError:
                continue
            if not self._tcp_port_open(h, p_num, timeout=0.28):
                continue
            rc, out, _ = self._run(["tconn", addr], timeout=6.0)
            if rc == 0 and ("OK" in out or "already" in out.lower() or addr in self.list_targets()):
                self._last_wireless_hdc_addr = addr
                self.invalidate_target_cache()
                return addr
        return None

    def set_quality_mode(self, mode: str) -> Dict[str, Any]:
        normalized = "sharp" if str(mode or "").strip().lower() == "sharp" else "fast"
        changed = False
        with self._sessions_lock:
            if self._quality_mode != normalized:
                self._quality_mode = normalized
                changed = True
        if changed:
            self._stop_all_sessions()
        return {"ok": True, "qualityMode": self._quality_mode}

    def status(self, fallback_ip: str = "") -> Dict[str, Any]:
        hdc_targets = self.list_targets()
        if not hdc_targets and (fallback_ip or self._last_wireless_hdc_addr):
            if self.auto_connect_hdc_wireless(fallback_ip):
                hdc_targets = self.list_targets()
        adb_targets = self.list_adb_targets()
        devices = []
        for t in hdc_targets:
            mode = "无线" if ":" in t else "USB"
            devices.append({"id": f"hdc:{t}", "backend": "hdc", "serial": t, "label": f"鸿蒙设备 · {t} ({mode} HDC)"})
        for t in adb_targets:
            mode = "无线" if ":" in t else "USB"
            devices.append({"id": f"adb:{t}", "backend": "adb", "serial": t, "label": f"安卓平板/手机 · {t} ({mode} ADB)"})
        usb_targets = [t for t in hdc_targets if ":" not in t]
        wifi_targets = [t for t in hdc_targets if ":" in t]
        backend, active = self.active_device(force_refresh=False)
        if not active and devices:
            backend, active = self.active_device(force_refresh=True)
        return {
            "ok": True,
            "available": bool(self.hdc_path or self.adb_path),
            "hdcPath": self.hdc_path,
            "adbAvailable": bool(self.adb_path),
            "targets": hdc_targets,
            "adbTargets": adb_targets,
            "devices": devices,
            "usbTargets": usb_targets,
            "wifiTargets": wifi_targets,
            "activeBackend": backend,
            "activeTarget": active,
            "activeDeviceId": f"{backend}:{active}" if active else "",
            "connected": bool(active),
            "screenWidth": self.screen_width,
            "screenHeight": self.screen_height,
            "qualityMode": self._quality_mode,
        }

    def enable_wireless(self, ip: str, port: int = 5555, pair_code: str = "") -> Dict[str, Any]:
        raw = str(ip or "").strip()
        if ":" in raw:
            host_part, port_part = raw.rsplit(":", 1)
            raw = host_part.strip()
            try:
                p_num = int(port_part.strip())
                if 1 <= p_num <= 65535:
                    port = p_num
            except ValueError:
                return {"ok": False, "error": "端口格式不正确，请填写如 192.168.x.x:5555"}
        if not re.match(r"^\d{1,3}(\.\d{1,3}){3}$", raw):
            return {
                "ok": False,
                "error": "请填写正确的 IP 或 IP:端口（如 192.168.x.x:5555）；插着 USB 时可留空直接点连接，不能只填 6 位配对码",
            }
        addr = f"{raw}:{port}"
        targets = self.list_targets()
        if addr in targets:
            return {"ok": True, "addr": addr, "output": "已处于无线连接状态"}
        usb = [t for t in targets if ":" not in t]
        if usb and port == 5555 and not pair_code:
            self._run(["-t", usb[0], "tmode", "port", str(port)], timeout=8.0)
            time.sleep(0.8)
        code = str(pair_code or "").strip()
        if code:
            if not re.match(r"^\d{6}$", code):
                return {"ok": False, "error": "无线调试配对码应为 6 位数字"}
            prc, pout, perr = self._run(["tpair", addr, code], timeout=12.0)
            if prc != 0 and "ok" not in (pout or "").lower() and "success" not in (pout or "").lower():
                return {"ok": False, "addr": addr, "error": f"配对失败：{pout or perr}"}
        rc, out, err = self._run(["tconn", addr], timeout=10.0)
        ok = rc == 0 and ("OK" in out or "already" in out.lower() or addr in self.list_targets())
        if not ok:
            hint = out or err or "连接失败"
            if not usb:
                hint = f"连接 {addr} 失败（{hint}）。鸿蒙系统「无线调试」使用随机端口，请填入手机无线调试页显示的 IP:端口 与 6 位配对码；或先插一次 USB 点此按钮开启 5555 端口再拔线。"
            return {"ok": False, "addr": addr, "error": hint, "output": out or err}
        self._last_wireless_hdc_addr = addr
        self.invalidate_target_cache()
        return {"ok": True, "addr": addr, "output": out or err}

    def connect_wireless(self, addr: str) -> Dict[str, Any]:
        if ":" not in addr:
            addr = f"{addr}:5555"
        rc, out, err = self._run(["tconn", addr], timeout=10.0)
        ok = rc == 0 and ("OK" in out or "already" in out.lower() or addr in self.list_targets())
        return {"ok": ok, "addr": addr, "output": out or err}

    def _send_shell_fast(self, backend: str, target: str, cmd_line: str) -> bool:
        """Send an input command over a persistent shell pipe to eliminate per-click subprocess latency."""
        exe = self.adb_path if backend == "adb" else self.hdc_path
        if not exe:
            exe = find_adb() if backend == "adb" else find_hdc()
            if backend == "adb":
                self.adb_path = exe
            else:
                self.hdc_path = exe
        if not exe:
            return False
        key = (backend, target)
        stale_procs: List[subprocess.Popen] = []
        ok = False
        try:
            with self._shell_lock:
                for _attempt in range(2):
                    if (
                        self._shell_proc is None
                        or self._shell_proc.poll() is not None
                        or self._shell_key != key
                    ):
                        old_p = self._detach_shell_locked()
                        if old_p is not None:
                            stale_procs.append(old_p)
                        argv = [exe, "-s", target, "shell"] if backend == "adb" else [exe, "-t", target, "shell"]
                        try:
                            self._shell_proc = subprocess.Popen(
                                argv,
                                stdin=subprocess.PIPE,
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                                creationflags=_CREATE_NO_WINDOW,
                            )
                            self._shell_key = key
                        except Exception:
                            self._shell_proc = None
                            self._shell_key = ("", "")
                            ok = False
                            break
                    try:
                        assert self._shell_proc.stdin is not None
                        self._shell_proc.stdin.write((cmd_line + "\n").encode("utf-8"))
                        self._shell_proc.stdin.flush()
                        ok = True
                        break
                    except Exception:
                        old_p = self._detach_shell_locked()
                        if old_p is not None:
                            stale_procs.append(old_p)
        finally:
            for sp in stale_procs:
                self._close_shell_proc(sp)
        return ok

    # --- Live Screen Preview & Remote Input ---
    def _dex_helper_path(self) -> str:
        here = os.path.dirname(os.path.abspath(__file__))
        cand = os.path.join(here, "mc_adb_grab.dex")
        return cand if os.path.isfile(cand) else ""

    def _ensure_stream(self, sess: _StreamSession) -> bool:
        mode = self._quality_mode
        backend = sess.backend
        target = sess.target

        with sess.lock:
            sess.last_use = time.time()
            if (
                sess.mode == mode
                and sess.thread is not None
                and sess.thread.is_alive()
                and sess.proc is not None
                and sess.proc.poll() is None
            ):
                return True
            old_proc = sess.proc
            sess.stop_flag = True
            sess.proc = None
            sess.mode = ""

        # Terminate old process and push ADB dex helper OUTSIDE session lock (no lock-held blocking I/O)
        self._terminate_proc(old_proc)

        if backend == "adb":
            dex = self._dex_helper_path()
            if not dex:
                return False
            if not self.adb_path:
                self.adb_path = find_adb()
            if not self.adb_path:
                return False
            if target not in self._pushed_dex_targets:
                with self._dex_push_lock:
                    if target not in self._pushed_dex_targets:
                        rc, _, _ = self._run_adb(
                            ["-s", target, "push", dex, "/data/local/tmp/mc_adb_grab.dex"],
                            timeout=8.0,
                        )
                        if rc != 0:
                            return False
                        self._pushed_dex_targets.add(target)
            adb_w, adb_q = ("960", "76") if mode == "sharp" else ("540", "48")
            argv = [
                self.adb_path, "-s", target, "exec-out",
                "CLASSPATH=/data/local/tmp/mc_adb_grab.dex",
                "app_process", "/", "McGrab", adb_w, adb_q, "stream",
            ]
        else:
            if not self.hdc_path:
                self.hdc_path = find_hdc()
            if not self.hdc_path:
                return False
            sw = 640 if mode == "sharp" else 384
            dev_sz = self._device_sizes.get(sess.dev_key)
            dw = dev_sz[0] if dev_sz else self.screen_width
            dh = dev_sz[1] if dev_sz else self.screen_height
            ratio = (dh / float(dw)) if dw > 0 else (2832.0 / 1280.0)
            sh = max(320, int(round(sw * ratio / 2.0) * 2))
            # Bounded 120-frame batch with || break prevents orphan battery-draining loops on disconnect
            shell_cmd = (
                f"i=0; while [ $i -lt 120 ]; do "
                f"snapshot_display -w {sw} -h {sh} -f /data/local/tmp/pl_s.jpeg >/dev/null 2>&1 || break; "
                f"echo __MCF_S__ && base64 /data/local/tmp/pl_s.jpeg && echo __MCF_E__ || break; "
                f"i=$((i+1)); done"
            )
            argv = [self.hdc_path, "-t", target, "shell", shell_cmd]

        try:
            proc = subprocess.Popen(
                argv,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=_CREATE_NO_WINDOW,
            )
        except Exception:
            return False

        duplicate_proc = None
        with sess.lock:
            # Another caller may have already started a live process while we were unlocked
            if (
                sess.mode == mode
                and sess.thread is not None
                and sess.thread.is_alive()
                and sess.proc is not None
                and sess.proc.poll() is None
            ):
                duplicate_proc = proc
            else:
                sess.stop_flag = False
                sess.mode = mode
                sess.proc = proc
                sess.last_use = time.time()
                t = threading.Thread(
                    target=self._stream_reader_worker,
                    args=(sess, proc),
                    name=f"ScreenStream-{backend}-{target[:12]}",
                    daemon=True,
                )
                sess.thread = t
                t.start()
        if duplicate_proc is not None:
            self._terminate_proc(duplicate_proc)
        return True

    def _stream_reader_worker(self, sess: _StreamSession, proc: subprocess.Popen) -> None:
        stdout = proc.stdout
        if stdout is None:
            return
        backend = sess.backend
        target = sess.target
        dev_key = sess.dev_key
        try:
            if backend == "adb":
                def _read_exact(n: int) -> Optional[bytes]:
                    buf = bytearray()
                    while len(buf) < n:
                        c = stdout.read(n - len(buf))
                        if not c:
                            return None
                        buf.extend(c)
                    return bytes(buf)

                while True:
                    if sess.stop_flag or (time.time() - sess.last_use > 10.0):
                        break
                    hdr = _read_exact(16)
                    if not hdr or hdr[:4] != b"MCJG":
                        break
                    w, h, jlen = struct.unpack(">III", hdr[4:16])
                    if jlen <= 128 or jlen > 8 * 1024 * 1024:
                        break
                    jb = _read_exact(jlen)
                    if not jb:
                        break
                    with sess.lock:
                        if sess.proc is not proc:
                            break
                        if 100 <= w <= 8192 and 100 <= h <= 8192:
                            self._device_sizes[dev_key] = (w, h)
                            if self._cached_target == target and self._cached_backend == backend:
                                self.screen_width = w
                                self.screen_height = h
                        sess.last_frame = jb
                        sess.last_frame_ts = time.time()
                        sess.seq += 1
                        self._last_frame = jb
                        self._last_frame_ts = sess.last_frame_ts
                        sess.frame_cond.notify_all()
            else:
                in_frame = False
                chunks: List[bytes] = []
                for raw_line in stdout:
                    if sess.stop_flag or (time.time() - sess.last_use > 10.0):
                        break
                    line = raw_line.strip()
                    if line == b"__MCF_S__":
                        in_frame = True
                        chunks = []
                    elif line == b"__MCF_E__":
                        if in_frame and chunks:
                            try:
                                jb = base64.b64decode(b"".join(chunks), validate=False)
                                if len(jb) > 512 and jb[:2] == b"\xff\xd8":
                                    sz = _parse_jpeg_size(jb)
                                    with sess.lock:
                                        if sess.proc is not proc:
                                            break
                                        if sz:
                                            jw, jh = sz
                                            # Keep physical orientation consistent if screen rotated (portrait <-> landscape)
                                            prev_sz = self._device_sizes.get(dev_key)
                                            if prev_sz and ((jw > jh) != (prev_sz[0] > prev_sz[1])):
                                                self._device_sizes[dev_key] = (prev_sz[1], prev_sz[0])
                                                if self._cached_target == target and self._cached_backend == backend:
                                                    self.screen_width, self.screen_height = prev_sz[1], prev_sz[0]
                                        sess.last_frame = jb
                                        sess.last_frame_ts = time.time()
                                        sess.seq += 1
                                        self._last_frame = jb
                                        self._last_frame_ts = sess.last_frame_ts
                                        sess.frame_cond.notify_all()
                            except Exception as _exc:
                                _mc_logger.debug("suppressed %s at geek_bridge.py:744: %s", type(_exc).__name__, _exc)
                        in_frame = False
                        chunks = []
                    elif in_frame:
                        chunks.append(line)
        except Exception as _exc:
            _mc_logger.debug("suppressed %s at geek_bridge.py:750: %s", type(_exc).__name__, _exc)
        finally:
            try:
                stdout.close()
            except Exception as _exc:
                _mc_logger.debug("suppressed %s at geek_bridge.py:755: %s", type(_exc).__name__, _exc)
            self._terminate_proc(proc)
            with sess.lock:
                if sess.proc is proc:
                    sess.proc = None
                    sess.mode = ""
                    sess.frame_cond.notify_all()

    def wait_next_frame(
        self, last_seq: int = 0, timeout: float = 4.0, device_id: str = ""
    ) -> Tuple[Optional[bytes], int, Optional[str]]:
        backend, target = self._resolve_target(device_id)
        if not target:
            return None, last_seq, "未检测到 HDC 或 ADB 设备（请插 USB 或连接无线调试）"
        sess = self._get_session(backend, target)
        started = self._ensure_stream(sess)
        if started:
            with sess.lock:
                deadline = time.time() + timeout
                while sess.seq == last_seq:
                    rem = deadline - time.time()
                    if rem <= 0 or sess.proc is None:
                        break
                    sess.frame_cond.wait(timeout=min(0.5, rem))
                sess.last_use = time.time()
                if sess.seq != last_seq and sess.last_frame is not None:
                    return sess.last_frame, sess.seq, None
        # Fallback to one-shot capture without desyncing session seq
        data, err = self._capture_oneshot(max_width=640, quality=82, device_id=f"{backend}:{target}")
        return data, last_seq, err

    def capture_screen(
        self, max_width: int = 640, quality: int = 82, device_id: str = ""
    ) -> Tuple[Optional[bytes], Optional[str]]:
        backend, target = self._resolve_target(device_id)
        if not target:
            return None, "未检测到 HDC 或 ADB 设备（请插 USB 或连接无线调试）"
        sess = self._get_session(backend, target)
        started = self._ensure_stream(sess)
        if started:
            with sess.lock:
                now = time.time()
                if sess.last_frame is not None and (now - sess.last_frame_ts) < 0.12:
                    sess.last_use = now
                    return sess.last_frame, None
                cur_seq = sess.seq
                deadline = now + 4.5
                while sess.seq == cur_seq:
                    rem = deadline - time.time()
                    if rem <= 0 or sess.proc is None:
                        break
                    sess.frame_cond.wait(timeout=min(0.5, rem))
                sess.last_use = time.time()
                if sess.last_frame is not None and sess.seq != cur_seq:
                    return sess.last_frame, None
        return self._capture_oneshot(max_width=max_width, quality=quality, device_id=f"{backend}:{target}")

    def _capture_oneshot(
        self, max_width: int = 640, quality: int = 82, device_id: str = ""
    ) -> Tuple[Optional[bytes], Optional[str]]:
        backend, target = self._resolve_target(device_id)
        if not target:
            return None, "未检测到 HDC 或 ADB 设备（请插 USB 或连接无线调试）"

        with self._screen_lock:
            if backend == "adb":
                if not self.adb_path:
                    self.adb_path = find_adb()
                if not self.adb_path:
                    return None, "未找到 adb 工具"
                try:
                    res = subprocess.run(
                        [self.adb_path, "-s", target, "exec-out", "screencap", "-p"],
                        capture_output=True,
                        timeout=12.0,
                        creationflags=_CREATE_NO_WINDOW,
                    )
                except subprocess.TimeoutExpired:
                    return None, "ADB 截屏超时"
                except Exception as e:
                    return None, str(e)
                raw_png = res.stdout or b""
                if res.returncode != 0 or len(raw_png) < 64 or not raw_png.startswith(b"\x89PNG\r\n\x1a\n"):
                    self.invalidate_target_cache()
                    return None, (res.stderr.decode("utf-8", errors="replace").strip() or "ADB 截屏失败")
                try:
                    pw, ph = struct.unpack(">II", raw_png[16:24])
                    if 100 <= pw <= 8192 and 100 <= ph <= 8192:
                        self.screen_width = pw
                        self.screen_height = ph
                        self._device_sizes[f"adb:{target}"] = (pw, ph)
                except Exception as _exc:
                    _mc_logger.debug("suppressed %s at geek_bridge.py:847: %s", type(_exc).__name__, _exc)
                data = raw_png
                if Image is not None:
                    try:
                        with Image.open(io.BytesIO(raw_png)) as img:
                            w, h = img.size
                            self.screen_width, self.screen_height = w, h
                            adb_max_w = max(max_width, 960) if w > h else max_width
                            if adb_max_w > 0 and w > adb_max_w:
                                new_h = max(1, int(h * (adb_max_w / float(w))))
                                img = img.resize((adb_max_w, new_h), Image.Resampling.BILINEAR)
                            buf = io.BytesIO()
                            img.convert("RGB").save(buf, format="JPEG", quality=quality)
                            data = buf.getvalue()
                    except Exception as _exc:
                        _mc_logger.debug("suppressed %s at geek_bridge.py:862: %s", type(_exc).__name__, _exc)
                self._last_frame = data
                self._last_frame_ts = time.time()
                return data, None

            remote_path = "/data/local/tmp/pl_screen.jpeg"
            sw = max(320, min(960, int(max_width)))
            ratio = (self.screen_height / float(self.screen_width)) if self.screen_width > 0 else (2832.0 / 1280.0)
            sh = max(320, int(round(sw * ratio / 2.0) * 2))

            # Fast single-round-trip path: hardware-scaled snapshot + inline base64 stdout (no file recv, no PIL re-encode)
            rc, out, err = self._run(
                ["-t", target, "shell", f"snapshot_display -w {sw} -h {sh} -f {remote_path} >/dev/null 2>&1 && base64 {remote_path}"],
                timeout=6.0,
            )
            if rc == 0 and out and len(out) > 200:
                try:
                    raw = base64.b64decode("".join(out.split()), validate=False)
                    if len(raw) > 512 and raw[:2] == b"\xff\xd8":
                        self._last_frame = raw
                        self._last_frame_ts = time.time()
                        return raw, None
                except Exception as _exc:
                    _mc_logger.debug("suppressed %s at geek_bridge.py:885: %s", type(_exc).__name__, _exc)

            # Fallback path: classic snapshot_display + file recv
            rc, out, err = self._run(["-t", target, "shell", f"snapshot_display -w {sw} -h {sh} -f {remote_path}"], timeout=8.0)
            if rc != 0:
                self.invalidate_target_cache()
                return None, err or out or "截屏失败"

            m = re.search(r"width:\s*(\d+),\s*height:\s*(\d+)", out)
            if m:
                self.screen_width = int(m.group(1))
                self.screen_height = int(m.group(2))
                self._device_sizes[f"hdc:{target}"] = (self.screen_width, self.screen_height)

            tmp_path = os.path.join(tempfile.gettempdir(), "pivotlink_screen_latest.jpeg")
            rc2, out2, err2 = self._run(["-t", target, "file", "recv", remote_path, tmp_path], timeout=8.0)
            if rc2 != 0 or not os.path.exists(tmp_path):
                self.invalidate_target_cache()
                return None, err2 or out2 or "拉取屏幕帧失败"

            try:
                with open(tmp_path, "rb") as f:
                    data = f.read()
                if Image is not None and len(data) > 120 * 1024:
                    with Image.open(io.BytesIO(data)) as img:
                        w, h = img.size
                        if w > max_width:
                            new_h = int(h * (max_width / float(w)))
                            img = img.resize((max_width, new_h), Image.Resampling.BILINEAR)
                        buf = io.BytesIO()
                        img.convert("RGB").save(buf, format="JPEG", quality=quality)
                        data = buf.getvalue()
                self._last_frame = data
                self._last_frame_ts = time.time()
                return data, None
            except Exception as e:
                return None, str(e)

    def _resolve_target(self, device_id: str = "") -> Tuple[str, Optional[str]]:
        dev_id = str(device_id or "").strip()
        if not dev_id:
            return self.active_device()
        if ":" in dev_id and dev_id.split(":", 1)[0] in ("adb", "hdc"):
            b, s = dev_id.split(":", 1)
            if s and re.fullmatch(r"[A-Za-z0-9._:][A-Za-z0-9._:-]{0,127}", s):
                return b, s
            return "", None
        for d in self.list_all_devices():
            if d["id"] == dev_id or d["serial"] == dev_id:
                return d["backend"], d["serial"]
        return "", None

    def touch_click(self, x: int, y: int, device_id: str = "") -> Dict[str, Any]:
        backend, target = self._resolve_target(device_id)
        if not target:
            return {"ok": False, "error": "未连接 HDC/ADB 设备"}
        cx = max(0, min(4096, int(x)))
        cy = max(0, min(4096, int(y)))
        cmd = f"input tap {cx} {cy}" if backend == "adb" else f"uinput -T -c {cx} {cy}"
        if self._send_shell_fast(backend, target, cmd):
            return {"ok": True, "fast": True, "output": "", "x": cx, "y": cy, "backend": backend, "deviceId": f"{backend}:{target}"}
        if backend == "adb":
            rc, out, err = self._run_adb(["-s", target, "shell", cmd], timeout=4.0)
            if rc != 0 and not device_id:
                self.invalidate_target_cache()
            return {"ok": rc == 0, "output": out or err, "x": cx, "y": cy, "backend": backend, "deviceId": f"{backend}:{target}"}
        rc, out, err = self._run(["-t", target, "shell", cmd], timeout=4.0)
        if rc != 0 and not device_id:
            self.invalidate_target_cache()
        return {"ok": rc == 0, "output": out or err, "x": cx, "y": cy, "backend": backend, "deviceId": f"{backend}:{target}"}

    def touch_swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 240, device_id: str = "") -> Dict[str, Any]:
        backend, target = self._resolve_target(device_id)
        if not target:
            return {"ok": False, "error": "未连接 HDC/ADB 设备"}
        cx1 = max(0, min(4096, int(x1)))
        cy1 = max(0, min(4096, int(y1)))
        cx2 = max(0, min(4096, int(x2)))
        cy2 = max(0, min(4096, int(y2)))
        dur = max(80, min(2000, int(duration_ms)))
        cmd = f"input swipe {cx1} {cy1} {cx2} {cy2} {dur}" if backend == "adb" else f"uinput -T -m {cx1} {cy1} {cx2} {cy2} {dur}"
        if self._send_shell_fast(backend, target, cmd):
            return {"ok": True, "fast": True, "output": "", "x1": cx1, "y1": cy1, "x2": cx2, "y2": cy2, "duration": dur, "backend": backend, "deviceId": f"{backend}:{target}"}
        if backend == "adb":
            rc, out, err = self._run_adb(["-s", target, "shell", cmd], timeout=5.0)
            if rc != 0 and not device_id:
                self.invalidate_target_cache()
            return {"ok": rc == 0, "output": out or err, "x1": cx1, "y1": cy1, "x2": cx2, "y2": cy2, "duration": dur, "backend": backend, "deviceId": f"{backend}:{target}"}
        rc, out, err = self._run(["-t", target, "shell", cmd], timeout=5.0)
        if rc != 0 and not device_id:
            self.invalidate_target_cache()
        return {"ok": rc == 0, "output": out or err, "x1": cx1, "y1": cy1, "x2": cx2, "y2": cy2, "duration": dur, "backend": backend, "deviceId": f"{backend}:{target}"}

    def send_key(self, keycode: int, device_id: str = "") -> Dict[str, Any]:
        backend, target = self._resolve_target(device_id)
        if not target:
            return {"ok": False, "error": "未连接 HDC/ADB 设备"}
        k = max(0, min(65535, int(keycode)))
        if backend == "adb":
            ak = _HARMONY_TO_ANDROID_KEY.get(k, k)
            cmd = f"input keyevent {ak}"
            if self._send_shell_fast(backend, target, cmd):
                return {"ok": True, "fast": True, "output": "", "keycode": k, "backend": backend, "deviceId": f"{backend}:{target}"}
            rc, out, err = self._run_adb(["-s", target, "shell", cmd], timeout=4.0)
            if rc != 0 and not device_id:
                self.invalidate_target_cache()
            return {"ok": rc == 0, "output": out or err, "keycode": k, "backend": backend, "deviceId": f"{backend}:{target}"}
        # HarmonyOS Recents/Menu (2078): bottom-edge swipe-up-hold works reliably across both 3-button and gesture nav
        if k == 2078:
            dev_key = f"{backend}:{target}"
            cached_sz = self._device_sizes.get(dev_key)
            sw = max(320, int((cached_sz[0] if cached_sz else self.screen_width) or 1280))
            sh = max(480, int((cached_sz[1] if cached_sz else self.screen_height) or 2832))
            cx = sw // 2
            sy = max(10, sh - 12)
            ey = max(10, int(sh * 0.76))
            cmd = f"uinput -T -m {cx} {sy} {cx} {ey} 550"
        else:
            cmd = f"uinput -K -d {k} -u {k}"
        if self._send_shell_fast(backend, target, cmd):
            return {"ok": True, "fast": True, "output": "", "keycode": k, "backend": backend, "deviceId": f"{backend}:{target}"}
        rc, out, err = self._run(["-t", target, "shell", cmd], timeout=4.0)
        if rc != 0 and not device_id:
            self.invalidate_target_cache()
        return {"ok": rc == 0, "output": out or err, "keycode": k, "backend": backend, "deviceId": f"{backend}:{target}"}

    def input_text(self, text: str, device_id: str = "") -> Dict[str, Any]:
        backend, target = self._resolve_target(device_id)
        if not target:
            return {"ok": False, "error": "未连接 HDC/ADB 设备"}
        clean = str(text or "").replace("\x00", "").replace("\r", " ").replace("\n", " ")[:512]
        if not clean:
            return {"ok": False, "error": "文本为空"}
        if backend == "adb":
            cmd = f"input text {_shq(clean.replace(' ', '%s'))}"
            rc, out, err = self._run_adb(["-s", target, "shell", cmd], timeout=5.0)
            if rc != 0 and not device_id:
                self.invalidate_target_cache()
            return {"ok": rc == 0, "output": out or err, "backend": backend, "deviceId": f"{backend}:{target}"}
        cmd = f"uinput -K -t {_shq(clean)}"
        rc, out, err = self._run(["-t", target, "shell", cmd], timeout=5.0)
        if rc != 0 and not device_id:
            self.invalidate_target_cache()
        return {"ok": rc == 0, "output": out or err, "backend": backend, "deviceId": f"{backend}:{target}"}

    # --- Incremental Photo Sync (HarmonyOS HDC mediatool + Android ADB) ---
    def _device_folder_and_label(self, backend: str, target: str) -> Tuple[str, str]:
        safe_serial = re.sub(r"[^A-Za-z0-9._-]+", "_", str(target or "unknown")).strip("_") or "unknown"
        folder = f"{backend}_{safe_serial}"
        mode = "无线" if ":" in str(target or "") else "USB"
        kind = "平板 ADB" if backend == "adb" else "手机 HDC"
        label = f"{kind} · {target} ({mode})"
        return folder, label

    def _save_device_photo_meta(self, dev_dir: str, backend: str, target: str, label: str) -> None:
        meta_path = os.path.join(dev_dir, ".device_meta.json")
        try:
            import json as _json
            with open(meta_path, "w", encoding="utf-8") as f:
                _json.dump({"backend": backend, "serial": target, "label": label}, f, ensure_ascii=False)
        except OSError as _exc:
            _mc_logger.debug("suppressed %s at geek_bridge.py:1046: %s", type(_exc).__name__, _exc)

    def _read_device_photo_meta(self, folder: str) -> Tuple[str, str]:
        meta_path = os.path.join(self.synced_photos_dir, folder, ".device_meta.json")
        if os.path.isfile(meta_path):
            try:
                import json as _json
                with open(meta_path, "r", encoding="utf-8") as f:
                    d = _json.load(f)
                return str(d.get("backend") or ""), str(d.get("label") or folder)
            except Exception as _exc:
                _mc_logger.debug("suppressed %s at geek_bridge.py:1057: %s", type(_exc).__name__, _exc)
        if folder.startswith("adb_"):
            return "adb", f"平板 ADB · {folder[4:]}"
        if folder.startswith("hdc_"):
            return "hdc", f"手机 HDC · {folder[4:]}"
        return "hdc", "历史已同步照片"

    def _list_remote_photos(self, target: str) -> List[Dict[str, Any]]:
        rc, out, _ = self._run(
            ["-t", target, "shell", "mediatool ls -l /storage/media/100/local/files/Photo"],
            timeout=10.0,
        )
        buckets: List[str] = []
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 8 and parts[0].startswith("d") and parts[-1].isdigit():
                buckets.append(parts[-1])
        if not buckets:
            buckets = [str(i) for i in range(1, 17)]

        items: List[Dict[str, Any]] = []
        # Batch query buckets in one shell call for speed (quoted against shell injection)
        cmd = " ; ".join(
            f"echo __B_{b}__ ; mediatool ls -l {_shq(f'/storage/media/100/local/files/Photo/{b}')}"
            for b in buckets[:20]
        )
        rc2, out2, _ = self._run(["-t", target, "shell", cmd], timeout=20.0)
        cur_bucket = ""
        for line in out2.splitlines():
            line = line.strip()
            if line.startswith("__B_") and line.endswith("__"):
                cur_bucket = line[4:-2]
                continue
            parts = line.split()
            if len(parts) >= 8 and parts[0].startswith("-"):
                try:
                    size = int(parts[4])
                    dt_str = f"{parts[5]} {parts[6]}"
                    name = " ".join(parts[7:])
                    ext = os.path.splitext(name)[1].lower()
                    if ext in IMAGE_EXTS:
                        items.append({
                            "name": name,
                            "size": size,
                            "date": dt_str,
                            "bucket": cur_bucket,
                            "remotePath": f"/storage/media/100/local/files/Photo/{cur_bucket}/{name}",
                        })
                except Exception:
                    continue

        items.sort(key=lambda x: (x["date"], x["name"]), reverse=True)
        return items

    def _list_adb_remote_photos(self, target: str) -> List[Dict[str, Any]]:
        scan_dirs = [
            "/sdcard/DCIM/Camera",
            "/sdcard/Pictures/Screenshots",
            "/sdcard/DCIM/Screenshots",
            "/sdcard/Pictures",
        ]
        cmd = " ; ".join(
            f"if [ -d {_shq(d)} ]; then echo __D_{d}__ ; ls -lt {_shq(d)} 2>/dev/null | head -n 60 ; fi"
            for d in scan_dirs
        )
        rc, out, _ = self._run_adb(["-s", target, "shell", cmd], timeout=15.0)
        if rc != 0 and not out:
            return []
        items: List[Dict[str, Any]] = []
        seen_names: set = set()
        cur_dir = ""
        for raw_line in out.splitlines():
            line = raw_line.strip()
            if line.startswith("__D_") and line.endswith("__"):
                cur_dir = line[4:-2]
                continue
            if not cur_dir or not line.startswith("-"):
                continue
            parts = line.split()
            if len(parts) >= 8:
                try:
                    size = int(parts[4])
                    dt_str = f"{parts[5]} {parts[6]}"
                    name = " ".join(parts[7:])
                    ext = os.path.splitext(name)[1].lower()
                    if ext in IMAGE_EXTS and name not in seen_names:
                        seen_names.add(name)
                        items.append({
                            "name": name,
                            "size": size,
                            "date": dt_str,
                            "remotePath": f"{cur_dir}/{name}",
                        })
                except Exception:
                    continue
        items.sort(key=lambda x: (x["date"], x["name"]), reverse=True)
        return items

    def _try_reconnect_hdc_wireless(self, fallback_ip: str = "") -> Optional[str]:
        return self.auto_connect_hdc_wireless(fallback_ip=fallback_ip, force=True)

    def sync_recent_photos(self, limit: int = 12, device_id: str = "", fallback_ip: str = "") -> Dict[str, Any]:
        req_dev = str(device_id or "").strip()
        backend = ""
        target: Optional[str] = None
        if req_dev:
            backend, target = self._resolve_target(req_dev)
            if not target and req_dev.startswith("hdc:"):
                reconn = self._try_reconnect_hdc_wireless(fallback_ip)
                if reconn:
                    backend, target = "hdc", reconn
        else:
            backend, target = self.active_device(force_refresh=True)
            if not target:
                reconn = self._try_reconnect_hdc_wireless(fallback_ip)
                if reconn:
                    backend, target = "hdc", reconn

        if not target or backend not in ("hdc", "adb"):
            return {
                "ok": False,
                "error": "未检测到在线的鸿蒙(HDC)或安卓(ADB)设备。鸿蒙手机拔掉数据线后，请在手机「无线调试」中查看 IP:端口 与 6 位配对码，并在上方输入后点击「连接无线调试」；或先插线开启 5555 端口再拔线。",
            }

        folder, dev_label = self._device_folder_and_label(backend, target)
        dev_dir = os.path.join(self.synced_photos_dir, folder)
        os.makedirs(dev_dir, exist_ok=True)
        self._save_device_photo_meta(dev_dir, backend, target, dev_label)

        remote_photos = (
            self._list_adb_remote_photos(target)
            if backend == "adb"
            else self._list_remote_photos(target)
        )
        candidates = remote_photos[: max(1, min(200, limit))]
        synced: List[str] = []
        skipped = 0
        errors: List[str] = []

        for item in candidates:
            fname = os.path.basename(str(item["name"]).replace("\\", "/"))
            if not fname or fname in (".", "..") or any(ord(c) < 32 for c in fname):
                continue
            ext = os.path.splitext(fname)[1].lower()
            if ext not in IMAGE_EXTS:
                continue
            dest = os.path.join(dev_dir, fname)
            if os.path.islink(dest):
                errors.append(f"{fname}: 拒绝符号链接目标")
                continue
            if os.path.exists(dest) and os.path.getsize(dest) == item["size"]:
                skipped += 1
                continue

            part_dest = f"{dest}.{int(time.time() * 1000)}.part"
            if backend == "adb":
                rc_p, out_p, err_p = self._run_adb(
                    ["-s", target, "pull", item["remotePath"], part_dest],
                    timeout=30.0,
                )
            else:
                # Query media URI by display name, then recv to /data/local/tmp (POSIX-quoted against shell injection)
                rc_q, out_q, _ = self._run(
                    ["-t", target, "shell", f"mediatool query {_shq(fname)} -u"],
                    timeout=8.0,
                )
                uri = ""
                for line in out_q.splitlines():
                    line = line.strip()
                    if line.startswith("file://media/"):
                        uri = line
                        break
                src_arg = uri if uri else item["remotePath"]
                tmp_remote = f"/data/local/tmp/pl_photo_{int(time.time() * 1000)}_{re.sub(r'[^A-Za-z0-9._-]', '_', fname)}"
                rc_r, out_r, err_r = self._run(
                    ["-t", target, "shell", f"mediatool recv {_shq(src_arg)} {_shq(tmp_remote)}"],
                    timeout=20.0,
                )
                if rc_r != 0:
                    errors.append(f"{fname}: {err_r or out_r}")
                    continue
                rc_p, out_p, err_p = self._run(
                    ["-t", target, "file", "recv", tmp_remote, part_dest],
                    timeout=30.0,
                )
                self._run(["-t", target, "shell", f"rm -f {_shq(tmp_remote)}"], timeout=5.0)

            if rc_p == 0 and os.path.exists(part_dest):
                os.replace(part_dest, dest)
                synced.append(fname)
                self._ensure_thumbnail(dest, thumb_key=f"{folder}__{fname}")
            else:
                try:
                    if os.path.exists(part_dest):
                        os.unlink(part_dest)
                except OSError as _exc:
                    _mc_logger.debug("suppressed %s at geek_bridge.py:1253: %s", type(_exc).__name__, _exc)
                errors.append(f"{fname}: {err_p or out_p}")

        self._prune_thumbnails(max_thumbs=500)
        return {
            "ok": True,
            "backend": backend,
            "deviceKey": folder,
            "deviceLabel": dev_label,
            "remoteTotal": len(remote_photos),
            "syncedCount": len(synced),
            "skippedCount": skipped,
            "synced": synced,
            "errors": errors[:5],
            "localPhotos": self.list_local_photos(),
        }

    def _prune_thumbnails(self, max_thumbs: int = 500) -> None:
        if not os.path.isdir(self.thumb_dir):
            return
        try:
            valid_names = set()
            for p in self.list_local_photos():
                rel = str(p.get("relPath") or p.get("name") or "")
                if rel:
                    rel_key = rel.replace("\\", "/").replace("/", "__")
                    valid_names.add(re.sub(r"[^A-Za-z0-9._-]+", "_", rel_key) + ".jpg")
                nm = str(p.get("name") or "")
                if nm:
                    valid_names.add(re.sub(r"[^A-Za-z0-9._-]+", "_", nm) + ".jpg")
            survivors: List[Tuple[float, str]] = []
            for fname in os.listdir(self.thumb_dir):
                fpath = os.path.join(self.thumb_dir, fname)
                if not os.path.isfile(fpath):
                    continue
                if valid_names and fname not in valid_names:
                    try:
                        os.unlink(fpath)
                    except OSError as _exc:
                        _mc_logger.debug("suppressed %s at geek_bridge.py:1292: %s", type(_exc).__name__, _exc)
                    continue
                try:
                    survivors.append((os.path.getmtime(fpath), fpath))
                except OSError as _exc:
                    _mc_logger.debug("suppressed %s at geek_bridge.py:1297: %s", type(_exc).__name__, _exc)
            if len(survivors) > max_thumbs:
                survivors.sort(key=lambda x: x[0])
                for _, fpath in survivors[: len(survivors) - max_thumbs]:
                    try:
                        os.unlink(fpath)
                    except OSError as _exc:
                        _mc_logger.debug("suppressed %s at geek_bridge.py:1304: %s", type(_exc).__name__, _exc)
        except Exception as _exc:
            _mc_logger.debug("suppressed %s at geek_bridge.py:1306: %s", type(_exc).__name__, _exc)

    def _ensure_thumbnail(self, img_path: str, thumb_key: str = "") -> Optional[str]:
        if Image is None:
            return None
        name = thumb_key or os.path.basename(img_path)
        safe_thumb = re.sub(r"[^A-Za-z0-9._-]+", "_", name)
        thumb_path = os.path.join(self.thumb_dir, safe_thumb + ".jpg")
        if os.path.exists(thumb_path):
            return thumb_path
        try:
            with Image.open(img_path) as img:
                img.thumbnail((360, 360))
                img.convert("RGB").save(thumb_path, format="JPEG", quality=78)
            return thumb_path
        except Exception:
            return None

    def list_local_photos(self, device_key: str = "") -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        if not os.path.isdir(self.synced_photos_dir):
            return out
        want_key = str(device_key or "").strip()

        for entry in os.listdir(self.synced_photos_dir):
            if entry.startswith("."):
                continue
            full_entry = os.path.join(self.synced_photos_dir, entry)
            if os.path.isdir(full_entry):
                if want_key and entry != want_key:
                    continue
                backend, dev_label = self._read_device_photo_meta(entry)
                for fname in os.listdir(full_entry):
                    if fname.startswith("."):
                        continue
                    p = os.path.join(full_entry, fname)
                    if not os.path.isfile(p) or os.path.splitext(fname)[1].lower() not in IMAGE_EXTS:
                        continue
                    st = os.stat(p)
                    out.append({
                        "name": fname,
                        "relPath": f"{entry}/{fname}",
                        "deviceKey": entry,
                        "deviceLabel": dev_label,
                        "backend": backend,
                        "size": st.st_size,
                        "mtime": int(st.st_mtime),
                        "time": time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime)),
                    })
            elif os.path.isfile(full_entry) and os.path.splitext(entry)[1].lower() in IMAGE_EXTS:
                if want_key and want_key != "legacy":
                    continue
                st = os.stat(full_entry)
                out.append({
                    "name": entry,
                    "relPath": entry,
                    "deviceKey": "legacy",
                    "deviceLabel": "历史已同步照片",
                    "backend": "hdc",
                    "size": st.st_size,
                    "mtime": int(st.st_mtime),
                    "time": time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime)),
                })
        out.sort(key=lambda x: x["mtime"], reverse=True)
        return out

    def get_photo_bytes(self, name: str, thumb: bool = False) -> Tuple[Optional[bytes], str]:
        raw_rel = str(name or "").replace("\\", "/").strip("/")
        if not raw_rel or ".." in raw_rel.split("/"):
            return None, "application/octet-stream"
        parts = [p for p in raw_rel.split("/") if p]
        if len(parts) == 1:
            full = os.path.join(self.synced_photos_dir, parts[0])
            thumb_key = parts[0]
        elif len(parts) == 2:
            full = os.path.join(self.synced_photos_dir, parts[0], parts[1])
            thumb_key = f"{parts[0]}__{parts[1]}"
        else:
            return None, "application/octet-stream"
        base_real = os.path.realpath(self.synced_photos_dir)
        full_real = os.path.realpath(full)
        if os.path.islink(full) or not full_real.startswith(base_real + os.sep) or not os.path.isfile(full):
            return None, "application/octet-stream"
        ext = os.path.splitext(parts[-1])[1].lower()
        if ext not in IMAGE_EXTS:
            return None, "application/octet-stream"
        if thumb:
            tp = self._ensure_thumbnail(full, thumb_key=thumb_key)
            if tp and os.path.isfile(tp):
                with open(tp, "rb") as f:
                    return f.read(), "image/jpeg"
        mime = "image/png" if ext == ".png" else ("image/webp" if ext == ".webp" else "image/jpeg")
        with open(full, "rb") as f:
            return f.read(), mime
