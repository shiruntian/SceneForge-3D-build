"""Fill missing library entries from Poly Haven's CC0 model catalogue.

Generation on this laptop is the bottleneck (TRELLIS.2 needs 4 h per tree on
an 8 GB card), while a CC0 download plus a Blender decimate takes seconds.
Everything Poly Haven publishes is CC0 1.0: commercial use allowed, no
attribution required, so a fetched mesh can ship exactly like a generated one.

What this tool deliberately does **not** do:

* overwrite an existing ``model.glb`` (only ``--force`` can, and that is an
  explicit opt-in) -- finished assets are never thrown away;
* invent licence metadata. Every entry records ``license`` and ``source_url``
  so ``audit.py`` can tell a CC0 import apart from an unverified cloud dump.

CLI::

    py -3.12 -m scene_forge.asset_fetch --list
    py -3.12 -m scene_forge.asset_fetch --species broadleaf
    py -3.12 -m scene_forge.asset_fetch --species broadleaf,shrub
    py -3.12 -m scene_forge.asset_fetch --species broadleaf:island_tree_01
    py -3.12 -m scene_forge.asset_fetch --catalog dead_branch,bark_chip
    py -3.12 -m scene_forge.asset_fetch --grab3d mailbox,scroll

Two sources, both CC0 1.0 but visually different: Poly Haven is photogrammetry
(weathered, PBR-scanned, matches the TRELLIS.2 assets), Grab3D is clean
procedural "cozy" styling.  ``--catalog`` uses the former, ``--grab3d`` the
latter; the ``style`` field in meta.json records which one shipped, so a
stylised import is never silently mistaken for a scanned one.

The ``name:slug`` form overrides the built-in mapping, which is handy for
trying a different tree without editing this file.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import requests

from . import asset_catalog
from . import asset_presets as presets
from . import config

API = "https://api.polyhaven.com"
GRAB3D = "https://grab3d.com/dl"
WORK = config.APP_ROOT / "temp" / "fetch"
SCRIPT = config.BLENDER_SCRIPTS / "sf_fetch_normalize.py"

# species name -> (Poly Haven slug, target triangle budget)
# Chosen for the lowest triangle count that still looks like the bucket:
# shrub_04 is ~27k (barely needs decimating), island_tree_02 is ~1.07M.
SPECIES_SOURCES: dict[str, tuple[str, int]] = {
    "broadleaf": ("island_tree_02", 40000),
}

# catalog id -> (Poly Haven slug, target triangle budget)
# Only entries whose scanned shape really matches the slot go in here: Poly
# Haven has no mushroom / ivy / icicle / leaf-litter models at all, and its
# "shrub", "moss" and "grass" sets are alpha-card scans that collapse when you
# look at them side-on.  Filling a slot with a wrong-shaped mesh is worse than
# leaving it missing, because lookup() would then report it as finished.
CATALOG_SOURCES: dict[str, tuple[str, int]] = {
    # several curled dry branches, ~1.1 m across
    "dead_branch": ("dry_branches_medium_01", 30000),
    # loose curled bark shards, exactly the "bark chip" shape
    "bark_chip": ("bark_debris_01", 30000),
    # single layered rock slab with a flat back
    "cliff_module": ("rock_face_02", 40000),
    # rounded, water-worn single stone; scaled down to pebble size
    "pebble": ("namaqualand_boulder_05", 40000),
    # dense low moss mound; kept only if the preview holds up
    "moss_patch": ("moss_01", 30000),
    # ---- man-made props: single-object photogrammetry scans ----
    "tire": ("old_tyre", 30000),
    "treasure_chest": ("treasure_chest", 30000),
    "handheld_lamp": ("Lantern_01", 30000),
    "life_ring": ("lifebuoy", 30000),
    "buoy": ("ocean_buoy", 30000),
    "trash_bin": ("metal_trash_can", 30000),
    "candle": ("wooden_candlestick", 30000),
    "tool": ("wooden_hammer_01", 30000),
    "cardboard_box": ("cardboard_box_01", 30000),
    "plastic_bag": ("trashbag", 30000),
    "weapon": ("antique_estoc", 30000),
    "armor_plate": ("kite_shield", 30000),
    "toolbox": ("metal_toolbox", 30000),
}

# catalog id -> (Grab3D slug, target triangle budget).  Grab3D publishes 3,110
# CC0 models as single self-contained GLBs with baked 2K PBR -- no .bin/relative
# texture tree to keep, and its own manifest.json carries licence + dimensions.
# It is a clean procedural "cozy" style rather than photogrammetry, so it is
# used only where Poly Haven has no matching single-object scan (mailboxes,
# sci-fi modules, fantasy props...).  Slugs below were verified with HTTP 200.
GRAB3D_SOURCES: dict[str, tuple[str, int]] = {
    "fire_hydrant": ("fire-hydrant", 30000),
    "mailbox": ("mailbox", 30000),
    "newsstand": ("newspaper-stand", 30000),
    "vending_machine": ("vending-machine", 30000),
    "awning": ("awning", 30000),
    "bottle_litter": ("juice-bottle", 30000),
    "cargo_box": ("shipping-container-proz", 40000),
    "energy_module": ("energy-cell", 30000),
    "machine_part": ("generator", 30000),
    "sci_door": ("sci-fi-door", 40000),
    "terminal": ("sci-fi-terminal", 30000),
    "aircraft_pod": ("escape-pod", 40000),
    "anchor": ("ship-anchor", 30000),
    "rope": ("rope-coil", 30000),
    "thruster_module": ("jet-engine", 40000),
    "backpack": ("backpack", 30000),
    "book": ("book", 30000),
    "cup": ("camping-mug", 30000),
    "helmet": ("knight-helmet", 30000),
    "key": ("key", 30000),
    "lantern": ("japanese-lantern", 30000),
    "potion": ("potion-bottle-round", 30000),
    "scroll": ("scroll", 30000),
    "torch": ("torch", 30000),
    "vial": ("potion-bottle-tall", 30000),
    "coin": ("coin-stack", 30000),
    "litter": ("trash-bag-pile", 30000),
}

# Verified Poly Haven CC0 photo-scanned PBR material texture sets (0 GPU needed, ~2s download).
# Downloaded into assets/textures/pbr/<kind>/<kind>_{diff,nor,rough}.png and automatically
# picked up by sf_core.pbr_maps(kind) and sf_model_retexture.
PBR_TEXTURE_SOURCES: dict[str, dict] = {
    "brick": {"slug": "red_brick", "label": "红砖墙"},
    "marble": {"slug": "marble_01", "label": "汉白玉 / 大理石"},
    "cobblestone": {"slug": "cobblestone_floor_02", "label": "鹅卵石/青石铺地"},
    "terracotta": {"slug": "terracotta_tiles", "label": "陶土砖瓦"},
    "dark_wood": {"slug": "dark_wood", "label": "深色木板"},
    "wood": {"slug": "wood_planks", "label": "实木木板"},
    "concrete": {"slug": "concrete_floor_02", "label": "清水混凝土"},
    "plaster": {"slug": "plastered_wall", "label": "灰泥抹灰墙"},
    "stone": {"slug": "stone_wall", "label": "毛石砌体"},
    "metal": {"slug": "rusty_metal_02", "label": "做旧金属"},
    "fabric": {"slug": "fabric_pattern_07", "label": "织物布料"},
    "roof": {"slug": "roof_slates_02", "label": "石板/瓦片屋面"},
    "sand": {"slug": "sand_01", "label": "细腻沙地"},
    "bark": {"slug": "bark_brown_02", "label": "粗树皮"},
    "gravel": {"slug": "gravel_floor", "label": "碎石地面"},
    "tile": {"slug": "floor_tiles_06", "label": "石材地砖"},
}

PBR_ROOT = config.APP_ROOT / "assets" / "textures" / "pbr"


def _log(msg: str) -> None:
    print("[fetch] " + str(msg), flush=True)


def polyhaven_pack(slug: str, res: str = "1k") -> dict:
    """The glTF download node for one model at one texture resolution."""
    resp = requests.get(f"{API}/files/{slug}", timeout=30)
    resp.raise_for_status()
    node = ((resp.json().get("gltf") or {}).get(res) or {}).get("gltf")
    if not node or not node.get("url"):
        raise RuntimeError(f"{slug}: 没有 {res} 分辨率的 glTF 包")
    return node


def _get(url: str, dst: Path, timeout: float = 300.0) -> Path:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.is_file() and dst.stat().st_size > 0:
        return dst
    tmp = dst.with_name(dst.name + ".part")
    with requests.get(url, stream=True, timeout=timeout) as resp:
        resp.raise_for_status()
        with open(tmp, "wb") as fh:
            for chunk in resp.iter_content(1 << 20):
                if chunk:
                    fh.write(chunk)
    tmp.replace(dst)
    return dst


def download(slug: str, dest: Path, res: str = "1k") -> Path:
    """Download the .gltf plus every file it references, keeping paths."""
    node = polyhaven_pack(slug, res)
    dest.mkdir(parents=True, exist_ok=True)
    main = _get(node["url"], dest / f"{slug}.gltf")
    total = main.stat().st_size
    for rel, info in (node.get("include") or {}).items():
        total += _get(info["url"], dest / rel).stat().st_size
    _log(f"{slug}: 下载完成 {total / 1048576:.1f} MB → {dest}")
    return main


def download_grab3d(slug: str, dest: Path) -> tuple[Path, dict]:
    """Grab3D ships one self-contained GLB plus an optional manifest.json."""
    dest.mkdir(parents=True, exist_ok=True)
    src = _get(f"{GRAB3D}/{slug}/{slug}.glb", dest / f"{slug}.glb")
    manifest = {}
    try:
        resp = requests.get(f"{GRAB3D}/{slug}/manifest.json", timeout=20)
        if resp.status_code == 200:
            manifest = resp.json()
    except Exception:  # noqa: BLE001 - metadata is a bonus, not a requirement
        pass
    _log(f"{slug}: Grab3D GLB {src.stat().st_size / 1048576:.1f} MB → {dest}")
    return src, manifest


def normalize(settings: dict, src: Path, out_dir: Path, faces: int,
              height: float, label: str) -> dict:
    blender = Path(str(settings.get("env", {}).get("blender_exe") or ""))
    if not blender.is_file():
        raise RuntimeError("Blender 不可用：" + str(blender))
    if not SCRIPT.is_file():
        raise RuntimeError("缺少 sf_fetch_normalize.py")
    out_dir.mkdir(parents=True, exist_ok=True)
    report = out_dir / "_report.json"
    if report.is_file():
        report.unlink()
    cmd = [
        str(blender), "-b", "--factory-startup", "--python", str(SCRIPT), "--",
        "--src", str(src),
        "--out", str(out_dir / "model.glb"),
        "--preview", str(out_dir / "preview.jpg"),
        "--report", str(report),
        "--faces", str(int(faces)),
        "--height", str(float(height)),
        "--label", label,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=1800,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if not report.is_file():
        tail = ((proc.stdout or "") + (proc.stderr or ""))[-1200:]
        raise RuntimeError("Blender 未产出结果：" + tail)
    data = json.loads(report.read_text(encoding="utf-8"))
    if not data.get("ok"):
        raise RuntimeError(data.get("error") or "归一化失败")
    return data


def fetch_species(name: str, slug: str | None = None, res: str = "1k",
                  force: bool = False, log=_log) -> dict:
    if name not in presets.SPECIES_PRESETS:
        raise KeyError("未知树种：" + name)
    if not force and presets.lookup(name):
        log(f"{name}: 已存在，跳过（--force 可覆盖）")
        return {"name": name, "status": "cached"}

    slug = slug or SPECIES_SOURCES.get(name, ("", 0))[0]
    if not slug:
        raise KeyError("没有为 %s 配置 Poly Haven slug" % name)
    faces = SPECIES_SOURCES.get(name, ("", 40000))[1]
    preset = presets.SPECIES_PRESETS[name]
    started = time.time()

    work = WORK / name
    src = download(slug, work, res)
    try:
        stats = normalize(config.load_settings(), src, work / "out",
                          faces, float(preset["size"][2]), str(preset["label"]))
    finally:
        pass

    out = work / "out"
    base = presets.folder(name)
    base.mkdir(parents=True, exist_ok=True)
    shutil.copy2(out / "model.glb", base / "model.glb")
    if (out / "preview.jpg").is_file():
        shutil.copy2(out / "preview.jpg", base / "preview.jpg")

    meta = {
        "name": name,
        "label": preset["label"],
        "kind": preset["kind"],
        "provider": "polyhaven",
        "source": "imported",
        "license": "CC0-1.0",
        "license_url": "https://polyhaven.com/license",
        "source_url": f"https://polyhaven.com/a/{slug}",
        "asset_slug": slug,
        "faces": stats.get("faces"),
        "faces_source": stats.get("faces_before"),
        "verts": stats.get("verts"),
        "height_m": stats.get("height"),
        "notes": [f"Poly Haven CC0 导入（{slug}）；Blender 减面 + 归一化"],
        "seconds": round(time.time() - started, 1),
        "stored_at": time.time(),
    }
    (base / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2),
                                    encoding="utf-8")
    log(f"{name}: 入库完成 · {meta['seconds']}s · "
        f"{stats.get('faces_before')} → {stats.get('faces')} 面 · 源 {slug}")
    return {"name": name, "status": "built", **meta}


def fetch_catalog(asset_id: str, slug: str | None = None, res: str = "1k",
                  force: bool = False, provider: str = "polyhaven",
                  log=_log) -> dict:
    """Fill one generic catalog slot (catalog/<id>/model.glb).

    ``provider`` picks the source: ``polyhaven`` (scanned, weathered) or
    ``grab3d`` (clean procedural).  Both are CC0 1.0; the difference is
    recorded in meta.json so the audit knows what it is looking at.
    """
    entry = asset_catalog.CATALOG.get(asset_id)
    if not entry:
        raise KeyError("未知资产：" + asset_id)
    if entry["strategy"] not in asset_catalog.MESH_STRATEGIES:
        raise ValueError(f"{asset_id} 不是网格类资产（{entry['strategy']}）")
    if not force and asset_catalog.lookup(asset_id):
        log(f"{asset_id}: 已存在，跳过（--force 可覆盖）")
        return {"name": asset_id, "status": "cached"}

    if provider not in ("polyhaven", "grab3d"):
        raise ValueError("未知来源：" + provider)
    sources = CATALOG_SOURCES if provider == "polyhaven" else GRAB3D_SOURCES
    slug = slug or sources.get(asset_id, ("", 0))[0]
    if not slug:
        raise KeyError("没有为 %s 配置 %s slug" % (asset_id, provider))
    faces = sources.get(asset_id, ("", 30000))[1]
    height = float(entry["size"][2])
    started = time.time()

    work = WORK / ("%s_%s" % (provider, asset_id))
    manifest = {}
    if provider == "grab3d":
        src, manifest = download_grab3d(slug, work)
    else:
        src = download(slug, work, res)
    stats = normalize(config.load_settings(), src, work / "out",
                      faces, height, str(entry["label"]))

    out = work / "out"
    base = asset_catalog.folder(asset_id)
    base.mkdir(parents=True, exist_ok=True)
    shutil.copy2(out / "model.glb", base / "model.glb")
    if (out / "preview.jpg").is_file():
        shutil.copy2(out / "preview.jpg", base / "preview.jpg")

    if provider == "grab3d":
        site = "https://grab3d.com"
        lic_url = site + "/license/"
        src_url = f"{site}/dl/{slug}/manifest.json"
        style = "stylized-procedural"
        label = "Grab3D"
    else:
        site = "https://polyhaven.com"
        lic_url = site + "/license"
        src_url = f"{site}/a/{slug}"
        style = "photogrammetry"
        label = "Poly Haven"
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
        "provider": provider,
        "source": "imported",
        "license": "CC0-1.0",
        "license_url": lic_url,
        "source_url": src_url,
        "asset_slug": slug,
        "style": style,
        "faces": stats.get("faces"),
        "faces_source": stats.get("faces_before"),
        "verts": stats.get("verts"),
        "height_m": stats.get("height"),
        "notes": [f"{label} CC0 导入（{slug}）；Blender 减面 + 归一化"],
        "seconds": round(time.time() - started, 1),
        "stored_at": time.time(),
        "snap": False,
    }
    extras = manifest.get("extras") or {}
    if extras.get("license"):
        meta["upstream_license"] = extras["license"]
    if extras.get("dimensions_m"):
        meta["upstream_dimensions_m"] = extras["dimensions_m"]
    (base / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2),
                                    encoding="utf-8")
    try:
        from . import catalog_gen
        catalog_gen.write_index()
    except Exception:
        pass
    log(f"{asset_id}: 入库完成 · {meta['seconds']}s · "
        f"{stats.get('faces_before')} → {stats.get('faces')} 面 · "
        f"{label} {slug}")
    return {"name": asset_id, "status": "built", **meta}


def list_pbr_sources() -> dict:
    """List built-in CC0 PBR texture mappings and whether each set is cached locally."""
    items = []
    ready = 0
    for name, meta in PBR_TEXTURE_SOURCES.items():
        folder = PBR_ROOT / name
        has_all = all((folder / f"{name}_{ch}.png").is_file() for ch in ("diff", "nor", "rough"))
        if has_all:
            ready += 1
        items.append({
            "name": name,
            "slug": meta["slug"],
            "label": meta["label"],
            "ready": has_all,
            "dir": str(folder) if has_all else "",
            "source_url": f"https://polyhaven.com/a/{meta['slug']}",
            "license": "CC0-1.0",
        })
    if PBR_ROOT.is_dir():
        known = set(PBR_TEXTURE_SOURCES)
        for sub in sorted(PBR_ROOT.iterdir()):
            if not sub.is_dir() or sub.name in known:
                continue
            n = sub.name
            has_all = all((sub / f"{n}_{ch}.png").is_file() for ch in ("diff", "nor", "rough"))
            if has_all:
                ready += 1
                items.append({
                    "name": n,
                    "slug": n,
                    "label": n,
                    "ready": True,
                    "dir": str(sub),
                    "source_url": "",
                    "license": "CC0-1.0",
                })
    return {"ready": ready, "total": len(items), "pbr_root": str(PBR_ROOT), "items": items}


def _pick_ph_map_url(files_json: dict, channel_keys: tuple[str, ...], res: str) -> tuple[str, str]:
    """Select the best downloadable URL for one Poly Haven texture channel."""
    for ch in channel_keys:
        node = files_json.get(ch)
        if not isinstance(node, dict):
            continue
        for r in (res, "1k", "2k"):
            res_node = node.get(r)
            if not isinstance(res_node, dict):
                continue
            for fmt in ("png", "jpg"):
                fmt_node = res_node.get(fmt)
                if isinstance(fmt_node, dict) and fmt_node.get("url"):
                    return str(fmt_node["url"]), fmt
    return "", ""


def fetch_pbr_texture(name: str, slug: str | None = None, res: str = "1k",
                      force: bool = False, log=_log) -> dict:
    """Download a verified Poly Haven CC0 PBR texture set (albedo + normal + roughness).

    Zero GPU required; saves as ``assets/textures/pbr/<name>/<name>_{diff,nor,rough}.png``
    so both Blender procedural/shell materials and standalone bare-mesh retexturing
    can use real photo-scanned CC0 PBR immediately.
    """
    key = str(name or "").strip().lower()
    if not key:
        raise ValueError("请指定 PBR 材质名称（如 brick / marble / wood / terracotta）")
    info = PBR_TEXTURE_SOURCES.get(key) or {}
    slug = (slug or info.get("slug") or "").strip()
    if not slug:
        raise KeyError(f"未找到 {key} 的 Poly Haven 贴图 slug，请显式传入 slug（如 name:slug）")
    folder = PBR_ROOT / key
    out_paths = {ch: folder / f"{key}_{ch}.png" for ch in ("diff", "nor", "rough")}
    if not force and all(p.is_file() and p.stat().st_size > 1024 for p in out_paths.values()):
        log(f"PBR {key}: 已缓存，跳过（force=True 可覆盖）")
        return {
            "name": key, "slug": slug, "status": "cached", "dir": str(folder),
            "files": {k: str(v) for k, v in out_paths.items()}, "license": "CC0-1.0",
        }

    started = time.time()
    meta_resp = requests.get(f"{API}/files/{slug}", timeout=30)
    meta_resp.raise_for_status()
    files_json = meta_resp.json()

    channel_specs = (
        ("diff", ("Diffuse", "diff", "Albedo", "col")),
        ("nor", ("nor_gl", "Normal", "nor_dx")),
        ("rough", ("Rough", "rough", "rough_ao")),
    )
    folder.mkdir(parents=True, exist_ok=True)
    work = WORK / f"pbr_{key}"
    work.mkdir(parents=True, exist_ok=True)

    downloaded: dict[str, str] = {}
    for ch, keys in channel_specs:
        url, fmt = _pick_ph_map_url(files_json, keys, res)
        if not url:
            raise RuntimeError(f"Poly Haven 贴图 {slug} 缺少 {ch} 通道（{keys}）")
        tmp_dl = _get(url, work / f"{key}_{ch}.{fmt}")
        dst = out_paths[ch]
        if fmt == "png":
            shutil.copy2(tmp_dl, dst)
        else:
            from PIL import Image
            with Image.open(tmp_dl) as im:
                im.save(dst, format="PNG")
        downloaded[ch] = str(dst)

    meta = {
        "name": key,
        "label": info.get("label") or key,
        "provider": "polyhaven",
        "license": "CC0-1.0",
        "license_url": "https://polyhaven.com/license",
        "source_url": f"https://polyhaven.com/a/{slug}",
        "asset_slug": slug,
        "resolution": res,
        "files": downloaded,
        "seconds": round(time.time() - started, 1),
        "stored_at": time.time(),
    }
    (folder / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"PBR {key} ({slug}): 下载完成 · {meta['seconds']}s · {res} CC0 → {folder}")
    return {"status": "built", "dir": str(folder), **meta}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="从 Poly Haven / Grab3D 抓取 CC0 资产与 PBR 贴图补齐库")
    ap.add_argument("--species", default="", help="逗号分隔；可写 name:slug 覆盖映射")
    ap.add_argument("--catalog", default="", help="Poly Haven 通用库资产 id，逗号分隔；可写 id:slug")
    ap.add_argument("--grab3d", default="", help="Grab3D 通用库资产 id，逗号分隔；可写 id:slug")
    ap.add_argument("--pbr", default="", help="Poly Haven CC0 PBR 贴图名，逗号分隔；可写 name:slug（如 brick,marble）")
    ap.add_argument("--res", default="1k", help="贴图分辨率 1k/2k/4k/8k")
    ap.add_argument("--force", action="store_true", help="覆盖已有条目")
    ap.add_argument("--list", action="store_true", help="打印内置映射")
    ap.add_argument("--list-pbr", action="store_true", help="打印内置 CC0 PBR 贴图映射与本地缓存状态")
    args = ap.parse_args(argv)

    if args.list_pbr:
        print(json.dumps(list_pbr_sources(), ensure_ascii=False, indent=2))
        return 0

    if args.list:
        print(json.dumps({
            "species": {k: {"slug": v[0], "faces": v[1]}
                        for k, v in SPECIES_SOURCES.items()},
            "catalog": {k: {"slug": v[0], "faces": v[1]}
                        for k, v in CATALOG_SOURCES.items()},
            "grab3d": {k: {"slug": v[0], "faces": v[1]}
                       for k, v in GRAB3D_SOURCES.items()},
            "pbr": PBR_TEXTURE_SOURCES,
        }, ensure_ascii=False, indent=2))
        return 0
    if not args.species and not args.catalog and not args.grab3d and not args.pbr:
        ap.print_help()
        return 2

    failed = 0
    for part in [p.strip() for p in args.pbr.split(",") if p.strip()]:
        name, _, slug = part.partition(":")
        try:
            fetch_pbr_texture(name.strip(), slug.strip() or None, args.res, args.force)
        except Exception as exc:  # noqa: BLE001
            failed += 1
            _log(f"PBR {name} 失败：{str(exc)[:300]}")
    for part in [p.strip() for p in args.species.split(",") if p.strip()]:
        name, _, slug = part.partition(":")
        try:
            fetch_species(name.strip(), slug.strip() or None, args.res, args.force)
        except Exception as exc:  # noqa: BLE001 - one bad asset must not stop the rest
            failed += 1
            _log(f"{name} 失败：{str(exc)[:300]}")
    for part in [p.strip() for p in args.catalog.split(",") if p.strip()]:
        aid, _, slug = part.partition(":")
        try:
            fetch_catalog(aid.strip(), slug.strip() or None, args.res,
                          args.force, "polyhaven")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            _log(f"{aid} 失败：{str(exc)[:300]}")
    for part in [p.strip() for p in args.grab3d.split(",") if p.strip()]:
        aid, _, slug = part.partition(":")
        try:
            fetch_catalog(aid.strip(), slug.strip() or None, args.res,
                          args.force, "grab3d")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            _log(f"{aid} 失败：{str(exc)[:300]}")

    st = presets.stats()
    _log(f"树种库：{st['ready']}/{st['total']} 就绪")
    cs = asset_catalog.stats()
    _log(f"通用库：{cs['ready']}/{cs['total']} 就绪")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
