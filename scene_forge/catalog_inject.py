"""Pure, Blender-free catalog -> step-5 manifest injection.

Kept separate from ``pipeline`` so the matching rules are unit-testable and
the integration worker only has to read two well-defined fields:

* a layout ``object`` gets ``prototype`` + ``catalog_id``
* a step-4 ``part`` gets ``catalog_model`` + ``catalog_id``

Only **already published mesh assets** are injected. An AI entry that is still
waiting in the idle-time queue is invisible here, so the scene builder never
blocks on the GPU and never references a missing file.
"""
from __future__ import annotations

from . import asset_catalog as catalog
from . import scatter


def _ready_model(entry_id: str) -> str:
    hit = catalog.lookup(entry_id)
    if not hit:
        return ""
    return str(hit.get("model") or "")


def _text(item: dict, *keys: str) -> str:
    return " ".join(str(item.get(k) or "") for k in keys).strip()


def _best(label: str) -> tuple[str, int]:
    """Best finished catalog entry above the coincidence threshold."""
    for score, entry in catalog.match_scored(label, limit=3):
        if score < catalog.MIN_MATCH_SCORE:
            break
        if _ready_model(entry["id"]):
            return entry["id"], int(score)
    return "", 0


def attach_objects(objects: list[dict], use_catalog: bool = True) -> tuple[list[dict], list[dict]]:
    """Match non-aggregate layout objects to finished catalog meshes."""
    out, used = [], []
    if not use_catalog:
        return [dict(o) for o in objects], used
    for obj in objects or []:
        item = dict(obj)
        # groves / scree fields are handled by the species library, and ground
        # planes must never be swapped for a solid prop
        prim = str(item.get("prim") or "")
        if scatter.is_aggregate(item) or prim == "plane":
            out.append(item)
            continue
        label = _text(item, "label", "name")
        # Never swap exact structural elements (walls/slabs/roofs/ramps) for decorative props
        if prim == "wall" or any(w in label for w in ("墙", "楼板", "平台", "屋顶", "基座", "地面", "门廊")):
            out.append(item)
            continue
        asset_id, score = _best(label)
        if asset_id:
            item["prototype"] = _ready_model(asset_id)
            item["catalog_id"] = asset_id
            used.append({"id": item.get("id"), "label": label,
                         "asset": asset_id, "model": item["prototype"], "score": score})
        out.append(item)
    return out, used


def attach_parts(parts: list[dict], use_catalog: bool = True) -> tuple[list[dict], list[dict]]:
    """Match grounded visual-detail parts to finished catalog meshes."""
    out, used = [], []
    if not use_catalog:
        return [dict(p) for p in parts], used
    for part in parts or []:
        item = dict(part)
        label = _text(item, "name", "label")
        asset_id, score = _best(label)
        if asset_id:
            item["catalog_model"] = _ready_model(asset_id)
            item["catalog_id"] = asset_id
            used.append({"id": item.get("id"), "label": label,
                         "asset": asset_id, "model": item["catalog_model"],
                         "score": score})
        out.append(item)
    return out, used


def report(objects_used: list[dict], parts_used: list[dict]) -> dict:
    return {
        "objects": objects_used,
        "parts": parts_used,
        "count": len(objects_used) + len(parts_used),
        "assets": sorted({r["asset"] for r in objects_used + parts_used}),
    }
