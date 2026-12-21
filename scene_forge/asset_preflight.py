"""Pre-flight every model a scene project needs, before any GPU time is spent.

Before integration the project can fill a slot in several ways:

  ground    a ``plane`` primitive; the terrain shader covers it, no mesh needed
  exact     structural geometry built parametrically (walls, roofs, chimneys)
  species   a grove / scree instanced from the shared species library
  catalog   a single prop swapped in from the reusable catalog library
  generated an already finished or imported project mesh
  generate  nothing reusable exists, so the configured provider must build it

The preflight distinguishes GPU work from procedural builds, cloud requests
and local reuse. It does not start providers or generate references.

Usage::

    py -3.12 -m scene_forge.asset_preflight --project p20261127-nvgjoh
    py -3.12 -m scene_forge.asset_preflight --all
    py -3.12 -m scene_forge.asset_preflight --all --strict   # exit 1 on gaps
    py -3.12 -m scene_forge.asset_preflight --all --json preflight.json
    py -3.12 -m scene_forge.asset_preflight --all --build    # fill cheap gaps
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from . import asset_catalog as catalog
from . import asset_presets as presets
from . import catalog_inject
from . import config
from . import library
from . import pipeline
from . import planner
from . import scatter
from .providers import modelgen
from .store import Project

# statuses that mean the scene would be built with the wrong or a missing mesh
# "to-build" counts too: until the mesh exists on disk, the slot has no model
# at all, and shipping it would mean either a placeholder or a hole in the scene
FAIL_STATUS = {"missing", "substitute", "to-build", "fallback"}
# statuses worth a human look but not a hard stop
WARN_STATUS = {"weak", "conflict"}
# align with catalog_inject.MIN_MATCH_SCORE
MIN_SCORE = catalog.MIN_MATCH_SCORE


def _shape(obj: dict) -> list[float]:
    size = obj.get("size") or [0, 0, 0]
    try:
        out = [float(v) for v in size[:3]]
    except (TypeError, ValueError):
        return [0.0, 0.0, 0.0]
    return out + [0.0] * (3 - len(out))


def _provider_ready(settings: dict, provider: str) -> tuple[bool, str]:
    """Would the configured provider actually run, or fall back to procedural?"""
    if not provider or provider in ("procedural", "none", "heuristic"):
        return True, "本地精确建模，不依赖 AI"
    try:
        mode = str((settings.get("env") or {}).get("comfy_mode") or "on-demand").lower()
        if provider == "trellis" and mode != "never":
            # Validate weights and workflow, without probing a sleeping service.
            installed, why = modelgen.trellis_installed(settings)
            return installed, "权重和工作流已安装，生成时将检查或启动 ComfyUI" if installed else why
        return modelgen.provider_ready(settings, provider)
    except Exception as exc:  # noqa: BLE001 - a broken check must not hide gaps
        return False, "无法检查：%s" % str(exc)[:80]


# objects the hero mesh already bakes; step 5 drops these before integration
HERO_REDUNDANT = ("烟囱", "chimney", "屋顶", "roof", "墙体", "主体", "门廊")


def _resolve_species(obj: dict, item: dict, ctx: dict) -> dict:
    kind = scatter.prototype_for(obj)
    plan = scatter.plan(obj, avoid=ctx.get("shells"))
    wanted = set(plan["species"]) or {scatter.primary_species(item["label"], kind)}
    if ctx.get("prototypes_attached"):
        paths = obj.get("prototypes") or {}
    else:
        paths = presets.available(kind)
    default = paths.get("default") or obj.get("prototype")
    rock_fallback = paths.get("boulder") if kind == "rock" else None

    def _resolved_species_path(name: str):
        return paths.get(name) or (rock_fallback if name in ("slab", "pebble") else None) or default

    missing = sorted(name for name in wanted
                     if not _resolved_species_path(name)
                     or not Path(_resolved_species_path(name)).is_file())
    first = (missing or sorted(wanted))[0]
    item.update(mode="species", asset=f"{kind}/{first}", missing_species=missing)
    if missing:
        item.update(status="substitute" if paths else "missing",
                    detail=f"缺少 {', '.join(missing)}，对应实例将回退到程序化几何")
    else:
        used_names = sorted({
            name if paths.get(name) else ("boulder" if (kind == "rock" and name in ("slab", "pebble") and rock_fallback) else name)
            for name in wanted
        })
        item.update(status="ready", detail=f"{plan['count']} 个实例使用已有原型 {', '.join(used_names)}")
    return item


def _cached_model(obj: dict, ctx: dict, cfg: dict, part: bool) -> str:
    """Use the same generation key as the provider. Never create a crop to check it."""
    project = ctx["project"]
    data = project.data
    bound = ctx["references"].get(str(obj.get("id")))
    if (not part and not bound and cfg.get("reference_mode", "crop") == "crop"
            and (data.get("selected_image") or {}).get("file")):
        # Step 3 might choose an image crop as part of the key. Treat its cost
        # as an upper bound until that crop is known.
        return ""
    make_spec = pipeline._part_spec if part else pipeline._model_spec
    spec = make_spec(obj, data.get("layout") or {}, cfg)
    if cfg.get("seed") is not None:
        spec["seed"] = int(cfg["seed"])
    if bound:
        spec["ref_image"] = pipeline._reference_path(project, bound)
    kind = "part" if part else "model"
    options = pipeline._generation_options(cfg, 2500 if part else 4000, ctx["force"] and not part)
    key = modelgen.asset_key(ctx["settings"], cfg["provider"], spec, kind, **options)
    return key if key and library.lookup(ctx["settings"], kind, key) else ""


def _resolve_build(obj: dict, item: dict, ctx: dict, *, part: bool = False) -> dict:
    """Use the same top-three catalog search and skips as Steps 3 and 4."""
    cfg = ctx.get("cfg4" if part else "cfg3") or {}
    dedicated = str(obj.get("id")) in ctx.get("references", {})
    allow_catalog = (pipeline._flag(cfg, "use_catalog") and not dedicated
                     and (part or not ctx.get("force_ai")))
    if allow_catalog:
        attach = catalog_inject.attach_parts if part else catalog_inject.attach_objects
        _, matches = attach([obj])
        if matches:
            match = matches[0]
            item.update(mode="catalog", status="ready", asset=match["asset"],
                        score=match["score"], detail=f"复用通用库 {match['asset']}（{match['score']} 分）")
            return item
    provider = str(cfg.get("provider") or "procedural")
    ai = provider in ("trellis", "hunyuan", "tripo")
    if ai and ctx.get("project") and not modelgen.is_flat_asset(obj):
        try:
            key = _cached_model(obj, ctx, cfg, part)
        except (ValueError, OSError) as exc:
            item.update(mode="build" if part else "generate", status="missing", detail=str(exc)[:120])
            return item
        if key:
            item.update(mode="library", status="ready", asset=key, detail="命中跨工程模型缓存")
            return item
    item.update(mode="build" if part else "generate", status="to-build",
                build_provider=provider, detail=f"待第 {4 if part else 3} 步建模（{provider}）")
    if dedicated:
        item["detail"] += "，已绑定专属参考，跳过通用库"
    elif allow_catalog:
        # Keep the first *missing* mesh visible to the cheap --build path.
        keys = ("name", "label") if part else ("label", "name")
        hits = catalog.match_scored(" ".join(str(obj.get(k) or "") for k in keys).strip(), limit=1)
        if hits and hits[0][0] >= MIN_SCORE and not catalog.lookup(hits[0][1]["id"]):
            item.update(mode="catalog", status="missing", asset=hits[0][1]["id"], score=hits[0][0])
            item["detail"] += f"，库中 {item['asset']} 缺失或过小"
    if ai and modelgen.is_flat_asset(obj):
        item["build_provider"] = ""
        if item["status"] == "to-build":
            item["status"] = "fallback"
        item["detail"] += ("，薄片不适合图生 3D，严格模式会阻断，请改用精确建模"
                           if pipeline._flag(cfg, "strict_assets") else "，薄片将回退到程序化建模")
    return item


def resolve(obj: dict, ctx: dict | None = None) -> dict:
    """Classify one layout object and verify its mesh exists."""
    ctx = ctx or {}
    label = str(obj.get("label") or obj.get("name") or "")
    prim = str(obj.get("prim") or "").lower()
    item = {"id": obj.get("id"), "label": label, "prim": prim,
            "size": _shape(obj), "asset": "", "score": 0, "status": "ready"}
    if (ctx.get("hero_on") and str(obj.get("id")) in ctx.get("generated", {})
            and any(w in label.lower() for w in HERO_REDUNDANT)):
        item.update(mode="hero", detail="hero 主体已烘焙该构件，step 5 会丢弃重复模型")
    elif ctx.get("shells") and pipeline._is_shell_object(obj, ctx["shells"]):
        item.update(mode="exact", detail="参数化建筑外壳已覆盖该对象")
    elif prim == "plane":
        item.update(mode="ground", detail="地面/路面由地形着色覆盖")
    elif scatter.is_aggregate(obj):
        return _resolve_species(obj, item, ctx)
    elif str(obj.get("id")) in ctx.get("generated", {}):
        item.update(mode="generated", detail="本项目已有模型，无需重跑")
    elif not pipeline._use_ai_model(obj) or (pipeline._is_structural(obj) and not ctx.get("force_ai")):
        item.update(mode="exact", detail="原生几何或结构件，使用程序化建模")
    else:
        return _resolve_build(obj, item, ctx)
    return item


def _roi_summary(rows: list[dict], parts: list[dict], hero_provider: str) -> dict:
    providers = [row.get("build_provider") for row in rows + parts] + [hero_provider]
    local = sum(provider in ("trellis", "hunyuan") for provider in providers)
    cloud = providers.count("tripo")
    advice = "先复用已有模型或用程序化建模。只对近景清晰可见、代码难以表现的细节单独尝试高精生成。"
    if any(row["status"] in FAIL_STATUS for row in rows + parts):
        advice += "请先核对待建和缺失项。"
    return {
        "instant_slots": sum(row["status"] == "ready" for row in rows + parts),
        "gpu_generate_slots": local,
        "cloud_generate_slots": cloud,
        "hero_provider": hero_provider,
        "estimated_gpu_minutes_8gb": f"约 {local * 5}-{local * 20} 分钟" if local else "0 分钟",
        "estimate_scope": "按第 3、4 步设置估算图生 3D 任务量。自动裁图和主建筑可能另命中缓存，未计启动、出图、渲染与重试。",
        "advice": advice,
    }


def _project_bounds(layout: dict, rows: list[dict]) -> None:
    """Only a locked camera survives Blender's auto-framing. Do not infer occlusion."""
    camera = layout.get("camera") or {}
    if not (camera.get("lock") and camera.get("position") and camera.get("look_at")):
        return
    # sf_core integrates at 1920 × 1080 with horizontal FOV, default 52°.
    camera = {**camera, "fov": camera.get("fov") or 52}
    try:
        projections = planner.project_objects({**layout, "camera": camera}, 1920, 1080)
    except (IndexError, ValueError, TypeError, OverflowError):
        return
    for row in rows:
        projection = projections.get(str(row["id"]))
        if projection:
            row["projected_bbox_pct"] = round(100 * projection["coverage"], 1)
        elif row.get("build_provider"):
            row["detail"] += "。主镜头未得到可用近景投影，建议先看白模再决定是否精建"


def scan(project_dir: Path, settings: dict, params: dict | None = None) -> dict:
    """Estimate a Step 3 selection plus planned parts, without changing the project."""
    data = json.loads((project_dir / "project.json").read_text(encoding="utf-8"))
    params = params or {}
    only = set(params.get("model_ids") or [])
    if "model_ids" in params and not only:
        raise ValueError("model_ids 不能为空，处理全部对象时请省略该字段")
    force = pipeline._flag(params, "force", False)
    force_ai = pipeline._flag(params, "force_ai", False)
    cfg3 = pipeline.step_cfg(settings, 3, params)
    provider = str(cfg3.get("provider") or "procedural")
    target_faces = (data.get("brief_spec") or {}).get("target_faces")
    if not params.get("faces") and target_faces:
        cfg3["faces"] = int(target_faces)
    cfg4 = pipeline.step_cfg(settings, 4, {"provider": params.get("part_provider")})
    cfg5 = pipeline.step_cfg(settings, 5)
    layout = data.get("layout") or {}
    shells = layout.get("shells") or ([layout["shell"]] if layout.get("shell") else [])
    project = Project(project_dir, data)
    objects = layout.get("objects") or []
    unknown = only - {obj.get("id") for obj in objects} - {"hero"}
    if unknown:
        raise ValueError(f"布局中找不到模型 {', '.join(sorted(unknown))}")
    objects = pipeline._objects_with_prototypes(
        project, [obj for obj in objects if not only or obj.get("id") in only],
        use_library=pipeline._flag(cfg5, "use_species_library"))
    refs = pipeline._bound_references(data)
    models = {str(m.get("id")): m for m in data.get("models") or []}
    generated = set()
    for obj in objects:
        oid = str(obj.get("id"))
        ref_id = refs.get(oid, {}).get("id", "")
        if (not force and not only and not force_ai and oid in models
                and pipeline._model_current(project_dir, models[oid], obj, ref_id, provider)):
            generated.add(oid)
    hero = data.get("hero") or {}
    selected = data.get("selected_image") or {}
    hero_done = (not force and pipeline._asset_current(project_dir, hero, refs.get("hero", {}).get("id", ""))
                 and ("hero" in refs or hero.get("selected_id", selected.get("id")) == selected.get("id")))
    ctx = {"hero_on": hero_done and pipeline._flag(cfg5, "hero_replace_shell"),
           "generated": generated, "shells": shells, "references": refs,
           "project": project, "settings": settings, "force_ai": force_ai, "force": force,
           "cfg3": cfg3, "cfg4": cfg4, "prototypes_attached": True}
    rows = [resolve(o, ctx) for o in objects]
    _project_bounds(layout, rows)
    parts = []
    for p in data.get("parts") or []:
        row = {"id": p.get("id"), "label": str(p.get("name") or p.get("label") or ""), "asset": ""}
        ref_id = refs.get(str(p.get("id")), {}).get("id", "")
        if p.get("status") == "done" and pipeline._asset_current(project_dir, p, ref_id, cfg4.get("provider", "")):
            row.update(mode="generated", status="ready", detail="零件已落盘")
        else:
            _resolve_build(p, row, ctx, part=True)
        parts.append(row)

    hero_provider = ""
    requested_hero = params.get("hero") is True or "hero" in only
    hero_issue = ""
    if (not hero_done and pipeline._flag(cfg3, "hero") and (not only or "hero" in only)
            and (provider in ("trellis", "hunyuan", "tripo") or requested_hero)):
        ref = refs.get("hero") or selected
        if shells and any((project_dir / str(ref.get(key) or "")).is_file() for key in ("file", "bound_ref")):
            hero_provider = "trellis" if provider == "procedural" else provider
        elif requested_hero:
            hero_issue = "生成主建筑需要建筑外壳与有效的主参考图或专属参考图"

    # Probe at most once per required provider. An entirely cached or native
    # scene should not wait for a network timeout or wake a service.
    required = {row.get("build_provider") for row in rows + parts} | {hero_provider}
    checks = {key: _provider_ready(settings, key) for key in required if key}
    if requested_hero and hero_provider and not checks[hero_provider][0]:
        hero_issue = checks[hero_provider][1]
    counts = {}
    for row in rows + parts:
        ready, why = checks.get(row.get("build_provider"), (True, ""))
        if not ready:
            if row["status"] == "to-build":
                row["status"] = "fallback"
            row["detail"] += f"，生成服务不可用（{why[:80]}）"
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    if hero_issue:
        counts["missing"] = counts.get("missing", 0) + 1
    ready, why = checks.get(provider, (None, "本次无需调用，未探测"))
    return {
        "project": project_dir.name,
        "objects": len(rows),
        "parts_count": len(parts),
        "provider": provider,
        "part_provider": cfg4.get("provider") or "procedural",
        "provider_ready": ready,
        "provider_detail": why,
        "hero_issue": hero_issue,
        "projection_note": "projected_bbox_pct 为锁定主镜头下包围框投影占比，未扣除遮挡和画外部分。仅供评估精建优先级。",
        "counts": counts,
        "blocking": sum(n for status, n in counts.items() if status in FAIL_STATUS),
        "rows": rows,
        "parts": parts,
        "roi_summary": _roi_summary(rows, parts, hero_provider),
    }


def _print_report(report: dict) -> None:
    print("=" * 78)
    print("项目 %s · %d 个物件 · 生成服务 %s%s" % (
        report["project"], report["objects"], report["provider"],
        {None: "（无需探测）", False: "（不可用）"}.get(report["provider_ready"], "")))
    print("-" * 78)
    marks = {"ready": "OK  ", "exact": "OK  ", "ground": "OK  ", "hero": "OK  ",
             "generated": "OK  ", "to-build": "BUILD", "weak": "WARN",
             "conflict": "WARN", "missing": "FAIL", "substitute": "FAIL",
             "fallback": "FAIL"}
    for row in report["rows"] + report["parts"]:
        print("%s %-8s %-18s %-16s %s" % (
            marks.get(row["status"], "?   "), row["mode"], row["label"][:18],
            row["asset"] or "-", row["detail"]))
    if report["hero_issue"]:
        print("FAIL hero", report["hero_issue"])
    print("-" * 78)
    print("汇总：%s" % "，".join("%s %d" % (k, v) for k, v in sorted(report["counts"].items())))
    if report["blocking"]:
        todo = report["counts"].get("to-build", 0)
        print("阻塞项 %d：%s这些槽位还不能确定拿到正确模型。" % (
            report["blocking"],
            ("其中 %d 项待建，" % todo) if todo else ""))
    else:
        print("全部槽位都有确定的本地来源，不会静默降级。")


def _build_gaps(reports: list[dict], settings: dict) -> int:
    """Fill the cheap gaps: missing species and already-sourced catalog meshes.

    AI entries are deliberately not generated here - that is the expensive path
    and belongs to an explicit ``prebuild``/``catalog_gen`` run.
    """
    from .asset_fetch import SPECIES_SOURCES
    species = {name for rep in reports for r in rep["rows"]
               if r["mode"] == "species" and r["status"] in ("missing", "substitute")
               for name in (r.get("missing_species") or [r["asset"].split("/", 1)[1]])}
    if species - SPECIES_SOURCES.keys():
        print("未自动启动 AI 生成，以下物种没有内置下载来源：%s" %
              ", ".join(sorted(species - SPECIES_SOURCES.keys())))
    use_species = pipeline._flag(pipeline.step_cfg(settings, 5), "use_species_library")
    downloadable = sorted(species & SPECIES_SOURCES.keys()) if use_species else []
    fetched_ph, fetched_g3, built, skipped = [], [], [], []
    ph_set, g3_set = polyhaven_sources(), grab3d_sources()
    missing_ids = {row["asset"] for rep in reports for row in rep["rows"] + rep.get("parts", [])
                   if row["mode"] == "catalog" and row["status"] == "missing"}
    for aid in sorted(missing_ids):
        if aid in ph_set:
            fetched_ph.append(aid)
        elif aid in g3_set:
            fetched_g3.append(aid)
        elif aid in nature_builders():
            built.append(aid)
        else:
            skipped.append(aid)

    py = sys.executable or "py"
    if downloadable:
        print("补齐物种（Poly Haven）：%s" % ", ".join(downloadable))
        subprocess.run([py, "-m", "scene_forge.asset_fetch", "--species", ",".join(downloadable)],
                       cwd=str(config.APP_ROOT), check=False)
    if fetched_ph:
        print("补齐通用资产（Poly Haven）：%s" % ", ".join(fetched_ph))
        subprocess.run([py, "-m", "scene_forge.asset_fetch", "--catalog", ",".join(fetched_ph)],
                       cwd=str(config.APP_ROOT), check=False)
    if fetched_g3:
        print("补齐通用资产（Grab3D）：%s" % ", ".join(fetched_g3))
        subprocess.run([py, "-m", "scene_forge.asset_fetch", "--grab3d", ",".join(fetched_g3)],
                       cwd=str(config.APP_ROOT), check=False)
    if built:
        print("补齐通用资产（程序化）：%s" % ", ".join(built))
        subprocess.run([py, "-m", "scene_forge.asset_build_nature", "--items", ",".join(built)],
                       cwd=str(config.APP_ROOT), check=False)
    if skipped:
        print("需人工选择来源（无内置映射）：%s" % ", ".join(sorted(set(skipped))))
    return len(downloadable) + len(fetched_ph) + len(fetched_g3) + len(built)


def polyhaven_sources() -> set[str]:
    try:
        from . import asset_fetch
        return set(asset_fetch.CATALOG_SOURCES)
    except Exception:  # noqa: BLE001
        return set()


def grab3d_sources() -> set[str]:
    try:
        from . import asset_fetch
        return set(asset_fetch.GRAB3D_SOURCES)
    except Exception:  # noqa: BLE001
        return set()


def catalog_only_sources() -> set[str]:
    return polyhaven_sources() | grab3d_sources()


def nature_builders() -> set[str]:
    try:
        from . import asset_build_nature
        return set(asset_build_nature.TARGETS)
    except Exception:  # noqa: BLE001
        return set()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="生成前核对每个物件用到的模型是否真的在本地")
    ap.add_argument("--project", default="", help="项目目录名或路径")
    ap.add_argument("--all", action="store_true", help="扫描 projects/ 下全部项目")
    ap.add_argument("--json", default="", help="把完整清单写到这个路径")
    ap.add_argument("--strict", action="store_true", help="有阻塞项时返回退出码 1")
    ap.add_argument("--build", action="store_true", help="仅下载或程序化补齐有映射的资产，不调用 AI")
    args = ap.parse_args(argv)

    settings = config.load_settings()
    root = Path((settings.get("env") or {}).get("projects_root") or config.APP_ROOT / "projects").expanduser()
    if args.all:
        dirs = sorted(p for p in root.glob("*") if (p / "project.json").is_file())
    elif args.project:
        p = Path(args.project)
        dirs = [p if p.is_dir() else root / args.project]
    else:
        ap.print_help()
        return 2

    dirs = [d for d in dirs if (d / "project.json").is_file()]
    if not dirs:
        print("没有找到可核对的 project.json", file=sys.stderr)
        return 2
    reports = [scan(d, settings) for d in dirs]
    if args.build:
        n = _build_gaps(reports, settings)
        if n:
            print("已尝试补齐 %d 项，正在重新核对。" % n)
            reports = [scan(d, settings) for d in dirs]
    for rep in reports:
        _print_report(rep)

    if args.json:
        Path(args.json).write_text(json.dumps(reports, ensure_ascii=False, indent=2),
                                   encoding="utf-8")
        print("清单已写入 %s" % args.json)

    bad = sum(rep["blocking"] for rep in reports)
    return 1 if (args.strict and bad) else 0


if __name__ == "__main__":
    raise SystemExit(main())
