"""The six steps, compiled into one place.

Every step is a function that takes (project, settings, params, job) and returns
a small summary dict. They are idempotent enough to be re-run: each one skips
work that is already finished, which is what makes pause/resume and retry cheap.
"""
from __future__ import annotations

import json
import math
import os
import random
import shutil
import time
import traceback
from pathlib import Path

from . import asset_presets, catalog_inject, config, metrology, planner, png as pngmod, quality, scatter
from .providers import blender as blender_mod
from . import plans
from .providers import resources
from .providers import imagegen, modelgen, unreal

MATERIAL_RGB = {
    "stone": [0.52, 0.51, 0.49],
    "moss": [0.24, 0.34, 0.19],
    "wood": [0.35, 0.24, 0.14],
    "metal": [0.42, 0.44, 0.47],
    "plaster": [0.78, 0.75, 0.69],
    "sand": [0.68, 0.58, 0.43],
    "foliage": [0.16, 0.30, 0.15],
    "tile": [0.45, 0.45, 0.43],
    "brick": [0.48, 0.21, 0.16],
    "marble": [0.86, 0.85, 0.82],
    "bronze": [0.32, 0.25, 0.16],
    "gold": [0.82, 0.64, 0.22],
    "lacquer": [0.46, 0.09, 0.08],
    "glazed_tile": [0.76, 0.56, 0.14],
    "terracotta": [0.58, 0.29, 0.19],
    "concrete": [0.56, 0.57, 0.56],
    "fabric": [0.48, 0.34, 0.26],
    "water": [0.10, 0.26, 0.34],
    "emissive": [1.0, 0.78, 0.45],
}


def log_fn(job):
    return lambda msg: job.say(str(msg))


def ensure_textures(project) -> str:
    folder = project.dir("textures")
    pngmod.ensure_textures(folder, size=512)
    return str(folder)


def _flag(cfg: dict, key: str, default: bool = True) -> bool:
    """Safely parse a boolean flag where Python False must NOT fall back to default."""
    val = (cfg or {}).get(key)
    if val is None or val == "":
        return bool(default)
    if isinstance(val, bool):
        return val
    return str(val).strip().lower() not in ("0", "false", "off", "no")


def step_cfg(settings: dict, n: int, params: dict | None = None) -> dict:
    cfg = dict(settings.get("steps", {}).get(str(n)) or {})
    cfg.update({k: v for k, v in (params or {}).items() if v not in (None, "")})
    return cfg


def _obj_sig(obj: dict) -> str:
    """Mesh identity excludes world transforms but includes material and detail edits."""
    return "v2:" + json.dumps([
        obj.get("label") or "", obj.get("prim") or "box", obj.get("material") or "",
        [round(float(v), 5) for v in (obj.get("size") or [])],
        obj.get("detail") or "", obj.get("user_desc") or "",
    ], ensure_ascii=False)


def _bound_references(data: dict) -> dict[str, dict]:
    """The latest dedicated upload wins, even for repeated edits of the same object."""
    return {str(u["target_object_id"]): u for u in (data.get("aux_uploads") or [])
            if u.get("target_object_id")}


def _reference_path(project, record: dict) -> str:
    if not record:
        return ""
    # Prefer the immutable upload. Legacy bound_ref paths could be overwritten by crops.
    for field in ("file", "bound_ref"):
        if record.get(field) and project.abs(record[field]).is_file():
            return str(project.abs(record[field]))
    raise ValueError(f"找不到绑定的参考图：{record.get('id')}")


def _asset_current(project_dir: Path, record: dict, reference_id: str = "",
                   requested_provider: str = "") -> bool:
    path = project_dir / str(record.get("file") or "")
    if (reference_id and record.get("provider") in ("procedural", "catalog")
            and requested_provider in ("trellis", "tripo", "hunyuan")):
        return False
    return (path.is_file() and path.stat().st_size > 0
            and (record.get("source") == "imported" or (record.get("reference_id") or "") == reference_id))


def _model_current(project_dir: Path, model: dict, obj: dict, reference_id: str = "",
                   requested_provider: str = "") -> bool:
    if _is_structural(obj):
        requested_provider = "procedural"
    if model.get("status") != "done" or not _asset_current(project_dir, model, reference_id, requested_provider):
        return False
    sig = model.get("sig") or ""
    if sig.startswith("v2:"):
        return sig == _obj_sig(obj)
    # Older projects stored position in the signature and no material. Check their
    # recorded transform, then upgrade matching models on the next reconciliation.
    legacy = [str(obj.get("label") or ""), *[f"{float(v):.2f}" for v in (obj.get("size") or [])],
              *[f"{float(v):.2f}" for v in (model.get("pos") or obj.get("pos") or [])]]
    return ((not sig or sig == "|".join(legacy))
            and all(model.get(k) == obj.get(k) for k in ("label", "prim", "material") if k in model)
            and ("desc" not in model or model["desc"] == (obj.get("user_desc") or "")))


def reconcile_models(project, layout: dict) -> tuple[int, int]:
    """Drop only the models whose planned geometry actually changed.

    Re-running step 2 used to wipe every finished mesh, which threw away hours
    of image-to-3D work for a layout tweak. A model stays valid while its object
    geometry and reference still match the new layout.
    """
    objects = {str(o.get("id")): o for o in (layout.get("objects") or [])}
    references = _bound_references(project.data)
    kept, dropped = [], []
    moved = False
    for model in project.data.get("models") or []:
        obj = objects.get(str(model.get("id")))
        ref_id = references.get(str(model.get("id")), {}).get("id", "")
        if obj is not None and _model_current(project.path, model, obj, ref_id):
            model["sig"] = _obj_sig(obj)
            for key in ("pos", "rot"):
                if obj.get(key) is not None and model.get(key) != obj[key]:
                    moved = True
                    model[key] = list(obj[key])
            kept.append(model)
        else:
            dropped.append(model)
    project.data["models"] = kept
    if moved or dropped:
        project.data["models_preview"] = {}
    return len(kept), len(dropped)


# ------------------------------------------------------------------- step 1
def run_step1(project, settings, params, job) -> dict:
    cfg = step_cfg(settings, 1, params)
    provider = cfg.get("provider") or "comfyui"
    count = max(1, min(24, int(cfg.get("count") or 9)))
    force = _flag(params, "force", False)
    job.total = count
    by_index = {img.get("index"): img for img in project.data.get("images") or []
                if project.abs(img.get("file") or "").is_file()}
    if not force and all(i in by_index for i in range(count)):
        summary = f"沿用已有的 {count} 张场景图"
        project.set_step(1, status="done", progress=100, summary=summary)
        job.say(summary)
        return {"summary": summary, "images": len(by_index), "provider": by_index[0].get("provider")}
    # Only claim local GPU VRAM when actually using local ComfyUI
    if provider == "comfyui":
        resources.bring(settings, "comfy", log_fn(job))
    ratio = cfg.get("ratio") or "16:9"
    spread = float(cfg.get("style_spread") if cfg.get("style_spread") is not None else 0.55)
    extra = (cfg.get("extra_prompt") or "").strip()
    dims = imagegen.dims_for(ratio)
    description = project.data.get("description", "")
    palette = pngmod.palette_from(description)
    image_dir = project.dir("images/scene")

    # SDXL needs English: translate/rewrite the brief once per description, then cache it
    digest = planner.scene_prompt_digest(description)
    cached = project.data.get("image_prompt") or {}
    if cached.get("digest") != digest or not cached.get("prompt") or cached.get("source") != "llm":
        # the prompt writer is a chat model: use the step-2 planner profile, not the image model
        llm_cfg = dict((settings.get("steps") or {}).get("2") or {})
        llm_cfg["provider"] = params.get("llm_provider") or llm_cfg.get("provider") or "ollama"
        cached = planner.english_scene_prompt(settings, llm_cfg, description, log=log_fn(job))
        project.data["image_prompt"] = cached
        project.save()
    scene_prompt = cached.get("prompt") or description
    job.say(f"出图提示词：{scene_prompt[:90]}{'…' if len(scene_prompt) > 90 else ''}")

    if provider != "procedural_image":
        ready, why = imagegen.provider_ready(settings, provider)
        if not ready and provider == "comfyui":
            ready, why = imagegen.ensure_comfy(settings, log=log_fn(job))
        if not ready:
            raise RuntimeError(
                f"{imagegen.PROVIDER_LABELS.get(provider, provider)} 不可用：{why}。"
                "请到「设置 → ComfyUI」把启动方式设为「按需启动/常驻」后重试，或把本步模型换成「本地占位合成」。"
            )

    if force:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        backup = project.path / "backups" / f"images_{stamp}.zip"
        try:
            import zipfile

            with zipfile.ZipFile(backup, "w", zipfile.ZIP_DEFLATED) as zf:
                for f in image_dir.glob("*.png"):
                    zf.write(f, f"images/scene/{f.name}")
            job.say("旧场景图已备份：" + backup.name)
        except Exception as exc:  # noqa: BLE001
            job.say("备份旧图失败：" + str(exc)[:120])
        project.data["images"] = []
        project.data["selected_image"] = None

    # a new salt every run: "重新生成" must actually produce different frames
    salt = int(params.get("seed") or 0) or (int(time.time() * 1000) % 1000000)
    base_seed = pngmod.seed_of(project.data.get("id"), description, salt) % (2**31)
    images = list(project.data.get("images") or [])
    for i in range(count):
        job.checkpoint()
        if i in by_index and not force:
            job.advance(f"沿用第 {i + 1} 张（已存在）")
            continue
        offset = imagegen.style_offset_for(i, count, spread)
        prompt = imagegen.build_prompt(scene_prompt, offset, i, extra)
        seed = (base_seed + i * 7919) % (2**31)
        out_path = image_dir / f"img_{i + 1:02d}.png"
        job.say(f"生成第 {i + 1}/{count} 张 · {dims[0]}×{dims[1]} · 偏移 {offset:+.2f} · {imagegen.PROVIDER_LABELS.get(provider, provider)}")
        started = time.time()
        note = ""
        res = None
        last_error = ""
        for attempt in range(2):
            try:
                res = imagegen.generate(
                    settings,
                    provider,
                    {**cfg, "model": cfg.get("model") or cfg.get("checkpoint")},
                    prompt=prompt,
                    negative=imagegen.NEGATIVE,
                    dims=dims,
                    seed=seed + attempt,
                    offset=offset,
                    palette=palette,
                    out_path=out_path,
                    on_note=lambda m: job.say(m),
                )
                break
            except Exception as exc:  # noqa: BLE001
                last_error = str(exc)[:200]
                job.say(f"第 {i + 1} 张失败（第 {attempt + 1} 次）：{last_error[:120]}")
                if attempt == 0:
                    time.sleep(2)
        if res is None:
            # never quietly swap in placeholder art: say what broke and stop
            if provider == "procedural_image":
                res = imagegen.procedural_generate(prompt, out_path, dims, seed, offset, palette)
            else:
                raise RuntimeError(
                    f"出图失败：{last_error}。"
                    "本步没有生成占位图；修好服务后可直接点「重新生成全部」。"
                )
        record = {
            "id": f"img_{i + 1:02d}",
            "index": i,
            "file": project.rel(out_path),
            "prompt": prompt,
            "prompt_en": scene_prompt,
            "salt": salt,
            "seed": seed,
            "offset": offset,
            "ratio": ratio,
            "width": dims[0],
            "height": dims[1],
            "provider": res.get("provider"),
            "style": imagegen.style_phrases(offset, i),
            "duration": round(time.time() - started, 1),
            "note": note,
            "created_at": time.time(),
        }
        images = [img for img in images if img.get("index") != i]
        images.append(record)
        images.sort(key=lambda x: x.get("index", 0))
        project.data["images"] = images
        if not project.data.get("selected_image") or project.data["selected_image"].get("index") == i:
            project.data["selected_image"] = record
        project.save()
        job.advance(f"第 {i + 1} 张完成 · {record['duration']}s")

    source = (images[0].get("provider") if images else provider) or provider
    label = imagegen.PROVIDER_LABELS.get(source, source)
    total_s = round(sum(float(img.get("duration") or 0) for img in images), 1)
    project.set_step(1, status="done", progress=100,
                     summary=f"{len(images)} 张 · {ratio} · {dims[0]}×{dims[1]} · {label} · {total_s}s")
    project.invalidate_from(1)
    return {"summary": f"{len(images)} 张场景图", "images": len(images), "provider": source}


def select_image(project, image_id: str) -> dict:
    for img in project.data.get("images") or []:
        if img.get("id") == image_id or img.get("file") == image_id:
            project.data["selected_image"] = img
            project.save()
            # picking a different reference frame does not invalidate the massing
            return img
    raise ValueError("找不到这张场景图")


def _read_image_bytes(source_path: str | None = None, raw_bytes: bytes | None = None,
                      source_url: str | None = None) -> bytes:
    """Load an image from bytes, local path, or HTTP(S) URL and validate/normalize it."""
    data: bytes
    if raw_bytes is not None:
        data = bytes(raw_bytes)
    elif source_path:
        src = Path(source_path)
        if not src.is_file():
            raise FileNotFoundError("图片不存在：" + str(src))
        data = src.read_bytes()
    elif source_url:
        import requests
        url = str(source_url).strip()
        if not (url.startswith("http://") or url.startswith("https://")):
            raise ValueError("source_url 必须以 http:// 或 https:// 开头")
        resp = requests.get(
            url, timeout=30,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) SceneForge/2.0"},
        )
        resp.raise_for_status()
        data = resp.content
    else:
        raise ValueError("必须提供 path、url 或 data_base64 之一")
    if len(data) < 64:
        raise ValueError("图片数据过小或无效")
    # Convert JPEG/WebP/etc. cleanly to PNG when Pillow can open it
    try:
        import io
        from PIL import Image
        with Image.open(io.BytesIO(data)) as im:
            buf = io.BytesIO()
            im.convert("RGBA" if im.mode in ("RGBA", "LA", "P") else "RGB").save(buf, format="PNG")
            return buf.getvalue()
    except Exception:
        return data


def update_brief(project, spec: dict) -> dict:
    """Persist flexible, demand-driven user requirements and research notes on the project."""
    current = dict(project.data.get("brief_spec") or {})
    scalar_fields = (
        "target_platform", "poly_budget", "art_style", "use_case",
        "quality_priority", "real_world_prototype", "scope_focus", "time_of_day",
    )
    for key in scalar_fields:
        if key in spec and spec[key] is not None and str(spec[key]).strip() != "":
            current[key] = str(spec[key]).strip()
    if spec.get("target_faces") is not None:
        try:
            current["target_faces"] = max(500, int(spec["target_faces"]))
        except (TypeError, ValueError):
            pass
    if isinstance(spec.get("export_formats"), list):
        current["export_formats"] = [str(x).strip() for x in spec["export_formats"] if str(x).strip()]
    if isinstance(spec.get("reference_notes"), list):
        notes = list(current.get("reference_notes") or []) if spec.get("append_notes", True) else []
        for item in spec["reference_notes"]:
            s = str(item).strip()
            if s and s not in notes:
                notes.append(s)
        current["reference_notes"] = notes
    if isinstance(spec.get("phased_plan"), list):
        current["phased_plan"] = list(spec["phased_plan"])
    if isinstance(spec.get("extra"), dict):
        extra = dict(current.get("extra") or {})
        extra.update(spec["extra"])
        current["extra"] = extra
    current.setdefault("quality_priority", "balanced")
    current["updated_at"] = time.time()
    project.data["brief_spec"] = current
    project.save()
    return current


def import_scene_image(project, source_path: str | None = None, raw_bytes: bytes | None = None,
                       prompt: str = "", label: str = "imported", select: bool = True,
                       source_url: str | None = None) -> dict:
    """Import an external, web-researched, or agent-generated concept image straight into Step 1."""
    image_dir = project.dir("images/scene")
    images = list(project.data.get("images") or [])
    next_idx = max((int(i.get("index") or 0) for i in images), default=-1) + 1
    out_path = image_dir / f"img_{next_idx + 1:02d}.png"
    out_path.write_bytes(_read_image_bytes(source_path, raw_bytes, source_url))
    width, height = 1024, 576
    try:
        from PIL import Image
        with Image.open(out_path) as im:
            width, height = im.size
    except Exception:
        pass
    record = {
        "id": f"img_{next_idx + 1:02d}",
        "index": next_idx,
        "file": project.rel(out_path),
        "prompt": prompt or project.data.get("description") or "",
        "prompt_en": prompt or "",
        "width": width,
        "height": height,
        "provider": label or "imported",
        "source_url": str(source_url or ""),
        "duration": 0.0,
        "note": "外部/联网考据参考图",
        "created_at": time.time(),
    }
    images.append(record)
    project.data["images"] = images
    if select or not project.data.get("selected_image"):
        project.data["selected_image"] = record
    project.set_step(1, status="done", progress=100,
                     summary=f"{len(images)} 张 · 已选 {record['id']}（导入）")
    project.invalidate_from(1)
    project.save()
    return record


def add_reference_media(project, *, role: str = "prototype", label: str = "",
                        source_path: str | None = None, raw_bytes: bytes | None = None,
                        source_url: str | None = None, notes: str = "",
                        target_object_id: str = "", select: bool = True) -> dict:
    """Store multi-dimensional reference assets (primary concept, layout/floor plan,
    multi-view, elevation, real-world prototype, or per-object detail photos)."""
    clean_role = str(role or "prototype").strip().lower()
    if clean_role == "primary":
        rec = import_scene_image(
            project, source_path=source_path, raw_bytes=raw_bytes, source_url=source_url,
            prompt=notes or label, label=label or "reference-primary", select=select,
        )
        return {"role": "primary", "record": rec, "abs_path": str(project.abs(rec["file"]))}

    raw = _read_image_bytes(source_path, raw_bytes, source_url)
    uploads = list(project.data.get("aux_uploads") or [])
    idx = len(uploads) + 1
    existing_ids = {u.get("id") for u in uploads}
    while f"ref_{idx:02d}" in existing_ids:
        idx += 1
    safe_role = "".join(c for c in clean_role if c.isalnum() or c in "-_")[:20] or "ref"
    safe_target = "".join(c for c in str(target_object_id or "") if c.isalnum() or c in "-_")[:24]
    stem = f"{safe_role}_{idx:02d}" + (f"_{safe_target}" if safe_target else "")
    target = project.dir("images/uploads") / f"{stem}.png"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(raw)
    width, height = 0, 0
    try:
        from PIL import Image
        with Image.open(target) as im:
            width, height = im.size
    except Exception:
        pass

    role_labels = {
        "layout_plan": "平面布局图",
        "multi_view": "多角度视图",
        "elevation": "立面结构图",
        "detail": "单体细节参考图",
        "prototype": "现实原型参考图",
    }
    disp_label = str(label or role_labels.get(clean_role, "参考资料")).strip()[:40]
    bound_ref = ""
    if safe_target:
        if safe_target.lower() == "hero":
            safe_target = "hero"
        obj_ref = project.dir("models/scene/refs") / f"{safe_target}_ref.png"
        shutil.copy2(target, obj_ref)
        bound_ref = project.rel(obj_ref)

    rec = {
        "id": f"ref_{idx:02d}",
        "role": clean_role,
        "label": disp_label,
        "file": project.rel(target),
        "name": target.name,
        "width": width,
        "height": height,
        "size": len(raw),
        "source_url": str(source_url or ""),
        "notes": str(notes or ""),
        "target_object_id": safe_target,
        "bound_ref": bound_ref,
        "created_at": time.time(),
    }
    uploads.append(rec)
    project.data["aux_uploads"] = uploads
    if safe_target:
        part_target = any(p.get("id") == safe_target for p in project.data.get("parts") or [])
        project.invalidate_from(3 if part_target else 2)
    else:
        project.save()
    return {"role": clean_role, "record": rec, "abs_path": str(target)}


def _render_blockout_artifacts(project, settings, layout: dict, cfg: dict | None = None,
                               log=lambda m: None) -> dict:
    """Render deterministic layout_map.png + Blender blockout (.blend + .jpg)."""
    cfg = cfg or {}
    plan_path = project.dir("models/blockout") / "layout.json"
    plan_path.write_text(json.dumps(layout, ensure_ascii=False, indent=2), encoding="utf-8")
    report_path = project.dir("models/blockout") / "blockout_report.json"
    blend_path = project.dir("models/blockout") / "blockout.blend"
    preview_path = project.dir("models/blockout") / "blockout.jpg"
    textures = ensure_textures(project)
    result = blender_mod.run(
        settings,
        "blockout",
        {
            "plan": str(plan_path),
            "out": str(blend_path),
            "render": str(preview_path),
            "textures": textures,
            "exterior_only": "1" if _flag(cfg, "exterior_only", True) else "0",
        },
        timeout=900,
        log=log,
    )
    report_path.write_text(json.dumps({**result, "layout": layout}, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        map_path = project.dir("images") / "layout_map.png"
        info = plans.render_layout_map(layout, f"{project.data.get('name') or '场景'} · 布局示意图", map_path)
        project.data["layout_map"] = {"file": project.rel(map_path), **info}
    except Exception as exc:  # noqa: BLE001
        log(f"布局示意图生成失败：{str(exc)[:100]}")
    blockout = {
        "blend": project.rel(blend_path),
        "preview": project.rel(preview_path),
        "report": project.rel(report_path),
        "objects": len(result.get("objects") or []),
        "seconds": result.get("seconds"),
        "source": layout.get("source"),
        "updated_at": time.time(),
    }
    project.data["blockout"] = blockout
    return blockout


def apply_custom_layout(project, settings, raw_layout: dict, normalize: bool = True,
                        render_blockout: bool = True, limit: int = 24,
                        log=lambda m: None) -> dict:
    """Inject a layout authored by an external multimodal agent or user.

    Normalises geometry & extracts parametric shells (when normalize=True),
    runs metrology calibration, preserves matching Step 3 models, and renders
    both the 2D site map and the 3D Blender blockout preview.
    """
    description = project.data.get("description", "")
    if normalize:
        layout = planner._normalize_layout(raw_layout, description, limit=max(6, min(32, int(limit))))
        layout["source"] = raw_layout.get("source") or "agent"
    else:
        layout = dict(raw_layout)
        layout.setdefault("source", "agent")
    selected = project.data.get("selected_image") or {}
    try:
        metrology.calibrate(layout, (int(selected.get("width") or 1024), int(selected.get("height") or 576)))
    except Exception as exc:  # noqa: BLE001
        log(f"尺度标定跳过：{str(exc)[:100]}")
    if not (layout.get("camera") or {}).get("lock"):
        try:
            orient_camera(layout, log)
        except Exception:
            pass
    project.data["layout"] = layout
    kept, dropped = reconcile_models(project, layout)
    blockout = {}
    if render_blockout:
        blockout = _render_blockout_artifacts(project, settings, layout, log=log)
    else:
        try:
            map_path = project.dir("images") / "layout_map.png"
            info = plans.render_layout_map(layout, f"{project.data.get('name') or '场景'} · 布局示意图", map_path)
            project.data["layout_map"] = {"file": project.rel(map_path), **info}
        except Exception:
            pass
    refresh_suggestions(project)
    project.set_step(2, status="done", progress=100,
                     summary=f"{len(layout.get('objects') or [])} 个块面 · {layout.get('source', 'agent')}")
    project.invalidate_from(2)
    project.save()
    return {"layout": layout, "blockout": blockout, "layout_map": project.data.get("layout_map"),
            "models_kept": kept, "models_dropped": dropped}


def patch_layout(project, settings, patch: dict, render_blockout: bool = False,
                 log=lambda m: None) -> dict:
    """Granularly edit layout objects / ground / palette / style without
    renumbering existing IDs or discarding finished 3D meshes on transform-only moves."""
    layout = project.data.get("layout") or {"objects": [], "camera": {}, "ground": {}, "palette": []}
    objects = list(layout.get("objects") or [])
    by_id = {str(o.get("id")): o for o in objects}
    geom_changed = False
    transform_only_ids: set[str] = set()

    # 1) Delete objects
    del_ids = {str(x) for x in (patch.get("delete_object_ids") or [])}
    if del_ids:
        objects = [o for o in objects if str(o.get("id")) not in del_ids]
        by_id = {str(o.get("id")): o for o in objects}
        project.data["models"] = [m for m in (project.data.get("models") or []) if str(m.get("id")) not in del_ids]
        geom_changed = True

    # 2) Update existing objects
    for upd in patch.get("update_objects") or []:
        oid = str(upd.get("id") or "")
        target = by_id.get(oid)
        if not target:
            continue
        before_geom = _obj_sig(target)
        for field in ("label", "category", "prim", "pos", "size", "rot", "material",
                      "detail", "user_desc", "species", "count"):
            if field in upd and upd[field] is not None:
                target[field] = upd[field]
        after_geom = _obj_sig(target)
        if before_geom == after_geom:
            transform_only_ids.add(oid)
        else:
            geom_changed = True

    # 3) Add new objects with non-colliding IDs
    used_nums = []
    for o in objects:
        s = str(o.get("id") or "")
        if s.startswith("o") and s[1:].isdigit():
            used_nums.append(int(s[1:]))
    next_num = (max(used_nums) if used_nums else len(objects)) + 1
    for item in patch.get("add_objects") or []:
        new_obj = dict(item)
        oid = str(new_obj.get("id") or "").strip()
        if not oid or oid in by_id:
            oid = f"o{next_num:02d}"
            next_num += 1
        new_obj["id"] = oid
        new_obj.setdefault("category", "prop")
        new_obj.setdefault("prim", "box")
        new_obj.setdefault("size", [1.0, 1.0, 1.0])
        new_obj.setdefault("pos", [0.0, 4.0, float(new_obj["size"][2]) * 0.5])
        new_obj.setdefault("rot", [0.0, 0.0, 0.0])
        new_obj.setdefault("material", "stone")
        objects.append(new_obj)
        by_id[oid] = new_obj
        geom_changed = True

    layout["objects"] = objects
    if isinstance(patch.get("ground"), dict):
        layout["ground"] = {**(layout.get("ground") or {}), **patch["ground"]}
    if isinstance(patch.get("palette"), list) and patch["palette"]:
        layout["palette"] = list(patch["palette"])
    if patch.get("style"):
        layout["style"] = str(patch["style"])
        for sh in layout.get("shells") or []:
            sh["style"] = layout["style"]
        if isinstance(layout.get("shell"), dict):
            layout["shell"]["style"] = layout["style"]

    project.data["layout"] = layout
    kept, dropped = reconcile_models(project, layout)
    try:
        map_path = project.dir("images") / "layout_map.png"
        info = plans.render_layout_map(layout, f"{project.data.get('name') or '场景'} · 布局示意图", map_path)
        project.data["layout_map"] = {"file": project.rel(map_path), **info}
    except Exception:
        pass
    blockout = _render_blockout_artifacts(project, settings, layout, log=log) if render_blockout else project.data.get("blockout")
    refresh_suggestions(project)
    project.invalidate_from(2 if geom_changed else 4)
    project.save()
    return {
        "layout": layout,
        "layout_map": project.data.get("layout_map"),
        "blockout": blockout,
        "models_kept": kept,
        "models_dropped": dropped,
        "transform_preserved": sorted(transform_only_ids),
    }


def patch_shell(project, index: int, patch: dict) -> dict:
    """Granularly edit a parametric architectural shell (storeys, roof, style, openings)."""
    layout = project.data.get("layout") or {}
    shells = list(layout.get("shells") or ([layout["shell"]] if layout.get("shell") else []))
    if index < 0 or index >= len(shells):
        raise IndexError(f"外壳索引越界：{index}（共 {len(shells)} 个外壳）")
    shell = dict(shells[index])
    for field in ("cx", "cy", "width", "depth", "base_z", "wall", "roof", "roof_rise", "style", "storeys", "openings"):
        if field in patch and patch[field] is not None:
            shell[field] = patch[field]
    shells[index] = shell
    layout["shells"] = shells
    layout["shell"] = shells[0] if len(shells) == 1 else None
    project.data["layout"] = layout
    project.invalidate_from(4)
    project.save()
    return shell


def set_camera(project, position=None, look_at=None, fov=None, lock: bool = True) -> dict:
    """Set and lock the scene camera so Blender blockout/integrate respect authored framing."""
    layout = project.data.setdefault("layout", {"objects": [], "camera": {}, "ground": {}, "palette": []})
    cam = dict(layout.get("camera") or {})
    if position is not None:
        cam["position"] = [round(float(v), 3) for v in list(position)[:3]]
    if look_at is not None:
        cam["look_at"] = [round(float(v), 3) for v in list(look_at)[:3]]
    if fov is not None:
        cam["fov"] = round(max(18.0, min(110.0, float(fov))), 1)
    cam["lock"] = bool(lock)
    layout["camera"] = cam
    project.invalidate_from(4)
    project.save()
    return cam


def add_part(project, spec: dict) -> dict:
    """Manually append a detail part to Step 4 without wiping existing parts."""
    parts = list(project.data.get("parts") or [])
    used = []
    for p in parts:
        s = str(p.get("id") or "")
        if s.startswith("p") and s[1:].isdigit():
            used.append(int(s[1:]))
    pid = str(spec.get("id") or "").strip()
    if not pid or any(p.get("id") == pid for p in parts):
        pid = f"p{(max(used) if used else len(parts)) + 1:02d}"
    part = {
        "id": pid,
        "name": str(spec.get("name") or spec.get("label") or pid),
        "category": str(spec.get("category") or "prop"),
        "prim": str(spec.get("prim") or "box"),
        "size": list(spec.get("size") or [0.6, 0.6, 0.6]),
        "material": str(spec.get("material") or "wood"),
        "prompt": str(spec.get("prompt") or spec.get("name") or ""),
        "placement": str(spec.get("placement") or ""),
        "anchor": str(spec.get("anchor") or ""),
        "offset": list(spec.get("offset") or [0.0, 0.0, 0.0]),
        "rot_y": float(spec.get("rot_y") or 0.0),
        "evidence": str(spec.get("evidence") or "用户/智能体指定"),
        "status": "planned",
        "file": "",
        "preview": "",
        "provider": "",
        "duration": 0,
        "attempts": 0,
        "note": "",
    }
    parts.append(part)
    project.data["parts"] = parts
    project.invalidate_from(4)
    project.save()
    return part


def rerender_integrated(project, settings, params: dict, log=lambda m: None) -> dict:
    """Fast look-dev polish on integrated/scene.blend (camera / exposure / sky / TOD)."""
    integrated = project.data.get("integrated") or {}
    blend_rel = integrated.get("blend") or "integrated/scene.blend"
    blend_abs = project.abs(blend_rel)
    if not blend_abs.is_file():
        raise RuntimeError("还没有融合后的 scene.blend，请先完成第 5 步")
    out_dir = project.dir("integrated")
    patch_file = out_dir / "rerender_patch.json"
    patch_data = dict(params or {})
    if "camera" not in patch_data and (project.data.get("layout") or {}).get("camera"):
        patch_data["camera"] = (project.data.get("layout") or {}).get("camera")
    patch_file.write_text(json.dumps(patch_data, ensure_ascii=False, indent=2), encoding="utf-8")
    tod = str(patch_data.get("time_of_day") or (settings.get("steps", {}).get("5") or {}).get("time_of_day") or "dusk")
    env_extra = dict(_hdri_env(tod, (project.data.get("layout") or {}).get("palette")) or {})
    if patch_data.get("sky_top"):
        env_extra["SF_SKY_TOP"] = str(patch_data["sky_top"])
    if patch_data.get("sky_bottom"):
        env_extra["SF_SKY_BOTTOM"] = str(patch_data["sky_bottom"])
    if patch_data.get("fog_color"):
        env_extra["SF_FOG_COLOR"] = str(patch_data["fog_color"])
    render_name = str(patch_data.get("filename") or "integrate_polish.jpg")
    render_out = out_dir / render_name
    result = blender_mod.run(
        settings,
        "rerender",
        {
            "blend": str(blend_abs),
            "patch": str(patch_file),
            "render": str(render_out),
            "env": env_extra,
        },
        timeout=300,
        log=log,
    )
    rel_preview = project.rel(render_out)
    views = list(integrated.get("views") or [])
    if rel_preview not in views:
        views.append(rel_preview)
    integrated["views"] = views
    if patch_data.get("replace_primary"):
        shutil.copy2(render_out, out_dir / "integrate.jpg")
        integrated["preview"] = project.rel(out_dir / "integrate.jpg")
    project.data["integrated"] = integrated
    project.save()
    return {"preview": rel_preview, "abs_preview": str(render_out), "seconds": result.get("seconds"), "views": views}


# ------------------------------------------------------------------- step 2
def orient_camera(layout: dict, log=lambda m: None) -> bool:
    """Put the hero camera on the side the entrance is on.

    The parametric shell builds its doors on the "front" facade (+Y in shell
    space). The planner's camera convention is the opposite (-Y, looking +Y), so
    every render showed the *back* of the building: no doors, no shopfronts, no
    awnings — the exact details that make a street read. Mirroring the camera
    across the shell is a two-line fix that affects Blender, the reference crops
    and Unreal alike.
    """
    cam = (layout or {}).get("camera") or {}
    shells = (layout or {}).get("shells") or ([layout["shell"]] if (layout or {}).get("shell") else [])
    if not cam.get("position") or not shells or cam.get("lock"):
        return False
    main = max(shells, key=lambda s: float(s.get("width") or 0) * float(s.get("depth") or 0))
    counts = {}
    for op in main.get("openings") or []:
        if float(op.get("sill") or 0.0) <= 0.05:
            side = str(op.get("side") or "")
            counts[side] = counts.get(side, 0) + 1
    if not counts:
        return False
    side = max(counts, key=counts.get)
    axis = 1 if side in ("front", "back") else 0
    want = 1.0 if side in ("front", "right") else -1.0
    center = float(main.get("cy" if axis == 1 else "cx") or 0.0)
    pos = list(cam.get("position") or [0, 0, 0])
    look = list(cam.get("look_at") or [0, 0, 0])
    if (float(pos[axis]) - center) * want >= 0:
        return False
    pos[axis] = 2 * center - float(pos[axis])
    look[axis] = 2 * center - float(look[axis])
    cam["position"] = [round(v, 3) for v in pos]
    cam["look_at"] = [round(v, 3) for v in look]
    layout["camera"] = cam
    log(f"相机已转到入口侧（{side}）")
    return True


AUX_VIEWS = [
    ("顶视布局", "top-down orthographic floor plan of the same scene, straight above, no perspective, "
                 "showing the footprint and relative positions of every building and prop"),
    ("正立面", "front elevation of the same scene, eye level, straight-on orthographic view, "
               "showing heights and widths of the buildings side by side"),
]


def _aux_views(project, settings, cfg, description: str, job, count: int = 2,
               main_abs=None) -> list[tuple[str, str]]:
    """Step 2 reads better with a plan view and an elevation next to the hero
    frame, so the model can cross-check footprints instead of guessing."""
    out: list[tuple[str, str]] = []
    # the locked multi-view set from step 1 wins over anything generated here
    for view in project.data.get("views") or []:
        if view.get("status") != "done":
            continue
        path = project.abs(view.get("file") or "")
        if path and path.is_file():
            out.append((f"{view.get('label')}视图（第 1 步定稿）", str(path)))
    if out:
        prefer = ("俯瞰", "正面", "斜侧")
        ranked = sorted(out, key=lambda v: next((i for i, k in enumerate(prefer) if k in v[0]), 99))
        return ranked[:3]
    if not bool(cfg.get("multi_view", True)):
        return out
    img_cfg = settings["steps"].get("1") or {}
    # SDXL only understands English. The Chinese brief was already rewritten for
    # step 1 and cached; reusing it here keeps the aux views in the same scene
    # instead of asking for "a street corner" in a language CLIP cannot read.
    prompt_base = str((project.data.get("image_prompt") or {}).get("prompt") or description)
    view_dir = project.dir("images/views")
    view_dir.mkdir(parents=True, exist_ok=True)
    for label, hint in AUX_VIEWS[: max(0, count)]:
        job.checkpoint()
        target = view_dir / f"{label}.png"
        if target.is_file() and target.stat().st_size > 4096:
            out.append((label, str(target)))
            continue
        job.say(f"生成辅助视图：{label}…")
        step = {
            "model": img_cfg.get("model") or settings["providers"].get("comfyui", {}).get("checkpoint"),
            "steps": max(18, int(img_cfg.get("steps") or 24)),
            "cfg": float(img_cfg.get("cfg") or 6.5),
        }
        prompt = prompt_base.strip() + ", " + hint
        seed = int(time.time() * 1000) % 100000 + len(out)
        done = False
        # structure-conditioned pass: keeps the main frame's layout
        if bool(cfg.get("controlnet", True)):
            try:
                cns = imagegen.controlnets(settings)
                if cns:
                    ctrl = view_dir / f"_canny_{main_abs.stem}.png"
                    if not ctrl.is_file() or ctrl.stat().st_size < 1024:
                        imagegen.build_canny(main_abs, ctrl)
                    imagegen.generate_controlled(
                        settings, step, str(ctrl), prompt, imagegen.NEGATIVE,
                        (768, 768), seed, target, cns[0],
                        strength=float(cfg.get("control_strength") or 0.8),
                    )
                    done = True
                    log_fn(job)(f"{label}：用 {cns[0]} 结构约束生成")
            except Exception as exc:  # noqa: BLE001
                log_fn(job)(f"{label}：ControlNet 不可用（{str(exc)[:70]}），退回普通生成")
        if not done:
            try:
                imagegen.generate(
                    settings, "comfyui", step, prompt=prompt, negative=imagegen.NEGATIVE,
                    dims=(768, 768), seed=seed, offset=0.0, palette=[],
                    out_path=target, on_note=log_fn(job),
                )
            except Exception as exc:  # noqa: BLE001
                log_fn(job)(f"辅助视图 {label} 生成失败：{str(exc)[:90]}")
                continue
        if target.is_file():
            out.append((label, str(target)))
    return out


def run_step2(project, settings, params, job) -> dict:
    cfg = step_cfg(settings, 2, params)
    description = project.data.get("description", "")
    images = project.data.get("images") or []
    selected = project.data.get("selected_image") or (images[0] if images else None)
    if not selected:
        raise RuntimeError("请先在第 1 步生成并选择一张场景图")
    project.data["selected_image"] = selected
    job.total = 4
    job.say("规划空间块面…")
    layout = None
    if (cfg.get("provider") or "") == "vision":
        image_abs = project.abs(selected.get("file") or "")
        views: list[tuple[str, str]] = []
        try:
            views = _aux_views(project, settings, cfg, description, job,
                               int(cfg.get("aux_views") or 2), main_abs=image_abs)
        except Exception as exc:  # noqa: BLE001
            log_fn(job)(f"辅助视图失败（{str(exc)[:80]}），只用主图")
        # a line-art pass of the hero frame: no GPU, helps the model read edges
        try:
            la = project.dir("images/views") / "_lineart.png"
            if not la.is_file() or la.stat().st_size < 1024:
                imagegen.build_canny(str(image_abs), la)
            if la.is_file():
                views.append(("主图线稿（结构参考：轮廓与分层）", str(la)))
        except Exception as exc:  # noqa: BLE001
            log_fn(job)(f"线稿生成失败：{str(exc)[:80]}")
        uploads = []
        for up in project.data.get("aux_uploads") or []:
            up_abs = project.abs(up.get("file") or "")
            if up_abs and up_abs.is_file():
                uploads.append((f"用户提供的{up.get('label') or '参考图'}（位置与尺寸以此为准）", str(up_abs)))
        if uploads:
            views = uploads + views
        try:
            layout = planner.vision_layout(
                settings, cfg, str(image_abs), description,
                limit=max(6, min(24, int(cfg.get("object_limit") or 16))),
                log=log_fn(job),
                aux_views=views,
            )
        except Exception as exc:  # noqa: BLE001
            job.say(f"视觉规划失败（{str(exc)[:140]}），改用本地规则布局")
    if layout is None:
        layout = planner.plan_layout(
            settings,
            cfg if (cfg.get("provider") or "") != "vision" else {**cfg, "provider": "none"},
            description,
            (cfg.get("extra_prompt") or ""),
            log=log_fn(job),
        )
    # draw the site map from this first pass, hand it back to the vision model and
    # let it fix overlaps / floating blocks before anything gets built
    if layout and layout.get("objects") and bool(cfg.get("layout_selfcheck", True)):
        try:
            check_path = project.dir("images") / "layout_check.png"
            plans.render_layout_map(layout, "布局自检 · 第一轮", check_path)
            job.say("把布局示意图交给视觉模型自检…")
            refined = planner.refine_layout(
                settings, cfg, str(check_path), layout, description,
                limit=max(6, min(24, int(cfg.get("object_limit") or 16))),
                log=log_fn(job),
            )
            if refined and refined.get("objects"):
                layout = refined
        except Exception as exc:  # noqa: BLE001
            job.say(f"布局自检跳过：{str(exc)[:100]}")
    # scale sanity: storey heights, opening sizes, camera geometry
    try:
        selected_meta = project.data.get("selected_image") or {}
        cal = metrology.calibrate(
            layout,
            (int(selected_meta.get("width") or 1024), int(selected_meta.get("height") or 576)),
        )
        job.say("尺度标定：" + metrology.summary(layout))
        for note in cal.get("adjustments") or []:
            job.say("  · " + note)
    except Exception as exc:  # noqa: BLE001
        job.say(f"尺度标定跳过：{str(exc)[:120]}")

    # the hero shot must look at the entrance, not at the back wall
    try:
        orient_camera(layout, log_fn(job))
    except Exception as exc:  # noqa: BLE001
        job.say(f"相机方位校正跳过：{str(exc)[:100]}")

    old_labels = [o.get("label") for o in (project.data.get("layout") or {}).get("objects") or []]
    new_labels = [o.get("label") for o in layout.get("objects") or []]
    project.data["layout"] = layout
    if old_labels and old_labels != new_labels:
        # geometry moved: models built from the old layout are no longer valid
        for n in (3, 4, 5):
            st = project.data.setdefault("steps", {}).setdefault(str(n), {})
            if st.get("status") == "done":
                st["status"] = "stale"
                st["summary"] = "布局已更新，需重跑"
    project.save()
    job.advance(f"布局完成：{len(layout['objects'])} 个对象（{layout.get('source')}）")
    if layout.get("details"):
        job.say(f"记录到 {len(layout['details'])} 个画面细节，将在第 4 步建成零件")
    if layout.get("forest_splits"):
        job.say(f"把 {layout['forest_splits']} 片笼统的树林拆成了按树种的独立树丛")

    plan_path = project.dir("models/blockout") / "layout.json"
    plan_path.write_text(json.dumps(layout, ensure_ascii=False, indent=2), encoding="utf-8")
    report_path = project.dir("models/blockout") / "blockout_report.json"
    blend_path = project.dir("models/blockout") / "blockout.blend"
    preview_path = project.dir("models/blockout") / "blockout.jpg"
    textures = ensure_textures(project)
    job.say("Blender 搭建简模与白色方块…")
    result = blender_mod.run(
        settings,
        "blockout",
        {
            "plan": str(plan_path),
            "out": str(blend_path),
            "render": str(preview_path),
            "textures": textures,
            "exterior_only": "1" if bool(cfg.get("exterior_only", True)) else "0",
        },
        timeout=900,
        log=log_fn(job),
    )
    report_path.write_text(json.dumps({**result, "layout": layout}, ensure_ascii=False, indent=2), encoding="utf-8")
    job.advance(f"简模完成：{len(result.get('objects') or [])} 个白块对象")
    # deterministic top-down map: the user needs to know where each object sits,
    # and no image model can be trusted for that
    try:
        map_path = project.dir("images") / "layout_map.png"
        info = plans.render_layout_map(layout, f"{project.data.get('name') or '场景'} · 布局示意图", map_path)
        project.data["layout_map"] = {"file": project.rel(map_path), **info}
        job.say(f"布局示意图已生成（{info['objects']} 个块面）")
    except Exception as exc:  # noqa: BLE001
        job.say(f"布局示意图生成失败：{str(exc)[:100]}")
    project.data["blockout"] = {
        "blend": project.rel(blend_path),
        "preview": project.rel(preview_path),
        "report": project.rel(report_path),
        "objects": len(result.get("objects") or []),
        "seconds": result.get("seconds"),
        "source": layout.get("source"),
        "updated_at": time.time(),
    }
    # a layout change only invalidates the models it actually moved: parts and
    # the integrated scene are marked stale by invalidate_from(2) below
    kept, dropped = reconcile_models(project, layout)
    if kept or dropped:
        job.say(f"模型复用检查：保留 {kept} 个已完成模型，废弃 {dropped} 个（几何已变）")
    project.save()
    job.advance("写回工程状态")
    source_label = {"llm": "大模型", "vision": "视觉重建"}.get(layout.get("source"), "启发式")
    refresh_suggestions(project)
    project.set_step(2, status="done", progress=100,
                     summary=f"{len(layout['objects'])} 个块面 · {source_label}")
    project.invalidate_from(2)
    return {"summary": f"{len(layout['objects'])} 个块面对象", "objects": len(layout["objects"]), "layout": layout}


# ------------------------------------------------------------------- step 3
SHELL_WORDS = ("墙", "楼板", "屋面板", "屋顶", "基座", "地面", "平台", "托板", "天花")


def _surface_role(obj: dict) -> str:
    """Shell surfaces (walls, slabs, roof) want a calm large-scale material;
    trim and joinery wants the small grain."""
    label = str(obj.get("label") or "")
    if any(k in label for k in SHELL_WORDS):
        return "shell"
    return "trim"


def _model_spec(obj: dict, layout: dict, cfg: dict) -> dict:
    role = _surface_role(obj)
    material = obj.get("material")
    if role == "shell":
        # walls read far better as plaster/concrete than as coarse planks
        material = "plaster" if material in (None, "", "wood") else material
    return {
        "surface": role,
        "id": obj.get("id"),
        "name": obj.get("label"),
        "label": obj.get("label"),
        "prim": obj.get("prim"),
        "size": obj.get("size"),
        "material": material,
        "detail": "，".join(x for x in [obj.get("detail"), obj.get("user_desc")] if x),
        "palette": layout.get("palette") or [],
        "faces": cfg.get("faces") or 4000,
    }


STRUCTURAL_WORDS = ("墙", "楼板", "平台", "屋顶", "基座", "地面", "栏杆", "梁", "柱", "门", "窗",
                    "格栅", "台阶", "托板", "踏", "板")


SHELL_OBJECT_WORDS = ("墙", "楼板", "屋面板", "屋顶", "基座", "平台", "托板", "格栅", "幕墙",
                      "主体", "门", "窗", "玻璃", "积雪", "山墙")


# primitives the procedural builder already renders as well as (or better than)
# image-to-3D: sending a cedar forest or a rock to Hunyuan3D costs 10-20 minutes
# on an 8 GB card and comes back worse than the generated foliage
NATIVE_PRIMS = quality.NATIVE_PRIMS


def _use_ai_model(obj: dict) -> bool:
    return str(obj.get("prim") or "box") not in NATIVE_PRIMS and not scatter.is_aggregate(obj)


def refresh_suggestions(project) -> list[dict]:
    """Record which objects the local pipeline cannot do justice to.

    The UI shows these with a "建议使用更好的模型生成" badge and a jump button to
    the cloud generator, so the user can escalate a single hero asset instead of
    the whole scene.
    """
    layout = project.data.get("layout") or {}
    items = quality.collect(layout.get("objects") or [], project.data.get("models") or [])
    project.data["suggestions"] = items
    return items


def _is_shell_object(obj: dict, shells: list[dict] | None = None) -> bool:
    """Objects the parametric shell already builds.

    Position decides now, not the label: skipping by label meant one detected
    shell suppressed every 楼/墙/屋 object in the scene, so a town turned into a
    single shed. An object is only skipped when it sits inside a shell footprint.
    """
    for shell in shells or []:
        if str(shell.get("source_id") or "") and str(shell.get("source_id")) == str(obj.get("id")):
            # this block *became* a shell: its architecture is already exact
            return True
    label = str(obj.get("label") or "")
    if not any(k in label for k in SHELL_OBJECT_WORDS):
        # furniture and props inside a building still need a real mesh
        return False
    pos = obj.get("pos") or [0, 0, 0]
    for shell in shells or []:
        try:
            if (abs(float(pos[0]) - float(shell.get("cx") or 0)) <= float(shell.get("width") or 6) / 2 + 1.0
                    and abs(float(pos[1]) - float(shell.get("cy") or 0)) <= float(shell.get("depth") or 6) / 2 + 1.0):
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def _is_structural(obj: dict) -> bool:
    """Own plan: structural parts (walls, slabs, rails, roofs) are built with
    exact geometry, not with an image-to-3D guess - faster, watertight and in
    the planned scale."""
    label = str(obj.get("label") or "")
    prim = str(obj.get("prim") or "box")
    props = ("沙发", "桌", "椅", "灯", "床", "画", "雕像", "壶")
    if prim in ("wall", "plane") and not any(k in label for k in props):
        return True
    return any(k in label for k in STRUCTURAL_WORDS)


def _generation_options(cfg: dict, faces: int, force: bool) -> dict:
    """Keep batch cache checks and the actual provider request identical."""
    overrides = {k: cfg[k] for k in (
        "octree", "steps", "guidance", "chunks", "texture", "crop",
        "target_resolution", "atlas", "remesh", "normal_map", "ao",
    ) if cfg.get(k) is not None}
    overrides["strict_assets"] = _flag(cfg, "strict_assets", True)
    return {
        "faces": int(cfg.get("faces") or faces),
        "use_texture": _flag(cfg, "use_texture", True),
        "use_pipeline": _flag(cfg, "use_pipeline", True),
        "overrides": overrides,
        "use_library": not force and _flag(cfg, "use_library", True),
    }


def _require_mesh(result: dict) -> None:
    path = Path(result.get("glb") or "")
    if not path.is_file() or path.stat().st_size < 12:
        raise RuntimeError("建模服务未输出有效的 GLB 文件")
    with path.open("rb") as mesh:
        magic = mesh.read(4)
    if magic != b"glTF":
        raise RuntimeError("建模服务未输出有效的 GLB 文件")


def generate_hero_model(project, settings, cfg: dict, job=None, force: bool = False) -> dict | None:
    """Generate the main building as one high-quality image-to-3D mesh.

    Step 3 used to skip every shell object, so the hero of the reference photo
    (a log cabin with a big glazed gable) was always a dark parametric box.
    This builds it once from a real crop of the chosen frame with TRELLIS.2,
    caches it in `project.hero` and lets step 5 swap it in for the parametric
    shell. It is opt-in via step 3 `hero`; a failed attempt never blocks the
    normal pipeline (the shell fallback stays).
    """
    log = log_fn(job) if job is not None else (lambda m: print("[hero] " + str(m), flush=True))
    prev = project.data.get("hero") or {}
    bound = _bound_references(project.data).get("hero", {})
    layout = project.data.get("layout") or {}
    shells = layout.get("shells") or ([layout["shell"]] if layout.get("shell") else [])
    if not shells:
        return None
    shell = max(shells, key=lambda s: float(s.get("width") or 0) * float(s.get("depth") or 0))
    selected = project.data.get("selected_image") or {}
    if (not force and _asset_current(project.path, prev, bound.get("id", ""))
            and (bound or prev.get("selected_id", selected.get("id")) == selected.get("id"))):
        return prev
    hero_path = project.abs(selected.get("file") or "")
    if not bound and not hero_path.is_file():
        return None

    out_dir = project.dir("models/hero")
    ref_path = Path(_reference_path(project, bound)) if bound else project.dir("models/refs") / "hero_ref.png"
    ref_source = "upload" if bound else "full_image"
    if not bound:
        box = None
        try:
            boxes = planner.project_objects(layout, int(selected.get("width") or 1024),
                                            int(selected.get("height") or 576))
            info = boxes.get(str(shell.get("source_id") or "")) or {}
            box = info.get("box")
        except Exception as exc:  # noqa: BLE001
            log(f"主体投影失败，改用整图：{str(exc)[:80]}")
        try:
            if box and len(box) >= 4:
                x0, y0, x1, y1 = [float(v) for v in box[:4]]
                pad = 0.16 * max(x1 - x0, y1 - y0)
                W, H = int(selected.get("width") or 1024), int(selected.get("height") or 576)
                padded = [max(0.0, x0 - pad), max(0.0, y0 - pad),
                          min(float(W), x1 + pad), min(float(H), y1 + pad)]
                modelgen.crop_reference(str(hero_path), padded, ref_path, size=768)
                ref_source = "crop"
                log("主体建筑参考图：从原图裁出并外扩 16%")
            else:
                shutil.copy2(str(hero_path), ref_path)
                ref_source = "full_image"
                log("主体建筑参考图：使用整张原图")
        except Exception as exc:  # noqa: BLE001
            log(f"参考图裁剪失败：{str(exc)[:100]}")
            shutil.copy2(str(hero_path), ref_path)
    if not ref_path.is_file():
        return None

    storeys = [max(1.8, float(h)) for h in (shell.get("storeys") or [3.0])]
    size = [float(shell.get("width") or 8.0), float(shell.get("depth") or 6.0),
            sum(storeys) + float(shell.get("roof_rise") or 1.2)]
    # Dynamically derive hero prompt & metadata from the actual project/shell
    # instead of hardcoding a log cabin for every scene!
    src_obj = next((o for o in (layout.get("objects") or [])
                    if str(o.get("id") or "") == str(shell.get("source_id") or "")), {})
    hero_label = str(src_obj.get("label") or layout.get("title") or "主体建筑").strip()
    desc_text = str(project.data.get("description") or "").strip()
    prompt_en = str((project.data.get("image_prompt") or {}).get("prompt") or "").strip()
    style = str(shell.get("style") or layout.get("style") or "townhouse")
    roof_kind = str(shell.get("roof") or "gable")
    mat_kind = str(src_obj.get("material") or ("wood" if style == "rustic" else ("metal" if style == "industrial" else "stone")))
    storey_desc = f"{len(storeys)}-storey" if len(storeys) > 1 else "single-storey"
    hero_name = (
        f"a complete {storey_desc} {style} building with a {roof_kind} roof"
        if not prompt_en else prompt_en[:110]
    )
    hero_detail = ", ".join(x for x in [
        str(src_obj.get("detail") or "").strip(),
        str(src_obj.get("user_desc") or "").strip(),
        desc_text[:120],
    ] if x)
    hero_provider = str(cfg.get("provider") or "trellis").lower()
    if hero_provider not in ("trellis", "tripo", "hunyuan"):
        hero_provider = "trellis"
    spec = {
        "id": "hero",
        "name": hero_name,
        "label": hero_label,
        "prim": "box",
        "size": [round(v, 2) for v in size],
        "material": mat_kind,
        "detail": hero_detail or hero_name,
        "palette": layout.get("palette") or [],
        "faces": int(cfg.get("faces") or 80000),
    }
    if cfg.get("seed") is not None:
        spec["seed"] = int(cfg["seed"])
    started = time.time()
    result = modelgen.generate(
        settings, hero_provider, spec, "model", out_dir, ensure_textures(project),
        log=log, strict=True, ref_image=str(ref_path),
        **_generation_options({**cfg, "use_pipeline": False}, 80000, force),
    )
    if result.get("provider") not in ("trellis", "tripo", "hunyuan", "library") or not result.get("glb"):
        log(f"{hero_label} 未走 AI 3D，保留参数化外壳：" + " / ".join(
            str(n) for n in (result.get("notes") or [])[:2]))
        return None
    _require_mesh(result)
    record = {
        "file": project.rel(Path(result["glb"])),
        "preview": project.rel(Path(result["preview"])) if result.get("preview") else "",
        "label": hero_label,
        "provider": result.get("provider"),
        "faces": result.get("faces"),
        "verts": result.get("verts"),
        "notes": result.get("notes") or [],
        "source": ref_source,
        "reference_id": bound.get("id", ""),
        "selected_id": selected.get("id"),
        "size": spec["size"],
        "seconds": round(time.time() - started, 1),
        "updated_at": time.time(),
    }
    project.data["hero"] = record
    project.save()
    log(f"{hero_label}生成完成 · {record['seconds']}s · {record['faces']} 面")
    return record


def run_step3(project, settings, params, job) -> dict:
    cfg = step_cfg(settings, 3, params)
    layout = project.data.get("layout") or {}
    objects = layout.get("objects") or []
    if not objects:
        raise RuntimeError("没有块面布局，请先完成第 2 步")
    provider = cfg.get("provider") or "procedural"
    force = _flag(params, "force", False)
    only = params.get("model_ids") or []
    if "model_ids" in params and not only:
        raise ValueError("model_ids 不能为空，处理全部对象时请省略该字段")
    unknown = set(only) - {o["id"] for o in objects} - {"hero"}
    if unknown:
        raise ValueError("布局中找不到模型 " + ", ".join(sorted(unknown)))
    existing = {m.get("id"): m for m in project.data.get("models") or []}
    all_targets = [o for o in objects if (not only or o["id"] in only)]
    # the shell owns walls/slabs/roof/doors/windows, so do not model them with AI
    shell_specs = layout.get("shells") or ([layout["shell"]] if layout.get("shell") else [])
    targets = [o for o in objects if (not only or o["id"] in only) and not _is_shell_object(o, shell_specs)]
    native = [o for o in targets if not _use_ai_model(o)]
    if native:
        labels = "、".join(o.get("label") or o["id"] for o in native[:4])
        job.say(f"{len(native)} 个植被/地形/薄片走程序化几何（不占 3D 生成）：{labels}")
        targets = [o for o in targets if _use_ai_model(o)]
    if len(all_targets) != len(targets):
        job.say(f"共跳过 {len(all_targets) - len(targets)} 个对象（外壳 {len(all_targets) - len(targets) - len(native)} · 程序化 {len(native)}）")
    job.total = max(1, len(targets))
    built = 0
    failed = []
    # keep only records for valid non-shell/non-native layout objects; when `only`
    # (single-model regeneration) is set, NEVER drop the other finished models!
    all_valid_ids = {
        o["id"] for o in objects
        if not _is_shell_object(o, shell_specs) and _use_ai_model(o)
    }
    models: list[dict] = [m for m in (project.data.get("models") or [])
                          if m.get("id") in all_valid_ids or m.get("source") == "imported"]
    project.data["models"] = models
    if not models:
        # the old assemble preview belongs to a run whose models no longer exist
        project.data["models_preview"] = {}

    brief_spec = project.data.get("brief_spec") or {}
    if not params.get("faces") and brief_spec.get("target_faces"):
        cfg["faces"] = int(brief_spec["target_faces"])
    references = _bound_references(project.data)
    options = _generation_options(cfg, 4000, force)
    todo = []
    specs = {}
    for obj in targets:
        oid = obj["id"]
        bound = references.get(str(oid), {})
        prev = existing.get(oid) or {}
        if (not force and not only and not params.get("force_ai")
                and _model_current(project.path, prev, obj, bound.get("id", ""), provider)):
            job.advance(f"{obj['label']} 已存在，跳过")
            continue
        todo.append(obj)
        spec = _model_spec(obj, layout, cfg)
        if cfg.get("seed") is not None:
            spec["seed"] = int(cfg["seed"])
        if bound and provider in ("hunyuan", "tripo", "trellis"):
            spec["ref_image"] = _reference_path(project, bound)
        specs[oid] = spec
    textures = ensure_textures(project) if todo else ""
    use_catalog = _flag(cfg, "use_catalog", True)
    catalog_hits: dict[str, dict] = {}
    if use_catalog and not params.get("force_ai"):
        _, used_cat = catalog_inject.attach_objects(todo, True)
        for row in used_cat:
            obj_match = next((o for o in targets if o.get("id") == row.get("id")), None)
            # Never replace an object with a generic catalog prop when the user/agent
            # attached a dedicated real-world detail reference photo for it.
            if obj_match and not _is_structural(obj_match) and str(obj_match["id"]) not in references:
                catalog_hits[str(row["id"])] = row

    if todo and provider in ("hunyuan", "tripo", "trellis"):
        refs_dir = project.dir("models/scene/refs")
        candidates = [o for o in todo if str(o["id"]) not in catalog_hits
                      and (params.get("force_ai") or not _is_structural(o))
                      and not modelgen.is_flat_asset(o)]
        pending = [o for o in candidates if not specs[o["id"]].get("ref_image")]
        if pending:
            # 1) real crop from the frame the user picked  2) text-to-image fallback
            selected = project.data.get("selected_image") or {}
            hero = project.abs(selected.get("file") or "")
            boxes: dict = {}
            ref_mode = str(cfg.get("reference_mode") or "crop")
            if ref_mode == "crop" and hero and Path(hero).is_file():
                try:
                    boxes = planner.project_objects(
                        layout, int(selected.get("width") or 1024), int(selected.get("height") or 576)
                    )
                except Exception as exc:  # noqa: BLE001
                    log_fn(job)(f"投影裁剪失败，退回生成参考图：{str(exc)[:90]}")
                CROP_OK = ("楼", "屋", "房", "主体", "体块", "建筑", "墙", "幕", "台", "梯", "柱",
                           "桥", "塔", "仓", "店", "门", "石", "岩", "树", "山", "棚", "架", "梁", "顶", "板")
                CROP_BAD = ("室内", "沙发", "桌", "椅", "灯", "床", "柜", "画", "垫", "毯", "盆栽")
                got = 0
                for obj in pending:
                    job.checkpoint()
                    info = boxes.get(obj["id"])
                    if not info:
                        continue
                    label = str(obj.get("label") or "")
                    box = info["box"]
                    if any(b in label for b in CROP_BAD) or not any(k in label for k in CROP_OK):
                        continue
                    if min(box[2] - box[0], box[3] - box[1]) < 200:
                        continue
                    # A tall thin structure cropped out of a wide frame is why
                    # the chimney came back as a giant fireplace with a firebox.
                    # Let the text-to-image reference draw a clean isolated
                    # column instead; the planned size still constrains it.
                    try:
                        sz = [float(v) for v in (obj.get("size") or [1, 1, 1])[:3]]
                        if len(sz) == 3 and sz[2] > 2.2 * max(sz[0], sz[1]):
                            continue
                    except Exception:
                        pass
                    target = refs_dir / f"{obj['id']}_crop.png"
                    try:
                        modelgen.crop_reference(hero, info["box"], target)
                        specs[obj["id"]]["ref_image"] = str(target)
                        got += 1
                    except Exception as exc:  # noqa: BLE001
                        log_fn(job)(f"{obj['label']} 裁剪失败：{str(exc)[:80]}")
                if got:
                    job.say(f"从选中场景图裁出 {got}/{len(pending)} 张真实参考图")
        ai_todo = [specs[o["id"]] for o in candidates
                   if modelgen.needs_generation(settings, provider, specs[o["id"]], "model", **options)]
        leftover = [s for s in ai_todo if not s.get("ref_image")
                    and not modelgen.reference_cached(s, refs_dir / f"{s['id']}_ref.png")]
        if leftover:
            job.say(f"再批量生成 {len(leftover)} 张参考图…")
            resources.bring(settings, "comfy", log_fn(job))
            for spec in leftover:
                job.checkpoint()
                ref = modelgen.generate_reference(settings, spec, refs_dir / f"{spec['id']}_ref.png", log=log_fn(job))
                if not ref.get("path") and options["overrides"]["strict_assets"]:
                    raise RuntimeError(f"{spec['label']} 参考图失败：{ref.get('error') or '缺少图像'}")
            if provider != "trellis":
                modelgen.free_comfy(settings, log_fn(job))
        if ai_todo and provider == "hunyuan":
            resources.bring(settings, "hunyuan", log_fn(job))
        elif ai_todo and provider == "trellis" and not leftover:
            resources.bring(settings, "comfy", log_fn(job))

    for obj in todo:
        job.checkpoint()
        job.say(f"生成模型 {obj['id']} · {obj['label']}")
        started = time.time()
        spec = specs[obj["id"]]
        out_dir = project.dir(f"models/scene/{obj['id']}")
        preview = out_dir / f"{obj['id']}.jpg"
        # Instant catalog adoption: reuse verified CC0/PBR catalog mesh without GPU wait
        cat_hit = catalog_hits.get(str(obj["id"]))
        if cat_hit and not params.get("force_ai") and Path(cat_hit["model"]).is_file():
            dst_glb = out_dir / f"{obj['id']}.glb"
            shutil.copy2(cat_hit["model"], dst_glb)
            src_prev = Path(cat_hit["model"]).with_name("preview.jpg")
            if src_prev.is_file():
                shutil.copy2(src_prev, preview)
            record = {
                "id": obj["id"],
                "label": obj["label"],
                "prim": obj.get("prim"),
                "size": obj.get("size"),
                "pos": obj.get("pos"),
                "rot": obj.get("rot"),
                "material": obj.get("material"),
                "file": project.rel(dst_glb),
                "preview": project.rel(preview) if src_prev.is_file() else "",
                "provider": "catalog",
                "source": "catalog",
                "catalog_id": cat_hit["asset"],
                "sig": _obj_sig(obj),
                "notes": [f"直接采用通用资产库：{cat_hit['asset']}（免 GPU 等待）"],
                "desc": obj.get("user_desc") or "",
                "duration": round(time.time() - started, 1),
                "status": "done",
                "updated_at": time.time(),
            }
            built += 1
            models = [m for m in models if m.get("id") != obj["id"]]
            models.append(record)
            project.data["models"] = models
            project.save()
            job.advance(f"{obj['label']} 命中通用资产库（{cat_hit['asset']}）")
            continue
        attempts = 0
        obj_provider = provider
        if provider in ("hunyuan", "tripo", "trellis") and _is_structural(obj) and not params.get("force_ai"):
            obj_provider = "procedural"
            job.say(f"{obj['label']}：结构件走精确建模，不占用 3D 生成")
        while True:
            attempts += 1
            result = modelgen.generate(
                settings, obj_provider,
                spec if attempts == 1 else {**spec, "seed": int(spec.get("seed") or 3) + 137 * attempts},
                "model", out_dir, textures, log=log_fn(job), **options,
            )
            _require_mesh(result)
            faces = int(result.get("faces") or 0)
            verts = int(result.get("verts") or 0)
            if (result.get("provider") in ("hunyuan", "trellis") and spec.get("seed") is None
                    and (faces < 300 or verts < 80) and attempts < 2):
                # obvious dud (empty or collapsed mesh): one retry with a new seed
                log_fn(job)(f"{obj['label']} 质量门未过（{faces} 面），换种子重试")
                continue
            shape = quality.shape_report(result.get("dims"))
            if shape.get("thin") and attempts < 2:
                # a relief is a real output of the model, not a crash: retrying
                # with another seed usually returns another relief, so keep this
                # one but flag it for the cloud suggestion instead
                dims_list = shape.get("dims") or [0.0]
                log_fn(job)(f"{obj['label']} 结果是薄片（最薄 %.2f m），已标记建议云端生成" %
                            min(float(v) for v in dims_list))
            result["shape"] = shape
            result["quality"] = {"attempts": attempts, "faces": faces, "verts": verts,
                                 "passed": faces >= 300 and verts >= 80,
                                 "thin": bool(shape.get("thin"))}
            break

        try:
            record = {
                "id": obj["id"],
                "label": obj["label"],
                "prim": obj.get("prim"),
                "size": obj.get("size"),
                "pos": obj.get("pos"),
                "rot": obj.get("rot"),
                "material": obj.get("material"),
                "file": project.rel(Path(result["glb"])) if result.get("glb") else "",
                "preview": project.rel(preview) if result.get("preview") and preview.is_file() else "",
                "provider": result.get("provider"),
                "source": result.get("source"),
                "reference_id": references.get(str(obj["id"]), {}).get("id", ""),
                "faces": result.get("faces"),
                "verts": result.get("verts"),
                "sig": _obj_sig(obj),
                "quality": result.get("quality") or {},
                "shape": result.get("shape") or {},
                "notes": result.get("notes") or [],
                "desc": obj.get("user_desc") or "",
                "duration": round(time.time() - started, 1),
                "status": "done",
                "updated_at": time.time(),
            }
            built += 1
            job.advance(f"{obj['label']} 完成 · {record['duration']}s · {record['faces']} 面")
        except Exception as exc:  # noqa: BLE001
            record = {
                "id": obj["id"],
                "label": obj["label"],
                "prim": obj.get("prim"),
                "size": obj.get("size"),
                "pos": obj.get("pos"),
                "rot": obj.get("rot"),
                "material": obj.get("material"),
                "file": "",
                "preview": project.rel(preview) if preview.is_file() else "",
                "provider": provider,
                "duration": round(time.time() - started, 1),
                "status": "error",
                "error": str(exc)[:400],
                "desc": obj.get("user_desc") or "",
                "updated_at": time.time(),
            }
            failed.append(obj["id"])
            job.say(f"{obj['label']} 失败：{str(exc)[:160]}")
            job.advance()
        models = [m for m in models if m.get("id") != obj["id"]]
        models.append(record)
        project.data["models"] = models
        project.save()

    ready = [m for m in models if m.get("status") == "done"]
    project.clear_problems(3)
    for mid in failed:
        bad = next((m for m in models if m.get("id") == mid), {})
        project.add_problem(3, "model", f"{bad.get('label') or mid}：{(bad.get('error') or '生成失败')[:160]}")
    reused = [m for m in ready if m.get("provider") == "library"]
    if reused:
        job.say(f"资产库复用 {len(reused)} 个模型，未占用显存")
    preview = project.data.get("models_preview") or {}
    if todo or (ready and not project.abs(preview.get("preview") or "").is_file()):
        job.advance("汇总场景预览…")
        preview = _assemble_models_preview(project, settings, job)
    if preview:
        project.data["models_preview"] = preview
        project.save()
    refresh_suggestions(project)
    # Hero pass: one high-quality mesh for the main building, cached in
    # project.hero. Step 5 swaps it in for the parametric shell when ready.
    # Never launch GPU AI-3D for the hero during procedural-only runs unless
    # explicitly requested via params['hero']=True or model_ids=['hero'].
    want_hero = _flag(cfg, "hero", True) and (
        provider in ("trellis", "tripo", "hunyuan")
        or params.get("hero") is True
        or "hero" in only
    )
    requested_hero = params.get("hero") is True or "hero" in only
    previous_hero = project.data.get("hero")
    if want_hero and (shell_specs or requested_hero) and (not only or "hero" in only):
        try:
            if not generate_hero_model(project, settings, cfg, job, force=force) and requested_hero:
                raise RuntimeError("缺少建筑外壳、主体参考图或有效的主体模型")
        except Exception as exc:  # noqa: BLE001 - the shell fallback must still work
            job.say(f"主体建筑高质量生成跳过：{str(exc)[:140]}")
            if requested_hero:
                failed.append("hero")
                project.add_problem(3, "model", f"hero：{str(exc)[:160]}")
    project.set_step(3, status="done" if not failed else "error",
                     progress=100,
                     summary=f"{len(ready)}/{len(objects)} 个模型已替换",
                     error=("失败：" + ", ".join(failed)) if failed else "")
    if todo or project.data.get("hero") != previous_hero:
        project.invalidate_from(3)
    return {
        "summary": f"{len(ready)}/{len(objects)} 个模型",
        "built": built,
        "failed": failed,
        "preview": preview,
        "models": models,
    }


def _assemble_models_preview(project, settings, job) -> dict:
    layout = project.data.get("layout") or {}
    models = [m for m in project.data.get("models") or [] if m.get("status") == "done" and m.get("file")]
    if not models:
        return {}
    manifest = {
        "models": [
            {
                "id": m["id"],
                "label": m["label"],
                "file": str(project.abs(m["file"])),
                "size": m.get("size") or [1, 1, 1],
                "pos": m.get("pos") or [0, 0, 0],
                "rot": m.get("rot") or [0, 0, 0],
            }
            for m in models
        ],
        "parts": [],
        "ground": {**(layout.get("ground") or {}),
                   "material": _ground_material(project, layout)},
        "layout_material": layout.get("ground") or {},
        "camera": layout.get("camera") or {},
        "shell": layout.get("shell") or None,
    }
    textures = ensure_textures(project)
    out_dir = project.dir("models/scene")
    manifest_path = out_dir / "assemble.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        result = blender_mod.run(
            settings,
            "integrate",
            {
                "manifest": str(manifest_path),
                "out-dir": str(out_dir),
                "textures": textures,
                "render": str(out_dir / "scene.jpg"),
                "blend": str(out_dir / "scene.blend"),
                "views": 1,
            },
            timeout=900,
            log=log_fn(job),
        )
    except Exception as exc:  # noqa: BLE001
        job.say("场景预览渲染失败：" + str(exc)[:160])
        return {}
    return {
        "blend": project.rel(out_dir / "scene.blend"),
        "preview": project.rel(out_dir / "scene.jpg"),
        "views": [project.rel(p) for p in (result.get("views") or [])],
        "manifest": project.rel(manifest_path),
    }


def regenerate_model(project, settings, model_id: str, params, job) -> dict:
    return run_step3(project, settings, {**params, "model_ids": [model_id], "force": True}, job)


# ------------------------------------------------------------------- step 4
def plan_step4(project, settings, params, job) -> dict:
    cfg = step_cfg(settings, 4, params)
    layout = project.data.get("layout") or {}
    if not layout.get("objects"):
        raise RuntimeError("请先完成第 2 步的简模搭建")
    limit = max(1, min(30, int(cfg.get("limit") or 20)))
    job.total = 3
    job.say("分析场景需要的细节零件…")
    plan = planner.plan_parts(
        settings, cfg, project.data.get("description", ""), layout, limit,
        (cfg.get("extra_prompt") or ""), log=log_fn(job),
    )
    # Prose "detail" fields never became geometry. Ask the vision model to point
    # at the actual small things in the chosen frame and put those parts first;
    # generic filler only fills what is left of the budget.
    selected = project.data.get("selected_image") or {}
    hero = project.abs(selected.get("file") or "")
    if hero and Path(hero).is_file():
        try:
            vision_cfg = settings.get("steps", {}).get("2") or cfg
            grounded = planner.vision_parts(
                settings, vision_cfg, str(hero), project.data.get("description", ""),
                layout, min(18, limit), log=log_fn(job),
            )
            if grounded and grounded.get("parts"):
                # Only what the model can actually point at in the frame. Merging
                # the heuristic/LLM filler back in is exactly how 晾衣绳 / 水井
                # ended up in a mountain cabin that never had them.
                kept = planner.filter_grounded_parts(
                    grounded["parts"], project.data.get("description", ""), layout,
                    require_evidence=True)
                if kept:
                    plan = {"parts": kept, "source": "vision"}
                    job.say(f"画面细节已采用 {len(kept)} 个（剔除 "
                            f"{len(grounded['parts']) - len(kept)} 个无证据/幻觉件）")
                else:
                    job.say("画面细节缺少位置证据，保留通用零件清单")
        except Exception as exc:  # noqa: BLE001
            job.say(f"细节提取跳过：{str(exc)[:100]}")
    # Even the fallback list must not invent props the brief never mentions.
    plan = {**plan, "parts": planner.filter_grounded_parts(
        plan.get("parts") or [], project.data.get("description", ""), layout)}
    parts = []
    for p in plan.get("parts") or []:
        parts.append(
            {
                **p,
                "status": "planned",
                "file": "",
                "preview": "",
                "provider": "",
                "duration": 0,
                "attempts": 0,
                "note": "",
            }
        )
    project.data["parts"] = parts
    project.data["placement"] = {}
    project.save()
    job.advance(f"零件清单完成：{len(parts)} 个（{plan.get('source')}）")
    out = project.dir("models/parts") / "parts_plan.json"
    out.write_text(json.dumps({"parts": parts, "source": plan.get("source")}, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    source_label = {"llm": "大模型", "vision": "视觉识别"}.get(plan.get("source"), "启发式")
    project.set_step(4, status="planned", progress=0,
                     summary=f"已规划 {len(parts)} 个零件 · 待批量建模（{source_label}）")
    job.advance("写回零件清单")
    return {"summary": f"{len(parts)} 个零件", "parts": parts, "source": plan.get("source")}


def _part_spec(part: dict, layout: dict, cfg: dict) -> dict:
    return {
        "id": part["id"],
        "name": part["name"],
        "label": part["name"],
        "prim": part.get("prim") or "box",
        "size": part.get("size") or [0.6, 0.6, 0.6],
        "material": part.get("material") or "wood",
        "detail": part.get("prompt") or part["name"],
        "palette": layout.get("palette") or [],
        "faces": cfg.get("faces") or 2500,
    }


def run_step4(project, settings, params, job) -> dict:
    cfg = step_cfg(settings, 4, params)
    parts = project.data.get("parts") or []
    only = params.get("part_ids") or []
    if "part_ids" in params and not only:
        raise ValueError("part_ids 不能为空，处理全部零件时请省略该字段")
    unknown = set(only) - {p["id"] for p in parts}
    if unknown:
        raise ValueError("清单中找不到零件 " + ", ".join(sorted(unknown)))
    if not parts:
        plan_step4(project, settings, params, job)
        parts = project.data.get("parts") or []
        if not parts:
            raise RuntimeError("零件清单为空")
    provider = (params.get("provider") or cfg.get("provider") or "procedural")
    force = _flag(params, "force", False)
    references = _bound_references(project.data)
    targets = [p for p in parts if (not only or p["id"] in only)]
    todo = [p for p in targets if force or only or p.get("status") != "done"
            or not _asset_current(project.path, p, references.get(str(p["id"]), {}).get("id", ""), provider)]
    textures = ensure_textures(project) if todo else ""
    options = _generation_options(cfg, 2500, force)
    specs = {p["id"]: _part_spec(p, project.data.get("layout") or {}, cfg) for p in todo}
    for spec in specs.values():
        if cfg.get("seed") is not None:
            spec["seed"] = int(cfg["seed"])
        bound = references.get(str(spec["id"]))
        if bound and provider in ("hunyuan", "tripo", "trellis"):
            spec["ref_image"] = _reference_path(project, bound)
    job.total = len(todo)
    job.meta["started"] = time.time()
    durations: list[float] = []
    failed: list[str] = []
    parts_dir = project.dir("models/parts")

    use_catalog = _flag(cfg, "use_catalog", True)
    catalog_part_hits: dict[str, dict] = {}
    if use_catalog and not params.get("force_ai"):
        _, used_pcat = catalog_inject.attach_parts([p for p in todo if str(p["id"]) not in references], True)
        for row in used_pcat:
            catalog_part_hits[str(row["id"])] = row

    # --- pass 1: every reference image, while ComfyUI owns the card ----------
    # On 8 GB, alternating "make one reference (ComfyUI) -> make one mesh
    # (Hunyuan3D)" per prop reloads a model every single time and usually OOMs.
    # The image half therefore finishes first, then the whole card changes hands.
    ai_todo = [s for s in specs.values() if str(s["id"]) not in catalog_part_hits
               and modelgen.needs_generation(settings, provider, s, "part", **options)]
    pending_refs = [s for s in ai_todo if not s.get("ref_image")]
    ref_failures = set()
    if pending_refs:
        job.say(f"参考图阶段：{len(pending_refs)} 个零件（图像模型独占显存）")
        refs = modelgen.prepare_references(
            settings, pending_refs, parts_dir / "refs", log=log_fn(job),
            keep_comfy=(provider == "trellis"),
        )
        job.say(f"参考图完成：新生成 {refs.get('generated', 0)}，缓存 {refs.get('cached', 0)}，"
                f"失败 {len(refs.get('failed') or [])}")
        if refs.get("failed"):
            ref_failures = set(refs["failed"])
    if provider in ("hunyuan", "trellis") and any(s["id"] not in ref_failures for s in ai_todo):
        resources.bring(settings, "comfy" if provider == "trellis" else "hunyuan", log_fn(job))

    for part in todo:
        job.checkpoint()
        part["status"] = "building"
        project.data["parts"] = parts
        project.save()
        started = time.time()
        job.say(f"建模 {part['id']} · {part['name']}（{len(durations) + 1}/{len(todo)}）")
        spec = specs[part["id"]]
        out_dir = parts_dir / part["id"]
        out_dir.mkdir(parents=True, exist_ok=True)
        preview = out_dir / f"{part['id']}.jpg"
        cat_hit = catalog_part_hits.get(str(part["id"]))
        if cat_hit and Path(cat_hit["model"]).is_file():
            dst_glb = out_dir / f"{part['id']}.glb"
            shutil.copy2(cat_hit["model"], dst_glb)
            src_prev = Path(cat_hit["model"]).with_name("preview.jpg")
            if src_prev.is_file():
                shutil.copy2(src_prev, preview)
            part.pop("error", None)
            part.pop("reference_id", None)
            part.update({
                "status": "done",
                "file": project.rel(dst_glb),
                "preview": project.rel(preview) if src_prev.is_file() else "",
                "provider": "catalog",
                "catalog_id": cat_hit["asset"],
                "notes": [f"直接复用通用资产库：{cat_hit['asset']}"],
                "duration": round(time.time() - started, 1),
                "attempts": int(part.get("attempts") or 0) + 1,
                "updated_at": time.time(),
            })
            durations.append(part["duration"])
            project.data["parts"] = parts
            project.save()
            job.advance(f"{part['name']} 命中资产库（{cat_hit['asset']}）")
            continue
        try:
            if part["id"] in ref_failures and options["overrides"]["strict_assets"]:
                raise RuntimeError("参考图生成失败，请检查图像服务或绑定参考图")
            result = modelgen.generate(
                settings, provider, spec, "part", out_dir, textures,
                log=log_fn(job), **options,
            )
            _require_mesh(result)
            part.pop("catalog_id", None)
            part.pop("error", None)
            part.update(
                {
                    "status": "done",
                    "file": project.rel(Path(result["glb"])) if result.get("glb") else "",
                    "preview": project.rel(preview) if result.get("preview") and preview.is_file() else "",
                    "provider": result.get("provider"),
                    "reference_id": references.get(str(part["id"]), {}).get("id", ""),
                    "faces": result.get("faces"),
                    "verts": result.get("verts"),
                    "notes": result.get("notes") or [],
                    "duration": round(time.time() - started, 1),
                    "attempts": int(part.get("attempts") or 0) + 1,
                    "updated_at": time.time(),
                }
            )
            durations.append(part["duration"])
        except Exception as exc:  # noqa: BLE001
            part.update(
                {
                    "status": "error",
                    "error": str(exc)[:300],
                    "duration": round(time.time() - started, 1),
                    "attempts": int(part.get("attempts") or 0) + 1,
                    "updated_at": time.time(),
                }
            )
            failed.append(part["id"])
        project.data["parts"] = parts
        project.save()
        ok_label = "完成" if part.get("status") == "done" else "失败"
        avg = f" · 平均 {sum(durations) / len(durations):.1f}s" if durations else ""
        job.advance(f"{part['name']} {ok_label} · {part.get('duration')}s{avg}")

    done = [p for p in parts if p.get("status") == "done"]
    project.clear_problems(4)
    for item in parts:
        if item.get("status") == "error":
            project.add_problem(4, "part", f"{item.get('name') or item.get('id')}：{(item.get('error') or '建模失败')[:160]}")
    reused_parts = [p for p in done if p.get("provider") == "library"]
    total_seconds = round(time.time() - job.meta.get("started", time.time()), 1)
    status = "done" if not failed and len(done) == len(parts) else ("error" if failed else "planned")
    summary = f"{len(done)}/{len(parts)} 个零件完成 · 用时 {total_seconds}s"
    if durations:
        summary += f" · 平均 {sum(durations) / len(durations):.1f}s/个"
    project.set_step(4, status="done" if status == "done" else ("error" if failed else "planned"),
                     progress=100 if not failed else round(100 * len(done) / max(len(parts), 1)),
                     summary=summary, error=("失败：" + ", ".join(failed)) if failed else "")
    if todo:
        project.invalidate_from(4)
    return {"summary": summary, "done": len(done), "failed": failed, "seconds": total_seconds}


def regenerate_part(project, settings, part_id: str, params, job) -> dict:
    return run_step4(project, settings, {**params, "part_ids": [part_id], "force": True}, job)


def delete_part(project, part_id: str) -> dict:
    parts = [p for p in project.data.get("parts") or [] if p["id"] != part_id]
    project.data["parts"] = parts
    project.invalidate_from(4)
    project.save()
    return {"parts": parts}


def update_part(project, part_id: str, patch: dict) -> dict:
    for part in project.data.get("parts") or []:
        if part["id"] == part_id:
            before = _part_spec(part, {}, {})
            for key in ("name", "placement", "prompt", "material", "prim", "size", "anchor", "offset"):
                if key in patch and patch[key] is not None:
                    part[key] = patch[key]
            if before != _part_spec(part, {}, {}):
                part.update(status="planned", file="", preview="", provider="")
                part.pop("catalog_id", None)
                project.invalidate_from(3)
            part["updated_at"] = time.time()
            project.invalidate_from(4)
            project.save()
            return part
    raise ValueError("找不到零件：" + part_id)


# ------------------------------------------------------------------- step 5
HDRI_BY_TOD = {
    # "venice_sunset" used to be the dusk default. That HDRI literally contains
    # Venetian brick facades, which is why the street view of a mountain cabin
    # grew a European town behind it. Every daylight preset now uses a natural,
    # building-free sky; the HDRI is used for lighting only (see _world_hdri).
    "dawn": ("spruit_sunrise", 0.50, 40),
    "noon": ("kloofendal_48d_partly_cloudy_puresky", 0.40, 120),
    "dusk": ("spruit_sunrise", 0.55, 200),
    "golden": ("spruit_sunrise", 0.62, 210),
    "night": ("moonless_golf", 0.30, 0),
}

# Camera-visible gradient sky. Keeping the visible sky separate from the
# environment map means no HDRI content can leak into the frame at all.
TOD_SKY = {
    "dawn": ("#4a5b72", "#e8a873"),
    "noon": ("#6f8ba6", "#c9d8e2"),
    "dusk": ("#3a4a5c", "#e9a35c"),
    "golden": ("#3a4258", "#f0b06a"),
    "night": ("#101828", "#2b3a52"),
}


def _restore_procedural_textures(project) -> None:
    """Switch back to the procedural set: park the SDXL files instead of
    deleting them, so the other scheme stays reusable."""
    folder = project.dir("textures")
    if not folder.is_dir():
        return
    changed = False
    for png in folder.glob("*.png"):
        if png.name.endswith(".sdxl.png"):
            continue
        src = folder / (png.stem + ".sdxl.png")
        if not src.is_file():
            png.replace(src)
            changed = True
    if changed:
        pngmod.ensure_textures(folder, size=512)


def _ensure_scheme_textures(project, settings, cfg, job) -> None:
    """Material scheme: procedural noise by default, or SDXL-generated PBR
    tileables that overwrite the placeholder set once."""
    scheme = str(cfg.get("texture_scheme") or "procedural")
    if scheme != "sdxl":
        _restore_procedural_textures(project)
        return
    marker = project.dir("textures") / ".sdxl_ready"
    if marker.is_file():
        return
    from . import refviews as rv

    job.say("生成 SDXL PBR 贴图（9 张无缝材质）…")
    wrote = rv.generate_texture_set(project, settings, job=job.say)
    if wrote:
        marker.write_text(str(len(wrote)), encoding="utf-8")
        job.say(f"PBR 贴图完成：{len(wrote)} 张")


def _ground_material(project, layout: dict) -> str:
    """Pick the ground set from what the brief actually says, not from a default.

    "雪山脚下" describes a distant ridge, not a snow-covered lawn. The old
    substring rule saw 雪 and painted the whole foreground white, which was the
    single biggest colour mismatch against the warm-brown reference photo.
    """
    explicit = str((layout.get("ground") or {}).get("material") or "").strip().lower()
    text = " ".join([str(project.data.get("description") or ""),
                     str(layout.get("title") or ""),
                     " ".join(str(x) for x in (layout.get("palette") or []))]).lower()
    if any(k in text for k in ("雪地", "积雪", "雪原", "雪景", "厚雪", "白雪", "地面覆雪",
                               "snow-covered", "snowy ground", "snowfield")):
        return "snow"
    if explicit in ("snow", "moss", "grass", "sand", "concrete", "asphalt", "water",
                    "road", "paving", "marble", "tile", "brick", "stone", "wood"):
        return explicit
    if any(k in text for k in ("故宫", "紫禁城", "太和殿", "宫殿", "四合院", "广场", "寺庙", "宗祠", "古建")):
        return "tile"
    if any(k in text for k in ("草", "林", "forest", "moss", "苔")):
        return "moss"
    if any(k in text for k in ("沙", "desert", "荒漠", "土")):
        return "sand"
    return "concrete"


def _default_skip_street_furniture(project, layout: dict) -> bool:
    """Skip Western street furniture (wooden barrels, road bollards, European lamps)
    for Chinese classical architecture, modern curtain-wall buildings, and interiors."""
    style = str((layout or {}).get("style") or "").strip().lower()
    if not style:
        shells = (layout or {}).get("shells") or ([(layout or {})["shell"]] if (layout or {}).get("shell") else [])
        if shells:
            style = str(shells[0].get("style") or "").strip().lower()
    if style in ("classical_cn", "modern"):
        return True
    text = " ".join([
        str((project.data or {}).get("description") or ""),
        str((layout or {}).get("title") or ""),
    ]).lower()
    from . import components as comp_mod
    if comp_mod.style_for(text, fallback="") in ("classical_cn", "modern"):
        return True
    if any(k in text for k in ("室内", "客厅", "卧室", "展厅", "书房", "interior", "living room", "gallery")):
        return True
    return False


def _mix_hex(a: str, b: str, t: float) -> str:
    ca = _hex_rgb(a, (58, 74, 92))
    cb = _hex_rgb(b, (233, 163, 92))
    return "#%02x%02x%02x" % tuple(int(ca[i] * (1 - t) + cb[i] * t) for i in range(3))


def _hdri_env(time_of_day: str, palette: list | None = None) -> dict:
    """Environment lighting + a camera-visible sky derived from the reference palette.

    The HDRI is Poly Haven CC0 and only lights the scene; the visible background
    is a two-stop gradient built from the reference palette (warm horizon, cool
    zenith). That is what finally aligns the render with a golden-hour photo
    without dragging a foreign city skyline into the shot.
    """
    tod = str(time_of_day or "dusk").lower()
    if tod not in HDRI_BY_TOD:
        tod = "dusk"
    name, strength, rot = HDRI_BY_TOD[tod]
    pal = [str(x).strip() for x in (palette or [])
           if str(x).strip().startswith("#") and len(str(x).strip()) == 7]
    top, bottom = TOD_SKY[tod]
    if len(pal) >= 2:
        # palette is ordered by visual weight: [0] warm accent, [1] cool mass
        top, bottom = pal[1], pal[0]
    env = {
        "SF_TOD": tod,
        "SF_SKY_TOP": top,
        "SF_SKY_BOTTOM": bottom,
        "SF_FOG_COLOR": _mix_hex(bottom, "#f2e8dc", 0.45),
        "SF_PALETTE": ",".join(pal[:6]),
    }
    path = Path(__file__).resolve().parents[1] / "assets" / "hdri" / f"{name}.hdr"
    if path.is_file():
        env.update({"SF_HDRI": str(path), "SF_HDRI_STRENGTH": strength, "SF_HDRI_ROT": rot})
    return env


def _sanitize_parts(parts, placement, shells):
    """Keep every prop on the plot and under the eaves.

    The planner happily anchors a hanging curtain 20 m away and 6 m up, which
    then floats in the render; this is the single place that fixes the position
    for both the Blender and the UE export.
    """
    if not parts:
        return parts
    center = (0.0, 0.0)
    radius = 18.0
    top = 9.0
    if shells:
        cx = sum(float(s.get("cx") or 0) for s in shells) / len(shells)
        cy = sum(float(s.get("cy") or 0) for s in shells) / len(shells)
        span = max(max(float(s.get("width") or 6), float(s.get("depth") or 6)) for s in shells)
        center = (cx, cy)
        radius = span * 1.6
        top = max(sum(float(z) for z in (s.get("storeys") or [3.0])) for s in shells) * 0.95
    out = []
    for part in parts:
        item = dict(part)
        pos = list(placement.get(item["id"], {}).get("pos") or item.get("pos") or [0, 0, 0])
        dx, dy = float(pos[0]) - center[0], float(pos[1]) - center[1]
        dist = math.hypot(dx, dy)
        if dist > radius:
            k = (radius * 0.85) / max(dist, 0.01)
            pos[0] = center[0] + dx * k
            pos[1] = center[1] + dy * k
        pos[2] = max(0.0, min(float(pos[2]), top))
        item["pos"] = [round(float(v), 2) for v in pos]
        out.append(item)
    return out


def _objects_with_prototypes(project, objects: list[dict], use_library: bool = True) -> list[dict]:
    """Attach species prototypes to every aggregate object.

    Priority: the shared, prebuilt species library (one baked-PBR mesh per
    botanical bucket) -> project-level imported prototypes (manual override).
    `scatter.plan()` then tags every instance with a species and Blender picks
    the matching mesh, so a cedar grove and a fir grove no longer look alike.
    """
    protos = project.data.get("prototypes") or {}
    out = []
    for obj in objects:
        item = dict(obj)
        if scatter.is_aggregate(item):
            kind = "rock" if scatter.prototype_for(item) == "rock" else "tree"
            label = str(item.get("label") or "")
            own = scatter.prototype_key(label, kind)
            rel = str(protos.get(own) or protos.get(kind) or "")
            path = project.abs(rel) if rel else None
            # global library first; a project prototype with the same key wins
            available = asset_presets.available(kind) if use_library else {}
            wanted = scatter.primary_species(label, kind)
            for key, value in protos.items():
                bucket_kind, _, species = str(key).partition(":")
                if bucket_kind != kind or not value:
                    continue
                if species and species != wanted:
                    continue
                candidate = project.abs(str(value))
                if candidate.is_file():
                    available[species or "default"] = str(candidate)
            if available:
                item["prototypes"] = available
            if path is not None and path.is_file():
                item["prototype"] = str(path)
                item.setdefault("prototypes", {})["default"] = str(path)
        out.append(item)
    return out


def run_step5(project, settings, params, job) -> dict:
    cfg = step_cfg(settings, 5, params)
    layout = project.data.get("layout") or {}
    # older projects were rendered from the back: fix the camera on re-run too
    try:
        if orient_camera(layout, log_fn(job)):
            project.data["layout"] = layout
            project.save()
    except Exception as exc:  # noqa: BLE001
        job.say(f"相机方位校正跳过：{str(exc)[:100]}")
    models = [m for m in project.data.get("models") or [] if m.get("status") == "done" and m.get("file")]
    parts = [p for p in project.data.get("parts") or [] if p.get("status") == "done" and p.get("file")]
    # Keep explicit references, imported assets and completed custom parts.
    # Otherwise an innocent label match during integration can undo Step 3/4.
    references = _bound_references(project.data)
    for record in models + parts:
        ref = references.get(str(record["id"]), {})
        if ref and not _asset_current(project.path, record, ref.get("id", "")):
            raise RuntimeError(f"{record['id']} 的参考图已更新，请先重新建模")
    use_catalog = _flag(cfg, "use_catalog", True)
    protected = set(references) | {str(m["id"]) for m in models + parts
                                   if m.get("provider") and m.get("provider") != "catalog"}
    objects = layout.get("objects") or []
    matched_parts, catalog_parts = catalog_inject.attach_parts(
        [p for p in parts if str(p["id"]) not in protected], use_catalog)
    matched_objects, catalog_objects = catalog_inject.attach_objects(
        [o for o in objects if str(o["id"]) not in protected], use_catalog)
    replacements = {o["id"]: o for o in matched_objects}
    objects_raw = [replacements.get(o["id"], o) for o in objects]
    replacements = {p["id"]: p for p in matched_parts}
    parts = [replacements.get(p["id"], p) for p in parts]
    catalog_report = catalog_inject.report(catalog_objects, catalog_parts)
    project.data["catalog_report"] = catalog_report
    if catalog_report["count"]:
        job.say("复用资产库：%d 个物件/零件（%s）" %
                (catalog_report["count"], ", ".join(catalog_report["assets"][:6])))
    # a grove/rock field is not placed as one object: step 5 instances it from the
    # project prototype, so its record must not enter the single-mesh list
    aggregate_ids = {str(o.get("id")) for o in (layout.get("objects") or []) if scatter.is_aggregate(o)}
    if aggregate_ids:
        models = [m for m in models if str(m.get("id")) not in aggregate_ids]
    # The hero mesh is a whole building: walls, gable roof, chimney and porch are
    # already baked into it.  Keeping a separately generated chimney leaves a
    # second freestanding stack that reads as a stone tower floating above a
    # tree.  Drop only those clearly redundant body parts; props such as the
    # woodpile must stay.
    hero_record = project.data.get("hero") or {}
    hero_replace = _flag(cfg, "hero_replace_shell", True)
    hero_on = hero_replace and _asset_current(project.path, hero_record, references.get("hero", {}).get("id", ""))
    hero_drop_ids: set[str] = set()
    if hero_on:
        redundant = ("烟囱", "chimney", "屋顶", "roof", "墙体", "主体", "门廊")
        kept = [m for m in models
                if not any(w in str(m.get("label") or "").lower() for w in redundant)]
        hero_drop_ids = {str(m.get("id")) for m in models} - {str(m.get("id")) for m in kept}
        if hero_drop_ids:
            job.say("hero 主体已含屋顶/烟囱，跳过 %d 个重复模型" % len(hero_drop_ids))
            models = kept
    # The same ids also appear in layout.objects.  If they stay there, the
    # Blender worker no longer sees them in model_ids and rebuilds each one as
    # a crude procedural primitive (a tall cylinder for the chimney).
    if hero_drop_ids:
        objects_raw = [o for o in objects_raw if str(o.get("id")) not in hero_drop_ids]
    shell = layout.get("shell") or None
    shells_all = layout.get("shells") or ([shell] if shell else [])
    if not models and not shells_all and not hero_on and not (
            parts or catalog_objects or (objects and all(not _use_ai_model(o) for o in objects))):
        raise RuntimeError("没有可用的场景模型，请先完成第 3 步")
    # parts are optional: a scene can be just the massing models

    job.total = 4
    job.say("计算零件落位…")
    placement = planner.resolve_placement(layout, parts)
    # Apply only explicit user overrides so editing part anchor/offset in Step 4
    # actually takes effect instead of being clobbered by stale auto placements.
    explicit_overrides = project.data.get("placement_overrides") or {}
    legacy_overrides = project.data.get("placement") or {}
    for pid, patch in explicit_overrides.items():
        if pid in placement:
            placement[pid].update({k: patch[k] for k in ("pos", "rot", "scale") if k in patch})
    for pid, patch in legacy_overrides.items():
        if pid in placement and pid not in explicit_overrides and patch.get("manual"):
            placement[pid].update({k: patch[k] for k in ("pos", "rot", "scale") if k in patch})
    project.data["placement"] = placement
    project.save()
    job.advance(f"落位完成：{len(placement)} 个零件（可为 0）")

    project.backup("before_integrate", ["project.json", "integrated"])
    job.say("备份到 backups/")
    tod = str(cfg.get("time_of_day") or "dusk")
    hero = project.data.get("hero") or {}
    hero_path = ""
    if hero_on:
        candidate = project.abs(hero["file"])
        if Path(str(candidate)).is_file():
            hero_path = str(candidate)
    manifest = {
        "models": [
            {
                "id": m["id"],
                "label": m["label"],
                "file": str(project.abs(m["file"])),
                "size": m.get("size") or [1, 1, 1],
                "pos": m.get("pos") or [0, 0, 0],
                "rot": m.get("rot") or [0, 0, 0],
                "material": m.get("material"),
                # TRELLIS.2 baked PBR against its own UV layout: welding seams
                # at integrate time would silently invalidate normal/AO maps.
                "preserve": (str(m.get("provider") or "") in ("trellis", "library")
                             or str(m.get("source") or "") == "trellis"),
            }
            for m in models
        ],
        "parts": [
            {
                "id": p["id"],
                "name": p["name"],
                "file": str(project.abs(p["file"])),
                "size": p.get("size") or [0.6, 0.6, 0.6],
                "pos": p.get("pos") or [0, 0, 0],
                "rot": p.get("rot") or [0, 0, 0],
                "scale": p.get("scale") or 1.0,
                "material": p.get("material"),
                "catalog_model": str(p.get("catalog_model") or ""),
                "catalog_id": str(p.get("catalog_id") or ""),
            }
            for p in _sanitize_parts(
                [
                    {
                        **p,
                        "pos": placement.get(p["id"], {}).get("pos") or [0, 0, 0],
                        "rot": placement.get(p["id"], {}).get("rot") or [0, 0, 0],
                        "scale": placement.get(p["id"], {}).get("scale") or 1.0,
                    }
                    for p in parts
                ],
                placement,
                layout.get("shells") or ([layout["shell"]] if layout.get("shell") else []),
            )
        ],
        "ground": {**(layout.get("ground") or {}), "material": _ground_material(project, layout)},
        "camera": layout.get("camera") or {},
        "shell": layout.get("shell") or None,
        "shells": layout.get("shells") or [],
        "palette": layout.get("palette") or [],
        "tod": tod,
        # one high-quality mesh for the main building replaces the parametric
        # box; an empty string keeps the exact old shell behaviour
        "hero": str(hero_path),
        "hero_label": str(hero.get("label") or layout.get("title") or "主体建筑"),
        "hero_replace_shell": hero_replace,
        # uniform upscale for the baked cabin: its exported proportions are
        # smaller than the planned shell, see sf_core.normalise_to_size doc
        "hero_fill": float(cfg.get("hero_fill") or 1.25),
        "skip_dressing": _flag(cfg, "skip_dressing", False),
        "skip_street_furniture": _flag(
            cfg,
            "skip_street_furniture",
            _default_skip_street_furniture(project, layout),
        ),
        # prebuilt species meshes are indexed by botanical bucket, so a cedar
        # grove and a fir grove no longer share one procedural cone
        "objects": _objects_with_prototypes(
            project, objects_raw,
            use_library=_flag(cfg, "use_species_library", True)),
        "prototypes": project.data.get("prototypes") or {},
        "use_catalog": use_catalog,
        "catalog_report": catalog_report,
    }
    textures = ensure_textures(project)
    _ensure_scheme_textures(project, settings, cfg, job)
    out_dir = project.dir("integrated")
    manifest_path = out_dir / "integrate_input.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    # A local render should not stop unrelated services the user started.
    if _flag(cfg, "release_gpu", False):
        resources.bring(settings, "none", log_fn(job))
    job.advance("Blender 融合场景模型与零件…")
    env_extra = dict(_hdri_env(tod, layout.get("palette")) or {})
    # a missing species must not be silently replaced by another tree: in
    # strict mode Blender skips that bucket and says so, instead of planting a
    # broadleaf grove where the brief asked for spruce.
    env_extra["SF_STRICT_ASSETS"] = "1" if cfg.get("strict_assets", True) else "0"
    result = blender_mod.run(
        settings,
        "integrate",
        {
            "env": env_extra or None,
            "manifest": str(manifest_path),
            "out-dir": str(out_dir),
            "textures": textures,
            "render": str(out_dir / "integrate.jpg"),
            "blend": str(out_dir / "scene.blend"),
            "views": 2,
            "manifest-out": str(out_dir / "integrated_manifest.json"),
        },
        timeout=1800,
        log=log_fn(job),
    )
    object_count = result.get("object_count")
    if object_count is None:
        object_count = result.get("objects")
    if isinstance(object_count, (list, tuple)):
        object_count = len(object_count)
    job.advance(f"融合完成：{object_count} 个物体")
    integrated = {
        "blend": project.rel(out_dir / "scene.blend"),
        "glb": project.rel(out_dir / "scene.glb"),
        "fbx": project.rel(out_dir / "scene.fbx"),
        "terrain_meshes": [project.rel(Path(m)) for m in (result.get("terrain") or []) if m],
        "preview": project.rel(out_dir / "integrate.jpg"),
        "views": [project.rel(p) for p in (result.get("views") or [])],
        "manifest": project.rel(out_dir / "integrated_manifest.json"),
        "object_count": object_count,
        "missing": result.get("missing") or [],
        "seconds": result.get("seconds"),
        "updated_at": time.time(),
    }
    project.data["integrated"] = integrated
    project.clear_problems(5)
    for item in integrated.get("missing") or []:
        project.add_problem(5, "integrate", f"缺失 {item.get('label') or item.get('id')}：{item.get('why')}")
    project.save()
    job.advance("写回工程状态")
    project.set_step(5, status="done", progress=100,
                     summary=f"{object_count} 个物体融合 · {len(integrated['missing'])} 个缺失")
    project.invalidate_from(5)
    return {"summary": f"{object_count} 个物体融合 · {len(integrated['missing'])} 个缺失",
            "integrated": integrated, "manifest": result}


def set_placement(project, part_id: str, patch: dict) -> dict:
    placement = project.data.get("placement") or {}
    current = placement.get(part_id) or {"pos": [0, 0, 0], "rot": [0, 0, 0], "scale": 1.0}
    for key in ("pos", "rot", "scale"):
        if key in patch and patch[key] is not None:
            current[key] = patch[key]
    current["manual"] = True
    placement[part_id] = current
    project.data["placement"] = placement
    overrides = project.data.setdefault("placement_overrides", {})
    overrides[part_id] = {k: current[k] for k in ("pos", "rot", "scale") if k in current}
    project.invalidate_from(4)
    project.save()
    return current


# ------------------------------------------------------------------- step 6
TIME_OF_DAY = {
    "dawn": {"r": 255, "g": 206, "b": 168, "intensity": 2.4, "fog": 0.03},
    "noon": {"r": 255, "g": 248, "b": 235, "intensity": 6.0, "fog": 0.012},
    "dusk": {"r": 255, "g": 186, "b": 132, "intensity": 4.5, "fog": 0.028},
    "night": {"r": 150, "g": 176, "b": 226, "intensity": 5.0, "fog": 0.042},
}


def _hex_rgb(value: str, fallback=(143, 164, 179)) -> list[int]:
    try:
        return list(pngmod.hex_rgb(value))
    except Exception:
        return list(fallback)


def build_engine_manifest(project, settings, cfg: dict) -> dict:
    integrated = project.data.get("integrated") or {}
    manifest_path = project.abs(integrated.get("manifest") or "")
    objects = []
    if manifest_path.is_file():
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        for obj in data.get("objects") or []:
            center = obj.get("location") or [0, 0, 0]
            dims = obj.get("dimensions") or [0, 0, 0]
            bounds = obj.get("bounds") or {}
            lo, hi = bounds.get("min"), bounds.get("max")
            if lo and hi:
                # exact footprint from the world-space bounds: a merged shell mesh
                # has an origin that no longer sits at its base
                ue_location = [
                    round((float(lo[0]) + float(hi[0])) * 0.5 * 100, 2),
                    round((float(lo[1]) + float(hi[1])) * 0.5 * 100, 2),
                    round(float(lo[2]) * 100, 2),
                ]
            else:
                ue_location = [
                    round(center[0] * 100, 2),
                    round(center[1] * 100, 2),
                    round((float(center[2]) - float(dims[2]) * 0.5) * 100, 2),
                ]
            objects.append(
                {
                    "id": obj.get("id"),
                    "label": obj.get("label"),
                    "kind": obj.get("kind"),
                    "fbx": obj.get("fbx"),
                    "material": _kind_for_label(obj.get("label"), obj.get("materials")),
                    "color": MATERIAL_RGB.get(_kind_for_label(obj.get("label"), obj.get("materials")), [0.5, 0.5, 0.5]),
                    "ue_location": ue_location,
                    "ue_rotation": [0.0, 0.0, 0.0],
                }
            )
    tod = TIME_OF_DAY.get(cfg.get("time_of_day") or "dusk", TIME_OF_DAY["dusk"])
    texture_dir = project.abs("textures")
    texture_files = {}
    names = []
    for f in sorted(texture_dir.glob("*.png")):
        texture_files[f.stem] = str(f)
        names.append({"name": f.stem, "file": str(f)})
    return {
        "project_name": cfg.get("project_name") or project.data.get("name") or "SceneForge",
        "level_name": "SceneForge",
        "objects": objects,
        "textures": names,
        "texture_files": texture_files,
        "lighting": {
            "time_of_day": cfg.get("time_of_day") or "dusk",
            "light_intensity": float(cfg.get("light_intensity") or tod["intensity"]),
            "fog_density": float(cfg.get("fog_density") or tod["fog"]),
            "fog_color": cfg.get("fog_color") or "#8fa4b3",
            "roughness": float(cfg.get("roughness") or 0.62),
            "r": tod["r"], "g": tod["g"], "b": tod["b"],
        },
        # the sun is aimed relative to the hero camera; without it the light
        # comes from a fixed angle and can leave every visible facade in shadow
        "camera": (project.data.get("layout") or {}).get("camera") or {},
        "shells": (project.data.get("layout") or {}).get("shells") or (
            [(project.data.get("layout") or {})["shell"]] if (project.data.get("layout") or {}).get("shell") else []
        ),
        "source_blend": project.abs(integrated.get("blend") or "") and str(project.abs(integrated.get("blend"))),
    }


def _kind_for_label(label, materials) -> str:
    text = " ".join(str(x) for x in [label] + list(materials or [])).lower()
    for kind in ("glazed_tile", "lacquer", "terracotta", "marble", "bronze", "gold",
                 "brick", "concrete", "fabric", "emissive", "water",
                 "metal", "wood", "foliage", "moss", "sand", "plaster", "tile", "stone"):
        if kind in text:
            return kind
    return "stone"


def run_step6(project, settings, params, job) -> dict:
    cfg = step_cfg(settings, 6, params)
    integrated = project.data.get("integrated") or {}
    if not integrated:
        raise RuntimeError("请先完成第 5 步场景融合")
    job.total = 3
    job.say("生成引擎清单…")
    manifest = build_engine_manifest(project, settings, cfg)
    if not manifest["objects"]:
        raise RuntimeError("融合清单为空，请重新执行第 5 步")
    job.advance(f"清单完成：{len(manifest['objects'])} 个网格")
    job.say("写入 UE 工程…")
    prepared = unreal.prepare(settings, project.data.get("id", "sf"), manifest["project_name"], manifest, log=log_fn(job))
    project.data["engine"] = {
        **prepared,
        "manifest_data": manifest,
        "status": "prepared",
        "objects": len(manifest["objects"]),
        "updated_at": time.time(),
        "lighting": manifest["lighting"],
    }
    report = prepared.get("preflight_report") or {}
    if report:
        project.clear_problems(6)
        for item in (report.get("issues") or [])[:12]:
            project.add_problem(6, "preflight", "%s：%s" % (item.get("code"), item.get("detail")))
        job.say("交付前检查：%d 个网格，%d 阻断，%d 提示"
                % (report.get("objects", 0), report.get("blockers", 0), report.get("warnings", 0)))
    project.save()
    job.advance("UE 工程就绪")
    launch = _flag(params, "launch", False)
    if launch:
        if _flag(cfg, "release_gpu", False):
            resources.bring(settings, "none", log_fn(job))
        job.say("启动 Unreal Editor 并执行导入脚本…")
        res = unreal.launch(settings, prepared, log=log_fn(job))
        project.data["engine"]["status"] = "launched" if res.get("ok") else "launch_failed"
        project.data["engine"]["launch"] = res
        project.save()
        if not res.get("ok"):
            raise RuntimeError(res.get("detail") or "UE 启动失败")
        job.advance("已提交到 UE，导入结果会写入 ue_result.json")
        summary = "UE 工程已生成并启动导入"
        refresh_engine(project, settings)
    else:
        summary = "UE 工程已生成，可一键导入"
        job.advance("完成")
    project.set_step(6, status="done", progress=100, summary=summary)
    project.invalidate_from(6)
    # a delivery gate is only useful if it runs without being asked
    try:
        from . import audit as audit_mod
        report = audit_mod.run(project, settings)
        job.say("交付体检：%.1f 分（%s 级），阻断 %d 项"
                % (report["score"], report["grade"], len(report["blockers"])))
    except Exception as exc:  # noqa: BLE001
        job.say("交付体检跳过：" + str(exc)[:120])
    return {"summary": summary, "engine": project.data["engine"], "launch": project.data["engine"].get("launch")}


def refresh_engine(project, settings) -> dict:
    engine = project.data.get("engine") or {}
    # always ask for the file: the launch path returns before Unreal has written
    # one, so requiring a cached result here would leave the previous run's
    # problems on screen forever. Keep the path in its own key because the parsed
    # result replaces it below.
    source = engine.get("result_file")
    if not source:
        current = engine.get("result")
        source = current if isinstance(current, str) and current else ""
    if not source and engine.get("dir"):
        # the path is the contract; a parsed dict cached by an older poll must
        # never win over the file Unreal just wrote
        source = str(Path(engine["dir"]) / "ue_result.json")
    if source:
        engine["result_file"] = source
    result = unreal.read_result({"result": source})
    if result:
        engine["result"] = result
        engine["status"] = "imported" if result.get("ok") else "import_failed"
        engine["imported_at"] = time.time()
        project.data["engine"] = engine
        # UE reports per-object failures in its own JSON; surface them instead of
        # leaving a green step with 16 missing actors
        project.clear_problems(6)
        for msg in (result.get("warnings") or [])[:20]:
            project.add_problem(6, "unreal", str(msg))
        missing = [o for o in (result.get("objects") or []) if not o.get("placed", True)]
        for obj in missing[:12]:
            project.add_problem(6, "unreal", f"未落位：{obj.get('label') or obj.get('id')}")
        project.save()
    return project.data.get("engine") or {}


def retexture_model(project, settings: dict, params: dict, job=None) -> dict:
    """Apply clean UVs + CC0/custom PBR maps + AO wear to any bare mesh (0 GPU, ~3s).

    Works in two modes:
      1. Project model mode (``model_id`` set, e.g. ``o01``, ``p01``, or ``hero``):
         updates the asset in-place with PBR textures + fresh preview and invalidates step 5.
      2. Standalone mesh mode (``mesh_path`` set): takes any local GLB/FBX/OBJ/STL,
         writes PBR-textured GLB (+ optional FBX) + preview into ``out_dir``.
    """
    log = log_fn(job) if job is not None else (lambda _m: None)
    params = dict(params or {})
    material = str(params.get("material") or "stone").strip().lower()
    uv_mode = str(params.get("uv_mode") or "metric").strip().lower()
    wear = float(params.get("wear") if params.get("wear") is not None else 0.75)
    pbr_dir = str(params.get("pbr_dir") or "").strip()

    # Optional on-demand Poly Haven CC0 PBR fetch if requested
    if not pbr_dir and params.get("fetch_pbr"):
        from . import asset_fetch
        fetched = asset_fetch.fetch_pbr_texture(
            str(params.get("pbr_name") or material),
            slug=str(params.get("pbr_slug") or "") or None,
            res=str(params.get("pbr_res") or "1k"),
            log=log,
        )
        pbr_dir = str(fetched.get("dir") or "")

    model_id = str(params.get("model_id") or "").strip()
    mesh_path = str(params.get("mesh_path") or "").strip()
    record = None
    record_kind = ""
    if project is not None and model_id:
        if model_id == "hero":
            hero = project.data.get("hero") or {}
            if hero.get("file"):
                record = hero
                record_kind = "hero"
                mesh_path = str(project.abs(hero["file"]))
        else:
            for m in project.data.get("models") or []:
                if str(m.get("id")) == model_id and m.get("file"):
                    record = m
                    record_kind = "model"
                    mesh_path = str(project.abs(m["file"]))
                    break
            if record is None:
                for p in project.data.get("parts") or []:
                    if str(p.get("id")) == model_id and p.get("file"):
                        record = p
                        record_kind = "part"
                        mesh_path = str(project.abs(p["file"]))
                        break
        if record is None:
            raise ValueError(f"工程内找不到模型/零件：{model_id}")

    src_path = Path(mesh_path)
    if not mesh_path or not src_path.is_file():
        raise ValueError(f"找不到待重赋材质的网格文件：{mesh_path}")

    oid = model_id or str(params.get("id") or src_path.stem or "retextured")
    if project is not None and record is not None:
        out_dir = src_path.parent
        preview_path = out_dir / "preview.jpg"
        tex_dir = ensure_textures(project)
    else:
        default_dir = (project.dir("models/retextured") / oid) if project is not None else (src_path.parent / (src_path.stem + "_pbr"))
        out_dir = Path(str(params.get("out_dir") or default_dir))
        out_dir.mkdir(parents=True, exist_ok=True)
        preview_path = out_dir / f"{oid}_preview.jpg"
        tex_dir = ensure_textures(project) if project is not None else None

    spec = {
        "id": oid,
        "out_name": src_path.stem if record is not None else oid,
        "src": str(src_path),
        "label": str(params.get("label") or (record.get("label") or record.get("name") if record else oid)),
        "material": material,
        "uv_mode": uv_mode,
        "wear": wear,
        "uv_scale": params.get("uv_scale"),
        "tint": params.get("tint"),
        "tint_strength": params.get("tint_strength"),
        "roughness": params.get("roughness"),
        "metallic": params.get("metallic"),
        "pbr_dir": pbr_dir,
        "albedo": str(params.get("albedo") or ""),
        "normal": str(params.get("normal") or ""),
        "roughness_map": str(params.get("roughness_map") or ""),
        "target_size": params.get("target_size"),
        "keep_position": bool(params.get("keep_position", False)),
        "export_fbx": bool(params.get("export_fbx", False)),
    }
    spec_path = out_dir / "_retexture_spec.json"
    spec_path.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")

    b_args = {
        "spec": str(spec_path),
        "out-dir": str(out_dir),
        "preview": str(preview_path),
        "fbx": bool(params.get("export_fbx", False)),
    }
    if tex_dir:
        b_args["textures"] = tex_dir
    log(f"PBR 重赋材质：{oid} → material={material}, uv={uv_mode}")
    res = blender_mod.run(settings, "retexture", b_args, timeout=300, log=log)

    if project is not None and record is not None:
        record["file"] = project.rel(Path(res["glb"]))
        if res.get("preview") and Path(res["preview"]).is_file():
            record["preview"] = project.rel(Path(res["preview"]))
        record["material"] = material
        record["textured"] = True
        record["retextured_at"] = time.time()
        record["provider"] = record.get("provider") or "retextured"
        project.log(3 if record_kind != "part" else 4,
                    f"PBR 重赋材质完成：{oid}（{material} / {uv_mode} · {res.get('seconds')}s）")
        project.invalidate_from(4 if record_kind == "part" else 3)
        project.save()

    return {
        "ok": True,
        "id": oid,
        "material": material,
        "uv_mode": uv_mode,
        "glb": res.get("glb") or "",
        "fbx": res.get("fbx") or "",
        "preview": res.get("preview") or "",
        "faces": res.get("faces"),
        "verts": res.get("verts"),
        "dims": res.get("dims"),
        "textured": bool(res.get("textured", True)),
        "seconds": res.get("seconds"),
    }


def export_scene_package(project, settings: dict, target: str = "universal",
                         params: dict | None = None, job=None) -> dict:
    """Export the integrated scene as a drop-in Unity / Godot / WebGL / Universal bundle."""
    from .providers import exporter
    log = log_fn(job) if job is not None else (lambda _m: None)
    res = exporter.export_package(project, settings, target=target, params=params, log=log)
    exports = project.data.setdefault("exports", {})
    exports[res["target"]] = {
        "target": res["target"],
        "rel_dir": res["rel_dir"],
        "files": res["files"],
        "object_count": res["object_count"],
        "exported_at": time.time(),
    }
    project.log(6, f"多引擎导出完成（{res['target']}）：{res['rel_dir']}")
    project.save()
    return res


# ------------------------------------------------------------------- helpers
def reset_step(project, n: int) -> dict:
    """Forget one step's artefacts so it can be regenerated cleanly."""
    project.set_step(n, status="idle", progress=0, summary="", error="")
    if n == 1:
        project.data["images"] = []
        project.data["selected_image"] = None
        project.invalidate_from(1)
    elif n == 2:
        project.data["layout"] = {"objects": [], "camera": {}, "ground": {}, "palette": []}
        project.data["blockout"] = {}
        project.data["models"] = []
        project.data["models_preview"] = {}
        project.data["parts"] = []
        project.data["integrated"] = {}
        project.invalidate_from(2)
    elif n == 3:
        project.data["models"] = []
        project.data["models_preview"] = {}
        project.data["hero"] = {}
        project.data["integrated"] = {}
        project.invalidate_from(3)
    elif n == 4:
        project.data["parts"] = []
        project.data["integrated"] = {}
        project.invalidate_from(4)
    elif n == 5:
        project.data["integrated"] = {}
        project.invalidate_from(5)
    elif n == 6:
        project.data["engine"] = {}
    project.save()
    return project.public()
