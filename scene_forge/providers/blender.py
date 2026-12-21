"""Blender process driver: runs the worker script headless and returns its JSON.

Blender is the only thing that touches geometry. The app never guesses file
contents: it asks the script for a REPORT_JSON line and treats that as the
contract, exactly like 3d-pipeline/blender_post.py does.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from .. import config

SCRIPT = config.BLENDER_SCRIPTS / "sf_blender.py"


class BlenderError(RuntimeError):
    pass


def exe(settings: dict) -> str:
    path = (settings["env"].get("blender_exe") or "").strip()
    if not path or not Path(path).is_file():
        raise BlenderError("未配置可用的 Blender：请在设置-环境里指定 blender.exe")
    return path


def _cmd(settings: dict, mode: str, args: dict) -> list[str]:
    parts = [exe(settings), "-b", "-noaudio", "-P", str(SCRIPT), "--", "--mode", mode]
    for key, value in (args or {}).items():
        if value is None or value is False or key == "env":
            continue
        flag = "--" + key
        if value is True:
            parts.append(flag)
        else:
            parts.extend([flag, str(value)])
    return parts


def run(settings: dict, mode: str, args: dict, timeout: int = 1200, log=lambda m: None) -> dict:
    cmd = _cmd(settings, mode, args)
    log("Blender: " + " ".join(cmd[-8:]))
    started = time.time()
    env = os.environ.copy()
    # scene and model previews want EEVEE; the blockout stays on Workbench speed
    if mode in ("integrate", "model", "part", "retexture", "rerender") and not env.get("SF_RENDER_ENGINE"):
        env["SF_RENDER_ENGINE"] = "EEVEE"
    for key, value in (args.get("env") or {}).items():
        if value is not None:
            env[str(key)] = str(value)
    try:
        proc = subprocess.run(
            cmd,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired as exc:
        raise BlenderError(f"Blender 超过 {timeout}s 未完成") from exc
    payload = None
    for line in (proc.stdout or "").splitlines():
        if line.startswith("REPORT_JSON:"):
            try:
                payload = json.loads(line[len("REPORT_JSON:"):])
            except Exception:
                payload = None
    if payload is None:
        tail = "\n".join((proc.stdout or "").splitlines()[-12:])
        err = "\n".join((proc.stderr or "").splitlines()[-12:])
        raise BlenderError(f"Blender 未返回报告（exit {proc.returncode}）\n{tail}\n{err}")
    if not payload.get("ok", False):
        raise BlenderError(str(payload.get("error") or "Blender 执行失败") + "\n" + (payload.get("trace") or "")[-900:])
    payload["wall_seconds"] = round(time.time() - started, 2)
    return payload


def open_in_gui(settings: dict, blend_path: str) -> dict:
    """Open a .blend in the Blender UI (detached, so the app keeps running)."""
    path = Path(blend_path)
    if not path.is_file():
        return {"ok": False, "detail": "文件不存在：" + str(path)}
    try:
        subprocess.Popen(
            [exe(settings), str(path)],
            close_fds=True,
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "DETACHED_PROCESS", 0),
        )
        return {"ok": True, "detail": "已在 Blender 中打开：" + path.name}
    except BlenderError as exc:
        return {"ok": False, "detail": str(exc)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": f"打开失败：{exc}"}


def run_pipeline_post(settings: dict, mesh: str, out: str, faces: int, use_pipeline: bool = True,
                      log=lambda m: None) -> dict:
    """Send a raw AI mesh through 3d-pipeline/forge.py (weld, remesh, UV, export)."""
    if not use_pipeline:
        return {"ok": False, "detail": "未启用加工管线", "path": mesh}
    pipe = Path((settings["env"].get("pipeline_dir") or "").strip())
    forge = pipe / "forge.py"
    if not forge.is_file():
        return {"ok": False, "detail": "未找到 3d-pipeline/forge.py", "path": mesh}
    py = (settings["env"].get("python_exe") or sys.executable).strip() or sys.executable
    cmd = [py, "-s", str(forge), "--mesh", mesh, "--out", out, "--faces", str(int(faces))]
    log("加工管线: forge.py --faces " + str(faces))
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": str(exc)[:300], "path": mesh}
    if proc.returncode != 0 or not Path(out).is_file():
        return {"ok": False, "detail": (proc.stderr or proc.stdout or "")[-400:], "path": mesh}
    try:
        report = json.loads(proc.stdout[proc.stdout.find("{"):proc.stdout.rfind("}") + 1])
    except Exception:
        report = {}
    return {"ok": True, "detail": "加工完成", "path": out, "report": report}