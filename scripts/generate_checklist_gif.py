#!/usr/bin/env python3
"""Generate an animated checklist GIF in the salon-booking style."""

from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

WIDTH, HEIGHT = 720, 720
OUTPUT = Path(__file__).resolve().parents[1] / "assets" / "checklist.gif"

ITEMS = [
    "Выбрать услугу",
    "Выбрать дату",
    "Выбрать время",
    "Указать контакты",
    "Подтвердить запись",
]

BG_TOP = (255, 214, 196)
BG_BOTTOM = (255, 176, 160)
CARD = (255, 252, 250)
INK = (36, 32, 46)
MUTED = (118, 110, 122)
LINE = (236, 226, 228)
CORAL = (232, 92, 92)
CORAL_DARK = (214, 72, 78)
EMPTY = (232, 214, 214)
WHITE = (255, 255, 255)
GOLD = (242, 196, 110)


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def ease_out_back(t: float) -> float:
    t = max(0.0, min(1.0, t))
    c1 = 1.70158
    c3 = c1 + 1
    return 1 + c3 * (t - 1) ** 3 + c1 * (t - 1) ** 2


def ease_out_cubic(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1 - (1 - t) ** 3


def mix(c1, c2, t: float):
    return tuple(int(lerp(a, b, t)) for a, b in zip(c1, c2))


def load_fonts():
    title = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf", 54)
    item = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 30)
    return title, item


def gradient_background() -> Image.Image:
    img = Image.new("RGB", (WIDTH, HEIGHT), BG_BOTTOM)
    px = img.load()
    for y in range(HEIGHT):
        t = y / (HEIGHT - 1)
        color = mix(BG_TOP, BG_BOTTOM, t)
        for x in range(WIDTH):
            px[x, y] = color

    overlay = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    draw.ellipse((420, -80, 860, 280), fill=(255, 236, 214, 90))
    draw.ellipse((-120, 480, 260, 860), fill=(255, 154, 148, 70))
    return Image.alpha_composite(img.convert("RGBA"), overlay)


def rounded_rect(draw: ImageDraw.ImageDraw, box, radius: int, fill):
    draw.rounded_rectangle(box, radius=radius, fill=fill)


def draw_check(draw: ImageDraw.ImageDraw, cx: int, cy: int, r: float, progress: float, glow: float):
    if glow > 0:
        glow_r = r + 18 * glow
        glow_color = (*CORAL, int(70 * glow))
        draw.ellipse((cx - glow_r, cy - glow_r, cx + glow_r, cy + glow_r), fill=glow_color)

    if progress <= 0:
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), outline=EMPTY, width=4)
        return

    scale = ease_out_back(min(1.0, progress / 0.45)) if progress < 0.45 else 1.0
    cr = r * (0.72 + 0.28 * scale)
    draw.ellipse((cx - cr, cy - cr, cx + cr, cy + cr), fill=mix(CORAL, CORAL_DARK, 0.15))

    tick = max(0.0, (progress - 0.35) / 0.65)
    if tick <= 0:
        return

    p1 = (cx - cr * 0.42, cy + cr * 0.02)
    p2 = (cx - cr * 0.08, cy + cr * 0.36)
    p3 = (cx + cr * 0.44, cy - cr * 0.32)
    if tick < 0.45:
        t = tick / 0.45
        end = (lerp(p1[0], p2[0], t), lerp(p1[1], p2[1], t))
        draw.line([p1, end], fill=WHITE, width=6)
    else:
        t = (tick - 0.45) / 0.55
        end = (lerp(p2[0], p3[0], t), lerp(p2[1], p3[1], t))
        draw.line([p1, p2, end], fill=WHITE, width=6)


def draw_sparkles(draw: ImageDraw.ImageDraw, cx: int, cy: int, amount: float, phase: float):
    if amount <= 0:
        return
    for i, (dx, dy, size) in enumerate(((-38, -28, 7), (40, -18, 5), (28, 32, 4), (-30, 26, 5))):
        twinkle = 0.55 + 0.45 * math.sin(phase * 6 + i * 1.3)
        s = size * amount * twinkle
        x, y = cx + dx, cy + dy
        color = (*GOLD, int(220 * amount * twinkle))
        draw.line((x - s, y, x + s, y), fill=color, width=2)
        draw.line((x, y - s, x, y + s), fill=color, width=2)


def render_frame(checked_progress: list[float], glow: list[float], phase: float, fonts) -> Image.Image:
    title_font, item_font = fonts
    base = gradient_background()
    layer = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)

    card = (86, 78, 634, 642)
    shadow = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(shadow)
    rounded_rect(sdraw, (96, 96, 644, 662), 42, (120, 70, 70, 55))
    shadow = shadow.filter(ImageFilter.GaussianBlur(16))
    layer = Image.alpha_composite(layer, shadow)
    draw = ImageDraw.Draw(layer)
    rounded_rect(draw, card, 40, CARD)

    title = "Чек-лист"
    tb = draw.textbbox((0, 0), title, font=title_font)
    draw.text(((WIDTH - (tb[2] - tb[0])) / 2, 118), title, font=title_font, fill=INK)

    start_y = 214
    row_h = 78
    for i, label in enumerate(ITEMS):
        y = start_y + i * row_h
        if i < len(ITEMS) - 1:
            draw.line((150, y + 46, 570, y + 46), fill=LINE, width=2)
        cx, cy = 168, y + 8
        progress = checked_progress[i]
        draw_check(draw, cx, cy, 20, progress, glow[i])
        draw_sparkles(draw, cx, cy, glow[i], phase + i)
        color = mix(MUTED, INK, ease_out_cubic(progress))
        draw.text((214, y - 8), label, font=item_font, fill=color)

    composed = Image.alpha_composite(base, layer)
    return composed.convert("P", palette=Image.Palette.ADAPTIVE, colors=128)


def build_timeline() -> list[tuple[list[float], list[float], float, int]]:
    frames: list[tuple[list[float], list[float], float, int]] = []
    progress = [0.0] * len(ITEMS)
    glow = [0.0] * len(ITEMS)

    for i in range(8):
        frames.append((progress[:], glow[:], i / 8, 70))

    for idx in range(len(ITEMS)):
        steps = 10
        for step in range(steps):
            t = (step + 1) / steps
            progress[idx] = t
            glow[idx] = math.sin(t * math.pi)
            frames.append((progress[:], glow[:], t + idx, 55))
        glow[idx] = 0.18
        for hold in range(4):
            frames.append((progress[:], glow[:], 1 + idx + hold / 4, 80))

    for i in range(12):
        pulse = 0.18 + 0.22 * (0.5 + 0.5 * math.sin(i / 12 * math.pi * 2))
        frames.append((progress[:], [pulse] * len(ITEMS), i / 4, 90))

    return frames


def main() -> None:
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    fonts = load_fonts()
    timeline = build_timeline()
    images = []
    durations = []
    for progress, glow, phase, duration in timeline:
        images.append(render_frame(progress, glow, phase, fonts))
        durations.append(duration)

    images[0].save(
        OUTPUT,
        save_all=True,
        append_images=images[1:],
        duration=durations,
        loop=0,
        optimize=True,
        disposal=2,
    )
    print(f"Wrote {OUTPUT} ({OUTPUT.stat().st_size} bytes, {len(images)} frames)")


if __name__ == "__main__":
    main()
