"""Image providers for step 1: ComfyUI (local), OpenAI-compatible (cloud),
or a dependency-free procedural stand-in when no model is reachable.
"""
from __future__ import annotations

import base64
import json
import os
import random
import time
import uuid
from pathlib import Path
from typing import Any, Callable

import requests

from .. import png as pngmod

PROVIDER_LABELS = {
    "comfyui": "ComfyUI 本地",
    "openai_image": "OpenAI 兼容图像 API",
    "procedural_image": "本地占位合成",
}

# 8 GB VRAM: 1344x768 was OOM-killing ComfyUI, so every ratio stays under ~0.6 MP
# and on a multiple of 32. SDXL is trained around 1024x1024.
RATIOS: dict[str, tuple[int, int]] = {
    "16:9": (1024, 576),
    "9:16": (576, 1024),
    "1:1": (768, 768),
    "4:3": (896, 672),
    "3:4": (672, 896),
    "3:2": (1024, 672),
    "2:3": (672, 1024),
    "21:9": (1152, 512),
}

STYLE_AXES = [
    # (negative end, positive end) — offset in [-1, 1] shifts along each axis
    ("overcast diffused daylight", ["golden hour rim light", "moonlit night with practical lights", "harsh midday sun"]),
    ("clear dry air", ["low ground fog", "heavy rain haze", "dust motes in shafts of light"]),
    ("wide establishing shot", ["low angle intimate composition", "elevated aerial three-quarter view", "long telephoto compression"]),
    ("calm and serene", ["desolate and ominous", "bustling and alive", "majestic and grand"]),
    ("muted desaturated palette", ["warm amber palette", "cold teal palette", "vivid painterly palette"]),
]

QUALITY = (
    "photorealistic environment concept art, matte painting, cinematic wide shot, "
    "volumetric light, atmospheric haze, intricate detail, 35mm, high dynamic range"
)
NEGATIVE = (
    "text, watermark, signature, logo, ui, frame, border, people, human, character, "
    "hands, face, low quality, worst quality, blurry, jpeg artifacts, oversaturated, "
    "flat lighting, cartoon, anime, 3d render, cgi"
)


def dims_for(ratio: str) -> tuple[int, int]:
    return RATIOS.get(ratio or "16:9", RATIOS["16:9"])


def style_offset_for(index: int, count: int, spread: float) -> float:
    """Spread style offsets evenly across [-spread, +spread], deterministic."""
    if count <= 1:
        return 0.0
    t = index / (count - 1) * 2 - 1
    return round(max(-1.0, min(1.0, t * max(0.0, min(1.0, spread)))), 3)


def style_phrases(offset: float, index: int) -> list[str]:
    """Pick one phrase per axis, shifted by the offset, stable per index."""
    rng = random.Random(1000 + index * 37)
    out = []
    for _neg, positive in STYLE_AXES:
        pick = positive[min(len(positive) - 1, int(round((offset + 1) / 2 * (len(positive) - 1))))]
        if rng.random() < 0.25:
            alt = positive[rng.randrange(len(positive))]
            pick = alt
        out.append(pick)
    return out


# style phrases that fight an explicit art-direction in the user's brief
CONFLICT_HINTS = [
    (("纯白", "白色背景", "白底", "white background", "cutaway", "剖面", "正面", "straight-on", "orthographic"),
     ("aerial", "fog", "desolate", "ominous", "rain", "haze", "dusk", "night")),
    (("平面", "正视", "平面图", "top-down", "俯视"),
     ("low angle", "aerial", "three-quarter")),
]


def _drop_conflicting_style(description: str, phrases: list[str]) -> list[str]:
    """Do not let the style spread override what the user asked for (a white
    background cutaway must not turn into a foggy aerial at dusk)."""
    text = (description or "").lower()
    dropped = set()
    for triggers, blocked in CONFLICT_HINTS:
        if any(t.lower() in text for t in triggers):
            dropped.update(b.lower() for b in blocked)
    if not dropped:
        return phrases
    kept = [p for p in phrases if not any(b in p.lower() for b in dropped)]
    return kept or phrases


def build_prompt(description: str, offset: float, index: int, extra: str = "") -> str:
    # subject first: CLIP weights the opening tokens the most
    parts = [description.strip(), ", ".join(_drop_conflicting_style(description, style_phrases(offset, index))), QUALITY]
    if extra.strip():
        parts.append(extra.strip())
    return ", ".join(p for p in parts if p)


# ---------------------------------------------------------------------- comfy
COMFY_WORKFLOW: dict[str, Any] = {
    "4": {
        "class_type": "CheckpointLoaderSimple",
        "inputs": {"ckpt_name": "sd_xl_base_1.0.safetensors"},
    },
    "6": {
        "class_type": "CLIPTextEncode",
        "inputs": {"text": "", "clip": ["4", 1]},
    },
    "7": {
        "class_type": "CLIPTextEncode",
        "inputs": {"text": NEGATIVE, "clip": ["4", 1]},
    },
    "5": {
        "class_type": "EmptyLatentImage",
        "inputs": {"width": 1344, "height": 768, "batch_size": 1},
    },
    "3": {
        "class_type": "KSampler",
        "inputs": {
            "seed": 0,
            "steps": 26,
            "cfg": 7.0,
            "sampler_name": "dpmpp_2m",
            "scheduler": "karras",
            "denoise": 1.0,
            "model": ["4", 0],
            "positive": ["6", 0],
            "negative": ["7", 0],
            "latent_image": ["5", 0],
        },
    },
    "8": {"class_type": "VAEDecode", "inputs": {"samples": ["3", 0], "vae": ["4", 2]}},
    "9": {"class_type": "SaveImage", "inputs": {"images": ["8", 0], "filename_prefix": "sceneforge"}},
}


def build_canny(src: str, dst) -> bool:
    """Cheap Sobel edge map so a ControlNet can hold the main frame's structure
    without installing a preprocessor node pack."""
    try:
        from PIL import Image, ImageFilter

        img = Image.open(src).convert("L")
        img = img.resize((1024, 576)) if img.size[0] >= img.size[1] else img.resize((576, 1024))
        edges = img.filter(ImageFilter.FIND_EDGES)
        px = list(edges.getdata())
        out = Image.new("L", edges.size, 0)
        out.putdata([255 if v > 28 else 0 for v in px])
        out = out.filter(ImageFilter.MaxFilter(3))
        dst = str(dst)
        os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
        out.save(dst)
        return True
    except Exception as exc:  # noqa: BLE001
        print("build_canny failed:", exc)
        return False


def controlnets(settings: dict) -> list[str]:
    url = (settings["env"].get("comfy_url") or "").rstrip("/")
    try:
        info = requests.get(url + "/object_info", timeout=8).json()
        node = info.get("ControlNetLoader") or {}
        names = (node.get("input", {}).get("required", {}).get("control_net_name") or [[]])[0]
        return [n for n in names if isinstance(n, str)]
    except Exception:
        return []


CONTROL_WORKFLOW = {
    "4": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "sd_xl_base_1.0.safetensors"}},
    "10": {"class_type": "LoadImage", "inputs": {"image": "control.png"}},
    "11": {"class_type": "ImageScale", "inputs": {"image": ["10", 0], "upscale_method": "lanczos", "width": 1024, "height": 576, "crop": "center"}},
    "12": {"class_type": "ControlNetLoader", "inputs": {"control_net_name": ""}},
    "13": {"class_type": "ControlNetApplyAdvanced", "inputs": {"positive": ["6", 0], "negative": ["7", 0], "control_net": ["12", 0], "image": ["11", 0], "strength": 0.8, "start_percent": 0.0, "end_percent": 0.85}},
    "6": {"class_type": "CLIPTextEncode", "inputs": {"text": "", "clip": ["4", 1]}},
    "7": {"class_type": "CLIPTextEncode", "inputs": {"text": "", "clip": ["4", 1]}},
    "5": {"class_type": "EmptyLatentImage", "inputs": {"width": 1024, "height": 576, "batch_size": 1}},
    "3": {"class_type": "KSampler", "inputs": {"seed": 0, "steps": 24, "cfg": 6.5, "sampler_name": "dpmpp_2m", "scheduler": "karras", "denoise": 0.82, "model": ["4", 0], "positive": ["13", 0], "negative": ["13", 1], "latent_image": ["5", 0]}},
    "8": {"class_type": "VAEDecode", "inputs": {"samples": ["3", 0], "vae": ["4", 2]}},
    "9": {"class_type": "SaveImage", "inputs": {"images": ["8", 0], "filename_prefix": "sf_control"}},
}


def generate_controlled(settings: dict, step_cfg: dict, control_path: str, prompt: str, negative: str,
                        dims: tuple[int, int], seed: int, out_path, controlnet: str,
                        strength: float = 0.8) -> dict:
    """img2img-style pass where the main frame's edges drive the new view."""
    url = (settings["env"].get("comfy_url") or "").rstrip("/")
    wf = json.loads(json.dumps(CONTROL_WORKFLOW))
    wf["4"]["inputs"]["ckpt_name"] = step_cfg.get("model") or "sd_xl_base_1.0.safetensors"
    wf["10"]["inputs"]["image"] = os.path.basename(control_path)
    wf["11"]["inputs"].update({"width": dims[0], "height": dims[1]})
    wf["12"]["inputs"]["control_net_name"] = controlnet
    wf["13"]["inputs"]["strength"] = float(strength)
    wf["6"]["inputs"]["text"] = prompt
    wf["7"]["inputs"]["text"] = negative
    wf["5"]["inputs"].update({"width": dims[0], "height": dims[1]})
    wf["3"]["inputs"].update({"seed": int(seed) % (2 ** 32), "steps": int(step_cfg.get("steps") or 24), "cfg": float(step_cfg.get("cfg") or 6.5)})
    # upload the control image into ComfyUI's input folder through the API
    try:
        with open(control_path, "rb") as fh:
            requests.post(url + "/upload/image", files={"image": (os.path.basename(control_path), fh, "image/png")},
                          data={"overwrite": "true", "type": "input"}, timeout=60)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"上传控制图失败：{str(exc)[:90]}")
    client_id = uuid.uuid4().hex
    r = requests.post(url + "/prompt", json={"prompt": wf, "client_id": client_id}, timeout=90)
    if r.status_code >= 400:
        raise RuntimeError(f"ComfyUI 拒绝任务 {r.status_code}: {r.text[:200]}")
    pid = r.json().get("prompt_id")
    deadline = time.time() + 900
    entry = None
    while time.time() < deadline:
        try:
            h = requests.get(url + f"/history/{pid}", timeout=15).json()
        except Exception:
            h = {}
        if pid in h and (h[pid].get("outputs") or h[pid].get("status")):
            entry = h[pid]
            if entry.get("outputs"):
                break
        time.sleep(1.2)
    if not entry or not entry.get("outputs"):
        raise RuntimeError("ControlNet 生成超时")
    images = []
    for node in entry["outputs"].values():
        images.extend(node.get("images") or [])
    if not images:
        raise RuntimeError("ControlNet 输出为空")
    img = images[-1]
    vr = requests.get(url + "/view", params={"filename": img["filename"], "subfolder": img.get("subfolder", ""), "type": img.get("type", "output")}, timeout=300)
    vr.raise_for_status()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(vr.content)
    return {"provider": "comfyui+controlnet", "path": str(out_path), "seed": seed}


def comfy_available(settings: dict) -> tuple[bool, str]:
    url = (settings["env"].get("comfy_url") or "").rstrip("/")
    if not url:
        return False, "未配置 ComfyUI 地址"
    try:
        requests.get(url + "/system_stats", timeout=3).raise_for_status()
        return True, ""
    except Exception as exc:  # noqa: BLE001
        return False, f"ComfyUI 未响应：{str(exc)[:80]}"


def wait_comfy(settings: dict, timeout: float = 90.0) -> tuple[bool, str]:
    """Poll /system_stats until ComfyUI answers (it takes ~10-40 s to boot)."""
    url = (settings["env"].get("comfy_url") or "").rstrip("/")
    if not url:
        return False, "未配置 ComfyUI 地址"
    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        try:
            requests.get(url + "/system_stats", timeout=2.5).raise_for_status()
            return True, ""
        except Exception as exc:  # noqa: BLE001
            last = str(exc)[:120]
            time.sleep(2)
    return False, last


def clear_queue(settings: dict) -> bool:
    """Drop queued prompts so a stale job cannot paint over the next render."""
    url = (settings["env"].get("comfy_url") or "").rstrip("/")
    if not url:
        return False
    try:
        requests.post(url + "/queue", json={"clear": True}, timeout=10)
        return True
    except Exception:
        return False


def ensure_comfy(settings: dict, log=lambda m: None, timeout: float = 90.0) -> tuple[bool, str]:
    """Reach ComfyUI, starting it from comfy_dir when it is not running.

    comfy_mode picks the policy: on-demand (default) starts it only when an
    image step needs it, always keeps it resident, never refuses to launch it so
    the caller falls back to procedural images.
    """
    ok, why = comfy_available(settings)
    if ok:
        return True, ""
    mode = str((settings.get("env") or {}).get("comfy_mode") or "on-demand").strip().lower()
    if mode == "never":
        log("ComfyUI 未运行，且设置为不自动启动（comfy_mode=never），改用程序化出图")
        return False, "已设置为不自动启动 ComfyUI"
    from .. import config

    launched = config.launch_comfy(settings)
    log("ComfyUI 未运行，" + ("正在启动…" if launched.get("ok") else "启动失败：" + str(launched.get("detail"))))
    if not launched.get("ok"):
        return False, launched.get("detail") or why
    ok, why = wait_comfy(settings, timeout)
    if ok:
        log("ComfyUI 已就绪")
    return ok, why


def comfy_generate(
    settings: dict,
    prompt: str,
    out_path: Path,
    dims: tuple[int, int],
    seed: int,
    step_cfg: dict,
    on_note: Callable[[str], None] | None = None,
) -> dict:
    url = (settings["env"].get("comfy_url") or "").rstrip("/")
    workflow = json.loads(json.dumps(COMFY_WORKFLOW))
    workflow["4"]["inputs"]["ckpt_name"] = step_cfg.get("model") or "sd_xl_base_1.0.safetensors"
    workflow["6"]["inputs"]["text"] = prompt
    workflow["5"]["inputs"]["width"], workflow["5"]["inputs"]["height"] = dims
    workflow["3"]["inputs"].update(
        {
            "seed": int(seed) % (2**32),
            "steps": int(step_cfg.get("steps") or 26),
            "cfg": float(step_cfg.get("cfg") or 7.0),
        }
    )
    client_id = uuid.uuid4().hex
    r = requests.post(url + "/prompt", json={"prompt": workflow, "client_id": client_id}, timeout=90)
    if r.status_code >= 400:
        raise RuntimeError(f"ComfyUI 拒绝任务 {r.status_code}: {r.text[:300]}")
    pid = r.json().get("prompt_id")
    if not pid:
        raise RuntimeError("ComfyUI 未返回 prompt_id")
    deadline = time.time() + 900
    entry = None
    while time.time() < deadline:
        try:
            h = requests.get(url + f"/history/{pid}", timeout=15).json()
        except Exception:
            h = {}
        if pid in h and (h[pid].get("outputs") or h[pid].get("status")):
            entry = h[pid]
            if entry.get("outputs"):
                break
        if on_note and int(time.time()) % 5 == 0:
            on_note("ComfyUI 采样中…")
        time.sleep(1.2)
    if not entry or not entry.get("outputs"):
        raise RuntimeError("ComfyUI 超时未产出图像")
    images = []
    for node in entry["outputs"].values():
        images.extend(node.get("images") or [])
    if not images:
        raise RuntimeError("ComfyUI 输出中没有图像")
    img = images[-1]
    vr = None
    for attempt in range(3):
        try:
            vr = requests.get(
                url + "/view",
                params={"filename": img["filename"], "subfolder": img.get("subfolder", ""), "type": img.get("type", "output")},
                timeout=300,
            )
            vr.raise_for_status()
            break
        except Exception as exc:  # noqa: BLE001
            if attempt == 2:
                raise
            print("view fetch retry:", exc)
            time.sleep(3)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(vr.content)
    return {"provider": "comfyui", "path": str(out_path), "seed": seed, "width": dims[0], "height": dims[1]}


# --------------------------------------------------------------------- openai
def openai_generate(settings: dict, prompt: str, out_path: Path, dims: tuple[int, int], seed: int) -> dict:
    cfg = settings["providers"].get("openai_image", {})
    base = (cfg.get("base_url") or "").rstrip("/")
    key = cfg.get("api_key") or ""
    if not base:
        raise RuntimeError("未配置图像 API 地址")
    size = f"{dims[0]}x{dims[1]}"
    # providers validate sizes; clamp to the closest documented pair
    if size not in {"1024x1024", "1536x1024", "1024x1536", "1792x1024", "1024x1792"}:
        size = "1536x1024" if dims[0] >= dims[1] else "1024x1536"
    body = {"model": cfg.get("model") or "gpt-image-1", "prompt": prompt, "n": 1, "size": size}
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    r = requests.post(base + "/images/generations", json=body, headers=headers, timeout=300)
    if r.status_code >= 400:
        raise RuntimeError(f"图像 API 返回 {r.status_code}: {r.text[:240]}")
    item = (r.json().get("data") or [{}])[0]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if item.get("b64_json"):
        out_path.write_bytes(base64.b64decode(item["b64_json"]))
    elif item.get("url"):
        dl = requests.get(item["url"], timeout=180)
        dl.raise_for_status()
        out_path.write_bytes(dl.content)
    else:
        raise RuntimeError("图像 API 未返回图像数据")
    return {"provider": "openai_image", "path": str(out_path), "seed": seed, "width": dims[0], "height": dims[1]}


# ----------------------------------------------------------------- procedural
def procedural_generate(prompt: str, out_path: Path, dims: tuple[int, int], seed: int, offset: float, palette: list[str]) -> dict:
    art = pngmod.synth_scene_art(
        width=dims[0],
        height=dims[1],
        palette=palette,
        seed=seed,
        style_offset=offset,
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    pngmod.write_png(out_path, art)
    return {"provider": "procedural_image", "path": str(out_path), "seed": seed, "width": dims[0], "height": dims[1]}


def provider_ready(settings: dict, provider: str) -> tuple[bool, str]:
    if provider == "comfyui":
        return comfy_available(settings)
    if provider == "openai_image":
        cfg = settings["providers"].get("openai_image", {})
        if not (cfg.get("base_url") or "").strip():
            return False, "未配置图像 API 地址"
        return True, ""
    return True, ""


def generate(
    settings: dict,
    provider: str,
    step_cfg: dict,
    *,
    prompt: str,
    negative: str,
    dims: tuple[int, int],
    seed: int,
    offset: float,
    palette: list[str],
    out_path: Path,
    on_note: Callable[[str], None] | None = None,
) -> dict:
    provider = provider or "comfyui"
    if provider == "comfyui":
        return comfy_generate(settings, prompt, out_path, dims, seed, step_cfg, on_note)
    if provider == "openai_image":
        return openai_generate(settings, prompt, out_path, dims, seed)
    return procedural_generate(prompt, out_path, dims, seed, offset, palette)


# ---------------------------------------------------------------- img2img + views
def _upload(url: str, path: str, name: str | None = None) -> str:
    with open(path, "rb") as fh:
        requests.post(
            url + "/upload/image",
            files={"image": (name or os.path.basename(path), fh, "image/png")},
            data={"overwrite": "true", "type": "input"},
            timeout=120,
        )
    return name or os.path.basename(path)


def _run_workflow(settings: dict, wf: dict, out_path, timeout: float = 900.0) -> dict:
    url = (settings["env"].get("comfy_url") or "").rstrip("/")
    client_id = uuid.uuid4().hex
    r = requests.post(url + "/prompt", json={"prompt": wf, "client_id": client_id}, timeout=90)
    if r.status_code >= 400:
        raise RuntimeError(f"ComfyUI 拒绝任务 {r.status_code}: {r.text[:220]}")
    pid = r.json().get("prompt_id")
    deadline = time.time() + timeout
    entry = None
    while time.time() < deadline:
        try:
            h = requests.get(url + f"/history/{pid}", timeout=15).json()
        except Exception:
            h = {}
        if pid in h and (h[pid].get("outputs") or h[pid].get("status")):
            entry = h[pid]
            if entry.get("outputs"):
                break
        time.sleep(1.2)
    if not entry or not entry.get("outputs"):
        raise RuntimeError("ComfyUI 生成超时")
    images = []
    for node in entry["outputs"].values():
        images.extend(node.get("images") or [])
    if not images:
        raise RuntimeError("ComfyUI 输出为空")
    img = images[-1]
    vr = requests.get(url + "/view", params={"filename": img["filename"], "subfolder": img.get("subfolder", ""), "type": img.get("type", "output")}, timeout=300)
    vr.raise_for_status()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(vr.content)
    return {"path": str(out_path)}


IMG2IMG_WORKFLOW = {
    "4": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "sd_xl_base_1.0.safetensors"}},
    "10": {"class_type": "LoadImage", "inputs": {"image": "init.png"}},
    "11": {"class_type": "ImageScale", "inputs": {"image": ["10", 0], "upscale_method": "lanczos", "width": 768, "height": 768, "crop": "disabled"}},
    "6": {"class_type": "CLIPTextEncode", "inputs": {"text": "", "clip": ["4", 1]}},
    "7": {"class_type": "CLIPTextEncode", "inputs": {"text": "", "clip": ["4", 1]}},
    "12": {"class_type": "VAEEncode", "inputs": {"pixels": ["11", 0], "vae": ["4", 2]}},
    "15": {"class_type": "ControlNetLoader", "inputs": {"control_net_name": ""}},
    "16": {"class_type": "ControlNetApplyAdvanced", "inputs": {"positive": ["6", 0], "negative": ["7", 0], "control_net": ["15", 0], "image": ["17", 0], "strength": 0.8, "start_percent": 0.0, "end_percent": 0.8}},
    "17": {"class_type": "ImageScale", "inputs": {"image": ["18", 0], "upscale_method": "lanczos", "width": 768, "height": 768, "crop": "center"}},
    "18": {"class_type": "LoadImage", "inputs": {"image": "control.png"}},
    "3": {"class_type": "KSampler", "inputs": {"seed": 0, "steps": 28, "cfg": 6.5, "sampler_name": "dpmpp_2m", "scheduler": "karras", "denoise": 0.65, "model": ["4", 0], "positive": ["6", 0], "negative": ["7", 0], "latent_image": ["12", 0]}},
    "8": {"class_type": "VAEDecode", "inputs": {"samples": ["3", 0], "vae": ["4", 2]}},
    "9": {"class_type": "SaveImage", "inputs": {"images": ["8", 0], "filename_prefix": "sf_view"}},
}


def generate_img2img(settings: dict, step_cfg: dict, init_path: str, prompt: str, negative: str,
                     dims: tuple[int, int], denoise: float, seed: int, out_path,
                     control_path: str | None = None, controlnet: str = "", strength: float = 0.8,
                     steps: int | None = None) -> dict:
    """img2img locked to the chosen reference: keeps composition and palette, so
    every view stays the same object instead of a fresh hallucination."""
    url = (settings["env"].get("comfy_url") or "").rstrip("/")
    wf = json.loads(json.dumps(IMG2IMG_WORKFLOW))
    wf["4"]["inputs"]["ckpt_name"] = step_cfg.get("model") or "sd_xl_base_1.0.safetensors"
    init_name = _upload(url, init_path)
    wf["10"]["inputs"]["image"] = init_name
    wf["11"]["inputs"].update({"width": dims[0], "height": dims[1]})
    wf["6"]["inputs"]["text"] = prompt
    wf["7"]["inputs"]["text"] = negative
    wf["3"]["inputs"].update({
        "seed": int(seed) % (2 ** 32),
        "steps": int(steps or step_cfg.get("steps") or 28),
        "cfg": float(step_cfg.get("cfg") or 6.5),
        "denoise": float(max(0.35, min(0.95, denoise))),
    })
    if control_path and controlnet:
        ctrl_name = _upload(url, control_path)
        wf["18"]["inputs"]["image"] = ctrl_name
        wf["17"]["inputs"].update({"width": dims[0], "height": dims[1]})
        wf["15"]["inputs"]["control_net_name"] = controlnet
        wf["16"]["inputs"]["strength"] = float(strength)
        wf["3"]["inputs"]["positive"] = ["16", 0]
        wf["3"]["inputs"]["negative"] = ["16", 1]
    else:
        for node in ("15", "16", "17", "18"):
            wf.pop(node, None)
    return _run_workflow(settings, wf, out_path)
