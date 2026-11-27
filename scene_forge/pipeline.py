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

from . import config, metrology, planner, png as pngmod, quality, scatter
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
}


def log_fn(job):
    return lambda msg: job.say(str(msg))


def ensure_textures(project) -> str:
    folder = project.dir("textures")
    pngmod.ensure_textures(folder, size=512)
    return str(folder)


def step_cfg(settings: dict, n: int, params: dict | None = None) -> dict:
    cfg = dict(settings.get("steps", {}).get(str(n)) or {})
    cfg.update({k: v for k, v in (params or {}).items() if v not in (None, "")})
    return cfg


def _obj_sig(obj: dict) -> str:
    parts = [str(obj.get("label") or ""), *[f"{float(v):.2f}" for v in (obj.get("size") or [])],
             *[f"{float(v):.2f}" for v in (obj.get("pos") or [])]]
    return "|".join(parts)


def reconcile_models(project, layout: dict) -> tuple[int, int]:
    """Drop only the models whose planned geometry actually changed.

    Re-running step 2 used to wipe every finished mesh, which threw away hours
    of image-to-3D work for a layout tweak. A model stays valid while its object
    signature (label + size + position) still matches the new layout.
    """
    objects = {str(o.get("id")): o for o in (layout.get("objects") or [])}
    kept, dropped = [], []
    for model in project.data.get("models") or []:
        obj = objects.get(str(model.get("id")))
        path = project.abs(model.get("file") or "")
        reusable = (
            model.get("status") == "done"
            and bool(model.get("file"))
            and obj is not None
            and (not model.get("sig") or model.get("sig") == _obj_sig(obj))
            and path.is_file()
        )
        if reusable:
            kept.append(model)
        else:
            dropped.append(model)
    project.data["models"] = kept
    return len(kept), len(dropped)


# ------------------------------------------------------------------- step 1
def run_step1(project, settings, params, job) -> dict:
    cfg = step_cfg(settings, 1, params)
    # image generation is the only thing running here: give it all the VRAM
    resources.bring(settings, "comfy", log_fn(job))
    provider = cfg.get("provider") or "comfyui"
    count = max(1, min(24, int(cfg.get("count") or 9)))
    ratio = cfg.get("ratio") or "16:9"
    spread = float(cfg.get("style_spread") if cfg.get("style_spread") is not None else 0.55)
    extra = (cfg.get("extra_prompt") or "").strip()
    force = bool(params.get("force"))
    dims = imagegen.dims_for(ratio)
    description = project.data.get("description", "")
    palette = pngmod.palette_from(description)
    image_dir = project.dir("images/scene")
    job.total = count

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

    existing = {img.get("index"): img for img in project.data.get("images", [])}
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
        existing = {}

    # a new salt every run: "重新生成" must actually produce different frames
    salt = int(params.get("seed") or 0) or (int(time.time() * 1000) % 1000000)
    base_seed = pngmod.seed_of(project.data.get("id"), description, salt) % (2**31)
    images = list(project.data.get("images") or [])
    by_index = {img.get("index"): img for img in images}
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
        if not project.data.get("selected_image"):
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
    if not cam.get("position") or not shells:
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
        "material": obj.get("material"),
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
    if str(obj.get("prim") or "box") in NATIVE_PRIMS:
        return False
    return True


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
    if shells:
        return False
    # no shell at all: fall back to the old label rule so step 3 still skips
    # surfaces that only the shell can build correctly
    label = str(obj.get("label") or "")
    return any(k in label for k in SHELL_OBJECT_WORDS)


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


def run_step3(project, settings, params, job) -> dict:
    cfg = step_cfg(settings, 3, params)
    layout = project.data.get("layout") or {}
    objects = layout.get("objects") or []
    if not objects:
        raise RuntimeError("没有块面布局，请先完成第 2 步")
    provider = cfg.get("provider") or "procedural"
    force = bool(params.get("force"))
    only = params.get("model_ids") or []
    textures = ensure_textures(project)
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
    # keep only records for objects that still go through 3D generation: a mesh
    # generated before this object became "procedural only" would otherwise be
    # placed anyway (that is how an AI forest blob ends up in the scene)
    keep_ids = {o["id"] for o in targets}
    models: list[dict] = [m for m in (project.data.get("models") or []) if m.get("id") in keep_ids]
    if not models:
        # the old assemble preview belongs to a run whose models no longer exist
        project.data["models_preview"] = {}

    if provider in ("hunyuan", "tripo", "trellis"):
        refs_dir = project.dir("models/scene/refs")
        refs_dir.mkdir(parents=True, exist_ok=True)
        pending = []
        for obj in targets:
            if (refs_dir / f"{obj['id']}_ref.png").is_file():
                continue
            prev = next((m for m in models if m.get("id") == obj["id"]), None)
            if prev and prev.get("status") == "done" and not force and not only:
                continue
            pending.append(obj)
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
                    target = refs_dir / f"{obj['id']}_ref.png"
                    try:
                        modelgen.crop_reference(hero, info["box"], target)
                        got += 1
                    except Exception as exc:  # noqa: BLE001
                        log_fn(job)(f"{obj['label']} 裁剪失败：{str(exc)[:80]}")
                if got:
                    job.say(f"从选中场景图裁出 {got}/{len(pending)} 张真实参考图")
            leftover = [o for o in pending if not (refs_dir / f"{o['id']}_ref.png").is_file()]
            if leftover:
                job.say(f"再批量生成 {len(leftover)} 张参考图（ComfyUI）…")
                if provider in ("hunyuan", "trellis"):
                    # both need ComfyUI resident for the reference-image pass
                    resources.bring(settings, "comfy", log_fn(job))
                try:
                    imagegen.ensure_comfy(settings, log_fn(job))
                    imagegen.wait_comfy(settings, timeout=240)
                    imagegen.clear_queue(settings)
                except Exception as exc:  # noqa: BLE001
                    log_fn(job)(f"ComfyUI 预热失败：{str(exc)[:100]}")
                for obj in leftover:
                    job.checkpoint()
                    spec = _model_spec(obj, layout, cfg)
                    try:
                        modelgen.generate_reference(settings, spec, refs_dir / f"{obj['id']}_ref.png", log=log_fn(job))
                    except Exception as exc:  # noqa: BLE001
                        log_fn(job)(f"{obj['label']} 参考图失败：{str(exc)[:100]}")
                # TRELLIS.2 keeps using this very ComfyUI process for the mesh
                # pass; only Hunyuan3D (a separate process) needs SDXL evicted.
                if provider != "trellis":
                    modelgen.free_comfy(settings, log_fn(job))
        if provider == "hunyuan":
            # the two services cannot share this GPU: unload ComfyUI entirely
            resources.bring(settings, "hunyuan", log_fn(job))
            modelgen.ensure_hunyuan(settings, log_fn(job))
        elif provider == "trellis":
            # TRELLIS.2 runs INSIDE ComfyUI. free_comfy above only unloads the
            # SDXL weights, the service itself must stay alive; bring("comfy")
            # evicts Hunyuan3D without ever killing the ComfyUI process.
            resources.bring(settings, "comfy", log_fn(job))
            imagegen.ensure_comfy(settings, log_fn(job), timeout=240)

    for obj in targets:
        job.checkpoint()
        prev = next((m for m in models if m.get("id") == obj["id"]), None)
        if (prev and prev.get("status") == "done" and not force and not only
                and prev.get("sig") in (None, _obj_sig(obj))):
            job.advance(f"{obj['label']} 已存在，跳过")
            continue
        job.say(f"生成模型 {obj['id']} · {obj['label']}")
        started = time.time()
        spec = _model_spec(obj, layout, cfg)
        out_dir = project.dir(f"models/scene/{obj['id']}")
        preview = out_dir / f"{obj['id']}.jpg"
        attempts = 0
        obj_provider = provider
        if provider in ("hunyuan", "tripo", "trellis") and _is_structural(obj) and not params.get("force_ai"):
            obj_provider = "procedural"
            job.say(f"{obj['label']}：结构件走精确建模，不占用 3D 生成")
        while True:
            attempts += 1
            try:
                result = modelgen.generate(
                    settings,
                    obj_provider,
                    spec if attempts == 1 else {**spec, "seed": int(spec.get("seed") or 3) + 137 * attempts},
                    "model",
                    out_dir,
                    textures,
                    int(cfg.get("faces") or 4000),
                    bool(cfg.get("use_texture", True)),
                    bool(cfg.get("use_pipeline", True)),
                    log=log_fn(job),
                    overrides={k: cfg.get(k) for k in ("octree", "steps", "guidance", "chunks", "texture")
                               if cfg.get(k) is not None},
                    use_library=not force,
                )
            except Exception:
                # TRELLIS.2 is not retried here: one attempt costs 5-20 min,
                # and modelgen.generate() already falls back to a procedural
                # mesh internally when the ComfyUI job fails.
                if attempts >= 2 or provider not in ("hunyuan", "tripo"):
                    raise
                log_fn(job)(f"{obj['label']} 生成失败，换种子重试（第 {attempts + 1} 次）")
                continue
            faces = int(result.get("faces") or 0)
            verts = int(result.get("verts") or 0)
            if obj_provider in ("hunyuan", "tripo", "trellis") and (faces < 300 or verts < 80) and attempts < 2:
                # obvious dud (empty or collapsed mesh): one retry with a new seed
                log_fn(job)(f"{obj['label']} 质量门未过（{faces} 面），换种子重试")
                continue
            shape = quality.shape_report(result.get("dims"))
            if shape.get("thin") and attempts < 2:
                # a relief is a real output of the model, not a crash: retrying
                # with another seed usually returns another relief, so keep this
                # one but flag it for the cloud suggestion instead
                log_fn(job)(f"{obj['label']} 结果是薄片（厚 %.2f m），已标记建议云端生成" %
                            (shape.get("dims") or [0])[2])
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
                "preview": project.rel(preview) if preview.is_file() else "",
                "provider": result.get("provider"),
                "source": result.get("source"),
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
    job.advance("汇总场景预览…")
    preview = _assemble_models_preview(project, settings, job)
    if preview:
        project.data["models_preview"] = preview
        project.save()
    refresh_suggestions(project)
    project.set_step(3, status="done" if not failed else "error",
                     progress=100,
                     summary=f"{len(ready)}/{len(objects)} 个模型已替换",
                     error=("失败：" + ", ".join(failed)) if failed else "")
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
                plan = planner.merge_parts(grounded["parts"], plan.get("parts") or [], limit)
                job.say(f"画面细节已并入零件清单：{len(grounded['parts'])} 个")
        except Exception as exc:  # noqa: BLE001
            job.say(f"细节提取跳过：{str(exc)[:100]}")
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
    source_label = "大模型" if plan.get("source") == "llm" else "启发式"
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
    if not parts:
        plan_step4(project, settings, params, job)
        parts = project.data.get("parts") or []
        if not parts:
            raise RuntimeError("零件清单为空")
    provider = (params.get("provider") or cfg.get("provider") or "procedural")
    force = bool(params.get("force"))
    only = params.get("part_ids") or []
    textures = ensure_textures(project)
    targets = [p for p in parts if (not only or p["id"] in only)]
    todo = [p for p in targets if force or only or p.get("status") != "done"]
    job.total = len(todo)
    job.meta["started"] = time.time()
    durations: list[float] = []
    failed: list[str] = []
    parts_dir = project.dir("models/parts")

    # --- pass 1: every reference image, while ComfyUI owns the card ----------
    # On 8 GB, alternating "make one reference (ComfyUI) -> make one mesh
    # (Hunyuan3D)" per prop reloads a model every single time and usually OOMs.
    # The image half therefore finishes first, then the whole card changes hands.
    if provider in ("hunyuan", "tripo", "trellis") and todo:
        specs = [_part_spec(part, project.data.get("layout") or {}, cfg) for part in todo]
        job.say(f"参考图阶段：{len(specs)} 个零件（图像模型独占显存）")
        refs = modelgen.prepare_references(settings, specs, parts_dir / "refs", log=log_fn(job))
        job.say(f"参考图完成：新生成 {refs.get('generated', 0)}，缓存 {refs.get('cached', 0)}，"
                f"失败 {len(refs.get('failed') or [])}")
        if refs.get("failed"):
            project.add_problem(4, "reference", "参考图失败：" + ", ".join(str(x) for x in refs["failed"][:8]))
        if provider == "hunyuan":
            job.say("切换显存：卸载 ComfyUI，加载 Hunyuan3D")
            resources.bring(settings, "hunyuan", log_fn(job))
            modelgen.ensure_hunyuan(settings, log_fn(job))
        elif provider == "trellis":
            job.say("切换显存：保留 ComfyUI，加载 TRELLIS.2 权重")
            resources.bring(settings, "comfy", log_fn(job))
            imagegen.ensure_comfy(settings, log_fn(job), timeout=240)
        else:
            resources.bring(settings, "none", log_fn(job))

    for part in todo:
        job.checkpoint()
        part["status"] = "building"
        project.data["parts"] = parts
        project.save()
        started = time.time()
        job.say(f"建模 {part['id']} · {part['name']}（{len(durations) + 1}/{len(todo)}）")
        spec = _part_spec(part, project.data.get("layout") or {}, cfg)
        out_dir = parts_dir / part["id"]
        preview = out_dir / f"{part['id']}.jpg"
        try:
            result = modelgen.generate(
                settings, provider, spec, "part", out_dir, textures,
                int(cfg.get("faces") or 2500),
                bool(cfg.get("use_texture", True)),
                bool(cfg.get("use_pipeline", True)),
                log=log_fn(job),
                use_library=not force and not only,
            )
            part.update(
                {
                    "status": "done",
                    "file": project.rel(Path(result["glb"])) if result.get("glb") else "",
                    "preview": project.rel(preview) if preview.is_file() else "",
                    "provider": result.get("provider"),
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
    project.invalidate_from(4)
    return {"summary": summary, "done": len(done), "failed": failed, "seconds": total_seconds}


def regenerate_part(project, settings, part_id: str, params, job) -> dict:
    return run_step4(project, settings, {**params, "part_ids": [part_id], "force": True}, job)


def delete_part(project, part_id: str) -> dict:
    parts = [p for p in project.data.get("parts") or [] if p["id"] != part_id]
    project.data["parts"] = parts
    project.save()
    return {"parts": parts}


def update_part(project, part_id: str, patch: dict) -> dict:
    for part in project.data.get("parts") or []:
        if part["id"] == part_id:
            for key in ("name", "placement", "prompt", "material", "prim", "size", "anchor", "offset"):
                if key in patch and patch[key] is not None:
                    part[key] = patch[key]
            part["updated_at"] = time.time()
            project.save()
            return part
    raise ValueError("找不到零件：" + part_id)


# ------------------------------------------------------------------- step 5
HDRI_BY_TOD = {
    "dawn": ("spruit_sunrise", 0.45, 40),
    "noon": ("kloofendal_48d_partly_cloudy_puresky", 0.4, 120),
    "dusk": ("venice_sunset", 0.45, 200),
    "night": ("moonless_golf", 0.3, 0),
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
    """Pick the ground set from what the brief actually says, not from a default."""
    text = " ".join([str(project.data.get("description") or ""),
                     str(layout.get("title") or ""),
                     " ".join(str(x) for x in (layout.get("palette") or []))]).lower()
    if any(k in text for k in ("雪", "snow", "冬", "冰", "frost")):
        return "snow"
    if any(k in text for k in ("草", "林", "forest", "moss", "苔")):
        return "moss"
    if any(k in text for k in ("沙", "desert", "荒漠", "土")):
        return "sand"
    return "concrete"


def _hdri_env(time_of_day: str) -> dict:
    """CC0 Poly Haven HDRI as the environment light. Flat world colour was
    making every render look like a product shot on a seamless backdrop."""
    name, strength, rot = HDRI_BY_TOD.get(str(time_of_day or "dusk"), HDRI_BY_TOD["dusk"])
    path = Path(__file__).resolve().parents[1] / "assets" / "hdri" / f"{name}.hdr"
    if not path.is_file():
        return {}
    return {"SF_HDRI": str(path), "SF_HDRI_STRENGTH": strength, "SF_HDRI_ROT": rot}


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


def _objects_with_prototypes(project, objects: list[dict]) -> list[dict]:
    """Attach the project's imported prototype to every aggregate object."""
    protos = project.data.get("prototypes") or {}
    if not protos:
        return list(objects)
    out = []
    for obj in objects:
        item = dict(obj)
        if scatter.is_aggregate(item):
            kind = "rock" if scatter.prototype_for(item) == "rock" else "tree"
            label = str(item.get("label") or "")
            own = scatter.prototype_key(label, kind)
            rel = str(protos.get(own) or protos.get(kind) or "")
            path = project.abs(rel) if rel else None
            if path is not None and path.is_file():
                item["prototype"] = str(path)
            # only the bucket this label actually names: importing one cedar must
            # not turn every broadleaf grove into cedar
            wanted = scatter.primary_species(label, kind)
            available = {}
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
    # a grove/rock field is not placed as one object: step 5 instances it from the
    # project prototype, so its record must not enter the single-mesh list
    aggregate_ids = {str(o.get("id")) for o in (layout.get("objects") or []) if scatter.is_aggregate(o)}
    if aggregate_ids:
        models = [m for m in models if str(m.get("id")) not in aggregate_ids]
    shell = layout.get("shell") or None
    if not models and not shell:
        raise RuntimeError("没有可用的场景模型，请先完成第 3 步")
    # parts are optional: a scene can be just the massing models

    job.total = 4
    job.say("计算零件落位…")
    placement = planner.resolve_placement(layout, parts)
    overrides = project.data.get("placement") or {}
    for pid, patch in overrides.items():
        if pid in placement:
            placement[pid].update({k: patch[k] for k in ("pos", "rot", "scale") if k in patch})
    project.data["placement"] = placement
    project.save()
    job.advance(f"落位完成：{len(placement)} 个零件（可为 0）")

    project.backup("before_integrate", ["project.json", "models/scene/integrated"])
    job.say("备份到 backups/")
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
        # an imported prototype (one good tree/rock) is reused by every aggregate
        # in this project, so a single cloud generation upgrades all groves
        "objects": _objects_with_prototypes(project, layout.get("objects") or []),
        "prototypes": project.data.get("prototypes") or {},
    }
    textures = ensure_textures(project)
    _ensure_scheme_textures(project, settings, cfg, job)
    out_dir = project.dir("integrated")
    manifest_path = out_dir / "integrate_input.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    # Blender needs the VRAM for EEVEE/Cycles: shut the generators down first
    resources.bring(settings, "none", log_fn(job))
    job.advance("Blender 融合场景模型与零件…")
    env_extra = _hdri_env(str(cfg.get("time_of_day") or "dusk"))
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
    placement[part_id] = current
    project.data["placement"] = placement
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
        "source_blend": project.abs(integrated.get("blend") or "") and str(project.abs(integrated.get("blend"))),
    }


def _kind_for_label(label, materials) -> str:
    text = " ".join(str(x) for x in [label] + list(materials or []))
    for kind in ("metal", "wood", "foliage", "moss", "sand", "plaster", "tile", "stone"):
        if kind in text.lower():
            return kind
    return "stone"


def run_step6(project, settings, params, job) -> dict:
    cfg = step_cfg(settings, 6, params)
    integrated = project.data.get("integrated") or {}
    if not integrated:
        raise RuntimeError("请先完成第 5 步场景融合")
    # UE is the heaviest RAM consumer of the chain: make sure no generator is up
    resources.bring(settings, "none", log_fn(job))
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
    launch = bool(params.get("launch"))
    if launch:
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