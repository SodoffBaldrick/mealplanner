"""Generate the app icons (no browser, no dependencies).

    python scripts/make_icons.py

The geometry mirrors app/static/favicon.svg — a bowl, its rim and foot on the
app's green. If you change one, change the other. The SVG is what modern
browsers use; these PNGs cover the manifest, the Apple touch icon and
/favicon.ico.
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "app" / "static"

GREEN = (61, 107, 74)
CREAM = (246, 246, 243)
SUPERSAMPLE = 4

# Geometry in a 64 x 64 box, matching favicon.svg.
CORNER = 14.0
BOWL_X, BOWL_Y, BOWL_R = 32.0, 31.0, 22.0
RIM_A = (15.0, 34.5)
RIM_B = (49.0, 34.5)
RIM_R = 1.1
FOOT = (24.0, 52.0, 40.0, 57.0, 2.5)  # x0, y0, x1, y1, radius

TARGETS = {
    16: "favicon-16.png",
    32: "favicon-32.png",
    48: "favicon.png",        # served at /favicon.ico
    180: "apple-touch-icon.png",
    192: "icon-192.png",      # manifest + header mark
    512: "icon-512.png",      # manifest
}


def in_rounded_rect(x, y, x0, y0, x1, y1, radius) -> bool:
    if x < x0 or x > x1 or y < y0 or y > y1:
        return False
    cx = min(max(x, x0 + radius), x1 - radius)
    cy = min(max(y, y0 + radius), y1 - radius)
    return (x - cx) ** 2 + (y - cy) ** 2 <= radius * radius


def in_capsule(x, y, ax, ay, bx, by, radius) -> bool:
    vx, vy = bx - ax, by - ay
    wx, wy = x - ax, y - ay
    length = vx * vx + vy * vy
    t = 0.0 if length == 0 else max(0.0, min(1.0, (wx * vx + wy * vy) / length))
    dx, dy = wx - t * vx, wy - t * vy
    return dx * dx + dy * dy <= radius * radius


def colour_at(x: float, y: float) -> tuple[int, int, int, int]:
    if not in_rounded_rect(x, y, 0.0, 0.0, 64.0, 64.0, CORNER):
        return (0, 0, 0, 0)
    if in_rounded_rect(x, y, *FOOT):
        return (*CREAM, 255)
    if in_capsule(x, y, *RIM_A, *RIM_B, RIM_R):
        return (*GREEN, 255)
    if (x - BOWL_X) ** 2 + (y - BOWL_Y) ** 2 <= BOWL_R ** 2 and y >= BOWL_Y:
        return (*CREAM, 255)
    return (*GREEN, 255)


def render(size: int) -> list[bytearray]:
    n = size * SUPERSAMPLE
    scale = 64.0 / n
    rows: list[bytearray] = []
    for py in range(n):
        row = bytearray()
        for px in range(n):
            red, green, blue, alpha = colour_at((px + 0.5) * scale, (py + 0.5) * scale)
            row += bytes((red, green, blue, alpha))
        rows.append(row)

    # Box filter, premultiplied so edges do not darken.
    out: list[bytearray] = []
    factor = SUPERSAMPLE
    area = factor * factor
    for y in range(size):
        line = bytearray()
        for x in range(size):
            pr = pg = pb = pa = 0
            for dy in range(factor):
                source = rows[y * factor + dy]
                for dx in range(factor):
                    index = (x * factor + dx) * 4
                    a = source[index + 3]
                    pr += source[index] * a
                    pg += source[index + 1] * a
                    pb += source[index + 2] * a
                    pa += a
            if pa == 0:
                line += b"\x00\x00\x00\x00"
            else:
                line += bytes((pr // pa, pg // pa, pb // pa, pa // area))
        out.append(line)
    return out


def png(size: int, rows: list[bytearray]) -> bytes:
    raw = b"".join(b"\x00" + bytes(row) for row in rows)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    for size, name in sorted(TARGETS.items()):
        (OUT / name).write_bytes(png(size, render(size)))
        print(f"wrote {name} ({size}x{size})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
