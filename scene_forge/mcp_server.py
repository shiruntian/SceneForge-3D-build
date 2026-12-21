"""SceneForge MCP Server — zero-dependency Model Context Protocol server
for multimodal AI models and agents (Stdio + Streamable HTTP).

Enables any MCP-compatible multimodal agent (Antigravity, Claude Desktop/Code,
Cursor, Codex, Gemini CLI, etc.) to co-design, build, visually inspect, and
iteratively polish 3D models and full 3D scenes step by step.

Transports:
    Stdio (default):
        py -3.12 -m scene_forge.mcp_server
    Streamable HTTP (standalone):
        py -3.12 -m scene_forge.mcp_server --http --host 127.0.0.1 --port 8771
    Also mounted on the SceneForge workbench FastAPI app at POST /mcp.
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import io
import json
import math
import os
import shutil
import sys
import threading
import time
import traceback
import uuid
from pathlib import Path
from typing import Any

from . import (
    asset_catalog,
    asset_fetch,
    asset_preflight,
    asset_presets,
    audit as audit_mod,
    auto as auto_mod,
    config,
    jobs as jobs_mod,
    library,
    pipeline,
    planner,
    quality,
    store,
)
from .providers import blender as blender_mod
from .providers import imagegen, modelgen, resources, unreal

SERVER_NAME = "sceneforge-mcp"
SERVER_VERSION = "2.1.0"
SUPPORTED_PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
MODELING_POLICY = (
    "简单几何、规则硬表面、远景和快速预演优先由宿主直接用代码建模，无需调用 SceneForge。"
    "用户点名铸景或维护已有工程时按需使用工具。只有目标镜头能看清精细结构且代码难以还原时，"
    "才考虑单件高精生成。先查匹配的现有资产，8 GB 显存逐件处理，检查预览后再决定是否重做。"
    "使用云端或上传参考图前确认用户已授权。"
)
AI_PROVIDERS = ("trellis", "hunyuan", "tripo")
_LOCAL_3D_LOCK = threading.Lock()

# Shared job manager (when mounted in api.py, api.py binds its own MANAGER)
_MCP_MANAGER = jobs_mod.JobManager()


def _manager() -> jobs_mod.JobManager:
    # Stdio does not need to import the Web workbench or initialize FastAPI.
    return getattr(sys.modules.get(f"{__package__}.api"), "MANAGER", _MCP_MANAGER)


def _settings() -> dict:
    return config.load_settings()


def _load_project(pid: str) -> store.Project:
    if not pid:
        raise ValueError("必须提供 project_id")
    return store.Project.load(str(pid))


# ------------------------------------------------------------ multimodal helper
def _encode_image_block(path: Path | str, max_side: int = 1024, quality_jpg: int = 84) -> dict | None:
    """Convert an image file into a compact MCP image content block so
    multimodal agents can directly inspect renders without blowing context."""
    p = Path(path)
    if not p.is_file() or p.stat().st_size < 64:
        return None
    try:
        from PIL import Image

        with Image.open(p) as im:
            im = im.convert("RGB")
            w, h = im.size
            if max(w, h) > max_side:
                im.thumbnail((max_side, max_side), Image.LANCZOS)
            buf = io.BytesIO()
            im.save(buf, format="JPEG", quality=quality_jpg, optimize=True)
            data = base64.b64encode(buf.getvalue()).decode("ascii")
            return {"type": "image", "data": data, "mimeType": "image/jpeg"}
    except Exception:
        # Fallback to raw bytes if Pillow fails on an unusual image
        raw = p.read_bytes()
        if len(raw) > 2 * 1024 * 1024:
            return None
        ext = p.suffix.lower()
        mime = "image/png" if ext == ".png" else ("image/webp" if ext == ".webp" else "image/jpeg")
        return {"type": "image", "data": base64.b64encode(raw).decode("ascii"), "mimeType": mime}


def _text_block(payload: Any) -> dict:
    if isinstance(payload, str):
        return {"type": "text", "text": payload}
    return {"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}


def _tool_result(payload: Any, image_paths: list[tuple[str, Path]] | None = None,
                 max_images: int = 4, is_error: bool = False) -> dict:
    content: list[dict] = [_text_block(payload)]
    if image_paths and not is_error:
        added = 0
        for label, path in image_paths:
            if added >= max_images:
                break
            block = _encode_image_block(path)
            if block:
                content.append({"type": "text", "text": f"[视觉预览] {label} ({path})"})
                content.append(block)
                added += 1
    return {"content": content, "isError": bool(is_error)}


# --------------------------------------------------------------- async runner
def _run_or_start(project: store.Project, step: int, kind: str, title: str,
                  fn, total: int = 1, wait: bool = False, local_3d: bool = False) -> dict:
    """Either run synchronously (for fast steps) or launch on JobManager."""
    def run(job):
        if not local_3d:
            return fn(job)
        if not _LOCAL_3D_LOCK.acquire(blocking=False):
            job.say("等待本地 3D 生成任务释放显存")
            while not _LOCAL_3D_LOCK.acquire(timeout=0.5):
                job.checkpoint()
        try:
            job.checkpoint()
            return fn(job)
        finally:
            _LOCAL_3D_LOCK.release()

    job = _manager().start(project, step, kind, title, run, total, wait=wait)
    if wait:
        if job.status != "done":
            raise RuntimeError(job.error or job.message or job.status)
        return {"mode": "sync", "result": job.result, "elapsed": job.elapsed, "log_tail": job.log[-25:]}
    return {
        "mode": "async",
        "job_id": job.id,
        "status": job.status,
        "title": job.title,
        "hint": "保持服务运行，用 sf_job_status(job_id=..., wait_seconds=15) 轮询。完成后查看 result 中的路径与预览。",
    }


# -------------------------------------------------------------- tool handlers
def _t_env_status(args: dict) -> dict:
    settings = _settings()
    probe = bool(args.get("probe", True))
    hw = auto_mod.hardware_tier()
    cat_stats = asset_catalog.stats()
    sp_stats = asset_presets.stats()
    lib_stats = library.stats(settings)
    pbr_stats = asset_fetch.list_pbr_sources()
    env_entries = config.detect_environment(settings) if probe else []
    ready_map = {e["key"]: {"status": e["status"], "detail": e.get("detail", "")} for e in env_entries}
    recs = []
    if hw["tier"] == "8gb":
        recs.append("8 GB 显存建议优先复用 CC0 资产、程序化风格（含 classical_cn/modern）或事后 PBR 重赋材质（sf_model_retexture）；仅近景难件串行跑 TRELLIS.2（Hunyuan3D 本地纹理已废弃）。")
    if sp_stats.get("missing"):
        recs.append(f"树种库缺 {', '.join(sp_stats['missing'])}（当前 {sp_stats['ready']}/{sp_stats['total']} 就绪）。")
    if probe and ready_map.get("blender", {}).get("status") != "ok":
        recs.append("Blender 未就绪：请先在 settings.json 中配置 blender_exe。")
    return _tool_result({
        "hardware": hw,
        "vram": resources.vram(),
        "services": resources.running(),
        "environment": ready_map,
        "catalog": {"ready": cat_stats["ready"], "total": cat_stats["total"]},
        "species": {"ready": sp_stats["ready"], "total": sp_stats["total"], "missing": sp_stats["missing"]},
        "pbr_textures": {"ready": pbr_stats["ready"], "total": pbr_stats["total"]},
        "cache_library": {"entries": lib_stats["entries"], "reuse": lib_stats["reuse"]},
        "recommendations": recs,
    })


def _t_project_list(args: dict) -> dict:
    return _tool_result({"projects": store.list_projects(), "root": str(config.projects_root())})


def _t_project_create(args: dict) -> dict:
    description = str(args.get("description") or "").strip()
    if not description:
        raise ValueError("description 不能为空")
    name = str(args.get("name") or description[:18]).strip()
    project = store.Project.create(name, description)
    project.log(1, "MCP 工程创建：" + description[:120])
    plan = _build_recommendation(description, str(args.get("mode") or "scene"), _settings(), brief=args.get("brief"))
    if isinstance(args.get("brief"), dict) and args["brief"]:
        pipeline.update_brief(project, args["brief"])
    return _tool_result({
        "project_id": project.data["id"],
        "name": project.data["name"],
        "description": project.data["description"],
        "path": str(project.path),
        "brief_spec": project.data.get("brief_spec") or {},
        "recommended_plan": plan,
        "next_action": plan["options"][0]["when"],
    })


def _t_project_status(args: dict) -> dict:
    project = _load_project(args.get("project_id"))
    data = project.public(include_jobs=False)
    layout = data.get("layout") or {}
    shells = layout.get("shells") or ([layout["shell"]] if layout.get("shell") else [])
    summary = {
        "project_id": data.get("id"),
        "name": data.get("name"),
        "description": data.get("description"),
        "overall_progress": data.get("overall"),
        "steps": data.get("steps_view"),
        "brief_spec": data.get("brief_spec") or {},
        "references": data.get("aux_uploads") or [],
        "selected_image": data.get("selected_image"),
        "images_count": len(data.get("images") or []),
        "layout_summary": {
            "style": layout.get("style"),
            "source": layout.get("source"),
            "objects_count": len(layout.get("objects") or []),
            "shells_count": len(shells),
            "camera": layout.get("camera"),
            "ground": layout.get("ground"),
            "palette": layout.get("palette"),
        },
        "objects": [
            {"id": o.get("id"), "label": o.get("label"), "prim": o.get("prim"),
             "size": o.get("size"), "pos": o.get("pos"), "rot": o.get("rot"),
             "material": o.get("material"), "species": o.get("species")}
            for o in (layout.get("objects") or [])
        ],
        "shells": shells,
        "hero": data.get("hero"),
        "models": [
            {"id": m.get("id"), "label": m.get("label"), "status": m.get("status"),
             "provider": m.get("provider"), "faces": m.get("faces"), "file": m.get("file"),
             "catalog_id": m.get("catalog_id")}
            for m in (data.get("models") or [])
        ],
        "parts": [
            {"id": p.get("id"), "name": p.get("name"), "status": p.get("status"),
             "provider": p.get("provider"), "anchor": p.get("anchor"), "offset": p.get("offset"),
             "size": p.get("size"), "catalog_id": p.get("catalog_id")}
            for p in (data.get("parts") or [])
        ],
        "integrated": data.get("integrated"),
        "engine": {k: v for k, v in (data.get("engine") or {}).items() if k != "manifest_data"},
        "audit": data.get("audit"),
        "problems": data.get("problems") or [],
        "suggestions": data.get("suggestions") or [],
        "active_jobs": [j.snapshot() for j in _manager().active_for(project.data.get("id", ""))],
    }
    return _tool_result(summary)


def _build_recommendation(description: str, mode: str, settings: dict,
                          brief: dict | None = None) -> dict:
    from . import components as comp_mod
    hw = auto_mod.hardware_tier()
    # Planning must not wait on cold ComfyUI/Hunyuan endpoints or select cloud services.
    brief = dict(brief or {})
    extra = brief.get("extra") or {}
    needs_detail = (
        brief.get("quality_priority") != "fast_draft"
        and extra.get("detail_visible") is True
        and extra.get("procedural_sufficient") is False
    )
    pol = {
        "tier": hw,
        "models": {"provider": "trellis" if needs_detail else "procedural", "hero": False},
        "parts": {"provider": "procedural"},
        "scope": "single_asset" if needs_detail else "direct_modeling",
        "notes": [MODELING_POLICY],
    }
    style = comp_mod.style_for(description)
    tod = auto_mod._tod(description)
    cat_hits = asset_catalog.match_scored(description, limit=5)
    ready_hits = [
        {"id": e["id"], "label": e["label"], "score": s, "ready": bool(asset_catalog.lookup(e["id"]))}
        for s, e in cat_hits if s >= asset_catalog.MIN_MATCH_SCORE
    ]
    # Dynamically identify which requirement dimensions are still open so the
    # calling agent asks naturally and never forces rigid fixed answers.
    discovery_dimensions = [
        {
            "key": "references_and_prototype",
            "label": "参考资料与现实原型",
            "known": bool(brief.get("real_world_prototype") or brief.get("reference_notes")),
            "guidance": "询问用户手上是否有参考图/平面图/多视图/实物原型；若没有且题材存在现实原型或历史建筑（如故宫、名胜、特定器械等），请智能体主动联网搜集总平布局图、多角度视图、单体细节图与真实尺度数据。",
        },
        {
            "key": "target_platform",
            "label": "目标平台",
            "known": bool(brief.get("target_platform")),
            "guidance": "例如 PC 端 / 主机 / 移动端 / VR / 影视离线渲染等（灵活读取用户真实说明，不限固定选项）。",
        },
        {
            "key": "poly_budget",
            "label": "面数与精度预算",
            "known": bool(brief.get("poly_budget") or brief.get("target_faces")),
            "guidance": "例如高模 / UE5 Nanite 高精度 / 次世代中模 / 轻量低模，以及贴图与 PBR 材质细节要求。",
        },
        {
            "key": "art_style",
            "label": "美术风格与考据程度",
            "known": bool(brief.get("art_style")),
            "guidance": "例如历史考据写实 PBR / 现代写实 / 风格化 / 国风古建 / 科幻等。",
        },
        {
            "key": "use_case_and_export",
            "label": "使用场景与导出格式",
            "known": bool(brief.get("use_case") or brief.get("export_formats")),
            "guidance": "例如 UE5 游戏开发（.uproject + FBX/Nanite/碰撞）、Unity、Blender 渲染成片（.blend）、通用交付（GLB/FBX）等。",
        },
    ]
    if mode != "single_model":
        discovery_dimensions.append({
            "key": "scope_and_atmosphere",
            "label": "场景范围、核心特写区与氛围",
            "known": bool(brief.get("scope_focus") or brief.get("time_of_day")),
            "guidance": "明确重点近景主角区域与远景范围（如故宫是聚焦太和殿广场中轴还是整片宫殿群），以及时段/天气氛围。",
        })

    missing_dims = [d["key"] for d in discovery_dimensions if not d["known"]]
    reference_pack_checklist = (
        [
            "主视角概念图/实拍图（定整体氛围与配色）",
            "总平面图/空间布局图（定轴线、院落进深、建筑相对位置与真实尺度）",
            "多角度外观视图（鸟瞰、正立面、侧立面、人眼透视）",
            "核心单体与建筑构件细节图（如屋顶形式、斗拱/立柱/台基/栏杆/雕刻/陈设等，可直接绑定到第 3 步具体对象作为建模参考）",
        ]
        if mode != "single_model"
        else [
            "正面/侧面/背面/3/4 多角度实拍或设定图",
            "关键材质与局部工艺特写（纹饰、接缝、做旧/金属/木石质感）",
            "真实物理尺寸与比例基准",
        ]
    )

    options = [
        {
            "tier": "procedural_exact" if mode == "single_model" else "layout_first_then_escalate",
            "label": "直接建模或复用已核对的资产",
            "when": "优先用代码处理规则结构和背景，按最终镜头审图。需要精确还原时核对尺寸、材质与轮廓。",
        },
        {
            "tier": "fidelity_custom" if mode == "single_model" else "fidelity_phased",
            "label": "只精建有明显差距的单体",
            "when": "特写能看清细节且代码难以还原时，先检查本机环境，用单体参考图试做一件并对照预览。",
        },
    ]
    if needs_detail:
        options.reverse()
    questions = []
    if needs_detail and "references_and_prototype" in missing_dims:
        questions.append("有没有能看清主体轮廓和关键细节的参考图？")
    return {
        "mode": mode,
        "hardware": hw,
        "inferred_style": style,
        "inferred_time_of_day": tod,
        "quality_first_principle": MODELING_POLICY,
        "brief_received": brief,
        "discovery_dimensions": discovery_dimensions,
        "missing_dimensions": missing_dims,
        "reference_pack_checklist": reference_pack_checklist,
        "default_policy": pol,
        "direct_catalog_matches": ready_hits,
        "options": options,
        "suggested_questions_for_user": questions,
    }


def _t_recommend_plan(args: dict) -> dict:
    settings = _settings()
    desc = str(args.get("description") or "").strip()
    pid = str(args.get("project_id") or "").strip()
    brief = dict(args.get("brief") or {})
    if pid:
        project = _load_project(pid)
        if not desc:
            desc = str(project.data.get("description") or "")
        saved = project.data.get("brief_spec") or {}
        brief = {**saved, **brief, "extra": {**(saved.get("extra") or {}), **(brief.get("extra") or {})}}
    if not desc:
        raise ValueError("请提供 description 或 project_id")
    mode = str(args.get("mode") or "scene").lower()
    return _tool_result(_build_recommendation(desc, mode, settings, brief=brief))


def _t_project_brief(args: dict) -> dict:
    project = _load_project(args.get("project_id"))
    if args.get("read_only"):
        return _tool_result({
            "project_id": project.data["id"],
            "brief_spec": project.data.get("brief_spec") or {},
            "references": project.data.get("aux_uploads") or [],
        })
    spec_fields = (
        "target_platform", "poly_budget", "target_faces", "art_style", "use_case",
        "export_formats", "quality_priority", "real_world_prototype", "scope_focus",
        "time_of_day", "reference_notes", "append_notes", "phased_plan", "extra",
    )
    patch = {k: args[k] for k in spec_fields if k in args}
    if isinstance(args.get("brief"), dict):
        patch = {**args["brief"], **patch}
    spec = pipeline.update_brief(project, patch)
    return _tool_result({
        "project_id": project.data["id"],
        "brief_spec": spec,
        "references_count": len(project.data.get("aux_uploads") or []),
    })


def _t_reference_add(args: dict) -> dict:
    project = _load_project(args.get("project_id"))
    raw_bytes = None
    if args.get("data_base64"):
        raw_bytes = base64.b64decode(str(args["data_base64"]).split(",")[-1])
    res = pipeline.add_reference_media(
        project,
        role=str(args.get("role") or "prototype"),
        label=str(args.get("label") or ""),
        source_path=args.get("path"),
        raw_bytes=raw_bytes,
        source_url=args.get("url"),
        notes=str(args.get("notes") or ""),
        target_object_id=str(args.get("target_object_id") or ""),
        select=bool(args.get("select", True)),
    )
    img_path = Path(res["abs_path"])
    role = res["role"]
    lbl = res["record"].get("label") or res["record"].get("id") or role
    return _tool_result(
        {
            "project_id": project.data["id"],
            "role": role,
            "record": res["record"],
            "total_aux_references": len(project.data.get("aux_uploads") or []),
        },
        image_paths=[(f"参考资料 [{role}] {lbl}", img_path)],
        max_images=1,
    )


def _t_inspect_visual(args: dict) -> dict:
    project = _load_project(args.get("project_id"))
    target = str(args.get("target") or "auto").lower()
    max_images = max(1, min(6, int(args.get("max_images") or 4)))
    images: list[tuple[str, Path]] = []

    def add_rel(label: str, rel: str):
        if not rel:
            return
        p = project.abs(rel)
        if p.is_file():
            images.append((label, p))

    if target == "path":
        raw_p = str(args.get("path") or "")
        p = Path(raw_p) if Path(raw_p).is_absolute() else project.abs(raw_p)
        if not p.is_file():
            raise FileNotFoundError("找不到预览图：" + str(p))
        images.append((p.name, p))
    elif target == "images":
        for img in (project.data.get("images") or [])[:max_images]:
            add_rel(f"场景图 {img.get('id')}", img.get("file") or "")
    elif target == "references":
        sel = project.data.get("selected_image") or {}
        if sel.get("file"):
            add_rel(f"主参考图 {sel.get('id')}", sel.get("file") or "")
        for ref in (project.data.get("aux_uploads") or [])[:max_images]:
            role_tag = ref.get("role") or "ref"
            add_rel(f"参考资料[{role_tag}] {ref.get('label') or ref.get('name')}", ref.get("file") or "")
    elif target == "selected":
        sel = project.data.get("selected_image") or {}
        add_rel(f"已选场景图 {sel.get('id')}", sel.get("file") or "")
    elif target == "layout_map":
        lm = project.data.get("layout_map") or {}
        add_rel("2D 俯视布局图", lm.get("file") or "images/layout_map.png")
    elif target == "blockout":
        bo = project.data.get("blockout") or {}
        add_rel("第 2 步白模渲染", bo.get("preview") or "models/blockout/blockout.jpg")
        lm = project.data.get("layout_map") or {}
        add_rel("2D 俯视布局图", lm.get("file") or "images/layout_map.png")
    elif target == "hero":
        hero = project.data.get("hero") or {}
        add_rel("主体建筑 Hero 预览", hero.get("preview") or "")
    elif target == "models":
        mp = project.data.get("models_preview") or {}
        if mp.get("preview"):
            add_rel("第 3 步汇总预览", mp["preview"])
        for m in project.data.get("models") or []:
            if m.get("preview"):
                add_rel(f"模型 {m.get('id')} ({m.get('label')})", m["preview"])
    elif target == "parts":
        for p in project.data.get("parts") or []:
            if p.get("preview"):
                add_rel(f"零件 {p.get('id')} ({p.get('name')})", p["preview"])
    elif target == "integrated":
        integ = project.data.get("integrated") or {}
        add_rel("成片主视角", integ.get("preview") or "integrated/integrate.jpg")
        for idx, v in enumerate(integ.get("views") or []):
            if v != integ.get("preview"):
                add_rel(f"成片视角 {idx + 1}", v)
    else:
        # auto: return the latest stage's key visuals
        integ = project.data.get("integrated") or {}
        if integ.get("preview"):
            add_rel("成片主视角", integ["preview"])
            for idx, v in enumerate((integ.get("views") or [])[:2]):
                if v != integ.get("preview"):
                    add_rel(f"成片视角 {idx + 1}", v)
        else:
            bo = project.data.get("blockout") or {}
            if bo.get("preview"):
                add_rel("白模预览", bo["preview"])
            lm = project.data.get("layout_map") or {}
            if lm.get("file"):
                add_rel("俯视布局图", lm["file"])
            sel = project.data.get("selected_image") or {}
            if sel.get("file"):
                add_rel("已选场景图", sel["file"])

    return _tool_result(
        {
            "project_id": project.data["id"],
            "target": target,
            "found": len(images),
            "files": [{"label": lbl, "path": str(p)} for lbl, p in images[:max_images]],
        },
        image_paths=images,
        max_images=max_images,
    )


def _t_job_status(args: dict) -> dict:
    job_id = str(args.get("job_id") or "").strip()
    if not job_id:
        raise ValueError("必须提供 job_id")
    wait_s = max(0.0, min(30.0, float(args.get("wait_seconds") or 0.0)))
    deadline = time.time() + wait_s
    mgr = _manager()
    snap = None
    while True:
        job = mgr.get(job_id)
        if job is not None:
            snap = job.snapshot()
            if snap.get("status") not in ("running", "paused") or time.time() >= deadline:
                break
        else:
            for root in (config.projects_root(), config.APP_ROOT / "temp" / "single_jobs"):
                if not root.is_dir():
                    continue
                for jf in root.glob("*/jobs.json"):
                    try:
                        snap = json.loads(jf.read_text(encoding="utf-8")).get(job_id)
                    except (OSError, ValueError):
                        continue
                    if snap:
                        break
                if snap:
                    break
            break
        time.sleep(1.0)
    if snap is None:
        raise FileNotFoundError("找不到任务：" + job_id)
    snap["log"] = (snap.get("log") or [])[-30:]
    images = []
    if snap.get("kind") == "single-model" and snap.get("status") == "done":
        preview = (snap.get("result") or {}).get("preview")
        if preview:
            images.append(("单体模型预览", Path(preview)))
    return _tool_result(snap, image_paths=images, max_images=1)


def _t_job_control(args: dict) -> dict:
    job_id = str(args.get("job_id") or "").strip()
    action = str(args.get("action") or "").lower()
    job = _manager().get(job_id)
    if not job:
        raise FileNotFoundError("任务已结束或不存在：" + job_id)
    if action == "pause":
        job.pause()
    elif action == "resume":
        job.resume()
    elif action == "cancel":
        job.cancel()
    else:
        raise ValueError("action 必须是 pause / resume / cancel")
    return _tool_result(job.snapshot())


def _t_step1_generate(args: dict) -> dict:
    project = _load_project(args.get("project_id"))
    settings = _settings()
    params = {k: args[k] for k in ("provider", "count", "ratio", "style_spread", "steps",
                                   "cfg", "model", "extra_prompt", "force", "seed") if k in args}
    wait = bool(args.get("wait", params.get("provider") == "procedural_image"))
    res = _run_or_start(
        project, 1, "images", "生成场景图",
        lambda j: pipeline.run_step1(project, settings, params, j),
        total=int(params.get("count") or 4),
        wait=wait,
    )
    imgs = []
    if wait:
        for img in (project.data.get("images") or [])[:4]:
            p = project.abs(img.get("file") or "")
            if p.is_file():
                imgs.append((f"候选图 {img.get('id')}", p))
    return _tool_result(res, image_paths=imgs, max_images=4)


def _t_step1_import_image(args: dict) -> dict:
    project = _load_project(args.get("project_id"))
    raw_bytes = None
    if args.get("data_base64"):
        raw_bytes = base64.b64decode(str(args["data_base64"]).split(",")[-1])
    rec = pipeline.import_scene_image(
        project,
        source_path=args.get("path"),
        raw_bytes=raw_bytes,
        source_url=args.get("url"),
        prompt=str(args.get("prompt") or ""),
        label=str(args.get("label") or "agent-import"),
        select=bool(args.get("select", True)),
    )
    p = project.abs(rec["file"])
    return _tool_result({"image": rec, "next_step": "可使用 sf_step2_build 或由您亲自读图后用 sf_layout_set 搭建第 2 步白模"},
                        image_paths=[(f"已导入场景图 {rec['id']}", p)])


def _t_step1_select(args: dict) -> dict:
    project = _load_project(args.get("project_id"))
    img = pipeline.select_image(project, str(args.get("image_id") or ""))
    project.set_step(1, summary=f"{len(project.data.get('images') or [])} 张 · 已选 {img['id']}")
    p = project.abs(img["file"])
    return _tool_result({"selected_image": img}, image_paths=[(f"已选场景图 {img['id']}", p)])


def _t_step2_build(args: dict) -> dict:
    project = _load_project(args.get("project_id"))
    settings = _settings()
    params = {k: args[k] for k in ("provider", "model", "object_limit", "multi_view", "aux_views",
                                   "controlnet", "layout_selfcheck", "exterior_only", "extra_prompt") if k in args}
    wait = bool(args.get("wait", True))
    res = _run_or_start(
        project, 2, "blockout", "搭建简模与白色方块",
        lambda j: pipeline.run_step2(project, settings, params, j),
        total=4,
        wait=wait,
    )
    imgs = []
    if wait:
        bo = project.data.get("blockout") or {}
        lm = project.data.get("layout_map") or {}
        if bo.get("preview") and project.abs(bo["preview"]).is_file():
            imgs.append(("第 2 步 3D 白模预览", project.abs(bo["preview"])))
        if lm.get("file") and project.abs(lm["file"]).is_file():
            imgs.append(("第 2 步 2D 俯视布局图", project.abs(lm["file"])))
    return _tool_result(res, image_paths=imgs, max_images=2)


def _t_layout_set(args: dict) -> dict:
    project = _load_project(args.get("project_id"))
    raw_layout = args.get("layout")
    if not isinstance(raw_layout, dict):
        raise ValueError("layout 必须是字典对象，包含 objects 等字段")
    res = pipeline.apply_custom_layout(
        project, _settings(), raw_layout,
        normalize=bool(args.get("normalize", True)),
        render_blockout=bool(args.get("render_blockout", True)),
        limit=int(args.get("limit") or 24),
    )
    imgs = []
    bo = res.get("blockout") or {}
    lm = res.get("layout_map") or {}
    if bo.get("preview") and project.abs(bo["preview"]).is_file():
        imgs.append(("第 2 步 3D 白模预览", project.abs(bo["preview"])))
    if lm.get("file") and project.abs(lm["file"]).is_file():
        imgs.append(("第 2 步 2D 俯视布局图", project.abs(lm["file"])))
    return _tool_result(res, image_paths=imgs, max_images=2)


def _t_layout_patch(args: dict) -> dict:
    project = _load_project(args.get("project_id"))
    patch = {k: args[k] for k in ("add_objects", "update_objects", "delete_object_ids",
                                  "ground", "palette", "style") if k in args}
    render_bo = bool(args.get("render_blockout", True))
    res = pipeline.patch_layout(project, _settings(), patch, render_blockout=render_bo)
    imgs = []
    if render_bo and (res.get("blockout") or {}).get("preview"):
        p = project.abs(res["blockout"]["preview"])
        if p.is_file():
            imgs.append(("更新后的 3D 白模预览", p))
    if (res.get("layout_map") or {}).get("file"):
        p = project.abs(res["layout_map"]["file"])
        if p.is_file():
            imgs.append(("更新后的 2D 俯视布局图", p))
    return _tool_result(res, image_paths=imgs, max_images=2)


def _t_shell_patch(args: dict) -> dict:
    project = _load_project(args.get("project_id"))
    idx = int(args.get("shell_index") or 0)
    patch = {k: args[k] for k in ("cx", "cy", "width", "depth", "base_z", "wall",
                                  "roof", "roof_rise", "style", "storeys", "openings") if k in args}
    shell = pipeline.patch_shell(project, idx, patch)
    return _tool_result({"shell_index": idx, "shell": shell})


def _t_camera_set(args: dict) -> dict:
    project = _load_project(args.get("project_id"))
    cam = pipeline.set_camera(
        project,
        position=args.get("position"),
        look_at=args.get("look_at"),
        fov=args.get("fov"),
        lock=bool(args.get("lock", True)),
    )
    return _tool_result({"camera": cam})


def _model_params(args: dict) -> dict:
    """MCP is opt-in for expensive providers, independent of workbench settings."""
    provider = str(args.get("provider") or "procedural").lower()
    if provider not in (*AI_PROVIDERS, "procedural"):
        raise ValueError("未知的 3D 生成器：" + provider)
    if (args.get("force_ai") or args.get("hero")) and provider == "procedural":
        raise ValueError("hero 或 force_ai 需要显式指定 trellis、hunyuan 或 tripo")
    params = {k: args[k] for k in _STEP3_OPTIONS if k in args}
    params.update(provider=provider, hero=bool(args.get("hero", False)),
                  use_catalog=bool(args.get("use_catalog", True)))
    if "model_ids" in params and not params["model_ids"]:
        raise ValueError("model_ids 不能为空，处理全部对象时请省略该字段")
    if "hero" in (params.get("model_ids") or []) and not params["hero"]:
        raise ValueError("生成主建筑请同时传 hero=true 并指定 AI 生成器")
    return params


def _t_preflight(args: dict) -> dict:
    project = _load_project(args.get("project_id"))
    params = _model_params(args)
    params["part_provider"] = _model_params({"provider": args.get("part_provider")})["provider"]
    return _tool_result(asset_preflight.scan(project.path, _settings(), params))


def _t_asset_catalog(args: dict) -> dict:
    action = str(args.get("action") or "search").lower()
    if action == "stats":
        return _tool_result({
            "catalog": asset_catalog.stats(),
            "species": asset_presets.stats(),
            "pbr_textures": asset_fetch.list_pbr_sources(),
            "polyhaven_sources": sorted(asset_fetch.CATALOG_SOURCES),
            "grab3d_sources": sorted(asset_fetch.GRAB3D_SOURCES),
            "pbr_sources": sorted(asset_fetch.PBR_TEXTURE_SOURCES),
        })
    if action == "list_pbr":
        return _tool_result(asset_fetch.list_pbr_sources())
    if action == "fetch_pbr":
        pbr_name = str(args.get("pbr_name") or args.get("asset_id") or "").strip()
        if not pbr_name:
            raise ValueError("fetch_pbr 必须提供 pbr_name（如 brick / marble / terracotta / wood）")
        res = asset_fetch.fetch_pbr_texture(
            pbr_name,
            slug=str(args.get("slug") or "").strip() or None,
            res=str(args.get("res") or "1k"),
            force=bool(args.get("force", False)),
        )
        return _tool_result(res)
    if action == "fetch_cc0":
        asset_id = str(args.get("asset_id") or "").strip()
        if not asset_id:
            raise ValueError("fetch_cc0 必须提供 asset_id")
        source = str(args.get("source") or "auto").lower()
        slug = str(args.get("slug") or "").strip() or None
        force = bool(args.get("force", False))
        if source == "species" or asset_id in asset_fetch.SPECIES_SOURCES:
            res = asset_fetch.fetch_species(asset_id, slug=slug, force=force)
        elif source == "grab3d" or (source == "auto" and asset_id in asset_fetch.GRAB3D_SOURCES):
            res = asset_fetch.fetch_catalog(asset_id, slug=slug, force=force, provider="grab3d")
        else:
            res = asset_fetch.fetch_catalog(asset_id, slug=slug, force=force, provider="polyhaven")
        imgs = []
        hit = asset_catalog.lookup(asset_id) or asset_presets.lookup(asset_id)
        if hit and hit.get("preview") and Path(hit["preview"]).is_file():
            imgs.append((f"CC0 资产预览 {asset_id}", Path(hit["preview"])))
        return _tool_result(res, image_paths=imgs, max_images=1)
    # default: search
    query = str(args.get("query") or "").strip()
    limit = max(1, min(30, int(args.get("limit") or 10)))
    mesh_only = bool(args.get("mesh_only", True))
    hits = asset_catalog.match_scored(query, limit=limit, mesh_only=mesh_only)
    results = []
    imgs = []
    for score, entry in hits:
        ready = asset_catalog.lookup(entry["id"])
        results.append({
            "id": entry["id"], "label": entry["label"], "category": entry["category"],
            "strategy": entry["strategy"], "material": entry["material"], "size": entry["size"],
            "score": score, "passes_threshold": score >= asset_catalog.MIN_MATCH_SCORE,
            "ready": bool(ready),
            "model": (ready or {}).get("model") or "",
            "license": ((ready or {}).get("meta") or {}).get("license") or "",
        })
        if args.get("include_previews") and ready and ready.get("preview") and Path(ready["preview"]).is_file():
            imgs.append((f"{entry['id']} ({entry['label']})", Path(ready["preview"])))
    return _tool_result({"query": query, "results": results}, image_paths=imgs, max_images=4)


def _t_step3_build(args: dict) -> dict:
    project = _load_project(args.get("project_id"))
    settings = _settings()
    params = _model_params(args)
    wait = bool(args.get("wait", params["provider"] == "procedural"))
    objects = (project.data.get("layout") or {}).get("objects") or []
    res = _run_or_start(
        project, 3, "models", "替换为真实模型",
        lambda j: pipeline.run_step3(project, settings, params, j),
        total=max(1, len(params.get("model_ids") or objects)),
        wait=wait, local_3d=params["provider"] in ("trellis", "hunyuan"),
    )
    imgs = []
    if wait:
        mp = project.data.get("models_preview") or {}
        if mp.get("preview") and project.abs(mp["preview"]).is_file():
            imgs.append(("第 3 步汇总预览", project.abs(mp["preview"])))
    return _tool_result(res, image_paths=imgs, max_images=2)


def _t_model_import(args: dict) -> dict:
    project = _load_project(args.get("project_id"))
    mid = str(args.get("model_id") or "").strip()
    path = Path(str(args.get("path") or ""))
    if not path.is_file():
        raise FileNotFoundError("找不到模型文件：" + str(path))
    obj = next((o for o in (project.data.get("layout") or {}).get("objects") or [] if o["id"] == mid), None)
    if not obj:
        raise ValueError("找不到该布局对象：" + mid)
    out_dir = project.dir("models/scene") / mid
    res = modelgen.import_external(
        _settings(), out_dir, obj, path.read_bytes(), path.name,
        texture_dir=pipeline.ensure_textures(project),
    )
    shape = quality.shape_report(res.get("dims"))
    record = {
        "id": mid,
        "label": obj.get("label"),
        "prim": obj.get("prim"),
        "size": obj.get("size"),
        "pos": obj.get("pos"),
        "rot": obj.get("rot"),
        "material": obj.get("material"),
        "file": project.rel(Path(res["glb"])) if res.get("glb") else "",
        "preview": project.rel(out_dir / (mid + ".jpg")) if (out_dir / (mid + ".jpg")).is_file() else "",
        "provider": str(args.get("provider") or "imported"),
        "license": str(args.get("license") or ""),
        "source": "imported",
        "faces": res.get("faces"),
        "verts": res.get("verts"),
        "shape": shape,
        "quality": {"passed": not shape.get("thin"), "thin": bool(shape.get("thin"))},
        "sig": pipeline._obj_sig(obj),
        "notes": ["外部导入：" + path.name],
        "status": "done",
        "updated_at": time.time(),
    }
    models = [m for m in (project.data.get("models") or []) if m.get("id") != mid]
    models.append(record)
    project.data["models"] = models
    project.invalidate_from(4)
    pipeline.refresh_suggestions(project)
    project.save()
    imgs = []
    if record["preview"] and project.abs(record["preview"]).is_file():
        imgs.append((f"导入模型预览 {mid}", project.abs(record["preview"])))
    return _tool_result({"model": record}, image_paths=imgs, max_images=1)


def _t_model_retexture(args: dict) -> dict:
    """Apply clean UV + CC0/custom PBR maps + AO wear to any bare mesh (0 GPU, ~3s)."""
    pid = str(args.get("project_id") or "").strip()
    project = _load_project(pid) if pid else None
    settings = _settings()
    params = {
        k: args[k]
        for k in ("model_id", "mesh_path", "material", "uv_mode", "wear", "uv_scale",
                  "tint", "tint_strength", "roughness", "metallic", "pbr_dir",
                  "albedo", "normal", "roughness_map", "target_size", "keep_position",
                  "export_fbx", "out_dir", "id", "label", "fetch_pbr", "pbr_name",
                  "pbr_slug", "pbr_res")
        if k in args and args[k] is not None
    }
    res = pipeline.retexture_model(project, settings, params)
    imgs = []
    if res.get("preview") and Path(res["preview"]).is_file():
        imgs.append((f"PBR 重赋材质预览 {res.get('id')}", Path(res["preview"])))
    return _tool_result(res, image_paths=imgs, max_images=1)


def _t_single_model_build(args: dict) -> dict:
    """Dedicated single-asset generation / reuse / polishing workflow."""
    settings = _settings()
    name = str(args.get("name") or args.get("label") or "").strip()
    if not name:
        raise ValueError("必须提供模型名称 name")
    aid = str(args.get("id") or ("asset_" + uuid.uuid4().hex[:12])).strip()
    if not aid or len(aid) > 64 or not all(c.isalnum() or c in "_-" for c in aid) or Path(aid).is_reserved():
        raise ValueError("id 请使用 1 至 64 位字母、数字、下划线或连字符，避开系统保留名")
    provider = str(args.get("provider") or "auto").strip().lower()
    if provider not in ("auto", "catalog", "procedural", *AI_PROVIDERS):
        raise ValueError("未知的单体生成器：" + provider)
    size = [1.0, 1.0, 1.0] if args.get("size") is None else args["size"]
    if not isinstance(size, list) or len(size) != 3 or any(
        type(v) not in (int, float) or not math.isfinite(v) or v <= 0 for v in size
    ):
        raise ValueError("size 必须是三个正数 [宽, 深, 高]，单位米")
    material = str(args.get("material") or "stone")
    prim = str(args.get("prim") or "box")
    detail = str(args.get("detail") or name)
    raw_faces = args.get("faces")
    faces = int(30000 if raw_faces is None else raw_faces)
    if faces < 1:
        raise ValueError("faces 必须大于零")
    ref_image = str(args.get("ref_image") or "").strip() or None
    if ref_image:
        ref = Path(ref_image).expanduser().resolve()
        if not ref.is_file():
            raise FileNotFoundError("找不到单体参考图：" + str(ref))
        if provider not in AI_PROVIDERS:
            raise ValueError("ref_image 需要显式指定 trellis、hunyuan 或 tripo。未启动生成，也未用通用库替代。")
        from PIL import Image
        with Image.open(ref) as im:
            im.verify()
        ref_image = str(ref)

    out_dir = Path(args.get("out_dir") or (config.APP_ROOT / "temp" / "single_models" / aid)).resolve()
    catalog = None
    if provider in ("auto", "catalog"):
        hits = asset_catalog.match_scored(name, limit=1)
        if hits and hits[0][0] >= asset_catalog.MIN_MATCH_SCORE:
            catalog = asset_catalog.lookup(hits[0][1]["id"])
        if catalog and catalog.get("model"):
            provider = "catalog"
        elif provider == "catalog":
            raise ValueError(f"通用资产库中未找到匹配「{name}」的已就绪模型")
        else:
            provider = "procedural"
    out_dir.mkdir(parents=True, exist_ok=True)

    spec = {
        "id": aid,
        "name": str(args.get("prompt_en") or name),
        "label": name,
        "prim": prim,
        "size": size,
        "material": material,
        "detail": detail,
        "faces": faces,
        "palette": list(args.get("palette") or []),
    }
    if args.get("seed") is not None:
        spec["seed"] = int(args["seed"])

    tex_dir = str(config.APP_ROOT / "assets" / "textures" / "pbr")
    overrides = {
        k: args[k] for k in ("steps", "octree", "guidance", "crop", "target_resolution", "atlas", "remesh", "normal_map", "ao")
        if k in args and args[k] is not None
    }
    overrides["strict_assets"] = bool(args.get("strict_assets", provider != "procedural"))

    def _run_build(job):
        job.checkpoint()
        if provider == "catalog":
            # Copy the original for a plain lookup. An explicit size needs the
            # same Blender normalization and new preview as an imported mesh.
            if args.get("size") is not None and size != catalog["entry"]["size"]:
                src = Path(catalog["model"])
                result = modelgen.import_external(settings, out_dir, spec, src.read_bytes(), src.name,
                                                  texture_dir=tex_dir, log=job.say)
                result["preview"] = str(out_dir / f"{aid}.jpg")
                result["source"] = "catalog"
                result["notes"] = ["按请求尺寸归一化资产库模型"]
            else:
                dst = out_dir / f"{aid}.glb"
                shutil.copy2(catalog["model"], dst)
                result = {"glb": str(dst), "preview": ""}
                if catalog.get("preview") and Path(catalog["preview"]).is_file():
                    result["preview"] = str(shutil.copy2(catalog["preview"], out_dir / f"{aid}.jpg"))
            result.update(provider="catalog", catalog_id=catalog["id"], score=hits[0][0],
                          meta=catalog.get("meta") or {})
        else:
            result = modelgen.generate(
                settings, provider, spec, "model", out_dir, tex_dir,
                faces, bool(args.get("use_texture", True)), bool(args.get("use_pipeline", False)),
                log=job.say, overrides=overrides, use_library=bool(args.get("use_library", True)),
                ref_image=ref_image,
            )
        pipeline._require_mesh(result)
        if result.get("provider") == "procedural" and result.get("faces") == 6:
            result.setdefault("notes", []).append("仅生成了六面体，请核对是否符合预期。复杂轮廓需另行建模。")
        return {**result, "id": aid, "name": name}

    wait = bool(args.get("wait", provider not in AI_PROVIDERS))
    if args.get("project_id"):
        project = _load_project(args["project_id"])
    else:
        # Store job metadata outside the scene list and user-selected output directory.
        job_key = "single-" + uuid.uuid4().hex[:12]
        project = store.Project(config.APP_ROOT / "temp" / "single_jobs" / job_key, {"id": job_key})
    response = _run_or_start(project, 3, "single-model", f"单体建模 {name}", _run_build,
                             wait=wait, local_3d=provider in ("trellis", "hunyuan"))
    if not wait:
        return _tool_result({**response, "id": aid, "out_dir": str(out_dir)})
    result = response["result"]
    imgs = []
    if result.get("preview") and Path(result["preview"]).is_file():
        imgs.append((f"单体模型预览 {name}", Path(result["preview"])))
    return _tool_result(result, image_paths=imgs, max_images=1)


def _t_step4_parts(args: dict) -> dict:
    project = _load_project(args.get("project_id"))
    settings = _settings()
    action = str(args.get("action") or "plan").lower()
    if action == "add":
        part = pipeline.add_part(project, args.get("part") or args)
        return _tool_result({"action": "add", "part": part})
    if action == "update":
        pid = str(args.get("part_id") or "")
        part = pipeline.update_part(project, pid, args.get("patch") or args)
        return _tool_result({"action": "update", "part": part})
    if action == "delete":
        pid = str(args.get("part_id") or "")
        return _tool_result({"action": "delete", **pipeline.delete_part(project, pid)})
    if action == "plan":
        params = {k: args[k] for k in ("provider", "limit", "extra_prompt") if k in args}
        res = _run_or_start(
            project, 4, "parts-plan", "规划零件清单",
            lambda j: pipeline.plan_step4(project, settings, params, j),
            total=3, wait=bool(args.get("wait", True)),
        )
        return _tool_result(res)
    if action in ("build", "regenerate"):
        params = {k: args[k] for k in ("provider", "faces", "use_catalog", "force", "part_ids", "strict_assets") if k in args}
        if action == "regenerate":
            pid = str(args.get("part_id") or "")
            if not pid:
                raise ValueError("regenerate 必须提供 part_id")
            params["part_ids"] = [pid]
            params["force"] = True
        if "part_ids" in params and not params["part_ids"]:
            raise ValueError("part_ids 不能为空，处理全部零件时请省略该字段")
        eff_prov = params["provider"] = _model_params(args)["provider"]
        wait = bool(args.get("wait", eff_prov == "procedural"))
        res = _run_or_start(
            project, 4, "parts", "批量零件建模",
            lambda j: pipeline.run_step4(project, settings, params, j),
            total=max(1, len(params.get("part_ids") or project.data.get("parts") or [])),
            wait=wait, local_3d=eff_prov in ("trellis", "hunyuan"),
        )
        return _tool_result(res)
    raise ValueError("未知 action：" + action)


def _t_step5_integrate(args: dict) -> dict:
    project = _load_project(args.get("project_id"))
    settings = _settings()
    # Apply optional placement tweaks before integrate/rerender
    for pid, patch in (args.get("placement_patches") or {}).items():
        if isinstance(patch, dict):
            pipeline.set_placement(project, str(pid), patch)
    mode = str(args.get("mode") or "integrate").lower()
    if mode == "rerender":
        res = pipeline.rerender_integrated(project, settings, args)
        imgs = []
        if res.get("abs_preview") and Path(res["abs_preview"]).is_file():
            imgs.append(("快速打磨重渲染", Path(res["abs_preview"])))
        return _tool_result(res, image_paths=imgs, max_images=1)

    params = {k: args[k] for k in ("time_of_day", "hero_replace_shell", "hero_fill",
                                   "use_species_library", "use_catalog", "texture_scheme",
                                   "skip_dressing", "skip_street_furniture", "strict_assets") if k in args}
    wait = bool(args.get("wait", True))
    res = _run_or_start(
        project, 5, "integrate", "融合场景与零件",
        lambda j: pipeline.run_step5(project, settings, params, j),
        total=4, wait=wait,
    )
    imgs = []
    if wait:
        integ = project.data.get("integrated") or {}
        if integ.get("preview") and project.abs(integ["preview"]).is_file():
            imgs.append(("融合主视角", project.abs(integ["preview"])))
        for idx, v in enumerate((integ.get("views") or [])[:3]):
            if v != integ.get("preview") and project.abs(v).is_file():
                imgs.append((f"融合多视角 {idx + 1}", project.abs(v)))
    return _tool_result(res, image_paths=imgs, max_images=3)


def _t_step6_deliver(args: dict) -> dict:
    project = _load_project(args.get("project_id"))
    settings = _settings()
    action = str(args.get("action") or "audit").lower()
    if action == "audit":
        report = audit_mod.run(project, settings)
        return _tool_result(report)
    if action == "refresh_ue":
        return _tool_result({"engine": pipeline.refresh_engine(project, settings)})
    if action == "open_blender":
        what = str(args.get("what") or "integrate")
        rel = {
            "blockout": (project.data.get("blockout") or {}).get("blend") or "models/blockout/blockout.blend",
            "models": (project.data.get("models_preview") or {}).get("blend") or "models/scene/scene.blend",
            "integrate": (project.data.get("integrated") or {}).get("blend") or "integrated/scene.blend",
        }.get(what, "integrated/scene.blend")
        return _tool_result(blender_mod.open_in_gui(settings, str(project.abs(rel))))
    if action == "export_package":
        target = str(args.get("export_target") or args.get("target") or "universal")
        params = {k: args[k] for k in ("scene_name", "time_of_day") if k in args and args[k] is not None}
        res = pipeline.export_scene_package(project, settings, target=target, params=params)
        return _tool_result(res)
    if action in ("prepare_ue", "launch_ue"):
        params = {k: args[k] for k in ("project_name", "time_of_day", "light_intensity",
                                       "fog_density", "fog_color", "roughness") if k in args}
        params["launch"] = action == "launch_ue"
        res = _run_or_start(
            project, 6, "engine", "生成 UE 工程",
            lambda j: pipeline.run_step6(project, settings, params, j),
            total=3, wait=bool(args.get("wait", True)),
        )
        return _tool_result(res)
    raise ValueError("action 必须是 audit / export_package / prepare_ue / launch_ue / refresh_ue / open_blender")


# --------------------------------------------------------------- tool schemas
_MODEL_OPTIONS = {
    "provider": {"type": "string", "enum": ["procedural", *AI_PROVIDERS], "default": "procedural"},
    "hero": {"type": "boolean", "default": False, "description": "显式开启主建筑 AI 生成，需指定 AI 生成器"},
    "use_catalog": {"type": "boolean", "default": True},
}
_MESH_OPTIONS = {
    "use_library": {"type": "boolean", "default": True},
    "guidance": {"type": "number"},
    "use_texture": {"type": "boolean"},
    "use_pipeline": {"type": "boolean"},
    **{k: {"type": "integer", "minimum": 1}
       for k in ("steps", "octree", "crop", "target_resolution", "atlas", "remesh", "normal_map", "ao")},
}
_STEP3_OPTIONS = {
    **_MODEL_OPTIONS, **_MESH_OPTIONS,
    "extra_prompt": {"type": "string"},
    "model_ids": {"type": "array", "minItems": 1, "items": {"type": "string"},
                  "description": "仅处理指定对象，不传则处理全部待建对象"},
    "faces": {"type": "integer", "minimum": 1},
    "seed": {"type": "integer"},
    "force": {"type": "boolean", "default": False},
    "force_ai": {"type": "boolean", "default": False},
    "strict_assets": {"type": "boolean", "default": True},
}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "sf_env_status",
        "description": "需要评估本地生成条件时查看显存、服务和资产库状态。probe=false 跳过外部服务探测。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "probe": {"type": "boolean", "description": "是否实时探测外部服务端口与版本（默认 true）", "default": True},
            },
        },
        "handler": _t_env_status,
    },
    {
        "name": "sf_project_list",
        "description": "列出本地所有 SceneForge 场景工程及其六步进度与资产统计。",
        "inputSchema": {"type": "object", "properties": {}},
        "handler": _t_project_list,
    },
    {
        "name": "sf_project_create",
        "description": "新建一个 SceneForge 场景工程（仅需单个独立资产时无需建工程），返回初始需求档案与按需建模建议。",
        "inputSchema": {
            "type": "object",
            "required": ["description"],
            "properties": {
                "name": {"type": "string", "description": "工程名称（可选，默认取描述前 18 字）"},
                "description": {"type": "string", "description": "场景或模型详细描述"},
                "mode": {"type": "string", "enum": ["scene", "single_model"], "default": "scene"},
                "brief": {"type": "object", "description": "可选：已收集到的灵活需求档案（目标平台、面数预算、美术风格、使用场景、导出格式、现实原型等）"},
            },
        },
        "handler": _t_project_create,
    },
    {
        "name": "sf_project_brief",
        "description": "读写工程的灵活需求规格档案与考据笔记（目标平台、面数预算、美术风格、使用场景、导出格式、质量优先策略、现实原型、联网考据记录与阶段性规划）。所有字段均开放接收自由描述，不限制固定答案。",
        "inputSchema": {
            "type": "object",
            "required": ["project_id"],
            "properties": {
                "project_id": {"type": "string"},
                "read_only": {"type": "boolean", "default": False},
                "target_platform": {"type": "string", "description": "目标平台，如 PC端 / 主机 / 移动端 / VR / 离线渲染"},
                "poly_budget": {"type": "string", "description": "面数与精度预算，如 高模 / UE5 Nanite / 次世代中模 / 低模"},
                "target_faces": {"type": "integer", "description": "可选：单件参考目标面数（第 3 步未显式传 faces 时自动采用）"},
                "art_style": {"type": "string", "description": "美术风格与考据程度，如 写实 PBR / 历史考据写实 / 风格化 / 国风古建"},
                "use_case": {"type": "string", "description": "使用场景，如 UE游戏开发 / Blender渲染 / 影视预演 / 建筑可视化"},
                "export_formats": {"type": "array", "items": {"type": "string"}, "description": "期望导出格式，如 ['uproject', 'fbx', 'glb', 'blend']"},
                "quality_priority": {"type": "string", "enum": ["fidelity_first", "balanced", "fast_draft"], "default": "balanced"},
                "real_world_prototype": {"type": "string", "description": "对标的现实原型或历史建筑（如 北京故宫太和殿中轴线）"},
                "scope_focus": {"type": "string", "description": "覆盖范围与核心近景特写区域"},
                "time_of_day": {"type": "string", "description": "偏好时段与天气氛围"},
                "reference_notes": {"type": "array", "items": {"type": "string"}, "description": "联网搜集或用户提供的考据笔记、真实尺寸、材质与来源链接"},
                "append_notes": {"type": "boolean", "default": True},
                "phased_plan": {"type": "array", "items": {"type": "object"}, "description": "与用户确认后的量身定制阶段性建设计划"},
                "extra": {"type": "object", "description": "其他任意补充要求"},
            },
        },
        "handler": _t_project_brief,
    },
    {
        "name": "sf_reference_add",
        "description": "向工程入库多维度参考资料图（支持本地路径、HTTP(S)网络图片URL或base64）：可标为 primary(主参考图)、layout_plan(总平布局图)、multi_view(多角度视图)、elevation(立面结构图)、detail(单体细节图) 或 prototype(现实原型)。若传 target_object_id（如 'o01'、'p01' 或 'hero'），将自动绑定为第 3/4 步对应对象的真实建模参考图，且跳过不匹配的通用库替换！",
        "inputSchema": {
            "type": "object",
            "required": ["project_id"],
            "properties": {
                "project_id": {"type": "string"},
                "role": {"type": "string", "enum": ["primary", "layout_plan", "multi_view", "elevation", "detail", "prototype"], "default": "prototype"},
                "label": {"type": "string", "description": "参考图标题（如 太和殿总平面图 / 斗拱彩画细节 / 殿前铜狮）"},
                "path": {"type": "string", "description": "本地图片绝对路径"},
                "url": {"type": "string", "description": "联网检索到的图片直链 HTTP(S) URL"},
                "data_base64": {"type": "string", "description": "图片 base64 编码"},
                "notes": {"type": "string", "description": "该参考图说明（尺寸、朝向、材质细节或来源说明）"},
                "target_object_id": {"type": "string", "description": "可选：绑定到对象 ID（如 o01）、零件 ID（如 p01）或 'hero'，第 3/4 步将直接使用此真实参考图建模"},
                "select": {"type": "boolean", "default": True},
            },
        },
        "handler": _t_reference_add,
    },
    {
        "name": "sf_project_status",
        "description": "读取指定工程的完整状态（六步进度、已选场景图、块面对象列表、外壳、Hero、已生成模型、零件、融合产物、体检分数、问题列表与运行中任务）。",
        "inputSchema": {
            "type": "object",
            "required": ["project_id"],
            "properties": {"project_id": {"type": "string"}},
        },
        "handler": _t_project_status,
    },
    {
        "name": "sf_recommend_plan",
        "description": "评估建模路线。默认直接建模。brief.extra.detail_visible=true 且 procedural_sufficient=false 时建议单件精建，fast_draft 优先。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "description": {"type": "string"},
                "mode": {"type": "string", "enum": ["scene", "single_model"], "default": "scene"},
                "brief": {"type": "object", "description": "可选：用户已说明的部分需求，用于避免重复提问"},
            },
        },
        "handler": _t_recommend_plan,
    },
    {
        "name": "sf_inspect_visual",
        "description": "以多模态图片形式直接查看工程的渲染预览图或参考资料包（references/概念图/2D俯视布局图/3D白模/单体模型/融合多视角成片），供多模态智能体亲自对照参考图审图、提出打磨建议并与用户讨论。",
        "inputSchema": {
            "type": "object",
            "required": ["project_id"],
            "properties": {
                "project_id": {"type": "string"},
                "target": {
                    "type": "string",
                    "enum": ["auto", "references", "images", "selected", "layout_map", "blockout", "hero", "models", "parts", "integrated", "path"],
                    "default": "auto",
                },
                "path": {"type": "string", "description": "当 target='path' 时指定的绝对或工程内相对路径"},
                "max_images": {"type": "integer", "default": 4},
            },
        },
        "handler": _t_inspect_visual,
    },
    {
        "name": "sf_job_status",
        "description": "查询后台异步任务进度与日志；可设 wait_seconds（0-30秒）做轻量短轮询。",
        "inputSchema": {
            "type": "object",
            "required": ["job_id"],
            "properties": {
                "job_id": {"type": "string"},
                "wait_seconds": {"type": "number", "default": 0},
            },
        },
        "handler": _t_job_status,
    },
    {
        "name": "sf_job_control",
        "description": "暂停（pause）、继续（resume）或取消（cancel）正在运行的后台任务。",
        "inputSchema": {
            "type": "object",
            "required": ["job_id", "action"],
            "properties": {
                "job_id": {"type": "string"},
                "action": {"type": "string", "enum": ["pause", "resume", "cancel"]},
            },
        },
        "handler": _t_job_control,
    },
    {
        "name": "sf_step1_generate",
        "description": "第 1 步：生成多张场景概念参考图（ComfyUI 本地 SDXL / 云端图像 API / 本地占位），完成后用 sf_inspect_visual 审图并请用户选定。",
        "inputSchema": {
            "type": "object",
            "required": ["project_id"],
            "properties": {
                "project_id": {"type": "string"},
                "provider": {"type": "string", "enum": ["comfyui", "openai_image", "procedural_image"]},
                "count": {"type": "integer", "description": "生成张数（1-24，建议先 2-4 张快速定方向）"},
                "ratio": {"type": "string", "description": "画幅如 16:9 / 3:2 / 1:1 / 21:9"},
                "style_spread": {"type": "number", "description": "风格发散度 0..1"},
                "steps": {"type": "integer"},
                "extra_prompt": {"type": "string"},
                "force": {"type": "boolean", "default": False},
                "wait": {"type": "boolean", "description": "是否同步等待完成（默认本地 ComfyUI 为 false 防超时）"},
            },
        },
        "handler": _t_step1_generate,
    },
    {
        "name": "sf_step1_import_image",
        "description": "第 1 步导入主参考图：支持本地路径、网络图片 URL 或 base64，直接设为主参考图（更多平面布局图/多视图/单体细节图请用 sf_reference_add 入库）。",
        "inputSchema": {
            "type": "object",
            "required": ["project_id"],
            "properties": {
                "project_id": {"type": "string"},
                "path": {"type": "string", "description": "本地图片绝对路径"},
                "url": {"type": "string", "description": "网络图片 HTTP(S) URL"},
                "data_base64": {"type": "string", "description": "图片 base64 编码"},
                "prompt": {"type": "string"},
                "label": {"type": "string"},
                "select": {"type": "boolean", "default": True},
            },
        },
        "handler": _t_step1_import_image,
    },
    {
        "name": "sf_step1_select",
        "description": "在第 1 步生成的多张候选图中选定最终参考图（image_id 如 img_01）。",
        "inputSchema": {
            "type": "object",
            "required": ["project_id", "image_id"],
            "properties": {
                "project_id": {"type": "string"},
                "image_id": {"type": "string"},
            },
        },
        "handler": _t_step1_select,
    },
    {
        "name": "sf_step2_build",
        "description": "第 2 步：自动规划 3D 空间布局并用 Blender 搭建白模与 2D 俯视示意图，同时返回预览图供审阅。",
        "inputSchema": {
            "type": "object",
            "required": ["project_id"],
            "properties": {
                "project_id": {"type": "string"},
                "provider": {"type": "string", "enum": ["vision", "ollama", "openai_chat", "none"]},
                "object_limit": {"type": "integer"},
                "multi_view": {"type": "boolean"},
                "layout_selfcheck": {"type": "boolean"},
                "extra_prompt": {"type": "string"},
                "wait": {"type": "boolean", "default": True},
            },
        },
        "handler": _t_step2_build,
    },
    {
        "name": "sf_layout_set",
        "description": "多模态智能体直写第 2 步布局：当你亲自看过第 1 步参考图后，可直接提交精确的 3D 布局 JSON（objects/shells/camera/ground/palette/style），自动完成尺度标定、俯视图与 Blender 白模渲染并返回预览图！比 4B 小模型更稳准。",
        "inputSchema": {
            "type": "object",
            "required": ["project_id", "layout"],
            "properties": {
                "project_id": {"type": "string"},
                "layout": {"type": "object", "description": "完整布局 JSON（可读取 sceneforge://layout-schema 资源查看约定）"},
                "normalize": {"type": "boolean", "default": True},
                "render_blockout": {"type": "boolean", "default": True},
                "limit": {"type": "integer", "default": 24},
            },
        },
        "handler": _t_layout_set,
    },
    {
        "name": "sf_layout_patch",
        "description": "细粒度微调布局（增/删/改对象、移动/旋转/改尺寸/改材质/换风格/改配色）。仅移动或旋转对象时自动保留已生成的 3D 模型，不会浪费 GPU 成果！",
        "inputSchema": {
            "type": "object",
            "required": ["project_id"],
            "properties": {
                "project_id": {"type": "string"},
                "add_objects": {"type": "array", "items": {"type": "object"}},
                "update_objects": {"type": "array", "items": {"type": "object"}, "description": "每项含 id 及要更新的字段"},
                "delete_object_ids": {"type": "array", "items": {"type": "string"}},
                "ground": {"type": "object"},
                "palette": {"type": "array", "items": {"type": "string"}},
                "style": {"type": "string", "enum": ["rustic", "townhouse", "industrial", "classical_cn", "modern"]},
                "render_blockout": {"type": "boolean", "default": True},
            },
        },
        "handler": _t_layout_patch,
    },
    {
        "name": "sf_shell_patch",
        "description": "细粒度编辑参数化建筑外壳（楼层高度列表 storeys、屋顶类型 gable/flat 与坡高 roof_rise、立面风格 style、门窗洞口 openings 等）。",
        "inputSchema": {
            "type": "object",
            "required": ["project_id"],
            "properties": {
                "project_id": {"type": "string"},
                "shell_index": {"type": "integer", "default": 0},
                "cx": {"type": "number"},
                "cy": {"type": "number"},
                "width": {"type": "number"},
                "depth": {"type": "number"},
                "storeys": {"type": "array", "items": {"type": "number"}},
                "roof": {"type": "string", "enum": ["gable", "flat"]},
                "roof_rise": {"type": "number"},
                "style": {"type": "string", "enum": ["rustic", "townhouse", "industrial", "classical_cn", "modern"]},
                "openings": {"type": "array", "items": {"type": "object"}},
            },
        },
        "handler": _t_shell_patch,
    },
    {
        "name": "sf_camera_set",
        "description": "设置并锁定工程的摄影机位置（position）、注视点（look_at）与视场角（fov），让 Blender 白模、融合渲染与 UE 严格遵守您与用户商定的镜头构图。",
        "inputSchema": {
            "type": "object",
            "required": ["project_id"],
            "properties": {
                "project_id": {"type": "string"},
                "position": {"type": "array", "items": {"type": "number"}},
                "look_at": {"type": "array", "items": {"type": "number"}},
                "fov": {"type": "number"},
                "lock": {"type": "boolean", "default": True},
            },
        },
        "handler": _t_camera_set,
    },
    {
        "name": "sf_preflight",
        "description": "按本次选用的 provider、hero 和 use_catalog 估算场景资产来源、缺件与生成成本，不启动生成。",
        "inputSchema": {
            "type": "object",
            "required": ["project_id"],
            "properties": {"project_id": {"type": "string"}, **_STEP3_OPTIONS,
                           "part_provider": _MODEL_OPTIONS["provider"]},
        },
        "handler": _t_preflight,
    },
    {
        "name": "sf_asset_catalog",
        "description": "检索 192 通用可复用资产库、7 类树种库与 Poly Haven CC0 PBR 贴图库；支持秒级拉取 CC0 模型（fetch_cc0）或实拍 PBR 贴图包（list_pbr / fetch_pbr，0 显存占用）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["search", "stats", "fetch_cc0", "list_pbr", "fetch_pbr"], "default": "search"},
                "query": {"type": "string", "description": "搜索关键词（中英文均可）"},
                "limit": {"type": "integer", "default": 10},
                "mesh_only": {"type": "boolean", "default": True},
                "include_previews": {"type": "boolean", "default": False},
                "asset_id": {"type": "string", "description": "fetch_cc0 时指定目录 ID 或树种名"},
                "pbr_name": {"type": "string", "description": "fetch_pbr 时指定 PBR 材质名（如 brick / marble / cobblestone / terracotta / fabric）"},
                "res": {"type": "string", "enum": ["1k", "2k", "4k"], "default": "1k"},
                "source": {"type": "string", "enum": ["auto", "polyhaven", "grab3d", "species"], "default": "auto"},
                "slug": {"type": "string", "description": "可选覆盖源站 slug"},
                "force": {"type": "boolean", "default": False},
            },
        },
        "handler": _t_asset_catalog,
    },
    {
        "name": "sf_step3_build",
        "description": "默认用本地资产和程序化建模。只给特写难件显式指定 AI 生成器和 model_ids，使用 hero=true 才生成主建筑。",
        "inputSchema": {
            "type": "object",
            "required": ["project_id"],
            "properties": {
                "project_id": {"type": "string"},
                **_STEP3_OPTIONS,
                "wait": {"type": "boolean"},
            },
        },
        "handler": _t_step3_build,
    },
    {
        "name": "sf_model_import",
        "description": "把外部高质量模型（GLB/FBX/OBJ，如云端混元/Tripo/Meshy/手工建模）导入到工程指定对象槽位，自动归一化尺寸贴地并保留原生 PBR 贴图。",
        "inputSchema": {
            "type": "object",
            "required": ["project_id", "model_id", "path"],
            "properties": {
                "project_id": {"type": "string"},
                "model_id": {"type": "string"},
                "path": {"type": "string"},
                "provider": {"type": "string", "default": "imported"},
                "license": {"type": "string", "description": "如 CC0-1.0 / project / custom"},
            },
        },
        "handler": _t_model_import,
    },
    {
        "name": "sf_model_retexture",
        "description": "零显存裸模 PBR 上材质（~3 秒）：为任意白模/裸模（工程内 model_id 或任意本地 GLB/FBX/OBJ/STL）自动展开 UV（metric/smart）、绑定内置或 Poly Haven CC0/自定义 PBR 贴图并烘焙 AO 边角磨损，导出自包含 PBR GLB（可选 FBX）与预览图。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "可选：若提供，可传 model_id 直接更新工程内对象/零件/hero"},
                "model_id": {"type": "string", "description": "工程内对象 ID（如 o01 / p01 / hero）"},
                "mesh_path": {"type": "string", "description": "独立模式：任意本地裸模绝对路径（.glb/.fbx/.obj/.stl）"},
                "material": {"type": "string", "default": "stone", "description": "材质预设（stone/wood/metal/plaster/brick/marble/bronze/gold/lacquer/glazed_tile/terracotta/concrete/fabric/water/glass/emissive 等）"},
                "uv_mode": {"type": "string", "enum": ["metric", "smart", "keep"], "default": "metric", "description": "metric=按米立方投影（建筑/规则体），smart=自动智能展UV（雕塑/有机裸模），keep=保留原UV"},
                "wear": {"type": "number", "default": 0.75, "description": "AO/曲率做旧磨损强度 0..1"},
                "uv_scale": {"type": "number", "description": "贴图平铺倍率"},
                "tint": {"type": "string", "description": "可选 #rrggbb 叠色"},
                "tint_strength": {"type": "number", "description": "叠色权重 0..1"},
                "roughness": {"type": "number"},
                "metallic": {"type": "number"},
                "pbr_dir": {"type": "string", "description": "可选：含 diff/nor/rough 或 albedo/normal/roughness 的贴图目录"},
                "albedo": {"type": "string"},
                "normal": {"type": "string"},
                "roughness_map": {"type": "string"},
                "fetch_pbr": {"type": "boolean", "default": False, "description": "本地缺贴图时是否自动从 Poly Haven 拉取对应 CC0 PBR 包"},
                "pbr_name": {"type": "string"},
                "pbr_slug": {"type": "string"},
                "pbr_res": {"type": "string", "enum": ["1k", "2k", "4k"], "default": "1k"},
                "target_size": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3},
                "export_fbx": {"type": "boolean", "default": False},
                "out_dir": {"type": "string"},
            },
        },
        "handler": _t_model_retexture,
    },
    {
        "name": "sf_single_model_build",
        "description": "单体 GLB 与预览。auto 仅查库或用程序化几何。用参考图精建时显式选 trellis、hunyuan 或已授权的 tripo。AI 默认异步，使用 sf_job_status 取结果。",
        "inputSchema": {
            "type": "object",
            "required": ["name"],
            "properties": {
                "name": {"type": "string", "description": "模型中文或英文名称"},
                "id": {"type": "string", "description": "省略时自动分配独立文件名，固定 ID 会复用同名输出"},
                "provider": {"type": "string", "enum": ["auto", "catalog", "procedural", "trellis", "tripo", "hunyuan"], "default": "auto"},
                "prompt_en": {"type": "string", "description": "英文提示词（传入则跳过内置 LLM 翻译）"},
                "detail": {"type": "string", "description": "造型、材质、破损等细节描述"},
                "prim": {"type": "string", "default": "box"},
                "size": {"type": "array", "items": {"type": "number", "exclusiveMinimum": 0},
                         "minItems": 3, "maxItems": 3, "description": "目标尺寸 [宽, 深, 高]（米）"},
                "material": {"type": "string", "default": "stone"},
                "faces": {"type": "integer", "default": 30000},
                "seed": {"type": "integer"},
                **_MESH_OPTIONS,
                "palette": {"type": "array", "items": {"type": "string"}},
                "ref_image": {"type": "string", "description": "参考图绝对路径，需要显式指定 AI 生成器"},
                "out_dir": {"type": "string"},
                "project_id": {"type": "string"},
                "strict_assets": {"type": "boolean"},
                "wait": {"type": "boolean"},
            },
        },
        "handler": _t_single_model_build,
    },
    {
        "name": "sf_step4_parts",
        "description": "第 4 步细节零件管理：规划清单（plan）、手动新增（add）、修改（update）、删除（delete）、批量建模（build，自动命中资产库秒级复用）或单件重生成（regenerate）。",
        "inputSchema": {
            "type": "object",
            "required": ["project_id", "action"],
            "properties": {
                "project_id": {"type": "string"},
                "action": {"type": "string", "enum": ["plan", "add", "update", "delete", "build", "regenerate"]},
                "part_id": {"type": "string"},
                "part": {"type": "object", "description": "add 时传入：{name, size, material, prim, anchor, offset, prompt, placement}"},
                "patch": {"type": "object", "description": "update 时传入要修改的字段"},
                "provider": _MODEL_OPTIONS["provider"],
                "part_ids": {"type": "array", "minItems": 1, "items": {"type": "string"}},
                "faces": {"type": "integer"},
                "strict_assets": {"type": "boolean"},
                "extra_prompt": {"type": "string"},
                "limit": {"type": "integer"},
                "use_catalog": {"type": "boolean", "default": True},
                "force": {"type": "boolean", "default": False},
                "wait": {"type": "boolean"},
            },
        },
        "handler": _t_step4_parts,
    },
    {
        "name": "sf_step5_integrate",
        "description": "第 5 步场景融合与打磨：mode='integrate' 执行完整 Blender 融合导出多视角图与 GLB/FBX；mode='rerender' 基于已有 scene.blend 秒级微调镜头/曝光/时段/太阳角/天空色并回传预览图（迭代打磨神器）。",
        "inputSchema": {
            "type": "object",
            "required": ["project_id"],
            "properties": {
                "project_id": {"type": "string"},
                "mode": {"type": "string", "enum": ["integrate", "rerender"], "default": "integrate"},
                "time_of_day": {"type": "string", "enum": ["dawn", "noon", "dusk", "golden", "night"]},
                "hero_replace_shell": {"type": "boolean"},
                "hero_fill": {"type": "number"},
                "use_species_library": {"type": "boolean"},
                "use_catalog": {"type": "boolean"},
                "skip_dressing": {"type": "boolean", "description": "关闭自动环境散布（适合城市/沙漠/室内/极简场景）"},
                "skip_street_furniture": {"type": "boolean", "description": "关闭自动街具（适合非街景或已用 Hero 门廊的场景）"},
                "placement_patches": {"type": "object", "description": "按 part_id 微调 {pos, rot, scale}"},
                "camera": {"type": "object", "description": "rerender 模式下的临时或锁定相机 {position, look_at, fov}"},
                "exposure": {"type": "number", "description": "rerender 曝光值（如 0.2 ~ 1.0）"},
                "sun_energy": {"type": "number"},
                "sun_rotation_deg": {"type": "array", "items": {"type": "number"}},
                "sky_top": {"type": "string"},
                "sky_bottom": {"type": "string"},
                "fog_color": {"type": "string"},
                "replace_primary": {"type": "boolean", "default": False},
                "save_blend": {"type": "boolean", "default": False},
                "wait": {"type": "boolean", "default": True},
            },
        },
        "handler": _t_step5_integrate,
    },
    {
        "name": "sf_step6_deliver",
        "description": "第 6 步交付体检与多引擎落地：运行 8 维 100 分交付体检（audit）、导出 Unity/Godot/WebGL/Universal 开箱即用交付包（export_package）、生成 UE5 工程（prepare_ue）、启动 UE5 自动导入（launch_ue）、刷新导入状态（refresh_ue）或在 Blender GUI 打开工程（open_blender）。",
        "inputSchema": {
            "type": "object",
            "required": ["project_id", "action"],
            "properties": {
                "project_id": {"type": "string"},
                "action": {"type": "string", "enum": ["audit", "export_package", "prepare_ue", "launch_ue", "refresh_ue", "open_blender"]},
                "export_target": {"type": "string", "enum": ["unity", "godot", "webgl", "universal"], "default": "universal", "description": "export_package 时的目标引擎/平台"},
                "scene_name": {"type": "string"},
                "what": {"type": "string", "enum": ["blockout", "models", "integrate"], "default": "integrate"},
                "project_name": {"type": "string"},
                "time_of_day": {"type": "string", "enum": ["dawn", "noon", "dusk", "night"]},
                "light_intensity": {"type": "number"},
                "fog_density": {"type": "number"},
                "fog_color": {"type": "string"},
                "wait": {"type": "boolean", "default": True},
            },
        },
        "handler": _t_step6_deliver,
    },
]

TOOL_MAP = {t["name"]: t for t in TOOLS}


# --------------------------------------------------------- resources & prompts
RESOURCES = [
    {
        "uri": "sceneforge://env",
        "name": "SceneForge Environment & Asset Inventory",
        "description": "当前硬件显存、可用 2D/3D 服务及 192 通用资产库与树种库就绪情况",
        "mimeType": "application/json",
    },
    {
        "uri": "sceneforge://projects",
        "name": "SceneForge Projects",
        "description": "本地全部场景工程列表及进度",
        "mimeType": "application/json",
    },
    {
        "uri": "sceneforge://layout-schema",
        "name": "SceneForge 3D Layout Schema & Coordinate Conventions",
        "description": "智能体直写第 2 步 3D 布局 JSON 时使用的坐标系、原语、材质与建筑外壳规范",
        "mimeType": "text/markdown",
    },
]

LAYOUT_SCHEMA_DOC = """# SceneForge 3D Layout Schema (Agent Authoring Guide)

## Coordinate Conventions
- **Units**: metres (`1.0` = 1 m), **Z-up** (`Z = 0` is ground plane).
- **Camera**: placed at `-Y` looking toward `+Y` (or explicitly locked with `"lock": true`).
- **`pos`**: `[x, y, z]` world center of the object. For grounded objects, `pos[2] = size[2] / 2`.
- **`rot`**: `[rx, ry, rz]` in **degrees** (`-180..180`).
- **`size`**: `[width_x, depth_y, height_z]` in metres.

## Allowed Primitives (`prim`)
- Structural/Architecture: `box`, `wall`, `arch`, `stairs`, `rail`, `pole`
- Natural/Terrain: `terrain`, `plateau`, `ridge`, `slope`, `foliage`, `rock`
- Props/Surfaces: `cylinder`, `cone`, `sphere`, `plane`

## Allowed Materials (`material`)
`stone`, `wood`, `plaster`, `metal`, `moss`, `sand`, `foliage`, `tile`, `glass`, `snow`, `asphalt`, `brick`, `marble`, `bronze`, `gold`, `lacquer`, `glazed_tile`, `terracotta`, `concrete`, `fabric`, `water`, `emissive`

## Allowed Architectural Styles (`style`)
`rustic` (timber frame / village / cabin), `townhouse` (street / stone quoins / dormers), `industrial` (metal ribs / flat parapet / cyberpunk), `classical_cn` (Chinese imperial/traditional: marble xumizuo terrace / vermilion colonnade / dougong / glazed tile flying eaves), `modern` (curtain-wall aluminum mullions / glass bays / cantilevered canopy / skylight parapet)

## Example Payload for `sf_layout_set`
```json
{
  "title": "黄昏雪山木屋",
  "style": "rustic",
  "palette": ["#e08a45", "#3a4a5c", "#e9e3d8", "#4a3628"],
  "camera": {"position": [6.5, -13.5, 2.2], "look_at": [0.0, 5.0, 2.8], "fov": 48, "lock": true},
  "ground": {"width": 50, "depth": 50, "material": "moss"},
  "objects": [
    {"id": "o01", "label": "两层尖顶木屋主楼", "category": "architecture", "prim": "box",
     "pos": [0, 6, 3.2], "size": [8.0, 6.5, 6.4], "rot": [0, 0, 0], "material": "wood",
     "detail": "原木墙面与石基座，带坡屋顶和暖光窗户"},
    {"id": "o02", "label": "前景高大雪松林", "category": "foliage", "prim": "foliage",
     "species": "cedar", "pos": [-7.5, 4.0, 5.0], "size": [6.0, 6.0, 10.0], "rot": [0, 0, 0], "material": "foliage"},
    {"id": "o03", "label": "木柴堆", "category": "prop", "prim": "box",
     "pos": [5.2, 4.2, 0.5], "size": [1.4, 0.9, 1.0], "rot": [0, 0, 15], "material": "wood"}
  ]
}
```
"""

PROMPTS = [
    {
        "name": "guided-scene-build",
        "description": "先定布局与机位，按可见细节逐件精建场景并在交付前体检。",
        "arguments": [
            {"name": "brief", "description": "用户想搭建的 3D 场景描述", "required": True},
        ],
    },
    {
        "name": "guided-single-model",
        "description": "按需精建独立 3D 单体，核对参考图、实际尺寸并检查预览。",
        "arguments": [
            {"name": "asset_brief", "description": "用户想制作的单体 3D 模型描述", "required": True},
        ],
    },
    {
        "name": "polish-existing-scene",
        "description": "对照需求档案与参考资料包，对已有 SceneForge 工程进行深度诊断与打磨。",
        "arguments": [
            {"name": "project_id", "description": "现有工程 ID", "required": True},
        ],
    },
]


def _read_resource(uri: str) -> dict:
    if uri == "sceneforge://env":
        text = json.dumps({
            "hardware": auto_mod.hardware_tier(),
            "catalog": asset_catalog.stats(),
            "species": asset_presets.stats(),
            "services": resources.running(),
        }, ensure_ascii=False, indent=2)
        return {"contents": [{"uri": uri, "mimeType": "application/json", "text": text}]}
    if uri == "sceneforge://projects":
        text = json.dumps(store.list_projects(), ensure_ascii=False, indent=2)
        return {"contents": [{"uri": uri, "mimeType": "application/json", "text": text}]}
    if uri == "sceneforge://layout-schema":
        return {"contents": [{"uri": uri, "mimeType": "text/markdown", "text": LAYOUT_SCHEMA_DOC}]}
    raise FileNotFoundError("未知资源：" + uri)


def _get_prompt(name: str, arguments: dict) -> dict:
    args = arguments or {}
    if name == "guided-scene-build":
        brief = args.get("brief") or "（待用户补充）"
        text = (
            f"使用 SceneForge 搭建「{brief}」。{MODELING_POLICY}\n"
            "依据现有资料明确尺度、目标机位和交付格式，需要真实还原时按需补充参考。"
            "用 sf_layout_set 定布局并检查白模。sf_preflight 与 sf_step3_build 使用相同的生成器参数，"
            "先建规则结构与配景。需要定制的单体用 sf_reference_add 绑定 target_object_id，"
            "仅对这些 model_ids 显式选用相应生成器，检查 sf_job_status 与 sf_inspect_visual。"
            "融合后优先用 rerender 调整镜头和光线。交付前执行 sf_step6_deliver(action='audit')。"
        )
        return {"description": "按镜头分配建模成本", "messages": [{"role": "user", "content": {"type": "text", "text": text}}]}
    if name == "guided-single-model":
        brief = args.get("asset_brief") or "（待用户补充）"
        text = (
            f"制作单体「{brief}」。{MODELING_POLICY}\n"
            "如需精建，核对参考图与实际尺寸，调用 sf_single_model_build 时明确指定 provider='trellis'、"
            "ref_image 和 wait=false。用 sf_job_status 取回 GLB 和预览，检查轮廓、比例和材质。"
        )
        return {"description": "按需精建单体", "messages": [{"role": "user", "content": {"type": "text", "text": text}}]}
    if name == "polish-existing-scene":
        pid = args.get("project_id") or ""
        text = (
            f"请检查现有 SceneForge 工程 `{pid}`：\n"
            "1. 依次调用 `sf_project_status`、`sf_inspect_visual(target='references')`、`sf_inspect_visual(target='auto')`、`sf_preflight` 与 `sf_step6_deliver(action='audit')`。\n"
            "2. 对照 `brief_spec` 需求规格与参考资料包，从**需求还原度、构图机位、尺度比例、单体精度与风格一致性、光照材质、交付阻断项**六个维度诊断短板，提出具体打磨方案并征询用户意见。\n"
            "3. 若缺少关键原型参考，可主动联网补搜参考图并用 `sf_reference_add` 绑定到待重做的对象，再逐轮精细打磨并回传前后对比图。"
        )
        return {"description": "对照需求与参考包的已有工程深度诊断与打磨", "messages": [{"role": "user", "content": {"type": "text", "text": text}}]}
    raise ValueError("未知 prompt：" + name)


# ----------------------------------------------------------- JSON-RPC dispatch
def handle_rpc(msg: dict) -> dict | None:
    """Process one JSON-RPC 2.0 MCP message and return the response dict (or
    None for notifications)."""
    if not isinstance(msg, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
    method = str(msg.get("method") or "")
    req_id = msg.get("id")
    params = msg.get("params") or {}
    is_notification = "id" not in msg or req_id is None and method.startswith("notifications/")

    def ok(result: Any) -> dict | None:
        if is_notification:
            return None
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    def err(code: int, message: str, data: Any = None) -> dict | None:
        if is_notification:
            return None
        payload: dict[str, Any] = {"code": code, "message": message}
        if data is not None:
            payload["data"] = data
        return {"jsonrpc": "2.0", "id": req_id, "error": payload}

    if method == "notifications/initialized" or method == "notifications/cancelled":
        return None
    if method == "ping":
        return ok({})
    if method == "initialize":
        req_ver = str(params.get("protocolVersion") or SUPPORTED_PROTOCOLS[0])
        proto = req_ver if req_ver in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[0]
        return ok({
            "protocolVersion": proto,
            "capabilities": {
                "tools": {"listChanged": False},
                "resources": {"subscribe": False, "listChanged": False},
                "prompts": {"listChanged": False},
            },
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "instructions": MODELING_POLICY,
        })
    if method == "tools/list":
        return ok({
            "tools": [
                {"name": t["name"], "description": t["description"], "inputSchema": t["inputSchema"]}
                for t in TOOLS
            ]
        })
    if method == "tools/call":
        name = str(params.get("name") or "")
        arguments = params.get("arguments") or {}
        tool = TOOL_MAP.get(name)
        if not tool:
            return err(-32602, f"Unknown tool: {name}")
        try:
            # Always redirect stdout to stderr during tool execution so stray
            # print() calls inside SceneForge never corrupt MCP stdio framing.
            with contextlib.redirect_stdout(sys.stderr):
                result = tool["handler"](arguments)
            return ok(result)
        except Exception as exc:  # noqa: BLE001
            tb = traceback.format_exc()[-1000:]
            print(f"[sceneforge-mcp] tool {name} failed: {exc}\n{tb}", file=sys.stderr, flush=True)
            return ok(_tool_result({"ok": False, "tool": name, "error": str(exc)}, is_error=True))
    if method == "resources/list":
        return ok({"resources": RESOURCES})
    if method == "resources/read":
        uri = str(params.get("uri") or "")
        try:
            with contextlib.redirect_stdout(sys.stderr):
                return ok(_read_resource(uri))
        except Exception as exc:  # noqa: BLE001
            return err(-32002, str(exc))
    if method == "prompts/list":
        return ok({"prompts": PROMPTS})
    if method == "prompts/get":
        pname = str(params.get("name") or "")
        try:
            return ok(_get_prompt(pname, params.get("arguments") or {}))
        except Exception as exc:  # noqa: BLE001
            return err(-32602, str(exc))
    return err(-32601, f"Method not found: {method}")


# ------------------------------------------------------------ stdio & HTTP run
def serve_stdio() -> int:
    """Run MCP over standard input/output (newline-delimited JSON-RPC 2.0)."""
    # Force UTF-8 on Windows so CJK tool descriptions and paths never garble
    try:
        sys.stdin.reconfigure(encoding="utf-8")
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass
    # Background workers may still print after tools/call has returned.
    out = sys.stdout
    with contextlib.redirect_stdout(sys.stderr):
        return _stdio_loop(out)


def _stdio_loop(out) -> int:
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}}
            out.write(json.dumps(resp, ensure_ascii=False) + "\n")
            out.flush()
            continue
        if isinstance(msg, list):
            responses = [r for item in msg if (r := handle_rpc(item)) is not None]
            if responses:
                out.write(json.dumps(responses, ensure_ascii=False) + "\n")
                out.flush()
        else:
            resp = handle_rpc(msg)
            if resp is not None:
                out.write(json.dumps(resp, ensure_ascii=False) + "\n")
                out.flush()
    return 0


def mount_http_routes(app) -> None:
    """Mount Streamable HTTP MCP endpoint (/mcp) onto a FastAPI app."""
    from fastapi import Request
    from fastapi.responses import JSONResponse, Response

    async def mcp_http_post(request):
        try:
            payload = await request.json()
        except Exception as exc:  # noqa: BLE001
            return JSONResponse(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Invalid JSON: {exc}"}},
                status_code=400,
            )
        if isinstance(payload, list):
            responses = [r for item in payload if (r := handle_rpc(item)) is not None]
            if not responses:
                return Response(status_code=202)
            return JSONResponse(responses)
        resp = handle_rpc(payload)
        if resp is None:
            return Response(status_code=202)
        return JSONResponse(resp)

    # Bind the concrete Request class (not a PEP 563 string) so FastAPI resolves
    # it without requiring a top-level fastapi import during stdio-only runs.
    mcp_http_post.__annotations__ = {"request": Request}
    app.add_api_route("/mcp", mcp_http_post, methods=["POST"])

    @app.get("/mcp")
    def mcp_http_info():
        return {
            "name": SERVER_NAME,
            "version": SERVER_VERSION,
            "transport": "streamable-http",
            "protocolVersions": list(SUPPORTED_PROTOCOLS),
            "tools": len(TOOLS),
            "resources": len(RESOURCES),
            "prompts": len(PROMPTS),
        }


def serve_http(host: str = "127.0.0.1", port: int = 8771) -> int:
    import asyncio
    import uvicorn
    from fastapi import FastAPI

    mcp_app = FastAPI(title="SceneForge MCP", version=SERVER_VERSION)
    mount_http_routes(mcp_app)
    cfg = uvicorn.Config(mcp_app, host=host, port=port, log_level="info", loop="asyncio")
    cfg.get_loop_factory = lambda: asyncio.SelectorEventLoop
    uvicorn.Server(cfg).run()
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="SceneForge Multimodal MCP Server")
    ap.add_argument("--http", action="store_true", help="以 Streamable HTTP 模式运行（默认 stdio）")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8771)
    args = ap.parse_args(argv)
    if args.http:
        return serve_http(args.host, args.port)
    return serve_stdio()


if __name__ == "__main__":
    raise SystemExit(main())
