"""One-click direction: choose a quality tier, run the six steps, audit the result.

The six steps are individually controllable, which is right for an artist and
wrong for a first-time user. This module is the "no decisions" path:

    tier from measured VRAM -> per-step parameters -> run in order -> audit

It never hides a failure: a step that cannot run stops the chain with the reason
written into the project, and the audit at the end says whether the result is
shippable instead of pretending everything is green.
"""
from __future__ import annotations

import time
from pathlib import Path

from . import audit as audit_mod
from . import config, pipeline
from .providers import imagegen, modelgen, resources


def hardware_tier() -> dict:
    info = resources.vram()
    total = int((info or {}).get("total_mib") or 0)
    if total and total <= 10_000:
        tier, label = "8gb", "8 GB 显存 · 速度优先"
    elif total and total <= 18_000:
        tier, label = "16gb", "12–16 GB 显存 · 平衡"
    elif total:
        tier, label = "24gb", "24 GB+ · 质量优先"
    else:
        tier, label = "unknown", "未检测到 NVIDIA 显卡 · 保守档"
    return {"tier": tier, "label": label, "vram_mib": total}


def _tod(description: str) -> str:
    text = str(description or "").lower()
    if any(k in text for k in ("夜", "霓虹", "灯光", "night")):
        return "night"
    if any(k in text for k in ("清晨", "黎明", "晨", "dawn", "sunrise")):
        return "dawn"
    if any(k in text for k in ("正午", "中午", "noon")):
        return "noon"
    return "dusk"


def policy(settings: dict, project) -> dict:
    hw = hardware_tier()
    tier = hw["tier"]
    steps = settings.get("steps") or {}
    image_ok, image_why = imagegen.comfy_available(settings)
    hy_ready, _hy_why = modelgen.provider_ready(settings, "hunyuan")
    t2_ready, _t2_why = modelgen.provider_ready(settings, "trellis")
    env = settings.get("env") or {}
    comfy_dir = str(env.get("comfy_dir") or "")
    comfy_installed = bool(comfy_dir) and Path(comfy_dir).is_dir()
    hy_dir = str(env.get("hunyuan_dir") or "")
    vision_key = str((settings.get("providers", {}).get("vision", {}) or {}).get("api_key") or "").strip()

    if tier == "24gb":
        image = {"count": 8, "steps": 28, "ratio": "16:9"}
        models = {"faces": 20000, "octree": 320, "steps": 10}
        parts = {"limit": 20, "provider": "trellis" if (t2_ready or comfy_installed) else "procedural"}
    elif tier == "16gb":
        image = {"count": 6, "steps": 22, "ratio": "16:9"}
        models = {"faces": 14000, "octree": 256, "steps": 8}
        parts = {"limit": 16, "provider": "procedural"}
    else:
        image = {"count": 4, "steps": 12, "ratio": "16:9"}
        models = {"faces": 10000, "octree": 192, "steps": 6}
        parts = {"limit": 12, "provider": "procedural"}

    image_provider = "comfyui" if (image_ok or comfy_installed) else "procedural_image"
    # TRELLIS.2 bakes shape and PBR in the same ComfyUI model, so it is the
    # preferred local 3D path when its five weights are installed. Hunyuan3D
    # 2.1 cannot paint on this 8 GB card (see docs/本地3D模型改进方案).
    t2_weights = False
    if comfy_installed:
        have, total = config._trellis_weights_ready(comfy_dir)
        t2_weights = have == total
    tripo_key = str(env.get("tripo_key") or (settings.get("providers", {}).get("tripo") or {}).get("api_key") or "").strip()
    if t2_ready or t2_weights:
        model_provider = "trellis"
    elif tripo_key:
        model_provider = "tripo"
    elif hy_ready:
        model_provider = "hunyuan"
    else:
        model_provider = "procedural"
    planner = "vision" if vision_key else "none"

    if image_ok:
        image_note = "ComfyUI"
    elif comfy_installed:
        image_note = "ComfyUI（首次需要时自动拉起）"
    else:
        image_note = "本地占位（ComfyUI 不可用：" + str(image_why)[:60] + "）"

    model_note = {
        "trellis": "3D：TRELLIS.2 原生 PBR（ComfyUI 内烘焙，8 GB 可用）",
        "tripo": "3D：Tripo 云端 PBR",
        "hunyuan": "3D：Hunyuan3D 本地裸模（本地纹理已废弃，由 PBR 材质系统补色）",
        "procedural": "3D：本地程序化 + CC0 PBR（未启用外部 3D 服务）",
    }[model_provider]

    return {
        "tier": hw,
        "image": {"provider": image_provider, **image},
        "planner": {"provider": planner, "object_limit": 16 if tier != "8gb" else 14},
        "models": {"provider": model_provider, **models},
        "parts": {"provider": parts["provider"], "limit": parts["limit"], "faces": 2500},
        "engine": {"time_of_day": _tod(project.data.get("description") or "")},
        "notes": [
            hw["label"],
            "图像：" + image_note,
            model_note,
            "规划：" + ("视觉模型" if planner == "vision" else "本地规则"),
        ],
    }


def _target(n: int):
    return {
        1: pipeline.run_step1,
        2: pipeline.run_step2,
        3: pipeline.run_step3,
        4: pipeline.run_step4,
        5: pipeline.run_step5,
        6: pipeline.run_step6,
    }[n]


def run_auto(project, settings: dict, params: dict, job) -> dict:
    force = bool((params or {}).get("force"))
    pol = policy(settings, project)
    project.data["auto"] = {"policy": pol, "started_at": time.time()}
    project.save()
    job.total = 6
    job.set_progress(0, 6, "自动流程开始：" + pol["tier"]["label"])
    for note in pol["notes"]:
        job.say("  · " + note)

    for n in range(1, 7):
        job.checkpoint()
        state = project.step(n)
        if state.get("status") == "done" and not force:
            job.set_progress(n, 6, f"第 {n} 步已完成，跳过")
            continue
        job.say(f"===== 自动流程 · 第 {n}/6 步 =====")
        try:
            if n == 1:
                result = pipeline.run_step1(project, settings, pol["image"], job)
            elif n == 2:
                result = pipeline.run_step2(project, settings, pol["planner"], job)
            elif n == 3:
                result = pipeline.run_step3(project, settings, pol["models"], job)
            elif n == 4:
                pipeline.plan_step4(project, settings, pol["parts"], job)
                if project.data.get("parts"):
                    result = pipeline.run_step4(project, settings, pol["parts"], job)
                else:
                    project.set_step(4, status="done", progress=100, summary="无需额外建模零件")
                    result = {"summary": "没有需要额外建模的零件"}
            elif n == 5:
                result = pipeline.run_step5(project, settings, {}, job)
            else:
                result = pipeline.run_step6(
                    project, settings, {**pol["engine"], "launch": False}, job)
        except Exception as exc:  # noqa: BLE001
            project.add_problem(n, "auto", f"自动流程在第 {n} 步停止：{str(exc)[:200]}")
            project.log(n, "自动流程停止：" + str(exc)[:300])
            # the job runner deliberately does not touch step state for "auto";
            # without this the failed step would stay "running" forever
            project.set_step(n, status="error", progress=job.percent, error=str(exc)[:400])
            raise
        job.set_progress(n, 6, f"第 {n} 步完成：" + str((result or {}).get("summary") or "")[:80])

    report = audit_mod.run(project, settings)
    project.log(6, "交付体检：%s 分（%s 级），阻断 %d 项"
                % (report["score"], report["grade"], len(report["blockers"])))
    if report["blockers"]:
        for item in report["blockers"][:4]:
            project.add_problem(6, "audit", item["message"])
    if report["score"] < 60:
        project.add_problem(6, "audit", "交付体检 %.1f 分，未达到可交付线（60）" % report["score"])
    project.data["auto"]["finished_at"] = time.time()
    project.data["auto"]["score"] = report["score"]
    project.save()
    return {
        "summary": "自动成片完成 · 交付体检 %.1f 分（%s）" % (report["score"], report["grade"]),
        "score": report["score"],
        "grade": report["grade"],
        "audit": report,
    }
