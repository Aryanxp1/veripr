from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path

OUT_DIR = Path(__file__).resolve().parent.parent / "desktop" / "src-tauri" / "icons"


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)


def _render_icon_rgba(size: int) -> bytes:
    buf = bytearray(size * size * 4)
    cx = size / 2.0
    cy = size / 2.0
    pad = size * 0.06
    rad = size * 0.22
    for y in range(size):
        for x in range(size):
            px = x + 0.5
            py = y + 0.5
            # Rounded dark square background
            dx = max(abs(px - cx) - (size / 2.0 - pad - rad), 0.0)
            dy = max(abs(py - cy) - (size / 2.0 - pad - rad), 0.0)
            in_bg = (dx * dx + dy * dy) <= (rad * rad)
            if not in_bg:
                continue
            r, g, b, a = 10, 18, 14, 255
            # Subtle emerald border
            if (dx * dx + dy * dy) >= ((rad - size * 0.04) ** 2) and (dx > 0 or dy > 0):
                r, g, b = 43, 222, 94
            elif abs(px - cx) > (size / 2.0 - pad - size * 0.04) or abs(py - cy) > (size / 2.0 - pad - size * 0.04):
                r, g, b = 43, 222, 94

            # Normalized coordinates for shield + checkmark
            nx = (px - cx) / (size * 0.34)
            ny = (py - cy) / (size * 0.36)
            shield_width = 0.88 if ny < 0.0 else max(0.0, 0.88 * (1.0 - (ny * 0.92) ** 1.4))
            in_shield = -0.88 <= ny <= 0.96 and abs(nx) <= shield_width
            if in_shield:
                r, g, b = 22, 163, 74
                # Outer bright rim
                if abs(nx) > shield_width - 0.14 or ny < -0.74:
                    r, g, b = 43, 222, 94

            # Crisp white checkmark inside shield
            d1 = abs((ny - 0.16) - (nx + 0.10) * 1.0) / math.sqrt(2.0)
            on_s1 = -0.44 <= nx <= -0.05 and d1 < 0.11
            d2 = abs((ny - 0.22) + (nx + 0.02) * 1.05) / math.sqrt(1.0 + 1.05 * 1.05)
            on_s2 = -0.08 <= nx <= 0.44 and d2 < 0.11
            if on_s1 or on_s2:
                r, g, b = 255, 255, 255

            idx = (y * size + x) * 4
            buf[idx] = r
            buf[idx + 1] = g
            buf[idx + 2] = b
            buf[idx + 3] = a
    return bytes(buf)


def _encode_png(size: int, rgba: bytes) -> bytes:
    raw = bytearray()
    stride = size * 4
    for y in range(size):
        raw.append(0)
        raw.extend(rgba[y * stride : (y + 1) * stride])
    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(raw), level=9)
    return b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", ihdr) + _png_chunk(b"IDAT", idat) + _png_chunk(b"IEND", b"")


def _encode_ico(png_entries: list[tuple[int, bytes]]) -> bytes:
    header = struct.pack("<HHH", 0, 1, len(png_entries))
    offset = 6 + 16 * len(png_entries)
    dir_entries = bytearray()
    payload = bytearray()
    for sz, png in png_entries:
        dim = 0 if sz >= 256 else sz
        dir_entries.extend(struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(png), offset))
        payload.extend(png)
        offset += len(png)
    return header + bytes(dir_entries) + bytes(payload)


def _encode_icns(png256: bytes, png512: bytes) -> bytes:
    """Build a minimal macOS .icns container embedding 256x256 (ic08) and 512x512 (ic09) PNG chunks."""
    c256 = b"ic08" + struct.pack(">I", 8 + len(png256)) + png256
    c512 = b"ic09" + struct.pack(">I", 8 + len(png512)) + png512
    body = c256 + c512
    return b"icns" + struct.pack(">I", 8 + len(body)) + body


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    png32 = _encode_png(32, _render_icon_rgba(32))
    png128 = _encode_png(128, _render_icon_rgba(128))
    png256 = _encode_png(256, _render_icon_rgba(256))
    png512 = _encode_png(512, _render_icon_rgba(512))
    (OUT_DIR / "32x32.png").write_bytes(png32)
    (OUT_DIR / "128x128.png").write_bytes(png128)
    (OUT_DIR / "128x128@2x.png").write_bytes(png256)
    (OUT_DIR / "icon.png").write_bytes(png512)
    (OUT_DIR / "icon.ico").write_bytes(_encode_ico([(32, png32), (128, png128), (256, png256)]))
    (OUT_DIR / "icon.icns").write_bytes(_encode_icns(png256, png512))
    print(f"Generated Tauri icons in {OUT_DIR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
