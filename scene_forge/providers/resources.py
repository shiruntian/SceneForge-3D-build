"""VRAM handoff for services started by this SceneForge process.

Discovered processes can be reused or left to finish booting. Only a live
Popen handle returned to this instance gives it ownership of a service.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from contextlib import contextmanager

_LOCK = threading.RLock()
_MANAGED: dict[str, subprocess.Popen] = {}

# Read-only discovery, including services started before a workbench restart.
_SERVICE_MATCH = {
    "comfy": (("comfyui", "main.py"), ("comfy", "main.py")),
    "hunyuan": (("hunyuan", "api_server.py"), ("hy3d", "api_server.py")),
}

LAST: dict = {"want": "", "detail": "", "at": 0.0}
_HISTORY: list[dict] = []


# ------------------------------------------------------------------ inventory
def _ps_list() -> list[dict]:
    """Every python.exe with its command line, via CIM (wmic is going away)."""
    script = (
        "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
        "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
        "Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress"
    )
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, encoding="utf-8", errors="replace", timeout=25,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout.strip()
    except Exception:
        return []
    if not out:
        return []
    try:
        data = json.loads(out)
    except Exception:
        return []
    if isinstance(data, dict):
        data = [data]
    rows = []
    for item in data:
        try:
            rows.append({"pid": int(item.get("ProcessId")), "cmd": str(item.get("CommandLine") or "")})
        except Exception:
            continue
    return rows


def _pids(kind: str, rows: list[dict] | None = None) -> list[int]:
    groups = _SERVICE_MATCH.get(kind)
    if not groups:
        return []
    found = []
    me = os.getpid()
    for row in (rows if rows is not None else _ps_list()):
        low = row["cmd"].lower()
        if not low or row["pid"] == me:
            continue
        if any(all(needle in low for needle in group) for group in groups):
            found.append(row["pid"])
    return found


def running() -> dict:
    rows = _ps_list()
    return {kind: bool(managed_pid(kind) or _pids(kind, rows)) for kind in _SERVICE_MATCH}


@contextmanager
def launch_lock():
    """Serialize discovery and spawn across threads, stdio clients and the UI."""
    from .. import config

    with _LOCK:
        gate = config.APP_ROOT / "logs" / "services.launch.lock"
        gate.parent.mkdir(parents=True, exist_ok=True)
        # Closing the handle also releases the OS lock after a failed launch.
        with gate.open("a+b") as handle:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX)
            yield


def managed_pid(kind: str) -> int | None:
    """Forget exited children, even if their PID has since been reused."""
    with _LOCK:
        proc = _MANAGED.get(kind)
        if proc is None:
            return None
        if proc.poll() is not None:
            del _MANAGED[kind]
            return None
        return proc.pid


def register(kind: str, proc: subprocess.Popen) -> None:
    """Record the child immediately after Popen, inside launch_lock()."""
    if kind not in _SERVICE_MATCH or proc.pid <= 0 or proc.pid == os.getpid():
        raise ValueError("无效的本地服务进程")
    with _LOCK:
        if managed_pid(kind) is not None and _MANAGED[kind] is not proc:
            raise RuntimeError(f"{kind} 已有正在运行的受管进程")
        _MANAGED[kind] = proc


# ----------------------------------------------------------------------- vram
def vram() -> dict | None:
    """Real numbers from the driver, or None when nvidia-smi is unavailable."""
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout.strip()
    except Exception:
        return None
    line = out.splitlines()[0] if out else ""
    try:
        used, total = [int(x.strip()) for x in line.split(",")[:2]]
    except Exception:
        return None
    return {"used_mib": used, "total_mib": total, "free_mib": max(0, total - used)}


def wait_free(target_free_mib: int = 6000, timeout: float = 45.0, log=lambda m: None) -> dict:
    """Poll the driver until at least *target_free_mib* (capped to 72% of total
    VRAM so Windows DWM overhead on 8 GB GPUs never triggers a 40s false stall)
    is available."""
    started = time.time()
    last = None
    while time.time() - started < timeout:
        info = vram()
        if info is None:
            return {"ok": True, "measured": False, "waited": round(time.time() - started, 1)}
        last = info
        effective_target = min(int(target_free_mib), int(info["total_mib"] * 0.72)) if info["total_mib"] else int(target_free_mib)
        if info["free_mib"] >= effective_target:
            return {"ok": True, "measured": True, "waited": round(time.time() - started, 1), **info}
        time.sleep(2.0)
    if last is None:
        return {"ok": False, "measured": False, "waited": round(time.time() - started, 1)}
    log(f"显存未按预期释放：仍占用 {last['used_mib']} MiB（目标剩余 {target_free_mib} MiB）")
    return {"ok": False, "measured": True, "waited": round(time.time() - started, 1), **last}


# ------------------------------------------------------------ service handoff
def _unload_ollama(settings: dict | None) -> None:
    """Ask Ollama to evict any resident LLM from VRAM before heavy GPU work."""
    try:
        import requests as _req
        url = str(((settings or {}).get("env") or {}).get("ollama_url") or "").rstrip("/")
        if not url:
            return
        ps = _req.get(url + "/api/ps", timeout=2.0)
        if ps.status_code != 200:
            return
        for m in (ps.json().get("models") or []):
            name = m.get("name") or m.get("model")
            if name:
                _req.post(url + "/api/generate", json={"model": name, "keep_alive": 0}, timeout=3.0)
    except Exception:
        pass


def stop(kind: str, log=lambda m: None) -> int:
    """Stop our own child using its original process handle, never a scanned PID."""
    with _LOCK:
        pid = managed_pid(kind)
        if pid is None:
            return 0
        proc = _MANAGED[kind]
        try:
            proc.terminate()
            proc.wait(timeout=15)
        except (OSError, subprocess.TimeoutExpired) as exc:
            log(f"未能确认 {kind}（PID {pid}）已停止：{exc}")
            return 0
        del _MANAGED[kind]
        log(f"已停止本次启动的 {kind}（PID {pid}）")
        return 1


# --------------------------------------------------------------------- public
def bring(settings: dict, want: str, log=lambda m: None) -> dict:
    """Release other managed services and check VRAM after shutdown.

    want: "comfy" | "hunyuan" | "none"

    Serialized: two jobs asking for different services can never interleave.
    After the kill the card is measured, so the caller knows whether the next
    model will actually fit.
    """
    want = (want or "none").lower()
    before = vram()
    with _LOCK:
        env = (settings or {}).get("env") or {}
        if want in ("comfy", "hunyuan") and env.get("allow_ollama_unload") is True:
            _unload_ollama(settings)
        killed = []
        if want == "comfy":
            killed = ["hunyuan"] if stop("hunyuan", log) else []
        elif want == "hunyuan":
            killed = ["comfy"] if stop("comfy", log) else []
        else:
            for kind in ("comfy", "hunyuan"):
                if stop(kind, log):
                    killed.append(kind)
        # a killed process frees VRAM within a second or two, but not instantly.
        # Only verify after a kill: when nothing was killed, a low reading just
        # means the service we are about to start is already loading.
        target = 5600 if want in ("comfy", "hunyuan") else 6000
        state = wait_free(target, timeout=35, log=log) if killed else {"ok": True, "measured": False, "waited": 0}
        after = vram()
        if killed and not state.get("ok", True):
            log("警告：显存未完全释放（%s MiB 占用），下一阶段可能触发 OOM" % (after or {}).get("used_mib", "?"))
        detail = {
            "want": want,
            "killed": killed,
            "vram_before": before,
            "vram_after": after,
            "freed": bool(state.get("ok", True)),
            "measured": bool(state.get("measured")),
            "waited": state.get("waited", 0),
            "at": time.time(),
        }
        LAST.update(detail)
        _HISTORY.append({k: detail[k] for k in ("want", "killed", "freed", "waited", "at")})
        del _HISTORY[:-40]
    return detail


def status(settings: dict | None = None) -> dict:
    info = vram()
    services = running()
    return {
        "services": services,
        "vram": info,
        "last": LAST,
        "history": _HISTORY[-8:],
        "ok": True,
    }


def release(settings: dict, log=lambda m: None) -> dict:
    return bring(settings, "none", log)
