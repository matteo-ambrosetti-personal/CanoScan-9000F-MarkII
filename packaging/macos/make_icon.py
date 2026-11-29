"""Draw the NegaScan app icon (a strip of film negatives) and write an .icns.

Usage: python make_icon.py OUTPUT.icns   (needs Pillow; iconutil on macOS)
       python make_icon.py OUTPUT.png    (just the 1024 px PNG, any OS)
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

S = 1024


def draw() -> Image.Image:
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    # macOS icon grid: 824 px rounded square centred on 1024.
    m = 100
    d.rounded_rectangle([m, m, S - m, S - m], radius=185, fill=(28, 30, 34, 255))
    # Film strip, slightly tilted feel by offset frames.
    x0, x1 = 300, 724
    d.rounded_rectangle([x0, 150, x1, 874], radius=28, fill=(200, 116, 47, 255))
    for y in range(176, 860, 46):
        d.rounded_rectangle([x0 + 22, y, x0 + 52, y + 26], radius=6, fill=(28, 30, 34, 255))
        d.rounded_rectangle([x1 - 52, y, x1 - 22, y + 26], radius=6, fill=(28, 30, 34, 255))
    frames = [(200, 400), (424, 624), (648, 848)]
    for i, (a, b) in enumerate(frames):
        d.rectangle([x0 + 76, a, x1 - 76, b], fill=(52, 30, 14, 255))
        # Inverted scene hint: the middle frame shows the positive.
        if i == 1:
            d.rectangle([x0 + 76, a, x1 - 76, b], fill=(120, 170, 235, 255))
            d.ellipse([x1 - 170, a + 30, x1 - 110, a + 90], fill=(255, 244, 214, 255))
            d.polygon([(x0 + 76, b), (x0 + 76, a + 130), (x0 + 170, a + 95), (x0 + 270, a + 140),
                       (x1 - 76, a + 110), (x1 - 76, b)], fill=(72, 128, 64, 255))
        else:
            d.ellipse([x0 + 110, a + 30, x0 + 170, a + 90], fill=(20, 12, 6, 255))
    return img


def main(out: str) -> None:
    img = draw()
    path = Path(out)
    if path.suffix == ".png":
        img.save(path)
        return
    with tempfile.TemporaryDirectory() as tmp:
        iconset = Path(tmp) / "NegaScan.iconset"
        iconset.mkdir()
        for size in (16, 32, 128, 256, 512):
            img.resize((size, size), Image.LANCZOS).save(iconset / f"icon_{size}x{size}.png")
            img.resize((size * 2, size * 2), Image.LANCZOS).save(iconset / f"icon_{size}x{size}@2x.png")
        if not shutil.which("iconutil"):
            sys.exit("iconutil not found (it ships with macOS)")
        subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(path)], check=True)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "NegaScan.icns")
