"""Generate the PWA icons (no Pillow needed).

    python scripts/make_icons.py

Writes app/static/icon-192.png, icon-512.png, apple-touch-icon.png and
favicon.png. Simple plate mark: accent square, white ring, white dot.
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

ACCENT = (61, 107, 74)
PLATE = (246, 246, 243)
SUPERSAMPLE = 3

OUT = Path(__file__).resolve().parent.parent / "app" / "static"


def render(size: int) -> list[bytearray]:
    n = size * SUPERSAMPLE
    centre = n / 2
    r_outer = 0.300 * n
    r_inner = 0.235 * n
    r_dot = 0.045 * n

    wide = bytearray()
    small = bytearray()
    rows: list[bytearray] = []

    for y in range(n):
        row = bytearray()
        for x in range(n):
            dx = x + 0.5 - centre
            dy = y + 0.5 - centre
            distance = (dx * dx + dy * dy) ** 0.5
            on_ring = r_inner <= distance <= r_outer
            in_dot = distance <= r_dot
            row += bytes((*PLATE, 255)) if (on_ring or in_dot) else bytes((*ACCENT, 255))
        rows.append(row)

    # Downsample by averaging SUPERSAMPLE x SUPERSAMPLE blocks.
    factor = SUPERSAMPLE
    out: list[bytearray] = []
    for y in range(size):
        line = bytearray()
        for x in range(size):
            red = green = blue = 0
            for dy in range(factor):
                source = rows[y * factor + dy]
                for dx in range(factor):
                    index = (x * factor + dx) * 4
                    red += source[index]
                    green += source[index + 1]
                    blue += source[index + 2]
            count = factor * factor
            line += bytes((red // count, green // count, blue // count, 255))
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


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for size, name in (
        (512, "icon-512.png"),
        (192, "icon-192.png"),
        (180, "apple-touch-icon.png"),
        (64, "favicon.png"),
    ):
        (OUT / name).write_bytes(png(size, render(size)))
        print(f"wrote {name}")


if __name__ == "__main__":
    main()
