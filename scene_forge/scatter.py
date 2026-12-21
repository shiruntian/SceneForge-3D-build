"""Turn an aggregate object into many individual instances.

A "cedar grove" or a "ridge" is not one object in the world: it is 60 trees or
300 rocks. Sending the group to image-to-3D produces one blob, so the aggregate
is decomposed here instead — the geometry stays cheap (instances of one
prototype), and the silhouette reads as a real grove rather than a lump.

The plan is deterministic: same object, same seed, same forest.
"""
from __future__ import annotations

import math
import random

# primitives that represent a group rather than a single thing
AGGREGATE_PRIMS = {"foliage", "rock"}
AGGREGATE_WORDS = (
    "林", "树", "丛", "灌木", "草", "花", "芦苇", "石", "岩", "崖", "山", "丘",
    "礁", "雪松", "松林", "竹林",
)
# "群"/"堆" were removed on purpose: "木柴堆" and "建筑群" are single props, not
# a wild cluster, and defaulting an unknown aggregate to `tree` planted a grove
# on top of them.

# A building whose label merely mentions stone ("两层木石结构主楼") or a lawn
# ("门前草地") used to satisfy AGGREGATE_WORDS and was scattered as a boulder
# field / a cedar grove.  Anything that is built, paved or planted flat wins
# over the aggregate words: only a genuinely wild cluster is scattered.
BUILDING_WORDS = (
    "楼", "屋", "房", "棚", "亭", "塔", "桥", "门", "窗", "墙", "屋顶", "烟囱",
    "平台", "台阶", "楼梯", "廊", "地基", "基座", "地面", "草地", "草坪",
    "路面", "广场", "水面", "天花板", "地板", "栏杆", "梁", "柱", "台阶石",
)

# square metres of footprint per instance, and the hard caps
DENSITY = {"tree": 9.0, "rock": 5.0}
CAPS = {"tree": (4, 90), "rock": (6, 160)}

# kept out of the buildings: trees grow around a house, not through it
MARGIN = 1.4


TREE_SPECIES = ("cedar", "fir", "pine", "broadleaf")
ROCK_SPECIES = ("boulder", "slab", "pebble")


def species_for(label: str, index: int, prototype: str) -> str:
    """Deterministic species mix: a grove of identical cones reads as a texture."""
    text = str(label or "")
    if prototype == "rock":
        return ROCK_SPECIES[index % len(ROCK_SPECIES)]
    if "云杉" in text or "冷杉" in text:
        return "fir" if index % 4 else "pine"
    if "雪松" in text or "杉" in text:
        return "cedar" if index % 3 else "fir"
    if "松" in text:
        return "pine" if index % 3 else "cedar"
    if "阔叶" in text or "梧桐" in text or "樱" in text:
        return "broadleaf" if index % 2 else "pine"
    if "灌" in text or "矮" in text or "shrub" in text.lower() or "bush" in text.lower():
        return "shrub"
    if "枯" in text or "死树" in text or "dead" in text.lower():
        return "dead"
    return TREE_SPECIES[index % len(TREE_SPECIES)]


def _seed_for(obj: dict) -> int:
    source = str(obj.get("id") or obj.get("label") or "x")
    value = 0
    for ch in source:
        value = (value * 131 + ord(ch)) & 0xFFFFFFFF
    return value or 7


def prototype_for(obj: dict) -> str:
    prim = str(obj.get("prim") or "").lower()
    label = str(obj.get("label") or "")
    if prim == "rock" or any(word in label for word in ("石", "岩", "崖", "山", "丘", "礁")):
        return "rock"
    return "tree"


# roads, walls and roofs are built exactly: a paving slab is not a rock field
INFRA_WORDS = ("路", "街", "地面", "地板", "广场", "瓦", "屋顶", "墙", "台阶", "栅栏", "水面")


def is_aggregate(obj: dict) -> bool:
    """Should this object be scattered instead of built as one solid?"""
    prim = str(obj.get("prim") or "").lower()
    label = str(obj.get("label") or "")
    # An explicit foliage/rock primitive (e.g. "屋侧雪松林", "门前松树丛") is an
    # aggregate even when its locational prefix mentions 屋/门/桥/楼; only reject
    # flat lawns/surfaces that were mis-tagged.
    if prim in AGGREGATE_PRIMS:
        if any(w in label for w in ("草地", "草坪", "地面", "路面", "广场", "水面", "屋顶")):
            return False
        return True
    if any(word in label for word in INFRA_WORDS):
        return False
    # built / paved / planted-flat objects are never a wild cluster, even when
    # their name happens to contain 石 or 草 ("木石结构主楼", "门前草地")
    if any(word in label for word in BUILDING_WORDS):
        return False
    size = obj.get("size") or [0, 0, 0]
    try:
        footprint = float(size[0]) * float(size[1])
    except Exception:
        footprint = 0.0
    if any(word in label for word in AGGREGATE_WORDS) and footprint >= 6.0:
        return True
    return False


def _blocked(x: float, y: float, avoid) -> bool:
    for item in avoid or []:
        try:
            cx, cy = float(item.get("cx", 0.0)), float(item.get("cy", 0.0))
            w, d = float(item.get("width", 0.0)) * 0.5, float(item.get("depth", 0.0)) * 0.5
        except Exception:
            continue
        if abs(x - cx) < w + MARGIN and abs(y - cy) < d + MARGIN:
            return True
    return False


def primary_species(label: str, prototype: str) -> str:
    """The species a label names, independent of the per-instance mix."""
    text = str(label or "")
    if prototype == "rock":
        return "boulder"
    if "云杉" in text or "冷杉" in text:
        return "fir"
    if "雪松" in text or "杉" in text:
        return "cedar"
    if "松" in text:
        return "pine"
    if "阔叶" in text or "梧桐" in text or "樱" in text:
        return "broadleaf"
    if "灌" in text or "矮" in text or "shrub" in text.lower() or "bush" in text.lower():
        return "shrub"
    if "枯" in text or "死树" in text or "dead" in text.lower():
        return "dead"
    return "cedar"


def prototype_key(label: str, prototype: str) -> str:
    """Bucket name for a prototype: one cedar must not replace every broadleaf."""
    return "%s:%s" % (prototype, primary_species(label, prototype))


def prototype_map(label: str, prototype: str, registry: dict) -> dict:
    """Species -> path for the buckets this object can use."""
    out = {}
    for key, path in (registry or {}).items():
        if not path:
            continue
        kind, _, species = str(key).partition(":")
        if kind != prototype:
            continue
        out[species or "default"] = path
    return out


def plan(obj: dict, avoid=None) -> dict:
    """Return the instance list for one aggregate object."""
    size = [float(v) for v in (obj.get("size") or [0.0, 0.0, 0.0])[:3]] or [0.0, 0.0, 0.0]
    while len(size) < 3:
        size.append(0.0)
    width, depth, height = max(size[0], 0.5), max(size[1], 0.5), max(size[2], 0.5)
    proto = prototype_for(obj)
    rng = random.Random(_seed_for(obj))
    area = width * depth
    per = DENSITY[proto]
    low, high = CAPS[proto]
    count = int(max(low, min(high, round(area / per))))
    declared = int(obj.get("count") or 0)
    if declared > 0:
        count = int(max(1, min(high, declared)))
    declared_species = str(obj.get("species") or "").strip().lower()
    pos = obj.get("pos") or [0.0, 0.0, 0.0]
    ox, oy = float(pos[0]), float(pos[1])
    items = []
    attempts = 0
    while len(items) < count and attempts < count * 12:
        attempts += 1
        x = ox + rng.uniform(-width * 0.5, width * 0.5)
        y = oy + rng.uniform(-depth * 0.5, depth * 0.5)
        if _blocked(x, y, avoid):
            continue
        if proto == "tree":
            scale = rng.uniform(0.55, 1.0)
            items.append({
                "x": round(x, 2), "y": round(y, 2), "z": 0.0,
                "rot": round(rng.uniform(0.0, 360.0), 1),
                "scale": round(scale, 3),
                "h": round(height * scale, 2),
                # crown radius follows the height: a 14 m cedar is ~2.5 m wide,
                # and a narrow cone on a tall trunk reads as a needle, not a tree
                "r": round(max(0.30, height * scale * rng.uniform(0.16, 0.24)), 2),
                "kind": "conifer" if height >= 4.0 else "shrub",
                "species": declared_species if declared_species in TREE_SPECIES + ("shrub", "dead")
                else species_for(str(obj.get("label") or ""), len(items), "tree"),
            })
        else:
            scale = rng.uniform(0.35, 1.0)
            items.append({
                "x": round(x, 2), "y": round(y, 2), "z": 0.0,
                "rot": round(rng.uniform(0.0, 360.0), 1),
                "scale": round(scale, 3),
                "h": round(max(0.3, height * 0.16 * scale), 2),
                "r": round(max(0.4, min(width, depth) * 0.045) * rng.uniform(0.6, 1.5), 2),
                "kind": "rock",
                "species": species_for(str(obj.get("label") or ""), len(items), "rock"),
            })
    species = {}
    for item in items:
        species[item["species"]] = species.get(item["species"], 0) + 1
    return {
        "prototype": proto,
        "count": len(items),
        "items": items,
        "species": species,
        "density": per,
        "footprint": round(area, 1),
    }
