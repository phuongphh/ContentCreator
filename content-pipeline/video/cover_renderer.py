from __future__ import annotations

"""
Cover renderer — 9:16 JPG cover (1080x1920) for drama Shorts.

Pure Pillow, offline. A background still is cover-cropped to 1080x1920, darkened,
and a bold accented Vietnamese title is drawn inside the central 80% of both axes
(wrapped at word boundaries, shrunk for long titles, max five lines). Multipart
artwork moves the "(Phần i/N)" marker out of the title into a separate
"PHẦN i/N" badge.
"""

import logging
import os
import re

import sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import config

logger = logging.getLogger(__name__)

COVER_W, COVER_H = 1080, 1920
SAFE_RATIO = 0.8
SAFE_RECT = (
    round(COVER_W * (1 - SAFE_RATIO) / 2), round(COVER_H * (1 - SAFE_RATIO) / 2),
    round(COVER_W * (1 + SAFE_RATIO) / 2), round(COVER_H * (1 + SAFE_RATIO) / 2),
)  # (108, 192, 972, 1728)
MAX_LINES = 5
START_FONT = 130
MIN_FONT = 36
DARKEN = 0.55          # 0 = untouched, 1 = black
ACCENT = (255, 210, 31)
TEXT_FILL = (255, 255, 255)
STROKE_FILL = (0, 0, 0)
JPEG_QUALITY = 92

_PART_RE = re.compile(r"\s*\(Phần\s+(\d+)/(\d+)\)\s*$")

_FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
    "/Library/Fonts/Arial Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "C:\\Windows\\Fonts\\arialbd.ttf",
]


def split_part_title(title: str) -> tuple[str, tuple[int, int] | None]:
    """'Chuyện nhà (Phần 1/2)' -> ('Chuyện nhà', (1, 2)); no marker -> (title, None)."""
    title = (title or "").strip()
    m = _PART_RE.search(title)
    if not m:
        return title, None
    return title[:m.start()].strip(), (int(m.group(1)), int(m.group(2)))


def badge_text(part: tuple[int, int]) -> str:
    return f"PHẦN {part[0]}/{part[1]}"


def load_bold_font(size: int):
    """(font, path) — a bold TTF with Vietnamese coverage; path is None for fallback."""
    from PIL import ImageFont
    paths = []
    if config.SUBTITLE_FONT:
        paths.append(config.SUBTITLE_FONT)
    paths.extend(_FONT_CANDIDATES)
    for path in paths:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size), path
            except Exception:  # noqa: BLE001
                continue
    try:
        return ImageFont.load_default(size=size), None
    except TypeError:
        return ImageFont.load_default(), None


def _text_w(draw, text, font, stroke) -> int:
    box = draw.textbbox((0, 0), text, font=font, stroke_width=stroke)
    return box[2] - box[0]


def wrap_words(draw, text, font, max_w, stroke) -> list[str]:
    """Greedy wrap at word boundaries (a single over-wide word keeps its own line)."""
    words = text.split()
    if not words:
        return [""]
    lines, cur = [], words[0]
    for w in words[1:]:
        trial = f"{cur} {w}"
        if _text_w(draw, trial, font, stroke) <= max_w:
            cur = trial
        else:
            lines.append(cur)
            cur = w
    lines.append(cur)
    return lines


def _layout(draw, title, part):
    """Pick the largest font size whose wrapped title + badge fit the safe area."""
    safe_w = SAFE_RECT[2] - SAFE_RECT[0]
    safe_h = SAFE_RECT[3] - SAFE_RECT[1]
    size = START_FONT
    while True:
        font, path = load_bold_font(size)
        stroke = max(2, size // 14)
        lines = wrap_words(draw, title, font, safe_w - 2 * stroke, stroke)
        widest = max(_text_w(draw, ln, font, stroke) for ln in lines)
        line_h = int(size * 1.18)
        title_h = line_h * len(lines)
        badge_h = 0
        bfont = None
        if part:
            bsize = max(30, int(size * 0.62))
            bfont, _ = load_bold_font(bsize)
            badge_h = int(bsize * 1.9) + 36
        fits = (len(lines) <= MAX_LINES and widest <= safe_w and
                title_h + badge_h <= safe_h)
        if fits or size <= MIN_FONT:
            return dict(font=font, font_path=path, stroke=stroke, lines=lines,
                        line_h=line_h, size=size, badge_font=bfont,
                        badge_h=badge_h, title_h=title_h)
        size -= 4


def render_cover(background_path: str, title: str, out_path: str,
                 part: tuple[int, int] | None = None) -> dict:
    """Render the cover to *out_path* (JPG). Returns measurements for verification.

    *title* may still carry "(Phần i/N)"; it is stripped from the artwork and shown
    as a badge. An explicit *part* overrides the marker found in the title.
    """
    from PIL import Image, ImageDraw

    base_title, marker = split_part_title(title)
    part = part or marker

    bg = Image.open(background_path).convert("RGB")
    scale = max(COVER_W / bg.width, COVER_H / bg.height)
    nw, nh = max(COVER_W, round(bg.width * scale)), max(COVER_H, round(bg.height * scale))
    bg = bg.resize((nw, nh), Image.LANCZOS)
    left, top = (nw - COVER_W) // 2, (nh - COVER_H) // 2
    bg = bg.crop((left, top, left + COVER_W, top + COVER_H))
    bg = Image.blend(bg, Image.new("RGB", bg.size, (0, 0, 0)), DARKEN)

    draw = ImageDraw.Draw(bg)
    lay = _layout(draw, base_title, part)
    block_h = lay["title_h"] + lay["badge_h"]
    y = (SAFE_RECT[1] + SAFE_RECT[3] - block_h) // 2
    xs0, ys0, xs1, ys1 = [], [], [], []
    boxes: list[tuple[int, int, int, int]] = []

    if part:
        label = badge_text(part)
        bf = lay["badge_font"]
        tb = draw.textbbox((0, 0), label, font=bf)
        tw, th = tb[2] - tb[0], tb[3] - tb[1]
        pad_x, pad_y = 32, 18
        bx0 = (COVER_W - tw) // 2 - pad_x
        by0 = y
        rect = (bx0, by0, bx0 + tw + 2 * pad_x, by0 + th + 2 * pad_y)
        draw.rounded_rectangle(rect, radius=18, fill=ACCENT)
        draw.text((rect[0] + pad_x - tb[0], rect[1] + pad_y - tb[1]), label,
                  font=bf, fill=(20, 20, 20))
        boxes.append(rect)
        y += lay["badge_h"]

    # accent bar above the title
    for line in lay["lines"]:
        tb = draw.textbbox((0, 0), line, font=lay["font"], stroke_width=lay["stroke"])
        tw = tb[2] - tb[0]
        x = (COVER_W - tw) // 2 - tb[0]
        draw.text((x, y - tb[1] + (lay["line_h"] - (tb[3] - tb[1])) // 2), line,
                  font=lay["font"], fill=TEXT_FILL, stroke_width=lay["stroke"],
                  stroke_fill=STROKE_FILL)
        boxes.append((x + tb[0], y + (lay["line_h"] - (tb[3] - tb[1])) // 2,
                      x + tb[0] + tw,
                      y + (lay["line_h"] - (tb[3] - tb[1])) // 2 + (tb[3] - tb[1])))
        y += lay["line_h"]

    # accent underline beneath the title block
    bar_y = y + 14
    bar_w = 220
    bar = ((COVER_W - bar_w) // 2, bar_y, (COVER_W + bar_w) // 2, bar_y + 12)
    if bar[3] <= SAFE_RECT[3]:
        draw.rectangle(bar, fill=ACCENT)
        boxes.append(bar)

    for b in boxes:
        xs0.append(b[0]); ys0.append(b[1]); xs1.append(b[2]); ys1.append(b[3])
    bounds = (min(xs0), min(ys0), max(xs1), max(ys1))

    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    bg.save(out_path, "JPEG", quality=JPEG_QUALITY)
    return {
        "path": out_path, "size": (COVER_W, COVER_H), "lines": lay["lines"],
        "line_count": len(lay["lines"]), "font_size": lay["size"],
        "font_path": lay["font_path"], "bounds": bounds, "safe_rect": SAFE_RECT,
        "badge": badge_text(part) if part else None, "title": base_title,
    }
