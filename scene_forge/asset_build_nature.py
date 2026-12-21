"""Fill natural-prop slots with modelled geometry when no CC0 scan exists.

`asset_fetch` handles everything Poly Haven actually publishes.  This module
covers the leftovers: moss carpet, icicles, mushrooms, ivy strands, submerged
weed and leaf litter are all geometric primitives once you stop looking for a
photogrammetry scan, and a real mesh scatters better than the alpha-card
"vegetation" that the download sites offer for these buckets.

Builders live in ``blender_scripts/sf_build_nature.py`` (one function per slot)
and reuse the same normalise + preview path as the imported assets, so the
catalogue sees no difference beyond the ``provider`` field in meta.json.

CLI::

    py -3.12 -m scene_forge.asset_build_nature --list
    py -3.12 -m scene_forge.asset_build_nature --items moss_patch,icicle
    py -3.12 -m scene_forge.asset_build_nature --items mushroom --force
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import asset_catalog
from . import config

WORK = config.APP_ROOT / "temp" / "build_nature"
SCRIPT = config.BLENDER_SCRIPTS / "sf_build_nature.py"

# catalog id -> triangle budget.  These are small dressing props: 20 k is
# already generous, and staying low keeps scatter instancing cheap.
TARGETS: dict[str, int] = {
    "moss_patch": 20000,
    "icicle": 6000,
    "mushroom": 20000,
    "vine": 20000,
    "waterweed": 20000,
    "fallen_leaves": 20000,
    "wallet": 8000,
}


def _log(msg: str) -> None:
    print("[build] " + str(msg), flush=True)


def build(asset_id: str, force: bool = False, log=_log) -> dict:
    entry = asset_catalog.CATALOG.get(asset_id)
    if not entry:
        raise KeyError("未知资产：" + asset_id)
    if not force and asset_catalog.lookup(asset_id):
        log(f"{asset_id}: 已存在，跳过（--force 可覆盖）")
        return {"name": asset_id, "status": "cached"}

    settings = config.load_settings()
    blender = Path(str(settings.get("env", {}).get("blender_exe") or ""))
    if not blender.is_file():
        raise RuntimeError("Blender 不可用：" + str(blender))
    if not SCRIPT.is_file():
        raise RuntimeError("缺少 sf_build_nature.py")

    out_dir = WORK / asset_id
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    report = out_dir / "_report.json"
    started = time.time()

    cmd = [
        str(blender), "-b", "--factory-startup", "--python", str(SCRIPT), "--",
        "--kind", asset_id,
        "--out", str(out_dir / "model.glb"),
        "--preview", str(out_dir / "preview.jpg"),
        "--report", str(report),
        "--faces", str(TARGETS.get(asset_id, 20000)),
        "--height", str(float(entry["size"][2])),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=900,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if not report.is_file():
        tail = ((proc.stdout or "") + (proc.stderr or ""))[-1200:]
        raise RuntimeError("Blender 未产出结果：" + tail)
    data = json.loads(report.read_text(encoding="utf-8"))
    if not data.get("ok"):
        raise RuntimeError(data.get("error") or "生成失败")

    base = asset_catalog.folder(asset_id)
    base.mkdir(parents=True, exist_ok=True)
    shutil.copy2(out_dir / "model.glb", base / "model.glb")
    if (out_dir / "preview.jpg").is_file():
        shutil.copy2(out_dir / "preview.jpg", base / "preview.jpg")

    meta = {
        "id": asset_id,
        "label": entry["label"],
        "cat": entry["cat"],
        "category": entry["category"],
        "group": entry["group"],
        "strategy": entry["strategy"],
        "kind": entry["kind"],
        "material": entry["material"],
        "size": entry["size"],
        "tags": entry["tags"],
        "priority": entry["priority"],
        "provider": "blender-procedural",
        "source": "generated",
        "license": "project",
        "faces": data.get("faces"),
        "faces_source": data.get("faces_before"),
        "verts": data.get("verts"),
        "height_m": data.get("height"),
        "footprint_m": data.get("footprint"),
        "notes": ["Blender 程序化建模（Poly Haven 无对应扫描件）；无外部授权"],
        "seconds": round(time.time() - started, 1),
        "stored_at": time.time(),
        "snap": False,
    }
    (base / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2),
                                    encoding="utf-8")
    try:
        from . import catalog_gen
        catalog_gen.write_index()
    except Exception:
        pass
    log(f"{asset_id}: 完成 · {meta['seconds']}s · {meta['faces']} 面 · "
        f"footprint {data.get('footprint')}")
    return {"name": asset_id, "status": "built", **meta}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="程序化生成 Poly Haven 没有的自然小件")
    ap.add_argument("--items", default="", help="逗号分隔的 catalog id")
    ap.add_argument("--force", action="store_true", help="覆盖已有条目")
    ap.add_argument("--list", action="store_true", help="打印支持列表")
    args = ap.parse_args(argv)

    if args.list:
        print(json.dumps({k: {"label": asset_catalog.CATALOG[k]["label"],
                              "faces": v}
                          for k, v in TARGETS.items()
                          if k in asset_catalog.CATALOG},
                         ensure_ascii=False, indent=2))
        return 0
    if not args.items:
        ap.print_help()
        return 2

    failed = 0
    for aid in [p.strip() for p in args.items.split(",") if p.strip()]:
        try:
            build(aid, args.force)
        except Exception as exc:  # noqa: BLE001 - one bad asset must not stop the rest
            failed += 1
            _log(f"{aid} 失败：{str(exc)[:300]}")
    cs = asset_catalog.stats()
    _log(f"通用库：{cs['ready']}/{cs['total']} 就绪")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
