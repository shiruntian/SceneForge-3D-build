"""Top-down site map drawn from the layout data.

An image model cannot know where each building sits, so the plan that matters is
the deterministic one: rotated footprints, north-up, with a metre grid, labels
and a scale bar. It becomes the reference for model placement and for the user.
"""
from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FONT_CANDIDATES = [
    (r"C:\Windows\Fonts\msyh.ttc", 0),
    (r"C:\Windows\Fonts\simhei.ttf", 0),
    (r"C:\Windows\Fonts\simsun.ttc", 0),
    ("/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc", 0),
]

CATEGORY_FILL = {
    "architecture": (176, 132, 96),
    "building": (176, 132, 96),
    "terrain": (126, 146, 116),
    "site": (126, 146, 116),
    "prop": (150, 156, 170),
    "furniture": (150, 156, 170),
    "vegetation": (104, 142, 104),
    "foliage": (104, 142, 104),
    "water": (110, 150, 180),
    "structure": (168, 162, 150),
}


def _font(size: int):
    for path, index in FONT_CANDIDATES:
        try:
            if Path(path).is_file():
                return ImageFont.truetype(path, size, index=index)
        except Exception:
            continue
    return ImageFont.load_default()


def _corners(obj: dict) -> list[tuple[float, float]]:
    pos = obj.get("pos") or [0, 0, 0]
    size = obj.get("size") or [1, 1, 1]
    rot = obj.get("rot") or [0, 0, 0]
    ang = math.radians(float(rot[2] if len(rot) > 2 else 0.0))
    hw, hd = float(size[0]) / 2.0, float(size[1]) / 2.0
    ca, sa = math.cos(ang), math.sin(ang)
    out = []
    for dx, dy in ((-hw, -hd), (hw, -hd), (hw, hd), (-hw, hd)):
        out.append((float(pos[0]) + dx * ca - dy * sa, float(pos[1]) + dx * sa + dy * ca))
    return out


def render_layout_map(layout: dict, title: str, out_path: Path, size_px: int = 1600) -> dict:
    objects = [o for o in (layout.get("objects") or []) if (o.get("prim") or "box") not in ("plane",)]
    shells = layout.get("shells") or ([layout["shell"]] if layout.get("shell") else [])
    pts: list[tuple[float, float]] = []
    for obj in objects:
        pts.extend(_corners(obj))
    for shell in shells:
        cx, cy = float(shell.get("cx") or 0), float(shell.get("cy") or 0)
        w, d = float(shell.get("width") or 6), float(shell.get("depth") or 6)
        pts.extend([(cx - w / 2, cy - d / 2), (cx + w / 2, cy - d / 2), (cx + w / 2, cy + d / 2), (cx - w / 2, cy + d / 2)])
    if not pts:
        raise ValueError("布局为空，先生成块面")
    minx = min(p[0] for p in pts) - 3.0
    maxx = max(p[0] for p in pts) + 3.0
    miny = min(p[1] for p in pts) - 3.0
    maxy = max(p[1] for p in pts) + 3.0
    span = max(maxx - minx, maxy - miny)
    margin = 96
    scale = (size_px - margin * 2) / span

    def to_px(x: float, y: float) -> tuple[float, float]:
        # screen y grows downward, plan north is +y
        return (margin + (x - minx) * scale, size_px - margin - (y - miny) * scale)

    img = Image.new("RGB", (size_px, size_px), (244, 241, 234))
    draw = ImageDraw.Draw(img, "RGBA")

    # metre grid
    step = 2.0 if span < 80 else 5.0
    gx = math.floor(minx / step) * step
    while gx <= maxx:
        x0, y0 = to_px(gx, miny)
        x1, y1 = to_px(gx, maxy)
        draw.line([(x0, y0), (x1, y1)], fill=(0, 0, 0, 16), width=1)
        gx += step
    gy = math.floor(miny / step) * step
    while gy <= maxy:
        x0, y0 = to_px(minx, gy)
        x1, y1 = to_px(maxx, gy)
        draw.line([(x0, y0), (x1, y1)], fill=(0, 0, 0, 16), width=1)
        gy += step

    label_font = _font(min(34, max(15, int(scale * 0.9))))
    small_font = _font(15)
    title_font = _font(30)

    # shells first so their fill sits under the objects
    for shell in shells:
        cx, cy = float(shell.get("cx") or 0), float(shell.get("cy") or 0)
        w, d = float(shell.get("width") or 6), float(shell.get("depth") or 6)
        p0 = to_px(cx - w / 2, cy + d / 2)
        p1 = to_px(cx + w / 2, cy - d / 2)
        draw.rectangle([p0, p1], fill=(196, 160, 120, 90), outline=(120, 78, 48, 220), width=3)

    for obj in objects:
        cat = str(obj.get("category") or "prop")
        fill = CATEGORY_FILL.get(cat, (150, 156, 170))
        poly = [to_px(x, y) for x, y in _corners(obj)]
        draw.polygon(poly, fill=(*fill, 205), outline=(60, 60, 60, 235))
        label = str(obj.get("label") or obj.get("id") or "")
        if not label:
            continue
        cx = sum(p[0] for p in poly) / len(poly)
        cy = sum(p[1] for p in poly) / len(poly)
        bbox = draw.textbbox((0, 0), label, font=label_font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        box_w = max(p[0] for p in poly) - min(p[0] for p in poly)
        if tw > box_w - 6:
            label = label[:6]
            bbox = draw.textbbox((0, 0), label, font=label_font)
            tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        draw.text((cx - tw / 2, cy - th / 2 - 2), label, font=label_font, fill=(28, 28, 28, 255))

    # north arrow + scale bar
    ax, ay = size_px - 92, 92
    draw.line([(ax, ay + 34), (ax, ay - 22)], fill=(40, 40, 40, 255), width=4)
    draw.polygon([(ax, ay - 36), (ax - 11, ay - 16), (ax + 11, ay - 16)], fill=(40, 40, 40, 255))
    draw.text((ax - 9, ay + 40), "N", font=small_font, fill=(40, 40, 40, 255))

    bar_m = 5.0 if span < 40 else 10.0
    bar_px = bar_m * scale
    bx, by = margin, size_px - 40
    draw.line([(bx, by), (bx + bar_px, by)], fill=(40, 40, 40, 255), width=6)
    draw.text((bx + bar_px + 10, by - 9), "%d m" % int(bar_m), font=small_font, fill=(40, 40, 40, 255))

    draw.text((margin, 34), title, font=title_font, fill=(32, 32, 32, 255))
    draw.text((margin, 74),
              "俯视布局示意 · 北向上 · 网格 %d m · %d 个块面 / %d 个外壳" % (int(step), len(objects), len(shells)),
              font=small_font, fill=(90, 90, 90, 255))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path)
    return {
        "file": str(out_path),
        "objects": len(objects),
        "shells": len(shells),
        "extent_m": [round(maxx - minx, 1), round(maxy - miny, 1)],
        "scale_m_per_px": round(1.0 / scale, 4),
    }
