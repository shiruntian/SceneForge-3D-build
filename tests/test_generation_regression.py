"""Offline generation, cache and integration checks. No running 3D services needed."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scene_forge import library, pipeline, store
from scene_forge.providers import comfyui_workflow, modelgen


class GenerationRegression(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.settings = {"env": {"library_dir": str(self.root / "library"), "comfy_mode": "never"},
                         "providers": {"trellis": {"faces": 80000}}}
        self.project = store.Project.create("缓存验证", "", root=self.root)
        self.job = Mock(meta={})
        self.obj = {"id": "o01", "label": "figurine", "prim": "box", "material": "wood",
                    "size": [.10, .12, .15], "pos": [1, 2, 0], "rot": [0, 0, 0]}
        self.project.data["layout"] = {"objects": [self.obj]}
        self.ai = {"provider": "trellis", "hero": False, "use_catalog": False}
        self.mock(pipeline, "ensure_textures", return_value="")
        self.mock(pipeline, "_assemble_models_preview", return_value={})
        self.mock(pipeline.plans, "render_layout_map", return_value={})
        self.bring = self.mock(pipeline.resources, "bring")
        self.ensure = self.mock(modelgen.imagegen, "ensure_comfy", return_value=(False, "offline"))
        self.mock(modelgen, "requests")
        self.blender = self.mock(modelgen.blender_mod, "run", side_effect=self.render)

    def mock(self, target, attr, **kwargs):
        ctx = patch.object(target, attr, **kwargs)
        self.addCleanup(ctx.stop)
        return ctx.start()

    @staticmethod
    def render(settings, mode, args, **kwargs):
        if mode == "integrate":
            return {"object_count": 2}
        spec = json.loads(Path(args["spec"]).read_text(encoding="utf-8"))
        glb = Path(args["out-dir"]) / (spec["id"] + ".glb")
        glb.write_bytes(b"glTF" + b"0" * 2048)
        return {"glb": str(glb), "faces": 4000, "verts": 2400}

    def bind(self, target_id, content=b"A"):
        return pipeline.add_reference_media(self.project, role="detail", raw_bytes=content * 100,
                                            target_object_id=target_id)["record"]

    def mock_trellis(self):
        self.mock(modelgen, "trellis_installed", return_value=(True, ""))
        self.mock(modelgen, "provider_ready", return_value=(True, ""))
        return self.mock(modelgen, "_trellis_generate", return_value={"path": "raw.glb", "textured": True})

    def step3(self, **params):
        return pipeline.run_step3(self.project, self.settings, {**self.ai, **params}, self.job)

    def test_resume_images_does_not_claim_gpu_or_invalidate_later_steps(self):
        pipeline.import_scene_image(self.project, raw_bytes=b"A" * 100)
        self.project.set_step(5, status="done")
        prompt = self.mock(pipeline.planner, "english_scene_prompt")
        result = pipeline.run_step1(self.project, self.settings, {"count": 1}, self.job)
        self.assertEqual(result["images"], 1)
        self.assertEqual(self.project.step(5)["status"], "done")
        self.bring.assert_not_called()
        prompt.assert_not_called()

    def test_hunyuan_launch_tracks_only_our_child_and_respects_custom_port(self):
        env = self.settings["env"]
        env.update(hunyuan_dir=str(self.root), hunyuan_url="http://127.0.0.1:8123")
        for rel in ("Hunyuan3D-2.1/api_server.py", "python_standalone/python.exe"):
            (self.root / rel).parent.mkdir()
            (self.root / rel).touch()
        self.mock(modelgen.resources, "launch_lock", side_effect=nullcontext)
        self.mock(modelgen.resources, "managed_pid", return_value=None)
        self.mock(modelgen.resources, "_pids", side_effect=[[42], []])
        register = self.mock(modelgen.resources, "register")
        launch = self.mock(modelgen.subprocess, "Popen")
        modelgen.requests.get.return_value.status_code = 200
        self.assertTrue(modelgen.ensure_hunyuan(self.settings))
        launch.assert_not_called()
        self.assertTrue(modelgen.ensure_hunyuan(self.settings))
        self.assertIn("8123", launch.call_args.args[0])
        register.assert_called_once_with("hunyuan", launch.return_value)
        modelgen.free_comfy(self.settings)
        modelgen.requests.post.assert_not_called()

    def test_invalid_selection_and_failed_reference_do_not_generate_other_assets(self):
        with self.assertRaises(ValueError):
            self.step3(model_ids=[])
        with self.assertRaises(ValueError):
            self.step3(model_ids=["no_such_model"])
        part = pipeline.add_part(self.project, {"name": "watch"})
        self.mock(modelgen, "trellis_installed", return_value=(True, ""))
        self.mock(modelgen, "prepare_references", return_value={"failed": [part["id"]]})
        generate = self.mock(modelgen, "generate")
        result = pipeline.run_step4(self.project, self.settings, self.ai, self.job)
        self.assertEqual(result["failed"], [part["id"]])
        self.bring.assert_not_called()
        generate.assert_not_called()

    def test_procedural_mode_honors_texture_flag_and_rejects_broken_output(self):
        result = self.step3(provider="procedural", use_texture=False)
        path = self.project.abs(result["models"][0]["file"]).with_name("o01_spec.json")
        self.assertIs(json.loads(path.read_text(encoding="utf-8"))["use_texture"], False)
        with self.assertRaisesRegex(RuntimeError, "GLB"):
            pipeline._require_mesh({"glb": str(path)})

    def test_small_solid_is_not_flat_and_flat_rejection_does_not_start_gpu(self):
        self.assertFalse(modelgen.is_flat_asset(self.obj))
        self.assertTrue(modelgen.is_flat_asset({"prim": "plane", "size": [1, 1, 1]}))
        self.obj["size"] = [1, 2, .02]
        with self.assertRaisesRegex(RuntimeError, "薄片"):
            self.step3()
        self.bring.assert_not_called()
        self.ensure.assert_not_called()
        self.assertEqual(self.step3(strict_assets=False)["built"], 1)
        self.blender.assert_called_once()

    def test_provider_defaults_do_not_override_requested_trellis_faces_or_seed_zero(self):
        self.settings["env"]["comfy_dir"] = str(self.root)
        ref = self.root / "ref.png"
        ref.write_bytes(b"A")
        self.mock(modelgen, "trellis_ready", return_value=(True, ""))
        self.mock(modelgen, "_OBJ_INFO_CACHE", new={})
        convert = self.mock(comfyui_workflow, "ui_workflow_to_prompt", side_effect=RuntimeError("stop"))
        with self.assertRaisesRegex(RuntimeError, "stop"):
            modelgen._trellis_generate(self.settings, str(ref), {"faces": 3200, "seed": 0},
                                       self.root / "out.glb", self.job.say)
        tune = convert.call_args.args[2]
        self.assertEqual(tune["DecimateMesh"]["target_face_count"], 3200)
        self.assertEqual(tune["429"]["value"], 0)
        modelgen.requests.post.assert_not_called()

    def test_cache_key_tracks_upload_bytes_seed_prompt_and_effective_budget(self):
        ref = self.root / "ref.png"
        ref.write_bytes(b"A")

        def key(faces=5000, overrides=None, **attrs):
            return modelgen.asset_key(self.settings, "trellis", {**self.obj, **attrs}, "model",
                                      faces, True, False, overrides, ref_image=str(ref))

        initial = key()
        self.assertEqual(initial, key(overrides={"strict_assets": True}))
        self.assertNotEqual(initial, key(seed=0))
        self.assertNotEqual(initial, key(name="wooden owl"))
        self.assertNotEqual(initial, key(faces=7000))
        ref.write_bytes(b"B")
        self.assertNotEqual(initial, key())
        ref.unlink()
        with self.assertRaisesRegex(ValueError, "指定参考图"):
            key()

    def test_cached_mesh_and_parts_skip_entire_reference_and_provider_batch(self):
        part = pipeline.add_part(self.project, {"name": "badge"})
        layout = self.project.data["layout"]
        mesh = self.root / "cached.glb"
        mesh.write_bytes(b"glTF" + b"0" * 2048)
        for kind, spec in [("model", pipeline._model_spec(self.obj, layout, self.ai)),
                           ("part", pipeline._part_spec(part, layout, self.ai))]:
            options = pipeline._generation_options(self.ai, spec["faces"], False)
            key = modelgen.asset_key(self.settings, "trellis", spec, kind, **options)
            library.store(self.settings, kind, key, mesh, None, {"provider": "trellis"})
        ready = self.mock(modelgen, "provider_ready")
        prepare = self.mock(modelgen, "prepare_references")
        self.assertEqual(self.step3()["models"][0]["provider"], "library")
        pipeline.run_step4(self.project, self.settings, self.ai, self.job)
        self.assertEqual(part["provider"], "library")
        self.assertEqual(self.step3()["built"], 0)
        for function in [self.bring, self.ensure, self.blender, ready, prepare]:
            function.assert_not_called()

    def test_structure_aggregate_and_missing_output(self):
        self.obj["label"] = "独立木门"
        self.project.data["layout"]["objects"].append({**self.obj, "id": "o02", "label": "雪松林",
                                                     "size": [4, 4, 7]})
        result = self.step3()
        self.assertEqual([(m["id"], m["provider"]) for m in result["models"]], [("o01", "procedural")])
        self.assertEqual(self.step3()["built"], 0)
        self.project.abs(result["models"][0]["file"]).unlink()
        self.assertEqual(self.step3()["built"], 1)
        self.bring.assert_not_called()
        self.ensure.assert_not_called()

    def test_transform_reuse_and_material_or_prompt_invalidation(self):
        self.step3(provider="procedural")
        moved = {**self.obj, "pos": [9, 8, 0], "rot": [0, 0, 90]}
        self.assertEqual(pipeline.reconcile_models(self.project, {"objects": [moved]}), (1, 0))
        model = self.project.data["models"][0]
        self.assertEqual(model["pos"], moved["pos"])
        for patch_fields in ({"material": "metal"}, {"detail": "owl"}, {"user_desc": "gold"}):
            self.assertFalse(pipeline._model_current(self.project.path, model, {**moved, **patch_fields}))
        self.assertEqual(pipeline.reconcile_models(self.project, {"objects": [{**moved, "prim": "cone"}]}),
                         (0, 1))

    def test_explicit_reference_upgrades_procedural_and_survives_force(self):
        provider = self.mock_trellis()
        crop = self.mock(modelgen, "crop_reference")
        generate = self.mock(modelgen, "generate_reference")
        upload = self.bind("o01")
        self.step3(provider="procedural")
        self.assertEqual(self.step3()["built"], 1)
        self.assertEqual(provider.call_args.args[1], str(self.project.abs(upload["file"])))
        self.assertEqual(self.step3()["built"], 0)
        other = self.bind("o01", b"B")
        self.assertEqual(self.step3()["built"], 1)
        self.assertEqual(self.step3(force=True)["built"], 1)
        self.assertEqual(provider.call_args.args[1], str(self.project.abs(other["file"])))
        self.assertEqual(provider.call_count, 3)
        generate.assert_not_called()
        crop.assert_not_called()

    def test_hero_uses_dedicated_upload_without_scene_image(self):
        provider = self.mock_trellis()
        upload = self.bind("hero")
        self.project.data["layout"]["shells"] = [{"source_id": "o01", "width": 4, "depth": 3}]
        result = self.step3(hero=True, model_ids=["hero"], force=True, faces=3500)
        self.assertFalse(result["failed"])
        self.assertEqual(provider.call_args.args[1], str(self.project.abs(upload["file"])))
        self.assertEqual(provider.call_args.args[2]["faces"], 3500)
        self.assertEqual(self.project.data["hero"]["reference_id"], upload["id"])

    def test_bound_part_cannot_be_replaced_during_integration(self):
        provider = self.mock_trellis()
        part = pipeline.add_part(self.project, {"name": "木桶", "anchor": "o01"})
        upload = self.bind(part["id"])
        self.step3(provider="procedural")
        pipeline.run_step4(self.project, self.settings, {**self.ai, "use_catalog": True}, self.job)
        self.assertEqual(provider.call_args.args[1], str(self.project.abs(upload["file"])))
        self.bring.reset_mock()
        pipeline.run_step5(self.project, self.settings, {}, self.job)
        manifest = json.loads(self.project.abs("integrated/integrate_input.json").read_text(encoding="utf-8"))
        self.assertFalse(manifest["parts"][0]["catalog_model"])
        self.bring.assert_not_called()
        pipeline.update_part(self.project, part["id"], {"offset": [0, 2, 3]})
        self.assertEqual(part["status"], "done")
        pipeline.update_part(self.project, part["id"], {"prompt": "engraved"})
        self.assertEqual(part["status"], "planned")

    def test_reference_cache_invalidates_prompt_without_translation_on_hit(self):
        self.mock(modelgen.imagegen, "comfy_available", return_value=(True, ""))
        prompt = self.mock(modelgen, "reference_prompt", return_value="owl")
        path = self.root / "object_ref.png"

        def draw(*args, **kwargs):
            path.write_bytes(b"png")
            return {"provider": "comfyui", "path": str(path)}

        render = self.mock(modelgen.imagegen, "generate", side_effect=draw)
        modelgen.generate_reference(self.settings, self.obj, path)
        self.assertEqual(modelgen.generate_reference(self.settings, self.obj, path)["provider"], "cached")
        prompt.assert_called_once()
        modelgen.generate_reference(self.settings, {**self.obj, "detail": "bird"}, path)
        self.assertEqual(render.call_count, 2)


if __name__ == "__main__":
    unittest.main()
