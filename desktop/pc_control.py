"""
Windows PC Remote Control executor for Phone & Tablet -> PC control (zero external dependencies).
Uses native Win32 SendInput with real hardware scan codes (MapVirtualKeyW) + ViGEmBus vgamepad.
v1.6.1: Accurate SendInput return-value & UIPI block detection, key_down/key_up held-key tracking.
"""
from __future__ import annotations
import logging as _mc_logging
_mc_logger = _mc_logging.getLogger(__name__)

import ctypes
import ctypes.wintypes as wt
import math
import platform
import threading
import time
from typing import Any, Dict, List, Optional

IS_WINDOWS = platform.system() == "Windows"

if IS_WINDOWS:
    user32 = ctypes.windll.user32

    INPUT_MOUSE = 0
    INPUT_KEYBOARD = 1

    MOUSEEVENTF_MOVE = 0x0001
    MOUSEEVENTF_LEFTDOWN = 0x0002
    MOUSEEVENTF_LEFTUP = 0x0004
    MOUSEEVENTF_RIGHTDOWN = 0x0008
    MOUSEEVENTF_RIGHTUP = 0x0010
    MOUSEEVENTF_MIDDLEDOWN = 0x0020
    MOUSEEVENTF_MIDDLEUP = 0x0040
    MOUSEEVENTF_WHEEL = 0x0800
    MOUSEEVENTF_HWHEEL = 0x01000
    MOUSEEVENTF_VIRTUALDESK = 0x4000
    MOUSEEVENTF_ABSOLUTE = 0x8000

    KEYEVENTF_EXTENDEDKEY = 0x0001
    KEYEVENTF_KEYUP = 0x0002
    KEYEVENTF_UNICODE = 0x0004

    EXTENDED_VKS = {
        0x21, 0x22, 0x23, 0x24,
        0x25, 0x26, 0x27, 0x28,
        0x2D, 0x2E,
        0x5B, 0x5C,
    }

    MOD_VK_MAP = {
        "ctrl": 0x11,
        "shift": 0x10,
        "alt": 0x12,
        "win": 0x5B,
    }

    ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wt.LONG),
            ("dy", wt.LONG),
            ("mouseData", wt.DWORD),
            ("dwFlags", wt.DWORD),
            ("time", wt.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wt.WORD),
            ("wScan", wt.WORD),
            ("dwFlags", wt.DWORD),
            ("time", wt.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [
            ("uMsg", wt.DWORD),
            ("wParamL", wt.WORD),
            ("wParamH", wt.WORD),
        ]

    class _INPUTunion(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _anonymous_ = ("u",)
        _fields_ = [("type", wt.DWORD), ("u", _INPUTunion)]

    user32.SendInput.argtypes = [wt.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
    user32.SendInput.restype = wt.UINT
    user32.MapVirtualKeyW.argtypes = [wt.UINT, wt.UINT]
    user32.MapVirtualKeyW.restype = wt.UINT
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int
    user32.LockWorkStation.argtypes = []
    user32.LockWorkStation.restype = wt.BOOL


_input_lock = threading.RLock()
_gamepad_lock = threading.RLock()
_uipi_tls = threading.local()
_held_mouse_buttons: set[str] = set()
_held_keys: set[int] = set()
_last_input_ts: float = 0.0
_watchdog_started: bool = False
_WATCHDOG_TIMEOUT_SEC: float = 4.0


def _has_active_held_inputs() -> bool:
    with _input_lock:
        if _held_mouse_buttons or _held_keys:
            return True
    with _gamepad_lock:
        if _GAMEPAD_ACTIVE:
            return True
    return False


def _ensure_watchdog() -> None:
    global _watchdog_started
    if _watchdog_started or not IS_WINDOWS:
        return
    with _input_lock:
        if _watchdog_started:
            return
        _watchdog_started = True

    def _loop() -> None:
        while True:
            time.sleep(0.5)
            try:
                if _has_active_held_inputs() and _last_input_ts > 0.0:
                    if (time.monotonic() - _last_input_ts) > _WATCHDOG_TIMEOUT_SEC:
                        release_all_inputs()
            except Exception as _exc:
                _mc_logger.debug("suppressed %s at pc_control.py:135: %s", type(_exc).__name__, _exc)

    threading.Thread(target=_loop, daemon=True, name="pc-input-watchdog").start()


def get_last_uipi_blocked() -> bool:
    """Return True if the most recent SendInput call on this thread was blocked (typically Windows UIPI/admin focus)."""
    return bool(getattr(_uipi_tls, "blocked", False))


def _send_inputs(items: List[Any]) -> bool:
    if not IS_WINDOWS or not items:
        return False
    with _input_lock:
        arr = (INPUT * len(items))(*items)
        sent = int(user32.SendInput(len(items), arr, ctypes.sizeof(INPUT)))
        if sent < len(items):
            _uipi_tls.blocked = True
            return False
        _uipi_tls.blocked = False
        return True


def _make_key_input(vk: int, key_up: bool = False) -> Any:
    scan = int(user32.MapVirtualKeyW(vk, 0)) & 0xFFFF
    flags = KEYEVENTF_KEYUP if key_up else 0
    if vk in EXTENDED_VKS:
        flags |= KEYEVENTF_EXTENDEDKEY
    inp = INPUT(type=INPUT_KEYBOARD)
    inp.ki = KEYBDINPUT(vk & 0xFFFF, scan, flags, 0, 0)
    return inp


def move_mouse(dx: int, dy: int) -> bool:
    if not IS_WINDOWS:
        return False
    cdx = max(-2000, min(2000, int(dx)))
    cdy = max(-2000, min(2000, int(dy)))
    if cdx == 0 and cdy == 0:
        return True
    inp = INPUT(type=INPUT_MOUSE)
    inp.mi = MOUSEINPUT(dx=cdx, dy=cdy, mouseData=0, dwFlags=MOUSEEVENTF_MOVE, time=0, dwExtraInfo=0)
    return _send_inputs([inp])


def move_mouse_abs(
    nx: float,
    ny: float,
    mon_left: Any = None,
    mon_top: Any = None,
    mon_w: Any = None,
    mon_h: Any = None,
) -> bool:
    """Move cursor to normalized [0.0, 1.0] position inside a monitor (or virtual desktop)."""
    if not IS_WINDOWS:
        return False
    vx = int(user32.GetSystemMetrics(76))  # SM_XVIRTUALSCREEN
    vy = int(user32.GetSystemMetrics(77))  # SM_YVIRTUALSCREEN
    vw = max(1, int(user32.GetSystemMetrics(78)))  # SM_CXVIRTUALSCREEN
    vh = max(1, int(user32.GetSystemMetrics(79)))  # SM_CYVIRTUALSCREEN
    try:
        ml = int(mon_left) if mon_left is not None else vx
        mt = int(mon_top) if mon_top is not None else vy
        mw = max(1, int(mon_w)) if mon_w is not None else vw
        mh = max(1, int(mon_h)) if mon_h is not None else vh
    except (ValueError, TypeError):
        ml, mt, mw, mh = vx, vy, vw, vh
    px = ml + _safe_float(nx, 0.0, 1.0, 0.5) * (mw - 1)
    py = mt + _safe_float(ny, 0.0, 1.0, 0.5) * (mh - 1)
    ax = int(round(((px - vx) * 65535.0) / float(max(1, vw - 1))))
    ay = int(round(((py - vy) * 65535.0) / float(max(1, vh - 1))))
    ax = max(0, min(65535, ax))
    ay = max(0, min(65535, ay))
    inp = INPUT(type=INPUT_MOUSE)
    inp.mi = MOUSEINPUT(
        dx=ax,
        dy=ay,
        mouseData=0,
        dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
        time=0,
        dwExtraInfo=0,
    )
    return _send_inputs([inp])


def mouse_button(button: str = "left", state: str = "down") -> bool:
    if not IS_WINDOWS:
        return False
    if button == "right":
        down_flag, up_flag = MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP
    elif button == "middle":
        down_flag, up_flag = MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP
    elif button == "left":
        down_flag, up_flag = MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP
    else:
        return False
    if state == "down":
        flag = down_flag
    elif state == "up":
        flag = up_flag
    else:
        return False
    inp = INPUT(type=INPUT_MOUSE)
    inp.mi = MOUSEINPUT(0, 0, 0, flag, 0, 0)
    with _input_lock:
        ok = _send_inputs([inp])
        if ok:
            if state == "down":
                _held_mouse_buttons.add(button)
            else:
                _held_mouse_buttons.discard(button)
        return ok


def key_state(vk: int, state: str = "down") -> bool:
    """Press or release a single virtual key with held-key tracking for safe release_all cleanup."""
    if not IS_WINDOWS or vk <= 0 or vk > 0xFE:
        return False
    is_up = str(state).lower() == "up"
    with _input_lock:
        ok = _send_inputs([_make_key_input(vk, key_up=is_up)])
        if ok:
            if is_up:
                _held_keys.discard(vk)
            else:
                _held_keys.add(vk)
        return ok


def _reset_gamepad_state() -> None:
    global _GAMEPAD_ACTIVE
    with _gamepad_lock:
        _GAMEPAD_STATE.update({"lx": 0.0, "ly": 0.0, "rx": 0.0, "ry": 0.0})
        _GAMEPAD_ACTIVE = False
        if _GAMEPAD is not None:
            try:
                _GAMEPAD.reset()
                _GAMEPAD.update()
            except Exception as _exc:
                _mc_logger.debug("suppressed %s at pc_control.py:274: %s", type(_exc).__name__, _exc)


def release_all_inputs() -> bool:
    if not IS_WINDOWS:
        _reset_gamepad_state()
        return False
    with _input_lock:
        btns = list(_held_mouse_buttons)
        keys = list(_held_keys)
        ups: List[Any] = []
        for btn in btns:
            if btn == "right":
                flag = MOUSEEVENTF_RIGHTUP
            elif btn == "middle":
                flag = MOUSEEVENTF_MIDDLEUP
            else:
                flag = MOUSEEVENTF_LEFTUP
            inp = INPUT(type=INPUT_MOUSE)
            inp.mi = MOUSEINPUT(0, 0, 0, flag, 0, 0)
            ups.append(inp)
        for vk in keys:
            ups.append(_make_key_input(vk, key_up=True))
        ok = True
        if ups:
            ok = _send_inputs(ups)
        _held_mouse_buttons.clear()
        _held_keys.clear()
    _reset_gamepad_state()
    return ok


def click_mouse(button: str = "left") -> bool:
    if not IS_WINDOWS:
        return False
    if button == "left":
        down, up = MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP
    elif button == "right":
        down, up = MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP
    elif button == "middle":
        down, up = MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP
    else:
        return False
    i1 = INPUT(type=INPUT_MOUSE)
    i1.mi = MOUSEINPUT(0, 0, 0, down, 0, 0)
    i2 = INPUT(type=INPUT_MOUSE)
    i2.mi = MOUSEINPUT(0, 0, 0, up, 0, 0)
    return _send_inputs([i1, i2])


def scroll_mouse(delta: int, horizontal: bool = False) -> bool:
    if not IS_WINDOWS:
        return False
    flag = MOUSEEVENTF_HWHEEL if horizontal else MOUSEEVENTF_WHEEL
    inp = INPUT(type=INPUT_MOUSE)
    inp.mi = MOUSEINPUT(0, 0, wt.DWORD(int(delta) & 0xFFFFFFFF), flag, 0, 0)
    return _send_inputs([inp])


def zoom_mouse(delta: int) -> bool:
    if not IS_WINDOWS:
        return False
    if delta == 0:
        return True
    w = INPUT(type=INPUT_MOUSE)
    w.mi = MOUSEINPUT(0, 0, wt.DWORD(int(delta) & 0xFFFFFFFF), MOUSEEVENTF_WHEEL, 0, 0)
    return _send_inputs([_make_key_input(0x11, False), w, _make_key_input(0x11, True)])


def _vk_tap(vk: int) -> bool:
    return _send_inputs([_make_key_input(vk, False), _make_key_input(vk, True)])


def _vk_combo(vks: List[int]) -> bool:
    seq: List[Any] = [_make_key_input(vk, False) for vk in vks]
    seq.extend(_make_key_input(vk, True) for vk in reversed(vks))
    return _send_inputs(seq)


def send_hardware_key(vk: int, mods: List[str] | None = None) -> bool:
    if not IS_WINDOWS or vk <= 0 or vk > 0xFE:
        return False
    mod_vks = [MOD_VK_MAP[m] for m in (mods or []) if m in MOD_VK_MAP]
    if mod_vks:
        return _vk_combo(mod_vks + [vk])
    return _vk_tap(vk)


def type_unicode_text(text: str) -> bool:
    if not IS_WINDOWS:
        return False
    if not text:
        return True
    if len(text) > 4096:
        text = text[:4096]
    raw = text.encode("utf-16le")
    seq: List[Any] = []
    for i in range(0, len(raw), 2):
        code_unit = int.from_bytes(raw[i : i + 2], "little")
        if code_unit == 0x000A:
            seq.append(_make_key_input(0x0D, False))
            seq.append(_make_key_input(0x0D, True))
        else:
            d = INPUT(type=INPUT_KEYBOARD)
            d.ki = KEYBDINPUT(0, code_unit, KEYEVENTF_UNICODE, 0, 0)
            u = INPUT(type=INPUT_KEYBOARD)
            u.ki = KEYBDINPUT(0, code_unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, 0, 0)
            seq.append(d)
            seq.append(u)
    batch_size = 256
    for idx in range(0, len(seq), batch_size):
        if not _send_inputs(seq[idx : idx + batch_size]):
            return False
    return True


SHORTCUT_MAP = {
    "ppt_prev": lambda: _vk_tap(0x25),
    "ppt_next": lambda: _vk_tap(0x27),
    "up": lambda: _vk_tap(0x26),
    "down": lambda: _vk_tap(0x28),
    "enter": lambda: _vk_tap(0x0D),
    "backspace": lambda: _vk_tap(0x08),
    "esc": lambda: _vk_tap(0x1B),
    "space": lambda: _vk_tap(0x20),
    "tab": lambda: _vk_tap(0x09),
    "play_pause": lambda: _vk_tap(0xB3),
    "vol_mute": lambda: _vk_tap(0xAD),
    "vol_down": lambda: _vk_tap(0xAE),
    "vol_up": lambda: _vk_tap(0xAF),
    "desktop": lambda: _vk_combo([0x5B, 0x44]),
    "task_view": lambda: _vk_combo([0x5B, 0x09]),
    "alt_tab": lambda: _vk_combo([0x12, 0x09]),
    "alt_shift_tab": lambda: _vk_combo([0x12, 0x10, 0x09]),
    "win_search": lambda: _vk_combo([0x5B, 0x53]),
    "desk_left": lambda: _vk_combo([0x5B, 0x11, 0x25]),
    "desk_right": lambda: _vk_combo([0x5B, 0x11, 0x27]),
    "notif_center": lambda: _vk_combo([0x5B, 0x4E]),
    "middle_click": lambda: click_mouse("middle"),
    "release_all": release_all_inputs,
    "ctrl_c": lambda: _vk_combo([0x11, 0x43]),
    "ctrl_v": lambda: _vk_combo([0x11, 0x56]),
    "ctrl_x": lambda: _vk_combo([0x11, 0x58]),
    "ctrl_a": lambda: _vk_combo([0x11, 0x41]),
    "ctrl_z": lambda: _vk_combo([0x11, 0x5A]),
    "ctrl_s": lambda: _vk_combo([0x11, 0x53]),
    "ime_switch": lambda: _vk_tap(0x10),
    "lock": lambda: bool(user32.LockWorkStation()) if IS_WINDOWS else False,
}

# ── Virtual Xbox 360 Gamepad (ViGEmBus via vgamepad) ─────────────────────
_GAMEPAD: Any = None
_GAMEPAD_BTN_MAP: Dict[str, int] = {}
_GAMEPAD_STATE: Dict[str, float] = {"lx": 0.0, "ly": 0.0, "rx": 0.0, "ry": 0.0}
_GAMEPAD_ACTIVE: bool = False


def _ensure_gamepad() -> Any:
    global _GAMEPAD, _GAMEPAD_BTN_MAP
    with _gamepad_lock:
        if _GAMEPAD is not None:
            return _GAMEPAD
        try:
            import vgamepad as vg  # type: ignore
            _GAMEPAD = vg.VX360Gamepad()
            B = vg.XUSB_BUTTON
            _GAMEPAD_BTN_MAP = {
                "A": B.XUSB_GAMEPAD_A, "B": B.XUSB_GAMEPAD_B,
                "X": B.XUSB_GAMEPAD_X, "Y": B.XUSB_GAMEPAD_Y,
                "LB": B.XUSB_GAMEPAD_LEFT_SHOULDER, "RB": B.XUSB_GAMEPAD_RIGHT_SHOULDER,
                "BACK": B.XUSB_GAMEPAD_BACK, "START": B.XUSB_GAMEPAD_START,
                "GUIDE": B.XUSB_GAMEPAD_GUIDE,
                "LS": B.XUSB_GAMEPAD_LEFT_THUMB, "RS": B.XUSB_GAMEPAD_RIGHT_THUMB,
                "UP": B.XUSB_GAMEPAD_DPAD_UP, "DOWN": B.XUSB_GAMEPAD_DPAD_DOWN,
                "LEFT": B.XUSB_GAMEPAD_DPAD_LEFT, "RIGHT": B.XUSB_GAMEPAD_DPAD_RIGHT,
            }
            return _GAMEPAD
        except Exception:
            return None


def _disconnect_gamepad() -> None:
    global _GAMEPAD, _GAMEPAD_ACTIVE
    with _gamepad_lock:
        if _GAMEPAD is not None:
            try:
                _GAMEPAD.reset()
                _GAMEPAD.update()
            except Exception as _exc:
                _mc_logger.debug("suppressed %s at pc_control.py:463: %s", type(_exc).__name__, _exc)
            _GAMEPAD = None
        _GAMEPAD_STATE.update({"lx": 0.0, "ly": 0.0, "rx": 0.0, "ry": 0.0})
        _GAMEPAD_ACTIVE = False


def handle_gamepad_command(cmd: Dict[str, Any]) -> bool:
    global _GAMEPAD_ACTIVE
    with _gamepad_lock:
        if cmd.get("disconnect"):
            _disconnect_gamepad()
            return True
        gp = _ensure_gamepad()
        if gp is None:
            return False
        try:
            if cmd.get("reset"):
                gp.reset()
                _GAMEPAD_STATE.update({"lx": 0.0, "ly": 0.0, "rx": 0.0, "ry": 0.0})
                _GAMEPAD_ACTIVE = False
                gp.update()
                return True
            btn_name = str(cmd.get("btn", "")).upper()
            if btn_name and btn_name in _GAMEPAD_BTN_MAP:
                code = _GAMEPAD_BTN_MAP[btn_name]
                if str(cmd.get("state", "down")).lower() == "down":
                    gp.press_button(button=code)
                    _GAMEPAD_ACTIVE = True
                else:
                    gp.release_button(button=code)
            if "lt" in cmd:
                v = _safe_float(cmd["lt"], 0.0, 1.0)
                gp.left_trigger_float(value_float=v)
                if v > 0.01:
                    _GAMEPAD_ACTIVE = True
            if "rt" in cmd:
                v = _safe_float(cmd["rt"], 0.0, 1.0)
                gp.right_trigger_float(value_float=v)
                if v > 0.01:
                    _GAMEPAD_ACTIVE = True
            if "lx" in cmd or "ly" in cmd:
                if "lx" in cmd:
                    _GAMEPAD_STATE["lx"] = _safe_float(cmd["lx"], -1.0, 1.0)
                if "ly" in cmd:
                    _GAMEPAD_STATE["ly"] = _safe_float(cmd["ly"], -1.0, 1.0)
                gp.left_joystick_float(x_value_float=_GAMEPAD_STATE["lx"], y_value_float=_GAMEPAD_STATE["ly"])
                if abs(_GAMEPAD_STATE["lx"]) > 0.01 or abs(_GAMEPAD_STATE["ly"]) > 0.01:
                    _GAMEPAD_ACTIVE = True
            if "rx" in cmd or "ry" in cmd:
                if "rx" in cmd:
                    _GAMEPAD_STATE["rx"] = _safe_float(cmd["rx"], -1.0, 1.0)
                if "ry" in cmd:
                    _GAMEPAD_STATE["ry"] = _safe_float(cmd["ry"], -1.0, 1.0)
                gp.right_joystick_float(x_value_float=_GAMEPAD_STATE["rx"], y_value_float=_GAMEPAD_STATE["ry"])
                if abs(_GAMEPAD_STATE["rx"]) > 0.01 or abs(_GAMEPAD_STATE["ry"]) > 0.01:
                    _GAMEPAD_ACTIVE = True
            gp.update()
            return True
        except Exception:
            return False


def _safe_float(val: Any, lo: float, hi: float, default: float = 0.0) -> float:
    try:
        f = float(val)
    except (ValueError, TypeError):
        return default
    if f != f or f == float("inf") or f == float("-inf"):
        return default
    return max(lo, min(hi, f))


def _safe_int(val: Any, lo: int, hi: int) -> Optional[int]:
    """Parse finite numeric input to int and clamp to [lo, hi]; reject bool/None/NaN/Inf/invalid."""
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, int):
        return max(lo, min(hi, val))
    if isinstance(val, float):
        if not math.isfinite(val):
            return None
        clamped = max(float(lo), min(float(hi), val))
        return max(lo, min(hi, int(round(clamped))))
    if isinstance(val, str):
        s = val.strip()
        if not s or len(s) > 64:
            return None
        try:
            f = float(s)
        except ValueError:
            return None
        if not math.isfinite(f):
            return None
        clamped = max(float(lo), min(float(hi), f))
        return max(lo, min(hi, int(round(clamped))))
    return None


def _parse_vk(val: Any) -> Optional[int]:
    """Strictly parse a Win32 virtual-key code (integer 1..254, non-bool)."""
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, int):
        return val if 1 <= val <= 0xFE else None
    if isinstance(val, str):
        s = val.strip()
        if not s or len(s) > 3 or not (s.isascii() and s.isdigit()):
            return None
        v = int(s, 10)
        return v if 1 <= v <= 0xFE else None
    return None


def execute_pc_command(cmd: Dict[str, Any]) -> bool:
    global _last_input_ts
    if not IS_WINDOWS or not isinstance(cmd, dict):
        return False
    _ensure_watchdog()
    kind = str(cmd.get("type", ""))
    if kind not in (
        "heartbeat", "move", "mouse_abs", "mouse_btn", "click", "scroll", "hscroll",
        "zoom", "gamepad", "release_all", "key_down", "key_up", "key", "text", "action",
    ):
        return False
    if kind == "heartbeat":
        if _has_active_held_inputs():
            _last_input_ts = time.monotonic()
        return True
    _last_input_ts = time.monotonic()
    try:
        if kind == "move":
            dx = _safe_int(cmd.get("dx", 0), -2000, 2000)
            dy = _safe_int(cmd.get("dy", 0), -2000, 2000)
            if dx is None or dy is None:
                return False
            return move_mouse(dx, dy)
        if kind == "mouse_abs":
            return move_mouse_abs(
                _safe_float(cmd.get("nx", 0.5), 0.0, 1.0, 0.5),
                _safe_float(cmd.get("ny", 0.5), 0.0, 1.0, 0.5),
                cmd.get("monLeft"),
                cmd.get("monTop"),
                cmd.get("monWidth"),
                cmd.get("monHeight"),
            )
        if kind == "mouse_btn":
            btn = cmd.get("button")
            st = cmd.get("state")
            if not isinstance(btn, str) or not isinstance(st, str):
                return False
            return mouse_button(btn, st)
        if kind == "click":
            btn = cmd.get("button", "left")
            if not isinstance(btn, str) or btn not in ("left", "right", "middle"):
                return False
            return click_mouse(btn)
        if kind == "scroll":
            delta = _safe_int(cmd.get("delta", 0), -10000, 10000)
            if delta is None:
                return False
            return scroll_mouse(delta, False)
        if kind == "hscroll":
            delta = _safe_int(cmd.get("delta", 0), -10000, 10000)
            if delta is None:
                return False
            return scroll_mouse(delta, True)
        if kind == "zoom":
            delta = _safe_int(cmd.get("delta", 0), -10000, 10000)
            if delta is None:
                return False
            return zoom_mouse(delta)
        if kind == "gamepad":
            return handle_gamepad_command(cmd)
        if kind == "release_all":
            return release_all_inputs()
        if kind == "key_down":
            vk = _parse_vk(cmd.get("vk"))
            if vk is None:
                return False
            return key_state(vk, "down")
        if kind == "key_up":
            vk = _parse_vk(cmd.get("vk"))
            if vk is None:
                return False
            return key_state(vk, "up")
        if kind == "key":
            vk = _parse_vk(cmd.get("vk"))
            if vk is None:
                return False
            mods = cmd.get("mods", [])
            if not isinstance(mods, list):
                mods = []
            return send_hardware_key(vk, [str(m) for m in mods])
        if kind == "text":
            return type_unicode_text(str(cmd.get("text", "")).replace("\r\n", "\n"))
        if kind == "action":
            fn = SHORTCUT_MAP.get(str(cmd.get("name", "")))
            if fn:
                return bool(fn())
    except Exception:
        return False
    return False
