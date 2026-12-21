"""Offline routing/queue regressions. No network, model loads or real projects."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import patch

from scene_forge import asset_preflight as pf
from scene_forge import prebuild


class PrebuildTests(unittest.TestCase):
    def test_uninstalled_trellis_never_starts_reference_generation(self):
        with (patch.object(prebuild.presets, "lookup", return_value=None),
              patch.object(prebuild.modelgen, "trellis_installed", return_value=(False, "missing weights")),
              patch.object(prebuild.modelgen, "generate_reference") as render):
            with self.assertRaisesRegex(RuntimeError, "missing weights"):
                prebuild.prebuild_one({}, "cedar")
            render.assert_not_called()

    def test_dry_run_and_live_limit_skip_cached_entries(self):
        with (patch.object(prebuild.presets, "lookup", side_effect=lambda name: name == "cedar"),
              patch.object(prebuild.presets, "stats", return_value={"ready": 1, "total": 3}),
              patch.object(prebuild.config, "load_settings", return_value={}),
              patch.object(prebuild, "prebuild_one", return_value={"status": "built"}) as build,
              redirect_stdout(io.StringIO()) as output):
            args = ["--only", "cedar,fir,pine", "--limit", "2", "--ai-limit", "1"]
            self.assertEqual(prebuild.main(args + ["--dry-run"]), 0)
            self.assertEqual(json.loads(output.getvalue())["ids"], ["fir"])
            build.assert_not_called()
            self.assertEqual(prebuild.main(args), 0)
            build.assert_called_once_with({}, "fir", False)

    def test_empty_selection_cannot_launch_every_species(self):
        with (patch.object(prebuild, "prebuild_one") as build, redirect_stderr(io.StringIO()),
              patch.object(prebuild.presets, "stats", return_value={"ready": 0, "total": 3})):
            prebuild.prebuild({}, only=[], log=lambda _: None)
            for args in (["--only", ", "], ["--all", "--ai-limit", "-1"], ["--catalog", "--only", "fir"]):
                with self.assertRaises(SystemExit):
                    prebuild.main(args)
            build.assert_not_called()

    def test_cheap_gap_fill_does_not_run_ai(self):
        rows = [{"mode": "species", "status": "missing", "asset": "tree/shrub"},
                {"mode": "species", "status": "substitute", "asset": "tree/broadleaf"}]
        with patch.object(pf.subprocess, "run") as run, redirect_stdout(io.StringIO()):
            self.assertEqual(pf._build_gaps([{"rows": rows}] * 2, {}), 1)
            self.assertEqual(run.call_args.args[0][2:], ["scene_forge.asset_fetch", "--species", "broadleaf"])
            self.assertEqual(run.call_count, 1)


class PreflightTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.settings = {
            "env": {"comfy_dir": tmp.name, "library_dir": tmp.name},
            "steps": {"3": {"provider": "trellis"}, "4": {"provider": "procedural"}},
        }
        self.obj = {"id": "obj", "label": "test prop", "prim": "box", "size": [1, 1, 1]}
        self.data = {"layout": {"objects": [self.obj]}}
        self.enterContext(patch.object(pf.catalog, "match_scored", return_value=[]))
        self.enterContext(patch.object(pf.presets, "available", return_value={}))
        self.probe = self.enterContext(patch.object(pf.modelgen, "provider_ready",
                                                   side_effect=AssertionError("unexpected service probe")))

    def scan(self, **params):
        (self.path / "project.json").write_text(json.dumps(self.data), encoding="utf-8")
        return pf.scan(self.path, self.settings, params)

    def test_native_and_structural_do_not_need_gpu(self):
        self.data["layout"]["objects"] = [
            {**self.obj, "prim": prim, "id": prim} for prim in ("sphere", "pole", "wall", "terrain", "plane")]
        with patch.object(pf, "_provider_ready") as probe:
            report = self.scan()
            probe.assert_not_called()
        self.assertEqual(report["counts"], {"ready": 5})
        self.assertEqual(report["roi_summary"]["gpu_generate_slots"], 0)

    def test_catalog_uses_best_ready_match_unless_reference_or_disabled(self):
        hits = [(pf.MIN_SCORE + 2, {"id": "missing"}), (pf.MIN_SCORE, {"id": "ready"})]
        with (patch.object(pf.catalog, "match_scored", return_value=hits),
              patch.object(pf.catalog, "lookup", side_effect=lambda aid: {"model": "ok.glb"} if aid == "ready" else None)):
            self.assertEqual(self.scan()["rows"][0]["asset"], "ready")
            self.assertEqual(self.scan(use_catalog=False)["rows"][0]["mode"], "generate")
            (self.path / "ref.png").write_bytes(b"X" * 1024)
            self.data["aux_uploads"] = [{"target_object_id": "obj", "id": "ref_01", "file": "ref.png"}]
            report = self.scan()
            self.assertEqual(report["rows"][0]["mode"], "generate")
            self.assertEqual(report["roi_summary"]["gpu_generate_slots"], 1)
            self.assertFalse(report["provider_ready"])  # empty Comfy directory, no weights
            self.assertEqual(self.scan(provider="procedural")["roi_summary"]["gpu_generate_slots"], 0)
            self.probe.assert_not_called()

    def test_parts_and_optional_hero_have_separate_costs(self):
        (self.path / "hero.png").write_bytes(b"X" * 1024)
        self.data["selected_image"] = {"file": "hero.png"}
        self.data["layout"]["shell"] = {"source_id": "obj", "width": 4, "depth": 4}
        self.data["parts"] = [{"id": "p", "name": "test part"}]
        self.settings["steps"]["4"]["provider"] = "tripo"
        with patch.object(pf, "_provider_ready", return_value=(True, "")):
            report = self.scan()
            self.assertEqual(report["blocking"], 1)
            self.assertEqual(report["roi_summary"]["instant_slots"], 1)
            self.assertEqual(report["roi_summary"]["gpu_generate_slots"], 1)
            self.assertEqual(report["roi_summary"]["cloud_generate_slots"], 1)
            self.assertEqual(self.scan(hero=False)["roi_summary"]["gpu_generate_slots"], 0)

    def test_missing_species_are_not_billable_gpu_jobs(self):
        self.obj.update(prim="foliage", species="shrub", size=[4, 4, 2])
        report = self.scan()
        self.assertEqual(report["rows"][0]["missing_species"], ["shrub"])
        self.assertEqual(report["blocking"], 1)
        self.assertEqual(report["roi_summary"]["instant_slots"], 0)
        self.assertEqual(report["roi_summary"]["gpu_generate_slots"], 0)
        (self.path / "shrub.glb").write_bytes(b"X" * 2048)
        self.data["prototypes"] = {"tree": "shrub.glb"}
        self.assertEqual(self.scan()["blocking"], 0)

    def test_thin_asset_is_blocked_before_gpu_work(self):
        self.obj["size"] = [0.01, 1, 1]
        report = self.scan()
        self.assertEqual(report["rows"][0]["status"], "fallback")
        self.assertEqual(report["roi_summary"]["gpu_generate_slots"], 0)

    def test_changed_reference_invalidates_finished_model(self):
        (self.path / "output.glb").write_bytes(b"X" * 2048)
        self.data["models"] = [{"id": "obj", "status": "done", "file": "output.glb"}]
        self.assertEqual(self.scan()["rows"][0]["mode"], "generated")
        (self.path / "ref.png").write_bytes(b"X" * 1024)
        self.data["aux_uploads"] = [{"target_object_id": "obj", "id": "ref_02", "file": "ref.png"}]
        self.assertEqual(self.scan()["rows"][0]["mode"], "generate")
        self.data["models"][0].update(reference_id="ref_02", provider="procedural")
        self.assertEqual(self.scan(provider="procedural")["rows"][0]["mode"], "generated")
        self.assertEqual(self.scan(provider="trellis")["rows"][0]["mode"], "generate")

    def test_scoped_regeneration_and_part_provider(self):
        self.data["layout"]["objects"].append({**self.obj, "id": "wall", "prim": "wall"})
        self.data["parts"] = [{"id": "detail", "name": "test part"}]
        self.settings["steps"]["4"]["provider"] = "trellis"
        report = self.scan(model_ids=["wall"], part_provider="procedural")
        self.assertEqual(report["objects"], 1)
        self.assertEqual(report["rows"][0]["mode"], "exact")
        self.assertEqual(report["roi_summary"]["gpu_generate_slots"], 0)
        report = self.scan(model_ids=["wall"], force_ai=True)
        self.assertEqual(report["roi_summary"]["gpu_generate_slots"], 2)
        for selection in ([], ["typo"]):
            with self.assertRaises(ValueError):
                self.scan(model_ids=selection)

    def test_real_cross_project_cache_key_tracks_face_budget(self):
        cfg = self.settings["steps"]["3"]
        spec = pf.pipeline._model_spec(self.obj, self.data["layout"], cfg)
        opts = pf.pipeline._generation_options(cfg, 4000, False)
        key = pf.modelgen.asset_key(self.settings, "trellis", spec, "model", **opts)
        model = self.path / "cached.glb"
        model.write_bytes(b"X" * 2048)
        pf.library.store(self.settings, "model", key, model, None, {})
        self.assertEqual(self.scan()["rows"][0]["mode"], "library")
        self.assertEqual(self.scan(force=True)["rows"][0]["mode"], "generate")
        self.assertEqual(self.scan(faces=8000)["rows"][0]["mode"], "generate")

    def test_locked_view_is_advisory_only(self):
        self.obj.update(pos=[0, 3, 1])
        self.data["layout"]["objects"].append({**self.obj, "id": "far", "pos": [0, 300, 1]})
        camera = {"position": [0, 0, 1], "look_at": [0, 3, 1], "lock": True, "fov": 60}
        self.data["layout"]["camera"] = camera
        report = self.scan()
        self.assertGreater(report["rows"][0]["projected_bbox_pct"], 0)
        self.assertNotIn("projected_bbox_pct", report["rows"][1])
        self.assertEqual(report["roi_summary"]["gpu_generate_slots"], 2)
        camera["lock"] = False
        self.assertNotIn("projected_bbox_pct", self.scan()["rows"][0])

    def test_explicit_hero_requires_shell_and_reference(self):
        report = self.scan(model_ids=["hero"], hero=True)
        self.assertTrue(report["hero_issue"])
        self.assertEqual(report["blocking"], 1)
        self.assertEqual(report["roi_summary"]["gpu_generate_slots"], 0)


if __name__ == "__main__":
    unittest.main()
