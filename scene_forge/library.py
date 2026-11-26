"""Content-addressed asset library, shared by every project.

Generating "wooden crate" for the twelfth time costs 5 minutes of GPU for a
result that is already on disk in another project. Every finished AI mesh is
therefore filed under a fingerprint of its *spec* (primitive, metric size,
material, detail text, generator settings) and looked up before any GPU work
starts.

Layout:

    assets/library/<kind>/<fp[:2]>/<fp>/
        model.glb      the mesh that was produced
        preview.jpg    the Blender preview
        meta.json      what produced it + how often it was reused
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from pathlib import Path

from . import naming

APP_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ROOT = APP_ROOT / "assets" / "library"
MAX_ENTRIES = 800


def root(settings: dict | None = None) -> Path:
    env = (settings or {}).get("env") or {}
    configured = str(env.get("library_dir") or "").strip()
    return Path(configured) if configured else DEFAULT_ROOT


def enabled(settings: dict | None = None) -> bool:
    env = (settings or {}).get("env") or {}
    value = env.get("library_enabled")
    if value is None:
        return True
    return str(value).strip().lower() not in ("0", "false", "off", "no", "")


def _round(value, step: float = 0.05) -> float:
    try:
        return round(float(value) / step) * step
    except Exception:
        return 0.0


# same list the pipeline uses: a wall wants a calm large-scale material and the
# mesh it produces is normalised differently from a small trim piece
_SHELL_WORDS = ("墙", "楼板", "屋面板", "屋顶", "基座", "地面", "平台", "托板", "天花")


def _surface_role(spec: dict) -> str:
    label = str(spec.get("label") or spec.get("name") or "")
    return "shell" if any(k in label for k in _SHELL_WORDS) else "trim"


def fingerprint(kind: str, spec: dict, extra: dict | None = None) -> str:
    """Stable hash of everything that changes the generated mesh."""
    size = [_round(v) for v in (spec.get("size") or [0, 0, 0])[:3]]
    payload = {
        "kind": kind,
        "prim": str(spec.get("prim") or "box"),
        "size": size,
        "material": str(spec.get("material") or ""),
        "surface": _surface_role(spec),
        "detail": " ".join(str(spec.get("detail") or spec.get("prompt") or "").lower().split())[:120],
        "label": " ".join(str(spec.get("label") or spec.get("name") or "").lower().split())[:60],
        **(extra or {}),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.blake2b(raw.encode("utf-8"), digest_size=10).hexdigest()


def _entry_dir(base: Path, kind: str, fp: str) -> Path:
    return base / naming.safe_name(kind, "asset", 12) / fp[:2] / fp


def lookup(settings: dict | None, kind: str, fp: str) -> dict | None:
    """Return {model, preview, meta} when a complete entry exists."""
    if not fp:
        return None
    folder = _entry_dir(root(settings), kind, fp)
    model = folder / "model.glb"
    meta_path = folder / "meta.json"
    if not model.is_file() or model.stat().st_size < 1024 or not meta_path.is_file():
        return None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception:
        return None
    preview = folder / "preview.jpg"
    return {
        "model": str(model),
        "preview": str(preview) if preview.is_file() else "",
        "meta": meta,
        "folder": str(folder),
        "fingerprint": fp,
    }


def store(settings: dict | None, kind: str, fp: str, model_path, preview_path, meta: dict) -> dict | None:
    """File a finished mesh. Atomic: a half-written entry is never visible."""
    if not fp:
        return None
    try:
        source = Path(str(model_path))
        if not source.is_file() or source.stat().st_size < 1024:
            return None
        folder = _entry_dir(root(settings), kind, fp)
        folder.parent.mkdir(parents=True, exist_ok=True)
        tmp = folder.with_name(folder.name + ".tmp")
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, tmp / "model.glb")
        preview = Path(str(preview_path)) if preview_path else None
        if preview and preview.is_file():
            shutil.copy2(preview, tmp / "preview.jpg")
        record = {
            **{k: v for k, v in (meta or {}).items() if isinstance(v, (str, int, float, bool, list, type(None)))},
            "fingerprint": fp,
            "kind": kind,
            "stored_at": time.time(),
            "reuse": 0,
            "model_bytes": (tmp / "model.glb").stat().st_size,
        }
        (tmp / "meta.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        if folder.exists():
            shutil.rmtree(folder, ignore_errors=True)
        os.replace(tmp, folder)
        return {"folder": str(folder), "fingerprint": fp}
    except Exception as exc:  # noqa: BLE001
        print("[library] store failed:", exc)
        return None


def touch(settings: dict | None, kind: str, fp: str) -> None:
    """Count a reuse so pruning keeps what actually gets used."""
    try:
        path = _entry_dir(root(settings), kind, fp) / "meta.json"
        meta = json.loads(path.read_text(encoding="utf-8"))
        meta["reuse"] = int(meta.get("reuse") or 0) + 1
        meta["last_used"] = time.time()
        path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def adopt(settings: dict | None, kind: str, fp: str, out_model: Path, out_preview: Path) -> dict | None:
    """Copy a library entry into a project folder as if it had just been made."""
    entry = lookup(settings, kind, fp)
    if not entry:
        return None
    try:
        out_model.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(entry["model"], out_model)
        if entry.get("preview") and out_preview:
            out_preview.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(entry["preview"], out_preview)
        touch(settings, kind, fp)
        return entry
    except Exception as exc:  # noqa: BLE001
        print("[library] adopt failed:", exc)
        return None


def stats(settings: dict | None = None) -> dict:
    base = root(settings)
    entries = []
    if base.is_dir():
        for meta in base.glob("*/*/*/meta.json"):
            try:
                data = json.loads(meta.read_text(encoding="utf-8"))
            except Exception:
                continue
            entries.append({
                "fingerprint": data.get("fingerprint"),
                "kind": data.get("kind"),
                "provider": data.get("provider"),
                "label": data.get("label") or data.get("name"),
                "reuse": data.get("reuse", 0),
                "bytes": data.get("model_bytes", 0),
                "stored_at": data.get("stored_at", 0),
            })
    total = sum(int(e.get("bytes") or 0) for e in entries)
    reused = sum(int(e.get("reuse") or 0) for e in entries)
    return {
        "root": str(base),
        "enabled": enabled(settings),
        "entries": len(entries),
        "bytes": total,
        "reuse": reused,
        "top": sorted(entries, key=lambda e: (-int(e.get("reuse") or 0), e.get("label") or ""))[:12],
    }


def prune(settings: dict | None = None, max_entries: int | None = None) -> int:
    """Drop the least reused entries once the library grows past its cap."""
    base = root(settings)
    limit = int(max_entries or MAX_ENTRIES)
    if not base.is_dir():
        return 0
    folders = [p.parent for p in base.glob("*/*/*/meta.json")]
    if len(folders) <= limit:
        return 0
    scored = []
    for folder in folders:
        try:
            meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
        except Exception:
            meta = {}
        scored.append((int(meta.get("reuse") or 0), float(meta.get("stored_at") or 0), folder))
    scored.sort()
    removed = 0
    for _, _, folder in scored[: len(folders) - limit]:
        shutil.rmtree(folder, ignore_errors=True)
        removed += 1
    return removed
