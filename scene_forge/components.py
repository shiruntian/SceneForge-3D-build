"""Facade component catalogue.

Every architectural detail is described here as plain boxes, in two coordinate
spaces, and *nothing* in this module touches Blender: that keeps the components
unit-testable and lets the worker batch them into a few meshes.

    space="side"  local to one facade:  u = along the wall, w = out of the wall,
                                        h = up from the storey base
    space="foot"  footprint space:      u/w = world X/Y, h = world Z

A box is {u, w, h, su, sw, sh, kind, label}; *kind* is the material name the
worker already understands (wood / stone / plaster / metal / glass).

Three styles are supported, chosen from the scene description:

    rustic     timber frames, shutters, small windows, stone plinth
    townhouse  tall sash windows, stone lintels, cornices, pilasters, dormers
    industrial large grid windows, metal frames, flat roof with parapet
"""
from __future__ import annotations

import random

STYLES = ("rustic", "townhouse", "industrial")

STYLE_RULES = [
    ("industrial", ("赛博", "工业", "工厂", "仓库", "集装箱", "霓虹", "现代", "未来",
                    "cyber", "industrial", "factory", "warehouse")),
    ("rustic", ("木屋", "村", "农舍", "雪", "山间", "客栈", "酒馆", "古迹", "遗迹",
                "cabin", "cottage", "village", "tavern", "ruin")),
    ("townhouse", ("城", "街", "楼", "公寓", "教堂", "town", "street", "apartment", "church")),
]

DEFAULT_STYLE = "townhouse"


def style_for(text: str, fallback: str = DEFAULT_STYLE) -> str:
    low = str(text or "").lower()
    for style, words in STYLE_RULES:
        if any(w in low for w in words):
            return style
    return fallback if fallback in STYLES else DEFAULT_STYLE


def _box(u, w, h, su, sw, sh, kind, label, space="side", pitch=0.0):
    box = {
        "u": round(float(u), 3), "w": round(float(w), 3), "h": round(float(h), 3),
        "su": round(max(0.01, float(su)), 3),
        "sw": round(max(0.01, float(sw)), 3),
        "sh": round(max(0.01, float(sh)), 3),
        "kind": kind, "label": label, "space": space,
    }
    if pitch:
        # degrees about the facade's along-axis: awnings and ramps need a tilt
        box["pitch"] = round(float(pitch), 2)
    return box


# --------------------------------------------------------------------- windows
def _frame(width, height, jamb, depth, kind, header="stone"):
    """Jambs, top rail, bottom rail - the box every window variant starts from."""
    out = []
    for sign in (-1, 1):
        out.append(_box(sign * (width / 2 + jamb / 2), 0, height / 2,
                        jamb, depth, height + 2 * jamb, kind, "窗框"))
    for sign in (-1, 1):
        out.append(_box(0, 0, height / 2 + sign * (height / 2 + jamb / 2),
                        width + 2 * jamb, depth, jamb, kind, "窗框横档"))
    return out


def window(style: str, width: float, height: float, wall: float, seed: int = 0) -> list[dict]:
    """One window: frame, glazing, sill and lintel, in the given style."""
    rng = random.Random(seed)
    w = max(0.5, float(width))
    h = max(0.6, float(height))
    t = max(0.12, float(wall))
    out: list[dict] = []

    if style == "industrial":
        jamb, frame_kind, depth = 0.07, "metal", t + 0.06
        out += _frame(w, h, jamb, depth, frame_kind)
        # a grid of mullions: this is what reads as a workshop window
        for sign in (-1, 1):
            out.append(_box(sign * w / 6, 0, h / 2, 0.05, t + 0.04, h, "metal", "窗棂"))
        out.append(_box(0, 0, h / 2, w, t + 0.04, 0.05, "metal", "窗棂"))
        out.append(_box(0, 0, h * 0.28, w, t + 0.04, 0.05, "metal", "窗棂"))
        out.append(_box(0, -0.05, h / 2 - 0.02, w - 0.05, 0.03, h - 0.05, "glass", "窗玻璃"))
        out.append(_box(0, 0, -0.04, w + 2 * jamb + 0.1, t + 0.16, 0.08, "stone", "窗台"))
        return out

    if style == "rustic":
        jamb, frame_kind, depth = 0.10, "wood", t + 0.10
        out += _frame(w, h, jamb, depth, frame_kind, header="wood")
        # shutters either side, slightly proud of the wall
        shutter_h = h + 0.10
        for sign in (-1, 1):
            out.append(_box(sign * (w / 2 + jamb + 0.09), 0.03, h / 2 + 0.02,
                            0.18, t * 0.35, shutter_h, "wood", "窗扇"))
            out.append(_box(sign * (w / 2 + jamb + 0.09), 0.055, h / 2 + 0.02,
                            0.14, t * 0.12, shutter_h * 0.86, "wood", "窗扇压条"))
        out.append(_box(0, 0, h / 2, 0.055, t + 0.04, h, "wood", "窗棂"))
        out.append(_box(0, -0.05, h / 2 - 0.02, w - 0.05, 0.03, h - 0.05, "glass", "窗玻璃"))
        out.append(_box(0, 0, -0.045, w + 2 * jamb + 0.12, t + 0.24, 0.09, "stone", "窗台"))
        if rng.random() < 0.5:
            out.append(_box(0, 0.06, h + jamb + 0.08, w + 0.5, t + 0.12, 0.10, "wood", "窗楣"))
        return out

    # townhouse: tall sash window, dark timber joinery in a stone surround
    jamb, frame_kind, depth = 0.11, "wood", t + 0.12
    out += _frame(w, h, jamb, depth, frame_kind)
    out.append(_box(0, -0.01, h / 2, 0.06, t + 0.10, h, "wood", "窗棂"))
    out.append(_box(0, -0.01, h * 0.62, w, t + 0.10, 0.06, "wood", "窗棂"))
    out.append(_box(0, -0.05, h / 2 - 0.02, w - 0.05, 0.03, h - 0.05, "glass", "窗玻璃"))
    out.append(_box(0, 0, -0.045, w + 2 * jamb + 0.16, t + 0.30, 0.08, "stone", "窗台"))
    out.append(_box(0, 0, h + jamb + 0.07, w + 2 * jamb + 0.24, t + 0.18, 0.14, "stone", "窗楣"))
    # a shallow reveal above the lintel reads as a moulded hood
    out.append(_box(0, 0, h + jamb + 0.17, w + 2 * jamb + 0.12, t + 0.10, 0.06, "stone", "窗楣线"))
    return out


# ------------------------------------------------------------------------ door
def door(style: str, width: float, height: float, wall: float, seed: int = 0) -> list[dict]:
    rng = random.Random(seed + 17)
    w = max(0.7, float(width))
    h = max(1.6, float(height))
    t = max(0.12, float(wall))
    out: list[dict] = []
    jamb = 0.13 if style != "industrial" else 0.08
    frame_kind = {"industrial": "metal", "rustic": "wood"}.get(style, "stone")
    depth = t + 0.14

    for sign in (-1, 1):
        out.append(_box(sign * (w / 2 + jamb / 2), 0, h / 2, jamb, depth, h + jamb, frame_kind, "门框"))
    out.append(_box(0, 0, h + jamb / 2, w + 2 * jamb, depth, jamb, frame_kind, "门框横档"))

    if style == "industrial":
        out.append(_box(0, 0, h / 2, w, 0.08, h, "metal", "门扇"))
        for i in range(3):
            out.append(_box(0, 0.05, h * (0.25 + i * 0.25), w * 0.92, 0.04, 0.05, "metal", "门板压条"))
    elif style == "rustic":
        for sign in (-1, 1):
            out.append(_box(sign * w / 4, 0, h / 2, w / 2 - 0.03, 0.08, h - 0.04, "wood", "门扇"))
        out.append(_box(0, 0.05, h * 0.55, w - 0.06, 0.05, 0.09, "wood", "门扇横档"))
        out.append(_box(0, 0.05, h * 0.30, w - 0.06, 0.05, 0.09, "wood", "门扇横档"))
    else:
        out.append(_box(0, 0, h / 2, w, 0.08, h, "wood", "门扇"))
        out.append(_box(0, 0.05, h * 0.62, w * 0.86, 0.04, 0.07, "wood", "门板线"))
        out.append(_box(0, 0.05, h * 0.32, w * 0.86, 0.04, 0.07, "wood", "门板线"))

    # threshold and a step in front: a door that meets the ground flat looks painted on
    out.append(_box(0, 0.12, 0.06, w + 0.5, 0.5, 0.12, "stone", "门槛"))
    out.append(_box(0, 0.34, 0.15, w + 0.8, 0.62, 0.30, "stone", "门前踏步"))
    if style == "townhouse" and rng.random() < 0.7:
        out.append(_box(0, 0.16, h + jamb + 0.16, w + 0.7, 0.5, 0.16, "stone", "门头挑檐"))
    return out


# -------------------------------------------------------------------- bands
def storey_band(style: str, wall: float) -> list[dict]:
    """Cornice between storeys: two stacked profiles, never one flat strip."""
    t = max(0.12, float(wall))
    if style == "industrial":
        return [_box(0, 0, 0, 0.0, t + 0.10, 0.10, "metal", "层间泛水")]
    if style == "rustic":
        return [
            _box(0, 0, 0.03, 0.0, t + 0.18, 0.12, "wood", "腰檐"),
            _box(0, 0, 0.10, 0.0, t + 0.26, 0.05, "wood", "腰檐压顶"),
        ]
    return [
        _box(0, 0, 0.04, 0.0, t + 0.22, 0.14, "stone", "层间线脚"),
        _box(0, 0, 0.13, 0.0, t + 0.32, 0.06, "stone", "层间压顶"),
    ]


def plinth(style: str, width: float, depth: float) -> list[dict]:
    """Two-step base so the building does not sit on the ground like a cut box."""
    if style == "industrial":
        return [_box(0, 0, 0.10, width + 0.22, depth + 0.22, 0.20, "stone", "基座", "foot")]
    return [
        _box(0, 0, 0.09, width + 0.34, depth + 0.34, 0.18, "stone", "基座", "foot"),
        _box(0, 0, 0.24, width + 0.22, depth + 0.22, 0.14, "stone", "基座压顶", "foot"),
    ]


def pilasters(style: str, width: float, depth: float, height: float, base_z: float) -> list[dict]:
    """Corner pilasters (and capitals on the townhouse style)."""
    if style == "industrial":
        return []
    out = []
    for sx in (-1, 1):
        for sy in (-1, 1):
            x = sx * (width / 2 - 0.02)
            y = sy * (depth / 2 - 0.02)
            out.append(_box(x, y, base_z + height / 2, 0.26, 0.26, height, "plaster", "转角壁柱", "foot"))
            if style == "townhouse":
                out.append(_box(x, y, base_z + height - 0.12, 0.32, 0.32, 0.16, "stone", "柱头", "foot"))
    return out


# --------------------------------------------------------------------- roof
def roof_details(style: str, width: float, depth: float, roof_z: float, rise: float,
                 has_gable: bool = True) -> list[dict]:
    """Eave, fascia, ridge and (for the townhouse) a dormer and a chimney."""
    out: list[dict] = []
    w, d = float(width), float(depth)
    if not has_gable:
        # parapet around a flat roof
        out.append(_box(0, (d + 0.5) / 2 - 0.12, roof_z + 0.34, w + 0.5, 0.24, 0.44, "stone", "女儿墙", "foot"))
        out.append(_box(0, -(d + 0.5) / 2 + 0.12, roof_z + 0.34, w + 0.5, 0.24, 0.44, "stone", "女儿墙", "foot"))
        out.append(_box((w + 0.5) / 2 - 0.12, 0, roof_z + 0.34, 0.24, d + 0.5, 0.44, "stone", "女儿墙", "foot"))
        out.append(_box(-(w + 0.5) / 2 + 0.12, 0, roof_z + 0.34, 0.24, d + 0.5, 0.44, "stone", "女儿墙", "foot"))
        return out

    # eaves front and back, with a fascia under them
    for sign in (-1, 1):
        out.append(_box(0, sign * (d / 2 + 0.28), roof_z + 0.02, w + 1.0, 0.56, 0.14, "wood", "檐口", "foot"))
        out.append(_box(0, sign * (d / 2 + 0.52), roof_z - 0.10, w + 1.0, 0.10, 0.18, "wood", "封檐板", "foot"))
    out.append(_box(0, 0, roof_z + rise * 0.98, w + 0.6, 0.28, 0.12, "stone", "屋脊", "foot"))

    if style in ("townhouse", "rustic") and w > 5.0:
        # chimney: shaft + cap, offset from the ridge so it never looks centred.
        # The shaft starts *below* the roof surface at its own (x, y): a chimney
        # that starts at the eaves floats next to the slope.
        cx = min(w * 0.30, 1.6)
        w_off = -d * 0.18
        surface = _roof_surface(rise, d, w_off)
        base = roof_z + surface - 0.4
        ch_h = max(0.9, rise * 0.85) + surface
        out.append(_box(cx, w_off, base + ch_h / 2, 0.6, 0.6, ch_h, "stone", "烟囱", "foot"))
        out.append(_box(cx, w_off, base + ch_h + 0.05, 0.78, 0.78, 0.12, "stone", "烟囱帽", "foot"))

    if style == "townhouse" and w > 7.0:
        # one dormer on the front slope
        dx = -w * 0.22
        d_h = max(0.9, rise * 0.7)
        out.append(_box(dx, d * 0.22, roof_z + rise * 0.45, 1.5, 1.1, d_h, "plaster", "老虎窗", "foot"))
        out.append(_box(dx, d * 0.22 + 0.62, roof_z + rise * 0.45 + d_h / 2 - 0.1,
                        1.9, 0.24, 0.16, "wood", "老虎窗顶", "foot"))
        out.append(_box(dx, d * 0.22 + 0.56, roof_z + rise * 0.45 + d_h * 0.12,
                        0.8, 0.06, 0.75, "glass", "老虎窗玻璃", "foot"))
    return out


# ------------------------------------------------------- attached components
def balcony(style: str, width: float, wall: float, seed: int = 0) -> list[dict]:
    """Projecting balcony: slab, brackets and a railing, in side space."""
    t = max(0.12, float(wall))
    w = max(1.0, float(width))
    rail = "wood" if style == "rustic" else "metal"
    out = [
        _box(0, 0.55, -0.06, w + 0.5, 1.10, 0.12, "stone", "阳台板"),
        _box(0, 1.06, 0.42, w + 0.5, 0.08, 0.84, rail, "阳台栏杆"),
        _box(-(w / 2 + 0.21), 0.55, 0.42, 0.08, 1.02, 0.84, rail, "阳台侧栏"),
        _box(w / 2 + 0.21, 0.55, 0.42, 0.08, 1.02, 0.84, rail, "阳台侧栏"),
        _box(0, 1.07, 0.86, w + 0.62, 0.12, 0.07, "stone", "栏杆压顶"),
    ]
    # two vertical bars so the railing reads as a railing, not a panel
    for sign in (-1, 1):
        out.append(_box(sign * w * 0.25, 1.06, 0.42, 0.06, 0.07, 0.78, rail, "栏杆立柱"))
    for sign in (-1, 1):
        out.append(_box(sign * w * 0.32, 0.26, -0.24, 0.14, 0.56, 0.34, "metal", "阳台托架"))
    return out


def awning(style: str, width: float, wall: float, seed: int = 0) -> list[dict]:
    """Shop canopy: a pitched cover, a fascia and two arms."""
    w = max(0.9, float(width))
    kind = "wood" if style == "rustic" else "metal"
    pitch = -24.0
    return [
        _box(0, 0.52, 2.62, w + 0.7, 1.15, 0.08, kind, "雨篷", pitch=pitch),
        _box(0, 1.07, 2.40, w + 0.7, 0.07, 0.22, kind, "雨篷檐板"),
        _box(-(w / 2 + 0.12), 0.55, 2.52, 0.07, 1.05, 0.07, kind, "雨篷挑臂", pitch=pitch),
        _box(w / 2 + 0.12, 0.55, 2.52, 0.07, 1.05, 0.07, kind, "雨篷挑臂", pitch=pitch),
    ]


def shop_sign(style: str, width: float, wall: float, seed: int = 0) -> list[dict]:
    """A hanging board over the entrance - the cheapest way to read as a shop."""
    w = min(2.0, max(1.0, float(width)))
    face = "wood" if style == "rustic" else "metal"
    return [
        _box(0, 0.80, 3.05, w, 0.10, min(0.62, w * 0.4), face, "招牌"),
        _box(0, 0.42, 3.44, 0.09, 0.86, 0.09, "metal", "招牌支架"),
        _box(-w * 0.4, 0.80, 3.30, 0.05, 0.05, 0.24, "metal", "招牌吊杆"),
        _box(w * 0.4, 0.80, 3.30, 0.05, 0.05, 0.24, "metal", "招牌吊杆"),
    ]


def flower_box(style: str, width: float, wall: float, seed: int = 0) -> list[dict]:
    """Window box with a few clumps: reads instantly as "someone lives here"."""
    w = min(1.4, max(0.6, float(width)))
    return [
        _box(0, 0.20, -0.16, w, 0.30, 0.24, "wood", "花箱"),
        _box(-w * 0.3, 0.20, 0.02, w * 0.3, 0.24, 0.16, "foliage", "花丛"),
        _box(0, 0.20, 0.03, w * 0.32, 0.24, 0.18, "foliage", "花丛"),
        _box(w * 0.3, 0.20, 0.02, w * 0.3, 0.24, 0.15, "foliage", "花丛"),
    ]


def ac_unit(style: str, wall: float, seed: int = 0) -> list[dict]:
    """An outdoor condenser: the single most recognisable "modernity" clue."""
    return [
        _box(0, 0.26, 0.38, 0.78, 0.36, 0.58, "metal", "空调外机"),
        _box(0, 0.45, 0.38, 0.66, 0.05, 0.46, "metal", "外机格栅"),
        _box(-0.28, 0.20, 0.06, 0.06, 0.32, 0.06, "metal", "外机支架"),
        _box(0.28, 0.20, 0.06, 0.06, 0.32, 0.06, "metal", "外机支架"),
    ]


def downpipe(height: float, u: float = 0.0, w: float = 0.0, hopper: bool = True) -> list[dict]:
    """Rain pipe, in footprint space: (u, w) is the corner it hangs on."""
    h = max(1.0, float(height))
    out = [
        _box(u, w, h / 2, 0.11, 0.11, h, "metal", "落水管", "foot"),
        _box(u, w, 0.18, 0.16, 0.16, 0.36, "metal", "落水管底管", "foot"),
    ]
    if hopper:
        out.append(_box(u, w, h - 0.28, 0.26, 0.26, 0.30, "metal", "落水斗", "foot"))
    # one clamp per ~2.4 m so a long pipe does not read as a floating line
    steps = max(1, int(h / 2.4))
    for i in range(1, steps + 1):
        out.append(_box(u, w, h * i / (steps + 1), 0.15, 0.15, 0.07, "metal", "管卡", "foot"))
    return out


def _roof_surface(rise: float, depth: float, offset: float) -> float:
    """Height of a gable slope above the eaves, at *offset* from the ridge."""
    half = max(0.1, float(depth) / 2.0)
    return max(0.0, float(rise) * (1.0 - abs(float(offset)) / half))


def chimney_stack(style: str, width: float, depth: float, roof_z: float, rise: float) -> list[dict]:
    """A second, smaller stack so rooflines are not perfectly regular."""
    if style == "industrial":
        return []
    x = -min(width * 0.32, 1.8)
    w_off = depth * 0.16
    surface = _roof_surface(rise, depth, w_off)
    base = roof_z + surface - 0.35
    ch_h = max(0.8, rise * 0.7) + surface
    return [
        _box(x, w_off, base + ch_h / 2, 0.45, 0.45, ch_h, "stone", "烟囱", "foot"),
        _box(x, w_off, base + ch_h + 0.04, 0.58, 0.58, 0.10, "stone", "烟囱帽", "foot"),
    ]





def wall_light(style: str, wall: float) -> list[dict]:
    """A lantern beside the door: cheap, and it makes an entrance read at night."""
    t = max(0.12, float(wall))
    if style == "industrial":
        return [_box(0, 0.02, 2.4, 0.5, 0.14, 0.10, "metal", "壁灯支架")]
    return [
        _box(0, 0.10, 2.35, 0.10, 0.24, 0.10, "metal", "壁灯支架"),
        _box(0, 0.20, 2.20, 0.22, 0.24, 0.30, "metal", "壁灯"),
        _box(0, 0.26, 2.20, 0.16, 0.10, 0.22, "glass", "灯罩"),
    ]
