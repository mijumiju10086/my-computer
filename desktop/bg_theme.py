"""Shared gradient background theme persistence for PC, Tablet, and Phone."""
from __future__ import annotations

import json
import os
import re
import threading
import time
from typing import Any, Dict, List

_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_LOCK = threading.Lock()

BG_PRESETS: List[Dict[str, Any]] = [
    {
        "id": "aurora",
        "name": "极光蓝紫",
        "color1": "#1e3a8a",
        "color2": "#6d28d9",
        "color3": "#0f172a",
        "angle": 135,
    },
    {
        "id": "ocean",
        "name": "深海极青",
        "color1": "#0c4a6e",
        "color2": "#0d9488",
        "color3": "#082f49",
        "angle": 135,
    },
    {
        "id": "sunset",
        "name": "落日绯红",
        "color1": "#9d174d",
        "color2": "#ea580c",
        "color3": "#1e1b4b",
        "angle": 135,
    },
    {
        "id": "emerald",
        "name": "翡翠极光",
        "color1": "#065f46",
        "color2": "#0284c7",
        "color3": "#042f2e",
        "angle": 135,
    },
    {
        "id": "violet",
        "name": "星云紫韵",
        "color1": "#581c87",
        "color2": "#db2777",
        "color3": "#172554",
        "angle": 135,
    },
    {
        "id": "midnight",
        "name": "曜石流光",
        "color1": "#1e293b",
        "color2": "#2563eb",
        "color3": "#090d16",
        "angle": 135,
    },
]

_PRESET_MAP = {p["id"]: p for p in BG_PRESETS}


def _theme_file_path() -> str:
    local_appdata = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    cfg_dir = os.environ.get("MYCOMPUTER_DATA_DIR") or os.path.join(local_appdata, "MyComputer")
    return os.path.join(cfg_dir, "bg_theme.json")


def default_bg_theme() -> Dict[str, Any]:
    p = BG_PRESETS[0]
    return {
        "preset": p["id"],
        "color1": p["color1"],
        "color2": p["color2"],
        "color3": p["color3"],
        "angle": p["angle"],
        "updatedAt": 0,
    }


def _clean_hex(val: Any, fallback: str) -> str:
    s = str(val or "").strip()
    if _HEX_RE.match(s):
        return s.lower()
    return fallback


def normalize_bg_theme(raw: Dict[str, Any] | None, *, bump_ts: bool = False) -> Dict[str, Any]:
    base = default_bg_theme()
    if not isinstance(raw, dict):
        if bump_ts:
            base["updatedAt"] = int(time.time() * 1000)
        return base

    preset_id = str(raw.get("preset", "") or "").strip().lower()
    if preset_id in _PRESET_MAP and not raw.get("customOverride"):
        p = _PRESET_MAP[preset_id]
        c1 = _clean_hex(raw.get("color1"), p["color1"])
        c2 = _clean_hex(raw.get("color2"), p["color2"])
        c3 = _clean_hex(raw.get("color3"), p["color3"])
        try:
            ang = int(raw.get("angle", p["angle"])) % 360
        except (ValueError, TypeError):
            ang = p["angle"]
        if (c1, c2, c3) != (p["color1"], p["color2"], p["color3"]):
            preset_id = "custom"
    else:
        preset_id = "custom" if preset_id == "custom" else base["preset"]
        c1 = _clean_hex(raw.get("color1"), base["color1"])
        c2 = _clean_hex(raw.get("color2"), base["color2"])
        c3 = _clean_hex(raw.get("color3"), base["color3"])
        try:
            ang = int(raw.get("angle", base["angle"])) % 360
        except (ValueError, TypeError):
            ang = base["angle"]

    try:
        updated_at = int(raw.get("updatedAt", 0) or 0)
    except (ValueError, TypeError):
        updated_at = 0
    if bump_ts:
        updated_at = int(time.time() * 1000)

    return {
        "preset": preset_id,
        "color1": c1,
        "color2": c2,
        "color3": c3,
        "angle": ang,
        "updatedAt": updated_at,
    }


def load_bg_theme() -> Dict[str, Any]:
    path = _theme_file_path()
    with _LOCK:
        if not os.path.exists(path):
            return default_bg_theme()
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return normalize_bg_theme(data, bump_ts=False)
        except Exception:
            return default_bg_theme()


def save_bg_theme(raw: Dict[str, Any]) -> Dict[str, Any]:
    theme = normalize_bg_theme(raw, bump_ts=True)
    path = _theme_file_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    with _LOCK:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(theme, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    return theme
