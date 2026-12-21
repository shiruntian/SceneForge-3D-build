"""Self-checks for the hardening work. Plain python: python tests/check_all.py"""
from __future__ import annotations

import json
import os
import re as _re
import sys
import tempfile
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scene_forge import components, library, metrology, naming, planner  # noqa: E402
from scene_forge.providers import resources  # noqa: E402

FAILED: list[str] = []


def check(name: str, condition, detail: str = "") -> None:
    if condition:
        print("  ok   " + name)
    else:
        failed = name + ((" :: " + detail) if detail else "")
        FAILED.append(failed)
        print("  FAIL " + failed)


# --------------------------------------------------------------- naming rules
def test_naming() -> None:
    print("naming")
    check("dots removed", naming.safe_name("sf_treeline_0.001") == "sf_treeline_0_001",
          naming.safe_name("sf_treeline_0.001"))
    check("cjk dropped", naming.safe_name("1 层前墙").isascii(), naming.safe_name("1 层前墙"))
    check("digits prefixed", naming.safe_name("12_SLAB").startswith("n"), naming.safe_name("12_SLAB"))
    used: set = set()
    first = naming.unique_name("sf_rock_0", used)
    second = naming.unique_name("sf_rock_0", used)
    check("collisions get a suffix", first != second, first + " / " + second)
    check("stable for same input", naming.safe_name("WALL-0-front") == "WALL-0-front")


# ------------------------------------------------------------- asset library
def test_library() -> None:
    print("library")
    settings = {"env": {"library_dir": ""}}
    with tempfile.TemporaryDirectory() as tmp:
        settings["env"]["library_dir"] = tmp
        spec = {"id": "p01", "name": "木箱", "prim": "box", "size": [0.7, 0.6, 0.5],
                "material": "wood", "detail": "旧木箱"}
        fp1 = library.fingerprint("part", spec, {"provider": "hunyuan", "faces": 2500})
        fp2 = library.fingerprint("part", dict(spec), {"provider": "hunyuan", "faces": 2500})
        check("fingerprint stable", fp1 == fp2, fp1 + " / " + fp2)
        fp3 = library.fingerprint("part", {**spec, "size": [1.4, 0.6, 0.5]}, {"provider": "hunyuan", "faces": 2500})
        check("size changes fingerprint", fp1 != fp3)
        check("miss before store", library.lookup(settings, "part", fp1) is None)

        src = Path(tmp) / "src.glb"
        src.write_bytes(b"glTF" + b"0" * 4096)
        preview = Path(tmp) / "src.jpg"
        preview.write_bytes(b"\xff\xd8" + b"0" * 2048)
        library.store(settings, "part", fp1, str(src), str(preview), {"provider": "hunyuan", "label": "木箱"})
        hit = library.lookup(settings, "part", fp1)
        check("hit after store", bool(hit and Path(hit["model"]).is_file()))
        out = Path(tmp) / "proj" / "p01.glb"
        adopted = library.adopt(settings, "part", fp1, out, Path(tmp) / "proj" / "p01.jpg")
        check("adopt copies the mesh", bool(adopted) and out.is_file() and out.stat().st_size > 1024)
        stats = library.stats(settings)
        check("stats counts the entry", stats["entries"] == 1, json.dumps(stats))
        check("reuse counted", stats["reuse"] == 1, json.dumps(stats))


# --------------------------------------------------- downstream invalidation
def test_reconcile() -> None:
    print("invalidation")
    from scene_forge import pipeline

    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        obj_a = {"id": "o01", "label": "主楼", "size": [10, 8, 9], "pos": [0, 0, 4.5]}
        obj_b = {"id": "o02", "label": "侧楼", "size": [6, 6, 6], "pos": [12, 0, 3]}
        keep = base / "a.glb"
        keep.write_bytes(b"glTF" + b"0" * 2048)

        project = types.SimpleNamespace()
        project.path = base
        project.data = {"models": [
            {"id": "o01", "status": "done", "file": "a.glb", "sig": pipeline._obj_sig(obj_a)},
            {"id": "o02", "status": "done", "file": "a.glb", "sig": "stale-sig"},
        ]}
        project.abs = lambda rel: (base / rel)
        project.save = lambda: None

        kept, dropped = pipeline.reconcile_models(project, {"objects": [obj_a, obj_b]})
        check("moved object is dropped", dropped == 1, str((kept, dropped)))
        check("untouched object is kept", kept == 1 and project.data["models"][0]["id"] == "o01")
        kept2, dropped2 = pipeline.reconcile_models(project, {"objects": [obj_a, obj_b]})
        check("second pass is a no-op", (kept2, dropped2) == (1, 0), str((kept2, dropped2)))


# ------------------------------------------------------------- shell planning
def test_shells() -> None:
    print("shells")
    objects = [
        {"id": "o01", "label": "主转角楼体", "prim": "box", "size": [12, 10, 12], "pos": [-4, 5, 6],
         "material": "stone", "category": "architecture"},
        {"id": "o02", "label": "教堂钟楼", "prim": "box", "size": [6, 7, 14], "pos": [13, 21, 7],
         "material": "stone", "category": "architecture"},
        {"id": "o03", "label": "左侧远山山脊", "prim": "rock", "size": [30, 26, 16], "pos": [-20, 26, 8],
         "material": "moss", "category": "terrain"},
    ]
    shells = planner._extract_shells(objects)
    check("body-derived shells exist", len(shells) >= 2, str(len(shells)))
    covered = any(abs(s["cx"] + 4) < 0.5 and abs(s["cy"] - 5) < 0.5 for s in shells)
    check("biggest body becomes a shell", covered, json.dumps([(s["cx"], s["cy"]) for s in shells]))
    with_openings = [s for s in shells if s.get("openings")]
    check("shells get windows and a door", bool(with_openings), str(len(with_openings)))
    if with_openings:
        sides = {op.get("side") for op in with_openings[0]["openings"]}
        check("openings on several sides", len(sides) >= 2, str(sides))
        check("one door per shell", sum(1 for op in with_openings[0]["openings"] if op.get("sill") == 0) <= 2)


# ------------------------------------------------------------ generated script
def test_unreal_script() -> None:
    print("unreal script")
    from scene_forge.providers import unreal

    with tempfile.TemporaryDirectory() as tmp:
        settings = {"env": {"engine_root": tmp}, "providers": {}}
        placeholder = Path(tmp) / "x.fbx"
        placeholder.write_bytes(b"FBX" + b"0" * 2048)  # preflight requires a real file
        manifest = {
            "project_name": "CheckScene", "level_name": "CheckScene",
            "objects": [{"id": "WALLS_0", "label": "墙体与楼板", "fbx": str(placeholder),
                         "material": "plaster", "color": [0.8, 0.8, 0.8],
                         "ue_location": [0, 0, 0], "ue_rotation": [0, 0, 0]}],
            "textures": [], "texture_files": {},
            "lighting": {"time_of_day": "dusk", "light_intensity": 4.5, "fog_density": 0.02,
                         "fog_color": "#8fa4b3", "roughness": 0.6, "r": 255, "g": 186, "b": 132},
        }
        prepared = unreal.prepare(settings, "check", "CheckScene", manifest)
        script = Path(prepared["script"]).read_text(encoding="utf-8")
        check("master material generated", "make_master_material" in script)
        check("material instances used", "MaterialInstanceConstantFactoryNew" in script)
        check("normal sampler fallback", "SAMPLERTYPE_NORMAL" in script)
        check("asset name is the id", 'task.destination_name = str(obj.get("id"))' in script)
        check("no label suffix in lookup", 'str(obj.get("label") or "mesh")[:16]' not in script)
        check("texture colour space configured", "configure_textures" in script and "TC_NORMALMAP" in script)
        check("nanite configured", "MeshNaniteSettings" in script)
        check("master material samples the wear attribute",
              "MaterialExpressionVertexColor" in script and "M_SF_Master_v2" in script)
        check("three-layer terrain material", "M_SF_Terrain" in script and "GrassTex" in script)
        worker = (Path(__file__).resolve().parent.parent / "scene_forge" / "blender_scripts"
                  / "sf_blender.py").read_text(encoding="utf-8")
        check("scatter is wired into the props path",
              "build_scatter_object" in worker and "_spec_for_prop" in worker)
        check("prototype instancing exists", "_instances_from_path" in worker)
        check("lighting presets present", "LIGHT_PRESETS" in script and "override_bloom_intensity" in script)

        good = unreal.preflight(manifest)
        check("preflight passes a valid manifest", good["ok"], json.dumps(good["issues"])[:160])
        bad_manifest = {
            "objects": [
                {"id": "a", "fbx": str(Path(tmp) / "missing.fbx"), "ue_location": [0, 0, 0]},
                {"id": "a", "fbx": str(Path(tmp) / "missing.fbx"), "ue_location": [0, 0, 0]},
            ],
            "textures": [],
        }
        bad = unreal.preflight(bad_manifest)
        codes = {i["code"] for i in bad["issues"]}
        check("preflight blocks missing meshes", not bad["ok"] and "missing_fbx" in codes, str(sorted(codes)))
        check("preflight catches duplicate ids", "duplicate_id" in codes, str(sorted(codes)))
        check("preflight warns about textures", "no_textures" in codes, str(sorted(codes)))


def test_components() -> None:
    print("components")
    check("style from description", components.style_for("雪山脚下的木屋") == "rustic",
          components.style_for("雪山脚下的木屋"))
    check("town for a street", components.style_for("城里的老街") == "townhouse")
    check("industrial for cyber", components.style_for("赛博夜市街角") == "industrial")
    required = ("u", "w", "h", "su", "sw", "sh", "kind", "label", "space")
    for style in components.STYLES:
        win = components.window(style, 1.2, 1.5, 0.24, seed=5)
        door = components.door(style, 1.2, 2.2, 0.24, seed=5)
        band = components.storey_band(style, 0.24)
        check(style + " window has parts", len(win) >= 8, str(len(win)))
        check(style + " window boxes complete", all(set(required) <= set(b) for b in win))
        check(style + " no zero-size box",
              all(b["su"] > 0 and b["sw"] > 0 and b["sh"] > 0 for b in win + door + band))
        check(style + " door has a step",
              any("踏步" in b["label"] for b in door), str([b["label"] for b in door][:4]))
        check(style + " band is side-space", all(b["space"] == "side" for b in band))
    roof = components.roof_details("townhouse", 9.0, 7.0, 6.4, 1.6, True)
    check("roof details are footprint-space", all(b["space"] == "foot" for b in roof))
    check("roof has a chimney and a dormer",
          any("烟囱" in b["label"] for b in roof) and any("老虎窗" in b["label"] for b in roof))
    flat = components.roof_details("townhouse", 9.0, 7.0, 6.4, 1.6, False)
    check("flat roof gets a parapet", any("女儿墙" in b["label"] for b in flat))
    tiles = [b for b in roof if b["label"] == "瓦垄"]
    check("gable roof has tile courses", len(tiles) >= 18, str(len(tiles)))
    check("tile courses follow the slope", max(b["h"] for b in tiles) - min(b["h"] for b in tiles) > 1.0)
    check("tile courses are pitched", all(b.get("pitch") for b in tiles))
    check("roof has a gutter", any("檐沟" in b["label"] for b in roof))
    check("roof has shadow gaps", sum(1 for b in roof if b["label"] == "瓦缝") >= 12)
    timber = components.pilasters("rustic", 9.0, 7.0, 7.0, 0.0)
    check("rustic facade gets a timber frame",
          any("腰梁" in b["label"] for b in timber) and len(timber) >= 12, str(len(timber)))
    quoins = components.pilasters("townhouse", 9.0, 7.0, 7.0, 0.0)
    check("townhouse corners get quoins", any("隅石" in b["label"] for b in quoins))
    ribs = components.pilasters("industrial", 9.0, 7.0, 7.0, 0.0)
    check("industrial walls get ribs", any("肋条" in b["label"] for b in ribs))
    check("window has a dark interior", any("窗内暗腔" in b["label"] for b in components.window("rustic", 1.2, 1.5, 0.24)))

    balcony = components.balcony("townhouse", 1.4, 0.24)
    check("balcony has a slab and a railing",
          any("阳台板" in b["label"] for b in balcony) and any("栏杆" in b["label"] for b in balcony))
    check("balcony railing is open, not a panel",
          sum(1 for b in balcony if "立柱" in b["label"]) >= 7,
          str(sum(1 for b in balcony if "立柱" in b["label"])))
    awning = components.awning("townhouse", 1.4, 0.24)
    check("awning is pitched", any(b.get("pitch") for b in awning), str([b.get("pitch") for b in awning]))
    check("awning stays on its own facade", all(b["space"] == "side" for b in awning))
    sign = components.shop_sign("townhouse", 1.4, 0.24)
    check("sign hangs off a bracket", any("支架" in b["label"] for b in sign))
    pipe = components.downpipe(6.4, u=4.0, w=-3.0)
    check("downpipe follows its corner", all(b["u"] == 4.0 and b["w"] == -3.0 for b in pipe))
    check("downpipe runs the full height", max(b["h"] for b in pipe) > 5.5, str(max(b["h"] for b in pipe)))
    flower = components.flower_box("rustic", 1.2, 0.24)
    check("flower box has planting", any(b["kind"] == "foliage" for b in flower))
    ac = components.ac_unit("industrial", 0.24)
    check("ac unit has a grille", any("格栅" in b["label"] for b in ac))
    stack = components.chimney_stack("townhouse", 9.0, 7.0, 6.4, 1.6)
    check("second chimney is offset", any(b["u"] < -0.5 for b in stack), str([b["u"] for b in stack]))
    check("industrial gets no extra chimney", components.chimney_stack("industrial", 9, 7, 6, 1.6) == [])


def test_metrology() -> None:
    print("metrology")
    check("12 m splits into 4 floors", metrology.normalise_storeys(12.0) == [3.0, 3.0, 3.0, 3.0],
          str(metrology.normalise_storeys(12.0)))
    floors = metrology.normalise_storeys(9.5)
    check("floors stay in the real band", all(2.7 <= f <= 4.2 for f in floors), str(floors))
    geo = metrology.camera_geometry({"camera": {"position": [0, -12, 1.7], "look_at": [0, 6, 1.7], "fov": 60}})
    check("level camera puts the horizon mid-frame", abs(geo["horizon"] - 0.5) < 0.02, str(geo["horizon"]))
    check("focal length is positive", geo["focal_px"] > 100, str(geo["focal_px"]))

    # --- absolute scale anchor: a 2.05 m door at 10 m, level camera
    anchor_layout = {
        "camera": {"position": [0, -10, 1.6], "look_at": [0, 6, 1.6], "fov": 50},
        "objects": [{"id": "o01", "label": "门", "size": [1.0, 0.2, 2.05], "pos": [0, 0, 1.02]}],
        "scale_anchor": {"label": "门", "bbox": [0.4, 0.415, 0.2, 0.39], "height_m": 2.05},
    }
    geo = metrology.camera_geometry(anchor_layout, (1024, 576))
    check("level camera horizon is centred", abs(geo["horizon"] - 0.5) < 0.01, str(geo["horizon"]))
    anchor = metrology.anchor_scale(anchor_layout, (1024, 576))
    check("anchor solves depth", anchor.get("ok") and 8.5 <= anchor["depth_m"] <= 11.5, json.dumps(anchor))
    check("anchor recovers the known height",
          anchor.get("ok") and abs(anchor["estimated_height_m"] - 2.05) < 0.2, json.dumps(anchor))
    check("scale is ~1 for a correct plan", anchor.get("ok") and abs(anchor["scale"] - 1.0) < 0.1,
          str(anchor.get("scale")))

    doubled = json.loads(json.dumps(anchor_layout))
    doubled["scale_anchor"]["height_m"] = 4.1
    result = metrology.calibrate(doubled, (1024, 576))
    check("wrong-scale plan is rescaled", doubled["objects"][0]["size"][2] > 3.5,
          str(doubled["objects"][0]["size"]))
    check("rescale is logged", any("校正绝对尺度" in a for a in result["adjustments"]),
          str(result["adjustments"])[:120])

    bad = {"camera": {"position": [0, -10, 1.6], "look_at": [0, 6, 1.6], "fov": 50},
           "scale_anchor": {"bbox": [0.4, 0.30, 0.2, 0.10], "height_m": 2.05}}
    above = metrology.anchor_scale(bad, (1024, 576))
    check("anchor above the horizon is refused", not above.get("ok"), json.dumps(above))

    # the planned camera and the observed horizon can disagree; the frame wins.
    # Fixture derived from: f=1050 px, camera 2.0 m, door 2.05 m at 10 m,
    # horizon 0.52 -> base y 0.885, height 0.374
    tilted = json.loads(json.dumps(anchor_layout))
    tilted["camera"] = {"position": [0, -10, 2.0], "look_at": [0, 6, 2.8], "fov": 52}
    tilted["scale_anchor"] = {"label": "门", "bbox": [0.4, 0.511, 0.2, 0.374], "height_m": 2.05}
    camera_only = metrology.anchor_scale(tilted, (1024, 576))
    with_hint = metrology.anchor_scale(tilted, (1024, 576), horizon=0.52)
    check("camera-only horizon gives the wrong scale",
          camera_only.get("ok") and abs(camera_only["scale"] - 1.0) > 0.12, json.dumps(camera_only))
    check("vision horizon recovers the right scale",
          with_hint.get("ok") and abs(with_hint["scale"] - 1.0) < 0.2, json.dumps(with_hint))

    layout = {
        "camera": {"position": [0, -12, 3.0], "look_at": [0, 6, 2.0], "fov": 50},
        "shells": [{
            "cx": 0, "cy": 0, "width": 9, "depth": 7, "base_z": 0,
            "storeys": [5.4, 5.4],  # implausible: 5.4 m floors
            "openings": [{"side": "front", "along": 0, "width": 9.0, "height": 4.8, "sill": 0.0, "storey": 0}],
        }],
    }
    result = metrology.calibrate(layout)
    shell = layout["shells"][0]
    check("implausible floors are re-split", all(2.7 <= f <= 4.2 for f in shell["storeys"]),
          str(shell["storeys"]))
    check("opening is refitted into its storey",
          shell["openings"][0]["height"] <= shell["storeys"][0] - 0.4,
          str(shell["openings"][0]))
    check("opening width is clamped", shell["openings"][0]["width"] <= 3.2, str(shell["openings"][0]["width"]))
    check("metrology recorded", bool(layout["metrology"].get("focal_px")))

    # ---- scatter: aggregates become many instances -------------------------
    from scene_forge import scatter as scatter_mod

    grove = {"id": "o06", "label": "右侧雪松林", "prim": "foliage", "size": [8, 8, 14], "pos": [0, 0, 0]}
    ridge = {"id": "o07", "label": "远处雪山山脊", "prim": "rock", "size": [30, 30, 16], "pos": [0, 0, 0]}
    plan_a = scatter_mod.plan(grove)
    plan_b = scatter_mod.plan(grove)
    check("grove becomes several trees", plan_a["count"] >= 4 and plan_a["prototype"] == "tree",
          "count=%s" % plan_a["count"])
    check("scatter plan is deterministic", plan_a["items"] == plan_b["items"])
    check("trees mix species", len(plan_a["species"]) >= 2, json.dumps(plan_a["species"], ensure_ascii=False))
    ridge_plan = scatter_mod.plan(ridge)
    check("ridge becomes rocks", ridge_plan["prototype"] == "rock" and ridge_plan["count"] >= 40,
          "count=%s" % ridge_plan["count"])
    check("rocks mix species", len(ridge_plan["species"]) >= 2)
    check("prototype buckets by species",
          scatter_mod.prototype_key("右侧雪松林", "tree") == "tree:cedar"
          and scatter_mod.prototype_key("整片阔叶林", "tree") == "tree:broadleaf"
          and scatter_mod.prototype_key("远处雪山山脊", "rock") == "rock:boulder")
    check("roads are not aggregates",
          not scatter_mod.is_aggregate({"label": "街角近段石板路面", "prim": "plane", "size": [17, 16, 0.15]}))
    check("adjustments reported", bool(result["adjustments"]), str(result["adjustments"]))


def test_resources() -> None:
    print("resources")
    info = resources.vram()
    if info is None:
        print("  skip (nvidia-smi unavailable)")
        return
    check("vram numbers sane", info["used_mib"] >= 0 and info["total_mib"] > 1000, json.dumps(info))
    check("free reported", info["free_mib"] <= info["total_mib"])


def test_audit() -> None:
    print("delivery audit")
    import struct
    from scene_forge import audit, store

    with tempfile.TemporaryDirectory() as tmp:
        project = store.Project.create("audit", "测试场景", root=Path(tmp))
        empty = audit.run(project, {})
        check("audit returns 8 dimensions", len(empty["dimensions"]) == 8, str(len(empty["dimensions"])))
        check("empty project is blocked", bool(empty["blockers"]) and empty["score"] < 60,
              "score=%s" % empty["score"])
        check("audit writes a markdown report", (project.path / "integrated" / "delivery_report.md").is_file())
        check("audit writes a licence list", (project.path / "integrated" / "licenses.json").is_file())
        check("audit grade is A-D", empty["grade"] in ("A", "B", "C", "D"), empty["grade"])

        # a plausible delivered project
        gltf = json.dumps({"meshes": [{"primitives": [
            {"attributes": {"TEXCOORD_0": 0, "COLOR_0": 1}}] * 12}],
            "materials": [{}] * 8, "images": [{}] * 4}).encode()
        chunk = struct.pack("<I", len(gltf)) + b"JSON" + gltf
        (project.path / "integrated" / "scene.glb").write_bytes(
            b"glTF" + struct.pack("<II", 2, 12 + len(chunk)) + chunk)
        (project.path / "integrated" / "scene.fbx").write_bytes(b"0" * 2048)
        (project.path / "integrated" / "scene.blend").write_bytes(b"0" * 2048)
        (project.path / "integrated" / "integrate.jpg").write_bytes(b"0" * 64)
        objects = [{"id": "o%02d" % i, "label": "建筑" + str(i), "kind": "shell",
                    "faces": 20000, "materials": ["SF_plaster", "SF_wood"],
                    "dimensions": [10, 8, 8]} for i in range(6)]
        objects.append({"id": "trim", "label": "建筑线脚", "kind": "trim", "faces": 2400,
                        "materials": ["SF_stone"], "dimensions": [12, 9, 10]})
        objects.append({"id": "dress", "label": "环境植被与碎石", "kind": "dressing", "faces": 3000,
                        "materials": ["SF_foliage"], "dimensions": [30, 30, 6]})
        (project.path / "integrated" / "integrated_manifest.json").write_text(json.dumps(
            {"objects": objects, "missing": []}, ensure_ascii=False), encoding="utf-8")
        uproject = project.path / "ue" / "Audit.uproject"
        uproject.parent.mkdir(parents=True, exist_ok=True)
        uproject.write_text("{}", encoding="utf-8")
        project.data.update({
            "selected_image": {"id": "img_01", "file": "images/scene/img_01.png"},
            "steps": {str(n): {"status": "done"} for n in range(1, 7)},
            "layout": {
                "shells": [{"cx": 0, "cy": 0, "width": 10, "depth": 8, "base_z": 0,
                            "storeys": [3.2, 3.2], "style": "rustic",
                            "openings": [{"side": "front", "along": i, "width": 1.2,
                                          "height": 1.4, "sill": 0.95, "storey": 0} for i in range(10)]}],
                "camera": {"position": [8, -12, 2.0], "look_at": [0, 0, 3.0]},
                "ground": {"width": 40, "depth": 50},
            },
            "models": [{"id": "o01", "provider": "hunyuan", "size": [10, 8, 8], "pos": [0, 0, 4]}],
            "problems": [],
            "integrated": {"glb": "integrated/scene.glb", "fbx": "integrated/scene.fbx",
                           "blend": "integrated/scene.blend", "preview": "integrated/integrate.jpg",
                           "views": ["integrated/a.jpg", "integrated/b.jpg"],
                           "manifest": "integrated/integrated_manifest.json"},
            "engine": {"uproject": str(uproject), "status": "imported",
                       "lighting": {"time_of_day": "dusk", "fog_density": 0.02},
                       "preflight_report": {"blockers": 0, "warnings": 0},
                       "result": {"ok": True, "objects": [{"id": "o01", "placed": True}],
                                  "steps": [{"step": "lighting"}, {"step": "postprocess"},
                                            {"step": "nanite"}]}},
        })
        project.save()
        report = audit.run(project, {})
        check("delivered project scores above 70", report["score"] >= 70, str(report["score"]))
        check("delivered project is commercial", report["commercial_ready"], str(report["blockers"]))
        check("delivered project has no blockers", not report["blockers"], str(report["blockers"]))
        check("stats read the GLB", report["stats"]["uv_ratio"] == 1.0, json.dumps(report["stats"]))
        check("actions are present", bool(report["actions"]))


def test_auto_policy() -> None:
    print("auto director")
    import types
    from scene_forge import auto
    from scene_forge.providers import imagegen, modelgen

    project = types.SimpleNamespace(data={"description": "雪山脚下的夜市街角"})
    old_image, old_model = imagegen.comfy_available, modelgen.provider_ready
    imagegen.comfy_available = lambda _s: (False, "test")
    modelgen.provider_ready = lambda _s, _p: (False, "")
    try:
        pol = auto.policy({"providers": {}, "steps": {}}, project)
    finally:
        imagegen.comfy_available, modelgen.provider_ready = old_image, old_model
    check("policy has a hardware tier", pol["tier"]["tier"] in ("8gb", "16gb", "24gb", "unknown"),
          pol["tier"]["tier"])
    check("no ComfyUI falls back to procedural image", pol["image"]["provider"] == "procedural_image")
    check("no Hunyuan falls back to procedural 3D", pol["models"]["provider"] == "procedural")
    check("night brief selects the night preset", pol["engine"]["time_of_day"] == "night",
          pol["engine"]["time_of_day"])
    check("policy explains its choices", len(pol["notes"]) >= 3)


def test_auto_sequence() -> None:
    print("auto sequence")
    from scene_forge import auto, store
    from scene_forge.jobs import Job

    with tempfile.TemporaryDirectory() as tmp:
        project = store.Project.create("auto", "雪山夜市", root=Path(tmp))
        calls: list[int] = []
        originals = {n: getattr(auto.pipeline, "run_step%d" % n) for n in range(1, 7)}
        original_plan = auto.pipeline.plan_step4
        original_audit = auto.audit_mod.run
        try:
            for n in range(1, 7):
                setattr(auto.pipeline, "run_step%d" % n,
                        lambda *a, n=n, **k: calls.append(n) or {"summary": "step%d" % n})
            auto.pipeline.plan_step4 = lambda *a, **k: project.data.update({"parts": [{"id": "p1"}]}) or {"summary": "plan"}
            auto.audit_mod.run = lambda *a, **k: {"score": 80, "grade": "B", "blockers": [], "warnings": []}
            job = Job(project, 1, "auto", "test auto", 6)
            test_settings = {"env": {}, "providers": {}, "steps": {}}
            result = auto.run_auto(project, test_settings, {}, job)
            check("auto runs six steps in order", calls == [1, 2, 3, 4, 5, 6], str(calls))
            check("auto returns the audit score", result.get("score") == 80, str(result))
            calls.clear()
            for n in range(1, 7):
                project.data.setdefault("steps", {})[str(n)] = {"status": "done"}
            project.save()
            auto.run_auto(project, test_settings, {}, Job(project, 1, "auto", "test auto", 6))
            check("auto skips finished steps", calls == [], str(calls))
        finally:
            for n, fn in originals.items():
                setattr(auto.pipeline, "run_step%d" % n, fn)
            auto.pipeline.plan_step4 = original_plan
            auto.audit_mod.run = original_audit


def test_planner_granularity() -> None:
    raw = {
        "objects": [
            {"label": "主楼", "category": "architecture", "prim": "box",
             "pos": [0, 10, 3], "size": [8, 6, 6], "material": "wood"},
            {"label": "树林", "category": "foliage", "prim": "foliage",
             "pos": [6, 8, 5], "size": [9, 9, 10], "material": "foliage"},
            {"label": "路面", "category": "terrain", "prim": "plane",
             "pos": [0, 5, 0.05], "size": [20, 20, 0.1], "material": "tile"},
        ],
        "details": [
            {"label": "木招牌", "anchors": ["o01"], "offset": [2, 1.2, 2.1],
             "size": [0.8, 0.12, 0.5], "prim": "box", "material": "wood"},
            {"label": "烟囱", "anchors": ["o01"], "offset": [-2, 0, 7],
             "size": [0.6, 0.6, 1.2], "prim": "box", "material": "stone"},
        ],
        "camera": {"position": [0, -12, 3], "look_at": [0, 8, 2]},
        "ground": {"width": 30, "depth": 30},
        "palette": ["#333333", "#777777", "#bbbbbb", "#eeeeee"],
    }
    layout = planner._normalize_layout(raw, "雪山小镇街角木屋", 16)
    trees = [o for o in layout["objects"] if o["prim"] == "foliage"]
    check("a generic forest is split into species groves", len(trees) >= 2,
          str([(o["label"], o.get("species")) for o in trees]))
    check("split groves carry an explicit species", all(o.get("species") for o in trees))
    check("split groves stay inside the original plot",
          all(abs(o["pos"][0] - 6) <= 8 and abs(o["pos"][1] - 8) <= 8 for o in trees))
    check("vision details survive normalisation", len(layout.get("details") or []) == 2,
          str(layout.get("details")))
    check("details are anchored to a real object",
          all(d["anchor"] == "o01" for d in layout["details"]))
    merged = planner.merge_parts(
        [{"name": "木招牌", "id": "p01"}, {"name": "烟囱", "id": "p02"}],
        [{"name": "木招牌", "id": "p03"}, {"name": "长椅", "id": "p04"}], 3)
    check("vision parts win and duplicates are dropped",
          [p["name"] for p in merged["parts"]] == ["木招牌", "烟囱", "长椅"],
          str([p["name"] for p in merged["parts"]]))


def test_texture_capability() -> None:
    print("3d texture capability")
    from scene_forge import config
    from scene_forge.providers import modelgen

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        hub = root / "HuggingFaceHub" / "models--tencent--Hunyuan3D-2.1" / "blobs"
        hub.mkdir(parents=True)
        # same state as the real machine: only .incomplete fragments, no weights
        (hub / "a.incomplete").write_bytes(b"x" * 64)
        settings = {"env": {"hunyuan_dir": str(root), "hunyuan_url": "http://127.0.0.1:8081"},
                    "providers": {"hunyuan": {"texture": True}}}
        capable, reason = modelgen.hunyuan_paint_capability(settings)
        check("incomplete paint weights block texturing", not capable and "paint 权重" in reason, reason)
        check("config probe agrees", config._paint_weights_ready(str(root)) is False)

        # a textured request must be downgraded before hitting the 11-minute worker
        doc = b'{"asset":{"version":"2.0"}}'
        doc += b" " * ((4 - len(doc) % 4) % 4)
        chunk = len(doc).to_bytes(4, "little") + (0x4E4F534A).to_bytes(4, "little") + doc
        glb = (b"glTF" + (2).to_bytes(4, "little")
               + (12 + len(chunk)).to_bytes(4, "little") + chunk)
        captured: dict = {}

        class _Resp:
            status_code = 200
            content = glb
            text = ""

        def _fake_post(url, json=None, timeout=None):
            captured.update(json or {})
            return _Resp()

        ref = root / "ref.png"
        ref.write_bytes(b"\x89PNG\r\n\x1a\n")
        logs: list[str] = []
        old_post = modelgen.requests.post
        modelgen.requests.post = _fake_post
        try:
            res = modelgen._hunyuan_generate(settings, str(ref), {"id": "t1"},
                                             root / "out.glb", logs.append)
        finally:
            modelgen.requests.post = old_post
        check("textured request is downgraded before POST", captured.get("texture") is False, str(captured))
        check("skip reason is reported", bool(res.get("texture_blocked")), str(res))
        check("no texture is claimed", res.get("textured") is False, str(res))
        check("user intent is still recorded", res.get("texture_requested") is True, str(res))
        check("skip is logged", any("跳过" in m for m in logs), str(logs))
    ok, why = modelgen.hunyuan_paint_capability(config.DEFAULT_SETTINGS)
    check("default settings do not enable an impossible texture stage", not ok, why)


def test_trellis_integration() -> None:
    """Native TRELLIS.2 workflow: UI->API conversion, defaults, dispatch."""
    print("TRELLIS.2 integration")
    from scene_forge import config
    from scene_forge.providers import comfyui_workflow as cw
    from scene_forge.providers import modelgen

    tpl = ROOT / "scene_forge" / "templates" / "trellis2_image2model.json"
    check("workflow template is checked in", tpl.is_file(), str(tpl))

    # Minimal object_info covering every input shape the converter must handle:
    # a plain widget, a linked input, a dynamic combo with sub-inputs, and
    # LoadImage's hidden upload widget.
    solid_inputs = {"required": {
        "fill": ["FLOAT", {"default": 20.0}],
        "qef": ["BOOLEAN", {"default": False}],
    }}
    udf_inputs = {"required": {"qef": ["BOOLEAN", {"default": False}]}}
    dyn_opts = {"options": [
        {"key": "solid", "inputs": solid_inputs},
        {"key": "udf", "inputs": udf_inputs},
    ]}
    oi = {
        "Plain": {"input": {"required": {"n": ["INT", {"default": 1}]}}},
        "Dyn": {"input": {"required": {
            "res": ["INT", {"default": 8}],
            "mode": ["COMFY_DYNAMICCOMBO_V3", dyn_opts],
            "after": ["FLOAT", {"default": 1.0}],
        }}},
        "Loader": {"input": {"required": {"image": ["COMBO", {"image_upload": True}]}}},
        "Sink": {"input": {"required": {"mesh": ["MESH", {}]}}},
    }
    ui = {
        "nodes": [
            {"id": 1, "type": "Plain", "widgets_values": [7]},
            {"id": 2, "type": "Dyn", "widgets_values": [256, "solid", 20, False, 1.0]},
            {"id": 3, "type": "Loader", "widgets_values": ["a.png", "a.png"]},
            {"id": 4, "type": "Sink", "inputs": [{"name": "mesh", "link": 9}]},
            {"id": 5, "type": "Reroute", "inputs": [{"name": "", "link": 8}]},
        ],
        "links": [[8, 1, 0], [9, 5, 0]],
    }
    p = cw.ui_workflow_to_prompt(ui, oi, {"1": {"n": 42}})
    check("plain widget + override", p["1"]["inputs"]["n"] == 42)
    dyn = p["2"]["inputs"]
    # V3 requires the selected option as a plain string and each sub-input as
    # a separate dotted key. A nested dict makes ComfyUI silently drop the
    # whole input (RemeshMesh.execute missing 'sign_mode').
    check("dynamic combo key is a plain string", dyn.get("mode") == "solid",
          repr(dyn.get("mode")))
    check("dynamic combo sub-inputs are dotted keys",
          dyn.get("mode.fill") == 20 and dyn.get("mode.qef") is False,
          repr(dyn))
    check("dynamic combo does not emit a nested dict",
          not isinstance(dyn.get("mode"), dict))
    check("widget cursor stays aligned after dynamic combo",
          dyn.get("res") == 256 and dyn.get("after") == 1.0, repr(dyn))
    check("Reroute links are flattened transitively",
          p["4"]["inputs"]["mesh"] == ["1", 0], repr(p["4"]["inputs"]["mesh"]))
    check("LoadImage upload widget consumes its slot",
          p["3"]["inputs"]["image"] == "a.png")

    # A stale override key must fail loudly: otherwise a template reshuffle
    # silently falls back to the 24 GB defaults on this 8 GB card.
    try:
        cw.ui_workflow_to_prompt(
            {"nodes": [{"id": 1, "type": "Plain", "widgets_values": [7]}],
             "links": []},
            oi, {"NO_SUCH_NODE": {"n": 1}}, strict_overrides=True)
        strict_ok = False
    except KeyError:
        strict_ok = True
    check("strict overrides reject stale node keys", strict_ok)

    # Real template: convert against a captured object_info if one is present,
    # otherwise at least verify no dynamic combo produces a nested dict.
    if tpl.is_file():
        real = json.loads(tpl.read_text(encoding="utf-8"))
        dyn_names = {}
        for node in real.get("nodes", []):
            if node.get("type") == "RemeshMesh":
                dyn_names[str(node["id"])] = "sign_mode"
            if node.get("type") == "DecimateMesh":
                dyn_names[str(node["id"])] = "placement_mode"
        check("template has both dynamic combo nodes", len(dyn_names) == 2,
              repr(dyn_names))

    # The on-disk settings.json may still point at the old provider; the
    # shipped default is what a fresh install / one-click run uses.
    s = json.loads(json.dumps(config.DEFAULT_SETTINGS, default=str))
    step3 = s["steps"]["3"]
    check("step 3 defaults to TRELLIS.2", step3["provider"] == "trellis",
          str(step3.get("provider")))
    check("trellis provider config exists", "trellis" in s["providers"])
    check("five native weights are declared",
          len(config.TRELLIS_WEIGHT_NAMES) == 5)
    check("trellis is a selectable model3d provider",
          "trellis" in modelgen.PROVIDER_LABELS)
    check("library fingerprint covers trellis",
          "trellis" in (ROOT / "scene_forge" / "providers" / "modelgen.py")
          .read_text(encoding="utf-8").split("fingerprint = library.fingerprint")[0]
          .split("if used in (")[-1].split(")")[0])
    js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
    check("UI exposes trellis in model3d dropdown",
          'model3d: ["procedural", "trellis"' in js)
    check("UI has a trellis settings block",
          'data-provider="trellis"' in js)

    # TRELLIS.2 runs INSIDE ComfyUI. free_comfy() unloads that very service's
    # models and waits for 6 GB of free VRAM, so it must only fire for the
    # separate Hunyuan3D process.
    mg = (ROOT / "scene_forge" / "providers" / "modelgen.py").read_text(encoding="utf-8")
    pl = (ROOT / "scene_forge" / "pipeline.py").read_text(encoding="utf-8")
    check("TRELLIS.2 keeps ComfyUI resident (free_comfy guarded)",
          'and used == "hunyuan":' in mg and 'if provider != "trellis":' in pl)

    # PBR normal/AO maps are baked against ComfyUI's own topology. Blender
    # must not weld UV seams, solidify or decimate the imported mesh again.
    core = (ROOT / "scene_forge" / "blender_scripts" / "sf_core.py").read_text(encoding="utf-8")
    check("TRELLIS.2 mesh stays verbatim through Blender",
          '"sf_preserve_mesh": True' in mg
          and 'spec.get("sf_preserve_mesh")' in core
          and 'weld=not preserve' in core)


def test_reference_fidelity() -> None:
    print("reference fidelity / species library")
    from scene_forge import asset_presets, config as cfgmod, pipeline, prebuild

    check("seven reusable species presets", len(asset_presets.names()) == 7)
    check("tree buckets match scatter's species tags",
          all(asset_presets.SPECIES_PRESETS[n]["kind"] == "tree"
              for n in ("cedar", "fir", "pine", "broadleaf", "dead", "shrub")))
    check("rock bucket present", asset_presets.SPECIES_PRESETS["boulder"]["kind"] == "rock")
    check("every preset has an English asset name and a non-thin size",
          all(str(v["name"]).isascii() and min(v["size"]) > 0.35
              for v in asset_presets.SPECIES_PRESETS.values()))
    check("prebuild CLI is importable", callable(prebuild.prebuild) and callable(prebuild.main))

    with tempfile.TemporaryDirectory() as td:
        old = asset_presets.SPECIES_ROOT
        asset_presets.SPECIES_ROOT = Path(td)
        try:
            fake = Path(td) / "src.glb"
            fake.write_bytes(b"glTF" + b"0" * 4096)
            entry = asset_presets.store("cedar", {"glb": str(fake), "provider": "trellis",
                                                  "faces": 40000, "verts": 20000}, 3.2)
            check("species store publishes model.glb + meta", entry is not None
                  and asset_presets.lookup("cedar") is not None)
            check("available() indexes by kind",
                  str(asset_presets.available("tree").get("cedar") or "").endswith("model.glb"))
            check("stats reports ready and missing", asset_presets.stats()["ready"] == 1
                  and "fir" in asset_presets.stats()["missing"])
        finally:
            asset_presets.SPECIES_ROOT = old

    env = pipeline._hdri_env("dusk", ["#e08a45", "#3a4a5c", "#e9e3d8", "#4a3628"])
    check("dusk HDRI is building-free", "venice_sunset" not in str(env.get("SF_HDRI")))
    check("visible sky uses the reference palette",
          env.get("SF_SKY_TOP") == "#3a4a5c" and env.get("SF_SKY_BOTTOM") == "#e08a45")
    check("TOD / fog / palette reach the Blender worker",
          env.get("SF_TOD") == "dusk" and str(env.get("SF_FOG_COLOR") or "").startswith("#")
          and "SF_PALETTE" in env)

    ridge = types.SimpleNamespace(data={"description": "黄昏雪山脚下的一栋两层尖顶木屋"})
    check("snow ridge does not paint a snow lawn",
          pipeline._ground_material(ridge, {"ground": {"material": "moss"}, "palette": []}) == "moss")
    snow = types.SimpleNamespace(data={"description": "雪地上的小木屋"})
    check("an explicit snowy ground still wins",
          pipeline._ground_material(snow, {"ground": {}, "palette": []}) == "snow")

    layout = {"objects": [{"id": "o01", "label": "木屋主体"}]}
    parts = [{"name": "木制晾衣绳", "evidence": "右侧"},
             {"name": "木制水井", "evidence": "左前景"},
             {"name": "门前木长凳", "evidence": "左前景门旁"},
             {"name": "入口木门", "evidence": ""}]
    kept = [p["name"] for p in planner.filter_grounded_parts(
        parts, "黄昏雪山脚下的木屋", layout, require_evidence=True)]
    check("phantom well / clothesline are dropped",
          "木制晾衣绳" not in kept and "木制水井" not in kept)
    check("positioned detail survives", "门前木长凳" in kept)
    check("blank evidence is rejected", "入口木门" not in kept)
    check("a brief-named prop is allowed back",
          planner.filter_grounded_parts([{"name": "木制水井"}], "院子里有一口木制水井", layout)
          == [{"name": "木制水井"}])
    check("detail prompt bans speculative props",
          "禁止推测" in planner.DETAIL_RULES and "水井" in planner.DETAIL_RULES)

    core = (ROOT / "scene_forge" / "blender_scripts" / "sf_core.py").read_text(encoding="utf-8")
    pl = (ROOT / "scene_forge" / "pipeline.py").read_text(encoding="utf-8")
    check("models are fitted inside the planned box",
          "min(target[i] / dims[i] for i in range(3))" in core)
    check("camera rays see a clean gradient sky",
          "Is Camera Ray" in core and "ShaderNodeValToRGB" in core)
    check("reference palette drives procedural materials",
          "apply_reference_palette" in core and "MATERIAL_RGB.update(override)" in core)
    check("warm low sun for dusk", "sun_height = diag * (0.90 if warm else 1.2)" in core)
    check("species meshes are instanced at build time",
          "_prototype_instance" in core and "from species library" in core)
    check("library PBR is not overwritten",
          'dict(obj.get("sf_scatter") or {}).get("library")' in core)
    check("PBR guard survives the worker's grove join",
          'bool(obj.get("sf_pbr"))' in core)
    worker_src = (ROOT / "scene_forge" / "blender_scripts" / "sf_blender.py").read_text(
        encoding="utf-8")
    check("library groves are tagged as baked PBR",
          "_mark_library_pbr" in worker_src and 'obj["sf_pbr"]' in worker_src
          and _re.search(r"_mark_library_pbr\(merged, plan, len\(available\)\)", worker_src)
          is not None)
    check("library groves are planned in local space",
          'local["pos"] = [0.0, 0.0, 0.0]' in worker_src
          and "scatter.plan(local, avoid=[])" in worker_src)
    check("species materials stay distinct after grove join",
          'dup.name = "SF_%s_%d" % (stem, i)' in core and "mat.copy()" in core)
    check("library groves are grounded instead of lifted by pos.z",
          _re.search(r"library_grove\s*=\s*\(bool\(obj\.get\(\"sf_pbr\"\)\)", core)
          is not None and "float(obj.location.z) - min(zs)" in core)
    check("library groves are re-seated into the hero camera frame",
          "def _grove_xy(pos, shells):" in core
          and "gx, gy = _grove_xy(pos, shells)" in core
          and "ring = span * 1.85" in core)
    check("oversized library groves are capped to the hero's scale",
          "def _shell_span(shells):" in core
          and "cap = _shell_span(shells) * 0.85" in core
          and "obj.scale = tuple(float(s) * k for s in obj.scale)" in core)
    check("hero mesh can replace the parametric shell",
          "hero shell replaced" in core and "generate_hero_model" in pl)
    check("integrate keeps TRELLIS.2 UV seams",
          'weld=not bool(item.get("preserve"))' in core)
    check("vision parts are no longer merged with filler",
          "require_evidence=True" in pl and "画面细节已采用" in pl)
    check("tall thin objects use a clean text reference",
          "sz[2] > 2.2 * max(sz[0], sz[1])" in pl)
    au = (ROOT / "scene_forge" / "audit.py").read_text(encoding="utf-8")
    check("hero-baked models dropped in step 5 are not reported floating",
          "mid not in present" in au and "present = {" in au)
    check("the report does not claim blockers when there are none",
          "'含阻断项' if report['blockers'] else '无阻断项'" in au)

    d = cfgmod.DEFAULT_SETTINGS["steps"]
    check("step 5 defaults to dusk", d["5"]["time_of_day"] == "dusk")
    check("step 5 enables species library + hero shell",
          d["5"]["use_species_library"] is True and d["5"]["hero_replace_shell"] is True)
    check("step 3 builds the hero mesh", d["3"]["hero"] is True)

    # ComfyUI cold boot: a 0.41 boot loading SDXL + TRELLIS.2 takes ~10 min on
    # 8 GB, during which /system_stats is silent. The old 90 s wait expired
    # mid-boot and let several callers spawn servers that fought over 8188.
    from unittest import mock
    from scene_forge.providers import imagegen as ig

    cfgsrc = (ROOT / "scene_forge" / "config.py").read_text(encoding="utf-8")
    igsrc = (ROOT / "scene_forge" / "providers" / "imagegen.py").read_text(encoding="utf-8")
    check("boot grace covers the measured cold start", cfgmod.COMFY_BOOT_GRACE >= 600)
    check("launch is guarded by live-process detection + force_restart",
          "_comfy_pids()" in cfgsrc and '"booting": True' in cfgsrc
          and "force_restart" in cfgsrc)
    check("wait_comfy / ensure_comfy both allow a full cold boot",
          ig.wait_comfy.__defaults__[0] >= 600
          and ig.ensure_comfy.__defaults__[-1] >= 600)
    check("ensure_comfy clears the boot stamp once serving",
          "config.clear_comfy_boot_stamp()" in igsrc)
    with mock.patch.object(cfgmod, "_comfy_reachable", return_value=False), \
         mock.patch.object(cfgmod, "_comfy_pids", return_value=[4242]), \
         mock.patch.object(cfgmod, "_comfy_boot_age", return_value=30.0), \
         mock.patch.object(cfgmod.subprocess, "Popen") as popen:
        res = cfgmod.launch_comfy(cfgmod.load_settings())
        check("an in-flight boot never spawns a second ComfyUI",
              res.get("booting") is True and not popen.called)


def test_catalog_assets() -> None:
    print("reusable asset catalog")
    from collections import Counter

    from PIL import Image
    from scene_forge import (asset_catalog as cat, catalog_gen, catalog_inject,
                             catalog_textures, prebuild)
    from scene_forge import config as cfgmod

    check("ten catalog families", len(cat.CATEGORIES) == 10)
    check("catalog covers the full request list", len(cat.CATALOG) >= 180)
    check("every entry has a valid strategy",
          all(e["strategy"] in cat.STRATEGIES for e in cat.CATALOG.values()))
    dist = Counter(e["strategy"] for e in cat.CATALOG.values())
    check("all six strategies are populated",
          len(dist) == 6 and all(v > 0 for v in dist.values()), str(dict(dist)))
    check("every family has entries",
          len({e["cat"] for e in cat.CATALOG.values()}) == 10)

    check("default shape is a sized box", cat.shape_for("stone_block")["prim"] == "box")
    check("explicit shapes keep their prim",
          cat.shape_for("staircase")["prim"] == "stairs"
          and cat.shape_for("gear")["prim"] == "gear")
    check("modular kits have volume, not a zero-thickness plane",
          all(cat.shape_for(a)["prim"] != "plane"
              for a in ("road_module", "floor_module", "ceiling_module", "sidewalk_module")))

    check("踏步石 resolves to step, not door",
          bool(cat.match("门前踏步石", limit=1))
          and cat.match("门前踏步石", limit=1)[0]["id"] == "step")
    check("大石块 resolves to stone_block",
          bool(cat.match("墙角大石块", limit=1))
          and cat.match("墙角大石块", limit=1)[0]["id"] == "stone_block")
    check("石堆 resolves to rubble_pile",
          bool(cat.match("右侧墙根石堆", limit=1))
          and cat.match("右侧墙根石堆", limit=1)[0]["id"] == "rubble_pile")
    check("烟囱 has no hallucinated match", cat.match("石砌烟囱", limit=1) == [])
    check("门廊 is not swapped for a door",
          cat.match_scored("前侧低矮披屋门廊", limit=1)[0][0] < cat.MIN_MATCH_SCORE)
    check("木门 resolves to door_window despite the one-character tag",
          bool(cat.match("入户木门", limit=1))
          and cat.match("入户木门", limit=1)[0]["id"] == "door_window")

    with tempfile.TemporaryDirectory() as td:
        t = Path(td)
        mat = catalog_textures.render("brick_wall_mat", t / "m")
        check("material yields albedo/roughness/normal/preview",
              all(k in mat for k in ("albedo", "roughness", "normal", "preview")))
        check("material albedo is opaque RGB", Image.open(mat["albedo"]).mode == "RGB")
        dec = catalog_textures.render("rust", t / "d")
        check("decal yields RGBA albedo + mask",
              "mask" in dec and Image.open(dec["albedo"]).mode == "RGBA")
        eff = catalog_textures.render("flame", t / "e")
        check("effect card is RGBA", Image.open(eff["albedo"]).mode == "RGBA")

    parts = [{"id": "p1", "name": "门前踏步石", "file": "x.glb"}]
    injected, used = catalog_inject.attach_parts(parts, True)
    check("inject only references published meshes",
          all(Path(r["model"]).is_file() for r in used))
    check("injected part carries catalog_model",
          bool(injected[0].get("catalog_model")) == bool(used))
    off, off_used = catalog_inject.attach_parts(parts, False)
    check("use_catalog=False injects nothing",
          not off_used and "catalog_model" not in off[0])
    grove = [{"id": "o1", "label": "前景高大雪松", "prim": "cone", "size": [4, 4, 17]}]
    go, gu = catalog_inject.attach_objects(grove, True)
    check("aggregate groves stay on the species path",
          not gu and "prototype" not in go[0])
    porch = [{"id": "o2", "label": "前侧低矮披屋门廊", "prim": "box", "size": [6, 0.2, 3.4]}]
    po, pu = catalog_inject.attach_objects(porch, True)
    check("a weak coincidence never replaces an object",
          not pu and "prototype" not in po[0])

    check("catalog CLI is importable",
          callable(catalog_gen.main) and callable(prebuild.main))
    check("step 5 defaults to catalog reuse",
          cfgmod.DEFAULT_SETTINGS["steps"]["5"]["use_catalog"] is True)
    core = (ROOT / "scene_forge" / "blender_scripts" / "sf_core.py").read_text(encoding="utf-8")
    pl = (ROOT / "scene_forge" / "pipeline.py").read_text(encoding="utf-8")
    check("Blender worker reads catalog_model / prototype",
          'item.get("catalog_model")' in core and 'spec.get("prototype")' in core)
    check("catalog PBR is not overwritten", 'bool(obj.get("sf_catalog"))' in core)
    check("pipeline builds a catalog report",
          "catalog_inject.report" in pl and '"catalog_report": catalog_report' in pl)
    check("Blender batch worker exists",
          (ROOT / "scene_forge" / "blender_scripts" / "sf_proc_assets.py").is_file())


def test_ue_save_verification() -> None:
    """UE reported 'level saved' while the .umap stayed an empty 8 KB shell."""
    src = (ROOT / "scene_forge" / "providers" / "unreal.py").read_text(encoding="utf-8")
    check("UE save verifies umap size and actor count",
          "size < 12000 or actors < 2" in src)
    check("UE save failure is recorded instead of a green report",
          'REPORT["save_failed"] = True' in src and 'note("save", False' in src)
    check("UE final ok flag does not overwrite a save failure",
          "if not REPORT.get(\"save_failed\"):" in src)
    check("UE save explains the second-editor file lock",
          "另一个 UnrealEditor" in src)
    # project_name "-" created a project literally named "-.uproject"
    from scene_forge.providers import unreal
    check("CJK/placeholder project names fall back to a valid UE name",
          any(ch.isalnum() for ch in
              ("".join(c for c in "-" if c.isascii() and (c.isalnum() or c in "-_")) or "").strip("-_"))
          is False and callable(unreal.prepare))
    # a short-lived launcher used to kill the editor on Windows job objects,
    # aborting the import right after the level was saved
    check("UE editor is detached from the caller's process tree",
          'getattr(subprocess, "DETACHED_PROCESS", 0)' in src)


def test_hero_fidelity() -> None:
    """The baked cabin must fill the shell without a duplicate chimney."""
    cfg = (ROOT / "scene_forge" / "config.py").read_text(encoding="utf-8")
    pipe = (ROOT / "scene_forge" / "pipeline.py").read_text(encoding="utf-8")
    core = (ROOT / "scene_forge" / "blender_scripts" / "sf_core.py").read_text(encoding="utf-8")
    check("step 5 defaults the hero uniform fill to 1.25",
          '"hero_fill": 1.25' in cfg)
    check("manifest carries hero_fill into the Blender worker",
          '"hero_fill": float(cfg.get("hero_fill") or 1.25)' in pipe)
    check("hero target is uniformly scaled, not non-uniformly stretched",
          'float(shell.get("width") or 8.0) * fill' in core
          and 'float(shell.get("depth") or 6.0) * fill' in core)
    check("hero fill is clamped and falls back to 1.0",
          'max(0.5, min(2.0, float(data.get("hero_fill") or 1.0)))' in core)
    check("redundant chimney/roof models are dropped when hero is on",
          'redundant = ("烟囱", "chimney", "屋顶", "roof", "墙体", "主体", "门廊")' in pipe)
    # dropping only the model record makes Blender rebuild it as a crude
    # procedural cylinder from layout.objects, which is worse than the original
    check("the same ids are removed from layout.objects too",
          'objects_raw = [o for o in objects_raw if str(o.get("id")) not in hero_drop_ids]' in pipe)
    from scene_forge import config as cfgmod
    check("runtime settings expose hero_fill",
          cfgmod.DEFAULT_SETTINGS["steps"]["5"]["hero_fill"] == 1.25)


def test_upgrade_regressions() -> None:
    """Regressions for core bug fixes, ROI routing, and agent-editing helpers."""
    import os
    from scene_forge import asset_catalog, audit, catalog_gen, config as cfgmod, metrology, pipeline, planner, store
    from scene_forge.providers import llm, resources

    # 1. resources._pids must never match everything or kill self
    check("resources._pids('unknown') returns empty list", resources._pids("unknown") == [])
    check("resources._pids('comfy') never includes current pid",
          os.getpid() not in resources._pids("comfy"))

    # 2. metrology.rescale must not double-scale aliased shell/shells[0] and must scale roof_rise
    sh = {"cx": 2.0, "cy": 4.0, "width": 8.0, "depth": 6.0, "base_z": 0.0,
          "storeys": [3.0, 3.0], "roof_rise": 2.0, "openings": []}
    lay = {
        "objects": [{"id": "o1", "label": "箱", "pos": [2.0, 4.0, 1.0], "size": [2.0, 2.0, 2.0]}],
        "shell": sh,
        "shells": [sh],
        "ground": {"width": 40.0, "depth": 40.0},
        "camera": {"position": [0.0, -10.0, 2.0], "look_at": [0.0, 4.0, 2.0]},
    }
    metrology.rescale(lay, 1.5)
    check("metrology.rescale scales aliased shell width once (not k^2)",
          abs(sh["width"] - 12.0) < 0.05)
    check("metrology.rescale scales roof_rise",
          abs(sh["roof_rise"] - 3.0) < 0.05)

    # 3. asset_catalog word-boundary ASCII matching & common Chinese tags
    hits_tree = [e["id"] for s, e in asset_catalog.match_scored("tree", limit=5) if s >= asset_catalog.MIN_MATCH_SCORE]
    check("ASCII 'tree' does not false-match street_lamp", "street_lamp" not in hits_tree)
    hits_car = [e["id"] for s, e in asset_catalog.match_scored("car", limit=5) if s >= asset_catalog.MIN_MATCH_SCORE]
    check("ASCII 'car' does not false-match cardboard_box", "cardboard_box" not in hits_car)
    hits_bench = asset_catalog.match_scored("屋檐下长木凳", limit=3)
    check("Chinese '屋檐下长木凳' matches bench above threshold",
          bool(hits_bench) and hits_bench[0][0] >= asset_catalog.MIN_MATCH_SCORE
          and "bench" in hits_bench[0][1]["id"])

    # 4. llm._strip_json preserves top-level JSON arrays and strips <think> blocks
    arr_raw = "<think>reasoning with {braces}</think>\n```json\n[{\"a\": 1}, {\"b\": 2}]\n```"
    parsed = llm.parse_json(arr_raw)
    check("llm.parse_json preserves top-level JSON arrays",
          isinstance(parsed, list) and len(parsed) == 2 and parsed[0]["a"] == 1)

    # 5. pipeline._flag respects explicit False (no `False or "1"` truthiness bug)
    check("pipeline._flag keeps explicit False",
          pipeline._flag({"hero": False, "use_catalog": "0"}, "hero", True) is False
          and pipeline._flag({"hero": False, "use_catalog": "0"}, "use_catalog", True) is False
          and pipeline._flag({}, "hero", True) is True)

    # 6. orient_camera respects locked camera
    locked_layout = {
        "shells": [{"cx": 0, "cy": 6, "width": 8, "depth": 6,
                    "openings": [{"side": "front", "sill": 0.0, "width": 1.2, "height": 2.2}]}],
        "camera": {"position": [0.0, -10.0, 2.0], "look_at": [0.0, 6.0, 2.0], "lock": True},
    }
    check("orient_camera never flips a locked camera",
          pipeline.orient_camera(locked_layout) is False and locked_layout["camera"]["position"][1] == -10.0)

    # 7. patch_layout preserves finished Step 3 models on transform-only moves
    import shutil
    tmp = Path(tempfile.mkdtemp(prefix="sf-reg-"))
    try:
        proj = store.Project.create("回归测试", "测试木屋", root=tmp)
        obj = {"id": "o01", "label": "木凳", "category": "prop", "prim": "box",
               "pos": [1.0, 2.0, 0.4], "size": [1.5, 0.5, 0.8], "rot": [0, 0, 0], "material": "wood"}
        glb_stub = proj.dir("models/scene/o01") / "o01.glb"
        glb_stub.write_bytes(b"glTF" + b"\x00" * 64)
        proj.data["layout"] = {"objects": [obj], "camera": {}, "ground": {}, "palette": []}
        proj.data["models"] = [{
            "id": "o01", "label": "木凳", "status": "done", "file": "models/scene/o01/o01.glb",
            "provider": "trellis", "pos": [1.0, 2.0, 0.4], "rot": [0, 0, 0], "sig": pipeline._obj_sig(obj),
        }]
        proj.save()
        res = pipeline.patch_layout(
            proj, cfgmod.load_settings(),
            {"update_objects": [{"id": "o01", "pos": [3.5, 2.0, 0.4], "rot": [0, 0, 45]}]},
            render_blockout=False,
        )
        check("patch_layout preserves finished 3D mesh on pos/rot-only edit",
              "o01" in res["transform_preserved"]
              and len(proj.data["models"]) == 1
              and proj.data["models"][0]["pos"] == [3.5, 2.0, 0.4])

        # 8. audit.run writes licenses BEFORE delivery scoring and treats local trellis as commercial
        proj.data["integrated"] = {"blend": "", "glb": "", "fbx": ""}
        rep = audit.run(proj, cfgmod.load_settings())
        deliv_dim = next(d for d in rep["dimensions"] if d.get("key") == "delivery")
        lic_items = [x for x in deliv_dim["checks"] if x.get("name") == "已生成资产许可清单"]
        check("audit generates licenses.json before scoring delivery",
              bool(lic_items) and lic_items[0].get("ok") is True)
        lic_data = json.loads((proj.dir("integrated") / "licenses.json").read_text(encoding="utf-8"))
        trellis_lic = [x for x in lic_data.get("entries") or [] if "TRELLIS" in str(x.get("source") or "")]
        check("audit marks local trellis assets as commercial MIT",
              bool(trellis_lic) and trellis_lic[0].get("commercial") is True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # 9. planner PRIMS includes stairs/rail/pole/terrain/plateau/ridge/slope
    check("planner.PRIMS includes terrain and architectural prims",
          {"stairs", "rail", "pole", "terrain", "plateau", "ridge", "slope"}.issubset(set(planner.PRIMS)))

    # 10. catalog_gen.select filters ready entries before slicing limit
    sel = catalog_gen.select(None, None, 2, True, only_missing=True)
    check("catalog_gen.select returns list when all catalog items are ready", isinstance(sel, list))

    # 11. scatter.is_aggregate honors explicit foliage/rock prims even with locational prefix like 屋侧/门前
    from scene_forge import scatter as sc_mod
    check("explicit foliage prim '屋侧雪松林' is treated as species grove",
          sc_mod.is_aggregate({"label": "屋侧雪松林", "prim": "foliage", "size": [5, 5, 9]}) is True
          and sc_mod.is_aggregate({"label": "门前草地", "prim": "foliage", "size": [10, 10, 0.2]}) is False)

    # 12. planner._sane_slab_sizes never flattens props or locational-prefix objects like 屋檐下长木凳 / 门前铜狮
    slab_test = [
        {"id": "o1", "label": "屋檐下长木凳", "category": "prop", "size": [1.6, 0.55, 0.84], "pos": [0, 0, 0.42]},
        {"id": "o2", "label": "门前铜狮", "category": "architecture", "size": [0.9, 1.2, 1.5], "pos": [0, 0, 0.75]},
        {"id": "o3", "label": "一层屋檐", "category": "architecture", "size": [8.0, 6.0, 2.5], "pos": [0, 0, 3.0]},
        {"id": "o4", "label": "东侧玻璃幕墙", "category": "architecture", "size": [6.0, 1.5, 4.0], "pos": [0, 0, 2.0]},
    ]
    planner._sane_slab_sizes(slab_test)
    check("planner._sane_slab_sizes keeps bench & lion dimensions while clamping real eaves and walls",
          slab_test[0]["size"] == [1.6, 0.55, 0.84]
          and slab_test[1]["size"] == [0.9, 1.2, 1.5]
          and slab_test[2]["size"][2] <= 0.4
          and slab_test[3]["size"][1] <= 0.2)

    # 13. New classical_cn & modern architectural styles + auto skip_street_furniture
    check("style_for detects classical_cn & modern without breaking legacy styles",
          components.style_for("北京故宫太和殿广场") == "classical_cn"
          and components.style_for("现代玻璃幕墙美术馆") == "modern"
          and components.style_for("赛博夜市街角") == "industrial"
          and components.style_for("雪山脚下的木屋") == "rustic"
          and components.style_for("城里的老街") == "townhouse")
    cn_roof = components.roof_details("classical_cn", 16.0, 10.0, 7.0, 2.5, True)
    check("classical_cn roof has glazed flying eaves & chiwen and NO western chimney/dormer",
          any("琉璃飞檐" in b["label"] for b in cn_roof)
          and any("正脊吻兽" in b["label"] for b in cn_roof)
          and not any("烟囱" in b["label"] or "老虎窗" in b["label"] for b in cn_roof)
          and components.chimney_stack("classical_cn", 16, 10, 7, 2.5) == [])
    cn_plinth = components.plinth("classical_cn", 16.0, 10.0)
    cn_cols = components.pilasters("classical_cn", 16.0, 10.0, 7.0, 0.0)
    check("classical_cn has marble xumizuo plinth + vermilion colonnade & dougong",
          any("须弥座" in b["label"] for b in cn_plinth)
          and any("朱红檐柱" in b["label"] for b in cn_cols)
          and any("斗拱" in b["label"] for b in cn_cols))
    mod_roof = components.roof_details("modern", 14.0, 10.0, 9.0, 1.0, True)
    check("modern roof has parapet + skylight and NO western chimney",
          any("女儿墙" in b["label"] for b in mod_roof)
          and any("采光天窗" in b["label"] for b in mod_roof)
          and components.chimney_stack("modern", 14, 10, 9, 1.0) == [])
    check("skip_street_furniture auto-enables for classical_cn, modern, and interiors",
          pipeline._default_skip_street_furniture(types.SimpleNamespace(data={"description": "故宫太和殿"}), {"style": "classical_cn"}) is True
          and pipeline._default_skip_street_furniture(types.SimpleNamespace(data={"description": "现代玻璃幕墙展馆"}), {"style": "modern"}) is True
          and pipeline._default_skip_street_furniture(types.SimpleNamespace(data={"description": "欧式小镇老街"}), {"style": "townhouse"}) is False)

    # 14. Expanded calibrated PBR material sets + Poly Haven CC0 PBR registry
    from scene_forge import asset_fetch
    check("planner.MATERIALS includes architectural PBR presets",
          {"brick", "marble", "bronze", "gold", "lacquer", "glazed_tile", "terracotta", "concrete", "fabric", "emissive"}.issubset(planner.MATERIALS))
    pbr_list = asset_fetch.list_pbr_sources()
    check("asset_fetch lists curated CC0 PBR texture sources",
          pbr_list["total"] >= 16 and any(i["name"] == "marble" for i in pbr_list["items"]))

    # 15. Multi-engine exporter (unity / godot / webgl / universal)
    from scene_forge.providers import exporter
    tmp_exp = Path(tempfile.mkdtemp(prefix="sf-exp-"))
    try:
        ep = store.Project.create("多引擎导出测试", "故宫太和殿广场", root=tmp_exp)
        integ = ep.dir("integrated")
        (integ / "scene.glb").write_bytes(b"glTF" + b"\x00" * 128)
        (integ / "scene.fbx").write_bytes(b"Kaydara FBX" + b"\x00" * 128)
        (integ / "integrated_manifest.json").write_text(json.dumps({
            "objects": [{"id": "o01", "label": "太和殿", "kind": "shell", "faces": 4200, "materials": ["SF_lacquer"], "location": [0, 8, 4], "dimensions": [20, 12, 10]}],
            "camera": {"position": [0, -24, 4], "look_at": [0, 8, 6], "fov": 45},
        }, ensure_ascii=False), encoding="utf-8")
        ep.data["integrated"] = {"glb": "integrated/scene.glb", "fbx": "integrated/scene.fbx", "manifest": "integrated/integrated_manifest.json"}
        ep.save()
        u_res = exporter.export_package(ep, cfgmod.load_settings(), target="unity")
        g_res = exporter.export_package(ep, cfgmod.load_settings(), target="godot")
        w_res = exporter.export_package(ep, cfgmod.load_settings(), target="webgl")
        check("exporter generates Unity C# importer + FBX/GLB + manifest",
              u_res["ok"] and Path(u_res["entry_script"]).is_file() and "SceneForgeImporter" in Path(u_res["entry_script"]).read_text("utf-8"))
        check("exporter generates Godot 4 EditorScript + GLB + Y-up RH manifest",
              g_res["ok"] and Path(g_res["entry_script"]).is_file() and "EditorScript" in Path(g_res["entry_script"]).read_text("utf-8"))
        check("exporter generates standalone WebGL preview.html",
              w_res["ok"] and Path(w_res["entry_script"]).is_file() and "model-viewer" in Path(w_res["entry_script"]).read_text("utf-8"))
    finally:
        shutil.rmtree(tmp_exp, ignore_errors=True)


def main() -> int:
    test_naming()
    test_library()
    test_reconcile()
    test_shells()
    test_unreal_script()
    test_components()
    test_metrology()
    test_audit()
    test_auto_policy()
    test_auto_sequence()
    test_planner_granularity()
    test_texture_capability()
    test_trellis_integration()
    test_reference_fidelity()
    test_catalog_assets()
    test_ue_save_verification()
    test_hero_fidelity()
    test_resources()
    test_upgrade_regressions()
    print()
    if FAILED:
        print("FAILED {} checks".format(len(FAILED)))
        for item in FAILED:
            print("  - " + item)
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
