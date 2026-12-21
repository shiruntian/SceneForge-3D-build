"""Settings, provider defaults and environment probing.

Everything here can change at runtime from the UI: the app keeps a single
settings.json in the project root and every probe reads the *current* value, so
"检测" always reflects what the user typed rather than what was true at startup.
"""
from __future__ import annotations

import copy
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import requests

APP_ROOT = Path(__file__).resolve().parent.parent
SETTINGS_PATH = APP_ROOT / "settings.json"
WEB_DIR = APP_ROOT / "web"
BLENDER_SCRIPTS = APP_ROOT / "scene_forge" / "blender_scripts"

STEPS = [
    {"n": 1, "key": "images", "label": "场景图", "weight": 10},
    {"n": 2, "key": "blockout", "label": "简模白块", "weight": 15},
    {"n": 3, "key": "models", "label": "真实模型", "weight": 25},
    {"n": 4, "key": "parts", "label": "零件批量", "weight": 20},
    {"n": 5, "key": "integrate", "label": "场景融合", "weight": 20},
    {"n": 6, "key": "engine", "label": "引擎落地", "weight": 10},
]

DEFAULT_SETTINGS: dict[str, Any] = {
    "version": 1,
    "env": {
        "blender_exe": r"E:\blender\blender.exe",
        "pipeline_dir": r"D:\aimodel\3d-pipeline",
        "python_exe": sys.executable,
        "ue_editor": r"D:\UE_5.8\Engine\Binaries\Win64\UnrealEditor.exe",
        "ue_project": "",
        "comfy_dir": r"D:\aimodel\ComfyUI",
        "comfy_url": "http://127.0.0.1:8188",
        # on-demand: start it when an image step needs it; always: keep resident;
        # never: never start it, fall back to procedural images
        "comfy_mode": "on-demand",
        "ollama_url": "http://127.0.0.1:11434",
        # Opt in only on dedicated workstations where Ollama can be evicted.
        "allow_ollama_unload": False,
        "hunyuan_dir": r"D:\aimodel\Hunyuan3D2\Hunyuan3D2_WinPortable",
        "hunyuan_url": "http://127.0.0.1:8081",
        "tripo_key": "",
        "blender_mcp_host": "127.0.0.1:9876",
        "projects_root": str(APP_ROOT / "projects"),
        "engine_root": str(APP_ROOT / "ue"),
    },
    "steps": {
        "1": {
            "provider": "comfyui",
            "candidates": 12,
            "model": "sd_xl_base_1.0.safetensors",
            "count": 9,
            "ratio": "16:9",
            "style_spread": 0.55,
            "steps": 26,
            "cfg": 6.5,
            "extra_prompt": "",
        },
        "2": {
            "provider": "vision",
            "multi_view": True,
            "aux_views": 2,
            "controlnet": False,
            "model": "deepseek-flash",
            "object_limit": 16,
            "exterior_only": True,
            "extra_prompt": "",
        },
        "3": {
            "provider": "trellis",
            "model": "",
            "faces": 30000,
            "use_texture": True,
            # TRELLIS.2 exports clean UVs + baked PBR; a 3d-pipeline retopo
            # pass would destroy them. The provider also hard-skips it.
            "use_pipeline": False,
            "extra_prompt": "",
            # one high-quality TRELLIS.2 mesh for the main building, cached in
            # project.hero and swapped in by step 5 instead of the parametric box
            "hero": True,
        },
        "4": {
            "provider": "procedural",
            "model": "",
            "faces": 2500,
            "limit": 12,
            "use_texture": True,
            "use_pipeline": True,
            "interval_ms": 0,
        },
        "5": {
            "provider": "ollama",
            "model": "qwen3-4b-nothink:latest",
            "extra_prompt": "",
            "time_of_day": "dusk",
            "hero_replace_shell": True,
            "hero_fill": 1.25,
            "use_species_library": True,
            "use_catalog": True,
        },
        "6": {
            "provider": "unreal",
            "model": "",
            "project_name": "",
            "time_of_day": "dusk",
            "light_intensity": 3.14,
            "fog_density": 0.025,
            "fog_color": "#b9a184",
            "roughness": 0.62,
            "import_mode": "fbx",
        },
    },
    "providers": {
        "comfyui": {"kind": "image", "label": "ComfyUI 本地", "checkpoint": "sd_xl_base_1.0.safetensors"},
        "openai_image": {
            "kind": "image",
            "label": "OpenAI 兼容图像 API",
            "base_url": "https://api.openai.com/v1",
            "api_key": "",
            "model": "gpt-image-1",
        },
        "procedural_image": {"kind": "image", "label": "本地占位合成（无模型）"},
        "ollama": {"kind": "llm", "label": "Ollama 本地", "model": "qwen3-4b-nothink:latest"},
        "openai_chat": {
            "kind": "llm",
            "label": "OpenAI 兼容对话 API",
            "base_url": "https://api.deepseek.com/v1",
            "api_key": "",
            "model": "deepseek-flash",
        },
        "vision": {
            "kind": "vision",
            "label": "视觉模型（读场景图）",
            "base_url": "https://api.deepseek.com/v1",
            "api_key": "",
            "model": "deepseek-flash",
        },
        "hunyuan": {
            "kind": "model3d",
            "label": "Hunyuan3D 本地（仅裸模·纹理已废弃）",
            "url": "http://127.0.0.1:8081",
            "steps": 6,
            "octree": 192,
            "guidance": 5.0,
            "faces": 30000,
            "texture": False,
            "texture_mode": "material",
            "enable_tex": False,
            "deprecated_paint": True,
        },
        "trellis": {
            "kind": "model3d",
            "label": "TRELLIS.2 本地（ComfyUI 原生 PBR）",
            "url": "http://127.0.0.1:8188",
            "template": "trellis2_image2model.json",
            "timeout": 14400,
            "crop": 512,
            "target_resolution": 1024,
            "atlas": 1024,
            "remesh": 256,
            "faces": 80000,
            "normal_map": 1024,
            "ao": 512,
            "preview": 512,
        },
        "tripo": {
            "kind": "model3d",
            "label": "Tripo 云端",
            "base_url": "https://api.tripo3d.ai/v2/openapi",
            "api_key": "",
        },
        "procedural": {"kind": "model3d", "label": "本地程序化建模"},
    },
    "ui": {
        "active_project": None,
        "appearance": {"mode": "dark", "accent": "ember", "text": "normal"},
    },
}


# ------------------------------------------------------------------ settings
def _deep_merge(base: dict, patch: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (patch or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def load_settings() -> dict[str, Any]:
    if SETTINGS_PATH.is_file():
        try:
            data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        except Exception:
            data = {}
        return _deep_merge(DEFAULT_SETTINGS, data)
    return copy.deepcopy(DEFAULT_SETTINGS)


def save_settings(data: dict[str, Any]) -> dict[str, Any]:
    merged = _deep_merge(DEFAULT_SETTINGS, data or {})
    tmp = SETTINGS_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(merged, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, SETTINGS_PATH)
    return merged


def projects_root(settings: dict | None = None) -> Path:
    s = settings or load_settings()
    p = Path(s["env"].get("projects_root") or (APP_ROOT / "projects")).expanduser()
    p.mkdir(parents=True, exist_ok=True)
    return p


# -------------------------------------------------------------------- probes
def _nz(value: Any) -> str:
    return str(value or "").strip()


def _exe_ok(path: str) -> bool:
    return bool(path) and Path(path).is_file()


def _run(cmd: list[str], timeout: int = 25) -> tuple[int, str]:
    try:
        p = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except Exception as exc:  # noqa: BLE001
        return -1, str(exc)


def _http_json(url: str, timeout: float = 3.5) -> Any:
    r = requests.get(url, timeout=timeout)
    r.raise_for_status()
    return r.json()


def _port_open(hostport: str, timeout: float = 1.2) -> bool:
    try:
        host, _, port = hostport.rpartition(":")
        with socket.create_connection((host or "127.0.0.1", int(port)), timeout=timeout):
            return True
    except Exception:
        return False


def probe_blender(path: str) -> dict:
    if not _exe_ok(path):
        return {"status": "off", "detail": "未找到 blender.exe", "hint": "填入 blender.exe 的绝对路径"}
    code, out = _run([path, "--version"], timeout=30)
    m = re.search(r"Blender\s+([\d.]+)", out)
    version = m.group(1) if m else "?"
    if code != 0 and not m:
        return {"status": "warn", "detail": out.strip()[-200:] or "无法读取版本"}
    return {"status": "ok", "version": version, "detail": "Blender " + version}


def probe_pipeline(path: str) -> dict:
    p = Path(path) if path else None
    forge = p / "forge.py" if p else None
    post = p / "blender_post.py" if p else None
    if not p or not p.is_dir():
        return {"status": "off", "detail": "未找到 3d-pipeline 目录", "hint": "填入包含 forge.py 的目录"}
    missing = [f.name for f in (forge, post) if f and not f.is_file()]
    if missing:
        return {"status": "warn", "detail": "缺少 " + ", ".join(missing)}
    return {"status": "ok", "detail": "forge.py / blender_post.py 就绪"}


def probe_comfy(settings: dict) -> dict:
    env = settings["env"]
    url = _nz(env.get("comfy_url"))
    info: dict[str, Any] = {"url": url}
    if url:
        try:
            stats = _http_json(url.rstrip("/") + "/system_stats")
            devices = stats.get("devices") or []
            info["status"] = "ok"
            info["gpu"] = (devices[0].get("name") if devices else "") or ""
            info["vram_total"] = devices[0].get("vram_total") if devices else None
            try:
                obj = _http_json(url.rstrip("/") + "/object_info/CheckpointLoaderSimple")
                ckpts = (obj.get("CheckpointLoaderSimple", {}).get("input", {})
                         .get("required", {}).get("ckpt_name", [[]])[0])
                info["checkpoints"] = ckpts
            except Exception:
                info["checkpoints"] = []
            info["detail"] = "已连接" + (f" · {info['gpu']}" if info.get("gpu") else "")
            return info
        except Exception:
            info["status"] = "warn"
            info["detail"] = "接口未响应，请确认 ComfyUI 已启动并放出 /system_stats"
    else:
        info["status"] = "off"
        info["detail"] = "未配置 ComfyUI 地址"
    if _nz(env.get("comfy_dir")) and Path(_nz(env.get("comfy_dir"))).is_dir():
        info["hint"] = "目录存在但服务未启动，可点右侧「启动服务」"
        info["can_launch"] = True
    return info


def probe_ollama(settings: dict) -> dict:
    url = _nz(settings["env"].get("ollama_url"))
    if not url:
        return {"status": "off", "detail": "未配置 Ollama 地址"}
    try:
        tags = _http_json(url.rstrip("/") + "/api/tags")
        models = [m.get("name") for m in tags.get("models", [])]
        return {"status": "ok", "models": models, "detail": f"已连接 · {len(models)} 个模型"}
    except Exception:
        return {"status": "warn", "detail": "接口未响应，请确认 Ollama 正在运行"}


def _paint_weights_ready(root: str) -> bool:
    """Cheap filesystem check. config must not import providers (import cycle)."""
    hub = Path(root) / "HuggingFaceHub" / "models--tencent--Hunyuan3D-2.1"
    if not hub.is_dir():
        return False
    total = 0
    for path in hub.rglob("*"):
        if (path.is_file() and "paintpbr" in str(path).lower()
                and path.suffix.lower() in (".safetensors", ".bin", ".ckpt", ".pth")):
            total += path.stat().st_size
    return total >= 200 * 1024 * 1024


def probe_hunyuan(settings: dict) -> dict:
    env = settings["env"]
    url = _nz(env.get("hunyuan_url"))
    info: dict[str, Any] = {"url": url}
    d = _nz(env.get("hunyuan_dir"))
    if d and Path(d).is_dir():
        if _paint_weights_ready(d):
            info["texture"] = "weights-ok"
            info["hint"] = "便携版目录存在；paint 权重齐全，但本地纹理阶段需 ~21 GB 显存，8 GB 显卡已废弃，建议改用 TRELLIS.2 原生 PBR 或事后 PBR 上材质"
        else:
            info["texture"] = "unavailable"
            info["hint"] = ("便携版目录存在；本地 Hunyuan3D 2.1 PBR 纹理已废弃（paint 权重不全、8 GB 显存不足且缺少编译好的光栅化算子）。"
                            "需要带纹理 AI 模型请改用 TRELLIS.2（ComfyUI 原生 PBR）或云端 Tripo；裸模可用 PBR 贴图重赋材质")
    if url:
        try:
            r = requests.get(url.rstrip("/") + "/", timeout=3)
            info["status"] = "ok" if r.status_code < 500 else "warn"
            info["detail"] = f"服务在线 (HTTP {r.status_code})"
            return info
        except Exception:
            info["status"] = "warn"
            info["detail"] = "服务未启动：8081 端口无响应，先运行便携版的 API 启动脚本"
    else:
        info["status"] = "off"
        info["detail"] = "未配置 Hunyuan3D 地址"
    return info


TRELLIS_WEIGHT_NAMES = (
    "diffusion_models/trellis_2_int8_convrot.safetensors",
    "clip_vision/dino_v3_L_naf_fp32.safetensors",
    "vae/trellis_2_shape_vae_bf16.safetensors",
    "vae/trellis_2_texture_vae_bf16.safetensors",
    "background_removal/birefnet.safetensors",
)


def _trellis_weights_ready(root: str) -> tuple[int, int]:
    models = Path(root) / "models"
    have = sum(1 for rel in TRELLIS_WEIGHT_NAMES if (models / rel).is_file())
    return have, len(TRELLIS_WEIGHT_NAMES)


def probe_trellis(settings: dict) -> dict:
    env = settings["env"]
    url = _nz(env.get("comfy_url"))
    root = _nz(env.get("comfy_dir"))
    info: dict[str, Any] = {"url": url}
    have, total = _trellis_weights_ready(root) if root else (0, len(TRELLIS_WEIGHT_NAMES))
    info["weights"] = f"{have}/{total}"
    tpl = Path(__file__).resolve().parent / "templates" / "trellis2_image2model.json"
    if have < total or not tpl.is_file():
        info["status"] = "off"
        info["detail"] = f"权重 {have}/{total}，未就绪时第 3 步会自动回退程序化建模"
        return info
    try:
        online = requests.get(url.rstrip("/") + "/system_stats", timeout=4).status_code < 500
    except Exception:  # noqa: BLE001
        online = False
    info["status"] = "ok" if online else "warn"
    info["detail"] = ("ComfyUI 在线，原生 PBR 可用（8 GB 卡实测约 5-20 分钟/件）"
                      if online else "权重齐全，ComfyUI 未启动；第 3 步会自动拉起")
    return info


def probe_tripo(settings: dict) -> dict:
    key = _nz(settings["env"].get("tripo_key")) or _nz((settings.get("providers", {}).get("tripo") or {}).get("api_key"))
    if not key:
        return {"status": "off", "detail": "未填写 API Key"}
    return {"status": "ok", "detail": "已填写 Key（首次生成时验证）"}


def probe_ue(settings: dict) -> dict:
    editor = _nz(settings["env"].get("ue_editor"))
    if not _exe_ok(editor):
        return {"status": "off", "detail": "未找到 UnrealEditor.exe", "hint": r"如 D:\UE_5.8\Engine\Binaries\Win64\UnrealEditor.exe"}
    root = Path(editor).parents[2]
    build = root / "Build" / "Build.version"
    version = "?"
    if build.is_file():
        try:
            ver_data = json.loads(build.read_text(encoding="utf-8"))
            version = f"{ver_data.get('MajorVersion', '?')}.{ver_data.get('MinorVersion', 0)}"
        except Exception:
            version = "?"
    info = {"status": "ok", "version": version, "engine": str(root), "detail": f"UE {version}"}
    py_plugin = root / "Plugins" / "Experimental" / "PythonScriptPlugin"
    info["python_plugin"] = py_plugin.is_dir()
    if not info["python_plugin"]:
        alt = root / "Plugins" / "Runtime" / "PythonScriptPlugin"
        info["python_plugin"] = alt.is_dir()
    if not info["python_plugin"]:
        info["status"] = "warn"
        info["detail"] = f"UE {version} · PythonScriptPlugin 未找到，自动导入不可用"
    return info


def probe_python(settings: dict) -> dict:
    exe = _nz(settings["env"].get("python_exe")) or sys.executable
    code, out = _run([exe, "-c", "import sys;print(sys.version.split()[0])"], timeout=15)
    if code == 0:
        return {"status": "ok", "version": out.strip(), "detail": "Python " + out.strip()}
    return {"status": "warn", "detail": out.strip()[-160:] or "无法运行"}


def probe_blender_mcp(settings: dict) -> dict:
    hostport = _nz(settings["env"].get("blender_mcp_host"))
    if not hostport:
        return {"status": "off", "detail": "未配置 Blender MCP 端口"}
    is_open = _port_open(hostport)
    return {
        "status": "ok" if is_open else "warn",
        "detail": ("端口在线 " + hostport) if is_open else ("端口未监听 " + hostport + "（可选，不影响命令行驱动）"),
    }


def detect_environment(settings: dict | None = None) -> list[dict]:
    s = settings or load_settings()
    entries = [
        ("blender", "Blender 3D", s["env"].get("blender_exe", ""), probe_blender),
        ("pipeline", "3D 加工管线 (3d-pipeline)", s["env"].get("pipeline_dir", ""), probe_pipeline),
        ("comfy", "ComfyUI 图像服务", s["env"].get("comfy_url", ""), lambda _s: probe_comfy(s)),
        ("ollama", "Ollama 本地大模型", s["env"].get("ollama_url", ""), lambda _s: probe_ollama(s)),
        ("hunyuan", "Hunyuan3D 模型服务", s["env"].get("hunyuan_url", ""), lambda _s: probe_hunyuan(s)),
        ("trellis", "TRELLIS.2 原生 PBR 3D", s["env"].get("comfy_url", ""), lambda _s: probe_trellis(s)),
        ("tripo", "Tripo 云端 3D", s["env"].get("tripo_key", ""), lambda _s: probe_tripo(s)),
        ("ue", "Unreal Engine 5", s["env"].get("ue_editor", ""), lambda _s: probe_ue(s)),
        ("python", "Python 运行时", s["env"].get("python_exe", ""), lambda _s: probe_python(s)),
        ("blender_mcp", "Blender MCP 桥接（可选）", s["env"].get("blender_mcp_host", ""), lambda _s: probe_blender_mcp(s)),
    ]
    out = []
    for key, label, path, fn in entries:
        started = time.time()
        try:
            info = fn(path)
        except Exception as exc:  # noqa: BLE001
            info = {"status": "warn", "detail": str(exc)[:160]}
        info.update({"key": key, "label": label, "path": path, "ms": int((time.time() - started) * 1000)})
        info.setdefault("status", "warn")
        out.append(info)
    return out


# A ComfyUI 0.41 cold boot on this 8 GB machine imports custom nodes and loads
# SDXL + TRELLIS.2 weights, which takes ~10 minutes. During that whole window
# /system_stats is silent, so a naive "not answering -> Popen" check races:
# the workbench endpoint, a prebuild job and a modelling step can each spawn a
# server and fight over port 8188 / CUDA. Treat any live ComfyUI main.py process
# as an in-flight boot. Only restart a child launched by this process.
COMFY_BOOT_GRACE = 1800.0
_COMFY_STAMP = APP_ROOT / "logs" / "comfy.boot.stamp"


def _comfy_reachable(env: dict) -> bool:
    url = _nz(env.get("comfy_url")).rstrip("/")
    if not url:
        return False
    try:
        _http_json(url + "/system_stats", timeout=2.0)
        return True
    except Exception:
        return False


def _comfy_pids() -> list[int]:
    """Live ComfyUI main.py processes (venv launcher shim + real server)."""
    try:
        from .providers import resources
        return [int(p) for p in resources._pids("comfy")]
    except Exception:
        return []


def _comfy_boot_age() -> float | None:
    try:
        return max(0.0, time.time() - _COMFY_STAMP.stat().st_mtime)
    except OSError:
        return None


def _comfy_mark_boot() -> None:
    try:
        _COMFY_STAMP.parent.mkdir(exist_ok=True)
        _COMFY_STAMP.touch(exist_ok=True)
        os.utime(_COMFY_STAMP, None)
    except OSError:
        pass


def clear_comfy_boot_stamp() -> None:
    try:
        _COMFY_STAMP.unlink(missing_ok=True)
    except OSError:
        pass


def launch_comfy(settings: dict, force_restart: bool = False) -> dict:
    """Start ComfyUI detached, exactly once per cold boot.

    Returns ``booting=True`` when an existing process is still coming up; the
    caller should then poll ``wait_comfy()`` rather than launching again.
    ``force_restart`` applies only to a hung child of this SceneForge instance.
    """
    from .providers import resources
    with resources.launch_lock():
        return _launch_comfy_locked(settings, force_restart)


def _launch_comfy_locked(settings: dict, force_restart: bool) -> dict:
    from urllib.parse import urlparse
    from .providers import resources

    env = settings["env"]
    if _comfy_reachable(env):
        clear_comfy_boot_stamp()
        return {"ok": True, "detail": "ComfyUI 已在运行"}

    parsed = urlparse(_nz(env.get("comfy_url")) or "http://127.0.0.1:8188")
    listen_host = parsed.hostname or "127.0.0.1"
    if listen_host not in ("127.0.0.1", "localhost", "::1"):
        return {"ok": False, "detail": "配置的 ComfyUI 地址非本机回环地址，未自动启动本地服务。"}
    comfy_dir = Path(_nz(env.get("comfy_dir")))
    main = comfy_dir / "main.py"
    if not _nz(env.get("comfy_dir")) or not main.is_file():
        return {"ok": False, "detail": "未找到 ComfyUI 目录下的 main.py"}

    owned = resources.managed_pid("comfy")
    pids = list(_comfy_pids())
    if owned is not None and owned not in pids:
        pids.append(owned)
    age = _comfy_boot_age()
    hung = bool(pids) and age is not None and age > COMFY_BOOT_GRACE
    if pids and not force_restart and not hung:
        return {
            "ok": True,
            "booting": True,
            "pids": pids,
            "detail": "ComfyUI 正在启动中（%d 个进程，已等待 %ds），跳过重复拉起"
                      % (len(pids), int(age or 0)),
        }

    if pids and (force_restart or hung):
        if owned is None:
            return {"ok": False, "pids": pids,
                    "detail": "发现外部 ComfyUI 进程，服务尚未响应。已保留现有进程，未重复启动。"}
        if not resources.stop("comfy"):
            return {"ok": False, "pids": pids,
                    "detail": "未能确认本次启动的 ComfyUI 已退出，已跳过重启。"}
        remaining = _comfy_pids()
        if remaining:
            return {"ok": False, "pids": remaining,
                    "detail": "仍有 ComfyUI 进程，已跳过重复启动。"}
        clear_comfy_boot_stamp()

    listen_port = str(parsed.port or 8188)
    py = comfy_dir / "venv" / "Scripts" / "python.exe"
    exe = str(py) if py.is_file() else (sys.executable)
    log = APP_ROOT / "logs"
    log.mkdir(exist_ok=True)
    with open(log / "comfy.out.log", "ab") as fh:
        proc = subprocess.Popen(
            [exe, "-s", str(main), "--listen", listen_host, "--port", listen_port],
            cwd=str(comfy_dir),
            stdout=fh,
            stderr=fh,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0),
        )
        resources.register("comfy", proc)
    _comfy_mark_boot()
    return {
        "ok": True,
        "booting": True,
        "pids": [proc.pid],
        "detail": "已启动 ComfyUI（PID %d），冷启动需加载 SDXL/TRELLIS.2 权重，约 5-10 分钟" % proc.pid,
    }


def open_path(path: str) -> dict:
    if not path:
        return {"ok": False, "detail": "路径为空"}
    p = Path(path)
    if not p.exists():
        return {"ok": False, "detail": "路径不存在：" + str(p)}
    try:
        if p.is_dir():
            os.startfile(str(p))  # noqa: S606  (Windows shell open)
        else:
            os.startfile(str(p))
        return {"ok": True, "detail": str(p)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": str(exc)}
