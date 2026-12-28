"""纯 stdlib 图片头解析：不依赖 Pillow，给生图回执提供真实尺寸/可用性判断。

支持 PNG / JPEG / WebP / GIF。解析失败返回 (0, 0, "")。
只读取文件前 2MB，避免大图整读。
"""
from __future__ import annotations

import struct
from pathlib import Path

_READ_LIMIT = 2 * 1024 * 1024


def probe_image(path: str | Path) -> tuple[int, int, str]:
    """返回 (width, height, format)；无法识别时 (0, 0, "")。"""
    p = Path(path)
    try:
        size = p.stat().st_size
        if size <= 0:
            return 0, 0, ""
        data = p.read_bytes()[:_READ_LIMIT]
    except OSError:
        return 0, 0, ""
    if len(data) < 12:
        return 0, 0, ""
    # PNG: 89 50 4E 47 0D 0A 1A 0A + IHDR
    if data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        w, h = struct.unpack(">II", data[16:24])
        return int(w), int(h), "png"
    # GIF: GIF87a / GIF89a
    if data[:6] in (b"GIF87a", b"GIF89a"):
        w, h = struct.unpack("<HH", data[6:10])
        return int(w), int(h), "gif"
    # WEBP: RIFF....WEBP
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        chunk = data[12:16]
        if chunk == b"VP8X" and len(data) >= 30:
            w = 1 + int.from_bytes(data[24:27], "little")
            h = 1 + int.from_bytes(data[27:30], "little")
            return w, h, "webp"
        if chunk == b"VP8 " and len(data) >= 30:
            # VP8 关键帧：起始码 9d 01 2a 后 14bit 宽高
            i = data.find(b"\x9d\x01\x2a", 20)
            if i > 0 and len(data) >= i + 7:
                w = struct.unpack("<H", data[i + 3:i + 5])[0] & 0x3FFF
                h = struct.unpack("<H", data[i + 5:i + 7])[0] & 0x3FFF
                return int(w), int(h), "webp"
        if chunk == b"VP8L" and len(data) >= 25:
            b = data[21:25]
            bits = int.from_bytes(b, "little")
            w = (bits & 0x3FFF) + 1
            h = ((bits >> 14) & 0x3FFF) + 1
            return int(w), int(h), "webp"
        return 0, 0, "webp"
    # JPEG: FFD8 ... SOFn
    if data[:2] == b"\xff\xd8":
        i = 2
        n = len(data)
        while i + 9 < n:
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                i += 2
                continue
            seg_len = struct.unpack(">H", data[i + 2:i + 4])[0]
            if seg_len < 2:
                break
            # SOF0..SOF3, SOF5..SOF7, SOF9..SOF11, SOF13..SOF15
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                          0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                h, w = struct.unpack(">HH", data[i + 5:i + 9])
                return int(w), int(h), "jpeg"
            i += 2 + seg_len
        return 0, 0, "jpeg"
    return 0, 0, ""
