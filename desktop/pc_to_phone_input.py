"""
PC -> Phone Shared Keyboard & Mouse (KVM) via Win32 LL hooks + HarmonyOS uinput.
SAFETY FIRST:
- Seamless edge-crossing is OFF by default so the PC cursor can never be accidentally hijacked.
- Calls SetProcessDPIAware() so screen bounds match physical WH_MOUSE_LL coordinates on HiDPI laptops.
- Zero global mouse/keyboard hooks are kept active while idle (only installed when active or edge-mode enabled).
- Press Esc, F12, or Ctrl+Alt+M at any time to release immediately back to Windows.
- Includes an automatic watchdog that releases control if HDC disconnects.
"""
from __future__ import annotations
import logging as _mc_logging
_mc_logger = _mc_logging.getLogger(__name__)

import atexit
import ctypes
import ctypes.wintypes as wt
import os
import platform
import queue
import re
import subprocess
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple

from usb_bridge import find_adb, list_adb_devices

IS_WINDOWS = platform.system() == "Windows"
_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

VK_TO_OHOS = {
    0x08: 2055,  # Backspace
    0x09: 2049,  # Tab
    0x0D: 2054,  # Enter
    0x1B: 2,     # Esc (also releases KVM)
    0x20: 2050,  # Space
    0x25: 2014,  # Left
    0x26: 2012,  # Up
    0x27: 2015,  # Right
    0x28: 2013,  # Down
    0x24: 1,     # Home
    0x2E: 2071,  # Delete
    0xBD: 2056,  # -
    0xBB: 2057,  # =
    0xDB: 2058,  # [
    0xDD: 2059,  # ]
    0xDC: 2060,  # \
    0xBA: 2061,  # ;
    0xDE: 2062,  # '
    0xBC: 2064,  # ,
    0xBE: 2065,  # .
    0xBF: 2063,  # /
}
for _i in range(10):
    VK_TO_OHOS[0x30 + _i] = 2000 + _i
for _i in range(26):
    VK_TO_OHOS[0x41 + _i] = 2017 + _i

# Windows VK -> Android KeyEvent code map (for ADB PC-to-Android KVM)
VK_TO_ANDROID: Dict[int, int] = {
    0x08: 67,   # Backspace -> KEYCODE_DEL
    0x09: 61,   # Tab
    0x0D: 66,   # Enter
    0x1B: 111,  # Esc
    0x20: 62,   # Space
    0x25: 21,   # Left
    0x26: 19,   # Up
    0x27: 22,   # Right
    0x28: 20,   # Down
    0x24: 3,    # Home
    0x2E: 112,  # Forward Del
    0xBD: 69,   # -
    0xBB: 70,   # =
    0xDB: 71,   # [
    0xDD: 72,   # ]
    0xDC: 73,   # \
    0xBA: 74,   # ;
    0xDE: 75,   # '
    0xBC: 55,   # ,
    0xBE: 56,   # .
    0xBF: 76,   # /
}
for _i in range(10):
    VK_TO_ANDROID[0x30 + _i] = 7 + _i
for _i in range(26):
    VK_TO_ANDROID[0x41 + _i] = 29 + _i


if IS_WINDOWS:
    user32 = ctypes.windll.user32
    try:
        # Prefer Per-Monitor DPI V2 so mixed-DPI primary + extended monitors stay pixel-accurate
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext.restype = ctypes.c_bool
        if not user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(2)
            except Exception:
                user32.SetProcessDPIAware()
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                user32.SetProcessDPIAware()
            except Exception as _exc:
                _mc_logger.debug("suppressed %s at pc_to_phone_input.py:104: %s", type(_exc).__name__, _exc)

    WH_KEYBOARD_LL = 13
    WH_MOUSE_LL = 14
    WM_KEYDOWN = 0x0100
    WM_KEYUP = 0x0101
    WM_SYSKEYDOWN = 0x0104
    WM_SYSKEYUP = 0x0105
    WM_MOUSEMOVE = 0x0200
    WM_LBUTTONDOWN = 0x0201
    WM_LBUTTONUP = 0x0202
    WM_RBUTTONDOWN = 0x0204
    WM_RBUTTONUP = 0x0205
    WM_MBUTTONDOWN = 0x0207
    WM_MOUSEWHEEL = 0x020A
    WM_HOTKEY = 0x0312
    WM_APP_SYNC_HOOKS = 0x8001
    MOD_ALT = 0x0001
    MOD_CONTROL = 0x0002

    ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32
    LRESULT = ctypes.c_int64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_long
    HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wt.WPARAM, wt.LPARAM)

    class POINT(ctypes.Structure):
        _fields_ = [("x", wt.LONG), ("y", wt.LONG)]

    class MSLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [
            ("pt", POINT),
            ("mouseData", wt.DWORD),
            ("flags", wt.DWORD),
            ("time", wt.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class KBDLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [
            ("vkCode", wt.DWORD),
            ("scanCode", wt.DWORD),
            ("flags", wt.DWORD),
            ("time", wt.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wt.HINSTANCE, wt.DWORD]
    user32.SetWindowsHookExW.restype = wt.HHOOK
    user32.UnhookWindowsHookEx.argtypes = [wt.HHOOK]
    user32.UnhookWindowsHookEx.restype = wt.BOOL
    user32.CallNextHookEx.argtypes = [wt.HHOOK, ctypes.c_int, wt.WPARAM, wt.LPARAM]
    user32.CallNextHookEx.restype = LRESULT
    user32.RegisterHotKey.argtypes = [wt.HWND, ctypes.c_int, wt.UINT, wt.UINT]
    user32.RegisterHotKey.restype = wt.BOOL
    user32.PostThreadMessageW.argtypes = [wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM]
    user32.PostThreadMessageW.restype = wt.BOOL
    user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
    user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
    user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    user32.GetAsyncKeyState.restype = ctypes.c_short
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int
    user32.SetProcessDPIAware.argtypes = []
    user32.SetProcessDPIAware.restype = wt.BOOL
    user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
    user32.GetMessageW.restype = wt.BOOL
    user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
    user32.TranslateMessage.restype = wt.BOOL
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
    user32.DispatchMessageW.restype = LRESULT
    ctypes.windll.kernel32.GetCurrentThreadId.argtypes = []
    ctypes.windll.kernel32.GetCurrentThreadId.restype = wt.DWORD


class PcToPhoneInputShare:
    """Safe, DPI-aware KVM forwarding from Windows PC to HarmonyOS phone."""

    def __init__(
        self,
        get_hdc_and_target: Callable[[], tuple[str, Optional[str]]],
        on_log: Optional[Callable[[str], None]] = None,
    ) -> None:
        self._get_hdc_and_target = get_hdc_and_target
        self._on_log = on_log
        self.active: bool = False
        # SAFE DEFAULT: OFF until explicitly enabled by user
        self.edge_enabled: bool = False
        self.edge_side: str = "right"
        self._cmd_q: "queue.Queue[str]" = queue.Queue(maxsize=256)
        # Single-slot latest-move coalescer: eliminates HarmonyOS uinput stdin backlog lag
        self._move_lock = threading.Lock()
        self._pending_move: Optional[Tuple[int, int]] = None
        self._wakeup = threading.Event()
        self._held_lock = threading.Lock()
        self._held_ohos_keys: set[int] = set()
        self._held_ohos_btns: set[int] = set()
        self._pending_releases: set[str] = set()
        self._shell_proc: Optional[subprocess.Popen] = None
        self._shell_target: Optional[str] = None
        self._shell_backend: str = ""
        atexit.register(self._close_shell)
        self._hdc_ready: bool = False
        self._cached_hdc: str = ""
        self._cached_target: Optional[str] = None
        self._adb_ready: bool = False
        self._cached_adb: str = ""
        self._cached_adb_target: Optional[str] = None
        self._android_w: int = 1600
        self._android_h: int = 2560
        self.target_mode: str = "auto"  # "auto" | "harmony" | "android"
        self._active_backend: str = "harmony"
        self._state_lock = threading.RLock()
        self._hook_tid: int = 0

        self._screen_w: int = 1920
        self._screen_h: int = 1080
        self._phone_w: int = 1280
        self._phone_h: int = 2832
        self._phone_x: float = 24.0
        self._phone_y: float = 900.0

        self._anchor_x: int = 960
        self._anchor_y: int = 540
        self._last_move_flush: float = 0.0
        self._last_active_input: float = 0.0
        self._edge_hits: int = 0
        self._last_edge_ts: float = 0.0
        self._last_switch_ts: float = 0.0
        self._started = False

    def start(self) -> None:
        if not IS_WINDOWS or self._started:
            return
        self._started = True
        self._refresh_screen_metrics()
        threading.Thread(target=self._hdc_probe_loop, daemon=True).start()
        threading.Thread(target=self._sender_loop, daemon=True).start()
        threading.Thread(target=self._hook_thread, daemon=True).start()

    def _refresh_screen_metrics(self) -> None:
        if not IS_WINDOWS:
            return
        try:
            w = int(user32.GetSystemMetrics(0))
            h = int(user32.GetSystemMetrics(1))
            if w > 0 and h > 0:
                self._screen_w = w
                self._screen_h = h
            vx = int(user32.GetSystemMetrics(76))
            vy = int(user32.GetSystemMetrics(77))
            vw = int(user32.GetSystemMetrics(78))
            vh = int(user32.GetSystemMetrics(79))
            if vw > 0 and vh > 0:
                self._virt_x = vx
                self._virt_y = vy
                self._virt_w = vw
                self._virt_h = vh
            else:
                self._virt_x = 0
                self._virt_y = 0
                self._virt_w = self._screen_w
                self._virt_h = self._screen_h
        except Exception as _exc:
            _mc_logger.debug("suppressed %s at pc_to_phone_input.py:266: %s", type(_exc).__name__, _exc)

    def _sync_hooks(self) -> None:
        if IS_WINDOWS and self._hook_tid:
            try:
                user32.PostThreadMessageW(self._hook_tid, WM_APP_SYNC_HOOKS, 0, 0)
            except Exception as _exc:
                _mc_logger.debug("suppressed %s at pc_to_phone_input.py:273: %s", type(_exc).__name__, _exc)

    def _is_any_target_ready(self) -> bool:
        if self.target_mode == "harmony":
            return self._hdc_ready
        if self.target_mode == "android":
            return self._adb_ready
        return self._hdc_ready or self._adb_ready

    def _pick_backend(self) -> str:
        if self.target_mode == "android":
            return "android" if self._adb_ready else ""
        if self.target_mode == "harmony":
            return "harmony" if self._hdc_ready else ""
        if self._hdc_ready:
            return "harmony"
        if self._adb_ready:
            return "android"
        return ""

    def set_target_mode(self, mode: str) -> str:
        m = str(mode or "auto").strip().lower()
        if m not in ("auto", "harmony", "android"):
            m = "auto"
        self.target_mode = m
        self._log(f"键鼠共享目标模式已切换为: {m}")
        return self.target_mode

    def status_info(self) -> Dict[str, object]:
        return {
            "active": self.active,
            "edgeEnabled": self.edge_enabled,
            "targetMode": self.target_mode,
            "activeBackend": self._active_backend if self.active else "",
            "harmonyReady": self._hdc_ready,
            "androidReady": self._adb_ready,
            "androidTarget": self._cached_adb_target or "",
        }

    def _probe_android_size(self, adb_path: str, target: str) -> None:
        try:
            # Primary: `dumpsys window displays` directly reports rotated logical `cur=WxH` (works Android 7-15)
            wd = subprocess.run(
                [adb_path, "-s", target, "shell", "dumpsys", "window", "displays"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=3.0,
                creationflags=_CREATE_NO_WINDOW,
            )
            cm = re.search(r"\bcur=(\d+)x(\d+)\b", wd.stdout or "")
            if cm:
                self._android_w = max(320, int(cm.group(1)))
                self._android_h = max(320, int(cm.group(2)))
                return
            r = subprocess.run(
                [adb_path, "-s", target, "shell", "wm", "size"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=3.0,
                creationflags=_CREATE_NO_WINDOW,
            )
            matches = re.findall(r"(\d+)x(\d+)", r.stdout or "")
            if matches:
                w, h = int(matches[-1][0]), int(matches[-1][1])
                if re.search(r"mCurrentRotation=ROTATION_(90|270)|mCurrentOrientation=[13]", wd.stdout or ""):
                    w, h = h, w
                self._android_w = max(320, w)
                self._android_h = max(320, h)
        except Exception as _exc:
            _mc_logger.debug("suppressed %s at pc_to_phone_input.py:346: %s", type(_exc).__name__, _exc)

    def _hdc_probe_loop(self) -> None:
        while True:
            try:
                hdc_path, target = self._get_hdc_and_target()
                self._cached_hdc = hdc_path or ""
                self._cached_target = target
                self._hdc_ready = bool(hdc_path and target)
                adb_path = find_adb()
                adb_devs = list_adb_devices(adb_path) if adb_path else []
                prev_adb = self._cached_adb_target
                self._cached_adb = adb_path or ""
                self._cached_adb_target = adb_devs[0] if adb_devs else None
                self._adb_ready = bool(adb_path and self._cached_adb_target)
                if self._adb_ready and self._cached_adb_target != prev_adb:
                    self._probe_android_size(self._cached_adb, self._cached_adb_target)
                self._refresh_screen_metrics()
                if self._hdc_ready:
                    with self._held_lock:
                        pending = list(self._pending_releases)
                    for rel_cmd in pending:
                        self._enqueue(f"__REL__:{rel_cmd}")
                # Safety watchdog: auto-release if target vanishes or idle > 90s
                if self.active:
                    backend_ok = (self._hdc_ready if self._active_backend == "harmony" else self._adb_ready)
                    if not backend_ok:
                        self.set_active(False, via_edge=False, reason="目标设备已断开，自动归还电脑鼠标")
                    elif (time.perf_counter() - self._last_active_input) > 90.0:
                        self.set_active(False, via_edge=False, reason="空闲超时，自动归还电脑鼠标")
            except Exception:
                self._hdc_ready = False
                self._adb_ready = False
                if self.active:
                    self.set_active(False, via_edge=False, reason="检测异常，自动归还电脑鼠标")
            time.sleep(1.5 if (self.active or self.edge_enabled) else 5.0)

    def _log(self, msg: str) -> None:
        if self._on_log:
            self._on_log(msg)

    def _open_shell(self, backend: str = "") -> Optional[subprocess.Popen]:
        be = backend or self._active_backend or "harmony"
        if be == "android":
            adb_path = self._cached_adb or find_adb()
            target = self._cached_adb_target
            if not adb_path or not target:
                return None
            if self._shell_proc and self._shell_proc.poll() is None:
                if self._shell_target == target and self._shell_backend == "android":
                    return self._shell_proc
                self._close_shell()
            try:
                self._shell_proc = subprocess.Popen(
                    [adb_path, "-s", target, "shell"],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=_CREATE_NO_WINDOW,
                )
                self._shell_target = target
                self._shell_backend = "android"
                return self._shell_proc
            except Exception:
                self._shell_target = None
                self._shell_backend = ""
                return None
        hdc_path = self._cached_hdc
        target = self._cached_target
        if not hdc_path or not target:
            hdc_path, target = self._get_hdc_and_target()
        if not hdc_path or not target:
            return None
        if self._shell_proc and self._shell_proc.poll() is None:
            if self._shell_target == target and self._shell_backend == "harmony":
                return self._shell_proc
            self._close_shell()
        try:
            self._shell_proc = subprocess.Popen(
                [hdc_path, "-t", target, "shell"],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=_CREATE_NO_WINDOW,
            )
            self._shell_target = target
            self._shell_backend = "harmony"
            return self._shell_proc
        except Exception:
            self._shell_target = None
            self._shell_backend = ""
            return None

    def _close_shell(self) -> None:
        with self._state_lock:
            proc = self._shell_proc
            self._shell_proc = None
            self._shell_target = None
            self._shell_backend = ""
        if proc is not None:
            try:
                if proc.stdin:
                    proc.stdin.close()
            except Exception as _exc:
                _mc_logger.debug("suppressed %s at pc_to_phone_input.py:450: %s", type(_exc).__name__, _exc)
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=1.0)
                except Exception as _exc:
                    _mc_logger.debug("suppressed %s at pc_to_phone_input.py:459: %s", type(_exc).__name__, _exc)

    @staticmethod
    def _is_release_uinput(cmd: str) -> bool:
        return (
            cmd.startswith("__REL__:")
            or cmd.startswith("uinput -K -u ")
            or cmd.startswith("uinput -M -u ")
        )

    def _enqueue(self, cmd: str) -> None:
        try:
            self._cmd_q.put_nowait(cmd)
            self._wakeup.set()
        except queue.Full:
            # Drop low-priority move events first; never discard key/button release events.
            if cmd.startswith("uinput -M -m "):
                return
            preserved: List[str] = []
            dropped_one = False
            while True:
                try:
                    item = self._cmd_q.get_nowait()
                except queue.Empty:
                    break
                if not dropped_one and not self._is_release_uinput(item):
                    dropped_one = True
                    continue
                preserved.append(item)
            for item in preserved:
                try:
                    self._cmd_q.put_nowait(item)
                except queue.Full:
                    break
            try:
                self._cmd_q.put_nowait(cmd)
                self._wakeup.set()
            except queue.Full as _exc:
                _mc_logger.debug("suppressed %s at pc_to_phone_input.py:497: %s", type(_exc).__name__, _exc)

    def _set_latest_move(self, x: int, y: int) -> None:
        with self._move_lock:
            self._pending_move = (x, y)
        self._wakeup.set()

    def _drain_and_release_phone_inputs(self) -> None:
        # Clear pending commands and stale coordinates so no queued down events fire after deactivation
        with self._move_lock:
            self._pending_move = None
        while True:
            try:
                self._cmd_q.get_nowait()
            except queue.Empty:
                break
        with self._held_lock:
            btns = list(self._held_ohos_btns)
            self._held_ohos_btns.clear()
            keys = list(self._held_ohos_keys)
            self._held_ohos_keys.clear()
            for b in btns:
                self._pending_releases.add(f"uinput -M -u {b}")
            for k in keys:
                self._pending_releases.add(f"uinput -K -u {k}")
        for b in btns:
            self._enqueue(f"__REL__:uinput -M -u {b}")
        for k in keys:
            self._enqueue(f"__REL__:uinput -K -u {k}")

    def _flush_pending_move_now(self) -> bool:
        with self._move_lock:
            mv = self._pending_move
            self._pending_move = None
        if mv is None:
            return False
        with self._state_lock:
            if not self.active or self._active_backend != "harmony":
                return False
            proc = self._open_shell("harmony")
        if proc and proc.stdin:
            try:
                proc.stdin.write(f"uinput -M -m {mv[0]} {mv[1]}\n".encode("utf-8"))
                proc.stdin.flush()
                return True
            except Exception:
                self._close_shell()
        return False

    def _sender_loop(self) -> None:
        last_move_sent = 0.0
        move_interval = 0.014
        while True:
            wait_sec = 0.05
            with self._move_lock:
                has_pending_move = self._pending_move is not None
            if has_pending_move and self.active and self._active_backend == "harmony":
                rem = move_interval - (time.perf_counter() - last_move_sent)
                wait_sec = max(0.001, rem) if rem > 0 else 0.0
            if wait_sec > 0:
                self._wakeup.wait(timeout=wait_sec)
            self._wakeup.clear()
            # 1. Drain discrete clicks/keys/releases immediately, flushing latest move BEFORE any click
            while True:
                try:
                    cmd = self._cmd_q.get_nowait()
                except queue.Empty:
                    break
                is_release = cmd.startswith("__REL__:")
                if is_release:
                    cmd = cmd[8:]
                elif not self.active:
                    continue
                if not is_release and self._active_backend == "harmony":
                    if self._flush_pending_move_now():
                        last_move_sent = time.perf_counter()
                with self._state_lock:
                    be = "harmony" if is_release else self._active_backend
                    proc = self._open_shell(be)
                if not proc or not proc.stdin:
                    if self.active:
                        self.set_active(False, via_edge=False, reason="控制通道失败，自动归还电脑鼠标")
                    break
                try:
                    proc.stdin.write((cmd + "\n").encode("utf-8"))
                    proc.stdin.flush()
                    if is_release:
                        with self._held_lock:
                            self._pending_releases.discard(cmd)
                except Exception:
                    self._close_shell()
            # 2. Flush only the SINGLE latest mouse coordinate at 14ms cadence (zero 50ms tail lag)
            if self.active and self._active_backend == "harmony":
                now = time.perf_counter()
                if now - last_move_sent >= move_interval:
                    if self._flush_pending_move_now():
                        last_move_sent = now

    def set_edge_enabled(self, enabled: bool) -> bool:
        self.edge_enabled = bool(enabled)
        self._edge_hits = 0
        self._sync_hooks()
        self._log(
            f"已开启边缘穿越键鼠共享（物理屏幕 {self._screen_w}x{self._screen_h}，按 Esc/F12 随时退出）"
            if self.edge_enabled
            else "已关闭边缘自动穿越（安全模式：不挂载全局鼠标钩子，可按 Ctrl+Alt+M 手动开启）"
        )
        return self.edge_enabled

    def set_active(self, enable: bool, via_edge: bool = False, entry_y_ratio: float = 0.5, reason: str = "") -> bool:
        if not IS_WINDOWS:
            return False
        now = time.perf_counter()
        if enable:
            if not self._hdc_ready:
                hdc_path, target = self._get_hdc_and_target()
                self._cached_hdc, self._cached_target = hdc_path or "", target
                self._hdc_ready = bool(hdc_path and target)
            if not self._adb_ready:
                adb_path = find_adb()
                adb_devs = list_adb_devices(adb_path) if adb_path else []
                self._cached_adb = adb_path or ""
                self._cached_adb_target = adb_devs[0] if adb_devs else None
                self._adb_ready = bool(adb_path and self._cached_adb_target)
            backend = self._pick_backend()
            if not backend:
                if not via_edge:
                    self._log("开启键鼠共享失败：未检测到已连接的鸿蒙 HDC 或安卓 ADB 设备")
                self.active = False
                self._sync_hooks()
                return False
            with self._state_lock:
                self._active_backend = backend
                if backend == "android":
                    if self._cached_adb and self._cached_adb_target:
                        self._probe_android_size(self._cached_adb, self._cached_adb_target)
                    self._phone_w = self._android_w
                    self._phone_h = self._android_h
                else:
                    self._phone_w = 1280
                    self._phone_h = 2832
            self._refresh_screen_metrics()
            pt = POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            if via_edge:
                self._anchor_x = max(10, self._screen_w - 4) if self.edge_side == "right" else 4
                self._anchor_y = max(10, min(self._screen_h - 10, pt.y))
                self._phone_x = 24.0 if self.edge_side == "right" else float(self._phone_w - 24)
                self._phone_y = max(40.0, min(float(self._phone_h - 40), entry_y_ratio * self._phone_h))
            else:
                self._anchor_x = max(20, min(self._screen_w - 20, pt.x))
                self._anchor_y = max(20, min(self._screen_h - 20, pt.y))
                self._phone_x = self._phone_w * 0.5
                self._phone_y = self._phone_h * 0.5
            self._edge_hits = 0
            self._last_switch_ts = now
            self._last_active_input = now
            self.active = True
            self._sync_hooks()
            if backend == "harmony":
                self._set_latest_move(int(self._phone_x), int(self._phone_y))
                self._log("已切入鸿蒙键鼠控制（低延迟合并模式 · 按 Esc / F12 / 鼠标中键 或 Ctrl+Alt+M 切回电脑）")
            else:
                self._log(f"已切入安卓键鼠控制（{self._cached_adb_target} · 左键点击、右键返回、滚轮滑动 · 按 Esc / F12 / 中键切回电脑）")
            return True
        else:
            was_active = self.active
            self.active = False
            self._edge_hits = 0
            self._last_switch_ts = now
            self._sync_hooks()
            self._drain_and_release_phone_inputs()
            if was_active:
                # Always restore cursor clearly inside screen bounds
                ret_x = int(max(80, min(self._screen_w - 80, self._screen_w - 120 if via_edge else self._screen_w // 2)))
                ret_y = int(max(80, min(self._screen_h - 80, (self._phone_y / max(1, self._phone_h)) * self._screen_h if via_edge else self._screen_h // 2)))
                user32.SetCursorPos(ret_x, ret_y)
                self._log(reason or "已切回电脑键鼠控制")
            return False

    def toggle(self) -> bool:
        return self.set_active(not self.active, via_edge=False)

    def _hook_thread(self) -> None:
        self._hook_tid = ctypes.windll.kernel32.GetCurrentThreadId()
        user32.RegisterHotKey(None, 1, MOD_CONTROL | MOD_ALT, 0x4D)
        h_mouse: Optional[wt.HHOOK] = None
        h_kb: Optional[wt.HHOOK] = None

        def mouse_cb(nCode: int, wParam: int, lParam: int) -> int:
            try:
                if nCode >= 0:
                    ms = ctypes.cast(lParam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                    now = time.perf_counter()

                    if not self.active:
                        if (
                            wParam == WM_MOUSEMOVE
                            and self.edge_enabled
                            and self._is_any_target_ready()
                            and (now - self._last_switch_ts) > 0.6
                        ):
                            vx = getattr(self, "_virt_x", 0)
                            vy = getattr(self, "_virt_y", 0)
                            vw = getattr(self, "_virt_w", self._screen_w)
                            vh = getattr(self, "_virt_h", self._screen_h)
                            hit_edge = (
                                (self.edge_side == "right" and ms.pt.x >= vx + vw - 2)
                                or (self.edge_side == "left" and ms.pt.x <= vx + 1)
                            )
                            if hit_edge:
                                self._edge_hits = (self._edge_hits + 1) if (now - self._last_edge_ts <= 0.25) else 1
                                self._last_edge_ts = now
                                if self._edge_hits >= 5:
                                    ratio = max(0.05, min(0.95, (ms.pt.y - vy) / max(1, vh)))
                                    self.set_active(True, via_edge=True, entry_y_ratio=ratio)
                                    return 1
                            else:
                                self._edge_hits = 0
                        return user32.CallNextHookEx(None, nCode, wParam, lParam)

                    # Fail-safe: middle click always releases back to PC immediately
                    if wParam == WM_MBUTTONDOWN:
                        self.set_active(False, via_edge=False, reason="鼠标中键已切回电脑")
                        return 1

                    self._last_active_input = now
                    if wParam == WM_MOUSEMOVE:
                        dx = ms.pt.x - self._anchor_x
                        dy = ms.pt.y - self._anchor_y
                        if dx != 0 or dy != 0:
                            self._phone_x += dx * 1.4
                            self._phone_y = max(0.0, min(float(self._phone_h), self._phone_y + dy * 1.4))
                            if self.edge_enabled and (now - self._last_switch_ts) > 0.35:
                                if self.edge_side == "right" and self._phone_x < -20.0 and dx < 0:
                                    self.set_active(False, via_edge=True)
                                    return 1
                                if self.edge_side == "left" and self._phone_x > (self._phone_w + 20.0) and dx > 0:
                                    self.set_active(False, via_edge=True)
                                    return 1
                            self._phone_x = max(0.0, min(float(self._phone_w), self._phone_x))
                            if self._active_backend == "harmony":
                                self._set_latest_move(int(self._phone_x), int(self._phone_y))
                        return 1
                    if wParam == WM_LBUTTONDOWN:
                        if self._active_backend == "android":
                            self._enqueue(f"input tap {int(self._phone_x)} {int(self._phone_y)}")
                            return 1
                        with self._held_lock:
                            self._held_ohos_btns.add(0)
                        self._enqueue("uinput -M -d 0")
                        return 1
                    if wParam == WM_LBUTTONUP:
                        if self._active_backend == "android":
                            return 1
                        with self._held_lock:
                            self._held_ohos_btns.discard(0)
                        self._enqueue("uinput -M -u 0")
                        return 1
                    if wParam == WM_RBUTTONDOWN:
                        if self._active_backend == "android":
                            self._enqueue("input keyevent 4")
                            return 1
                        with self._held_lock:
                            self._held_ohos_btns.add(1)
                        self._enqueue("uinput -M -d 1")
                        return 1
                    if wParam == WM_RBUTTONUP:
                        if self._active_backend == "android":
                            return 1
                        with self._held_lock:
                            self._held_ohos_btns.discard(1)
                        self._enqueue("uinput -M -u 1")
                        return 1
                    if wParam == WM_MOUSEWHEEL:
                        delta = ctypes.c_short((ms.mouseData >> 16) & 0xFFFF).value
                        if self._active_backend == "android":
                            cx, cy = int(self._phone_x), int(self._phone_y)
                            y2 = max(60, min(self._phone_h - 60, cy + (260 if delta > 0 else -260)))
                            self._enqueue(f"input swipe {cx} {cy} {cx} {y2} 90")
                            return 1
                        step = -3 if delta > 0 else 3
                        self._enqueue(f"uinput -M -s {step}")
                        return 1
            except Exception:
                # Never trap cursor on unexpected error
                self.set_active(False, via_edge=False, reason="鼠标钩子异常，自动归还电脑鼠标")
            return user32.CallNextHookEx(None, nCode, wParam, lParam)

        def kb_cb(nCode: int, wParam: int, lParam: int) -> int:
            try:
                if nCode >= 0 and self.active:
                    kb = ctypes.cast(lParam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                    vk = int(kb.vkCode)
                    # Instant escapes: Esc (0x1B), F12 (0x7B), Ctrl+Alt+M
                    if vk in (0x1B, 0x7B) and wParam in (WM_KEYDOWN, WM_SYSKEYDOWN):
                        self.set_active(False, via_edge=False, reason="快捷键已切回电脑")
                        return 1
                    ctrl_down = (user32.GetAsyncKeyState(0x11) & 0x8000) != 0
                    alt_down = (user32.GetAsyncKeyState(0x12) & 0x8000) != 0
                    if vk == 0x4D and ctrl_down and alt_down:
                        if wParam in (WM_KEYDOWN, WM_SYSKEYDOWN):
                            self.set_active(False, via_edge=False)
                        return 1
                    if self._active_backend == "android":
                        ak = VK_TO_ANDROID.get(vk)
                        if ak is not None and wParam in (WM_KEYDOWN, WM_SYSKEYDOWN):
                            self._last_active_input = time.perf_counter()
                            self._enqueue(f"input keyevent {ak}")
                        return 1
                    ohos = VK_TO_OHOS.get(vk)
                    if ohos is not None:
                        self._last_active_input = time.perf_counter()
                        if wParam in (WM_KEYDOWN, WM_SYSKEYDOWN):
                            with self._held_lock:
                                self._held_ohos_keys.add(ohos)
                            self._enqueue(f"uinput -K -d {ohos}")
                        elif wParam in (WM_KEYUP, WM_SYSKEYUP):
                            with self._held_lock:
                                self._held_ohos_keys.discard(ohos)
                            self._enqueue(f"uinput -K -u {ohos}")
                        return 1
            except Exception:
                self.set_active(False, via_edge=False, reason="键盘钩子异常，自动归还电脑鼠标")
            return user32.CallNextHookEx(None, nCode, wParam, lParam)

        m_proc = HOOKPROC(mouse_cb)
        k_proc = HOOKPROC(kb_cb)

        def apply_hooks() -> None:
            nonlocal h_mouse, h_kb
            need_mouse = self.active or self.edge_enabled
            need_kb = self.active
            if need_mouse and not h_mouse:
                h_mouse = user32.SetWindowsHookExW(WH_MOUSE_LL, m_proc, None, 0)
            elif not need_mouse and h_mouse:
                user32.UnhookWindowsHookEx(h_mouse)
                h_mouse = None
            if need_kb and not h_kb:
                h_kb = user32.SetWindowsHookExW(WH_KEYBOARD_LL, k_proc, None, 0)
            elif not need_kb and h_kb:
                user32.UnhookWindowsHookEx(h_kb)
                h_kb = None

        apply_hooks()
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
            if msg.message == WM_HOTKEY and msg.wParam == 1:
                self.toggle()
            elif msg.message == WM_APP_SYNC_HOOKS:
                apply_hooks()
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        if h_mouse:
            user32.UnhookWindowsHookEx(h_mouse)
        if h_kb:
            user32.UnhookWindowsHookEx(h_kb)
