"""3D model providers for steps 3 and 4.

    procedural -> Blender builds a shaped mesh locally (always available)
    hunyuan    -> local Hunyuan3D api_server.py (image -> textured mesh)
    trellis    -> ComfyUI 0.41 native TRELLIS.2 (image -> shaped + baked PBR mesh)
    tripo      -> Tripo cloud API v2 (image -> mesh)

Every path ends in the same place: a normalised .glb with a preview render,
produced by the Blender worker, so downstream steps never care who made it.
"""
from __future__ import annotations

import subprocess

import base64
import hashlib
import io
import json
import os
import re
import shutil
import time
import zipfile
from pathlib import Path

import requests

from .. import config, library, png as pngmod, quality
from . import blender as blender_mod
from . import imagegen, resources

PROVIDER_LABELS = {
    "procedural": "本地程序化建模",
    "hunyuan": "Hunyuan3D 本地（仅裸模·纹理已废弃）",
    "tripo": "Tripo 云端",
    "trellis": "TRELLIS.2 本地（ComfyUI 原生 PBR）",
}


def provider_ready(settings: dict, provider: str) -> tuple[bool, str]:
    if provider in ("procedural", "", None):
        return True, ""
    if provider == "hunyuan":
        url = (settings["env"].get("hunyuan_url") or "").rstrip("/")
        if not url:
            return False, "未配置 Hunyuan3D 地址"
        try:
            try:
                r = requests.get(url + "/health", timeout=12)
                if r.status_code == 200:
                    return True, ""
                return False, f"Hunyuan3D 健康检查返回 {r.status_code}"
            except requests.exceptions.Timeout:
                # a busy worker still answers /generate, just slowly
                return True, ""
        except Exception:
            return False, "Hunyuan3D 服务未启动（端口 8081）"
    if provider == "tripo":
        key = (settings["env"].get("tripo_key")
               or (settings.get("providers", {}).get("tripo") or {}).get("api_key") or "").strip()
        if not key:
            return False, "未填写 Tripo API Key"
        return True, ""
    if provider == "trellis":
        return trellis_ready(settings)
    return False, "未知的 3D 生成服务：" + str(provider)


REFERENCE_NEGATIVE = (
    "picture frame, framed painting, poster, wall art, canvas, photo frame, text, letters, watermark, "
    "person, people, hands, multiple objects, collage, landscape painting, background scenery, "
    "flat, low detail, blurry"
)

_ASSET_CACHE: dict[str, tuple[str, str]] = {}


def english_asset(spec: dict, settings: dict | None = None, log=lambda m: None) -> tuple[str, str]:
    """Chinese labels mean nothing to CLIP, and a bare label turns into 'a framed
    picture'. Translate the asset once and cache it."""
    label = str(spec.get("name") or spec.get("label") or "object")
    detail = str(spec.get("detail") or spec.get("prompt") or "")
    # Already pure ASCII English (e.g. from presets or an external multimodal agent): skip LLM
    if label.isascii() and detail.isascii():
        return label, detail
    key = label + "|" + detail
    if key in _ASSET_CACHE:
        return _ASSET_CACHE[key]
    name_en, detail_en = label, detail
    translated = False
    if settings:
        try:
            from .llm import make_client, parse_json

            providers = settings.get("providers") or {}
            if (providers.get("openai_chat") or {}).get("api_key"):
                cfg = {"provider": "openai_chat", "model": (providers.get("openai_chat") or {}).get("model") or ""}
            elif (providers.get("vision") or {}).get("api_key"):
                cfg = {"provider": "vision", "model": (providers.get("vision") or {}).get("model") or ""}
            else:
                cfg = {"provider": "ollama", "model": (providers.get("ollama") or {}).get("model") or ""}
            client = make_client(settings, cfg)
            raw = client.chat(
                "You turn Chinese game-asset descriptions into short English prompts for a 3D asset. "
                'Return JSON only: {"name": "5-10 word English noun phrase", "detail": "one short English sentence of visible features"}',
                f"名称：{label}\n细节：{detail or '（无）'}",
                json_mode=True,
            )
            data = parse_json(raw) if raw else {}
            if isinstance(data, dict) and data.get("name"):
                name_en = str(data.get("name") or label).strip() or label
                detail_en = str(data.get("detail") or detail).strip()
                translated = True
        except Exception as exc:  # noqa: BLE001
            log(f"资产名翻译失败（{str(exc)[:60]}），沿用中文名")
    # Never poison cache with an untranslated Chinese fallback after a transient error
    if translated:
        _ASSET_CACHE[key] = (name_en, detail_en)
    return name_en, detail_en


def reference_prompt(spec: dict, settings: dict | None = None, log=lambda m: None) -> str:
    name_en, detail_en = english_asset(spec, settings, log)
    # Keep natural PBR surface color & materials (never "matte clay render",
    # which strips color before TRELLIS.2/Tripo bakes PBR albedo!)
    return (
        f"a single 3D game asset of {name_en}, {detail_en}, one isolated object standing alone, "
        f"full object in frame, three-quarter view, realistic PBR materials and natural colors, "
        f"plain light grey studio background, soft even lighting, high detail, no frame, no background scene, no text"
    )


def stop_hunyuan(settings: dict, log=lambda m: None) -> None:
    """Free the card for ComfyUI, then verify the driver actually released it."""
    if resources.stop("hunyuan", log):
        log("已停止 Hunyuan3D 服务，显存让给 ComfyUI（下一批会重新拉起）")
    resources.wait_free(6000, timeout=25, log=log)


def ensure_hunyuan(settings: dict, log=lambda m: None) -> bool:
    """Start the local Hunyuan3D api_server when it is not answering. A new
    project should not require the user to launch it by hand."""
    from urllib.parse import urlparse

    env = settings.get("env") or {}
    url = (env.get("hunyuan_url") or "http://127.0.0.1:8081").rstrip("/")
    address = urlparse(url)
    if address.hostname not in ("localhost", "127.0.0.1"):
        return False
    root = (env.get("hunyuan_dir") or "").strip()
    if not root:
        return False
    base = Path(root)
    script = base / "Hunyuan3D-2.1" / "api_server.py"
    python = base / "python_standalone" / "python.exe"
    if not script.is_file() or not python.is_file():
        log("Hunyuan3D 目录里找不到 api_server.py / python.exe")
        return False
    child_env = dict(os.environ)
    child_env.update(
        {
            "HF_HOME": str(base / "hf_home"),
            "HF_HUB_CACHE": str(base / "HuggingFaceHub"),
            "HY3DGEN_MODELS": str(base / "HuggingFaceHub"),
            "HF_HUB_DISABLE_XET": "1",
            "U2NET_HOME": str(base / "gradio_cache" / "u2net"),
        }
    )
    try:
        with resources.launch_lock():
            if not resources.managed_pid("hunyuan") and not resources._pids("hunyuan"):
                log("Hunyuan3D 未启动，正在自动拉起（加载权重约 40-90 秒）…")
                proc = subprocess.Popen(
                    [str(python), "-s", str(script), "--host", "127.0.0.1", "--port", str(address.port or 8081),
                     "--model_path", "tencent/Hunyuan3D-2.1", "--subfolder", "hunyuan3d-dit-v2-1",
                     "--low_vram_mode"],
                    cwd=str(base / "Hunyuan3D-2.1"),
                    env=child_env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0),
                )
                resources.register("hunyuan", proc)
            else:
                log("已有 Hunyuan3D 进程，等待就绪")
    except Exception as exc:  # noqa: BLE001
        log(f"拉起 Hunyuan3D 失败：{str(exc)[:120]}")
        return False
    deadline = time.time() + 180
    while time.time() < deadline:
        try:
            if requests.get(url + "/health", timeout=5).status_code == 200:
                log("Hunyuan3D 已就绪")
                return True
        except Exception:
            pass
        time.sleep(4)
    log("Hunyuan3D 启动超时（可能还在加载权重）")
    return False


def free_comfy(settings: dict, log=lambda m: None) -> None:
    """Unload ComfyUI models so image-to-3D gets the whole 8 GB.

    The URL key used to be read as "comfyui_url", which nothing ever writes, so
    a custom port silently released nothing.
    """
    if not resources.managed_pid("comfy"):
        return
    env = settings.get("env") or {}
    base = (env.get("comfy_url") or env.get("comfyui_url") or "http://127.0.0.1:8188").rstrip("/")
    try:
        requests.post(base + "/free", json={"unload_models": True, "free_memory": True}, timeout=30)
        log("已释放 ComfyUI 显存，交给 3D 生成")
    except Exception:
        pass
    resources.wait_free(6000, timeout=25, log=log)


def _prompt_key(spec: dict) -> str:
    fields = ("name", "label", "detail", "prompt", "palette", "material")
    payload = {k: spec.get(k) or None for k in fields}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def reference_cached(spec: dict, path: Path) -> bool:
    """An object ID may be reused for a completely different prompt."""
    try:
        return (path.is_file() and path.stat().st_size > 0
                and path.with_suffix(".prompt").read_text(encoding="utf-8") == _prompt_key(spec))
    except OSError:
        return False


def generate_reference(settings: dict, spec: dict, out_path: Path, log=lambda m: None,
                       force: bool = False) -> dict:
    """Render an isolated object reference image so image-to-3D has something to chew on."""
    out_path = Path(out_path)
    if not force and reference_cached(spec, out_path):
        return {"provider": "cached", "path": str(out_path)}
    provider = ""
    ok, _why = imagegen.comfy_available(settings)
    if ok:
        provider = "comfyui"
    else:
        # Try bringing ComfyUI up on-demand, or fall back to configured OpenAI image API.
        # Never feed synthetic procedural noise gradients to a 3D AI generator!
        ok_boot, _ = imagegen.ensure_comfy(settings, log=log, timeout=600)
        if ok_boot:
            provider = "comfyui"
        else:
            oi_ok, _ = imagegen.provider_ready(settings, "openai_image")
            if oi_ok and (settings.get("providers", {}).get("openai_image") or {}).get("api_key"):
                provider = "openai_image"
    if not provider:
        return {"provider": "none", "path": "", "error": "没有可用的参考图生成服务（ComfyUI/图像 API 不可用）"}
    step_cfg = {
        "model": settings["providers"].get("comfyui", {}).get("checkpoint") or "sd_xl_base_1.0.safetensors",
        "steps": 22,
        "cfg": 6.0,
    }
    prompt = reference_prompt(spec, settings, log)
    seed = pngmod.seed_of(spec.get("id"), spec.get("name") or spec.get("label")) % (2**31)
    for attempt in range(2):
        try:
            result = imagegen.generate(
                settings,
                provider,
                step_cfg,
                prompt=prompt,
                negative=REFERENCE_NEGATIVE,
                dims=(768, 768),
                seed=seed + attempt,
                offset=0.0,
                palette=[c for c in (spec.get("palette") or [])],
                out_path=out_path,
                on_note=log,
            )
        except Exception as exc:  # noqa: BLE001
            if attempt == 0:
                log(f"参考图生成失败，重试一次：{str(exc)[:100]}")
                continue
            log(f"参考图仍然失败：{str(exc)[:120]}")
            return {"provider": "none", "path": "", "error": str(exc)[:200]}
        if result.get("path") and out_path.is_file():
            out_path.with_suffix(".prompt").write_text(_prompt_key(spec), encoding="utf-8")
        result["prompt"] = prompt
        return result


def prepare_references(settings: dict, specs: list[dict], refs_dir: Path, log=lambda m: None,
                       keep_comfy: bool = False) -> dict:
    """Batch the *image* half of image-to-3D, before any 3D model is loaded.

    On an 8 GB card ComfyUI and Hunyuan3D cannot be resident together, so
    alternating them per object costs a 1-3 minute reload every single time and
    usually ends in OOM. This runs every reference image while ComfyUI owns the
    card; the caller then hands the whole card to the 3D generator.
    """
    refs_dir.mkdir(parents=True, exist_ok=True)
    todo = []
    for spec in specs:
        oid = str(spec.get("id") or "obj")
        target = refs_dir / f"{oid}_ref.png"
        if not reference_cached(spec, target):
            todo.append((spec, target))
    if not todo:
        return {"total": len(specs), "generated": 0, "cached": len(specs), "failed": []}
    resources.bring(settings, "comfy", log)
    ok, why = imagegen.ensure_comfy(settings, log)
    if not ok:
        log(f"ComfyUI 不可用（{why}），参考图阶段跳过")
        return {"total": len(specs), "generated": 0, "cached": len(specs) - len(todo), "failed": [s.get("id") for s, _ in todo]}
    imagegen.wait_comfy(settings, timeout=1200)
    made, failed = 0, []
    for spec, target in todo:
        try:
            res = generate_reference(settings, {**spec, "palette": spec.get("palette") or []}, target, log=log)
            if res.get("path"):
                made += 1
            else:
                failed.append(spec.get("id"))
        except Exception as exc:  # noqa: BLE001
            log(f"{spec.get('label') or spec.get('id')} 参考图失败：{str(exc)[:90]}")
            failed.append(spec.get("id"))
    if not keep_comfy:
        free_comfy(settings, log)
    return {"total": len(specs), "generated": made, "cached": len(specs) - len(todo), "failed": failed}


MATTE_PY = os.environ.get("SF_MATTE_PY") or r"D:\aimodel\Hunyuan3D2\Hunyuan3D2_WinPortable\python_standalone\python.exe"
MATTE_SCRIPT = Path(__file__).resolve().parents[1] / "blender_scripts" / "matte_ref.py"
U2NET_HOME = os.environ.get("U2NET_HOME") or r"D:\aimodel\Hunyuan3D2\Hunyuan3D2_WinPortable\gradio_cache\u2net"


def _matte_in_place(path: Path) -> bool:
    """Cut the subject out of the photo; a raw crop still contains trees, ground
    and sky, and the 3D model happily reconstructs all of it."""
    try:
        if not Path(MATTE_PY).is_file() or not MATTE_SCRIPT.is_file():
            return False
        env = os.environ.copy()
        env.setdefault("U2NET_HOME", U2NET_HOME)
        proc = subprocess.run(
            [MATTE_PY, str(MATTE_SCRIPT), str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240, env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
        for line in (proc.stdout or "").splitlines():
            if line.startswith("MATTE_B64:"):
                import base64 as _b64

                raw = _b64.b64decode(line[len("MATTE_B64:"):])
                if len(raw) > 4096:
                    path.write_bytes(raw)
                    return True
        print("matte failed:", (proc.stdout or "")[-200:], (proc.stderr or "")[-300:])
        return False
    except Exception as exc:  # noqa: BLE001
        print("matte failed:", exc)
        return False


def crop_reference(image_path: str, box, out_path: Path, size: int = 768) -> dict:
    """Cut the object straight out of the hero frame and pad it into a square
    white canvas. The 3D worker removes the remaining background itself."""
    try:
        from PIL import Image

        x0, y0, x1, y1 = [int(v) for v in box]
        img = Image.open(image_path).convert("RGB")
        x0 = max(0, min(img.width - 8, x0))
        x1 = max(x0 + 8, min(img.width, x1))
        y0 = max(0, min(img.height - 8, y0))
        y1 = max(y0 + 8, min(img.height, y1))
        crop = img.crop((x0, y0, x1, y1))
        side = max(crop.width, crop.height)
        # pad, never stretch: squashing the aspect ratio alone wrecks the geometry
        canvas = Image.new("RGB", (side, side), (255, 255, 255))
        canvas.paste(crop, ((side - crop.width) // 2, (side - crop.height) // 2))
        canvas = canvas.resize((size, size), Image.LANCZOS)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        canvas.save(out_path, "PNG")
        matted = _matte_in_place(out_path)
        return {"path": str(out_path), "box": [x0, y0, x1, y1],
                "src": f"{x1 - x0}x{y1 - y0}", "matted": matted}
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"裁剪参考图失败：{str(exc)[:120]}")


def _glb_has_texture(path: Path) -> bool:
    """True when the returned GLB carries an image texture, not just a colour."""
    try:
        data = Path(path).read_bytes()
        if data[:4] != b"glTF":
            return False
        import struct

        offset = 12
        total = struct.unpack("<I", data[8:12])[0]
        while offset < total:
            length, kind = struct.unpack("<II", data[offset:offset + 8])
            offset += 8
            if kind == 0x4E4F534A:
                doc = json.loads(data[offset:offset + length])
                if doc.get("images"):
                    return True
                for mat in doc.get("materials") or []:
                    pbr = mat.get("pbrMetallicRoughness") or {}
                    if pbr.get("baseColorTexture"):
                        return True
                return False
            offset += length
    except Exception:  # noqa: BLE001
        return False
    return False


def _reference_tint(path: str) -> list[float] | None:
    """Average colour of the subject, used when a generated mesh has no texture.

    A flat grey crate next to a photographed wooden crate is worse than a crate
    tinted to the reference's own wood tone; the tint keeps identity without
    smearing a three-quarter photo across every face.
    """
    try:
        from PIL import Image

        img = Image.open(path).convert("RGBA")
        img.thumbnail((96, 96))
        acc = [0.0, 0.0, 0.0]
        count = 0
        for r, g, b, a in img.getdata():
            if a < 40:
                continue
            if r > 245 and g > 245 and b > 245:
                continue
            acc[0] += r
            acc[1] += g
            acc[2] += b
            count += 1
        if count < 20:
            return None
        return [round((acc[i] / count) / 255.0, 3) for i in range(3)]
    except Exception:  # noqa: BLE001
        return None


def hunyuan_paint_capability(settings: dict) -> tuple[bool, str]:
    """Can the local Hunyuan3D PBR paint stage actually run on this machine?

    Measured 2026-11-27 (RTX 4060 Laptop / 8 GB): a textured request took 651 s
    and the worker then fell back to a bare mesh -- the paint pipeline could not
    be built. That stage needs three extra model sets (hunyuan3d-paintpbr-v2-1,
    facebook/dinov2-giant, SD-2.1) and ~21 GB VRAM, while shape generation alone
    had already taken 7.8 of the 8 GB. The HF repo revision lookup also fails
    behind this network (proxy 502 on huggingface.co). Asking again just burns
    eleven minutes, so check first and degrade deterministically.
    """
    env = settings.get("env") or {}
    root = str(env.get("hunyuan_dir") or "").strip()
    if not root:
        return False, "未配置 Hunyuan3D 便携版目录"
    hub = Path(root) / "HuggingFaceHub" / "models--tencent--Hunyuan3D-2.1"
    weight_bytes = 0
    incomplete = 0
    if hub.is_dir():
        for path in hub.rglob("*"):
            if not path.is_file():
                continue
            name = path.name.lower()
            if name.endswith(".incomplete"):
                incomplete += 1
            elif ("paintpbr" in str(path).lower()
                  and name.endswith((".safetensors", ".bin", ".ckpt", ".pth"))):
                weight_bytes += path.stat().st_size
    if weight_bytes < 200 * 1024 * 1024:
        return False, (f"paint 权重未下载完（本地 {weight_bytes / 1048576:.0f} MB，"
                       f"{incomplete} 个 .incomplete 残片）；另需 dinov2-giant / SD-2.1 权重")
    v = resources.vram()
    if v and v["total_mib"] < 16000:
        return False, (f"显存 {v['total_mib'] // 1024} GB，paint 阶段约需 21 GB "
                       "（shape 阶段已占用 7.8 GB）")
    return True, ""


def _hunyuan_generate(settings: dict, ref_path: str, spec: dict, out_path: Path, log,
                      overrides: dict | None = None) -> dict:
    env = settings.get("env") or {}
    # step-level parameters (octree, steps, faces…) must win over the provider
    # defaults, otherwise a slow step 3 cannot be tuned per run
    cfg = {**(settings["providers"].get("hunyuan") or {}),
           **{k: v for k, v in (overrides or {}).items() if v not in (None, "")}}
    url = (env.get("hunyuan_url") or "http://127.0.0.1:8081").rstrip("/")
    # Texturing is opt-in. On an 8 GB card it is known to be impossible, so a
    # capability check runs before the request: skip the 11-minute no-op and
    # fall back to reference-tinted PBR instead of smearing a photo over a mesh.
    requested_texture = bool(cfg.get("texture"))
    want_texture = requested_texture
    paint_reason = ""
    if want_texture:
        capable, paint_reason = hunyuan_paint_capability(settings)
        if not capable:
            want_texture = False
            log("已跳过 Hunyuan3D PBR 纹理：" + paint_reason
                + "；改用参考色 + 程序化 PBR 材质（避免约 11 分钟空等）")
        else:
            paint_reason = ""
    with open(ref_path, "rb") as fh:
        payload = {
            "image": base64.b64encode(fh.read()).decode(),
            "remove_background": True,
            "texture": want_texture,
            "face_count": int(spec.get("faces") or cfg.get("faces") or 30000),
            "seed": int(spec["seed"]) if spec.get("seed") is not None else pngmod.seed_of(spec.get("id"), "hy") % (2**31 - 1),
            "num_inference_steps": int(cfg.get("steps") or 6),
            "guidance_scale": float(cfg.get("guidance") or 5.0),
            "octree_resolution": int(cfg.get("octree") or 192),
            "num_chunks": int(cfg.get("chunks") or 8000),
        }

    log(f"Hunyuan3D 生成中（{payload['num_inference_steps']} 步 / octree {payload['octree_resolution']}"
        f"{' / 纹理' if want_texture else ''}）…")
    r = requests.post(url + "/generate", json=payload, timeout=1800 if want_texture else 1200)
    if r.status_code >= 400:
        raise RuntimeError(f"Hunyuan3D 返回 {r.status_code}: {r.text[:200]}")
    data = r.content
    if data[:4] != b"glTF":
        raise RuntimeError("Hunyuan3D 返回的不是 glb：" + data[:120].decode("utf-8", "ignore"))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(data)
    textured = _glb_has_texture(out_path)
    if want_texture and not textured:
        log("Hunyuan3D 仍未生成纹理（服务回退到裸网格），改用参考色 + PBR 材质")
    return {"ok": True, "path": str(out_path), "provider": "hunyuan",
            "textured": textured, "texture_requested": requested_texture,
            "texture_blocked": paint_reason}


def _tripo_generate(settings: dict, ref_path: str, spec: dict, out_path: Path, log) -> dict:
    from ..providers.llm import LLMError  # local import keeps module graph small

    tripo_cfg = settings.get("providers", {}).get("tripo") or {}
    key = (settings["env"].get("tripo_key") or tripo_cfg.get("api_key") or "").strip()
    base = (tripo_cfg.get("base_url") or "https://api.tripo3d.ai/v2/openapi").rstrip("/")
    headers = {"Authorization": "Bearer " + key}
    ext = Path(ref_path).suffix.lstrip(".").lower() or "png"
    mime = "image/jpeg" if ext in ("jpg", "jpeg") else f"image/{ext}"
    log("Tripo: 上传参考图…")
    with open(ref_path, "rb") as fh:
        up = requests.post(base + "/upload", headers=headers, files={"file": (os.path.basename(ref_path), fh, mime)}, timeout=180)
    if up.status_code >= 400:
        raise LLMError(f"Tripo 上传失败 {up.status_code}: {up.text[:200]}")
    token = (up.json().get("data") or {}).get("image_token")
    if not token:
        raise LLMError("Tripo 未返回 image_token")
    log("Tripo: 创建图生模型任务…")
    task_body: dict = {
        "type": "image_to_model",
        "file": {"type": "jpg" if ext == "jpeg" else ext, "file_token": token},
        "pbr": True,
    }
    if tripo_cfg.get("model_version"):
        task_body["model_version"] = str(tripo_cfg["model_version"])
    if spec.get("seed") is not None:
        task_body["model_seed"] = int(spec["seed"])
    if spec.get("faces"):
        task_body["face_limit"] = int(spec["faces"])
    task = requests.post(
        base + "/task",
        headers={**headers, "Content-Type": "application/json"},
        json=task_body,
        timeout=120,
    )
    if task.status_code >= 400:
        raise LLMError(f"Tripo 建任务失败 {task.status_code}: {task.text[:200]}")
    tid = (task.json().get("data") or {}).get("task_id")
    if not tid:
        raise LLMError("Tripo 未返回 task_id")
    deadline = time.time() + 900
    poll_errors = 0
    while time.time() < deadline:
        try:
            resp = requests.get(base + f"/task/{tid}", headers=headers, timeout=60)
            resp.raise_for_status()
            st = resp.json()
            poll_errors = 0
        except Exception as exc:  # noqa: BLE001
            poll_errors += 1
            if poll_errors >= 5:
                raise LLMError(f"Tripo 轮询中断：{str(exc)[:160]}")
            time.sleep(4)
            continue
        data = st.get("data") or {}
        status = (data.get("status") or "").lower()
        if status in ("success", "succeeded"):
            output = data.get("output") or {}
            url = output.get("pbr_model") or output.get("model")
            if not url:
                raise LLMError("Tripo 成功但未返回模型地址")
            dl = requests.get(url, timeout=300)
            dl.raise_for_status()
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(dl.content)
            return {"ok": True, "path": str(out_path), "provider": "tripo", "task": tid,
                    "textured": _glb_has_texture(out_path)}
        if status in ("failed", "cancelled", "banned", "expired"):
            raise LLMError("Tripo 任务失败：" + json.dumps(data)[:200])
        log(f"Tripo 生成中… {data.get('progress', 0)}%")
        time.sleep(4)
    raise LLMError("Tripo 任务超时")


# ComfyUI 0.41 ships a dependency-free PyTorch implementation of TRELLIS.2.
# These are the five repackaged weights the native image2model workflow needs;
# the int8 diffusion model keeps the 8 GB card within budget.
TRELLIS_WEIGHTS = {
    "diffusion_models/trellis_2_int8_convrot.safetensors": 5253048192,
    "clip_vision/dino_v3_L_naf_fp32.safetensors": 1215214176,
    "vae/trellis_2_shape_vae_bf16.safetensors": 1095844024,
    "vae/trellis_2_texture_vae_bf16.safetensors": 948461364,
    "background_removal/birefnet.safetensors": 444473596,
}


_OBJ_INFO_CACHE: dict[str, tuple[float, dict]] = {}


def trellis_installed(settings: dict) -> tuple[bool, str]:
    """Check on-disk prerequisites without starting ComfyUI."""
    env = settings.get("env") or {}
    comfy_dir = str(env.get("comfy_dir") or "").strip()
    root = Path(comfy_dir) if comfy_dir else None
    if not root or not root.is_dir():
        return False, "未配置 ComfyUI 目录"
    missing = []
    for rel, size in TRELLIS_WEIGHTS.items():
        p = root / "models" / rel
        if not p.is_file() or (size and p.stat().st_size < size * 0.98):
            missing.append(Path(rel).name)
    if missing:
        return False, "缺少 TRELLIS.2 权重：" + ", ".join(missing[:3])
    tpl = _trellis_template(settings)
    if not tpl.is_file():
        return False, "缺少工作流模板 " + tpl.name
    return True, ""


def trellis_ready(settings: dict) -> tuple[bool, str]:
    """ComfyUI online plus all five native TRELLIS.2 weights present."""
    installed, reason = trellis_installed(settings)
    if not installed:
        return False, reason
    env = settings.get("env") or {}
    url = (env.get("comfy_url") or "http://127.0.0.1:8188").rstrip("/")
    try:
        r = requests.get(url + "/system_stats", timeout=6)
        if r.status_code != 200:
            return False, f"ComfyUI 返回 {r.status_code}"
    except Exception:  # noqa: BLE001
        return False, "ComfyUI 未启动（端口 8188）"
    return True, ""


def _trellis_template(settings: dict) -> Path:
    name = str((settings.get("providers", {}).get("trellis") or {}).get("template")
               or "trellis2_image2model.json")
    return Path(__file__).resolve().parents[1] / "templates" / name


def _trellis_generate(settings: dict, ref_path: str, spec: dict, out_path: Path, log,
                      overrides: dict | None = None) -> dict:
    """Run ComfyUI's native TRELLIS.2 workflow and return a textured GLB.

    Unlike Hunyuan3D 2.1's paint stage (21 GB VRAM, missing weights, blocked
    HF), this is a single ComfyUI service: shape + PBR texture are baked by the
    same model, so there is no "photo smeared onto the wrong geometry" problem.
    The 8 GB tuning is applied as node overrides on the official template.
    """
    from .comfyui_workflow import ui_workflow_to_prompt

    env = settings.get("env") or {}
    cfg = {**(settings.get("providers", {}).get("trellis") or {}),
           **{k: v for k, v in (overrides or {}).items() if v not in (None, "")}}
    url = (env.get("comfy_url") or "http://127.0.0.1:8188").rstrip("/")
    root = Path(str(env.get("comfy_dir") or ""))
    ok, why = trellis_ready(settings)
    if not ok:
        raise RuntimeError("TRELLIS.2 不可用：" + why)

    import uuid as _uuid
    oid = re.sub(r"[^A-Za-z0-9_]", "", str(spec.get("id") or "asset"))[:24] or "asset"
    stamp = f"{int(time.time())}_{_uuid.uuid4().hex[:6]}"
    image_name = f"sf_t2_{oid}_{stamp}.png"
    input_dir = root / "input"
    input_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ref_path, input_dir / image_name)

    stem = f"sf_t2_{oid}_{stamp}"
    prefix = "3d/" + stem
    crop = int(cfg.get("crop") or 512)
    preview = int(cfg.get("preview") or 512)
    ui = json.loads(_trellis_template(settings).read_text(encoding="utf-8"))
    node_ids = {str(n.get("id")) for n in ui.get("nodes", [])}
    target_faces = int((overrides or {}).get("faces") or spec.get("faces") or cfg.get("faces") or 80000)
    tune = {
        # Prefer class_type keys: they survive a ComfyUI template node-id
        # reshuffle. PrimitiveInt appears twice in the template, so that one
        # has to stay pinned to its id.
        "LoadImage": {"image": image_name},
        "ImageCropToMask": {"width": crop, "height": crop},
        "Trellis2UpsampleStage": {"target_resolution": max(512, int(cfg.get("target_resolution") or 1024))},
        "288": {"value": max(64, int(cfg.get("atlas") or 1024))},
        "RemeshMesh": {"resolution": max(32, int(cfg.get("remesh") or 256)),
                       "precluster_max_verts": 2000000},
        "DecimateMesh": {"target_face_count": max(1000, target_faces)},
        "BakeNormalMapFromMesh": {"resolution": max(64, int(cfg.get("normal_map") or 1024))},
        "BakeAmbientOcclusion": {"resolution": max(64, int(cfg.get("ao") or 512)), "samples": 32},
        "Save3DAdvanced": {"filename_prefix": prefix, "width": preview, "height": preview},
    }
    # Forward retry seed into TRELLIS.2's Int: Seed node (429) when present
    if spec.get("seed") is not None and "429" in node_ids:
        tune["429"] = {"value": int(spec["seed"]) % (2**31 - 1)}
    cached_oi = _OBJ_INFO_CACHE.get(url)
    if cached_oi and (time.time() - cached_oi[0]) < 300:
        object_info = cached_oi[1]
    else:
        object_info = requests.get(url + "/object_info", timeout=90).json()
        _OBJ_INFO_CACHE[url] = (time.time(), object_info)
    prompt = ui_workflow_to_prompt(ui, object_info, tune, strict_overrides=True)

    log("TRELLIS.2 生成中（4 次采样 + 网格烘焙，8 GB 卡约 5-20 分钟）…")
    r = requests.post(url + "/prompt", json={"prompt": prompt}, timeout=90)
    if r.status_code != 200:
        raise RuntimeError(f"ComfyUI 拒绝工作流：{r.status_code} {r.text[:300]}")
    pid = (r.json() or {}).get("prompt_id")
    if not pid:
        raise RuntimeError("ComfyUI 未返回 prompt_id")

    deadline = time.time() + int(cfg.get("timeout") or 14400)
    errors: list[str] = []
    conn_errors = 0
    while time.time() < deadline:
        time.sleep(8)
        try:
            resp = requests.get(url + "/history/" + pid, timeout=30)
            resp.raise_for_status()
            rec = (resp.json() or {}).get(pid) or {}
            conn_errors = 0
        except Exception as exc:  # noqa: BLE001
            conn_errors += 1
            if conn_errors >= 8:
                raise RuntimeError(f"TRELLIS.2 轮询中断（ComfyUI 可能已崩溃）：{str(exc)[:140]}")
            continue
        status = rec.get("status") or {}
        for msg in status.get("messages") or []:
            if msg[0] in ("execution_error", "execution_interrupted"):
                errors.append(json.dumps(msg[1], ensure_ascii=False)[:400])
        if status.get("completed") or status.get("status_str") in ("error", "success"):
            break
    else:
        raise RuntimeError("TRELLIS.2 生成超时")

    output_dir = root / "output" / "3d"
    glbs = sorted(output_dir.glob(stem + "*.glb"),
                  key=lambda p: p.stat().st_mtime, reverse=True) if output_dir.is_dir() else []
    if errors:
        raise RuntimeError("TRELLIS.2 执行失败：" + " | ".join(errors[:2]))
    if not glbs:
        raise RuntimeError("TRELLIS.2 没有导出 GLB（查看 ComfyUI 日志）")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(glbs[0], out_path)
    try:
        (input_dir / image_name).unlink()
    except Exception:  # noqa: BLE001
        pass
    textured = _glb_has_texture(out_path)
    if not textured:
        log("TRELLIS.2 导出的 GLB 未带贴图，下游会用参考色 PBR 补色")
    return {"ok": True, "path": str(out_path), "provider": "trellis",
            "textured": textured, "source_glb": str(glbs[0])}


def build_procedural(settings: dict, spec: dict, kind: str, out_dir: Path, texture_dir: str,
                     preview_path: Path, log=lambda m: None) -> dict:
    spec_file = out_dir / f"{spec.get('id')}_spec.json"
    spec_file.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    args = {
        "spec": str(spec_file),
        "out-dir": str(out_dir),
        "textures": texture_dir or "",
        "preview": str(preview_path),
    }
    result = blender_mod.run(settings, "part" if kind == "part" else "model", args, timeout=420, log=log)
    result["spec_file"] = str(spec_file)
    return result


def is_flat_asset(spec: dict) -> bool:
    """Judge proportions, not world units. A 10 cm figurine is still solid."""
    return spec.get("prim") == "plane" or bool(quality.shape_report(spec.get("size")).get("thin"))


def asset_key(settings: dict, used: str, spec: dict, kind: str, faces: int, use_texture: bool,
              use_pipeline: bool, overrides: dict | None = None, use_library: bool = True,
              ref_image: str | None = None) -> str:
    """Shared by reference batching and final generation, before touching GPU services."""
    if used in ("hunyuan", "tripo", "trellis"):
        explicit = str(ref_image or spec.get("ref_image") or "").strip()
        if explicit and (not Path(explicit).is_file() or not Path(explicit).stat().st_size):
            raise ValueError(f"指定参考图不存在或为空：{explicit}")
        if not use_library or not library.enabled(settings):
            return ""
        cfg = {**(settings.get("providers", {}).get(used) or {}), **(overrides or {})}
        keys = {
            "trellis": ("template", "crop", "target_resolution", "atlas", "remesh", "normal_map", "ao"),
            "hunyuan": ("steps", "octree", "chunks", "guidance", "texture", "texture_mode"),
            "tripo": ("model_version",),
        }[used]
        options = {
            "provider": used, "faces": int((overrides or {}).get("faces") or faces),
            "use_texture": bool(use_texture), "use_pipeline": bool(use_pipeline and used != "trellis"),
            "tuning": {k: cfg.get(k) for k in keys},
            "prompt_key": _prompt_key(spec), "seed": spec.get("seed"),
            "exact_size": [float(v) for v in (spec.get("size") or [])],
        }
        if explicit:
            digest = hashlib.sha256()
            with Path(explicit).open("rb") as fh:
                for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                    digest.update(chunk)
            options["reference"] = digest.hexdigest()
        fingerprint = library.fingerprint(kind, spec, options)
        return fingerprint
    return ""


def needs_generation(settings: dict, provider: str, spec: dict, kind: str, **options) -> bool:
    """Skip preheating, reference generation and service switches for cache hits."""
    if provider not in ("hunyuan", "tripo", "trellis") or is_flat_asset(spec):
        return False
    key = asset_key(settings, provider, spec, kind, **options)
    if key and library.lookup(settings, kind, key):
        return False
    if provider == "trellis":
        return trellis_installed(settings)[0]
    if provider == "tripo":
        return provider_ready(settings, provider)[0]
    return True


def generate(
    settings: dict,
    provider: str,
    spec: dict,
    kind: str,
    out_dir: Path,
    texture_dir: str,
    faces: int,
    use_texture: bool,
    use_pipeline: bool,
    log=lambda m: None,
    overrides: dict | None = None,
    use_library: bool = True,
    strict: bool | None = None,
    ref_image: str | None = None,
) -> dict:
    """Produce <id>.glb + <id>.png inside out_dir. Falls back to procedural.

    ``strict`` (or ``overrides["strict_assets"]``) turns the two silent
    downgrades below into hard errors: a scene must never be shipped with a
    cone where the brief asked for a chalet.  The caller decides how to
    recover; this function will not pretend the asset was built.
    """
    provider = provider or "procedural"
    if strict is None:
        strict = bool((overrides or {}).get("strict_assets"))
    else:
        strict = bool(strict) or bool((overrides or {}).get("strict_assets"))
    out_dir.mkdir(parents=True, exist_ok=True)
    oid = spec.get("id") or "obj"
    preview_path = out_dir / f"{oid}.jpg"
    raw_dir = out_dir.parent / "temp"
    raw_dir.mkdir(parents=True, exist_ok=True)
    notes: list[str] = []
    used = provider

    def give_up(reason: str) -> None:
        """Downgrade to procedural, or refuse to if the caller demanded strict."""
        if strict:
            raise RuntimeError(reason + "；严格模式已阻止写入程序化占位模型")
        notes.append(reason + "，已回退本地程序化建模")

    # flat or paper-thin things (roads, signs, decals) come out as broken slabs
    if used in ("hunyuan", "tripo", "trellis") and is_flat_asset(spec):
        give_up(f"{PROVIDER_LABELS.get(used, used)} 不适合平面/薄片")
        used = "procedural"

    # ---- asset library: never pay the GPU twice for the same asset spec -----
    spec = {**spec, "faces": int((overrides or {}).get("faces") or faces)}
    fingerprint = asset_key(settings, used, spec, kind, faces, use_texture, use_pipeline,
                            overrides, use_library, ref_image)
    if fingerprint:
        adopted = library.adopt(settings, kind, fingerprint, out_dir / f"{oid}.glb", preview_path)
        if adopted:
            meta = adopted.get("meta") or {}
            log(f"{spec.get('label') or oid}：资产库命中（{meta.get('label') or fingerprint[:8]}），跳过 3D 生成")
            return {
                "ok": True,
                "provider": "library",
                "source": meta.get("provider"),
                "glb": str(out_dir / f"{oid}.glb"),
                "preview": str(preview_path) if adopted.get("preview") and preview_path.is_file() else "",
                "faces": meta.get("faces"),
                "verts": meta.get("verts"),
                "dims": meta.get("dims"),
                "fingerprint": fingerprint,
                "notes": [f"复用资产库（原生成器 {meta.get('provider') or '未知'}）"],
            }

    if used != "procedural":
        ready, why = provider_ready(settings, used)
        if not ready and used == "hunyuan":
            ensure_hunyuan(settings, log)
            ready, why = provider_ready(settings, used)
        if not ready and used == "trellis" and trellis_installed(settings)[0]:
            # A cold boot can take several minutes. Missing weights cannot be fixed by booting.
            imagegen.ensure_comfy(settings, log, timeout=1800)
            ready, why = provider_ready(settings, used)
        if not ready:
            give_up(f"{PROVIDER_LABELS.get(used, used)} 不可用（{why}）")
            used = "procedural"

    raw_mesh = ""
    textured = False
    ref: dict = {}
    if used in ("hunyuan", "tripo", "trellis"):
        explicit_ref = str(ref_image or spec.get("ref_image") or "").strip()
        if explicit_ref:
            ref = {"provider": "cached", "path": explicit_ref}
        else:
            ref_dir = out_dir.parent / "refs"
            ref_dir.mkdir(parents=True, exist_ok=True)
            ref = generate_reference(settings, {**spec, "palette": spec.get("palette") or []},
                                     ref_dir / f"{oid}_ref.png", log=log)
        # Hunyuan3D is a SEPARATE process that needs the whole 8 GB, so the
        # SDXL reference model must be unloaded first. TRELLIS.2 runs INSIDE
        # ComfyUI: unloading its models here would just force a 9 GB reload,
        # and wait_free(6000) assumes a different process owns the VRAM.
        if ref.get("provider") != "cached" and used == "hunyuan":
            free_comfy(settings, log)
        if not ref.get("path"):
            give_up("参考图生成失败")
            used = "procedural"
        else:
            try:
                if used == "hunyuan":
                    res = _hunyuan_generate(settings, ref["path"], spec, raw_dir / f"{oid}_raw.glb", log, overrides)
                elif used == "trellis":
                    res = _trellis_generate(settings, ref["path"], spec, raw_dir / f"{oid}_raw.glb", log, overrides)
                else:
                    res = _tripo_generate(settings, ref["path"], spec, raw_dir / f"{oid}_raw.glb", log)
                raw_mesh = res["path"]
                textured = bool(res.get("textured"))
                if res.get("texture_blocked"):
                    notes.append("本机不满足 PBR 纹理条件（" + str(res["texture_blocked"])[:72]
                                 + "），已跳过纹理阶段并用参考色补色")
                elif res.get("texture_requested") and not textured:
                    notes.append("3D 服务返回了无纹理网格，已用参考色 + PBR 材质补色（没有做正面投影）")
            except Exception as exc:  # noqa: BLE001
                give_up(f"{PROVIDER_LABELS.get(used, used)} 生成失败（{str(exc)[:110]}）")
                used = "procedural"

    if raw_mesh:
        processed = raw_mesh
        # TRELLIS.2 already produced clean UVs and baked PBR maps; a retopo
        # pass would throw those away, so keep the mesh exactly as exported.
        if use_pipeline and used != "trellis":
            out = raw_dir / f"{oid}_post.glb"
            post = blender_mod.run_pipeline_post(settings, raw_mesh, str(out), max(500, int(faces)), True, log=log)
            if post.get("ok"):
                processed = post["path"]
                notes.append("已通过 3d-pipeline 重拓扑/UV 加工")
            else:
                notes.append("加工管线未执行成功（" + str(post.get("detail"))[:80] + "），使用原始网格")
        spec_path = out_dir / f"{oid}_spec.json"
        if ref.get("path"):
            spec = {**spec, "ref_image": ref["path"]}
        if used == "trellis":
            # ComfyUI already remeshed, unwrapped, decimated and baked PBR
            # against this exact topology. Tell Blender to keep the mesh
            # verbatim: welding UV seams or decimating again would invalidate
            # the normal/AO maps and re-introduce the texture mismatch.
            spec = {**spec, "sf_preserve_mesh": True}
        mode = str((settings.get("providers", {}).get("hunyuan") or {}).get("texture_mode") or "auto").lower()
        if not use_texture:
            mode = "material"
        elif textured:
            mode = "native"
        elif mode in ("auto", "paint"):
            # painting failed or was not attempted: a clean tinted PBR surface
            # beats a front-projected three-quarter photo on every side
            mode = "material"
        tint = _reference_tint(ref.get("path") or "") if (not textured and use_texture) else None
        spec = {**spec, "textured": textured, "texture_mode": mode}
        if tint:
            spec["ref_tint"] = tint
        spec_path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
        try:
            result = blender_mod.run(
                settings,
                "part" if kind == "part" else "model",
                {
                    "spec": str(spec_path),
                    "raw": processed,
                    "out-dir": str(out_dir),
                    "textures": texture_dir or "",
                    "preview": str(preview_path),
                    "no_texture": False if use_texture else True,
                },
                timeout=600,
                log=log,
            )
            result.update({"provider": used, "notes": notes, "preview": str(preview_path)})
            # file the finished mesh so any project can skip the GPU next time
            if fingerprint and used in ("hunyuan", "tripo", "trellis"):
                library.store(
                    settings,
                    kind,
                    fingerprint,
                    result.get("glb") or "",
                    preview_path,
                    {
                        "provider": used,
                        "label": spec.get("label") or spec.get("name"),
                        "prim": spec.get("prim"),
                        "size": spec.get("size"),
                        "material": spec.get("material"),
                        "faces": result.get("faces"),
                        "verts": result.get("verts"),
                        "dims": result.get("dims"),
                        "detail": spec.get("detail"),
                    },
                )
            return result
        except Exception as exc:  # noqa: BLE001
            give_up("导入生成网格失败（" + str(exc)[:90] + "）")
            used = "procedural"

    spec_local = {**spec, "id": oid, "use_texture": bool(use_texture)}
    result = build_procedural(settings, spec_local, kind, out_dir, texture_dir, preview_path, log=log)
    result.update({"provider": "procedural", "notes": notes, "preview": str(preview_path)})
    return result

def import_external(settings: dict, out_dir: Path, obj: dict, data: bytes, filename: str,
                    texture_dir: str = "", log=print) -> dict:
    """Bring in a mesh the user generated elsewhere (e.g. the Hunyuan3D cloud page).

    The cloud page has no public API, so the loop is: generate there, download the
    glb/obj, drag it back in here. Everything downstream (scale, ground contact,
    UV, preview, FBX for Unreal) is the same code path as a local generation.
    """
    oid = str(obj.get("id") or "model")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    ext = os.path.splitext(filename or "")[1].lower()
    if ext not in (".glb", ".gltf", ".obj", ".fbx", ".ply", ".stl"):
        raise ValueError("不支持的模型格式：" + (ext or "(无扩展名)"))
    raw_path = out_dir / (oid + "_cloud" + ext)
    raw_path.write_bytes(data)
    if raw_path.stat().st_size < 1024:
        raise ValueError("模型文件过小，可能不是有效的网格")
    preview_path = out_dir / (oid + ".jpg")
    spec = {
        "id": oid,
        "name": obj.get("label") or oid,
        "label": obj.get("label") or oid,
        "prim": obj.get("prim") or "box",
        "size": obj.get("size") or [1, 1, 1],
        "material": obj.get("material") or "stone",
        "surface": obj.get("surface") or "trim",
        "faces": 40000,
        "sf_preserve_mesh": True,
        "ref_image": str(obj.get("ref_image") or ""),
    }
    spec_path = out_dir / (oid + "_spec.json")
    spec_path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    result = blender_mod.run(
        settings,
        "model",
        {
            "spec": str(spec_path),
            "raw": str(raw_path),
            "out-dir": str(out_dir),
            "textures": texture_dir or "",
            "preview": str(preview_path),
            "fbx": True,
            "no_texture": False,
        },
        timeout=600,
        log=log,
    )
    result.update({"provider": "hunyuan-cloud", "source": "imported", "notes": ["外部导入：" + filename]})
    return result
