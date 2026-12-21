"""Offline prebuild of reusable species assets.

Run this while the workstation is idle (or from a nightly automation)::

    py -3.12 -m scene_forge.prebuild --all
    py -3.12 -m scene_forge.prebuild --only cedar,fir
    py -3.12 -m scene_forge.prebuild --all --force     # regenerate everything

Every preset already on disk is skipped, so the command is safe to repeat and
resumes cleanly after a network error: one finished asset = one committed
entry. Once an entry exists, `pipeline.run_step5()` injects it into every
aggregate grove and `build_scatter_object()` instances it instead of drawing
procedural cones; the scene build never waits for the GPU for vegetation again.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from . import asset_presets as presets
from . import config
from .providers import modelgen


def _log(msg: str) -> None:
    print("[prebuild] " + str(msg), flush=True)


def prebuild_one(settings: dict, name: str, force: bool = False) -> dict:
    if not force and presets.lookup(name):
        return {"name": name, "status": "cached"}

    installed, why = modelgen.trellis_installed(settings)
    if not installed:
        raise RuntimeError(why)
    preset = presets.SPECIES_PRESETS[name]
    out_dir = presets.folder(name) / "build"
    out_dir.mkdir(parents=True, exist_ok=True)
    spec = presets.spec_for(name)

    # Pass this exact isolated reference through to the mesh job. A procedural
    # fallback cannot be published as a finished TRELLIS species.
    ref_path = out_dir.parent / "refs" / f"{name}_ref.png"
    ref_path.parent.mkdir(parents=True, exist_ok=True)
    ref = modelgen.generate_reference(settings, spec, ref_path, log=_log)
    if not ref.get("path") or not Path(str(ref["path"])).is_file():
        raise RuntimeError("参考图生成失败：" + name)

    textures = str(config.APP_ROOT / "assets" / "textures" / "pbr") if hasattr(config, "APP_ROOT") \
        else str(Path(__file__).resolve().parents[1] / "assets" / "textures" / "pbr")
    tune = dict(presets.PREBUILD_TUNE)
    tune["faces"] = int(preset["faces"])

    started = time.time()
    result = modelgen.generate(
        settings,
        "trellis",
        spec,
        "model",
        out_dir,
        textures,
        int(preset["faces"]),
        True,
        False,
        log=_log,
        overrides=tune,
        use_library=False,
        strict=True,
        ref_image=str(ref["path"]),
    )
    seconds = time.time() - started
    provider = result.get("provider")
    if provider != "trellis":
        raise RuntimeError(f"{name} 未走 TRELLIS.2（provider={provider}）："
                            + " / ".join(str(n) for n in (result.get("notes") or [])[:2]))
    saved = presets.store(name, result, seconds, str(ref_path))
    if not saved:
        raise RuntimeError(f"{name} 生成结果未落盘")
    _log(f"{name} 完成 · {seconds:.1f}s · {result.get('faces')} 面 · provider={provider}")
    return {"name": name, "status": "built", "seconds": round(seconds, 1),
            "faces": result.get("faces"), "provider": provider, "notes": result.get("notes") or []}


def prebuild(settings: dict, only: list[str] | None = None, force: bool = False,
             log=_log, *, limit: int = 0, dry_run: bool = False) -> dict:
    """Plan and run the same bounded queue. An empty selection never means all."""
    if limit < 0:
        raise ValueError("生成上限不能为负数")
    targets = [n for n in presets.names() if only is None or n in only]
    unknown = [n for n in (only or []) if n not in presets.SPECIES_PRESETS]
    if unknown:
        log("忽略未知树种：" + ", ".join(unknown))
    cached = [n for n in targets if not force and presets.lookup(n)]
    pending = [n for n in targets if n not in cached]
    if limit:
        pending = pending[:limit]
    if dry_run:
        return {"count": len(pending), "ids": pending, "cached": cached, "unknown": unknown}
    results = [{"name": name, "status": "cached"} for name in cached]
    for name in pending:
        log(f"=== {name} ({presets.SPECIES_PRESETS[name]['label']}) ===")
        try:
            results.append(prebuild_one(settings, name, force))
        except Exception as exc:  # noqa: BLE001 - one bad asset must not stop the queue
            log(f"{name} 失败：{str(exc)[:220]}")
            results.append({"name": name, "status": "failed", "error": str(exc)[:220]})
    built = [r for r in results if r.get("status") == "built"]
    failed = [r for r in results if r.get("status") == "failed"]
    stats = presets.stats()
    log(f"汇总：新增 {len(built)} · 已有 {sum(1 for r in results if r.get('status') == 'cached')}"
        f" · 失败 {len(failed)}；库内 {stats['ready']}/{stats['total']}")
    return {"results": results, "built": len(built), "failed": len(failed),
            "stats": stats}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="预生成可复用资产（树种库 + 通用资产库）")
    ap.add_argument("--all", action="store_true", help="用 TRELLIS.2 生成全部树种，或配合 --catalog 生成非 AI 通用资产")
    ap.add_argument("--only", help="用 TRELLIS.2 生成指定树种，逗号分隔，如 cedar,fir")
    ap.add_argument("--force", action="store_true", help="已有条目也重新生成")
    ap.add_argument("--status", action="store_true", help="只打印两个资产库的状态")
    # general catalog (10 families). --catalog switches this tool into that mode.
    ap.add_argument("--catalog", action="store_true", help="生成通用资产库（2D/程序化/模块化）")
    ap.add_argument("--include-ai", action="store_true", help="通用库也生成 TRELLIS.2 资产")
    ap.add_argument("--category", type=int, default=0, help="通用库：只生成第 N 类")
    ap.add_argument("--strategy", default="", help="通用库：只生成某策略")
    ap.add_argument("--limit", type=int, default=0, help="最多生成 N 项")
    ap.add_argument("--ai-limit", type=int, default=0, help="每轮最多补 N 个 AI 资产")
    ap.add_argument("--dry-run", action="store_true", help="只列出目标，不生成")
    args = ap.parse_args(argv)

    if args.status:
        from . import asset_catalog
        print(json.dumps({"species": presets.stats(),
                          "catalog": asset_catalog.stats()}, ensure_ascii=False, indent=2))
        return 0

    if args.limit < 0 or args.ai_limit < 0:
        ap.error("--limit 和 --ai-limit 不能为负数")
    catalog_mode = bool(args.catalog or args.category or args.strategy)
    if args.only is not None and (catalog_mode or args.all):
        ap.error("--only 只用于选择树种，不能与 --all 或通用库选项同时使用")
    if catalog_mode:
        from . import catalog_gen
        forwarded = []
        if args.catalog or args.all:
            forwarded.append("--all")
        if args.category:
            forwarded += ["--category", str(args.category)]
        if args.strategy:
            forwarded += ["--strategy", args.strategy]
        if args.limit:
            forwarded += ["--limit", str(args.limit)]
        if args.include_ai:
            forwarded.append("--include-ai")
        if args.ai_limit:
            forwarded += ["--ai-limit", str(args.ai_limit)]
        if args.force:
            forwarded.append("--force")
        if args.dry_run:
            forwarded.append("--dry-run")
        if not any(f in forwarded for f in ("--all", "--category", "--strategy")):
            ap.print_help()
            return 2
        return catalog_gen.main(forwarded)

    if not args.all and args.only is None:
        ap.print_help()
        return 2
    only = None if args.all else [x.strip() for x in args.only.split(",") if x.strip()]
    if only == []:
        ap.error("--only 至少需要一个树种名")
    limit = min((n for n in (args.limit, args.ai_limit) if n), default=0)
    if args.dry_run:
        plan = prebuild({}, only=only, force=args.force, limit=limit, dry_run=True, log=lambda _: None)
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        return 0
    out = prebuild(config.load_settings(), only=only, force=args.force, limit=limit)
    return 1 if out["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
