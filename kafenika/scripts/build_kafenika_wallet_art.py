#!/usr/bin/env python3
"""Build the Kafenika wallet artwork from the supplied brand artwork.

This file intentionally uses crops from ``marca/marcacompleta.jpeg`` and
``marca/logotiporojo.jpeg`` only.  The JPEGs have a black presentation
background, so ``cutout`` removes only black pixels connected to the crop's
edge; black ink inside a mask remains part of the official mark.
"""

from __future__ import annotations

from collections import deque
from pathlib import Path
from typing import Iterable

from PIL import Image, ImageChops, ImageDraw, ImageFont


ROOT = Path(__file__).resolve().parents[1]
MARK = ROOT / "marca" / "marcacompleta.jpeg"
RED_MARK = ROOT / "marca" / "logotiporojo.jpeg"
OUT = ROOT / "app" / "assets" / "kafenika" / "wallet-production" / "stamps-v2"
WEB = ROOT / "app" / "assets" / "kafenika"
SCREENSHOT = ROOT / "docs" / "screenshots" / "kafenika-wallet-art-v2.png"

NIGHT = (5, 19, 57)
COBALT = (22, 70, 202)
RED = (241, 19, 35)
YELLOW = (255, 211, 42)


def cutout(source: Image.Image, threshold: int = 48) -> Image.Image:
    """Return RGBA art with the connected black presentation background gone."""
    rgb = source.convert("RGB")
    w, h = rgb.size
    px = rgb.load()
    transparent: set[tuple[int, int]] = set()
    queue: deque[tuple[int, int]] = deque()

    def is_background(x: int, y: int) -> bool:
        r, g, b = px[x, y]
        return max(r, g, b) <= threshold

    for x in range(w):
        if is_background(x, 0): queue.append((x, 0))
        if is_background(x, h - 1): queue.append((x, h - 1))
    for y in range(h):
        if is_background(0, y): queue.append((0, y))
        if is_background(w - 1, y): queue.append((w - 1, y))

    while queue:
        x, y = queue.popleft()
        if (x, y) in transparent or not is_background(x, y):
            continue
        transparent.add((x, y))
        for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
            if 0 <= nx < w and 0 <= ny < h and (nx, ny) not in transparent:
                queue.append((nx, ny))

    out = rgb.convert("RGBA")
    alpha = Image.new("L", (w, h), 255)
    ap = alpha.load()
    for x, y in transparent:
        ap[x, y] = 0
    out.putalpha(alpha)
    bbox = alpha.getbbox()
    return out.crop(bbox) if bbox else out


def crop(box: tuple[int, int, int, int]) -> Image.Image:
    return cutout(Image.open(MARK).crop(box))


def crop_from(path: Path, box: tuple[int, int, int, int]) -> Image.Image:
    return cutout(Image.open(path).crop(box))


def fit(image: Image.Image, box: tuple[int, int], padding: int = 0) -> Image.Image:
    """Scale an RGBA mark to fit inside a pixel box, preserving its ratio."""
    w, h = box
    scale = min((w - 2 * padding) / image.width, (h - 2 * padding) / image.height)
    return image.resize((max(1, round(image.width * scale)), max(1, round(image.height * scale))), Image.Resampling.LANCZOS)


def paste_center(canvas: Image.Image, image: Image.Image, center: tuple[int, int]) -> None:
    x = round(center[0] - image.width / 2)
    y = round(center[1] - image.height / 2)
    canvas.alpha_composite(image, (x, y))


def muted(image: Image.Image, opacity: float = 0.22) -> Image.Image:
    """Keep the real mark, but make an unmistakably empty-state rendering."""
    out = image.copy()
    alpha = out.getchannel("A").point(lambda value: round(value * opacity))
    out.putalpha(alpha)
    return out


def white_wordmark(image: Image.Image) -> Image.Image:
    """Use the official wordmark geometry in white for navy-card contrast."""
    out = image.copy()
    pixels = out.load()
    for y in range(out.height):
        for x in range(out.width):
            r, g, b, a = pixels[x, y]
            if a and b > 95 and b > r * 1.25 and b > g * 1.08:
                pixels[x, y] = (247, 248, 255, a)
    return out


def pattern_tile() -> Image.Image:
    # The original blue pattern is a real element in marcacompleta.jpeg.
    return crop((790, 660, 1008, 1010))


def background(size: tuple[int, int]) -> Image.Image:
    out = Image.new("RGBA", size, NIGHT + (255,))
    pat = pattern_tile()
    # A single, very subdued right-weighted treatment avoids repeated-tile
    # seams in the Wallet hero while retaining the original pattern.
    panel_w = max(1, round(size[0] * 0.58))
    panel = pat.resize((panel_w, size[1]), Image.Resampling.LANCZOS)
    alpha = Image.new("L", panel.size)
    ap = alpha.load()
    for x in range(panel.width):
        value = round(255 * 0.12 * max(0.0, min(1.0, (x / panel.width - 0.12) / 0.55)))
        for y in range(panel.height):
            ap[x, y] = value
    panel.putalpha(alpha)
    out.alpha_composite(panel, (size[0] - panel.width, 0))
    return out


def token(canvas: Image.Image, center: tuple[int, int], diameter: int,
          art: Image.Image, active: bool, reward: bool = False) -> None:
    draw = ImageDraw.Draw(canvas)
    x, y = center
    r = diameter // 2
    if reward:
        fill, outline = (110, 32, 43, 255), YELLOW + (255,)
    elif active:
        fill, outline = (15, 51, 131, 255), (177, 198, 255, 255)
    else:
        fill, outline = (8, 35, 81, 255), (48, 76, 126, 255)
    draw.ellipse((x - r, y - r, x + r, y + r), fill=fill, outline=outline, width=max(2, diameter // 20))
    # Keep a little breathing room around the official marks.
    rendered = fit(art if active or reward else muted(art), (diameter - 9, diameter - 9))
    paste_center(canvas, rendered, center)


def render_strip(count: int, scale: int = 1) -> Image.Image:
    base_w, base_h = 375, 144
    canvas = background((base_w * scale, base_h * scale))
    # Render all geometry in logical Apple-Pass coordinates, then scale it.
    masks = MASKS
    xs = [39, 113, 187, 261, 335]
    ys = [37, 107]
    for i in range(10):
        active = i < count
        cx, cy = xs[i % 5] * scale, ys[i // 5] * scale
        if i == 9:
            token(canvas, (cx, cy), 51 * scale, DOG, active, reward=active)
        else:
            token(canvas, (cx, cy), 51 * scale, masks[i % len(masks)], active)
    return canvas


def render_google(count: int) -> Image.Image:
    width, height = 1032, 812
    canvas = background((width, height))
    # Google Wallet's native hero is 5:4.  Nine masks form a calm 3x3 grid;
    # the tenth slot sits apart on the right as the red-dog reward.
    xs = [184, 370, 556, 742]
    ys = [214, 406, 598]
    diameter = 132
    for i in range(10):
        active = i < count
        if i < 9:
            token(canvas, (xs[i % 3], ys[i // 3]), diameter, MASKS[i % len(MASKS)], active)
        else:
            token(canvas, (xs[3], ys[1]), diameter + 12, DOG, active, reward=active)
    return canvas


def save_icon_assets() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    # App icon: official mascot on the cobalto field.
    for scale, name in ((1, "icon.png"), (2, "icon@2x.png"), (3, "icon@3x.png")):
        size = 29 * scale
        canvas = Image.new("RGBA", (size, size), COBALT + (255,))
        art = fit(DOG, (round(size * 0.84), round(size * 0.84)))
        paste_center(canvas, art, (size // 2, size // 2 + round(size * 0.03)))
        canvas.save(OUT / name, optimize=True)

    # Official horizontal Kafenika wordmark and its red descriptor from the
    # supplied complete mark.  They are composited separately so the mascot
    # immediately below the descriptor is never accidentally included.
    source = Image.open(MARK)
    blue_wordmark = cutout(source.crop((205, 12, 1025, 194)))
    descriptor = cutout(source.crop((205, 193, 500, 240)))
    wordmark = Image.new("RGBA", (blue_wordmark.width, blue_wordmark.height + descriptor.height), (0, 0, 0, 0))
    wordmark.alpha_composite(blue_wordmark, (0, 0))
    wordmark.alpha_composite(descriptor, (0, blue_wordmark.height - 2))
    wordmark = white_wordmark(wordmark)
    for scale, name in ((1, "logo.png"), (2, "logo@2x.png"), (3, "logo@3x.png")):
        canvas = Image.new("RGBA", (160 * scale, 50 * scale), (0, 0, 0, 0))
        art = fit(wordmark, (150 * scale, 45 * scale))
        paste_center(canvas, art, (80 * scale, 25 * scale))
        canvas.save(OUT / name, optimize=True)

    # Square Google logo: official dog is legible at small sizes and retains
    # the red/blue/yellow brand contrast.
    canvas = Image.new("RGBA", (660, 660), (246, 243, 234, 255))
    art = fit(DOG, (520, 500))
    paste_center(canvas, art, (330, 330))
    canvas.save(OUT / "google-wallet-logo.png", optimize=True)


def save_web_icons() -> None:
    for name, art in (("mask-earned.png", MASKS[3]), ("mask-empty.png", muted(MASKS[3], 0.20)),
                      ("dog-earned.png", DOG), ("dog-empty.png", muted(DOG, 0.20))):
        rendered = fit(art, (256, 256))
        canvas = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
        paste_center(canvas, rendered, (128, 128))
        canvas.save(WEB / name, optimize=True)


def save_comparison() -> None:
    SCREENSHOT.parent.mkdir(parents=True, exist_ok=True)
    canvas = Image.new("RGB", (1200, 570), (235, 239, 247))
    draw = ImageDraw.Draw(canvas)
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 22)
    except OSError:
        font = ImageFont.load_default()
    draw.text((42, 28), "KAFENIKA  ·  WALLET ART v2", fill=NIGHT, font=font)
    for x, count in zip((35, 412, 789), (0, 5, 10)):
        draw.text((x, 67), f"saldo {count}/10", fill=(42, 60, 91), font=font)
        with Image.open(OUT / f"strip-{count}.png") as apple:
            canvas.paste(apple.convert("RGB"), (x, 105))
        with Image.open(OUT / f"google-{count}.png") as google:
            canvas.paste(google.resize((375, 295), Image.Resampling.LANCZOS).convert("RGB"), (x, 259))
    canvas.save(SCREENSHOT, optimize=True)


def build() -> None:
    global MASKS, DOG
    # Four official mask marks in the source artwork, rotated as a sequence
    # to make nine slots visibly varied without redrawing the identity.
    MASKS = [
        crop((238, 520, 326, 624)),  # white/black mask
        crop((336, 516, 424, 622)),  # red mask
        crop((795, 520, 884, 624)),  # white/black mask (right lockup)
        crop((893, 516, 982, 622)),  # blue mask
    ]
    # The tenth reward is the official red skeletal dog in logotiporojo.jpeg.
    DOG = crop_from(RED_MARK, (0, 0, 1195, 896))
    save_icon_assets()
    save_web_icons()
    for count in range(11):
        render_strip(count).save(OUT / f"strip-{count}.png", optimize=True)
        render_strip(count, 2).save(OUT / f"strip-{count}@2x.png", optimize=True)
        render_strip(count, 3).save(OUT / f"strip-{count}@3x.png", optimize=True)
        render_google(count).convert("RGB").save(OUT / f"google-{count}.png", optimize=True)
    save_comparison()


if __name__ == "__main__":
    build()
