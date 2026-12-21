"""Offline 2D asset generator: PBR materials, decals and effect cards.

These entries are *not* 3D meshes. Running them through image-to-3D would be
both slower and worse than drawing them: a stain, a lane marking or a smoke
puff has no meaningful geometry. Everything here is produced with Pillow in a
fraction of a second, needs no GPU, and is safe to regenerate on every idle run.

Outputs per entry (written into a temp dir, then published by
``asset_catalog.store``)::

    material  albedo.png (RGB) + roughness.png (L) + normal.png (RGB) + preview.jpg
    decal     albedo.png (RGBA) + mask.png (L) + preview.jpg
    effect    albedo.png (RGBA, emissive) + mask.png (L) + preview.jpg
"""
from __future__ import annotations

import math
import random
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter

from . import asset_catalog as catalog

SIZE = 512


# --------------------------------------------------------------------- helpers
def _noise(w: int, h: int, sigma: float, rng: random.Random) -> Image.Image:
    n = Image.effect_noise((w, h), sigma)
    return n.convert("L")


def _grain(im: Image.Image, rng: random.Random, amount: float = 0.12,
           sigma: float = 20.0) -> Image.Image:
    n = _noise(im.width, im.height, sigma, rng)
    grey = Image.merge("RGB", (n, n, n)) if im.mode == "RGB" else None
    if grey is None:
        # keep alpha intact for RGBA cards
        r, g, b, a = im.split()
        base = Image.merge("RGB", (r, g, b))
        base = Image.blend(base, Image.merge("RGB", (n, n, n)), amount)
        return Image.merge("RGBA", (*base.split(), a))
    return Image.blend(im, grey, amount)


def _soft_blob(size: int, rng: random.Random, count: int,
               colour: tuple, blur: float = 22.0, alpha: int = 90) -> Image.Image:
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    for _ in range(count):
        cx, cy = rng.randint(0, size), rng.randint(0, size)
        r = rng.randint(int(size * 0.06), int(size * 0.24))
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(*colour, alpha))
    return im.filter(ImageFilter.GaussianBlur(blur))


def _radial(size: int, inner: tuple, outer: tuple = (0, 0, 0),
            power: float = 1.0) -> Image.Image:
    """Cheap radial gradient without per-pixel Python loops."""
    im = Image.new("RGB", (size, size))
    px = im.load()
    c = size / 2.0
    for y in range(size):
        dy = (y - c) / c
        for x in range(size):
            dx = (x - c) / c
            t = min(1.0, (dx * dx + dy * dy) ** 0.5) ** power
            px[x, y] = tuple(int(inner[i] * (1 - t) + outer[i] * t) for i in range(3))
    return im


# -------------------------------------------------------------------- materials
def _brick(w: int, h: int, rng: random.Random) -> Image.Image:
    im = Image.new("RGB", (w, h), (104, 100, 96))
    d = ImageDraw.Draw(im)
    bh, bw, gap = h // 8, w // 4, 4
    for row in range(9):
        y0 = row * bh
        off = bw // 2 if row % 2 else 0
        for col in range(-1, 6):
            x0 = col * bw + off
            j = rng.uniform(-16, 16)
            c = (int(146 + j), int(78 + j * 0.5), int(60 + j * 0.4))
            d.rectangle([x0 + gap, y0 + gap, x0 + bw - gap, y0 + bh - gap], fill=c)
            d.line([(x0 + gap, y0 + bh - gap), (x0 + bw - gap, y0 + bh - gap)],
                   fill=(110, 58, 46), width=2)
    return _grain(im.filter(ImageFilter.GaussianBlur(0.6)), rng, 0.10)


def _wood(w: int, h: int, rng: random.Random) -> Image.Image:
    im = Image.new("RGB", (w, h), (156, 108, 66))
    d = ImageDraw.Draw(im)
    for x in range(0, w, 2):
        j = rng.uniform(-18, 18)
        d.line([(x, 0), (x, h)], fill=(int(156 + j), int(108 + j), int(66 + j * 0.7)), width=1)
    for _ in range(4):
        cx, cy = rng.randint(0, w), rng.randint(0, h)
        for r in range(5, 30, 5):
            d.ellipse([cx - r, cy - r // 2, cx + r, cy + r // 2], outline=(108, 72, 42), width=2)
    for y in range(0, h, h // 4):
        d.line([(0, y), (w, y)], fill=(94, 62, 36), width=3)
    return im.filter(ImageFilter.GaussianBlur(0.35))


def _metal(w: int, h: int, rng: random.Random) -> Image.Image:
    im = Image.new("RGB", (w, h), (140, 146, 152))
    d = ImageDraw.Draw(im)
    for y in range(0, h, 2):
        j = rng.uniform(-10, 10)
        d.line([(0, y), (w, y)], fill=(int(140 + j), int(146 + j), int(152 + j)), width=1)
    for _ in range(45):
        x1, y1 = rng.randint(0, w), rng.randint(0, h)
        d.line([(x1, y1), (x1 + rng.randint(20, 160), y1 + rng.randint(-2, 2))],
               fill=(178, 184, 190), width=1)
    return _grain(im, rng, 0.07, 12)


def _concrete(w: int, h: int, rng: random.Random) -> Image.Image:
    im = _grain(Image.new("RGB", (w, h), (150, 150, 148)), rng, 0.22, 34)
    d = ImageDraw.Draw(im)
    for _ in range(700):
        x, y = rng.randint(0, w), rng.randint(0, h)
        r = rng.randint(1, 4)
        v = rng.randint(105, 190)
        d.ellipse([x - r, y - r, x + r, y + r], fill=(v, v, v - 2))
    return im.filter(ImageFilter.GaussianBlur(0.4))


def _dirt(w: int, h: int, rng: random.Random) -> Image.Image:
    im = _grain(Image.new("RGB", (w, h), (86, 66, 46)), rng, 0.30, 40)
    d = ImageDraw.Draw(im)
    for _ in range(500):
        x, y = rng.randint(0, w), rng.randint(0, h)
        r = rng.randint(1, 6)
        v = rng.randint(-22, 22)
        d.ellipse([x - r, y - r, x + r, y + r],
                  fill=(max(0, 86 + v), max(0, 66 + v), max(0, 46 + v)))
    return im.filter(ImageFilter.GaussianBlur(0.5))


def _leaf_litter(w: int, h: int, rng: random.Random) -> Image.Image:
    im = _dirt(w, h, rng)
    d = ImageDraw.Draw(im)
    for _ in range(160):
        x, y = rng.randint(0, w), rng.randint(0, h)
        rw, rh = rng.randint(5, 16), rng.randint(3, 8)
        g = rng.randint(70, 135)
        d.ellipse([x - rw, y - rh, x + rw, y + rh], fill=(g // 2, g, g // 3))
        d.line([(x - rw, y), (x + rw, y)], fill=(50, 70, 30), width=1)
    return im


_MATERIALS = {
    "brick_wall_mat": _brick,
    "wood_grain_mat": _wood,
    "metal_mat": _metal,
    "concrete_mat": _concrete,
    "dirt_mat": _dirt,
    "leaf_texture": _leaf_litter,
}


# --------------------------------------------------------------- generic cards
def _blobs(size: int, rng: random.Random, colour: tuple, count: int,
           blur: float, alpha: int) -> Image.Image:
    return _soft_blob(size, rng, count, colour, blur, alpha)


def _streaks(size: int, rng: random.Random, colour: tuple, count: int,
             vertical: bool = False, width: int = 2) -> Image.Image:
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    for _ in range(count):
        x1, y1 = rng.randint(0, size), rng.randint(0, size)
        if vertical:
            x2, y2 = x1 + rng.randint(-8, 8), y1 + rng.randint(20, 150)
        else:
            x2, y2 = x1 + rng.randint(30, 200), y1 + rng.randint(-12, 12)
        d.line([(x1, y1), (x2, y2)], fill=(*colour, rng.randint(90, 210)), width=width)
    return im.filter(ImageFilter.GaussianBlur(0.7))


def _dots(size: int, rng: random.Random, colour: tuple, count: int,
          glow: bool = False) -> Image.Image:
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    for _ in range(count):
        x, y = rng.randint(0, size), rng.randint(0, size)
        r = rng.randint(2, 7) if not glow else rng.randint(3, 9)
        d.ellipse([x - r, y - r, x + r, y + r], fill=(*colour, rng.randint(140, 255)))
    if glow:
        layer = im.filter(ImageFilter.GaussianBlur(10))
        im = Image.alpha_composite(layer, im)
    return im


def _crack(size: int, rng: random.Random) -> Image.Image:
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)

    def branch(x, y, angle, length, depth):
        if depth <= 0 or length < 6:
            return
        x2 = x + math.cos(angle) * length
        y2 = y + math.sin(angle) * length
        d.line([(x, y), (x2, y2)], fill=(28, 24, 22, 220), width=max(1, depth))
        branch(x2, y2, angle + rng.uniform(-0.6, 0.6), length * 0.7, depth - 1)
        if rng.random() < 0.55:
            branch(x2, y2, angle + rng.uniform(-1.2, 1.2), length * 0.5, depth - 1)

    for _ in range(3):
        branch(rng.randint(60, size - 60), rng.randint(60, size - 60),
               rng.uniform(0, math.tau), rng.randint(60, 110), 4)
    return im.filter(ImageFilter.GaussianBlur(0.5))


def _arrow(size: int, rng: random.Random) -> Image.Image:
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    w = size
    d.polygon([(w * 0.15, w * 0.42), (w * 0.58, w * 0.42), (w * 0.58, w * 0.28),
               (w * 0.86, w * 0.5), (w * 0.58, w * 0.72), (w * 0.58, w * 0.58),
               (w * 0.15, w * 0.58)], fill=(245, 245, 240, 235))
    return im


def _hazard(size: int, rng: random.Random) -> Image.Image:
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rectangle([0, size * 0.3, size, size * 0.7], fill=(238, 196, 42, 230))
    step = size // 8
    for i in range(-2, 12):
        x = i * step
        d.polygon([(x, size * 0.3), (x + step * 0.5, size * 0.3),
                   (x - step * 0.2, size * 0.7), (x - step * 0.7, size * 0.7)],
                  fill=(26, 26, 26, 230))
    return im


def _lane(size: int, rng: random.Random) -> Image.Image:
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    for i in range(3):
        y = size * (0.18 + i * 0.32)
        d.rectangle([size * 0.1, y, size * 0.9, y + size * 0.09], fill=(244, 244, 238, 225))
    return im


def _foliage(size: int, rng: random.Random) -> Image.Image:
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.line([(size * 0.5, size), (size * 0.5, size * 0.3)], fill=(86, 62, 38, 230), width=7)
    for _ in range(48):
        x, y = rng.randint(int(size * 0.1), int(size * 0.9)), rng.randint(int(size * 0.1), int(size * 0.85))
        rw, rh = rng.randint(10, 28), rng.randint(6, 15)
        g = rng.randint(60, 140)
        d.ellipse([x - rw, y - rh, x + rw, y + rh], fill=(g // 3, g, g // 4, rng.randint(180, 255)))
    return im.filter(ImageFilter.GaussianBlur(0.4))


def _grass_card(size: int, rng: random.Random) -> Image.Image:
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    for _ in range(90):
        x = rng.randint(0, size)
        y0 = size
        y1 = rng.randint(int(size * 0.25), int(size * 0.85))
        x1 = x + rng.randint(-30, 30)
        g = rng.randint(70, 150)
        d.line([(x, y0), (x1, y1)], fill=(g // 3, g, g // 4, rng.randint(170, 255)),
               width=rng.randint(2, 4))
    return im


def _footprints(size: int, rng: random.Random) -> Image.Image:
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    for i, (x, y) in enumerate([(size * 0.35, size * 0.36), (size * 0.6, size * 0.66)]):
        d.ellipse([x - 22, y - 38, x + 22, y + 34], fill=(42, 36, 30, 150))
        d.ellipse([x - 17, y - 48, x + 17, y - 16], fill=(42, 36, 30, 130))
    return im.filter(ImageFilter.GaussianBlur(2))


def _tire_track(size: int, rng: random.Random) -> Image.Image:
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    for off in (size * 0.3, size * 0.66):
        for y in range(0, size, 8):
            x = off + int(30 * math.sin(y / 60.0))
            d.line([(x - 26, y), (x + 26, y)], fill=(30, 28, 26, 110), width=6)
    return im.filter(ImageFilter.GaussianBlur(1.4))


def _bullet_hole(size: int, rng: random.Random) -> Image.Image:
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    cx = cy = size // 2
    for _ in range(12):
        a = rng.uniform(0, math.tau)
        r = rng.randint(20, 70)
        d.line([(cx, cy), (cx + math.cos(a) * r, cy + math.sin(a) * r)],
               fill=(40, 38, 36, 150), width=rng.randint(1, 3))
    d.ellipse([cx - 26, cy - 26, cx + 26, cy + 26], fill=(210, 205, 198, 120))
    d.ellipse([cx - 13, cy - 13, cx + 13, cy + 13], fill=(16, 15, 14, 245))
    return im.filter(ImageFilter.GaussianBlur(1.0))


def _damage(size: int, rng: random.Random) -> Image.Image:
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    cx, cy = size // 2, size // 2
    pts = []
    for i in range(18):
        a = math.tau * i / 18
        r = rng.randint(int(size * 0.16), int(size * 0.34))
        pts.append((cx + math.cos(a) * r, cy + math.sin(a) * r))
    d.polygon(pts, fill=(96, 88, 78, 210))
    d.polygon(pts, outline=(214, 208, 198, 200), width=3)
    for _ in range(24):
        x, y = rng.randint(cx - 90, cx + 90), rng.randint(cy - 90, cy + 90)
        d.ellipse([x - 4, y - 4, x + 4, y + 4], fill=(150, 142, 130, 160))
    return im.filter(ImageFilter.GaussianBlur(0.8))


def _water_stain(size: int, rng: random.Random) -> Image.Image:
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    for _ in range(6):
        cx, cy = rng.randint(80, size - 80), rng.randint(80, size - 80)
        r = rng.randint(35, 100)
        d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(92, 78, 60, 150), width=rng.randint(4, 10))
        d.ellipse([cx - r + 8, cy - r + 8, cx + r - 8, cy + r - 8], fill=(120, 104, 82, 45))
    return im.filter(ImageFilter.GaussianBlur(3))


def _rust(size: int, rng: random.Random) -> Image.Image:
    im = _soft_blob(size, rng, 14, (150, 78, 32), 12, 150)
    d = ImageDraw.Draw(im)
    for _ in range(40):
        x, y = rng.randint(0, size), rng.randint(0, size)
        d.line([(x, y), (x + rng.randint(-5, 5), y + rng.randint(10, 70))],
               fill=(122, 58, 24, rng.randint(80, 180)), width=rng.randint(1, 3))
    return im


def _foam(size: int, rng: random.Random) -> Image.Image:
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    for _ in range(70):
        x, y = rng.randint(0, size), rng.randint(0, size)
        r = rng.randint(4, 20)
        d.ellipse([x - r, y - r, x + r, y + r], outline=(240, 248, 250, rng.randint(120, 220)), width=2)
    return im.filter(ImageFilter.GaussianBlur(1.2))


def _flame(size: int, rng: random.Random) -> Image.Image:
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    cx = size // 2
    for i in range(9):
        w = size * (0.14 - i * 0.012)
        h = size * (0.55 - i * 0.045)
        x = cx + rng.uniform(-16, 16)
        y = size * 0.9 - h
        c = (255, int(120 + i * 14), int(20 + i * 8))
        d.polygon([(x - w, size * 0.9), (x, y), (x + w, size * 0.9)], fill=(*c, 220))
    im = im.filter(ImageFilter.GaussianBlur(6))
    glow = Image.alpha_composite(im.filter(ImageFilter.GaussianBlur(20)), im)
    return glow


def _rain(size: int, rng: random.Random) -> Image.Image:
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    for _ in range(160):
        x, y = rng.randint(0, size), rng.randint(0, size)
        d.line([(x, y), (x - 8, y + rng.randint(18, 50))],
               fill=(200, 220, 240, rng.randint(70, 170)), width=1)
    return im


def _leaves(size: int, rng: random.Random) -> Image.Image:
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    for _ in range(26):
        x, y = rng.randint(0, size), rng.randint(0, size)
        rw, rh = rng.randint(7, 18), rng.randint(4, 9)
        c = rng.choice([(168, 92, 38), (196, 132, 46), (128, 74, 34)])
        d.ellipse([x - rw, y - rh, x + rw, y + rh], fill=(*c, rng.randint(170, 240)))
    return im


def _glow(size: int, rng: random.Random, colour: tuple) -> Image.Image:
    base = _radial(size, colour, (0, 0, 0), 1.6)
    r, g, b = base.split()
    a = base.convert("L").point(lambda v: min(255, int(v * 1.35)))
    return Image.merge("RGBA", (r, g, b, a))


def _neon_card(size: int, rng: random.Random, arrow: bool = False) -> Image.Image:
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    col = (90, 240, 255, 255)
    if arrow:
        d.line([(size * 0.16, size * 0.5), (size * 0.72, size * 0.5)], fill=col, width=12)
        d.polygon([(size * 0.66, size * 0.34), (size * 0.88, size * 0.5),
                   (size * 0.66, size * 0.66)], fill=col)
    else:
        d.rectangle([size * 0.12, size * 0.38, size * 0.88, size * 0.62], outline=col, width=10)
        d.line([(size * 0.3, size * 0.5), (size * 0.7, size * 0.5)], fill=col, width=8)
    blur = im.filter(ImageFilter.GaussianBlur(18))
    blur2 = im.filter(ImageFilter.GaussianBlur(6))
    return Image.alpha_composite(Image.alpha_composite(blur, blur2), im)


def _lamp_cone(size: int, rng: random.Random) -> Image.Image:
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.polygon([(size * 0.44, 0), (size * 0.56, 0), (size * 0.92, size), (size * 0.08, size)],
              fill=(255, 214, 150, 90))
    return im.filter(ImageFilter.GaussianBlur(24))


# ------------------------------------------------------------------- dispatch
_CARDS: dict[str, callable] = {
    # decals
    "stain": lambda s, r: _blobs(s, r, (52, 42, 32), 12, 18, 155),
    "scratch": lambda s, r: _streaks(s, r, (228, 224, 216), 34, False, 2),
    "crack": _crack,
    "water_stain": _water_stain,
    "rust": _rust,
    "road_marking": _lane,
    "arrow_mark": _arrow,
    "warning_mark": _hazard,
    "foliage_card": _foliage,
    "grass_card": _grass_card,
    "footprint": _footprints,
    "tire_track": _tire_track,
    "bullet_hole": _bullet_hole,
    "damage_decal": _damage,
    "water_foam": _foam,
    # effects
    "smoke": lambda s, r: _blobs(s, r, (138, 140, 146), 12, 24, 125),
    "flame": _flame,
    "spark": lambda s, r: _dots(s, r, (255, 176, 48), 60, glow=True),
    "steam": lambda s, r: _blobs(s, r, (198, 210, 220), 10, 26, 100),
    "dust": lambda s, r: _blobs(s, r, (150, 136, 114), 14, 28, 105),
    "rain_drop": _rain,
    "falling_leaf": _leaves,
    "insect_swarm": lambda s, r: _dots(s, r, (28, 26, 24), 70, glow=False),
    "firefly": lambda s, r: _dots(s, r, (255, 226, 120), 34, glow=True),
    "glow_halo": lambda s, r: _glow(s, r, (255, 244, 210)),
    "neon_glow": lambda s, r: _neon_card(s, r, False),
    "neon_sign": lambda s, r: _neon_card(s, r, True),
    "lamp_glow": _lamp_cone,
}


# --------------------------------------------------------------------- outputs
def _normal_from_height(height: Image.Image) -> Image.Image:
    """Sobel-based tangent-space normal approximation (no numpy needed)."""
    kx = ImageFilter.Kernel((3, 3), [-1, 0, 1, -2, 0, 2, -1, 0, 1], scale=1, offset=128)
    ky = ImageFilter.Kernel((3, 3), [-1, -2, -1, 0, 0, 0, 1, 2, 1], scale=1, offset=128)
    gx = height.filter(kx)
    gy = height.filter(ky)
    return Image.merge("RGB", (gx, gy, Image.new("L", height.size, 255)))


def _preview(albedo: Image.Image, dark: bool = False) -> Image.Image:
    bg = Image.new("RGB", albedo.size, (28, 30, 34) if dark else (238, 236, 232))
    if albedo.mode == "RGBA":
        bg.paste(albedo, mask=albedo.split()[3])
        return bg
    return albedo.convert("RGB")


def render(asset_id: str, out_dir: Path, seed: int | None = None) -> dict:
    """Render one 2D entry. Returns the ``files`` dict for catalog.store()."""
    e = catalog.CATALOG.get(asset_id)
    if not e:
        raise KeyError(asset_id)
    if e["strategy"] not in catalog.IMAGE_STRATEGIES:
        raise ValueError("%s is not a 2D asset (%s)" % (asset_id, e["strategy"]))
    rng = random.Random(seed if seed is not None else sum(ord(c) for c in asset_id))
    out_dir.mkdir(parents=True, exist_ok=True)
    files: dict[str, str] = {}

    if e["strategy"] == "material":
        painter = _MATERIALS.get(asset_id)
        if painter is None:
            raise ValueError("no material painter for " + asset_id)
        albedo = painter(SIZE, SIZE, rng)
        albedo_path = out_dir / "albedo.png"
        albedo.save(albedo_path)
        files["albedo"] = str(albedo_path)
        height = albedo.convert("L")
        rough = height.point(lambda v: int(150 + (255 - v) * 0.35))
        rough = _grain(Image.merge("RGB", (rough, rough, rough)), rng, 0.06, 10).convert("L")
        rp = out_dir / "roughness.png"
        rough.save(rp)
        files["roughness"] = str(rp)
        np = out_dir / "normal.png"
        _normal_from_height(height).save(np)
        files["normal"] = str(np)
        pv = out_dir / "preview.jpg"
        _preview(albedo).save(pv, quality=88)
        files["preview"] = str(pv)
        return files

    painter = _CARDS.get(asset_id)
    if painter is None:
        raise ValueError("no card painter for " + asset_id)
    card = painter(SIZE, rng).convert("RGBA")
    albedo_path = out_dir / "albedo.png"
    card.save(albedo_path)
    files["albedo"] = str(albedo_path)
    mask = card.split()[3]
    mp = out_dir / "mask.png"
    mask.save(mp)
    files["mask"] = str(mp)
    pv = out_dir / "preview.jpg"
    _preview(card, dark=True).save(pv, quality=88)
    files["preview"] = str(pv)
    return files


def render_batch(asset_ids: list[str] | None = None, log=lambda m: None,
                 force: bool = False) -> dict:
    """Generate every (missing) 2D entry. Returns {built, cached, failed}."""
    targets = [e["id"] for e in catalog.entries(strategy=None)
               if e["strategy"] in catalog.IMAGE_STRATEGIES
               and (asset_ids is None or e["id"] in asset_ids)]
    built, cached, failed = [], [], []
    for i, aid in enumerate(targets):
        if not force and catalog.lookup(aid):
            cached.append(aid)
            continue
        try:
            tmp = catalog.folder(aid) / "build"
            tmp.mkdir(parents=True, exist_ok=True)
            files = render(aid, tmp, seed=i * 7919 + 13)
            saved = catalog.store(aid, files, generator="pillow")
            if not saved:
                raise RuntimeError("store returned None")
            built.append(aid)
        except Exception as exc:  # noqa: BLE001
            failed.append({"id": aid, "error": str(exc)[:180]})
            log("%s 失败：%s" % (aid, str(exc)[:160]))
    log("2D 资产：新增 %d · 已有 %d · 失败 %d" % (len(built), len(cached), len(failed)))
    return {"built": built, "cached": cached, "failed": failed}
