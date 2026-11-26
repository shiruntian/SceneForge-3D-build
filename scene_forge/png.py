"""Minimal, dependency-light PNG writing plus procedural art / texture synthesis.

No Pillow: PNG encoding is a few dozen lines with zlib, and every image this
pipeline needs is generated from numpy arrays. Keeping it dependency-free means
the tool runs on a machine that only has FastAPI + numpy.
"""
from __future__ import annotations

import hashlib
import math
import random
import struct
import zlib
from typing import Iterable, Sequence

import numpy as np


# ---------------------------------------------------------------- PNG encoder
def encode_png(arr: np.ndarray) -> bytes:
    """Encode an HxWx3 (RGB) or HxWx4 (RGBA) uint8 array as PNG bytes."""
    arr = np.ascontiguousarray(arr)
    if arr.dtype != np.uint8:
        arr = np.clip(arr, 0, 255).astype(np.uint8)
    if arr.ndim != 3 or arr.shape[2] not in (3, 4):
        raise ValueError("expected HxWx3 or HxWx4 uint8 array")
    h, w, ch = arr.shape
    color_type = 2 if ch == 3 else 6
    raw = b"".join(b"\x00" + arr[y].tobytes() for y in range(h))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", w, h, 8, color_type, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw, 6))
        + chunk(b"IEND", b"")
    )


def write_png(path, arr: np.ndarray) -> str:
    data = encode_png(arr)
    with open(path, "wb") as fh:
        fh.write(data)
    return str(path)


# ------------------------------------------------------------------- helpers
def seed_of(*parts) -> int:
    h = hashlib.blake2b("|".join(str(p) for p in parts).encode("utf-8"), digest_size=8)
    return int.from_bytes(h.digest(), "little")


def _rng(seed: int) -> np.random.Generator:
    return np.random.default_rng(seed & 0xFFFFFFFF)


def value_noise(h: int, w: int, seed: int, cells: int) -> np.ndarray:
    """Bilinear-interpolated value noise in [0,1]."""
    rng = _rng(seed)
    cells = max(2, int(cells))
    grid = rng.random((cells + 2, cells + 2)).astype(np.float32)
    ys = np.linspace(0, cells, h, endpoint=False, dtype=np.float32)
    xs = np.linspace(0, cells, w, endpoint=False, dtype=np.float32)
    y0 = ys.astype(np.int32)
    x0 = xs.astype(np.int32)
    fy = (ys - y0)[:, None]
    fx = (xs - x0)[None, :]
    fy = fy * fy * (3 - 2 * fy)
    fx = fx * fx * (3 - 2 * fx)
    g00 = grid[y0][:, x0]
    g10 = grid[y0][:, x0 + 1]
    g01 = grid[y0 + 1][:, x0]
    g11 = grid[y0 + 1][:, x0 + 1]
    top = g00 + (g10 - g00) * fx
    bot = g01 + (g11 - g01) * fx
    return (top + (bot - top) * fy).astype(np.float32)


def fbm(h: int, w: int, seed: int, octaves: int = 5, cells: int = 4) -> np.ndarray:
    out = np.zeros((h, w), dtype=np.float32)
    amp, total = 1.0, 0.0
    for i in range(octaves):
        out += amp * value_noise(h, w, seed + i * 977, cells * (2 ** i))
        total += amp
        amp *= 0.5
    return out / max(total, 1e-6)


def hex_rgb(value: str) -> tuple[int, int, int]:
    v = value.strip().lstrip("#")
    if len(v) == 3:
        v = "".join(c * 2 for c in v)
    if len(v) != 6:
        raise ValueError("bad hex colour: " + value)
    return tuple(int(v[i : i + 2], 16) for i in (0, 2, 4))


def mix(a: Sequence[float], b: Sequence[float], t: float) -> np.ndarray:
    """Mix two colours (any length 3/4) by t in [0,1]."""
    av = np.array(a, dtype=np.float32)
    bv = np.array(b, dtype=np.float32)
    return av * (1 - t) + bv * t


def smoothstep(edge0: float, edge1: float, x: np.ndarray | float):
    t = np.clip((x - edge0) / max(edge1 - edge0, 1e-6), 0.0, 1.0)
    return t * t * (3 - 2 * t)


# --------------------------------------------------------------- placeholder art
DEFAULT_PALETTES = [
    ["#0d1b1e", "#254441", "#6b8f71", "#c9d6b8", "#e8dcc0"],
    ["#141021", "#33264a", "#7b5aa6", "#d3a7ff", "#ffe9c9"],
    ["#1a1208", "#3d2b1a", "#8a5a2b", "#d9a45b", "#f4e3c1"],
    ["#08131f", "#12324a", "#2f6f8f", "#7fc4d6", "#e6f4f8"],
    ["#1b0d10", "#3f1b22", "#8c3a44", "#d98a7c", "#f6e2d3"],
    ["#0f1210", "#26302a", "#4f6350", "#93a58a", "#dfe6d5"],
]


def palette_from(text: str) -> list[str]:
    """Pick a palette from description keywords, otherwise hash-stable choice."""
    t = (text or "").lower()
    rules = [
        (("雪", "冰", "冬", "snow", "ice", "winter"), 3),
        (("夜", "月", "星", "night", "moon", "星海"), 1),
        (("赛博", "霓虹", "cyber", "neon", "未来"), 1),
        (("沙", "沙邱", "荒漠", "desert", "沙地"), 2),
        (("林", "森", "树", "forest", "jungle", "苔"), 5),
        (("血", "红", "废土", "fire", "火山"), 4),
        (("海", "水", "湖", "海港", "ocean", "river", "harbor"), 3),
    ]
    for keys, idx in rules:
        if any(k in t for k in keys):
            return DEFAULT_PALETTES[idx]
    return DEFAULT_PALETTES[seed_of(text or "scene") % len(DEFAULT_PALETTES)]


def synth_scene_art(
    width: int = 1344,
    height: int = 768,
    palette: Iterable[str] | None = None,
    seed: int = 0,
    style_offset: float = 0.0,
    label: str = "",
) -> np.ndarray:
    """A procedural stand-in for a generated concept frame.

    Only used when no image model is reachable, so the pipeline stays walkable.
    It reads as a scene rather than noise: layered aerial-perspective ridges,
    massing silhouettes, a sun and haze.
    """
    pal = list(palette or DEFAULT_PALETTES[seed % len(DEFAULT_PALETTES)])
    cols = [np.array(hex_rgb(c), dtype=np.float32) for c in pal]
    while len(cols) < 5:
        cols.append(cols[-1] * 1.15)
    rng = _rng(seed)
    horizon = int(height * (0.56 + 0.06 * style_offset))
    yy, xx = np.mgrid[0:height, 0:width].astype(np.float32)
    n = fbm(height, width, seed, 4, 3)

    # sky: cool top, warm horizon
    t = np.clip(yy / max(horizon, 1), 0, 1)[..., None]
    top = mix(cols[0], cols[2], 0.22)
    low = mix(cols[3], cols[4], 0.55)
    img = top * (1 - t) ** 1.4 + low * (1 - (1 - t) ** 1.9)
    img += (n[..., None] - 0.5) * 12

    # sun disc + halo
    sun_x = width * (0.24 + 0.5 * rng.random())
    sun_y = horizon * (0.30 + 0.35 * rng.random())
    dist = np.sqrt((xx - sun_x) ** 2 + (yy - sun_y) ** 2)
    glow = np.clip(1 - dist / (height * 0.75), 0, 1) ** 2.6
    disc = np.clip(1 - dist / (height * 0.045), 0, 1) ** 0.35
    img = img + glow[..., None] * (low - img) * 0.85
    img = img + disc[..., None] * (np.array([255, 248, 232], np.float32) - img) * 0.95

    # distant massing: simple towers / arches, flattened by haze
    rng2 = random.Random(seed * 13 + 7)
    for _ in range(4 + int(4 * abs(style_offset))):
        cx = rng2.uniform(width * 0.04, width * 0.96)
        w = rng2.uniform(width * 0.018, width * 0.075)
        h = rng2.uniform(height * 0.06, height * 0.20)
        base = horizon + rng2.uniform(-6, 10)
        tone = mix(cols[1], cols[2], 0.45 + 0.25 * rng2.random())
        band = (np.abs(xx - cx) < w) & (yy > base - h) & (yy < base + 6)
        img = np.where(band[..., None], img * 0.35 + tone * 0.65, img)
        if rng2.random() < 0.45:
            arc = (np.abs(xx - cx) < w * 0.55) & (yy > base - h) & (yy < base - h * 0.45)
            img = np.where(arc[..., None], img * 0.8 + cols[2] * 0.2, img)

    # ridge layers, far to near
    layers = 3 + (1 if style_offset > 0.2 else 0)
    for i in range(layers):
        ridge = fbm(1, width, seed + i * 131, 5, 5)[0]
        ridge = (ridge - ridge.min()) / max(float(np.ptp(ridge)), 1e-5)
        amp = height * (0.15 - 0.028 * i)
        line = horizon + height * 0.02 * i - ridge * amp
        mask = yy > line[None, :]
        near = i / max(layers - 1, 1)
        tone = mix(cols[2], cols[0], 0.18 + 0.68 * near)
        edge = np.clip((yy - line[None, :]) / 18.0, 0, 1)[..., None]
        img = np.where(mask[..., None], img * (1 - edge) + tone * edge, img)

    # ground plane
    ground_mask = yy > horizon
    ground_t = np.clip((yy - horizon) / max(height - horizon, 1), 0, 1)[..., None]
    ground = mix(cols[2], cols[0], 0.66) * (0.38 + 0.52 * ground_t)
    ground = ground + (fbm(height, width, seed + 501, 4, 9)[..., None] - 0.5) * 14
    img = np.where(ground_mask[..., None], img * (1 - 0.85 * ground_t) + ground * (0.85 * ground_t), img)

    # horizon haze band
    haze = np.exp(-((yy - horizon) ** 2) / (2 * (height * 0.05) ** 2))[..., None]
    img = img * (1 - 0.22 * haze) + low * (0.22 * haze)

    # foreground framing silhouettes (trunks / pillars)
    for _ in range(int(2 + 3 * abs(style_offset))):
        cx = rng2.choice([rng2.uniform(0, width * 0.2), rng2.uniform(width * 0.8, width)])
        w = rng2.uniform(width * 0.012, width * 0.04)
        top = rng2.uniform(horizon * 0.25, horizon * 0.85)
        col = mix(cols[0], cols[2], 0.18)
        band = (np.abs(xx - cx) < w) & (yy > top)
        taper = np.clip(1 - np.abs(xx - cx) / w, 0, 1) ** 0.6
        img = np.where(band[..., None], img * (1 - 0.9 * taper[..., None]) + col * (0.9 * taper[..., None]), img)

    # vignette + grain
    vg = 1 - 0.32 * (
        ((xx - width / 2) / (width / 2)) ** 2 + ((yy - height / 2) / (height / 2)) ** 2
    ).clip(0, 1.4)
    img = img * np.clip(vg, 0.55, 1)[..., None]
    # gentle saturation lift so thumbnails read as art, not fog
    gray = img.mean(axis=2, keepdims=True)
    img = gray + (img - gray) * 1.22
    img += rng.normal(0, 2.0, (height, width, 1)).astype(np.float32)
    return np.clip(img, 0, 255).astype(np.uint8)


TEXTURE_KINDS = ["stone", "moss", "wood", "metal", "plaster", "sand", "foliage", "tile"]


def synth_texture(kind: str = "stone", size: int = 512, seed: int = 0, tint: str | None = None) -> np.ndarray:
    """Tileable-ish procedural base-colour texture (RGB uint8)."""
    h = w = size
    rng = _rng(seed + seed_of(kind))
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    n1 = fbm(h, w, seed + 11, 5, 4)
    n2 = fbm(h, w, seed + 29, 4, 12)
    base = np.array(hex_rgb(tint), np.float32) if tint else None

    def colour(default: tuple[float, float, float]) -> np.ndarray:
        return base if base is not None else np.array(default, np.float32)

    if kind == "stone":
        c0, c1 = colour((126, 124, 118)), np.array((92, 90, 88), np.float32)
        t = (n1 * 0.7 + n2 * 0.3)[..., None]
        img = c1 + (c0 - c1) * t
        cracks = np.abs(fbm(h, w, seed + 77, 4, 6) - 0.5) < 0.012
        img = np.where(cracks[..., None], img * 0.55, img)
    elif kind == "moss":
        c0, c1 = colour((74, 96, 58)), np.array((34, 46, 28), np.float32)
        t = (n1 * 0.6 + n2 * 0.55)[..., None]
        img = c1 + (c0 - c1) * np.clip(t, 0, 1)
        speck = rng.random((h, w)) > 0.986
        img = np.where(speck[..., None], np.clip(img + 22, 0, 255), img)
    elif kind == "wood":
        c0, c1 = colour((122, 82, 48)), np.array((62, 40, 22), np.float32)
        grain = np.sin((xx / w) * math.pi * 2 * 9 + n1 * 6.0)[..., None] * 0.5 + 0.5
        planks = ((np.floor(xx / (w / 6)) % 2) * 0.10)[..., None]
        img = c1 + (c0 - c1) * (grain * 0.55 + n2[..., None] * 0.45) - planks * 18
    elif kind == "metal":
        c0, c1 = colour((140, 146, 152)), np.array((70, 74, 80), np.float32)
        brush = fbm(1, w * 2, seed + 5, 3, 40)
        brush = np.repeat(brush, h, axis=0)[:, :w]
        t = (brush * 0.8 + n1 * 0.2)[..., None]
        img = c1 + (c0 - c1) * t
        img = np.where((n2 > 0.72)[..., None], img * 0.82, img)
    elif kind == "plaster":
        c0, c1 = colour((214, 206, 190)), np.array((168, 158, 145), np.float32)
        t = np.clip(n1 * 0.8 + n2 * 0.3, 0, 1)[..., None]
        img = c1 + (c0 - c1) * t
        pits = rng.random((h, w)) > 0.993
        img = np.where(pits[..., None], img * 0.75, img)
    elif kind == "sand":
        c0, c1 = colour((196, 172, 132)), np.array((148, 124, 92), np.float32)
        t = (n1 * 0.5 + n2 * 0.5)[..., None]
        img = c1 + (c0 - c1) * t
        ripple = (np.sin(yy / 9.0 + n1 * 5) * 6)[..., None]
        img = img + ripple
    elif kind == "foliage":
        c0, c1 = colour((44, 74, 42)), np.array((18, 34, 20), np.float32)
        clump = smoothstep(0.42, 0.72, n1)[..., None]
        img = c1 + (c0 - c1) * clump + (n2[..., None] - 0.5) * 20
    elif kind == "tile":
        th = np.abs(((yy % (h / 8)) / (h / 8)) - 0.5)
        tw = np.abs(((xx % (w / 8)) / (w / 8)) - 0.5)
        grout = ((th > 0.46) | (tw > 0.46))[..., None]
        c0, c1 = colour((150, 148, 142)), np.array((106, 104, 100), np.float32)
        t = (n1 * 0.6 + 0.4)[..., None]
        img = c1 + (c0 - c1) * t
        img = np.where(grout, img * 0.55, img)
    else:
        raise ValueError("unknown texture kind: " + kind)
    return np.clip(img, 0, 255).astype(np.uint8)


def ensure_textures(folder, kinds: Iterable[str] | None = None, size: int = 512) -> dict[str, str]:
    """Generate the standard texture set once, return kind -> absolute path."""
    import os

    os.makedirs(folder, exist_ok=True)
    written: dict[str, str] = {}
    for kind in kinds or TEXTURE_KINDS:
        path = os.path.join(folder, kind + ".png")
        if not os.path.isfile(path):
            write_png(path, synth_texture(kind, size=size, seed=seed_of(kind)))
        written[kind] = path
    return written