"""Reusable species assets, prebuilt while the GPU is idle.

Trees, shrubs and rocks are the worst possible image-to-3D jobs to run *inside*
a live scene build: TRELLIS.2 needs 5-20 minutes and ~7.6 GB for one asset, and
a cedar grove needs dozens of instances. Doing that per project is why the old
full run only managed two AI meshes and left everything else as procedural
cones.

Instead, the species library is keyed by a *botanical bucket* (cedar / fir /
pine / broadleaf / dead / shrub / boulder). Each entry is one high-quality,
baked-PBR mesh generated once, stored on disk and instanced at scene-build time
from `scatter.plan()`'s per-instance `species` tag. The build only ever reads
`model.glb`; it never waits for the GPU.

Layout::

    assets/library/species/<name>/
        model.glb       baked PBR mesh, normalised to a 1 m tall template
        preview.jpg     Blender preview
        ref.png         the isolated reference the mesh was generated from
        meta.json       spec + generator + timing

The public helpers are deliberately tiny so both the pipeline and the offline
prebuild tool can share them without importing Blender.
"""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[1]
SPECIES_ROOT = APP_ROOT / "assets" / "library" / "species"


def root() -> Path:
    return SPECIES_ROOT


def folder(name: str) -> Path:
    return SPECIES_ROOT / str(name)


# ---------------------------------------------------------------------------
# One preset per botanical bucket. `size` is only a shape hint for the
# generator (TRELLIS.2 ignores it); the runtime scales every instance from
# scatter.plan()'s declared height, so a single mesh covers saplings and giants.
# ---------------------------------------------------------------------------
SPECIES_PRESETS: dict[str, dict] = {
    "cedar": {
        "kind": "tree",
        "label": "雪松",
        "name": "a single tall cedar conifer tree",
        "detail": "dense dark blue-green needle foliage, layered drooping boughs, one straight trunk, lightly snow-dusted branch tips",
        "size": [3.4, 3.4, 9.0],
        "material": "foliage",
        "prim": "cone",
        "faces": 40000,
    },
    "fir": {
        "kind": "tree",
        "label": "云杉 / 冷杉",
        "name": "a single slender spruce fir tree",
        "detail": "narrow pointed spire, short dense horizontal needle branches, dark green, single bare lower trunk",
        "size": [2.6, 2.6, 10.0],
        "material": "foliage",
        "prim": "cone",
        "faces": 40000,
    },
    "pine": {
        "kind": "tree",
        "label": "松树",
        "name": "a single Scots pine tree",
        "detail": "irregular open crown of clustered long needles, reddish brown upper trunk, gnarled lower branches",
        "size": [4.0, 4.0, 9.0],
        "material": "foliage",
        "prim": "cone",
        "faces": 40000,
    },
    "broadleaf": {
        "kind": "tree",
        "label": "阔叶树",
        "name": "a single round-crown broadleaf deciduous tree",
        "detail": "full rounded canopy of small leaves, short forked trunk, warm autumn foliage, no flowers",
        "size": [4.6, 4.6, 7.5],
        "material": "foliage",
        "prim": "cone",
        "faces": 40000,
    },
    "dead": {
        "kind": "tree",
        "label": "枯木",
        "name": "a single bare dead tree snag",
        "detail": "leafless grey twisted trunk with a few broken branches, weathered split bark, no leaves",
        "size": [2.0, 2.0, 7.0],
        "material": "wood",
        "prim": "cone",
        "faces": 40000,
    },
    "shrub": {
        "kind": "tree",
        "label": "灌木丛",
        "name": "a single low dense shrub bush",
        "detail": "low rounded clump of small dark green leaves and twigs, no trunk, no flowers",
        "size": [1.4, 1.4, 1.1],
        "material": "foliage",
        "prim": "cone",
        "faces": 30000,
    },
    "boulder": {
        "kind": "rock",
        "label": "岩石",
        "name": "a single weathered granite boulder",
        "detail": "angular grey granite rock with chipped edges and pale lichen patches, one solid stone",
        "size": [2.2, 1.8, 1.4],
        "material": "stone",
        "prim": "cone",
        "faces": 30000,
    },
}

# faster tuning than the hero assets: these are instanced dozens of times, so
# 40k faces and 512 px bakes are plenty and keep one asset near ~5 minutes.
PREBUILD_TUNE = {
    "faces": 40000,
    "remesh": 192,
    "atlas": 1024,
    "normal_map": 512,
    "ao": 256,
    "target_resolution": 1024,
    "crop": 512,
    "preview": 512,
    # 2026-12-02: a single TRELLIS.2 bake on the 8 GB laptop can spend
    # 90+ minutes in VAE decode / CPU offload.  Give each asset a 4 h window
    # so a slow long-tail job finishes instead of being killed at 5400 s.
    "timeout": 14400,
}


def names(kind: str | None = None) -> list[str]:
    return [k for k, v in SPECIES_PRESETS.items() if kind is None or v.get("kind") == kind]


def spec_for(name: str) -> dict:
    """The modelgen spec for one preset."""
    preset = SPECIES_PRESETS[name]
    return {
        "id": name,
        "name": preset["name"],
        "label": preset["label"],
        "prim": preset["prim"],
        "size": list(preset["size"]),
        "material": preset["material"],
        "detail": preset["detail"],
        "palette": [],
        "faces": int(preset["faces"]),
    }


def lookup(name: str) -> dict | None:
    """Return {model, preview, meta} for a complete, usable entry."""
    base = folder(name)
    model = base / "model.glb"
    if not model.is_file() or model.stat().st_size < 1024:
        return None
    meta_path = base / "meta.json"
    meta = {}
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            meta = {}
    preview = base / "preview.jpg"
    return {
        "model": str(model),
        "preview": str(preview) if preview.is_file() else "",
        "meta": meta,
        "name": name,
        "preset": SPECIES_PRESETS.get(name) or {},
    }


def available(kind: str) -> dict[str, str]:
    """species -> absolute GLB path, for injecting into a scatter object."""
    out = {}
    for name in names(kind):
        entry = lookup(name)
        if entry:
            out[name] = entry["model"]
    return out


def store(name: str, result: dict, seconds: float = 0.0, ref_path: str = "") -> dict | None:
    """Publish a finished modelgen result into the species library."""
    source = Path(str(result.get("glb") or ""))
    if not source.is_file() or source.stat().st_size < 1024:
        return None
    base = folder(name)
    base.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, base / "model.glb")
    preview = Path(str(result.get("preview") or "")) if result.get("preview") else None
    if preview and preview.is_file():
        shutil.copy2(preview, base / "preview.jpg")
    if ref_path and Path(ref_path).is_file():
        shutil.copy2(ref_path, base / "ref.png")
    meta = {
        "name": name,
        "label": SPECIES_PRESETS.get(name, {}).get("label") or name,
        "kind": SPECIES_PRESETS.get(name, {}).get("kind") or "tree",
        "provider": result.get("provider"),
        "source": result.get("source"),
        "faces": result.get("faces"),
        "verts": result.get("verts"),
        "notes": result.get("notes") or [],
        "seconds": round(float(seconds), 1),
        "stored_at": time.time(),
    }
    (base / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"model": str(base / "model.glb"), "meta": meta}


def stats() -> dict:
    entries = []
    for name in names():
        entry = lookup(name)
        if entry:
            entries.append({
                "name": name,
                "label": entry["meta"].get("label") or name,
                "provider": entry["meta"].get("provider"),
                "seconds": entry["meta"].get("seconds"),
                "bytes": (folder(name) / "model.glb").stat().st_size,
            })
    return {"root": str(SPECIES_ROOT), "ready": len(entries), "total": len(names()),
            "missing": [n for n in names() if not lookup(n)], "entries": entries}
