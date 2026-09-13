"""生成 PWA 图标：橙→玫红渐变背景 + 白色闪电（纯标准库，无第三方依赖）"""
import os
import struct
import zlib


def _chunk(tag: bytes, data: bytes) -> bytes:
    c = tag + data
    return struct.pack(">I", len(data)) + c + struct.pack(">I", zlib.crc32(c))


def make_png(size: int) -> bytes:
    # 白色闪电多边形顶点（归一化坐标）
    bolt = [
        (0.58, 0.08), (0.26, 0.52), (0.46, 0.52), (0.40, 0.92),
        (0.74, 0.44), (0.53, 0.44),
    ]

    def in_poly(x: float, y: float) -> bool:
        inside = False
        n = len(bolt)
        j = n - 1
        for i in range(n):
            xi, yi = bolt[i]
            xj, yj = bolt[j]
            if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
                inside = not inside
            j = i
        return inside

    # 顶部橙 #f97316 -> 底部玫红 #f43f5e
    c1 = (0xF9, 0x73, 0x16)
    c2 = (0xF4, 0x3F, 0x5E)
    rows = bytearray()
    for y in range(size):
        rows.append(0)  # filter: None
        t = y / (size - 1)
        base = tuple(round(c1[i] + (c2[i] - c1[i]) * t) for i in range(3))
        for x in range(size):
            nx, ny = x / size, y / size
            if in_poly(nx, ny):
                rows += b"\xff\xff\xff\xff"  # 白色闪电
            else:
                rows += bytes((base[0], base[1], base[2], 0xFF))
    raw = bytes(rows)

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    idat = zlib.compress(raw, 9)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", idat)
        + _chunk(b"IEND", b"")
    )


def main():
    out_dir = os.path.join("public", "icons")
    os.makedirs(out_dir, exist_ok=True)
    for size in (192, 512):
        path = os.path.join(out_dir, f"icon-{size}x{size}.png")
        with open(path, "wb") as f:
            f.write(make_png(size))
        print("generated", path, os.path.getsize(path), "bytes")


if __name__ == "__main__":
    main()
