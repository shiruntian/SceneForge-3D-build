"""Job lifecycle tests with isolated project files and no model providers."""
from __future__ import annotations

import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scene_forge import jobs, store


class JobManagerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.project = store.Project.create("任务回归", "", root=self.root)
        self.pid = self.project.data["id"]
        self.manager = jobs.JobManager()

    def check_finished(self, job, status):
        self.assertEqual(job.status, status)
        self.assertIs(self.manager.get(job.id), job)
        self.assertFalse(self.manager.active_for(self.pid))
        self.assertGreaterEqual(job.ended_at, job.started_at)
        self.assertEqual(self.project.get_job(job.id), job.snapshot())

    def test_inline_result_and_exception_are_persisted(self):
        caller = threading.get_ident()
        job = self.manager.start(self.project, 3, "models", "建模",
                                 lambda j: {"caller": threading.get_ident()}, total=1, wait=True)
        self.check_finished(job, "done")
        self.assertEqual(job.result["caller"], caller)
        self.assertEqual(job.percent, 100)
        self.assertEqual(self.project.step(3)["status"], "done")

        def fail(job):
            job.say("开始处理")
            raise ValueError("网格无效")

        job = self.manager.start(self.project, 3, "models", "建模", fail, wait=True)
        self.check_finished(job, "error")
        self.assertEqual(job.error, "网格无效")
        self.assertEqual(self.project.step(3)["status"], "error")

    def test_independent_assets_do_not_change_scene_progress(self):
        self.project.set_step(3, status="done", progress=100, summary="原场景")
        before = dict(self.project.step(3))

        def cancel(job):
            job.cancel()
            job.checkpoint()

        def fail(job):
            raise RuntimeError("单体失败")

        for status, target in (("done", lambda j: {"glb": "asset.glb"}),
                               ("cancelled", cancel), ("error", fail)):
            with self.subTest(status=status):
                job = self.manager.start(self.project, 3, "single-model", "单体", target, wait=True)
                self.check_finished(job, status)
                self.assertEqual(store.Project.load(self.pid, self.root).step(3), before)

    def test_partial_failure_keeps_details_and_pipeline_progress(self):
        for step, kind in ((3, "models"), (4, "parts")):
            with self.subTest(step=step):
                def partial(job):
                    if step == 4:
                        self.project.set_step(4, status="error", progress=50, error="失败：p02")
                    return {"summary": "部分完成", "failed": ["p02"], "built": 1}

                job = self.manager.start(self.project, step, kind, "建模", partial, wait=True)
                self.check_finished(job, "error")
                self.assertIn("p02", job.error)
                self.assertEqual(job.result["built"], 1)
                self.assertEqual(self.project.step(step)["status"], "error")
        self.assertEqual(self.project.step(4)["progress"], 50)

    def test_part_planning_and_subset_build_leave_remaining_parts_pending(self):
        for kind in ("parts-plan", "part"):
            with self.subTest(kind=kind):
                def plan(job):
                    self.project.set_step(4, status="planned", summary="待建模", progress=25)
                    return {"summary": "本次任务已完成", "failed": []}

                job = self.manager.start(self.project, 4, kind, "零件", plan, wait=True)
                self.check_finished(job, "done")
                state = self.project.step(4)
                self.assertEqual((state["status"], state["summary"], state["progress"]),
                                 ("planned", "待建模", 25))

    def test_async_reservation_is_shared_with_inline_calls_until_persisted(self):
        entered = threading.Event()
        release = threading.Event()
        update = self.project.update_job

        def delayed_write(snapshot, force=False):
            if force and snapshot["status"] == "done":
                entered.set()
                release.wait(5)
            update(snapshot, force=force)

        with patch.object(self.project, "update_job", side_effect=delayed_write):
            job = self.manager.start(self.project, 3, "single-model", "单体", lambda j: {})
            try:
                self.assertTrue(entered.wait(3))
                thread = self.manager._threads[job.id]
                other = store.Project.load(self.pid, self.root)
                for wait in (False, True):
                    with self.assertRaisesRegex(RuntimeError, job.id):
                        self.manager.start(other, 3, "models", "重复任务", lambda j: {}, wait=wait)
            finally:
                release.set()
            thread.join(3)
        self.check_finished(job, "done")
        self.assertEqual(self.project.step(3)["status"], "idle")
        retry = self.manager.start(self.project, 3, "models", "重试", lambda j: {}, wait=True)
        self.check_finished(retry, "done")

    def test_failed_startup_releases_reservation(self):
        with patch.object(self.project, "add_job", side_effect=OSError("不可写")):
            with self.assertRaisesRegex(OSError, "不可写"):
                self.manager.start(self.project, 3, "models", "失败", lambda j: {})
        self.assertFalse(self.manager.active_for(self.pid))
        with patch.object(threading.Thread, "start", side_effect=RuntimeError("无法启动线程")):
            with self.assertRaisesRegex(RuntimeError, "无法启动线程"):
                self.manager.start(self.project, 3, "models", "失败", lambda j: {})
        self.assertFalse(self.manager.active_for(self.pid))
        self.assertEqual(self.project.step(3)["status"], "error")
        job = self.manager.start(self.project, 3, "models", "重试", lambda j: {}, wait=True)
        self.check_finished(job, "done")

    def test_inline_execution_rejects_overlapping_starts_on_same_project(self):
        def target(job):
            with self.assertRaisesRegex(RuntimeError, job.id):
                self.manager.start(self.project, 3, "models", "重叠", lambda j: {})
            other = store.Project.create("独立工程", "", root=self.root)
            other_job = self.manager.start(other, 3, "models", "正常", lambda j: {}, wait=True)
            return {"other": other_job.status}

        job = self.manager.start(self.project, 1, "auto", "自动", target, wait=True)
        self.check_finished(job, "done")
        self.assertEqual(job.result["other"], "done")
        self.assertEqual(self.project.step(1)["status"], "idle")


if __name__ == "__main__":
    unittest.main()
