"""Commercial delivery audit for a finished SceneForge project.

The six-step pipeline can produce a scene that *looks* finished and still is not
deliverable: a stale step, a missing FBX, a shell with 6 m storeys, windows
without UVs, or a model imported from a cloud service whose licence nobody
checked. This module is the gate between "it rendered" and "you can ship it".

It is deliberately pure Python: it reads project.json, the integrated manifest
and the GLB header, and writes a scorecard with blockers, warnings and the next
five actions. No Blender, no GPU — so it can run on every save and in CI.
"""
from __future__ import annotations

import json
import struct
import time
from pathlib import Path

# dimension weights must sum to 100
DIMENSIONS = [
    ("complete", "完整度", 15),
    ("scale", "真实尺度", 12),
    ("geometry", "几何细节", 15),
    ("material", "材质与贴图", 13),
    ("lighting", "光照与画面", 12),
    ("engine", "引擎交付", 12),
    ("performance", "性能预算", 9),
    ("delivery", "许可与可复现", 12),
]

GRADE_CUTS = ((88, "A"), (78, "B"), (65, "C"), (0, "D"))


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def _band(value: float, low: float, high: float) -> float:
    """1.0 at/above high, 0.0 at/below low, linear in between."""
    if high <= low:
        return 1.0 if value >= high else 0.0
    return _clamp((float(value) - low) / (high - low))


class _Dim:
    def __init__(self, key, label, weight):
        self.key, self.label, self.weight = key, label, weight
        self.checks: list[dict] = []

    def add(self, name, ok, weight, detail=""):
        self.checks.append({"name": name, "ok": bool(ok), "weight": float(weight),
                            "detail": str(detail)[:220]})

    def score(self) -> float:
        total = sum(c["weight"] for c in self.checks) or 1.0
        return sum(c["weight"] for c in self.checks if c["ok"]) / total

    def as_dict(self) -> dict:
        return {"key": self.key, "label": self.label, "weight": self.weight,
                "score": round(self.score(), 3),
                "points": round(self.score() * self.weight, 1),
                "checks": self.checks}


# --------------------------------------------------------------------- files
def glb_stats(path: Path) -> dict:
    """Read only the JSON chunk of a GLB: meshes, materials, UV/colour coverage."""
    out = {"ok": False, "meshes": 0, "primitives": 0, "materials": 0, "images": 0,
           "uv": 0, "color": 0, "size": 0}
    try:
        if not path.is_file():
            return out
        out["size"] = path.stat().st_size
        with path.open("rb") as fh:
            header = fh.read(12)
            if len(header) < 12 or header[:4] != b"glTF":
                return out
            length = struct.unpack("<I", fh.read(4))[0]
            kind = fh.read(4)
            if kind != b"JSON":
                return out
            payload = fh.read(min(length, 8 * 1024 * 1024))
        data = json.loads(payload.decode("utf-8", "ignore").rstrip("\x00 "))
        out["meshes"] = len(data.get("meshes") or [])
        out["materials"] = len(data.get("materials") or [])
        out["images"] = len(data.get("images") or [])
        prims = [p for m in (data.get("meshes") or []) for p in (m.get("primitives") or [])]
        out["primitives"] = len(prims)
        out["uv"] = sum(1 for p in prims if "TEXCOORD_0" in (p.get("attributes") or {}))
        out["color"] = sum(1 for p in prims if "COLOR_0" in (p.get("attributes") or {}))
        out["ok"] = True
    except Exception:
        return out
    return out


def _texture_sets(project) -> dict:
    """Every usable PBR set: the bundled CC0 maps plus the project's own maps."""
    sets: dict[str, set] = {}
    bundled = Path(__file__).resolve().parents[1] / "assets" / "textures" / "pbr"
    for folder in bundled.glob("*") if bundled.is_dir() else []:
        if not folder.is_dir():
            continue
        have = set()
        for png in folder.glob("*.png"):
            if "_" in png.stem:
                have.add(png.stem.rsplit("_", 1)[-1])
        if have:
            sets[folder.name] = have
    folder = project.abs("textures")
    if folder.is_dir():
        for png in folder.glob("*.png"):
            stem = png.name[:-4]
            for suffix in ("_diff", "_nor", "_rough"):
                if stem.endswith(suffix):
                    sets.setdefault(stem[: -len(suffix)], set()).add(suffix[1:])
                    break
    return {k: sorted(v) for k, v in sets.items()}


def _manifest(project) -> dict:
    integrated = project.data.get("integrated") or {}
    path = project.abs(integrated.get("manifest") or "")
    if path.is_file():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


# ------------------------------------------------------------------ checks
def _complete(project, manifest, dim, blockers):
    steps = project.data.get("steps") or {}
    done = [n for n in range(1, 7) if (steps.get(str(n)) or {}).get("status") == "done"]
    dim.add("六步全部完成", len(done) == 6, 0.20, "完成 %d/6 步" % len(done))
    dim.add("已选场景图", bool(project.data.get("selected_image")), 0.10)
    layout = project.data.get("layout") or {}
    dim.add("布局含建筑外壳", bool(layout.get("shell") or layout.get("shells")), 0.15,
            "%d 个外壳" % len(layout.get("shells") or ([layout["shell"]] if layout.get("shell") else [])))
    objects = manifest.get("objects") or []
    dim.add("融合清单非空", len(objects) >= 5, 0.15, "%d 个网格" % len(objects))
    integrated = project.data.get("integrated") or {}
    dim.add("GLB 已导出", bool(integrated.get("glb")) and project.abs(integrated.get("glb")).is_file(), 0.10)
    dim.add("FBX 已导出（UE 用）", bool(integrated.get("fbx")) and project.abs(integrated.get("fbx")).is_file(), 0.10)
    dim.add("Blender 工程可打开", bool(integrated.get("blend")) and project.abs(integrated.get("blend")).is_file(), 0.05)
    dim.add("至少一张成片预览", bool(integrated.get("preview")) and project.abs(integrated.get("preview")).is_file(), 0.05)
    dim.add("没有缺失对象", not (manifest.get("missing") or []), 0.10,
            "缺失 %d" % len(manifest.get("missing") or []))
    if not objects:
        blockers.append({"code": "EMPTY_MANIFEST", "message": "融合清单为空，第 5 步没有产出可交付网格"})
    if not integrated.get("glb"):
        blockers.append({"code": "NO_GLB", "message": "没有导出的 .glb，无法交付"})
    if manifest.get("missing"):
        blockers.append({"code": "MISSING_OBJECTS", "message": "%d 个对象在融合时丢失" % len(manifest.get("missing"))})


def _scale(project, manifest, dim, warnings):
    layout = project.data.get("layout") or {}
    shells = layout.get("shells") or ([layout["shell"]] if layout.get("shell") else [])
    storeys_ok = 0
    openings_ok = 0
    total_open = 0
    for shell in shells:
        levels = [float(z) for z in (shell.get("storeys") or []) if float(z) > 0]
        if levels and all(2.4 <= z <= 4.6 for z in levels):
            storeys_ok += 1
        base = float(shell.get("base_z") or 0.0)
        for op in shell.get("openings") or []:
            total_open += 1
            idx = int(op.get("storey") or 0)
            if idx < len(levels):
                top = float(op.get("sill") or 0) + float(op.get("height") or 0)
                if 0.4 <= float(op.get("width") or 0) <= 3.2 and top <= levels[idx] + 0.15:
                    openings_ok += 1
    dim.add("层高在 2.4–4.6 m", bool(shells) and storeys_ok == len(shells), 0.25,
            "%d/%d 栋" % (storeys_ok, len(shells)))
    dim.add("门窗洞口收在楼层内", total_open and openings_ok >= total_open * 0.9, 0.25,
            "%d/%d 个洞口" % (openings_ok, total_open))
    cam = layout.get("camera") or {}
    pos = cam.get("position") or [0, 0, 0]
    dim.add("相机高度合理（1–12 m）", 0.8 <= float(pos[2] or 0) <= 12.0, 0.15,
            "%.1f m" % float(pos[2] or 0))
    ground = layout.get("ground") or {}
    dim.add("有地面/地块", float(ground.get("width") or 0) > 0 and float(ground.get("depth") or 0) > 0, 0.10)
    oversized = []
    floating = []
    for obj in manifest.get("objects") or []:
        dims = [float(v) for v in (obj.get("dimensions") or [0, 0, 0])]
        kind = str(obj.get("kind") or "")
        if max(dims or [0]) > 80 and kind not in ("terrain", "dressing"):
            oversized.append(str(obj.get("id")))
        # a building whose origin sits far above its own height is floating.
    # Only models that actually survived integration count: the hero shell
    # bakes the chimney/roof/porch, so their planning entries are dropped in
    # step 5 and must not be reported as floating ghosts.
    present = {str(o.get("source_id") or o.get("id") or "")
               for o in (manifest.get("objects") or [])}
    for model in project.data.get("models") or []:
        mid = str(model.get("id") or "")
        if mid and mid not in present:
            continue
        size = [float(v) for v in (model.get("size") or [0, 0, 0])]
        pos = [float(v) for v in (model.get("pos") or [0, 0, 0])]
        if len(size) == 3 and len(pos) == 3 and size[2] > 0.2:
            if pos[2] - size[2] / 2 > 2.0:
                floating.append(mid)
    dim.add("没有超出场地的巨物", not oversized, 0.15, "、".join(oversized[:4]))
    dim.add("没有悬空对象", not floating, 0.10, "、".join(floating[:4]))
    if oversized or floating:
        warnings.append({"code": "SCALE_SUSPECT",
                         "message": "尺度可疑：巨物 %d / 悬空 %d" % (len(oversized), len(floating))})


def _geometry(project, manifest, dim, warnings, blockers):
    objects = manifest.get("objects") or []
    faces = sum(int(o.get("faces") or 0) for o in objects)
    dim.add("总面数 ≥ 2 万", faces >= 20_000, 0.20, "%.0f k 面" % (faces / 1000.0))
    dim.add("总面数 ≥ 10 万（可进近景）", faces >= 100_000, 0.15)
    layout = project.data.get("layout") or {}
    shells = layout.get("shells") or ([layout["shell"]] if layout.get("shell") else [])
    openings = sum(len(s.get("openings") or []) for s in shells)
    dim.add("立面有真实门窗洞口", openings >= 8, 0.15, "%d 个" % openings)
    labels = " ".join(str(o.get("label") or "") for o in objects)
    detail_ok = any(int(o.get("faces") or 0) >= 800 and str(o.get("kind")) in ("trim", "shell")
                    for o in objects)
    dim.add("屋面有瓦垄/线脚细节", detail_ok or any(k in labels for k in ("瓦垄", "隅石", "腰梁", "壁柱", "檐口")), 0.15)
    street_ok = any(str(o.get("kind")) == "dressing" and int(o.get("faces") or 0) >= 1500
                    for o in objects)
    dim.add("有街具/围栏等人居细节", street_ok or any(k in labels for k in ("围栏", "路灯", "木箱", "花箱", "踏步")), 0.10)
    models = project.data.get("models") or []
    # Procedural seating, railings and stairs can be finished geometry.
    # A box standing in for a prop deserves review even if the export succeeded.
    placeholders = [m for m in models if m.get("provider") == "procedural"
                    and m.get("prim", "box") == "box" and int(m.get("faces") or 0) <= 6]
    ratio = len(placeholders) / max(1, len(models))
    dim.add("待核对的简单方块 < 60%", ratio < 0.60, 0.15, "%.0f%%" % (ratio * 100))
    if placeholders:
        labels = "、".join(str(m.get("label") or m.get("id")) for m in placeholders[:5])
        warnings.append({"code": "SIMPLE_BOX", "message": f"以下模型只有方块轮廓，请按最终机位核对：{labels}"})
    thin = [m for m in models if (m.get("shape") or {}).get("thin")]
    dim.add("没有薄片/浮雕模型", len(thin) <= max(1, len(models) // 10), 0.10,
            "%d 个薄片" % len(thin))
    # details the vision pass saw in the frame must become geometry, not prose
    seen_details = layout.get("details") or []
    built_parts = [p for p in (project.data.get("parts") or []) if p.get("status") == "done"]
    built_names = " ".join(str(p.get("name") or "") for p in built_parts)
    covered = sum(1 for d in seen_details if str(d.get("label") or "")[:3] in built_names)
    dim.add("画面细节已建成零件", (not seen_details) or covered >= max(2, len(seen_details) * 0.6),
            0.12, f"{covered}/{len(seen_details)} 已落地")
    if seen_details and covered < len(seen_details) * 0.5:
        warnings.append({"code": "DETAILS_LOST",
                         "message": "画面里识别到 %d 个细节，只有 %d 个建成零件" % (len(seen_details), covered)})
    if not faces:
        blockers.append({"code": "NO_GEOMETRY", "message": "场景没有可用几何"})
    if thin:
        warnings.append({"code": "THIN_MESH", "message": "%d 个模型较薄，请检查侧视图和预期厚度" % len(thin)})


def _material(project, manifest, glb, dim, warnings):
    sets = _texture_sets(project)
    full = [k for k, v in sets.items() if len(v) >= 2]
    dim.add("至少 6 套 PBR 贴图", len(full) >= 6, 0.25, "%d 套" % len(full))
    uv_ratio = glb.get("uv", 0) / max(1, glb.get("primitives", 0))
    dim.add("UV 覆盖率 ≥ 90%", uv_ratio >= 0.90, 0.25, "%.0f%%" % (uv_ratio * 100))
    materials = {m for o in (manifest.get("objects") or []) for m in (o.get("materials") or [])}
    dim.add("材质种类 ≥ 5", len(materials) >= 5, 0.20, "%d 种" % len(materials))
    color_ratio = glb.get("color", 0) / max(1, glb.get("primitives", 0))
    dim.add("顶点色老化层已烘入", color_ratio >= 0.60, 0.20, "%.0f%%" % (color_ratio * 100))
    dim.add("贴图随工程导出", glb.get("images", 0) >= 3, 0.10, "%d 张内嵌" % glb.get("images", 0))
    if uv_ratio < 0.5:
        warnings.append({"code": "NO_UV", "message": "超过半数网格没有 UV，贴图会整面采样一个像素"})


def _engine_result(engine: dict) -> dict:
    """Step 6 with launch=False stores the ue_result.json *path* as a string;
    the scorecard wants the parsed dict. A missing file means UE was never run,
    which is a legitimate "not imported" state, not a crash.
    """
    value = engine.get("result") or {}
    if isinstance(value, dict):
        return value
    path = Path(str(value or ""))
    if not path.is_file():
        return {}
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _step_names(result: dict) -> str:
    """Unreal writes steps as strings in some versions and as {step: ...}
    objects in others; accept both."""
    names = []
    for item in result.get("steps") or []:
        names.append(str(item.get("step") or "") if isinstance(item, dict) else str(item))
    return " ".join(names)


def _lighting(project, manifest, dim, warnings):
    cfg = (project.data.get("engine") or {}).get("lighting") or {}
    layout = project.data.get("layout") or {}
    dim.add("已选时段（晨/午/昏/夜）", bool(cfg.get("time_of_day")), 0.15, str(cfg.get("time_of_day") or "-"))
    dim.add("有雾/大气参数", float(cfg.get("fog_density") or 0) > 0, 0.15,
            "雾 %.3f" % float(cfg.get("fog_density") or 0))
    hdri = Path(__file__).resolve().parents[1] / "assets" / "hdri"
    dim.add("环境光贴图可用", hdri.is_dir() and any(hdri.glob("*.hdr")), 0.15)
    integrated = project.data.get("integrated") or {}
    views = [v for v in (integrated.get("views") or []) if v]
    dim.add("至少 2 个机位预览", len(views) >= 2, 0.20, "%d 张" % len(views))
    result = _engine_result(project.data.get("engine") or {})
    steps = _step_names(result)
    dim.add("引擎侧有光照/后处理记录", "lighting" in steps and "postprocess" in steps, 0.20)
    cam = layout.get("camera") or {}
    if not (0.8 <= float((cam.get("position") or [0, 0, 0])[2] or 0) <= 12):
        warnings.append({"code": "CAMERA_HEIGHT", "message": "相机高度不在 1–12 m，画面容易像模型展示"})


def _engine(project, dim, blockers, warnings):
    engine = project.data.get("engine") or {}
    uproject = str(engine.get("uproject") or "")
    dim.add("生成了 .uproject", bool(uproject) and Path(uproject).is_file(), 0.25)
    report = engine.get("preflight_report")
    if not isinstance(report, dict):
        report = {}
    dim.add("交付前预检 0 阻断", int(report.get("blockers") or 0) == 0, 0.25,
            "阻断 %d / 提示 %d" % (int(report.get("blockers") or 0), int(report.get("warnings") or 0)))
    result = _engine_result(engine)
    dim.add("UE 导入成功", bool(result.get("ok")), 0.25, str(result.get("ok")))
    objects = result.get("objects") or []
    placed = [o for o in objects if isinstance(o, dict) and o.get("placed", True)]
    dim.add("网格全部落位", bool(objects) and len(placed) == len(objects), 0.15,
            "%d/%d" % (len(placed), len(objects)))
    dim.add("Nanite 已开启", "nanite" in _step_names(result), 0.10)
    if int(report.get("blockers") or 0) > 0:
        blockers.append({"code": "PREFLIGHT", "message": "交付预检有 %d 个阻断项" % int(report.get("blockers") or 0)})
    if result and not result.get("ok"):
        warnings.append({"code": "UE_IMPORT", "message": "UE 导入失败，资产可用但关卡没落地"})


def _performance(project, manifest, glb, dim, warnings):
    objects = manifest.get("objects") or []
    faces = sum(int(o.get("faces") or 0) for o in objects)
    dim.add("总面数 < 300 万", faces < 3_000_000, 0.35, "%.1f 万" % (faces / 10000.0))
    dim.add("网格数量 < 400", len(objects) < 400, 0.20, "%d 个" % len(objects))
    size_mb = glb.get("size", 0) / (1024 * 1024)
    dim.add("GLB < 400 MB", size_mb < 400, 0.20, "%.0f MB" % size_mb)
    fbx = (project.data.get("integrated") or {}).get("fbx") or ""
    fbx_mb = project.abs(fbx).stat().st_size / (1024 * 1024) if fbx and project.abs(fbx).is_file() else 0
    dim.add("FBX < 1 GB", 0 < fbx_mb < 1024, 0.15, "%.0f MB" % fbx_mb)
    dim.add("使用实例化/合并网格", len(objects) < 200, 0.10)
    if size_mb > 400:
        warnings.append({"code": "HEAVY", "message": "GLB %.0f MB，交付前建议压缩贴图" % size_mb})


def _delivery(project, dim, warnings, blockers):
    steps = project.data.get("steps") or {}
    stale = [n for n in range(1, 7) if (steps.get(str(n)) or {}).get("status") == "stale"]
    dim.add("没有待更新的步骤", not stale, 0.25, "、".join(str(x) for x in stale))
    dim.add("工程问题列表已清空", not (project.data.get("problems") or []), 0.20,
            "%d 项" % len(project.data.get("problems") or []))
    licenses = project.data.get("licenses") or {}
    dim.add("已生成资产许可清单", bool(licenses.get("entries")), 0.25)
    unknown = [m for m in (project.data.get("models") or [])
               if str(m.get("source") or "") == "imported"
               and "hunyuan-cloud" in str(m.get("provider") or "")]
    dim.add("没有来源不明的外部模型", not unknown, 0.15, "%d 个" % len(unknown))
    hdri = Path(__file__).resolve().parents[1] / "assets" / "hdri"
    dim.add("内置 HDRI 可复现", hdri.is_dir() and any(hdri.glob("*.hdr")), 0.15)
    if stale:
        blockers.append({"code": "STALE_STEPS", "message": "第 %s 步已过期，交付前必须重跑"
                         % "、".join(str(x) for x in stale)})
    if unknown:
        warnings.append({"code": "LICENCE_UNKNOWN", "message": "%d 个云端导入模型的商用条款需自行确认" % len(unknown)})


def _catalog_cc0_summary(project) -> list[dict]:
    """Read real license metadata from catalog / species assets used by the project."""
    out: list[dict] = []
    try:
        from . import asset_catalog, asset_presets
    except Exception:
        return out
    seen_providers: dict[str, tuple[str, int]] = {}
    # Catalog items referenced in parts or catalog_report
    cat_ids: set[str] = set()
    for p in project.data.get("parts") or []:
        if p.get("catalog_id"):
            cat_ids.add(str(p["catalog_id"]))
    for m in project.data.get("models") or []:
        if m.get("catalog_id"):
            cat_ids.add(str(m["catalog_id"]))
    for aid in sorted(cat_ids):
        hit = asset_catalog.lookup(aid)
        meta = (hit or {}).get("meta") or {}
        lic = str(meta.get("license") or "")
        prov = str(meta.get("provider") or meta.get("generator") or "")
        if lic:
            key = f"{prov or 'catalog'}|{lic}"
            prev_lic, cnt = seen_providers.get(key, (lic, 0))
            seen_providers[key] = (prev_lic, cnt + 1)
    for sp in asset_presets.names():
        hit = asset_presets.lookup(sp)
        meta = (hit or {}).get("meta") or {}
        if meta.get("provider") == "polyhaven" and meta.get("license"):
            key = f"polyhaven-species|{meta['license']}"
            prev_lic, cnt = seen_providers.get(key, (str(meta["license"]), 0))
            seen_providers[key] = (prev_lic, cnt + 1)
    for key, (lic, cnt) in sorted(seen_providers.items()):
        prov = key.split("|", 1)[0]
        is_cc0 = "cc0" in lic.lower() or lic.lower() == "project" or "mit" in lic.lower()
        out.append({
            "asset": f"复用资产库（{prov} · {cnt} 项）",
            "source": prov,
            "license": lic,
            "commercial": is_cc0,
            "note": "直接读取资产 meta.json 授权信息。" if is_cc0 else "请复核资产授权条款。",
        })
    return out


# ----------------------------------------------------------------- licences
def build_licenses(project) -> dict:
    entries = [
        {"asset": "程序化建筑 / 街具 / 地形几何", "source": "SceneForge 本地生成",
         "license": "归工程作者所有", "commercial": True},
        {"asset": "PBR 材质贴图", "source": "assets/textures/pbr", "license": "CC0",
         "commercial": True},
        {"asset": "HDRI 环境光", "source": "Poly Haven", "license": "CC0",
         "commercial": True},
        {"asset": "场景图（ComfyUI）", "source": "Stable Diffusion XL",
         "license": "CreativeML OpenRAIL-M", "commercial": True,
         "note": "商用需遵守模型附带的 OpenRAIL-M 使用限制；生成图不含第三方版权素材。"},
        {"asset": "AI 3D 模型（本地 Hunyuan3D）", "source": "Tencent Hunyuan3D 2.1",
         "license": "Tencent Hunyuan3D 模型许可", "commercial": True,
         "note": "按混元 3D 模型许可使用；分发模型文件前请复核当期条款。"},
        {"asset": "AI 3D 模型（本地 TRELLIS.2）", "source": "microsoft/TRELLIS.2-4B (ComfyUI 重打包 int8)",
         "license": "MIT", "commercial": True,
         "note": "含 DINOv3 图像编码器与 BiRefNet 抠图模型；分发权重前请分别复核其当期条款。形状与 PBR 贴图由同一模型烘焙，非参考照片投影。"},
    ]
    entries.extend(_catalog_cc0_summary(project))
    # Only external/unverified imports belong here: local TRELLIS/Hunyuan/procedural
    # meshes also carry source=="imported" from Blender's raw_path loader.
    known_local = {"trellis", "hunyuan", "procedural", "library", "catalog", "polyhaven", "grab3d", "blender-procedural"}
    cc0_imported = []
    unknown_imported = []
    for m in (project.data.get("models") or []):
        if str(m.get("source") or "") != "imported":
            continue
        prov = str(m.get("provider") or "").lower()
        lic = str(m.get("license") or "").lower()
        if prov in known_local:
            if prov in ("polyhaven", "grab3d") or "cc0" in lic:
                cc0_imported.append(m)
            continue
        if "cc0" in lic:
            cc0_imported.append(m)
        else:
            unknown_imported.append(m)
    if cc0_imported:
        entries.append({
            "asset": "CC0 外部导入模型（%d 个）" % len(cc0_imported),
            "source": "、".join(sorted({str(m.get("provider") or "CC0") for m in cc0_imported})),
            "license": "CC0-1.0", "commercial": True,
            "note": "CC0 公共领域奉献，可商用且免署名（不含商标与肖像权）。",
        })
    if unknown_imported:
        entries.append({
            "asset": "云端/外部导入模型（%d 个）" % len(unknown_imported),
            "source": "、".join(sorted({str(m.get("provider") or "外部") for m in unknown_imported})),
            "license": "未知，需人工确认", "commercial": False,
            "note": "这些模型来自第三方服务或手工导入，SceneForge 无法代为保证商用授权。",
        })
    return {
        "generated_at": time.time(),
        "commercial_note": "程序化几何与本地生成的贴图可自由商用；AI 生成内容与第三方模型的授权请按对应条款复核。",
        "entries": entries,
    }


# --------------------------------------------------------------------- main
def run(project, settings: dict | None = None) -> dict:
    manifest = _manifest(project)
    integrated = project.data.get("integrated") or {}
    glb_path = project.abs(integrated.get("glb") or "")
    glb = glb_stats(glb_path)

    # Build and attach licences BEFORE _delivery() checks project.data["licenses"]
    # so the very first audit run does not falsely lose 3 points.
    licenses = build_licenses(project)
    project.data["licenses"] = licenses

    blockers: list[dict] = []
    warnings: list[dict] = []
    dims = {key: _Dim(key, label, weight) for key, label, weight in DIMENSIONS}

    _complete(project, manifest, dims["complete"], blockers)
    _scale(project, manifest, dims["scale"], warnings)
    _geometry(project, manifest, dims["geometry"], warnings, blockers)
    _material(project, manifest, glb, dims["material"], warnings)
    _lighting(project, manifest, dims["lighting"], warnings)
    _engine(project, dims["engine"], blockers, warnings)
    _performance(project, manifest, glb, dims["performance"], warnings)
    _delivery(project, dims["delivery"], warnings, blockers)

    points = sum(d.score() * d.weight for d in dims.values())
    score = round(points, 1)
    grade = next(name for cut, name in GRADE_CUTS if score >= cut)
    if blockers and grade in ("A", "B"):
        grade = "C"
    commercial = not blockers and score >= 75

    objects = manifest.get("objects") or []
    stats = {
        "objects": len(objects),
        "faces": sum(int(o.get("faces") or 0) for o in objects),
        "materials": len({m for o in objects for m in (o.get("materials") or [])}),
        "glb_mb": round(glb.get("size", 0) / (1024 * 1024), 1),
        "uv_ratio": round(glb.get("uv", 0) / max(1, glb.get("primitives", 0)), 2),
        "texture_sets": len(_texture_sets(project)),
        "missing": len(manifest.get("missing") or []),
        "models": len(project.data.get("models") or []),
        "parts": len(project.data.get("parts") or []),
    }

    actions = _actions(score, dims, blockers, warnings, project)
    report = {
        "generated_at": time.time(),
        "score": score,
        "grade": grade,
        "commercial_ready": commercial,
        "blockers": blockers,
        "warnings": warnings,
        "dimensions": [d.as_dict() for d in dims.values()],
        "stats": stats,
        "actions": actions,
    }
    project.data["audit"] = {
        "score": score, "grade": grade, "commercial_ready": commercial,
        "blockers": len(blockers), "warnings": len(warnings),
        "updated_at": time.time(),
        "report": "integrated/delivery_report.md",
        "dimensions": [{"label": d.label, "points": round(d.score() * d.weight, 1),
                        "weight": d.weight} for d in dims.values()],
        "actions": actions,
        "blocker_list": [b["message"] for b in blockers[:4]],
    }
    _write(project, report, licenses)
    project.save()
    return report


def _actions(score, dims, blockers, warnings, project) -> list[str]:
    if blockers:
        return [b["message"] for b in blockers[:5]]
    ranked = sorted(dims.values(), key=lambda d: d.score())
    out = []
    for dim in ranked:
        if dim.score() >= 0.85:
            continue
        failed = [c for c in dim.checks if not c["ok"]]
        for check in failed[:2]:
            hint = check["detail"]
            out.append(f"{dim.label}：{check['name']} 未达标" + (f"（{hint}）" if hint else ""))
        if len(out) >= 5:
            break
    if not out:
        out = ["所有检查项通过，可以交付；建议再跑一次第 6 步在 GUI 里确认画面。"]
    return out[:5]


def _write(project, report: dict, licenses: dict) -> None:
    folder = project.dir("integrated")
    (folder / "delivery_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    (folder / "licenses.json").write_text(
        json.dumps(licenses, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        "# 交付体检报告",
        "",
        f"- 资产质量：**{report['score']} / 100**（{report['grade']} 级，"
        f"{'含阻断项' if report['blockers'] else '无阻断项'}）",
        f"- 交付状态：**{'通过' if report['commercial_ready'] else '未通过'}**",
        f"- 阻断项：{len(report['blockers'])} · 提示项：{len(report['warnings'])}",
        f"- 生成时间：{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(report['generated_at']))}",
        "",
        "## 分项",
        "",
        "| 维度 | 得分 | 满分 | 说明 |",
        "| --- | --- | --- | --- |",
    ]
    for dim in report["dimensions"]:
        failed = [c["name"] for c in dim["checks"] if not c["ok"]]
        lines.append("| %s | %.1f | %d | %s |" % (
            dim["label"], dim["points"], dim["weight"],
            "通过" if not failed else "缺：" + "、".join(failed[:3])))
    if report["blockers"]:
        lines += ["", "## 阻断项（必须先修）", ""]
        lines += [f"- **{b['code']}** {b['message']}" for b in report["blockers"]]
    if report["warnings"]:
        lines += ["", "## 提示项", ""]
        lines += [f"- **{w['code']}** {w['message']}" for w in report["warnings"]]
    lines += ["", "## 下一步", ""]
    lines += [f"{i + 1}. {a}" for i, a in enumerate(report["actions"])]
    lines += ["", "## 资产许可", "", "| 资产 | 来源 | 许可 | 可商用 |", "| --- | --- | --- | --- |"]
    for entry in licenses["entries"]:
        lines.append("| %s | %s | %s | %s |" % (
            entry["asset"], entry["source"], entry["license"], "是" if entry.get("commercial") else "待确认"))
    lines += ["", "> " + licenses["commercial_note"], ""]
    (folder / "delivery_report.md").write_text("\n".join(lines), encoding="utf-8")
