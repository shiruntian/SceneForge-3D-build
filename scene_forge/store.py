"""Project storage: one folder per project, atomic JSON state, backups.

Folder layout (the five buckets the pipeline promises plus support dirs):

    projects/<id>/
        project.json          full state + progress
        jobs.json             job records (progress, timing, logs)
        images/scene/         场景图
        models/blockout/      场景模型 - 简模与白色方块 (.blend/.glb)
        models/scene/         场景模型 - 替换后的真实模型
        models/parts/         零件模型
        integrated/           场景模型与零件融合后
        engine/               UE 工程与清单
        textures/             纹理材质贴图
        backups/              临时备份 (zip)
        temp/                 临时文件
        logs/                 日志
"""
from __future__ import annotations

import json
import os
import random
import re
import shutil
import string
import threading
import time
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

from . import config

FOLDERS = [
    "images/scene",
    "models/blockout",
    "models/scene",
    "models/parts",
    "integrated",
    "engine",
    "textures",
    "backups",
    "temp",
    "logs",
]

STEP_KEYS = {s["n"]: s["key"] for s in config.STEPS}
STEP_LABELS = {s["n"]: s["label"] for s in config.STEPS}
STEP_WEIGHTS = {s["n"]: s["weight"] for s in config.STEPS}


def now() -> float:
    return time.time()


def iso(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts or now()).strftime("%Y-%m-%d %H:%M:%S")


_IO_LOCK = threading.RLock()


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, indent=2, ensure_ascii=False)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    with _IO_LOCK:
        try:
            tmp.write_text(payload, encoding="utf-8")
            for attempt in range(12):
                try:
                    os.replace(tmp, path)
                    return
                except PermissionError:
                    if attempt == 11:
                        raise
                    time.sleep(0.02 * (attempt + 1))
                except OSError as exc:
                    if getattr(exc, "winerror", None) not in (5, 32) or attempt == 11:
                        raise
                    time.sleep(0.02 * (attempt + 1))
        finally:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def new_id() -> str:
    stamp = datetime.now().strftime("%Y%m%d")
    suffix = "".join(random.choices(string.ascii_lowercase + string.digits, k=6))
    return f"p{stamp}-{suffix}"


def blank_steps() -> dict[str, dict]:
    out: dict[str, dict] = {}
    for n in STEP_KEYS:
        out[str(n)] = {
            "status": "idle",
            "progress": 0,
            "summary": "",
            "error": "",
            "updated_at": 0,
        }
    return out


class Project:
    def __init__(self, path: Path, data: dict):
        self.path = path
        self.data = data
        self._jobs_dirty = 0.0

    # ------------------------------------------------------------- lifecycle
    @classmethod
    def create(cls, name: str, description: str, root: Path | None = None) -> "Project":
        base = root or config.projects_root()
        pid = new_id()
        folder = base / pid
        for sub in FOLDERS:
            (folder / sub).mkdir(parents=True, exist_ok=True)
        data = {
            "id": pid,
            "name": name.strip() or "未命名工程",
            "description": (description or "").strip(),
            "created_at": now(),
            "updated_at": now(),
            "version": 1,
            "steps": blank_steps(),
            "images": [],
            "selected_image": None,
            "layout": {"objects": [], "camera": {}, "ground": {}, "palette": []},
            "models": [],
            "parts": [],
            "placement": {},
            "integrated": {},
            "engine": {},
            "logs": [],
            "job_order": [],
        }
        proj = cls(folder, data)
        proj.save()
        proj.jobs_save({})
        return proj

    @classmethod
    def load(cls, pid: str, root: Path | None = None) -> "Project":
        base = root or config.projects_root()
        folder = base / pid
        if not (folder / "project.json").is_file():
            raise FileNotFoundError("工程不存在：" + pid)
        data = _read_json(folder / "project.json", {})
        proj = cls(folder, data)
        for sub in FOLDERS:
            (folder / sub).mkdir(parents=True, exist_ok=True)
        return proj

    def save(self) -> None:
        self.data["updated_at"] = now()
        _write_json(self.path / "project.json", self.data)

    def delete(self) -> None:
        shutil.rmtree(self.path, ignore_errors=True)

    # ----------------------------------------------------------------- paths
    def dir(self, rel: str) -> Path:
        p = self.path / rel
        p.mkdir(parents=True, exist_ok=True)
        return p

    def rel(self, abs_path: Path | str) -> str:
        return str(Path(abs_path).resolve().relative_to(self.path.resolve())).replace("\\", "/")

    def abs(self, rel_path: str) -> Path:
        return (self.path / rel_path).resolve()

    def log(self, step: int | None, message: str) -> None:
        entry = {"t": now(), "step": step, "msg": str(message)[:800]}
        self.data.setdefault("logs", []).append(entry)
        self.data["logs"] = self.data["logs"][-400:]
        logfile = self.path / "logs" / datetime.now().strftime("%Y%m%d.log")
        try:
            with open(logfile, "a", encoding="utf-8") as fh:
                fh.write(f"[{iso()}] [step{step or '-'}] {message}\n")
        except Exception:
            pass

    # ---------------------------------------------------------------- steps
    def step(self, n: int) -> dict:
        return self.data.setdefault("steps", {}).setdefault(str(n), {"status": "idle", "progress": 0})

    def set_step(self, n: int, **fields) -> dict:
        st = self.step(n)
        st.update(fields)
        st["updated_at"] = now()
        self.save()
        return st

    # ------------------------------------------------------------- problems
    def clear_problems(self, step: int | None = None) -> None:
        if step is None:
            self.data["problems"] = []
        else:
            self.data["problems"] = [
                p for p in (self.data.get("problems") or [])
                if int(p.get("step") or 0) != int(step)
            ]
        self.save()

    def add_problem(self, step: int, kind: str, message: str) -> None:
        """Anything the user must know about, instead of hiding it in a JSON file."""
        items = self.data.setdefault("problems", [])
        entry = {"step": int(step), "kind": str(kind), "message": str(message)[:400], "at": now()}
        items.append(entry)
        self.data["problems"] = items[-40:]
        self.save()

    def invalidate_from(self, n: int) -> None:
        """Later steps that produced content become stale when an earlier one changes."""
        for later in range(n + 1, 7):
            st = self.step(later)
            if st.get("status") in ("done", "stale"):
                st["status"] = "stale"
                st["stale_from"] = n
                st["updated_at"] = now()
        self.save()

    def overall_progress(self) -> int:
        total = 0.0
        for n, weight in STEP_WEIGHTS.items():
            st = self.step(n)
            pct = 100.0 if st.get("status") == "done" else float(st.get("progress") or 0)
            total += weight * pct / 100.0
        return int(round(total))

    def can_start(self, n: int) -> tuple[bool, str]:
        if n == 1:
            if not self.data.get("description"):
                return False, "先写下场景描述"
            return True, ""
        if n == 2:
            if not self.data.get("selected_image"):
                return False, "先在第 1 步选一张场景图"
            return True, ""
        if n == 3:
            if self.step(2).get("status") not in ("done", "stale") and not self.data.get("layout", {}).get("objects"):
                return False, "先完成第 2 步简模搭建"
            return True, ""
        if n == 4:
            if not self.data.get("models"):
                return False, "先完成第 3 步模型替换"
            return True, ""
        if n == 5:
            # parts are optional: a scene may be just the massing models and the
            # parametric shell(s), so step 5 must not be locked when step 4 is empty
            lay = self.data.get("layout") or {}
            has_shell = bool(lay.get("shell") or lay.get("shells"))
            if not self.data.get("models") and not has_shell and not (self.data.get("hero") or {}).get("file"):
                return False, "先完成第 3 步模型替换（或至少有一个外壳）"
            return True, ""
        if n == 6:
            if not self.data.get("integrated"):
                return False, "先完成第 5 步场景融合"
            return True, ""
        return True, ""

    def step_state(self, n: int) -> dict:
        st = self.step(n)
        ok, reason = self.can_start(n)
        locked = not ok and st.get("status") in ("idle", None)
        return {
            "n": n,
            "key": STEP_KEYS[n],
            "label": STEP_LABELS[n],
            "status": st.get("status", "idle"),
            "progress": st.get("progress", 0),
            "summary": st.get("summary", ""),
            "error": st.get("error", ""),
            "updated_at": st.get("updated_at", 0),
            "locked": locked,
            "lock_reason": "" if ok else reason,
        }

    # ------------------------------------------------------------------ jobs
    def jobs_path(self) -> Path:
        return self.path / "jobs.json"

    def jobs_save(self, data: dict) -> None:
        _write_json(self.jobs_path(), data)

    def jobs_load(self) -> dict:
        return _read_json(self.jobs_path(), {})

    def add_job(self, job: dict) -> None:
        data = self.jobs_load()
        data[job["id"]] = job
        order = self.data.setdefault("job_order", [])
        if job["id"] not in order:
            order.append(job["id"])
        self.data["job_order"] = order[-60:]
        # keep jobs file bounded
        keep = self.data["job_order"]
        data = {k: v for k, v in data.items() if k in keep}
        self.jobs_save(data)
        self.save()

    def update_job(self, job: dict, force: bool = False) -> None:
        t = time.time()
        if not force and t - self._jobs_dirty < 0.7:
            return
        self._jobs_dirty = t
        data = self.jobs_load()
        data[job["id"]] = job
        self.jobs_save(data)

    def jobs_list(self) -> list[dict]:
        data = self.jobs_load()
        order = self.data.get("job_order", [])
        jobs = [data.get(jid) for jid in order if data.get(jid)]
        jobs += [j for k, j in data.items() if k not in order]
        return jobs[-40:]

    def get_job(self, job_id: str) -> dict | None:
        return self.jobs_load().get(job_id)

    # --------------------------------------------------------------- backups
    def backup(self, tag: str, include: list[str] | None = None) -> Path:
        include = include or [
            "project.json",
            "jobs.json",
            "images",
            "models/blockout",
            "textures",
        ]
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        target = self.path / "backups" / f"{stamp}_{re.sub(r'[^A-Za-z0-9_-]+', '-', tag)[:40]}.zip"
        target.parent.mkdir(parents=True, exist_ok=True)
        max_file = 80 * 1024 * 1024  # geometry blobs are regenerated, do not hoard them
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
            for rel in include:
                p = self.path / rel
                if p.is_file():
                    zf.write(p, rel)
                elif p.is_dir():
                    for f in p.rglob("*"):
                        if not f.is_file():
                            continue
                        if "temp" in f.parts:
                            continue
                        try:
                            if f.stat().st_size > max_file:
                                continue
                        except OSError:
                            continue
                        zf.write(f, str(f.relative_to(self.path)))
        # keep the three newest archives so backups cannot eat the disk
        try:
            old = sorted(target.parent.glob("*.zip"), key=lambda x: x.stat().st_mtime, reverse=True)[3:]
            for f in old:
                f.unlink(missing_ok=True)
        except OSError:
            pass
        return target

    # -------------------------------------------------------------- snapshot
    def public(self, include_jobs: bool = True) -> dict:
        d = dict(self.data)
        d["steps_view"] = [self.step_state(n) for n in range(1, 7)]
        d["overall"] = self.overall_progress()
        d["jobs"] = self.jobs_list() if include_jobs else []
        d.pop("logs", None)
        return d


def list_projects(root: Path | None = None) -> list[dict]:
    base = root or config.projects_root()
    out = []
    for folder in sorted(base.iterdir() if base.is_dir() else [], key=lambda p: p.name, reverse=True):
        state = folder / "project.json"
        if not state.is_file():
            continue
        data = _read_json(state, {})
        proj = Project(folder, data)
        out.append(
            {
                "id": data.get("id", folder.name),
                "name": data.get("name", folder.name),
                "description": (data.get("description") or "")[:120],
                "overall": proj.overall_progress(),
                "steps": [proj.step_state(n) for n in range(1, 7)],
                "updated_at": data.get("updated_at", 0),
                "created_at": data.get("created_at", 0),
                "thumb": (data.get("selected_image") or {}).get("file") if isinstance(data.get("selected_image"), dict) else data.get("selected_image"),
                "counts": {
                    "images": len(data.get("images", [])),
                    "models": len(data.get("models", [])),
                    "parts": len(data.get("parts", [])),
                },
            }
        )
    return out
