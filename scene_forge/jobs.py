"""Cooperative job runner: progress, pause/resume, cancel, persisted state.

A job runs in a daemon thread; the pipeline calls job.checkpoint() between
items, which is where pause and cancel take effect. Progress and logs are
persisted into the project so a paused or interrupted job survives a restart.
"""
from __future__ import annotations

import threading
import time
import traceback
import uuid
from typing import Callable


class JobCancelled(Exception):
    pass


class Job:
    def __init__(self, project, step: int, kind: str, title: str, total: int = 0):
        self.project = project
        self.id = "job-" + uuid.uuid4().hex[:10]
        self.step = step
        self.kind = kind
        self.title = title
        self.status = "running"
        self.total = int(total or 0)
        self.done = 0
        self.message = ""
        self.started_at = time.time()
        self.ended_at = 0.0
        self.log: list[str] = []
        self.result: dict = {}
        self.error = ""
        self.meta: dict = {}
        self._pause = threading.Event()
        self._pause.set()
        self._cancel = threading.Event()
        self._lock = threading.Lock()
        self._last_persist = 0.0

    # ------------------------------------------------------------- control
    def pause(self) -> None:
        self._pause.clear()
        if self.status == "running":
            self.status = "paused"
            self.say("已暂停，等待继续")
        self.persist(force=True)

    def resume(self) -> None:
        self._pause.set()
        if self.status == "paused":
            self.status = "running"
            self.say("继续执行")
        self.persist(force=True)

    def cancel(self) -> None:
        self._cancel.set()
        self._pause.set()
        self.persist(force=True)

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def checkpoint(self) -> None:
        if self._cancel.is_set():
            raise JobCancelled()
        waited = 0.0
        while not self._pause.wait(0.25):
            waited += 0.25
            if self._cancel.is_set():
                raise JobCancelled()
            if waited > 2 and self.status == "running":
                self.status = "paused"
                self.persist(force=True)
        if self.status == "paused":
            self.status = "running"
            self.persist(force=True)
        if self._cancel.is_set():
            raise JobCancelled()

    # ------------------------------------------------------------ reporting
    def say(self, message: str) -> None:
        line = f"[{time.strftime('%H:%M:%S')}] {message}"
        with self._lock:
            self.log.append(line[:500])
            self.log = self.log[-300:]
        self.message = str(message)[:200]
        self.persist()

    def advance(self, message: str | None = None, total: int | None = None) -> None:
        self.done += 1
        if total is not None:
            self.total = int(total)
        if message:
            self.message = str(message)[:200]
            self.say(message)
        else:
            self.persist()

    def set_progress(self, done: int, total: int, message: str | None = None) -> None:
        self.done = int(done)
        self.total = int(total)
        if message:
            self.say(message)
        self.persist(force=True)

    @property
    def percent(self) -> float:
        if self.total <= 0:
            return 0.0 if self.status in ("running", "queued") else 100.0
        return round(min(100.0, 100.0 * self.done / self.total), 1)

    @property
    def elapsed(self) -> float:
        end = self.ended_at or time.time()
        return round(end - self.started_at, 1)

    # ------------------------------------------------------------ persistence
    def snapshot(self) -> dict:
        return {
            "id": self.id,
            "project": self.project.data.get("id"),
            "step": self.step,
            "kind": self.kind,
            "title": self.title,
            "status": self.status,
            "total": self.total,
            "done": self.done,
            "percent": self.percent,
            "message": self.message,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "elapsed": self.elapsed,
            "log": self.log[-120:],
            "error": self.error,
            "result": self.result,
        }

    def persist(self, force: bool = False) -> None:
        # Control requests and the worker both write the same jobs.json.tmp.
        with self._lock:
            now = time.time()
            if not force and now - self._last_persist < 1.2:
                return
            self._last_persist = now
            try:
                self.project.update_job(self.snapshot(), force=force)
            except Exception:
                pass


class JobManager:
    def __init__(self):
        self._jobs: dict[str, Job] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._active: dict[str, Job] = {}
        self._lock = threading.Lock()

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def active_for(self, project_id: str) -> list[Job]:
        with self._lock:
            job = self._active.get(project_id)
            return [job] if job else []

    def start(self, project, step: int, kind: str, title: str, target: Callable[[Job], dict],
              total: int = 0, *, wait: bool = False) -> Job:
        """Reserve one project until its final snapshot is written, also for inline calls."""
        job = Job(project, step, kind, title, total)
        pid = project.data["id"]
        # Auto owns all six step states. An independent asset only uses job storage.
        manages_step = kind not in ("auto", "single-model")
        with self._lock:
            active = self._active.get(pid)
            if active:
                raise RuntimeError(f"该工程已有正在进行的任务：{active.title}（job_id={active.id}）")
            self._active[pid] = job
            self._jobs[job.id] = job

        def release() -> None:
            with self._lock:
                self._threads.pop(job.id, None)
                self._active.pop(pid, None)

        def runner() -> None:
            try:
                job.checkpoint()
                result = target(job) or {}
                job.result = result if isinstance(result, dict) else {"value": result}
                if manages_step:
                    state = project.step(step)
                    failed = job.result.get("failed") if step in (3, 4) else None
                    if failed or state.get("status") == "error":
                        detail = "失败：" + ", ".join(map(str, failed)) if failed else "任务未完成"
                        job.status = "error"
                        job.error = (state.get("error") or detail)[:600]
                        job.say(job.error)
                        if state.get("status") != "error":
                            project.set_step(step, status="error", progress=job.percent, error=job.error)
                        return
                    # Planning or building just a subset can succeed while step 4
                    # still has unbuilt parts. Keep the pipeline's summary and progress.
                    if state.get("status") != "planned":
                        project.set_step(step, status="done", progress=100,
                                         summary=job.result.get("summary") or title,
                                         finished_at=time.time())
                job.status = "done"
                job.done = job.total or job.done
                job.say("完成，用时 %.1fs" % job.elapsed)
            except JobCancelled:
                job.status = "cancelled"
                job.say("已取消")
                if manages_step:
                    project.set_step(step, status="paused", progress=job.percent,
                                     summary="已取消 · 可从断点继续")
            except Exception as exc:  # noqa: BLE001
                job.status = "error"
                job.error = str(exc)[:600]
                job.say("失败：" + str(exc)[:300])
                project.log(step, "任务失败：" + traceback.format_exc()[-1200:])
                if manages_step:
                    project.set_step(step, status="error", progress=job.percent, error=str(exc)[:400])
            finally:
                job.ended_at = time.time()
                job.persist(force=True)
                release()

        step_started = False
        try:
            project.add_job(job.snapshot())
            if manages_step:
                project.set_step(step, status="running", progress=0, error="", summary=title)
                step_started = True
            job.say("开始：" + title)
            if not wait:
                thread = threading.Thread(target=runner, name=job.id, daemon=True)
                with self._lock:
                    self._threads[job.id] = thread
                thread.start()
        except Exception as exc:
            job.status = "error"
            job.error = str(exc)[:600]
            job.ended_at = time.time()
            try:
                job.persist(force=True)
                if step_started:
                    project.set_step(step, status="error", error=job.error)
            finally:
                release()
            raise
        if wait:
            runner()
        return job

    def stop_all(self) -> None:
        with self._lock:
            jobs = list(self._active.values())
        for job in jobs:
            if job.status in ("running", "paused"):
                job.cancel()


def recover_interrupted(project) -> None:
    """Jobs that were running when the server died become resumable."""
    data = project.jobs_load()
    changed = False
    for jid, job in data.items():
        if job.get("status") in ("running", "paused"):
            job["status"] = "interrupted"
            job["message"] = "服务重启，任务已中断，可从断点继续"
            job["ended_at"] = job.get("ended_at") or time.time()
            changed = True
    if changed:
        project.jobs_save(data)
    # a step left on "running" without a live job would look stuck forever in
    # the UI (and block nothing, but confuse everything): mark it interrupted
    for n, state in (project.data.get("steps") or {}).items():
        if (state or {}).get("status") == "running":
            state["status"] = "interrupted"
            state["summary"] = state.get("summary") or "服务重启，任务已中断，可继续"
            project.data.setdefault("steps", {})[n] = state
            changed = True
    if changed:
        project.save()
