#!/usr/bin/env python3
"""Draw the extension's icons (extension/icons/16.png ... 128.png) with nothing but the standard library.

A rounded square, a play triangle, and two lines of "text" under it on the larger sizes.
"""
import struct
import sys
import zlib
from pathlib import Path

BACK = (217, 48, 37)
FRONT = (255, 255, 255)
SAMPLES = 4


def inside_round_rect(x, y, x0, y0, x1, y1, r):
    if not (x0 <= x <= x1 and y0 <= y <= y1):
        return False
    cx = min(max(x, x0 + r), x1 - r)
    cy = min(max(y, y0 + r), y1 - r)
    return (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def inside_triangle(x, y, a, b, c):
    def side(p, q):
        return (x - q[0]) * (p[1] - q[1]) - (p[0] - q[0]) * (y - q[1])

    d1, d2, d3 = side(a, b), side(b, c), side(c, a)
    return not ((d1 < 0 or d2 < 0 or d3 < 0) and (d1 > 0 or d2 > 0 or d3 > 0))


def colour_at(x, y, detail):
    """x and y run from 0 to 1. Returns (r, g, b, alpha)."""
    if not inside_round_rect(x, y, 0.04, 0.04, 0.96, 0.96, 0.22):
        return (0, 0, 0, 0)
    if detail:
        if inside_triangle(x, y, (0.38, 0.20), (0.38, 0.56), (0.69, 0.38)):
            return (*FRONT, 255)
        if inside_round_rect(x, y, 0.22, 0.66, 0.78, 0.72, 0.03) or inside_round_rect(x, y, 0.22, 0.78, 0.62, 0.84, 0.03):
            return (*FRONT, 255)
    elif inside_triangle(x, y, (0.34, 0.24), (0.34, 0.76), (0.78, 0.50)):
        return (*FRONT, 255)
    return (*BACK, 255)


def render(size):
    rows = []
    detail = size >= 48
    for py in range(size):
        row = bytearray([0])
        for px in range(size):
            acc = [0, 0, 0, 0]
            for sy in range(SAMPLES):
                for sx in range(SAMPLES):
                    r, g, b, a = colour_at((px + (sx + 0.5) / SAMPLES) / size, (py + (sy + 0.5) / SAMPLES) / size, detail)
                    acc[0] += r * a
                    acc[1] += g * a
                    acc[2] += b * a
                    acc[3] += a
            n = SAMPLES * SAMPLES
            alpha = acc[3] / n
            if acc[3]:
                row += bytes((round(acc[0] / acc[3]), round(acc[1] / acc[3]), round(acc[2] / acc[3]), round(alpha)))
            else:
                row += bytes((0, 0, 0, 0))
        rows.append(bytes(row))
    return b"".join(rows)


def png(size):
    def chunk(kind, data):
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(render(size), 9)) + chunk(b"IEND", b"")


def main():
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / "extension" / "icons"
    out.mkdir(parents=True, exist_ok=True)
    for size in (16, 32, 48, 128):
        (out / f"{size}.png").write_bytes(png(size))
        print(out / f"{size}.png")


if __name__ == "__main__":
    main()
