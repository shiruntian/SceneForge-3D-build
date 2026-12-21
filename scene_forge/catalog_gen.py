"""Idle-time generator for the general asset catalog.

Two very different cost classes live here:

* ``material`` / ``decal`` / ``effect`` -> Pillow, ~0.1 s each
* ``procedural`` / ``modular``          -> one headless Blender batch, ~1 s each
* ``ai``                               -> TRELLIS.2, 5-20 min each, **GPU only**

``--all`` deliberately builds only the first two groups: they are seconds of
work and never touch the GPU, so they are safe to run while a scene build or
the species prebuild is in flight. AI entries are opt-in via ``--include-ai``
and are exactly what the weekly automation fills in when the machine is idle.

CLI::

    py -3.12 -m scene_forge.catalog_gen --all
    py -3.12 -m scene_forge.catalog_gen --all --include-ai
    py -3.12 -m scene_forge.catalog_gen --category 8
    py -3.12 -m scene_forge.catalog_gen --strategy modular --limit 10
    py -3.12 -m scene_forge.catalog_gen --dry-run
    py -3.12 -m scene_forge.catalog_gen --status
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

from . import asset_catalog as catalog
from . import asset_presets, catalog_textures, config
from .providers import modelgen

BUILD_DIR = config.APP_ROOT / "temp" / "catalog_build"
BLENDER_SCRIPT = config.BLENDER_SCRIPTS / "sf_proc_assets.py"
_FAST = tuple(catalog.IMAGE_STRATEGIES) + ("procedural", "modular")


def _log(msg: str) -> None:
    print("[catalog] " + str(msg), flush=True)


def _font(size: int):
    from PIL import ImageFont
    try:
        return ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", size)
    except Exception:
        return ImageFont.load_default()


def info_card(entry: dict, path: Path) -> str:
    """A labelled library card when no 3D render is available."""
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (512, 320), (30, 32, 36))
    d = ImageDraw.Draw(im)
    d.rectangle([18, 18, 494, 302], outline=(78, 84, 92), width=2)
    d.text((36, 38), entry["label"], fill=(238, 236, 230), font=_font(38))
    d.text((36, 96), entry["id"], fill=(126, 196, 214), font=_font(20))
    d.text((36, 136), "%s · %s" % (entry["category"], entry["group"]),
           fill=(168, 174, 182), font=_font(19))
    d.text((36, 176), "strategy: %s   material: %s" % (entry["strategy"], entry["material"]),
           fill=(168, 174, 182), font=_font(17))
    d.text((36, 210), "size: %.2f x %.2f x %.2f m" % tuple(entry["size"]),
           fill=(168, 174, 182), font=_font(17))
    d.text((36, 248), " · ".join(entry["tags"][:4]), fill=(120, 128, 138), font=_font(15))
    im.save(path, quality=88)
    return str(path)


# ---------------------------------------------------------------- 2D materials
def build_images(asset_ids: list[str], force: bool = False, log=_log) -> dict:
    return catalog_textures.render_batch(asset_ids=asset_ids, log=log, force=force)


# ------------------------------------------------------------- procedural mesh
def _texture_map() -> dict:
    """Map a material name to the 2D catalog texture its meshes should wear."""
    out = {}
    for key in ("wood_grain_mat", "brick_wall_mat", "metal_mat",
                "concrete_mat", "dirt_mat", "leaf_texture"):
        hit = catalog.lookup(key)
        if hit and hit.get("albedo"):
            out[key] = hit["albedo"]
    return out


def build_procedural(asset_ids: list[str], settings: dict,
                     force: bool = False, log=_log) -> dict:
    targets = [aid for aid in asset_ids
               if catalog.CATALOG[aid]["strategy"] in ("procedural", "modular")
               and (force or not catalog.lookup(aid))]
    if not targets:
        return {"built": [], "cached": [a for a in asset_ids], "failed": []}
    blender = Path(str(settings["env"].get("blender_exe") or ""))
    if not blender.is_file():
        return {"built": [], "cached": [],
                "failed": [{"id": "*", "error": "Blender 不可用：" + str(blender)}]}
    if not BLENDER_SCRIPT.is_file():
        return {"built": [], "cached": [],
                "failed": [{"id": "*", "error": "缺少 sf_proc_assets.py"}]}

    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    items = [{"id": aid, "shape": catalog.shape_for(aid),
              "material": catalog.CATALOG[aid]["material"],
              "size": catalog.CATALOG[aid]["size"],
              "label": catalog.CATALOG[aid]["label"]} for aid in targets]
    manifest = {"out_dir": str(BUILD_DIR), "textures": _texture_map(), "items": items}
    mf = BUILD_DIR / "manifest.json"
    mf.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    cmd = [str(blender), "-b", "--factory-startup", "--python", str(BLENDER_SCRIPT),
           "--", str(mf)]
    log("Blender 批量生成 %d 个程序化/模块化资产…" % len(targets))
    started = time.time()
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=3600,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out = (proc.stdout or "") + (proc.stderr or "")
        for line in out.splitlines():
            if "FAILED" in line or "summary:" in line or "Error" in line:
                log("  " + line[:180])
    except Exception as exc:  # noqa: BLE001
        return {"built": [], "cached": [],
                "failed": [{"id": "*", "error": "Blender 调用失败：" + str(exc)[:180]}]}

    result_path = BUILD_DIR / "_result.json"
    if not result_path.is_file():
        tail = out[-1500:] if "out" in locals() else ""
        return {"built": [], "cached": [],
                "failed": [{"id": "*", "error": "Blender 未产出结果；" + tail[-300:]}]}
    raw = json.loads(result_path.read_text(encoding="utf-8"))
    built, failed = [], []
    for row in raw.get("built", []):
        aid = row["id"]
        files = {"model": row["glb"]}
        card = info_card(catalog.CATALOG[aid], BUILD_DIR / (aid + "_card.jpg"))
        files["preview"] = card
        saved = catalog.store(aid, files, seconds=round(time.time() - started, 2),
                              generator="blender-4.2", notes=["info-card preview"])
        if saved:
            built.append(aid)
        else:
            failed.append({"id": aid, "error": "store 失败"})
    for row in raw.get("failed", []):
        failed.append(row)
    log("程序化资产：成功 %d · 失败 %d · %.1fs" % (len(built), len(failed), time.time() - started))
    return {"built": built, "cached": [], "failed": failed}


# -------------------------------------------------------------------- AI meshes
def build_ai_one(settings: dict, aid: str, force: bool = False, log=_log) -> dict:
    if not force and catalog.lookup(aid):
        return {"id": aid, "status": "cached"}
    e = catalog.CATALOG[aid]
    base = catalog.folder(aid)
    out_dir = base / "build"
    out_dir.mkdir(parents=True, exist_ok=True)
    spec = catalog.spec_for(aid)

    ref_path = out_dir / "ref.png"
    ref = modelgen.generate_reference(settings, spec, ref_path, log=log)
    if not ref.get("path") or not Path(str(ref["path"])).is_file():
        raise RuntimeError("参考图生成失败：" + aid)

    textures = str(config.APP_ROOT / "assets" / "textures" / "pbr")
    tune = dict(asset_presets.PREBUILD_TUNE)
    tune["faces"] = int(spec["faces"])
    started = time.time()
    result = modelgen.generate(
        settings, "trellis", spec, "model", out_dir, textures,
        int(spec["faces"]), True, False,
        log=log, overrides=tune, use_library=False, ref_image=str(ref_path),
    )
    if result.get("provider") != "trellis" or not result.get("glb"):
        raise RuntimeError("%s 未走 TRELLIS.2（provider=%s）" % (aid, result.get("provider")))
    files = {"model": result["glb"]}
    if result.get("preview"):
        files["preview"] = result["preview"]
    saved = catalog.store(aid, files, seconds=time.time() - started,
                          generator="trellis2", notes=result.get("notes") or [])
    if not saved:
        raise RuntimeError("生成结果未落盘：" + aid)
    return {"id": aid, "status": "built", "seconds": round(time.time() - started, 1)}


def build_ai(asset_ids: list[str], settings: dict, force: bool = False, log=_log) -> dict:
    from .providers import imagegen, resources
    targets = [aid for aid in asset_ids
               if catalog.CATALOG[aid]["strategy"] == "ai"
               and (force or not catalog.lookup(aid))]
    if not targets:
        return {"built": [], "cached": [a for a in asset_ids], "failed": []}
    try:
        resources.bring(settings, "comfy", log)
        ok, why = imagegen.ensure_comfy(settings, log, timeout=1200)
        if not ok:
            return {"built": [], "cached": [],
                    "failed": [{"id": "*", "error": "ComfyUI 未就绪：" + str(why)[:160]}]}
        imagegen.clear_queue(settings)
    except Exception as exc:  # noqa: BLE001
        log("ComfyUI 预热警告：" + str(exc)[:160])
    built, failed = [], []
    for aid in targets:
        log("=== AI %s (%s) ===" % (aid, catalog.CATALOG[aid]["label"]))
        try:
            built.append(build_ai_one(settings, aid, force, log))
        except Exception as exc:  # noqa: BLE001
            failed.append({"id": aid, "error": str(exc)[:220]})
            log("%s 失败：%s" % (aid, str(exc)[:180]))
    return {"built": built, "cached": [], "failed": failed}


# ---------------------------------------------------------------------- index
def write_index() -> Path:
    """Publish a browsable index of every catalog entry and its disk status."""
    rows = []
    for e in catalog.entries():
        hit = catalog.lookup(e["id"])
        rows.append({
            "id": e["id"], "cat": e["cat"], "category": e["category"],
            "group": e["group"], "label": e["label"], "name": e["name"],
            "strategy": e["strategy"], "kind": e["kind"],
            "material": e["material"], "size": e["size"], "tags": e["tags"],
            "priority": e["priority"], "ready": bool(hit),
            "path": str(catalog.folder(e["id"])),
        })
    payload = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "total": len(rows),
        "ready": sum(1 for r in rows if r["ready"]),
        "categories": catalog.CATEGORIES,
        "strategies": list(catalog.STRATEGIES),
        "entries": rows,
    }
    out = catalog.root() / "INDEX.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


# -------------------------------------------------------------------- selection
def select(category: int | None, strategy: str | None, limit: int | None,
           include_ai: bool, only_missing: bool = False) -> list[str]:
    ids = []
    for e in catalog.entries(cat=category, strategy=strategy):
        if not include_ai and e["strategy"] not in _FAST:
            continue
        if only_missing and catalog.lookup(e["id"]):
            continue
        ids.append(e["id"])
    return ids[:limit] if limit else ids


def run(settings: dict, category=None, strategy=None, limit=None,
        include_ai=False, force=False, ai_limit: int | None = None,
        log=_log) -> dict:
    ids = select(category, strategy, limit, include_ai, only_missing=not force)
    log("目标 %d 项（类别 %s / 策略 %s / AI %s / AI 限额 %s）" %
        (len(ids), category or "全部", strategy or "全部", include_ai, ai_limit or "不限"))
    out = {"selected": len(ids), "image": {}, "procedural": {}, "ai": {}}
    out["image"] = build_images([a for a in ids
                                 if catalog.CATALOG[a]["strategy"] in catalog.IMAGE_STRATEGIES],
                                force, log)
    out["procedural"] = build_procedural(ids, settings, force, log)
    if include_ai:
        ai_ids = [a for a in ids
                  if catalog.CATALOG[a]["strategy"] == "ai"
                  and (force or not catalog.lookup(a))]
        # Slice AFTER filtering out already-ready entries so recurring batches
        # actually make progress instead of re-picking the first N cached items.
        if ai_limit:
            ai_ids = ai_ids[:ai_limit]
        log("本轮待补 AI 资产 %d 项" % len(ai_ids))
        out["ai"] = build_ai(ai_ids, settings, force, log)
    stats = catalog.stats()
    log("资产库：%d/%d 就绪" % (stats["ready"], stats["total"]))
    out["stats"] = stats
    try:
        out["index"] = str(write_index())
    except Exception as exc:  # noqa: BLE001
        log("索引写入失败：" + str(exc)[:120])
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="通用可复用资产库离线生成")
    ap.add_argument("--all", action="store_true", help="生成全部非 AI 资产")
    ap.add_argument("--include-ai", action="store_true", help="同时生成 TRELLIS.2 资产（占用 GPU）")
    ap.add_argument("--category", type=int, default=0, help="只生成某一类（1-10）")
    ap.add_argument("--strategy", default="", help="只生成某策略")
    ap.add_argument("--limit", type=int, default=0, help="最多生成 N 项")
    ap.add_argument("--ai-limit", type=int, default=0,
                    help="每轮最多补 N 个 AI 资产（8GB 卡上单个需 5-20 分钟）")
    ap.add_argument("--force", action="store_true", help="已有条目也重新生成")
    ap.add_argument("--dry-run", action="store_true", help="只列出目标，不生成")
    ap.add_argument("--status", action="store_true", help="只打印资产库统计")
    args = ap.parse_args(argv)

    if args.status:
        print(json.dumps(catalog.stats(), ensure_ascii=False, indent=2))
        return 0
    if not args.all and not args.category and not args.strategy:
        ap.print_help()
        return 2
    ids = select(args.category or None, args.strategy or None,
                 args.limit or None, args.include_ai)
    if args.dry_run:
        print(json.dumps({"count": len(ids), "ids": ids[:200]}, ensure_ascii=False, indent=2))
        return 0
    settings = config.load_settings()
    out = run(settings, args.category or None, args.strategy or None,
              args.limit or None, args.include_ai, args.force,
              args.ai_limit or None)
    failed = sum(len(out[k].get("failed", [])) for k in ("image", "procedural", "ai"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
