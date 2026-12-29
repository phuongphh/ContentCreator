from __future__ import annotations

"""
Offline sample generator for the drama cover renderer (PR exhibits).

    cd content-pipeline
    python -m video.cover_samples --out /tmp/cover_samples

Uses the REAL renderer (video.cover_renderer.render_cover) with deterministic,
synthetic fixture backgrounds — no network, AI, Pexels or YouTube. Output names:

    cover_short.jpg                 exhibit 1: short title
    cover_long.jpg                  exhibit 2: 100-character accent-heavy title
    cover_part_1.jpg                9:16 JPG, "PHẦN 1/2" (constituent of exhibit 3)
    cover_part_2.jpg                9:16 JPG, "PHẦN 2/2" (constituent of exhibit 3)
    cover_two_part_side_by_side.jpg exhibit 3: both parts side by side, same background
"""

import argparse
import os
import random

import sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from video.cover_renderer import render_cover

SHORT_TITLE = "Mẹ chồng giấu tôi"
LONG_TITLE = ("Cô dâu bị đuổi khỏi nhà chồng đúng đêm giao thừa vì một lá thư "
              "được giấu suốt hai mươi năm trời")
PART_TITLE = "Bí mật trong căn nhà cũ của bà ngoại"

OUTPUT_NAMES = ("cover_short.jpg", "cover_long.jpg", "cover_part_1.jpg",
                "cover_part_2.jpg", "cover_two_part_side_by_side.jpg")


def make_fixture_background(path: str, seed: int, size=(1200, 2000)) -> str:
    """Deterministic synthetic 'photo': vertical gradient plus seeded soft blobs."""
    from PIL import Image, ImageDraw, ImageFilter
    rnd = random.Random(seed)
    w, h = size
    top = tuple(rnd.randint(40, 200) for _ in range(3))
    bottom = tuple(rnd.randint(40, 200) for _ in range(3))
    img = Image.new("RGB", size)
    d = ImageDraw.Draw(img)
    for y in range(h):
        t = y / (h - 1)
        d.line([(0, y), (w, y)], fill=tuple(round(a + (b - a) * t) for a, b in zip(top, bottom)))
    for _ in range(14):
        x, y, r = rnd.randint(0, w), rnd.randint(0, h), rnd.randint(80, 320)
        col = tuple(rnd.randint(60, 255) for _ in range(3))
        d.ellipse((x - r, y - r, x + r, y + r), fill=col)
    img = img.filter(ImageFilter.GaussianBlur(40))
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    img.save(path, "JPEG", quality=90)
    return path


def generate(out_dir: str) -> dict[str, str]:
    """Write every sample into *out_dir*; returns {name: path}."""
    from PIL import Image
    os.makedirs(out_dir, exist_ok=True)
    bg_a = make_fixture_background(os.path.join(out_dir, "fixture_bg_a.jpg"), seed=11)
    bg_b = make_fixture_background(os.path.join(out_dir, "fixture_bg_b.jpg"), seed=23)
    paths = {
        "cover_short.jpg": render_cover(bg_a, SHORT_TITLE, os.path.join(out_dir, "cover_short.jpg"))["path"],
        "cover_long.jpg": render_cover(bg_b, LONG_TITLE, os.path.join(out_dir, "cover_long.jpg"))["path"],
        "cover_part_1.jpg": render_cover(
            bg_a, f"{PART_TITLE} (Phần 1/2)", os.path.join(out_dir, "cover_part_1.jpg"))["path"],
        "cover_part_2.jpg": render_cover(
            bg_a, f"{PART_TITLE} (Phần 2/2)", os.path.join(out_dir, "cover_part_2.jpg"))["path"],
    }
    p1, p2 = Image.open(paths["cover_part_1.jpg"]), Image.open(paths["cover_part_2.jpg"])
    gap = 40
    sheet = Image.new("RGB", (p1.width + p2.width + gap, p1.height), (255, 255, 255))
    sheet.paste(p1, (0, 0))
    sheet.paste(p2, (p1.width + gap, 0))
    side = os.path.join(out_dir, "cover_two_part_side_by_side.jpg")
    sheet.save(side, "JPEG", quality=92)
    paths["cover_two_part_side_by_side.jpg"] = side
    return paths


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Generate offline cover samples.")
    parser.add_argument("--out", default="cover_samples", help="output directory")
    args = parser.parse_args(argv)
    for name, path in generate(args.out).items():
        print(f"{name}: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
