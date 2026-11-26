"""Single owner of the heavy local services.

ComfyUI (~5 GB VRAM), Hunyuan3D (~7.7 GB VRAM) and Blender/UE do not fit on this
machine at the same time. Every stage therefore asks for exactly the one service
it needs; the others are shut down first and the card is *verified* to be free
before the caller continues.

Unlike the old implementation this module trusts `nvidia-smi` instead of
`wmic` (removed in Windows 11 24H2) and it polls the real VRAM number after a
kill, so "did we actually free the card?" is answered with a measurement instead
of an assumption.
"""
from __future__ import annotations

import json
import subprocess
import threading
import time

_LOCK = threading.RLock()

# a process is one of ours when its command line contains *all* of a group
_SERVICE_MATCH = {
    "comfy": (("comfyui", "main.py"), ("comfy", "main.py")),
    "hunyuan": (("api_server.py",),),
}

LAST: dict = {"want": "", "detail": "", "at": 0.0}
_HISTORY: list[dict] = []


# ------------------------------------------------------------------ inventory
def _ps_list() -> list[dict]:
    """Every python.exe with its command line, via CIM (wmic is going away)."""
    script = (
        "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
        "Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress"
    )
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, timeout=25,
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


def _pids(kind: str) -> list[int]:
    groups = _SERVICE_MATCH.get(kind) or ((),)
    found = []
    me = None
    for row in _ps_list():
        low = row["cmd"].lower()
        if not low:
            continue
        if any(all(needle in low for needle in group) for group in groups):
            found.append(row["pid"])
    if me in found:
        found.remove(me)
    return found


def running() -> dict:
    return {"comfy": bool(_pids("comfy")), "hunyuan": bool(_pids("hunyuan"))}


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
    """Poll the driver until at least *target_free_mib* is available."""
    started = time.time()
    last = None
    while time.time() - started < timeout:
        info = vram()
        if info is None:
            return {"ok": True, "measured": False, "waited": round(time.time() - started, 1)}
        last = info
        if info["free_mib"] >= target_free_mib:
            return {"ok": True, "measured": True, "waited": round(time.time() - started, 1), **info}
        time.sleep(2.0)
    if last is None:
        return {"ok": False, "measured": False, "waited": round(time.time() - started, 1)}
    log(f"显存未按预期释放：仍占用 {last['used_mib']} MiB（目标剩余 {target_free_mib} MiB）")
    return {"ok": False, "measured": True, "waited": round(time.time() - started, 1), **last}


# ---------------------------------------------------------------------- kills
def _kill(pid: int) -> bool:
    try:
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/F"],
            capture_output=True, timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return True
    except Exception:
        return False


def stop(kind: str, log=lambda m: None) -> int:
    pids = _pids(kind)
    killed = 0
    for pid in pids:
        if _kill(pid):
            killed += 1
    if killed:
        log(f"已停止 {kind}（{killed} 个进程）")
    return killed


# --------------------------------------------------------------------- public
def bring(settings: dict, want: str, log=lambda m: None) -> dict:
    """Make sure only the requested service family is resident.

    want: "comfy" | "hunyuan" | "none"

    Serialized: two jobs asking for different services can never interleave.
    After the kill the card is measured, so the caller knows whether the next
    model will actually fit.
    """
    want = (want or "none").lower()
    before = vram()
    with _LOCK:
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
        target = 6000 if want in ("comfy", "hunyuan") else 7000
        state = wait_free(target, timeout=40, log=log) if killed else {"ok": True, "measured": False, "waited": 0}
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
