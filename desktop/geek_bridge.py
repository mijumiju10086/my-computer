"""
PivotLink Geek Enhancement Bridge (Optional HDC Module — Default OFF).
Provides power-user capabilities when USB or Wireless HDC is available:
- Automatic HDC binary & target detection (USB + Wireless TCP)
- One-click USB -> Wireless HDC switch (tmode port 5555 + tconn)
- Incremental photo & screenshot sync via HarmonyOS `mediatool`
- Live screen preview (`snapshot_display`) + mouse/touch/keyboard remote control (`uinput`)
"""
from __future__ import annotations

import base64
import io
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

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


class GeekBridge:
    def __init__(self, synced_photos_dir: str) -> None:
        self.hdc_path: str = find_hdc()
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
        self._last_frame: Optional[bytes] = None
        self._last_frame_ts: float = 0.0
        self._cached_target: Optional[str] = None
        self._cached_target_ts: float = 0.0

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

    def list_targets(self) -> List[str]:
        rc, out, _ = self._run(["list", "targets"], timeout=6.0)
        if rc != 0:
            return []
        return [
            line.strip()
            for line in out.splitlines()
            if line.strip() and line.strip() != "[Empty]"
        ]

    def invalidate_target_cache(self) -> None:
        self._cached_target = None
        self._cached_target_ts = 0.0

    def active_target(self, force_refresh: bool = False) -> Optional[str]:
        now = time.time()
        if not force_refresh and self._cached_target and (now - self._cached_target_ts) < 4.0:
            return self._cached_target
        targets = self.list_targets()
        if not targets:
            self._cached_target = None
            self._cached_target_ts = now
            return None
        # Prefer USB target if present (lower latency), otherwise wireless target
        chosen = targets[0]
        for t in targets:
            if ":" not in t:
                chosen = t
                break
        self._cached_target = chosen
        self._cached_target_ts = now
        return chosen

    def status(self) -> Dict[str, Any]:
        targets = self.list_targets()
        usb_targets = [t for t in targets if ":" not in t]
        wifi_targets = [t for t in targets if ":" in t]
        active = usb_targets[0] if usb_targets else (wifi_targets[0] if wifi_targets else None)
        return {
            "ok": True,
            "available": bool(self.hdc_path),
            "hdcPath": self.hdc_path,
            "targets": targets,
            "usbTargets": usb_targets,
            "wifiTargets": wifi_targets,
            "activeTarget": active,
            "connected": bool(active),
            "screenWidth": self.screen_width,
            "screenHeight": self.screen_height,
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
                hint = f"连接 {addr} 失败（{hint}）。如手机正在开个人热点，请先插一次 USB 点此按钮开启 5555 端口再拔线。"
            return {"ok": False, "addr": addr, "error": hint, "output": out or err}
        return {"ok": True, "addr": addr, "output": out or err}

    def connect_wireless(self, addr: str) -> Dict[str, Any]:
        if ":" not in addr:
            addr = f"{addr}:5555"
        rc, out, err = self._run(["tconn", addr], timeout=10.0)
        ok = rc == 0 and ("OK" in out or "already" in out.lower() or addr in self.list_targets())
        return {"ok": ok, "addr": addr, "output": out or err}

    # --- Live Screen Preview & Remote Input ---
    def capture_screen(self, max_width: int = 400, quality: int = 70) -> Tuple[Optional[bytes], Optional[str]]:
        target = self.active_target()
        if not target:
            return None, "未检测到 HDC 设备（请插 USB 或连接无线调试）"

        with self._screen_lock:
            remote_path = "/data/local/tmp/pl_screen.jpeg"
            sw = max(240, int(max_width))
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
                except Exception:
                    pass

            # Fallback path: classic snapshot_display + file recv
            rc, out, err = self._run(["-t", target, "shell", f"snapshot_display -w {sw} -h {sh} -f {remote_path}"], timeout=8.0)
            if rc != 0:
                self.invalidate_target_cache()
                return None, err or out or "截屏失败"

            m = re.search(r"width:\s*(\d+),\s*height:\s*(\d+)", out)
            if m:
                self.screen_width = int(m.group(1))
                self.screen_height = int(m.group(2))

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

    def touch_click(self, x: int, y: int) -> Dict[str, Any]:
        target = self.active_target()
        if not target:
            return {"ok": False, "error": "未连接 HDC 设备"}
        cx = max(0, min(4096, int(x)))
        cy = max(0, min(4096, int(y)))
        rc, out, err = self._run(["-t", target, "shell", f"uinput -T -c {cx} {cy}"], timeout=4.0)
        if rc != 0:
            self.invalidate_target_cache()
        return {"ok": rc == 0, "output": out or err}

    def touch_swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 240) -> Dict[str, Any]:
        target = self.active_target()
        if not target:
            return {"ok": False, "error": "未连接 HDC 设备"}
        cx1 = max(0, min(4096, int(x1)))
        cy1 = max(0, min(4096, int(y1)))
        cx2 = max(0, min(4096, int(x2)))
        cy2 = max(0, min(4096, int(y2)))
        dur = max(80, min(2000, int(duration_ms)))
        rc, out, err = self._run(
            ["-t", target, "shell", f"uinput -T -m {cx1} {cy1} {cx2} {cy2} {dur}"],
            timeout=5.0,
        )
        if rc != 0:
            self.invalidate_target_cache()
        return {"ok": rc == 0, "output": out or err}

    def send_key(self, keycode: int) -> Dict[str, Any]:
        target = self.active_target()
        if not target:
            return {"ok": False, "error": "未连接 HDC 设备"}
        k = max(0, min(65535, int(keycode)))
        rc, out, err = self._run(["-t", target, "shell", f"uinput -K -d {k} -u {k}"], timeout=4.0)
        if rc != 0:
            self.invalidate_target_cache()
        return {"ok": rc == 0, "output": out or err}

    def input_text(self, text: str) -> Dict[str, Any]:
        target = self.active_target()
        if not target:
            return {"ok": False, "error": "未连接 HDC 设备"}
        clean = str(text or "").replace("\x00", "").replace("\r", " ").replace("\n", " ")[:512]
        if not clean:
            return {"ok": False, "error": "文本为空"}
        rc, out, err = self._run(["-t", target, "shell", f"uinput -K -t {_shq(clean)}"], timeout=5.0)
        if rc != 0:
            self.invalidate_target_cache()
        return {"ok": rc == 0, "output": out or err}

    # --- Incremental Photo Sync via mediatool ---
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

    def sync_recent_photos(self, limit: int = 12) -> Dict[str, Any]:
        target = self.active_target()
        if not target:
            return {"ok": False, "error": "未检测到 HDC 设备（请先连接 USB 或无线调试）"}

        remote_photos = self._list_remote_photos(target)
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
            dest = os.path.join(self.synced_photos_dir, fname)
            if os.path.islink(dest):
                errors.append(f"{fname}: 拒绝符号链接目标")
                continue
            if os.path.exists(dest) and os.path.getsize(dest) == item["size"]:
                skipped += 1
                continue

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

            part_dest = f"{dest}.{int(time.time() * 1000)}.part"
            rc_p, out_p, err_p = self._run(
                ["-t", target, "file", "recv", tmp_remote, part_dest],
                timeout=30.0,
            )
            self._run(["-t", target, "shell", f"rm -f {_shq(tmp_remote)}"], timeout=5.0)
            if rc_p == 0 and os.path.exists(part_dest):
                os.replace(part_dest, dest)
                synced.append(fname)
                self._ensure_thumbnail(dest)
            else:
                try:
                    if os.path.exists(part_dest):
                        os.unlink(part_dest)
                except OSError:
                    pass
                errors.append(f"{fname}: {err_p or out_p}")

        return {
            "ok": True,
            "remoteTotal": len(remote_photos),
            "syncedCount": len(synced),
            "skippedCount": skipped,
            "synced": synced,
            "errors": errors[:5],
            "localPhotos": self.list_local_photos(),
        }

    def _ensure_thumbnail(self, img_path: str) -> Optional[str]:
        if Image is None:
            return None
        name = os.path.basename(img_path)
        thumb_path = os.path.join(self.thumb_dir, name + ".jpg")
        if os.path.exists(thumb_path):
            return thumb_path
        try:
            with Image.open(img_path) as img:
                img.thumbnail((360, 360))
                img.convert("RGB").save(thumb_path, format="JPEG", quality=78)
            return thumb_path
        except Exception:
            return None

    def list_local_photos(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        if not os.path.isdir(self.synced_photos_dir):
            return out
        for name in os.listdir(self.synced_photos_dir):
            p = os.path.join(self.synced_photos_dir, name)
            if not os.path.isfile(p):
                continue
            if os.path.splitext(name)[1].lower() not in IMAGE_EXTS:
                continue
            st = os.stat(p)
            out.append({
                "name": name,
                "size": st.st_size,
                "mtime": int(st.st_mtime),
                "time": time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime)),
            })
        out.sort(key=lambda x: x["mtime"], reverse=True)
        return out

    def get_photo_bytes(self, name: str, thumb: bool = False) -> Tuple[Optional[bytes], str]:
        safe = os.path.basename(name)
        full = os.path.join(self.synced_photos_dir, safe)
        base_real = os.path.realpath(self.synced_photos_dir)
        full_real = os.path.realpath(full)
        if not safe or os.path.islink(full) or not full_real.startswith(base_real + os.sep) or not os.path.isfile(full):
            return None, "application/octet-stream"
        ext = os.path.splitext(safe)[1].lower()
        if ext not in IMAGE_EXTS:
            return None, "application/octet-stream"
        if thumb:
            tp = self._ensure_thumbnail(full)
            if tp and os.path.isfile(tp):
                with open(tp, "rb") as f:
                    return f.read(), "image/jpeg"
        mime = "image/png" if ext == ".png" else ("image/webp" if ext == ".webp" else "image/jpeg")
        with open(full, "rb") as f:
            return f.read(), mime
