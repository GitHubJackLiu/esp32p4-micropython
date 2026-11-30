#!/usr/bin/env python3
"""Generate 72px RGB565 glyph tiles for the text boot splash.

Output: src/glyphs/text72.bin
Layout: 4 tiles of 72x80 pixels, little-endian RGB565, row-major.
Colors: blue -> green, one per character in 子量科技.

No logo image is used. The device player is src/boot_splash.py.
"""

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "src" / "glyphs" / "text72.bin"
FONT_PATH = Path("C:/Windows/Fonts/SourceHanSansCN-Regular.otf")

TEXT = "子量科技"
COLORS = (
    (36, 132, 255),
    (49, 155, 210),
    (63, 177, 165),
    (76, 200, 120),
)
TILE_W, TILE_H = 72, 80
SIZE = 72
BG = (0, 0, 0)


def rgb565(r, g, b):
    return ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)


def main():
    font = ImageFont.truetype(str(FONT_PATH), SIZE)
    out = bytearray()

    for ch, color in zip(TEXT, COLORS):
        im = Image.new("RGB", (TILE_W, TILE_H), BG)
        d = ImageDraw.Draw(im)
        d.text((0, 0), ch, font=font, fill=color)

        px = im.load()
        for y in range(TILE_H):
            for x in range(TILE_W):
                v = rgb565(*px[x, y])
                out.append(v & 0xFF)
                out.append(v >> 8)

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_bytes(out)
    print(f"[ok] {OUT}  {len(out)} bytes")


if __name__ == "__main__":
    main()
