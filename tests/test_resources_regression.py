"""Local service ownership tests. Never launch, inspect or stop real services."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scene_forge import config
from scene_forge.providers import resources


def child(pid):
    proc = Mock(pid=pid)
    proc.poll.return_value = None
    proc.wait.return_value = 0
    return proc


class ResourceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "main.py").touch()
        self.settings = {"env": {"comfy_dir": str(root), "comfy_url": "http://127.0.0.1:8188"}}
        self.enterContext(patch.object(config, "APP_ROOT", root))
        self.enterContext(patch.object(config, "_COMFY_STAMP", root / "logs" / "boot.stamp"))
        self.reachable = self.enterContext(patch.object(config, "_comfy_reachable", return_value=False))
        self.enterContext(patch.object(resources, "_MANAGED", {}))
        self.enterContext(patch.object(resources, "LAST", {}))
        self.enterContext(patch.object(resources, "_HISTORY", []))
        self.enterContext(patch.object(resources, "vram", return_value=None))
        self.scan = self.enterContext(patch.object(resources, "_ps_list", return_value=[]))
        self.unload = self.enterContext(patch.object(resources, "_unload_ollama"))
        self.popen = self.enterContext(patch.object(subprocess, "Popen", return_value=child(12345)))
        self.run = self.enterContext(patch.object(subprocess, "run"))

    def test_external_processes_visible_but_never_stopped(self):
        self.scan.return_value = [
            {"pid": 1001, "cmd": "python D:/ComfyUI/main.py"},
            {"pid": 1002, "cmd": "python D:/Hunyuan3D/api_server.py"},
        ]
        self.assertEqual(resources.running(), {"comfy": True, "hunyuan": True})
        for want in ("comfy", "hunyuan", "none"):
            self.assertEqual(resources.bring(self.settings, want)["killed"], [])
        self.run.assert_not_called()
        self.popen.assert_not_called()
        self.unload.assert_not_called()

    def test_ollama_unload_requires_explicit_opt_in(self):
        self.assertFalse(config.DEFAULT_SETTINGS["env"]["allow_ollama_unload"])
        for value in ("false", False, None):
            self.settings["env"]["allow_ollama_unload"] = value
            resources.bring(self.settings, "comfy")
        self.unload.assert_not_called()
        self.settings["env"]["allow_ollama_unload"] = True
        resources.bring(self.settings, "hunyuan")
        self.unload.assert_called_once_with(self.settings)

    def test_handoff_stops_only_the_registered_handle(self):
        comfy, hunyuan = child(1001), child(1002)
        resources.register("comfy", comfy)
        resources.register("hunyuan", hunyuan)
        self.assertEqual(resources.bring(self.settings, "comfy")["killed"], ["hunyuan"])
        hunyuan.terminate.assert_called_once_with()
        hunyuan.wait.assert_called_once()
        comfy.terminate.assert_not_called()
        self.assertEqual(resources.managed_pid("comfy"), 1001)
        self.assertIsNone(resources.managed_pid("hunyuan"))
        self.assertEqual(resources.stop("hunyuan"), 0)
        self.scan.assert_not_called()
        self.run.assert_not_called()

    def test_exited_child_and_reused_pid_are_never_stopped(self):
        proc = child(1001)
        resources.register("comfy", proc)
        proc.poll.return_value = 0
        self.scan.return_value = [{"pid": 1001, "cmd": "python D:/ComfyUI/main.py"}]
        self.assertEqual(resources.stop("comfy"), 0)
        self.assertIsNone(resources.managed_pid("comfy"))
        proc.terminate.assert_not_called()
        self.run.assert_not_called()
        with self.assertRaises(ValueError):
            resources.register("comfy", child(os.getpid()))
        with self.assertRaises(ValueError):
            resources.register("unknown", child(1001))

    def test_cold_boot_race_reuses_registered_child_when_inventory_is_empty(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(config.launch_comfy, [self.settings] * 8))
        self.assertTrue(all(r["ok"] and r["booting"] and r["pids"] == [12345] for r in results))
        self.popen.assert_called_once()
        self.assertEqual(resources.managed_pid("comfy"), 12345)

    def test_hunyuan_launch_uses_the_same_ownership_guard(self):
        from scene_forge.providers import modelgen

        self.settings["env"]["hunyuan_dir"] = str(config.APP_ROOT)
        with patch.object(Path, "is_file", return_value=True), \
                patch.object(modelgen.requests, "get", return_value=Mock(status_code=200)):
            self.scan.return_value = [{"pid": 4242, "cmd": "python D:/Hunyuan3D/api_server.py"}]
            self.assertTrue(modelgen.ensure_hunyuan(self.settings))
            self.popen.assert_not_called()
            self.scan.return_value = []
            self.assertTrue(modelgen.ensure_hunyuan(self.settings))
            self.assertTrue(modelgen.ensure_hunyuan(self.settings))
        self.popen.assert_called_once()
        self.assertEqual(resources.managed_pid("hunyuan"), 12345)

    def test_restarted_workbench_does_not_take_ownership(self):
        self.scan.return_value = [{"pid": 4242, "cmd": "python D:/ComfyUI/main.py"}]
        with patch.object(config, "_comfy_boot_age", return_value=30):
            self.assertTrue(config.launch_comfy(self.settings)["booting"])
            self.assertFalse(config.launch_comfy(self.settings, force_restart=True)["ok"])
        with patch.object(config, "_comfy_boot_age", return_value=config.COMFY_BOOT_GRACE + 1):
            self.assertFalse(config.launch_comfy(self.settings)["ok"])
        self.run.assert_not_called()
        self.popen.assert_not_called()

    def test_failed_shutdown_prevents_duplicate_restart(self):
        proc = child(2001)
        resources.register("comfy", proc)
        proc.wait.side_effect = subprocess.TimeoutExpired("mock", 15)
        self.assertFalse(config.launch_comfy(self.settings, force_restart=True)["ok"])
        self.popen.assert_not_called()
        self.assertEqual(resources.managed_pid("comfy"), 2001)
        proc.wait.side_effect = None
        self.assertTrue(config.launch_comfy(self.settings, force_restart=True)["ok"])
        self.popen.assert_called_once()
        self.assertEqual(resources.managed_pid("comfy"), 12345)

    def test_remote_endpoint_is_reused_or_reported_without_local_launch(self):
        self.settings["env"]["comfy_url"] = "https://render.example.org"
        self.assertFalse(config.launch_comfy(self.settings)["ok"])
        self.reachable.return_value = True
        self.assertTrue(config.launch_comfy(self.settings)["ok"])
        self.popen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
