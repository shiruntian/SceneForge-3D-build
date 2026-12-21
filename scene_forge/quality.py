"""Judge whether a local image-to-3D result is worth putting in a scene.

An 8 GB card with Hunyuan3D produces one of two failure shapes:

* a **relief** — the picture was read as a cut-out, so the mesh is a flat sheet
  (a forest came back 0.42 m thick for a 2 m wide model, i.e. a paper cut-out);
* a **lump** — a large smooth mass with no surface detail (a 30 m mountain).

Both are honest outputs of the model; they are simply the wrong tool for the
object. This module turns that judgement into a flag and a suggestion.
"""
from __future__ import annotations

CLOUD_URL = "https://3d.hunyuan.tencent.com/creation"

# a solid object is never thinner than this fraction of its longest side
THIN_RATIO = 0.12

# labels whose real shape is a large organic or sculptural form: a single image
# simply does not carry enough information for a local model
COMPLEX_WORDS = (
    "雕像", "雕塑", "人", "兽", "龙", "神", "像", "机械", "车", "船", "飞机",
    "武器", "盔甲", "服装", "布料", "树", "藤", "花", "钟", "炉", "水车", "风车",
    "招牌", "灯", "栏杆", "铁艺", "石雕", "木雕", "浮雕",
)

# primitives that should never be sent to image-to-3D in the first place
NATIVE_PRIMS = {"foliage", "terrain", "rock", "plane", "sphere", "cone", "rail", "pole"}

# infrastructure is built exactly and never benefits from a sculpted model:
# a road is a plane with a material, not something you generate in a cloud service
INFRA_WORDS = (
    "路", "街", "地面", "地板", "广场", "水面", "屋顶", "瓦", "顶棚",
    "地基", "台阶", "护栏", "围墙", "墙体", "楼", "建筑", "房", "门廊", "阳台",
)


def _dims(value):
    try:
        dims = [max(1e-4, float(v)) for v in value]
    except Exception:
        return None
    return dims if len(dims) == 3 else None


def shape_report(dims) -> dict:
    """Return how solid a generated mesh is."""
    parsed = _dims(dims)
    if not parsed:
        return {"ok": False}
    lo, hi = min(parsed), max(parsed)
    ratio = lo / hi
    return {
        "ok": True,
        "dims": [round(v, 3) for v in parsed],
        "ratio": round(ratio, 3),
        "thin": ratio < THIN_RATIO,
        "degenerate": ratio < THIN_RATIO,
    }


def _glb_size_hint(obj, model) -> str:
    size = (obj or {}).get("size") or []
    if len(size) != 3:
        return ""
    return "%.1f × %.1f × %.1f m" % (float(size[0]), float(size[1]), float(size[2]))


def suggest(obj: dict, model: dict | None = None) -> dict | None:
    """Why the local pipeline may not be the right tool for this object."""
    obj = obj or {}
    model = model or {}
    reasons: list[str] = []
    label = str(obj.get("label") or obj.get("name") or "")
    prim = str(obj.get("prim") or "box")
    shape = model.get("shape") or {}

    # Objects already satisfied by baked PBR libraries or passing TRELLIS.2 do
    # not need cloud escalation.
    prov = str(model.get("provider") or "").lower()
    if prov in ("catalog", "trellis", "tripo") and not shape.get("thin"):
        return None
    if prim in NATIVE_PRIMS:
        try:
            from . import asset_presets, scatter
            if scatter.is_aggregate(obj):
                kind = "rock" if scatter.prototype_for(obj) == "rock" else "tree"
                want = scatter.primary_species(label, kind)
                if asset_presets.lookup(want):
                    return None
        except Exception:
            pass
    if prim in ("plane", "wall") or any(word in label for word in INFRA_WORDS):
        return None

    if shape.get("thin"):
        reasons.append("本地生成结果是薄片/浮雕（厚度只有最长边的 %.0f%%）" % (100.0 * float(shape.get("ratio") or 0)))
    if prim in NATIVE_PRIMS:
        reasons.append("这类物体的局部形态太多（枝叶/岩体），单张参考图信息不足")
    if any(word in label for word in COMPLEX_WORDS):
        reasons.append("形体与表面细节复杂，本地 8 GB 显存只能给出粗糙轮廓")
    size = obj.get("size") or []
    if len(size) == 3 and max(float(v) for v in size) >= 12 and prim not in ("box", "wall", "plane"):
        reasons.append("单体尺寸过大（%s），细节会被稀释" % _glb_size_hint(obj, model))
    if not reasons:
        return None
    return {
        "id": obj.get("id"),
        "label": label or obj.get("id"),
        "prim": prim,
        "size": _glb_size_hint(obj, model),
        "reasons": reasons[:3],
        "suggest": True,
        "cloud_url": CLOUD_URL,
        "prompt": (label + "，" + str(obj.get("detail") or "").strip("，")).strip("，"),
        "ref_image": model.get("ref_image") or "",
    }


def collect(objects, models) -> list[dict]:
    """Suggestions for a whole layout, keyed by object."""
    by_id = {str(m.get("id")): m for m in (models or [])}
    items = []
    for obj in objects or []:
        item = suggest(obj, by_id.get(str(obj.get("id"))))
        if item:
            items.append(item)
    return items
