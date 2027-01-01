"""Verify structural equivalence between McGrab.java and desktop/mc_adb_grab.dex."""

from __future__ import annotations

import hashlib
import pathlib
import struct

ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
DEX = ROOT / "desktop" / "mc_adb_grab.dex"
JAVA = ROOT / "tools" / "mc_adb_grab" / "McGrab.java"
PINNED_SHA256 = "18E735D026F4E92B8B4EAAABCAF0B40E7E84C60F5EE983F2673698BAADFE777E"


def _uleb128(data: bytes, pos: int) -> tuple[int, int]:
    val, shift = 0, 0
    while True:
        b = data[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if (b & 0x80) == 0:
            break
        shift += 7
    return val, pos


def extract_dex_strings(data: bytes) -> set[str]:
    str_sz, str_off = struct.unpack_from("<II", data, 56)
    out: set[str] = set()
    for i in range(str_sz):
        off = struct.unpack_from("<I", data, str_off + 4 * i)[0]
        _, pos = _uleb128(data, off)
        end = data.index(b"\x00", pos)
        out.add(data[pos:end].decode("utf-8", errors="replace"))
    return out


def main() -> None:
    dex_bytes = DEX.read_bytes()
    actual_sha = hashlib.sha256(dex_bytes).hexdigest().upper()
    assert actual_sha == PINNED_SHA256, f"DEX SHA256 drift: {actual_sha}"
    dex_strs = extract_dex_strings(dex_bytes)
    java_src = JAVA.read_text(encoding="utf-8")

    required_tokens = [
        "/system/bin/screencap",
        "ARGB_8888",
        "BIG_ENDIAN",
        "LITTLE_ENDIAN",
        "JPEG",
        "stream",
        "captureOnce",
        "readFully",
        "createBitmap",
        "createScaledBitmap",
        "copyPixelsFromBuffer",
        "compress",
        "recycle",
        "EOF",
    ]
    for tok in required_tokens:
        assert tok in dex_strs, f"Missing from DEX: {tok}"
        assert tok in java_src, f"Missing from McGrab.java: {tok}"
    print(f"McGrab equivalence OK (SHA256={actual_sha[:16]}..., {len(required_tokens)} tokens matched)")


if __name__ == "__main__":
    main()
