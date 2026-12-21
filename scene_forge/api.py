"""HTTP API for the SceneForge workbench.

The frontend polls project state (which embeds jobs, progress and logs), so the
server needs no streaming layer: one GET gives the whole picture and every long
operation is a background job the UI can pause, resume or cancel.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response

from . import config, jobs as jobs_mod, library, pipeline, quality, refviews, scatter, store
from . import audit as audit_mod
from . import auto as auto_mod
from .providers import blender as blender_mod
from .providers import modelgen
from .providers import resources
from .providers import unreal

app = FastAPI(title="SceneForge", version="1.1.0")
MANAGER = jobs_mod.JobManager()


# ----------------------------------------------------------------- utilities
def _settings() -> dict:
    return config.load_settings()


def _project(pid: str) -> store.Project:
    try:
        return store.Project.load(pid)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="工程不存在：" + pid)


def _start(project: store.Project, step: int, kind: str, title: str, target, total: int = 0):
    active = MANAGER.active_for(project.data.get("id", ""))
    if active:
        raise HTTPException(status_code=409, detail=f"已有任务在进行：{active[0].title}")
    return MANAGER.start(project, step, kind, title, target, total)


def _public(project: store.Project) -> dict:
    data = project.public()
    engine = data.get("engine") or {}
    if engine.get("status") in ("launched", "prepared") and engine.get("result"):
        result = unreal.read_result(engine)
        if result and result != engine.get("result"):
            engine["result"] = result
            engine["status"] = "imported" if result.get("ok") else "import_failed"
            project.data["engine"] = engine
            project.save()
            data["engine"] = engine
    active = next((j.snapshot() for j in MANAGER.active_for(project.data.get("id", ""))), None)
    data["active_job"] = active
    # keep polling cheap: only the running job carries its log tail
    for job in data.get("jobs") or []:
        if active and job.get("id") == active.get("id"):
            job["log"] = (job.get("log") or [])[-60:]
        elif job.get("status") in ("error", "paused", "interrupted"):
            job["log"] = (job.get("log") or [])[-12:]
        else:
            job["log"] = []
    return data


# -------------------------------------------------------------------- health
@app.get("/api/health")
def health():
    return {"ok": True, "app": "SceneForge", "version": "1.1.0", "time": time.time()}


@app.get("/api/resources")
def get_resources(light: int = 0):
    """What is holding the 8 GB card right now, measured, not assumed.

    light=1 skips the process scan (a PowerShell round trip) so the UI can poll
    the VRAM number without paying for a full inventory every few seconds.
    """
    if light:
        return {"ok": True, "vram": resources.vram(), "last": resources.LAST}
    return {"ok": True, **resources.status(_settings())}


@app.get("/api/library")
def get_library():
    return {"ok": True, **library.stats(_settings())}


@app.get("/api/catalog/stats")
def get_catalog_stats():
    from . import asset_catalog, asset_presets
    return {"ok": True, "catalog": asset_catalog.stats(), "species": asset_presets.stats()}


@app.get("/api/catalog/search")
def search_catalog(q: str = "", limit: int = 8, mesh_only: bool = True):
    from . import asset_catalog
    hits = asset_catalog.match_scored(q, limit=max(1, min(30, limit)), mesh_only=mesh_only)
    out = []
    for score, entry in hits:
        ready = asset_catalog.lookup(entry["id"])
        out.append({
            "id": entry["id"], "label": entry["label"], "category": entry["category"],
            "strategy": entry["strategy"], "material": entry["material"], "size": entry["size"],
            "score": score, "ready": bool(ready),
            "meta": (ready or {}).get("meta") or {},
        })
    return {"ok": True, "query": q, "results": out}


@app.get("/api/species")
def get_species():
    from . import asset_presets
    return {"ok": True, **asset_presets.stats()}


@app.post("/api/library/prune")
def prune_library():
    settings = _settings()
    removed = library.prune(settings)
    return {"ok": True, "removed": removed, **library.stats(settings)}


@app.get("/api/settings")
def get_settings():
    return {"settings": _settings(), "steps": config.STEPS}


@app.put("/api/settings")
async def put_settings(payload: dict = Body(...)):
    current = _settings()
    incoming = payload.get("settings") or payload
    merged = config.save_settings(incoming)
    return {"settings": merged, "saved": True, "had": bool(current)}


@app.post("/api/env/detect")
async def env_detect(payload: dict = Body(default={})):
    settings = payload.get("settings") or _settings()
    if payload.get("settings"):
        settings = config.save_settings(payload["settings"])
    entries = config.detect_environment(settings)
    return {"entries": entries, "checked_at": time.time()}


@app.post("/api/env/launch-comfy")
def launch_comfy():
    return config.launch_comfy(_settings())


@app.put("/api/projects/{pid}/brief")
async def put_project_brief(pid: str, payload: dict = Body(...)):
    project = _project(pid)
    spec = pipeline.update_brief(project, payload)
    return {"ok": True, "brief_spec": spec}


@app.post("/api/projects/{pid}/references")
async def add_project_reference(pid: str, payload: dict = Body(...)):
    import base64
    project = _project(pid)
    raw = None
    if payload.get("data_base64"):
        raw = base64.b64decode(str(payload["data_base64"]).split(",")[-1])
    try:
        res = pipeline.add_reference_media(
            project,
            role=str(payload.get("role") or "prototype"),
            label=str(payload.get("label") or ""),
            source_path=payload.get("path"),
            raw_bytes=raw,
            source_url=payload.get("url"),
            notes=str(payload.get("notes") or ""),
            target_object_id=str(payload.get("target_object_id") or ""),
            select=bool(payload.get("select", True)),
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(exc)[:240])
    return {"ok": True, **res}


@app.post("/api/projects/{pid}/open-folder")
async def open_project_folder(pid: str, payload: dict = Body(default={})):
    project = _project(pid)
    rel = (payload.get("path") or ".").replace("\\", "/")
    target = (project.path / rel).resolve()
    try:
        target.relative_to(project.path.resolve())
    except ValueError:
        raise HTTPException(status_code=403, detail="路径越界")
    if not target.exists():
        raise HTTPException(status_code=404, detail="目录不存在：" + str(target))
    return config.open_path(str(target))


@app.post("/api/projects/{pid}/open-ue")
def open_ue_folder(pid: str):
    project = _project(pid)
    manifest = project.data.get("engine") or {}
    candidate = str(manifest.get("project_dir") or manifest.get("uproject") or "")
    target = Path(candidate).parent if candidate.lower().endswith(".uproject") else Path(candidate)
    if not candidate or not target.exists():
        settings = _settings()
        from .providers import unreal as unreal_mod
        root = unreal_mod.engine_root(settings)
        latest = None
        if root.is_dir():
            dirs = [d for d in root.iterdir() if d.is_dir()]
            if dirs:
                latest = max(dirs, key=lambda d: d.stat().st_mtime)
        if latest is None:
            raise HTTPException(status_code=404, detail="还没有生成 UE 工程")
        target = latest
    try:
        target.resolve().relative_to(config.APP_ROOT.resolve())
    except ValueError:
        raise HTTPException(status_code=403, detail="路径越界")
    return config.open_path(str(target))


@app.post("/api/projects/{pid}/layout-map")
def layout_map(pid: str):
    project = _project(pid)
    from . import plans
    layout = project.data.get("layout") or {}
    if not (layout.get("objects") or layout.get("shells") or layout.get("shell")):
        raise HTTPException(status_code=400, detail="还没有布局，请先完成第 2 步")
    out = project.dir("images") / "layout_map.png"
    try:
        info = plans.render_layout_map(layout, f"{project.data.get('name') or '场景'} · 布局示意图", out)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"生成失败：{exc}")
    project.data["layout_map"] = {"file": project.rel(out), **info}
    project.save()
    return {"ok": True, "layout_map": project.data["layout_map"]}


@app.post("/api/open-path")
async def open_path(payload: dict = Body(...)):
    return config.open_path(payload.get("path") or "")


# ------------------------------------------------------------------ projects
@app.get("/api/projects")
def list_projects():
    return {"projects": store.list_projects(), "root": str(config.projects_root())}


@app.post("/api/projects")
async def create_project(payload: dict = Body(...)):
    name = (payload.get("name") or "").strip()
    description = (payload.get("description") or "").strip()
    if not description:
        raise HTTPException(status_code=400, detail="请填写场景描述")
    project = store.Project.create(name or description[:18], description)
    project.log(1, "工程创建：" + description[:120])
    settings = _settings()
    settings.setdefault("ui", {})["active_project"] = project.data["id"]
    config.save_settings(settings)
    return _public(project)


@app.get("/api/projects/{pid}")
def get_project(pid: str):
    project = _project(pid)
    # Unreal reports back asynchronously. Without this the UI keeps showing the
    # problems from the previous import until the user re-runs the whole step.
    engine = project.data.get("engine") or {}
    if engine.get("status") in ("launched", "running", "imported", "import_failed"):
        last = float(engine.get("checked_at") or 0)
        if time.time() - last > 3:
            try:
                pipeline.refresh_engine(project, _settings())
                project.data["engine"]["checked_at"] = time.time()
                project.save()
            except Exception:  # noqa: BLE001
                pass
    return _public(project)


@app.patch("/api/projects/{pid}")
async def patch_project(pid: str, payload: dict = Body(...)):
    project = _project(pid)
    if payload.get("name"):
        project.data["name"] = str(payload["name"])[:80]
    if payload.get("description"):
        project.data["description"] = str(payload["description"])[:2000]
        project.invalidate_from(1)
    project.save()
    return _public(project)


@app.delete("/api/projects/{pid}")
def delete_project(pid: str):
    project = _project(pid)
    project.delete()
    return {"deleted": pid}


# --------------------------------------------------------------------- step 1
@app.post("/api/projects/{pid}/step1/generate")
async def step1(pid: str, payload: dict = Body(default={})):
    project = _project(pid)
    settings = _settings()
    params = payload.get("params") or payload
    job = _start(project, 1, "images", "生成场景图",
                 lambda j: pipeline.run_step1(project, settings, params, j),
                 int(params.get("count") or 9))
    return {"job": job.snapshot()}


@app.post("/api/projects/{pid}/step1/select")
async def step1_select(pid: str, payload: dict = Body(...)):
    project = _project(pid)
    try:
        img = pipeline.select_image(project, payload.get("image_id") or "")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    project.set_step(1, summary=f"{len(project.data.get('images') or [])} 张 · 已选 {img['id']}")
    return _public(project)


@app.post("/api/projects/{pid}/step1/import-image")
async def step1_import_image(pid: str, payload: dict = Body(...)):
    """Import an external or agent-generated concept image into Step 1."""
    import base64
    import binascii
    project = _project(pid)
    raw_bytes = None
    if payload.get("data"):
        data = str(payload["data"])
        if "," in data and data.strip().startswith("data:"):
            data = data.split(",", 1)[1]
        try:
            raw_bytes = base64.b64decode(data, validate=False)
        except (binascii.Error, ValueError) as exc:
            raise HTTPException(status_code=400, detail="图片 base64 无效：" + str(exc)[:80])
    try:
        record = pipeline.import_scene_image(
            project,
            source_path=payload.get("path"),
            raw_bytes=raw_bytes,
            prompt=str(payload.get("prompt") or ""),
            label=str(payload.get("label") or "imported"),
            select=bool(payload.get("select", True)),
        )
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"image": record, "project": _public(project)}


# ----------------------------------------------------------------- uploads
@app.post("/api/projects/{pid}/uploads")
def upload_aux(pid: str, payload: dict = Body(...)):
    """Reference plan / elevation the user brings. Base64 keeps it dependency free."""
    import base64
    import binascii

    project = _project(pid)
    name = str(payload.get("name") or "upload.png")[:80]
    data = payload.get("data") or ""
    if "," in data and data.strip().startswith("data:"):
        data = data.split(",", 1)[1]
    try:
        raw = base64.b64decode(data, validate=False)
    except (binascii.Error, ValueError):
        raise HTTPException(status_code=400, detail="图片数据无效")
    if len(raw) < 512:
        raise HTTPException(status_code=400, detail="图片太小")
    label = str(payload.get("label") or "参考图")[:24]
    safe = "".join(c for c in os.path.splitext(name)[0] if c.isalnum() or c in "-_")[:40] or "ref"
    target = project.dir("images/uploads") / f"{safe}.png"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(raw)
    uploads = [u for u in (project.data.get("aux_uploads") or []) if u.get("file") != project.rel(target)]
    uploads.append({"label": label, "file": project.rel(target), "name": name, "size": len(raw)})
    project.data["aux_uploads"] = uploads
    project.save()
    return {"uploads": uploads}


@app.delete("/api/projects/{pid}/uploads")
def delete_upload(pid: str, file: str = ""):
    project = _project(pid)
    kept = []
    for u in project.data.get("aux_uploads") or []:
        if u.get("file") == file:
            try:
                (project.path / file).unlink(missing_ok=True)
            except OSError:
                pass
            continue
        kept.append(u)
    project.data["aux_uploads"] = kept
    project.save()
    return {"uploads": kept}



# ------------------------------------------------------- step 1 reference views
@app.post("/api/projects/{pid}/step1/candidates")
async def step1_candidates(pid: str, payload: dict = Body(default={})):
    project = _project(pid)
    settings = _settings()
    params = payload.get("params") or payload
    job = _start(project, 1, "candidates", "批量生成候选参考图",
                 lambda j: refviews.run_candidates(project, settings, params, j),
                 int(params.get("count") or 12))
    return {"job": job.snapshot()}


@app.post("/api/projects/{pid}/step1/adopt")
def step1_adopt(pid: str, payload: dict = Body(...)):
    project = _project(pid)
    try:
        record = refviews.adopt_candidate(project, str(payload.get("candidate_id") or ""))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    project.set_step(1, summary=f"{len(project.data.get('images') or [])} 张 · 已选 {record['id']}")
    return _public(project)


@app.post("/api/projects/{pid}/step1/views")
async def step1_views(pid: str, payload: dict = Body(default={})):
    project = _project(pid)
    settings = _settings()
    params = payload.get("params") or payload
    job = _start(project, 1, "views", "生成多视图参考",
                 lambda j: refviews.run_views(project, settings, params, j),
                 len(refviews.VIEW_PRESETS))
    return {"job": job.snapshot()}


@app.post("/api/projects/{pid}/textures/build")
async def textures_build(pid: str, payload: dict = Body(default={})):
    project = _project(pid)
    settings = _settings()
    params = payload.get("params") or payload
    kinds = params.get("kinds") or None
    job = _start(project, 5, "textures", "生成 PBR 材质贴图",
                 lambda j: refviews.generate_texture_set(project, settings, kinds, job=j.say),
                 9)
    return {"job": job.snapshot()}

# --------------------------------------------------------------------- step 2
@app.post("/api/projects/{pid}/step2/build")
async def step2(pid: str, payload: dict = Body(default={})):
    project = _project(pid)
    settings = _settings()
    params = payload.get("params") or payload
    job = _start(project, 2, "blockout", "搭建简模与白色方块",
                 lambda j: pipeline.run_step2(project, settings, params, j), 4)
    return {"job": job.snapshot()}


@app.put("/api/projects/{pid}/layout")
async def put_layout(pid: str, payload: dict = Body(...)):
    """Replace layout with an agent/user-authored layout JSON and render blockout."""
    project = _project(pid)
    raw_layout = payload.get("layout") or payload
    try:
        res = pipeline.apply_custom_layout(
            project, _settings(), raw_layout,
            normalize=bool(payload.get("normalize", True)),
            render_blockout=bool(payload.get("render_blockout", True)),
            limit=int(payload.get("limit") or 24),
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="布局应用失败：" + str(exc)[:200])
    return {"ok": True, **res}


@app.patch("/api/projects/{pid}/layout")
async def patch_layout_route(pid: str, payload: dict = Body(...)):
    """Granularly add/update/delete layout objects, ground, palette or style."""
    project = _project(pid)
    try:
        res = pipeline.patch_layout(
            project, _settings(), payload,
            render_blockout=bool(payload.get("render_blockout", False)),
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="布局修改失败：" + str(exc)[:200])
    return {"ok": True, **res}


@app.patch("/api/projects/{pid}/shells/{index}")
async def patch_shell_route(pid: str, index: int, payload: dict = Body(...)):
    project = _project(pid)
    try:
        shell = pipeline.patch_shell(project, index, payload)
    except IndexError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {"ok": True, "shell": shell}


@app.put("/api/projects/{pid}/camera")
async def put_camera(pid: str, payload: dict = Body(...)):
    project = _project(pid)
    cam = pipeline.set_camera(
        project,
        position=payload.get("position"),
        look_at=payload.get("look_at"),
        fov=payload.get("fov"),
        lock=bool(payload.get("lock", True)),
    )
    return {"ok": True, "camera": cam}


@app.get("/api/projects/{pid}/preflight")
def get_preflight(
    pid: str,
    provider: str | None = None,
    part_provider: str | None = None,
    hero: bool | None = None,
    use_catalog: bool | None = None,
    force: bool = False,
    force_ai: bool = False,
    model_ids: str = "",
):
    """Pre-flight every layout object & part before spending GPU time."""
    from . import asset_preflight
    project = _project(pid)
    params: dict[str, Any] = {}
    if provider:
        params["provider"] = provider
    if part_provider:
        params["part_provider"] = part_provider
    if hero is not None:
        params["hero"] = hero
    if use_catalog is not None:
        params["use_catalog"] = use_catalog
    if force:
        params["force"] = True
    if force_ai:
        params["force_ai"] = True
    if model_ids.strip():
        params["model_ids"] = [x.strip() for x in model_ids.split(",") if x.strip()]
    try:
        report = asset_preflight.scan(project.path, _settings(), params or None)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, **report}


@app.post("/api/projects/{pid}/open")
async def open_blend(pid: str, payload: dict = Body(default={})):
    project = _project(pid)
    settings = _settings()
    what = payload.get("what") or "blockout"
    rel = ""
    if what == "blockout":
        rel = (project.data.get("blockout") or {}).get("blend", "")
    elif what == "models":
        rel = (project.data.get("models_preview") or {}).get("blend") or "models/scene/scene.blend"
    elif what == "integrate":
        rel = (project.data.get("integrated") or {}).get("blend", "")
    if not rel:
        for candidate in ("models/blockout/blockout.blend", "models/scene/scene.blend",
                          "integrated/scene.blend"):
            if (project.path / candidate).is_file():
                rel = candidate
                break
    if not rel:
        raise HTTPException(status_code=400, detail="还没有可打开的 .blend 文件，请先生成")
    result = blender_mod.open_in_gui(settings, str(project.abs(rel)))
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("detail") or "打开失败")
    return {"opened": rel, **result}


# --------------------------------------------------------------------- step 3
@app.post("/api/projects/{pid}/step3/build")
async def step3(pid: str, payload: dict = Body(default={})):
    project = _project(pid)
    settings = _settings()
    params = payload.get("params") or payload
    objects = (project.data.get("layout") or {}).get("objects") or []
    job = _start(project, 3, "models", "替换为真实模型",
                 lambda j: pipeline.run_step3(project, settings, params, j), len(objects))
    return {"job": job.snapshot()}


@app.get("/api/projects/{pid}/suggestions")
def get_suggestions(pid: str):
    """Objects the local pipeline cannot do justice to, with a jump-out target."""
    project = _project(pid)
    items = pipeline.refresh_suggestions(project)
    project.save()
    return {"cloud_url": quality.CLOUD_URL, "items": items,
            "prototypes": project.data.get("prototypes") or {}}


@app.post("/api/projects/{pid}/prototypes")
def set_prototypes(pid: str, payload: dict = Body(default={})):
    """Register (or clear) the mesh used to instance groves and rock fields."""
    project = _project(pid)
    protos = dict(project.data.get("prototypes") or {})
    kind = str(payload.get("kind") or "tree")
    path = str(payload.get("path") or "")
    if payload.get("clear") or not path:
        # "tree" clears every species bucket of trees
        for key in [k for k in protos if k == kind or str(k).startswith(kind + ":")]:
            protos.pop(key, None)
    else:
        protos[kind] = path
    project.data["prototypes"] = protos
    project.invalidate_from(4)
    project.save()
    return {"prototypes": protos}


@app.post("/api/projects/{pid}/models/{mid}/import")
def model_import(pid: str, mid: str, payload: dict = Body(...)):
    """Accept a mesh generated elsewhere (Hunyuan3D cloud page, Meshy, ...)."""
    import base64
    import binascii

    project = _project(pid)
    settings = _settings()
    obj = next((o for o in (project.data.get("layout") or {}).get("objects") or [] if o["id"] == mid), None)
    if not obj:
        raise HTTPException(status_code=404, detail="找不到该模型对象")
    name = str(payload.get("name") or "cloud.glb")[:120]
    data = str(payload.get("data") or "")
    if "," in data and data.strip().startswith("data:"):
        data = data.split(",", 1)[1]
    try:
        blob = base64.b64decode(data, validate=False)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(status_code=400, detail="模型数据不是合法的 base64：" + str(exc)[:80])
    if not blob:
        raise HTTPException(status_code=400, detail="模型数据为空")
    if len(blob) > 200 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="模型文件超过 200 MB")
    out_dir = project.dir("models/scene") / mid
    try:
        result = modelgen.import_external(settings, out_dir, obj, blob, name,
                                          texture_dir=pipeline.ensure_textures(project))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail="导入失败：" + str(exc)[:200])
    shape = quality.shape_report(result.get("dims"))
    record = {
        "id": mid,
        "label": obj.get("label"),
        "prim": obj.get("prim"),
        "size": obj.get("size"),
        "pos": obj.get("pos"),
        "rot": obj.get("rot"),
        "material": obj.get("material"),
        "file": project.rel(Path(result["glb"])) if result.get("glb") else "",
        "preview": project.rel(out_dir / (mid + ".jpg")) if (out_dir / (mid + ".jpg")).is_file() else "",
        "provider": "hunyuan-cloud",
        "source": "imported",
        "faces": result.get("faces"),
        "verts": result.get("verts"),
        "shape": shape,
        "quality": {"passed": not shape.get("thin"), "thin": bool(shape.get("thin"))},
        "sig": pipeline._obj_sig(obj),
        "notes": ["外部导入：" + name],
        "desc": obj.get("user_desc") or "",
        "duration": 0,
        "status": "done",
        "updated_at": time.time(),
    }
    models = [m for m in (project.data.get("models") or []) if m.get("id") != mid]
    models.append(record)
    project.data["models"] = models
    # a grove / rock field imported from the cloud becomes the project-wide
    # prototype: one good model upgrades every aggregate in the scene
    if scatter.is_aggregate(obj) and record.get("file"):
        kind = "rock" if scatter.prototype_for(obj) == "rock" else "tree"
        bucket = scatter.prototype_key(str(obj.get("label") or ""), kind)
        protos = dict(project.data.get("prototypes") or {})
        protos[bucket] = record["file"]
        project.data["prototypes"] = protos
        project.log(5, "登记原型：" + bucket + " ← " + (obj.get("label") or mid))
    project.invalidate_from(4)
    pipeline.refresh_suggestions(project)
    project.log(3, "外部导入模型：" + (obj.get("label") or mid))
    project.save()
    return {"model": record, "suggestions": project.data.get("suggestions") or []}


@app.post("/api/projects/{pid}/models/{mid}/prototype")
def model_as_prototype(pid: str, mid: str):
    """Use an existing model as the prototype for its species bucket."""
    project = _project(pid)
    obj = next((o for o in (project.data.get("layout") or {}).get("objects") or [] if o["id"] == mid), None)
    model = next((m for m in (project.data.get("models") or []) if m.get("id") == mid), None)
    if not obj or not model or not model.get("file"):
        raise HTTPException(status_code=404, detail="该对象还没有可用的模型")
    if not scatter.is_aggregate(obj):
        raise HTTPException(status_code=400, detail="只有树丛/岩石类对象可以作为原型")
    kind = "rock" if scatter.prototype_for(obj) == "rock" else "tree"
    bucket = scatter.prototype_key(str(obj.get("label") or ""), kind)
    protos = dict(project.data.get("prototypes") or {})
    protos[bucket] = model["file"]
    project.data["prototypes"] = protos
    project.invalidate_from(4)
    project.log(5, "设为原型：" + bucket + " ← " + (obj.get("label") or mid))
    project.save()
    return {"prototypes": protos, "bucket": bucket}


@app.post("/api/projects/{pid}/models/{mid}/regenerate")
async def model_regenerate(pid: str, mid: str, payload: dict = Body(default={})):
    project = _project(pid)
    settings = _settings()
    params = payload.get("params") or payload
    obj = next((o for o in (project.data.get("layout") or {}).get("objects") or [] if o["id"] == mid), None)
    if not obj:
        raise HTTPException(status_code=404, detail="找不到该模型对象")
    if params.get("description"):
        obj["user_desc"] = str(params["description"])[:200]
        project.save()
    job = _start(project, 3, "model", f"重生成 {obj.get('label')}",
                 lambda j: pipeline.regenerate_model(project, settings, mid, params, j), 1)
    return {"job": job.snapshot()}


@app.post("/api/projects/{pid}/models/{mid}/update")
async def model_update(pid: str, mid: str, payload: dict = Body(...)):
    project = _project(pid)
    layout = project.data.setdefault("layout", {"objects": []})
    obj = next((o for o in layout.get("objects") or [] if o["id"] == mid), None)
    if not obj:
        raise HTTPException(status_code=404, detail="找不到该模型对象")
    for key in ("user_desc",):
        if key in payload:
            obj[key] = str(payload[key])[:400]
    project.save()
    return {"object": obj}


# --------------------------------------------------------------------- step 4
@app.post("/api/projects/{pid}/step4/plan")
async def step4_plan(pid: str, payload: dict = Body(default={})):
    project = _project(pid)
    settings = _settings()
    params = payload.get("params") or payload
    job = _start(project, 4, "parts-plan", "规划零件清单",
                 lambda j: pipeline.plan_step4(project, settings, params, j), 3)
    return {"job": job.snapshot()}


@app.post("/api/projects/{pid}/step4/build")
async def step4_build(pid: str, payload: dict = Body(default={})):
    project = _project(pid)
    settings = _settings()
    params = payload.get("params") or payload
    parts = project.data.get("parts") or []
    job = _start(project, 4, "parts", "批量零件建模",
                 lambda j: pipeline.run_step4(project, settings, params, j), len(parts))
    return {"job": job.snapshot()}


@app.post("/api/projects/{pid}/parts/{part_id}/regenerate")
async def part_regenerate(pid: str, part_id: str, payload: dict = Body(default={})):
    project = _project(pid)
    settings = _settings()
    params = payload.get("params") or payload
    job = _start(project, 4, "part", f"重生成零件 {part_id}",
                 lambda j: pipeline.regenerate_part(project, settings, part_id, params, j), 1)
    return {"job": job.snapshot()}


@app.post("/api/projects/{pid}/parts")
async def part_create(pid: str, payload: dict = Body(...)):
    project = _project(pid)
    part = pipeline.add_part(project, payload)
    return {"ok": True, "part": part}


@app.patch("/api/projects/{pid}/parts/{part_id}")
async def part_update(pid: str, part_id: str, payload: dict = Body(...)):
    project = _project(pid)
    try:
        part = pipeline.update_part(project, part_id, payload)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {"part": part}


@app.delete("/api/projects/{pid}/parts/{part_id}")
def part_delete(pid: str, part_id: str):
    project = _project(pid)
    return pipeline.delete_part(project, part_id)


@app.post("/api/projects/{pid}/parts/{part_id}/preview")
def part_preview(pid: str, part_id: str):
    project = _project(pid)
    part = next((p for p in project.data.get("parts") or [] if p["id"] == part_id), None)
    if not part:
        raise HTTPException(status_code=404, detail="找不到零件")
    return {"preview": part.get("preview") or "", "file": part.get("file") or ""}


# --------------------------------------------------------------------- step 5
@app.post("/api/projects/{pid}/step5/build")
async def step5(pid: str, payload: dict = Body(default={})):
    project = _project(pid)
    settings = _settings()
    params = payload.get("params") or payload
    job = _start(project, 5, "integrate", "融合场景与零件",
                 lambda j: pipeline.run_step5(project, settings, params, j), 4)
    return {"job": job.snapshot()}


@app.post("/api/projects/{pid}/step5/rerender")
async def step5_rerender(pid: str, payload: dict = Body(default={})):
    """Fast look-dev polish render on existing scene.blend (seconds, no rebuild)."""
    project = _project(pid)
    try:
        res = pipeline.rerender_integrated(project, _settings(), payload)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(exc)[:240])
    return {"ok": True, **res}


@app.patch("/api/projects/{pid}/placement/{part_id}")
async def placement(pid: str, part_id: str, payload: dict = Body(...)):
    project = _project(pid)
    return {"placement": pipeline.set_placement(project, part_id, payload)}


# --------------------------------------------------------------------- step 6
@app.post("/api/projects/{pid}/step6/build")
async def step6(pid: str, payload: dict = Body(default={})):
    project = _project(pid)
    settings = _settings()
    params = payload.get("params") or payload
    job = _start(project, 6, "engine", "生成 UE 工程",
                 lambda j: pipeline.run_step6(project, settings, params, j), 3)
    return {"job": job.snapshot()}


@app.post("/api/projects/{pid}/engine/refresh")
def engine_refresh(pid: str):
    project = _project(pid)
    return {"engine": pipeline.refresh_engine(project, _settings())}


# ------------------------------------------------------------ delivery / auto
@app.post("/api/projects/{pid}/audit")
def run_audit(pid: str):
    """Score the project as a deliverable and write the report + licences."""
    project = _project(pid)
    try:
        report = audit_mod.run(project, _settings())
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail="体检失败：" + str(exc)[:200])
    return {"audit": report}


@app.get("/api/projects/{pid}/audit")
def get_audit(pid: str):
    project = _project(pid)
    cached = project.data.get("audit") or {}
    path = project.abs("integrated/delivery_report.json")
    if path.is_file():
        try:
            return {"audit": json.loads(path.read_text(encoding="utf-8")), "cached": cached}
        except Exception:  # noqa: BLE001
            pass
    return {"audit": None, "cached": cached}


@app.post("/api/projects/{pid}/auto")
async def auto_run(pid: str, payload: dict = Body(default={})):
    """No-decision path: pick a tier, run 1→6, audit, report."""
    project = _project(pid)
    settings = _settings()
    params = payload.get("params") or payload
    job = _start(project, 1, "auto", "一键成片",
                 lambda j: auto_mod.run_auto(project, settings, params, j), 6)
    return {"job": job.snapshot()}


@app.post("/api/projects/{pid}/models/{mid}/retexture")
async def retexture_project_model(pid: str, mid: str, payload: dict = Body(default={})):
    """Apply clean UVs + CC0/custom PBR textures to a project model/part/hero (0 GPU)."""
    project = _project(pid)
    settings = _settings()
    params = {**(payload or {}), "model_id": mid}
    try:
        return pipeline.retexture_model(project, settings, params)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(exc)[:240])


@app.post("/api/retexture")
async def retexture_standalone_mesh(payload: dict = Body(...)):
    """Standalone bare-mesh PBR retexturing for any local GLB/FBX/OBJ/STL file."""
    settings = _settings()
    try:
        return pipeline.retexture_model(None, settings, payload or {})
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(exc)[:240])


@app.post("/api/projects/{pid}/export")
async def export_project_bundle(pid: str, payload: dict = Body(default={})):
    """Export an integrated scene into a ready-to-use Unity / Godot / WebGL / Universal package."""
    project = _project(pid)
    settings = _settings()
    target = str((payload or {}).get("target") or "universal")
    try:
        return pipeline.export_scene_package(project, settings, target=target, params=payload or {})
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(exc)[:240])


@app.get("/api/textures/pbr")
def list_pbr_textures():
    from . import asset_fetch
    return asset_fetch.list_pbr_sources()


@app.post("/api/textures/fetch-pbr")
async def fetch_pbr_texture_route(payload: dict = Body(...)):
    from . import asset_fetch
    name = str((payload or {}).get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="请指定 PBR 贴图名称（如 brick / marble / terracotta）")
    try:
        return asset_fetch.fetch_pbr_texture(
            name,
            slug=str((payload or {}).get("slug") or "") or None,
            res=str((payload or {}).get("res") or "1k"),
            force=bool((payload or {}).get("force", False)),
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(exc)[:240])


@app.post("/api/projects/{pid}/reset/{step}")
def reset_step(pid: str, step: int):
    project = _project(pid)
    if step < 1 or step > 6:
        raise HTTPException(status_code=400, detail="步骤超出范围")
    active = MANAGER.active_for(pid)
    if active:
        raise HTTPException(status_code=409, detail="请先等待当前任务结束")
    pipeline.reset_step(project, step)
    return _public(project)


# ---------------------------------------------------------------------- jobs
@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    job = MANAGER.get(job_id)
    if job:
        return job.snapshot()
    for folder in config.projects_root().iterdir():
        if not (folder / "jobs.json").is_file():
            continue
        data = json.loads((folder / "jobs.json").read_text(encoding="utf-8"))
        if job_id in data:
            return data[job_id]
    raise HTTPException(status_code=404, detail="找不到任务")


@app.post("/api/jobs/{job_id}/{action}")
def job_action(job_id: str, action: str):
    job = MANAGER.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="任务已结束或不存在")
    if action == "pause":
        job.pause()
    elif action == "resume":
        job.resume()
    elif action == "cancel":
        job.cancel()
    else:
        raise HTTPException(status_code=400, detail="未知操作：" + action)
    return job.snapshot()


# --------------------------------------------------------------------- files
@app.get("/api/file")
def get_file(p: str, pid: str = ""):
    if not p:
        raise HTTPException(status_code=400, detail="缺少路径")
    if pid:
        project = _project(pid)
        target = project.abs(p)
        try:
            target.resolve().relative_to(project.path.resolve())
        except ValueError:
            raise HTTPException(status_code=403, detail="路径越界")
    else:
        target = Path(p)
        try:
            target.resolve().relative_to(config.APP_ROOT.resolve())
        except ValueError:
            raise HTTPException(status_code=403, detail="路径越界")
    if not target.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")
    # Direct bytes + cache headers: FileResponse's chunked send is slow for the
    # many 1 MB preview PNGs the workbench shows, and repeat views are instant.
    import mimetypes

    stat = target.stat()
    etag = f'W/"{int(stat.st_mtime)}-{stat.st_size}"'
    headers = {"Cache-Control": "public, max-age=86400", "ETag": etag}
    if stat.st_size <= 12 * 1024 * 1024:
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        return Response(content=target.read_bytes(), media_type=ctype, headers=headers)
    return FileResponse(str(target), headers=headers)


@app.get("/api/project/{pid}/logs")
def project_logs(pid: str, limit: int = 200):
    project = _project(pid)
    return {"logs": (project.data.get("logs") or [])[-limit:]}


# ----------------------------------------------------- Streamable HTTP MCP
from . import mcp_server as _mcp_server  # noqa: E402
_mcp_server.mount_http_routes(app)


# ---------------------------------------------------------------------- web ui
WEB = config.WEB_DIR


@app.get("/")
def index():
    return FileResponse(str(WEB / "index.html"))


@app.get("/{asset:path}")
def static_asset(asset: str):
    if asset.startswith("api/"):
        raise HTTPException(status_code=404, detail="not found")
    target = (WEB / asset).resolve()
    try:
        target.relative_to(WEB.resolve())
    except ValueError:
        raise HTTPException(status_code=403, detail="越界")
    if target.is_file():
        return FileResponse(str(target))
    return FileResponse(str(WEB / "index.html"))


@app.on_event("startup")
def startup() -> None:
    for item in store.list_projects():
        try:
            project = store.Project.load(item["id"])
            jobs_mod.recover_interrupted(project)
        except Exception:
            continue
    Path(config.APP_ROOT / "logs").mkdir(exist_ok=True)
    # comfy_mode=always keeps the image backend warm from launch; on-demand
    # leaves it stopped until a step actually needs an image
    try:
        settings = config.load_settings()
        if str((settings.get("env") or {}).get("comfy_mode") or "").lower() == "always":
            import threading

            def _warm():
                try:
                    from .providers import imagegen
                    imagegen.ensure_comfy(settings, log=lambda m: None)
                except Exception:
                    pass

            threading.Thread(target=_warm, daemon=True).start()
    except Exception:
        pass
