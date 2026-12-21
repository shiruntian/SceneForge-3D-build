"""Two-stage reference workflow (plan -> candidates -> locked multi-view -> detail crops).

Stage 1 only explores: cheap low resolution candidates, one contact sheet, and a
single pick. Stage 2 locks that pick and derives every other view from it with
img2img + ControlNet, so the views stay the same object instead of four
unrelated pictures. A single broken view can be re-run without touching the rest.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from . import png as pngmod
from .providers import imagegen, llm

PROMPT_SYSTEM = (
    "You turn a scene description into one Stable Diffusion XL prompt. "
    "Reply with a single line of English only: concrete subject, architecture, "
    "materials, environment, lighting, camera angle, photographic style. "
    "No quotes, no markdown, no explanation, no more than 60 words."
)

CANDIDATE_PROMPT_SUFFIXES = [
    "",
    ", wide establishing shot",
    ", closer three-quarter view",
    ", eye-level street view",
    ", slightly elevated view",
    ", dramatic side light",
    ", soft overcast light",
    ", warm late afternoon light",
    ", cooler morning light",
    ", symmetrical composition",
    ", off-centre composition",
    ", closer detail of the main structure",
]

# (label, hint, denoise, control strength, use controlnet)
# A plan view cannot keep the elevation edges, so it runs free; the rest stay
# locked to the hero silhouette.
# (label, hint, denoise, control strength, mode)  mode: "img2img" keeps the hero
# composition, "plan" must be invented instead: a plan view cannot be derived
# from an elevation, so it runs text-to-image from the same locked description.
PLAN_NEGATIVE = (
    "perspective, isometric, 3d render, photograph, elevation, exterior view, landscape, "
    "sky, clouds, mountains, trees outside the building, text, watermark, people"
)

VIEW_PRESETS = [
    ("正面", "front elevation, straight-on orthographic view, no perspective, same design and materials", 0.45, 0.9, "img2img"),
    ("侧面", "left side elevation, straight-on orthographic view, same design and materials", 0.62, 0.75, "img2img"),
    ("背面", "back elevation, straight-on orthographic view, same design and materials", 0.66, 0.75, "img2img"),
    ("俯瞰", "aerial bird's-eye view from high above looking straight down at the same building and its grounds", 0.8, 0.0, "img2img"),
    ("斜侧", "three-quarter view from the front-left, same design and materials", 0.55, 0.85, "img2img"),
]


def _dims(ratio: str, scale: float = 1.0) -> tuple[int, int]:
    w, h = imagegen.dims_for(ratio or "16:9")
    return max(512, int(w * scale) // 32 * 32), max(512, int(h * scale) // 32 * 32)


def contact_sheet(paths: list[Path], out: Path, cols: int = 4, cell: int = 320) -> Path:
    """One picture with every candidate numbered, which is what makes picking fast."""
    from PIL import Image, ImageDraw

    items = [p for p in paths if Path(p).is_file()]
    if not items:
        raise RuntimeError("没有候选图可拼版")
    rows = (len(items) + cols - 1) // cols
    pad, label_h = 8, 22
    sheet = Image.new("RGB", (cols * (cell + pad) + pad, rows * (cell + label_h + pad) + pad), (18, 20, 24))
    draw = ImageDraw.Draw(sheet)
    for i, p in enumerate(items):
        img = Image.open(p).convert("RGB")
        img.thumbnail((cell, cell), Image.LANCZOS)
        x = pad + (i % cols) * (cell + pad)
        y = pad + (i // cols) * (cell + label_h + pad)
        sheet.paste(img, (x + (cell - img.width) // 2, y + (cell - img.height) // 2))
        draw.text((x + 4, y + cell + 4), f"#{i + 1}", fill=(230, 230, 235))
    out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out, "JPEG", quality=88)
    return out


def ensure_image_prompt(project, settings, cfg, job=None) -> str:
    """SDXL's CLIP text encoder is English-only.

    Feeding it the Chinese description produces unrelated pictures, so the
    description is translated and expanded once and cached on the project.
    """
    from . import planner
    description = str(project.data.get("description") or "").strip()
    digest = planner.scene_prompt_digest(description)
    cached_obj = project.data.get("image_prompt") or {}
    cached = str(cached_obj.get("prompt") or "").strip()
    if cached and (not cached_obj.get("digest") or cached_obj.get("digest") == digest):
        return cached
    text = ""
    try:
        if job:
            job.say("把场景描述转成英文出图提示词…")
        # Pick the first configured chat-capable provider (openai_chat -> vision -> ollama)
        chat_providers = settings.get("providers") or {}
        if (chat_providers.get("openai_chat") or {}).get("api_key"):
            chat_cfg = {"provider": "openai_chat"}
        elif (chat_providers.get("vision") or {}).get("api_key"):
            chat_cfg = {"provider": "vision"}
        else:
            chat_cfg = {"provider": "ollama"}
        client = llm.make_client(settings, chat_cfg)
        text = client.chat(PROMPT_SYSTEM, description, json_mode=False)
    except Exception as exc:  # noqa: BLE001
        if job:
            job.say(f"提示词翻译失败（{str(exc)[:80]}），直接用原文")
    text = " ".join(str(text or "").split())
    text = text.strip('"\' ').strip()[:600]
    if not text:
        text = description
    project.data["image_prompt"] = {
        "prompt": text,
        "digest": digest,
        "source": "llm" if text != description else "raw",
    }
    project.save()
    return text


def run_candidates(project, settings, params, job) -> dict:
    cfg = dict(settings.get("steps", {}).get("1") or {})
    cfg.update({k: v for k, v in (params or {}).items() if v not in (None, "")})
    count = max(4, min(30, int(params.get("count") or 12)))
    ratio = str(params.get("ratio") or "16:9")
    dims = _dims(ratio, float(params.get("scale") or 0.75))
    description = project.data.get("description", "")
    prompt_en = ensure_image_prompt(project, settings, cfg, job)
    folder = project.dir("images/candidates")
    folder.mkdir(parents=True, exist_ok=True)
    ok, why = imagegen.ensure_comfy(settings, log=lambda m: job.say(m))
    if not ok:
        raise RuntimeError("ComfyUI 不可用：" + why)
    salt = int(params.get("seed") or 0) or int(time.time() * 1000) % 100000
    base = pngmod.seed_of(project.data.get("id"), description, salt) % (2 ** 31)
    job.total = count
    records = []
    for i in range(count):
        job.checkpoint()
        suffix = CANDIDATE_PROMPT_SUFFIXES[i % len(CANDIDATE_PROMPT_SUFFIXES)]
        prompt = prompt_en.strip() + suffix
        target = folder / f"cand_{i + 1:02d}.png"
        job.say(f"候选 {i + 1}/{count} · {dims[0]}×{dims[1]}")
        started = time.time()
        try:
            imagegen.generate(
                settings, "comfyui", cfg, prompt=prompt, negative=imagegen.NEGATIVE,
                dims=dims, seed=(base + i * 3571) % (2 ** 31), offset=0.0, palette=[],
                out_path=target,
            )
        except Exception as exc:  # noqa: BLE001
            job.say(f"候选 {i + 1} 失败：{str(exc)[:100]}")
            continue
        records.append({
            "id": f"cand_{i + 1:02d}", "index": i, "file": project.rel(target),
            "prompt": prompt, "width": dims[0], "height": dims[1],
            "seed": (base + i * 3571) % (2 ** 31), "seconds": round(time.time() - started, 1),
        })
        job.advance(f"候选 {i + 1}/{count} 完成")
    if not records:
        raise RuntimeError("所有候选都失败了")
    sheet = contact_sheet([project.abs(r["file"]) for r in records], folder / "contact_sheet.jpg")
    project.data["candidates"] = records
    project.data["candidate_sheet"] = project.rel(sheet)
    project.save()
    return {"count": len(records), "sheet": project.rel(sheet)}


def adopt_candidate(project, candidate_id: str) -> dict:
    for cand in project.data.get("candidates") or []:
        if cand.get("id") != candidate_id and cand.get("file") != candidate_id:
            continue
        src = project.abs(cand["file"])
        if not src.is_file():
            raise ValueError("候选图文件已丢失")
        images = project.data.get("images") or []
        index = len(images)
        target = project.dir("images/scene") / f"img_{index + 1:02d}.png"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(src.read_bytes())
        record = {
            "id": f"img_{index + 1:02d}", "index": index, "file": project.rel(target),
            "prompt": cand.get("prompt"), "width": cand.get("width"), "height": cand.get("height"),
            "seed": cand.get("seed"), "provider": "candidates", "adopted_from": cand.get("id"),
            "created_at": time.time(),
        }
        images.append(record)
        project.data["images"] = images
        project.data["selected_image"] = record
        project.invalidate_from(1)
        project.save()
        return record
    raise ValueError("找不到这个候选")


def run_views(project, settings, params, job) -> dict:
    """Stage 2: derive each view from the locked hero frame."""
    cfg = dict(settings.get("steps", {}).get("1") or {})
    cfg.update({k: v for k, v in (params or {}).items() if v not in (None, "")})
    selected = project.data.get("selected_image") or {}
    hero = project.abs(selected.get("file") or "")
    if not selected or not Path(hero).is_file():
        raise ValueError("请先在第 1 步选定一张主参考图")
    only = params.get("views") or []
    targets = [v for v in VIEW_PRESETS if not only or v[0] in only]
    folder = project.dir("images/views")
    folder.mkdir(parents=True, exist_ok=True)
    ok, why = imagegen.ensure_comfy(settings, log=lambda m: job.say(m))
    if not ok:
        raise RuntimeError("ComfyUI 不可用：" + why)
    cns = imagegen.controlnets(settings)
    hero_stem = Path(hero).stem
    canny = folder / f"_hero_canny_{hero_stem}.png"
    if cns and (not canny.is_file() or canny.stat().st_size < 1024):
        imagegen.build_canny(hero, canny)
    job.total = len(targets)
    views = list(project.data.get("views") or [])
    for label, hint, denoise, strength, mode in targets:
        job.checkpoint()
        job.say(f"生成视图：{label}")
        target = folder / f"{label}.png"
        seed = pngmod.seed_of(project.data.get("id"), label, 7) % (2 ** 31)
        # views must inherit the English prompt, otherwise img2img drifts away
        # from the hero frame on every model that only understands English
        base_prompt = ensure_image_prompt(project, settings, cfg, job)
        prompt = f"{base_prompt}, {hint}"
        started = time.time()
        # strength 0 means "no structural lock": the aerial view must not stay
        # edge-locked to the elevation that seeds it
        use_control = (mode == "img2img" and float(strength) > 0)
        try:
            if mode == "plan":
                # appending "floor plan" to an exterior description still reads as an
                # exterior to SDXL; the plan needs its own prompt and its own negative
                plan_prompt = (
                    "architectural floor plan, top-down orthographic view from directly above, "
                    "black and white technical line drawing on white paper, thick outer walls, "
                    "room partitions, door and window openings, furniture blocks, dimension lines, "
                    "flat 2D schematic, no shadows, no sky"
                )
                imagegen.generate(
                    settings, "comfyui", cfg, prompt=plan_prompt,
                    negative=PLAN_NEGATIVE, dims=(768, 768), seed=seed, offset=0.0, palette=[],
                    out_path=target,
                )
            else:
                imagegen.generate_img2img(
                    settings, cfg, hero, prompt, imagegen.NEGATIVE, (768, 768), denoise, seed, target,
                    control_path=str(canny) if (cns and use_control) else None,
                    controlnet=cns[0] if (cns and use_control) else "", strength=strength,
                )
        except Exception as exc:  # noqa: BLE001
            job.say(f"{label} 失败：{str(exc)[:110]}")
            err_rec = {"label": label, "status": "error", "error": str(exc)[:160]}
            views = [v for v in views if v.get("label") != label] + [err_rec]
            continue
        record = {
            "label": label, "file": project.rel(target), "hint": hint,
            "denoise": denoise, "seconds": round(time.time() - started, 1),
            "controlnet": (cns[0] if (cns and use_control) else ""), "status": "done",
        }
        views = [v for v in views if v.get("label") != label] + [record]
        job.advance(f"{label} 完成 · {record['seconds']}s")
    project.data["views"] = views
    project.save()
    return {"views": views}


def generate_texture_set(project, settings, kinds=None, job=None, size: int = 512) -> dict:
    """Texture scheme 2: ask the image model for a tileable PBR albedo per material
    instead of the procedural noise placeholders."""
    job = job or (lambda m: None)
    cfg = dict(settings.get("steps", {}).get("1") or {})
    folder = project.dir("textures")
    folder.mkdir(parents=True, exist_ok=True)
    ok, why = imagegen.ensure_comfy(settings, log=job)
    if not ok:
        raise RuntimeError("ComfyUI 不可用，无法生成 SDXL 贴图：" + why)
    PROMPTS = {
        "wood": "seamless tileable wood plank texture, top-down flat lighting, no shadows, high detail, PBR albedo",
        "stone": "seamless tileable rough stone masonry texture, flat even lighting, no shadows, PBR albedo",
        "plaster": "seamless tileable weathered stucco plaster wall texture, flat even lighting, no shadows, PBR albedo",
        "concrete": "seamless tileable concrete wall texture, flat even lighting, no shadows, PBR albedo",
        "metal": "seamless tileable brushed metal texture, flat even lighting, PBR albedo",
        "sand": "seamless tileable sand ground texture, top-down, flat even lighting, PBR albedo",
        "moss": "seamless tileable mossy ground texture, top-down, flat even lighting, PBR albedo",
        "foliage": "seamless tileable dense foliage texture, flat even lighting, PBR albedo",
        "glass": "seamless subtle glass reflection texture, flat neutral, PBR albedo",
        "fabric": "seamless tileable woven fabric texture, flat even lighting, PBR albedo",
        "tile": "seamless tileable ceramic tile texture, flat even lighting, PBR albedo",
    }
    written = {}
    for kind in kinds or pngmod.TEXTURE_KINDS:
        prompt = PROMPTS.get(kind)
        if not prompt:
            continue
        job(f"纹理：{kind}")
        target = folder / f"{kind}.png"
        try:
            imagegen.generate(
                settings, "comfyui", cfg, prompt=prompt,
                negative="pattern seams, text, watermark, perspective, shadow, object",
                dims=(size, size), seed=pngmod.seed_of(kind, "tex") % (2 ** 31), offset=0.0,
                palette=[], out_path=target,
            )
            written[kind] = str(target)
        except Exception as exc:  # noqa: BLE001
            job(f"纹理 {kind} 失败：{str(exc)[:90]}")
    if written:
        (folder / ".sdxl_ready").write_text(str(len(written)), encoding="utf-8")
    return written
