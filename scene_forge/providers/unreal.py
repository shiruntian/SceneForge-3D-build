"""Unreal Engine 5 hand-off: project skeleton, import script, lighting, launch.

We do not try to speak to the editor over a socket. Instead we generate a real
UE project plus a Python script that UE runs itself (UnrealEditor.exe
<uproject> -ExecutePythonScript=...), so the user sees the result in the editor
and every step is a file they can inspect or re-run.
"""
from __future__ import annotations

import json
import math
import os
import subprocess
import time
from pathlib import Path

from .. import config


UE_IMPORT_TEMPLATE = r'''# SceneForge -> Unreal Engine import script (generated, safe to edit and re-run).
import json
import os
import shutil
import traceback
from pathlib import Path

import unreal

MANIFEST = __MANIFEST__
RESULT = __RESULT__

ROOT = "/Game/SceneForge"
IMPORTED_PATHS = {}

REPORT = {"steps": [], "warnings": [], "objects": []}


def note(step, ok, detail=""):
    REPORT["steps"].append({"step": step, "ok": bool(ok), "detail": str(detail)[:400]})
    unreal.log("[SceneForge] {} {} {}".format(step, "OK" if ok else "FAIL", detail))
    write_result()


def warn(msg):
    REPORT["warnings"].append(str(msg)[:400])
    unreal.log_warning("[SceneForge] " + str(msg))
    write_result()


def write_result():
    try:
        with open(RESULT, "w", encoding="utf-8") as fh:
            json.dump(REPORT, fh, ensure_ascii=False, indent=2)
    except Exception:
        pass


def load_manifest():
    with open(MANIFEST, "r", encoding="utf-8") as fh:
        return json.load(fh)


def ensure_level(name):
    les = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
    path = ROOT + "/" + name
    try:
        les.new_level(path)
        note("level", True, path)
        return path
    except Exception as exc:
        warn("新建关卡失败：{}".format(exc))
        return ""


APP_ASSETS = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "assets")
PBR_ROOT = os.path.join(APP_ASSETS, "textures", "pbr")
PBR_FOLDER = {"plaster": "plaster", "stone": "concrete", "concrete": "concrete", "wood": "wood",
              "roof": "roof", "metal": "metal", "snow": "snow", "tile": "concrete"}
PBR_TILE_M = {"plaster": 3.0, "concrete": 2.5, "wood": 1.5, "roof": 1.2, "metal": 1.0, "snow": 13.0}


def pbr_local_maps(kind):
    """Local CC0 map set for a material kind: (diffuse, normal, roughness)."""
    folder = PBR_FOLDER.get(str(kind or "").lower())
    if not folder:
        return None
    base = os.path.join(PBR_ROOT, folder)
    paths = tuple(os.path.join(base, "{}_{}.png".format(folder, s)) for s in ("diff", "nor", "rough"))
    return paths if all(os.path.isfile(x) for x in paths) else None


def import_textures(textures, objects=None):
    textures = textures or []
    objects = objects or []
    tasks = []
    for item in textures:
        path = item.get("file")
        if not path or not os.path.isfile(path):
            continue
        task = unreal.AssetImportTask()
        task.filename = path
        task.destination_path = ROOT + "/Textures"
        task.destination_name = item.get("name") or os.path.splitext(os.path.basename(path))[0]
        task.automated = True
        task.replace_existing = True
        task.save = True
        tasks.append(task)
    kinds = {str(o.get("material") or "stone") for o in objects}
    seen = set()
    for kind in kinds:
        maps = pbr_local_maps(kind)
        if not maps:
            continue
        for path in maps:
            if path in seen:
                continue
            seen.add(path)
            task = unreal.AssetImportTask()
            task.filename = path
            task.destination_path = ROOT + "/Textures"
            task.destination_name = os.path.splitext(os.path.basename(path))[0]
            task.automated = True
            task.replace_existing = True
            task.save = True
            tasks.append(task)
    if tasks:
        unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks(tasks)
        if not unreal.EditorAssetLibrary.does_directory_exist(ROOT + "/Textures"):
            warn("贴图导入后目录不存在")
        else:
            unreal.log("[SceneForge] imported {} textures".format(len(tasks)))
    imported = {os.path.splitext(os.path.basename(t.filename))[0]: t.filename for t in tasks}
    configure_textures(imported)
    return imported


def configure_textures(imported):
    """Normal and roughness maps must not be decoded as sRGB colour.

    Imported as plain colour, a normal map loses its sign distribution and the
    surface lights wrong; a roughness map shifts by a gamma step. This is the
    difference between "textured" and "correctly textured".
    """
    fixed = 0
    for name in list((imported or {}).keys()):
        asset = unreal.EditorAssetLibrary.load_asset(ROOT + "/Textures/" + name)
        if not asset:
            continue
        low = str(name).lower()
        try:
            if low.endswith("_nor"):
                asset.set_editor_property("srgb", False)
                asset.set_editor_property("compression_settings",
                                          unreal.TextureCompressionSettings.TC_NORMALMAP)
            elif low.endswith("_rough"):
                asset.set_editor_property("srgb", False)
                asset.set_editor_property("compression_settings",
                                          unreal.TextureCompressionSettings.TC_GRAYSCALE)
            else:
                asset.set_editor_property("srgb", True)
            unreal.EditorAssetLibrary.save_asset(ROOT + "/Textures/" + name)
            fixed += 1
        except Exception as exc:  # noqa: BLE001
            warn("贴图设置失败 {}：{}".format(name, exc))
    note("textures", fixed > 0, "{} textures configured".format(fixed))


def resolve_mesh(obj_id):
    """Find the imported mesh for a manifest id.

    UE appends a numeric suffix when the asset name is taken (o04 imported as
    o041), so the manifest id is not always the asset name. Fall back to a prefix
    match inside the Meshes folder before giving up.
    """
    ident = str(obj_id or "")
    if not ident:
        return None
    candidates = [IMPORTED_PATHS.get(ident), ROOT + "/Meshes/" + ident]
    for path in candidates:
        if not path:
            continue
        mesh = load_asset(path)
        if mesh:
            return mesh
    try:
        assets = unreal.EditorAssetLibrary.list_assets(ROOT + "/Meshes", recursive=False, include_folder=False)
    except Exception:
        assets = []
    for path in assets:
        name = str(path).split("/")[-1].split(".")[0]
        if name == ident:
            return load_asset(path)
        if name.startswith(ident) and name[len(ident):].isdigit():
            return load_asset(path)
    return None


def configure_meshes(objs, verbose=False):
    """Enable Nanite where the engine supports it.

    Nanite gives the architecture a free LOD chain, which is what makes a scene
    with 1400 mouldings usable in a real project instead of a demo.
    """
    try:
        sms = unreal.get_editor_subsystem(unreal.StaticMeshEditorSubsystem)
    except Exception:
        sms = None
    enabled = 0
    settings = None
    for obj in objs or []:
        # the Interchange importer does not always report the created objects, so
        # IMPORTED_PATHS can be empty; the manifest id is the asset name anyway
        mesh = resolve_mesh(obj.get("id"))
        if not mesh:
            REPORT.setdefault("nanite_debug", {"errors": []}).setdefault("missing", []).append(str(obj.get("id")))
            continue
        done = False
        settings = None
        try:
            settings = unreal.MeshNaniteSettings()
            # the property is "enabled" in 5.8 (older docs say "enable")
            used = False
            for prop in ("enabled", "enable"):
                try:
                    settings.set_editor_property(prop, True)
                    used = True
                    break
                except Exception:
                    continue
            if not used:
                settings = None
        except Exception:
            settings = None
        if settings is not None and sms is not None:
            # signature in 5.8: (static_mesh, nanite_settings, apply_changes=True)
            try:
                sms.set_nanite_settings(mesh, settings, True)
                done = bool(getattr(sms.get_nanite_settings(mesh), "enabled", True))
            except Exception as exc:  # noqa: BLE001
                dbg = REPORT.setdefault("nanite_debug", {"errors": []})
                if len(dbg["errors"]) < 3:
                    dbg["errors"].append(str(exc)[:200])
                done = False
        if not done and settings is not None:
            try:
                mesh.set_editor_property("nanite_settings", settings)
                done = True
            except Exception:
                done = False
        if done:
            enabled += 1
        elif verbose:
            warn("Nanite 未开启：{}".format(obj.get("id")))
    note("nanite", enabled > 0, "{} / {} meshes".format(enabled, len(objs or [])))
    REPORT["nanite"] = enabled
    dbg = REPORT.setdefault("nanite_debug", {"errors": []})
    dbg.update({"sms": sms is not None, "settings": settings is not None,
                "objs": len(objs or []), "paths": len(IMPORTED_PATHS)})


def import_meshes(objects):
    tasks = []
    for obj in objects:
        fbx = obj.get("fbx")
        if not fbx or not os.path.isfile(fbx):
            warn("缺少 FBX：" + str(fbx))
            continue
        task = unreal.AssetImportTask()
        task.filename = fbx
        task.destination_path = ROOT + "/Meshes"
        # the id is already unique and ASCII-safe; appending a (possibly CJK)
        # label made the asset name differ from the manifest key
        task.destination_name = str(obj.get("id"))
        task.automated = True
        task.replace_existing = True
        task.save = True
        ui = unreal.FbxImportUI()
        try:
            ui.import_mesh = True
            ui.import_as_skeletal = False
            # the AI meshes carry projected reference textures inside the FBX
            ui.import_materials = True
            ui.import_textures = True
            data = ui.static_mesh_import_data
            data.combine_meshes = True
            data.generate_lightmap_u_vs = True
            data.auto_generate_collision = True
            data.import_uniform_scale = 1.0
        except Exception as exc:
            warn("FBX 导入选项设置失败：{}".format(exc))
        task.options = ui
        tasks.append((obj, task))
    IMPORTED_PATHS.clear()
    if tasks:
        unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks([t for _, t in tasks])
        unreal.EditorAssetLibrary.save_directory(ROOT + "/Meshes", only_if_is_dirty=False, recursive=True)
        for obj, task in tasks:
            for asset in task.get_objects():
                try:
                    path = unreal.EditorAssetLibrary.get_path_name_for_loaded_object(asset)
                except Exception:
                    path = None
                if path:
                    IMPORTED_PATHS[str(obj.get("id"))] = path.split(".")[0]
                    break
        note("meshes", True, "{} meshes".format(len(tasks)))
    return [o for o, _ in tasks]


KIND_COLOR = {
    "plaster": (0.86, 0.82, 0.74), "stone": (0.55, 0.55, 0.53), "concrete": (0.62, 0.62, 0.6),
    "wood": (0.45, 0.30, 0.19), "roof": (0.55, 0.28, 0.2), "metal": (0.6, 0.62, 0.65),
    "glass": (0.62, 0.74, 0.8), "snow": (0.93, 0.95, 0.97), "sand": (0.78, 0.72, 0.6),
    "moss": (0.37, 0.45, 0.3), "foliage": (0.28, 0.42, 0.24), "tile": (0.58, 0.42, 0.36),
}


def kind_color(kind, fallback=None):
    if fallback:
        return fallback
    return KIND_COLOR.get(str(kind or "").lower(), (0.6, 0.6, 0.6))


MATERIAL_ROOT = ROOT + "/Materials"
# versioned on purpose: a master material is only built once per project, so a
# graph change needs a new asset name or existing projects keep the old one
MASTER_MAT = MATERIAL_ROOT + "/M_SF_Master_v2"


def load_asset(path):
    try:
        return unreal.EditorAssetLibrary.load_asset(path)
    except Exception:
        return None


def _node(mat, cls_name, x, y):
    """Create a material expression by class *name*.

    The old graph referenced unreal.MaterialExpressionNormalMap, which does not
    exist in UE 5.x Python, so every material aborted and fell back to the grey
    engine material. Looking the class up dynamically means one missing node
    degrades the graph instead of killing it.
    """
    cls = getattr(unreal, cls_name, None)
    if cls is None:
        warn("材质节点类不存在：{}".format(cls_name))
        return None
    try:
        return unreal.MaterialEditingLibrary.create_material_expression(mat, cls, x, y)
    except Exception as exc:  # noqa: BLE001
        warn("创建材质节点失败 {}：{}".format(cls_name, exc))
        return None


def make_master_material():
    """One parameterised graph; every material kind is an instance of it."""
    if unreal.EditorAssetLibrary.does_asset_exist(MASTER_MAT):
        existing = load_asset(MASTER_MAT)
        if existing:
            # the v2 graph always carries the wear multiply; report it even when
            # the asset was built by an earlier run
            REPORT["vertex_wear"] = True
            return existing
    try:
        mat = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
            "M_SF_Master_v2", MATERIAL_ROOT, unreal.Material, unreal.MaterialFactoryNew())
    except Exception as exc:  # noqa: BLE001
        warn("母材质创建失败：{}".format(exc))
        return None
    if not mat:
        return None
    mel = unreal.MaterialEditingLibrary
    coord = _node(mat, "MaterialExpressionTextureCoordinate", -1200, 0)
    albedo = _node(mat, "MaterialExpressionTextureSampleParameter2D", -900, 60)
    tint = _node(mat, "MaterialExpressionVectorParameter", -1200, 320)
    mix = _node(mat, "MaterialExpressionMultiply", -520, 160)
    normal = _node(mat, "MaterialExpressionTextureSampleParameter2D", -900, -260)
    rough = _node(mat, "MaterialExpressionScalarParameter", -520, -260)
    wear = _node(mat, "MaterialExpressionVertexColor", -760, 470)
    wear_mix = _node(mat, "MaterialExpressionMultiply", -260, 320)
    if not (coord and albedo and tint and mix):
        warn("母材质节点不完整，回退逐材质建图")
        return None
    albedo.set_editor_property("parameter_name", "BaseTex")
    mel.connect_material_expressions(coord, "", albedo, "UVs")
    tint.set_editor_property("parameter_name", "Tint")
    tint.set_editor_property("default_value", unreal.LinearColor(1.0, 1.0, 1.0, 1.0))
    mel.connect_material_expressions(tint, "", mix, "A")
    mel.connect_material_expressions(albedo, "RGB", mix, "B")
    if wear and wear_mix:
        # vertex colour carries the wear layer baked in Blender (grime near the
        # ground, dirt on up-facing surfaces, large-scale tonal variation)
        mel.connect_material_expressions(mix, "", wear_mix, "A")
        mel.connect_material_expressions(wear, "RGB", wear_mix, "B")
        mel.connect_material_property(wear_mix, "", unreal.MaterialProperty.MP_BASE_COLOR)
        REPORT["vertex_wear"] = True
    else:
        mel.connect_material_property(mix, "", unreal.MaterialProperty.MP_BASE_COLOR)
    if normal:
        normal.set_editor_property("parameter_name", "NormalTex")
        mel.connect_material_expressions(coord, "", normal, "UVs")
        wired = False
        try:
            # the correct way from Python: sample as a normal map, then feed RGB
            normal.set_editor_property("sampler_type", unreal.MaterialSamplerType.SAMPLERTYPE_NORMAL)
            mel.connect_material_property(normal, "RGB", unreal.MaterialProperty.MP_NORMAL)
            wired = True
        except Exception as exc:  # noqa: BLE001
            warn("法线接入失败：{}".format(exc))
        if not wired:
            node = _node(mat, "MaterialExpressionNormalMap", -520, -300)
            if node:
                mel.connect_material_expressions(normal, "RGB", node, "Color")
                mel.connect_material_property(node, "", unreal.MaterialProperty.MP_NORMAL)
    if rough:
        rough.set_editor_property("parameter_name", "Roughness")
        rough.set_editor_property("default_value", float(REPORT.get("roughness", 0.6)))
        mel.connect_material_property(rough, "", unreal.MaterialProperty.MP_ROUGHNESS)
    try:
        mat.set_editor_property("two_sided", True)
    except Exception:
        pass
    mel.recompile_material(mat)
    unreal.EditorAssetLibrary.save_asset(MASTER_MAT)
    return mat


TERRAIN_MAT = MATERIAL_ROOT + "/M_SF_Terrain"
TERRAIN_LAYER_KINDS = ("moss", "stone", "plaster")  # grass / rock / snow


def make_terrain_material(data):
    """Three-layer terrain material: grass, rock and snow blended by the masks.

    The masks ride in the vertex colours baked by Blender (R = slope/rock,
    G = height/snow), so no landscape layer info asset is needed.
    """
    texture_files = (data or {}).get("texture_files") or {}
    if not unreal.EditorAssetLibrary.does_asset_exist(TERRAIN_MAT):
        try:
            mat = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
                "M_SF_Terrain", MATERIAL_ROOT, unreal.Material, unreal.MaterialFactoryNew())
        except Exception as exc:  # noqa: BLE001
            warn("地形母材质创建失败：{}".format(exc))
            return None
        if not mat:
            return None
        mel = unreal.MaterialEditingLibrary
        vcol = _node(mat, "MaterialExpressionVertexColor", -1300, 300)
        grass = _node(mat, "MaterialExpressionTextureSampleParameter2D", -1000, 420)
        rock = _node(mat, "MaterialExpressionTextureSampleParameter2D", -1000, 120)
        snow = _node(mat, "MaterialExpressionTextureSampleParameter2D", -1000, -180)
        mask_r = _node(mat, "MaterialExpressionComponentMask", -1000, 640)
        mask_g = _node(mat, "MaterialExpressionComponentMask", -1000, -420)
        lerp1 = _node(mat, "MaterialExpressionLinearInterpolate", -620, 300)
        lerp2 = _node(mat, "MaterialExpressionLinearInterpolate", -320, 160)
        rough = _node(mat, "MaterialExpressionScalarParameter", -320, -220)
        if not (vcol and grass and rock and snow and mask_r and mask_g and lerp1 and lerp2):
            warn("地形材质节点不完整，回退普通材质")
            return None
        try:
            for node, name in ((grass, "GrassTex"), (rock, "RockTex"), (snow, "SnowTex")):
                node.set_editor_property("parameter_name", name)
            mask_r.set_editor_property("r", True)
            mask_r.set_editor_property("g", False)
            mask_r.set_editor_property("b", False)
            mask_g.set_editor_property("r", False)
            mask_g.set_editor_property("g", True)
            mask_g.set_editor_property("b", False)
            mel.connect_material_expressions(vcol, "RGB", mask_r, "")
            mel.connect_material_expressions(vcol, "RGB", mask_g, "")
            mel.connect_material_expressions(grass, "RGB", lerp1, "A")
            mel.connect_material_expressions(rock, "RGB", lerp1, "B")
            mel.connect_material_expressions(mask_r, "R", lerp1, "Alpha")
            mel.connect_material_expressions(lerp1, "", lerp2, "A")
            mel.connect_material_expressions(snow, "RGB", lerp2, "B")
            mel.connect_material_expressions(mask_g, "R", lerp2, "Alpha")
            mel.connect_material_property(lerp2, "", unreal.MaterialProperty.MP_BASE_COLOR)
            if rough:
                rough.set_editor_property("parameter_name", "Roughness")
                rough.set_editor_property("default_value", 0.93)
                mel.connect_material_property(rough, "", unreal.MaterialProperty.MP_ROUGHNESS)
            mel.recompile_material(mat)
            unreal.EditorAssetLibrary.save_asset(TERRAIN_MAT)
            note("terrain_material", True, "3 layers")
        except Exception as exc:  # noqa: BLE001
            warn("地形材质建图失败：{}".format(exc))
            return None
    master = load_asset(TERRAIN_MAT)
    if not master:
        return None
    inst_path = MATERIAL_ROOT + "/MI_terrain"
    try:
        if unreal.EditorAssetLibrary.does_asset_exist(inst_path):
            try:
                unreal.EditorAssetLibrary.delete_asset(inst_path)
            except Exception:
                pass
        factory = unreal.MaterialInstanceConstantFactoryNew()
        mi = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
            "MI_terrain", MATERIAL_ROOT, unreal.MaterialInstanceConstant, factory)
        mel = unreal.MaterialEditingLibrary
        mel.set_material_instance_parent(mi, master)
        for layer, kind in zip(("GrassTex", "RockTex", "SnowTex"), TERRAIN_LAYER_KINDS):
            path = texture_files.get(kind)
            tex = None
            if path and os.path.isfile(path):
                tex = load_asset(ROOT + "/Textures/" + os.path.splitext(os.path.basename(path))[0])
            if tex:
                mel.set_material_instance_texture_parameter_value(mi, layer, tex)
        mel.update_material_instance(mi)
        unreal.EditorAssetLibrary.save_asset(inst_path)
        return mi
    except Exception as exc:  # noqa: BLE001
        warn("地形材质实例失败：{}".format(exc))
        return None


def make_material(kind, color, texture_path):
    """A material instance off the master graph, so the graph is built once."""
    kind = str(kind or "stone")
    name = "MI_" + kind
    asset_path = MATERIAL_ROOT + "/" + name
    maps = pbr_local_maps(kind)
    albedo = load_asset(ROOT + "/Textures/" + os.path.splitext(os.path.basename(maps[0]))[0]) if maps else None
    if albedo is None and texture_path and os.path.isfile(texture_path):
        albedo = load_asset(ROOT + "/Textures/" + os.path.splitext(os.path.basename(texture_path))[0])
    normal_tex = load_asset(ROOT + "/Textures/" + os.path.splitext(os.path.basename(maps[1]))[0]) if maps else None
    master = make_master_material()
    if master:
        try:
            if unreal.EditorAssetLibrary.does_asset_exist(asset_path):
                try:
                    unreal.EditorAssetLibrary.delete_asset(asset_path)
                except Exception:
                    pass
            factory = unreal.MaterialInstanceConstantFactoryNew()
            mi = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
                name, MATERIAL_ROOT, unreal.MaterialInstanceConstant, factory)
            if not mi:
                raise RuntimeError("素材实例创建失败")
            mel = unreal.MaterialEditingLibrary
            mel.set_material_instance_parent(mi, master)
            mel.set_material_instance_vector_parameter_value(
                mi, "Tint", unreal.LinearColor(color[0], color[1], color[2], 1.0))
            try:
                mel.set_material_instance_scalar_parameter_value(
                    mi, "Roughness", float(REPORT.get("roughness", 0.6)))
            except Exception:
                pass
            if albedo:
                mel.set_material_instance_texture_parameter_value(mi, "BaseTex", albedo)
            if normal_tex:
                mel.set_material_instance_texture_parameter_value(mi, "NormalTex", normal_tex)
            unreal.MaterialEditingLibrary.update_material_instance(mi)
            unreal.EditorAssetLibrary.save_asset(asset_path)
            return mi
        except Exception as exc:  # noqa: BLE001
            warn("材质实例创建失败（{}），退回逐材质建图".format(exc))
    return make_material_graph(kind, color, texture_path)


def make_material_graph(kind, color, texture_path):
    folder = ROOT + "/Materials"
    name = "M_" + str(kind)
    asset_path = folder + "/" + name
    if unreal.EditorAssetLibrary.does_asset_exist(asset_path):
        # old versions of this script produced a broken graph: rebuild it
        try:
            unreal.EditorAssetLibrary.delete_asset(asset_path)
        except Exception:
            return unreal.EditorAssetLibrary.load_asset(asset_path)
    tools = unreal.AssetToolsHelpers.get_asset_tools()
    try:
        mat = tools.create_asset(name, folder, unreal.Material, unreal.MaterialFactoryNew())
        mel = unreal.MaterialEditingLibrary
        base = mel.create_material_expression(mat, unreal.MaterialExpressionVectorParameter, -420, 120)
        base.set_editor_property("parameter_name", "BaseColor")
        base.set_editor_property("default_value", unreal.LinearColor(color[0], color[1], color[2], 1.0))
        tex = None
        if texture_path and os.path.isfile(texture_path):
            tex_name = os.path.splitext(os.path.basename(texture_path))[0]
            tex = unreal.EditorAssetLibrary.load_asset(ROOT + "/Textures/" + tex_name)
        maps = pbr_local_maps(kind)
        if maps:
            tex_name = os.path.splitext(os.path.basename(maps[0]))[0]
            diff = unreal.EditorAssetLibrary.load_asset(ROOT + "/Textures/" + tex_name)
            nor_name = os.path.splitext(os.path.basename(maps[1]))[0]
            nor = unreal.EditorAssetLibrary.load_asset(ROOT + "/Textures/" + nor_name)
            rough_name = os.path.splitext(os.path.basename(maps[2]))[0]
            rough_tex = unreal.EditorAssetLibrary.load_asset(ROOT + "/Textures/" + rough_name)
        else:
            diff = nor = rough_tex = None
        if diff:
            # metric UVs come from Blender (1 UV unit = 1 m), so the mapping scale
            # is just 1/tile and matches what the Blender render used
            coord = mel.create_material_expression(mat, unreal.MaterialExpressionTextureCoordinate, -1080, 120)
            mapping = mel.create_material_expression(mat, unreal.MaterialExpressionTextureSampleParameter2D, -820, 120)
            mapping.set_editor_property("parameter_name", "BaseTex")
            mapping.set_editor_property("texture", diff)
            mel.connect_material_expressions(coord, "", mapping, "UVs")
            tile = float(PBR_TILE_M.get(str(kind).lower(), 2.0))
            mul = mel.create_material_expression(mat, unreal.MaterialExpressionMultiply, -380, 180)
            mel.connect_material_expressions(base, "RGB", mul, "A")
            mel.connect_material_expressions(mapping, "RGB", mul, "B")
            mel.connect_material_property(mul, "", unreal.MaterialProperty.MP_BASE_COLOR)
            if nor:
                nsample = mel.create_material_expression(mat, unreal.MaterialExpressionTextureSampleParameter2D, -820, -160)
                nsample.set_editor_property("parameter_name", "NormalTex")
                nsample.set_editor_property("texture", nor)
                try:
                    nsample.set_editor_property("sampler_type", unreal.MaterialSamplerType.SAMPLERTYPE_NORMAL)
                except Exception:
                    pass
                mel.connect_material_expressions(coord, "", nsample, "UVs")
                mel.connect_material_property(nsample, "RGB", unreal.MaterialProperty.MP_NORMAL)
            if rough_tex:
                rsample = mel.create_material_expression(mat, unreal.MaterialExpressionTextureSampleParameter2D, -820, -420)
                rsample.set_editor_property("parameter_name", "RoughTex")
                rsample.set_editor_property("texture", rough_tex)
                mel.connect_material_expressions(coord, "", rsample, "UVs")
                mel.connect_material_property(rsample, "R", unreal.MaterialProperty.MP_ROUGHNESS)
            # texel density is baked into the UVs, so no extra mapping node
            try:
                mat.set_editor_property("two_sided", True)
            except Exception:
                pass
        else:
            mel.connect_material_property(base, "RGB", unreal.MaterialProperty.MP_BASE_COLOR)
        if not rough_tex:
            rough = mel.create_material_expression(mat, unreal.MaterialExpressionScalarParameter, -420, -180)
            rough.set_editor_property("parameter_name", "Roughness")
            rough.set_editor_property("default_value", float(REPORT.get("roughness", 0.6)))
            mel.connect_material_property(rough, "", unreal.MaterialProperty.MP_ROUGHNESS)
        # diagnostic + safety: if the meshes arrive with inverted winding, a
        # two-sided material still shows them instead of a black silhouette
        try:
            mat.set_editor_property("two_sided", True)
        except Exception:
            pass
        mel.recompile_material(mat)
        unreal.EditorAssetLibrary.save_asset(asset_path)
        return mat
    except Exception as exc:
        warn("材质创建失败（{}），使用引擎默认材质".format(exc))
        try:
            return unreal.EditorAssetLibrary.load_asset("/Engine/BasicShapes/BasicShapeMaterial.BasicShapeMaterial")
        except Exception:
            return None


def clear_previous():
    """Re-running the import used to stack duplicated lights and fog volumes."""
    removed = 0
    try:
        actors = unreal.EditorLevelLibrary.get_all_level_actors()
    except Exception:
        return 0
    stale = {"DirectionalLight", "ExponentialHeightFog", "PostProcessVolume", "SkyLight", "SkyAtmosphere",
             "CameraActor", "SceneCapture2D", "PointLight", "SpotLight", "RectLight", "SkyAtmosphereComponent"}
    for a in actors:
        try:
            label = a.get_actor_label()
        except Exception:
            label = ""
        try:
            cls_name = a.get_class().get_name()
        except Exception:
            cls_name = ""
        if label.startswith("SF_") or cls_name in stale or cls_name == "StaticMeshActor":
            try:
                unreal.EditorLevelLibrary.destroy_actor(a)
                removed += 1
            except Exception:
                pass
    if removed:
        note("cleanup", True, "{} previous actors removed".format(removed))
    return removed


def rot(pitch=0.0, yaw=0.0, roll=0.0):
    """unreal.Rotator takes (roll, pitch, yaw); call sites think in (pitch, yaw)."""
    return unreal.Rotator(float(roll), float(pitch), float(yaw))


def spawn_actor(cls, location, rotation=(0.0, 0.0, 0.0)):
    try:
        subsystem = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
        return subsystem.spawn_actor_from_class(cls, unreal.Vector(*location), rot(rotation[0], rotation[1], rotation[2]))
    except Exception:
        return unreal.EditorLevelLibrary.spawn_actor_from_class(cls, unreal.Vector(*location), rot(rotation[0], rotation[1], rotation[2]))


SKY_COLOR = {
    "dawn": (0.55, 0.63, 0.78), "morning": (0.5, 0.66, 0.85), "day": (0.42, 0.62, 0.9),
    "noon": (0.4, 0.6, 0.92), "dusk": (0.82, 0.55, 0.42), "night": (0.05, 0.07, 0.12),
}


def make_sky_material(color):
    folder = ROOT + "/Materials"
    path = folder + "/M_SF_Sky"
    if unreal.EditorAssetLibrary.does_asset_exist(path):
        unreal.EditorAssetLibrary.delete_asset(path)
    tools = unreal.AssetToolsHelpers.get_asset_tools()
    mat = tools.create_asset("M_SF_Sky", folder, unreal.Material, unreal.MaterialFactoryNew())
    mel = unreal.MaterialEditingLibrary
    mat.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_UNLIT)
    mat.set_editor_property("two_sided", True)
    param = mel.create_material_expression(mat, unreal.MaterialExpressionVectorParameter, -400, 0)
    param.set_editor_property("parameter_name", "SkyColor")
    param.set_editor_property("default_value", unreal.LinearColor(color[0], color[1], color[2], 1.0))
    mel.connect_material_property(param, "", unreal.MaterialProperty.MP_EMISSIVE_COLOR)
    mel.recompile_material(mat)
    unreal.EditorAssetLibrary.save_asset(path)
    return mat


# time-of-day is a look, not just a sun colour: exposure, bloom and grading move
# with it, otherwise "night" is only a darker noon
LIGHT_PRESETS = {
    "dawn": {"sun": (255, 206, 168), "intensity": 2.4, "fog": 0.030, "ev": 0.9,
             "bloom": 0.9, "sat": 1.05, "contrast": 1.00, "sky": 1.0},
    "noon": {"sun": (255, 248, 235), "intensity": 6.0, "fog": 0.012, "ev": 0.2,
             "bloom": 0.5, "sat": 1.00, "contrast": 1.00, "sky": 1.2},
    "dusk": {"sun": (255, 186, 132), "intensity": 4.5, "fog": 0.028, "ev": 0.5,
             "bloom": 1.0, "sat": 1.06, "contrast": 1.02, "sky": 1.0},
    "night": {"sun": (150, 176, 226), "intensity": 5.0, "fog": 0.042, "ev": 1.2,
              "bloom": 1.4, "sat": 0.95, "contrast": 1.05, "sky": 0.6},
}


def light_preset(data):
    light_cfg = data.get("lighting") or {}
    name = str(light_cfg.get("time_of_day") or "dusk").lower()
    preset = dict(LIGHT_PRESETS.get(name, LIGHT_PRESETS["dusk"]))
    for key, cfg_key in (("intensity", "light_intensity"), ("fog", "fog_density"), ("ev", "exposure_ev")):
        if light_cfg.get(cfg_key) is not None:
            preset[key] = float(light_cfg[cfg_key])
    return name, preset


def setup_lighting(data):
    tod, preset = light_preset(data)
    light_cfg = data.get("lighting") or {}
    # The sun has to come from the camera side, or every facade the user looks at
    # is back-lit and renders black (the sky stays bright, which makes it worse).
    # 55 degrees off the camera axis gives a lit face plus a readable shadow side.
    cam = data.get("camera") or {}
    cam_pos = cam.get("position") or [0.0, -25.0, 8.0]
    try:
        cam_azimuth = math.degrees(math.atan2(float(cam_pos[0]), -float(cam_pos[1])))
    except Exception:
        cam_azimuth = 0.0
    # a directional light points along its +X axis, so lighting the side the
    # camera sees means yaw = camera_azimuth + 90; a further 55 degrees puts the
    # key three-quarters to camera-left instead of flat-on
    sun_yaw = cam_azimuth + 90.0 - 55.0
    sun = spawn_actor(unreal.DirectionalLight, [0, 0, 1200], [-38.0, sun_yaw, 0.0])
    try:
        sun.set_actor_label("SF_Sun")
    except Exception:
        pass
    try:
        comp = sun.get_component_by_class(unreal.DirectionalLightComponent)
        # lux scale: a locked-exposure scene needs a physically sized sun
        # exposure is calibrated for this range (see the manual exposure below):
        # pushing the sun higher just clips the sky, not warms the scene
        comp.set_editor_property("intensity", max(1500.0, float(preset["intensity"]) * 1200.0))
        sun_rgb = preset.get("sun") or (
            int(light_cfg.get("r", 255)), int(light_cfg.get("g", 222)), int(light_cfg.get("b", 186)))
        comp.set_editor_property("light_color", unreal.Color(int(sun_rgb[0]), int(sun_rgb[1]), int(sun_rgb[2]), 255))
        comp.set_editor_property("atmosphere_sun_light", True)
        comp.set_editor_property("cast_shadows", True)
        comp.set_mobility(unreal.ComponentMobility.MOVABLE)
        # the primary sun wins against the fill light: without a priority the
        # engine warns that several directional lights compete for forward shading
        try:
            comp.set_editor_property("forward_shading_priority", 5)
        except Exception:
            pass
    except Exception as exc:
        warn("平行光设置失败：{}".format(exc))
    try:
        # SkyAtmosphere gives the level a real sky and something for the skylight
        # to capture; exposure is calibrated for it (see the post process below)
        atmo = spawn_actor(unreal.SkyAtmosphere, [0, 0, 0])
        try:
            atmo.set_actor_label("SF_SkyAtmosphere")
        except Exception:
            pass
        sky = spawn_actor(unreal.SkyLight, [0, 0, 800])
        try:
            sky.set_actor_label("SF_SkyLight")
        except Exception:
            pass
        try:
            comp_sl = sky.get_component_by_class(unreal.SkyLightComponent)
            comp_sl.set_mobility(unreal.ComponentMobility.MOVABLE)
            comp_sl.set_editor_property("real_time_capture", True)
            # ambient carries the shadow side; at 1.0 a dusk sky leaves the
            # facades almost black next to a 5000 lux sun
            comp_sl.set_editor_property("intensity", float(preset.get("sky", 1.0)) * 1.8)
            try:
                comp_sl.set_editor_property("lower_hemisphere_is_black", False)
            except Exception:
                pass
            comp_sl.recapture_sky()
        except Exception as exc:
            warn("天光设置失败：{}".format(exc))
        fill = spawn_actor(unreal.DirectionalLight, [0, 0, 900])
        try:
            fill.set_actor_label("SF_Fill")
        except Exception:
            pass
        try:
            comp_f = fill.get_component_by_class(unreal.DirectionalLightComponent)
            comp_f.set_editor_property("intensity", 1200.0)
            comp_f.set_editor_property("light_color", unreal.Color(150, 175, 235, 255))
            comp_f.set_mobility(unreal.ComponentMobility.MOVABLE)
            comp_f.set_editor_property("atmosphere_sun_light", False)
            try:
                comp_f.set_editor_property("forward_shading_priority", 0)
                comp_f.set_editor_property("cast_shadows", False)
            except Exception:
                pass
            # rim light from the opposite side, never the key light
            fill.set_actor_rotation(rot(-20.0, sun_yaw + 165.0, 0.0), False)
        except Exception as exc:
            warn("补光创建失败：{}".format(exc))
        note("lighting", True, "sun + atmosphere + skylight + fill")
    except Exception as exc:
        warn("大气/天光创建失败：{}".format(exc))
    try:
        fog = spawn_actor(unreal.ExponentialHeightFog, [0, 0, 100])
        try:
            fog.set_actor_label("SF_Fog")
        except Exception:
            pass
        comp = fog.get_component_by_class(unreal.ExponentialHeightFogComponent)
        comp.set_editor_property("fog_density", float(preset.get("fog", 0.025)))
        comp.set_editor_property("fog_height_falloff", 0.35)
        try:
            comp.set_editor_property("fog_inscattering_luminance", unreal.LinearColor(0.12, 0.14, 0.18, 1.0))
        except Exception:
            pass
        try:
            comp.set_editor_property("start_distance", 200.0)
        except Exception:
            pass
        note("fog", True, "density {}".format(light_cfg.get("fog_density")))
    except Exception as exc:
        warn("雾效创建失败：{}".format(exc))
    if os.environ.get("SF_UE_NO_PP") == "1":
        note("postprocess", True, "skipped (debug)")
        return
    try:
        pp = spawn_actor(unreal.PostProcessVolume, [0, 0, 0])
        try:
            pp.set_actor_label("SF_PostProcess")
        except Exception:
            pass
        pp.set_editor_property("unbound", True)
        settings = pp.get_editor_property("settings")
        # histogram auto exposure on a bright sky converges to a white-out; a
        # fixed manual exposure is the only predictable choice for a still scene
        # measured: with a 4k lux sun and a movable skylight this scene lands at
        # ~0.35 mean luminance on manual exposure 3.0; auto exposure either
        # clips the sky to white or crushes the meshes to black
        settings.set_editor_property("override_auto_exposure_method", True)
        settings.set_editor_property("auto_exposure_method", unreal.AutoExposureMethod.AEM_MANUAL)
        settings.set_editor_property("override_auto_exposure_bias", True)
        settings.set_editor_property("auto_exposure_bias", float(preset.get("ev", 0.5)))
        settings.set_editor_property("override_motion_blur_amount", True)
        settings.set_editor_property("motion_blur_amount", 0.0)
        # bloom + grading carry most of the "dusk vs noon" difference in a still
        try:
            settings.set_editor_property("override_bloom_intensity", True)
            settings.set_editor_property("bloom_intensity", float(preset.get("bloom", 1.0)))
        except Exception as exc:  # noqa: BLE001
            warn("泛光设置失败：{}".format(exc))
        try:
            sat = float(preset.get("sat", 1.0))
            con = float(preset.get("contrast", 1.0))
            settings.set_editor_property("override_color_saturation", True)
            settings.set_editor_property("color_saturation", unreal.Vector4(sat, sat, sat, 1.0))
            settings.set_editor_property("override_color_contrast", True)
            settings.set_editor_property("color_contrast", unreal.Vector4(con, con, con, 1.0))
        except Exception as exc:  # noqa: BLE001
            warn("调色设置失败：{}".format(exc))
        pp.set_editor_property("settings", settings)
        note("postprocess", True, "{} preset · manual exposure EV {}".format(tod, preset.get("ev")))
    except Exception as exc:
        warn("后处理体积设置失败：{}".format(exc))


def main():
    data = load_manifest()
    REPORT["roughness"] = float((data.get("lighting") or {}).get("roughness", 0.6))
    note("start", True, data.get("project_name", "SceneForge"))
    if not ensure_level(data.get("level_name") or "SceneForge"):
        return
    clear_previous()
    textures = import_textures(data.get("textures") or [], data.get("objects") or [])
    objs = import_meshes(data.get("objects") or [])
    materials = {}
    for obj in objs:
        kind = obj.get("material") or "stone"
        if kind in materials:
            continue
        tex_path = (data.get("texture_files") or {}).get(kind)
        materials[kind] = make_material(kind, kind_color(kind, obj.get("color")), tex_path)
    # terrain gets its own three-layer material (grass / rock / snow by mask)
    terrain_mat = make_terrain_material(data)
    if terrain_mat:
        materials["terrain"] = terrain_mat
    placed = 0
    for obj in objs:
        mesh = resolve_mesh(obj.get("id"))
        if not mesh:
            warn("找不到导入的网格：" + str(obj.get("id")))
            continue
        pos = obj.get("ue_location") or [0, 0, 0]
        obj_rot = obj.get("ue_rotation") or [0, 0, 0]
        actor = spawn_actor(unreal.StaticMeshActor, pos, obj_rot)
        try:
            actor.set_actor_label("SF_" + str(obj.get("id") or "mesh"))
        except Exception:
            pass
        try:
            comp = actor.get_component_by_class(unreal.StaticMeshComponent)
            comp.set_static_mesh(mesh)
            # generated graphs do not always compile on a fresh project; the grey
            # engine material always does, so the scene is at least readable
            fallback = None
            try:
                fallback = unreal.EditorAssetLibrary.load_asset("/Engine/BasicShapes/BasicShapeMaterial")
            except Exception:
                fallback = None
            is_terrain = str(obj.get("kind") or "") == "terrain"
            if os.environ.get("SF_UE_GRID") == "1":
                try:
                    fallback = unreal.EditorAssetLibrary.load_asset("/Engine/EngineMaterials/WorldGridMaterial")
                except Exception:
                    pass
                mat = fallback
            elif is_terrain:
                mat = materials.get("terrain") or materials.get(obj.get("material") or "stone") or fallback
            else:
                mat = materials.get(obj.get("material") or "stone") or fallback
            if mat:
                slots = 1
                try:
                    slots = max(1, int(comp.get_num_materials()))
                except Exception:
                    slots = 1
                for slot in range(slots):
                    existing = None
                    try:
                        existing = comp.get_material(slot)
                    except Exception:
                        existing = None
                    # Preserve embedded PBR materials from TRELLIS/Poly Haven/FBX;
                    # only replace empty/engine-default slots (or terrain/grid override).
                    ex_path = str(existing.get_path_name()) if existing else ""
                    is_default = (not existing or "WorldGridMaterial" in ex_path
                                  or "DefaultMaterial" in ex_path or "BasicShapeMaterial" in ex_path)
                    if is_terrain or os.environ.get("SF_UE_GRID") == "1" or is_default:
                        comp.set_material(slot, mat)
            # static + no baked lightmaps = black in Lit view; keep it movable so
            # Lumen / dynamic lights actually reach the surface
            comp.set_mobility(unreal.ComponentMobility.MOVABLE)
        except Exception as exc:
            warn("放置网格失败 {}：{}".format(obj.get("id"), exc))
        placed += 1
        REPORT["objects"].append({"id": obj.get("id"), "label": obj.get("label"), "placed": True})
    note("placement", placed > 0, "{} actors".format(placed))
    setup_lighting(data)
    cam_cfg = dict(data.get("camera") or {})
    # frame the building, not the whole ground plane: the manifest camera is
    # computed for Blender where the ground is clipped by the render border
    try:
        shells = data.get("shells") or ([data["shell"]] if data.get("shell") else [])
        if shells:
            cx = sum(float(s.get("cx") or 0) for s in shells) / len(shells)
            cy = sum(float(s.get("cy") or 0) for s in shells) / len(shells)
            span = max(max(float(s.get("width") or 4), float(s.get("depth") or 4)) for s in shells)
            height = max(3.0, sum(float(z) for z in (shells[0].get("storeys") or [3.0])) + 2.0)
            # the editor viewport uses a ~90° FOV, so the shot has to sit much
            # closer than the 55° CameraActor would suggest
            dist = span * 0.95 + height * 0.6
            cam_cfg["look_at"] = [cx, cy, height * 0.45]
            cam_cfg["position"] = [cx + dist * 0.62, cy - dist * 0.9, height * 0.55]
    except Exception as exc:  # noqa: BLE001
        warn("相机取景失败：{}".format(exc))
    if cam_cfg:
        try:
            pos = cam_cfg.get("position") or [0, -1000, 200]
            look = cam_cfg.get("look_at") or [0, 0, 200]
            ue_pos = [float(pos[0]) * 100.0, float(pos[1]) * 100.0, float(pos[2]) * 100.0]
            ue_look = [float(look[0]) * 100.0, float(look[1]) * 100.0, float(look[2]) * 100.0]
            dx, dy, dz = ue_look[0] - ue_pos[0], ue_look[1] - ue_pos[1], ue_look[2] - ue_pos[2]
            import math as _math
            yaw = _math.degrees(_math.atan2(dy, dx))
            pitch = _math.degrees(_math.atan2(dz, max(1.0, _math.hypot(dx, dy))))
            cam = spawn_actor(unreal.CameraActor, ue_pos, [pitch, yaw, 0.0])
            try:
                cam.set_actor_label("SF_Camera")
            except Exception:
                pass
            try:
                cam.set_editor_property("field_of_view", float(cam_cfg.get("fov") or 55))
            except Exception:
                pass
            try:
                unreal.EditorLevelLibrary.set_level_viewport_camera_info(
                    unreal.Vector(*ue_pos), rot(pitch, yaw, 0.0)
                )
            except Exception:
                pass
            note("camera", True, "hero camera placed")
        except Exception as exc:
            warn("相机创建失败：{}".format(exc))
    # Nanite is configured after placement: the imported assets are still being
    # post-processed right after import, and a settings write during that window
    # silently does nothing
    configure_meshes(objs, verbose=len(REPORT.get("objects") or []) == 0)
    try:
        les = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
        # save_current_level() returns a bool and UE's SavePackage can still
        # fail internally (e.g. the .umap is locked by a second editor instance)
        # while the Python call raises nothing. Verify the package on disk
        # instead of trusting the call, otherwise ue_result.json reports a
        # green "level saved" for an empty 8 KB level and the viewport is black.
        ok = les.save_current_level()
        lvl = str(data.get("level_name") or "SceneForge")
        level_path = Path(unreal.Paths.project_content_dir()) / "SceneForge" / (lvl + ".umap")
        size = level_path.stat().st_size if level_path.is_file() else 0
        actors = len(unreal.EditorLevelLibrary.get_all_level_actors())
        if ok is False or size < 12000 or actors < 2:
            note("save", False,
                 "关卡未落盘（save=%s, umap=%d B, actors=%d）；"
                 "常见原因是另一个 UnrealEditor 已打开同一 .uproject 锁住了 .umap，"
                 "请关闭它后重跑第 6 步" % (ok, size, actors))
            REPORT["ok"] = False
            REPORT["save_failed"] = True
        else:
            note("save", True, "level saved (%d B, %d actors)" % (size, actors))
    except Exception as exc:
        note("save", False, "保存关卡失败：{}".format(exc))
        REPORT["ok"] = False
        REPORT["save_failed"] = True
    unreal.EditorAssetLibrary.save_directory(ROOT, only_if_is_dirty=False, recursive=True)
    if os.environ.get("SF_UE_SHOT"):
        try:
            import time as _time

            _target = os.environ["SF_UE_SHOT"]
            _name = os.path.splitext(os.path.basename(_target))[0]
            unreal.log("[SceneForge] screenshot -> " + _name)
            # the engine writes high-res shots into Saved/Screenshots/<platform>/
            # and only flushes them a frame or two later; quitting immediately
            # leaves no file behind
            unreal.AutomationLibrary.take_high_res_screenshot(1920, 1080, _name)
            _time.sleep(4.0)
            _src = Path(unreal.Paths.project_saved_dir()) / "Screenshots" / "Windows" / (_name + ".png")
            if _src.is_file() and str(_src) != _target:
                Path(_target).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(str(_src), _target)
            REPORT.setdefault("shots", []).append(_target if Path(_target).is_file() else str(_src))
        except Exception as exc:
            warn("截图失败：{}".format(exc))
    # Do not overwrite a save failure recorded above with a blanket success.
    if not REPORT.get("save_failed"):
        REPORT["ok"] = True
    write_result()
    note("done", not REPORT.get("save_failed", False), "{} objects placed".format(placed))


try:
    main()
except Exception:
    REPORT["ok"] = False
    REPORT["error"] = traceback.format_exc()[-2000:]
    write_result()
    unreal.log_error("[SceneForge] import failed:\n" + REPORT["error"])

if os.environ.get("SF_UE_QUIT") == "1":
    try:
        unreal.SystemLibrary.quit_editor()
    except Exception:
        pass
'''


def engine_root(settings: dict) -> Path:
    return Path((settings["env"].get("engine_root") or (config.APP_ROOT / "ue"))).expanduser()


def preflight(manifest: dict) -> dict:
    """Validate the export *before* the editor opens.

    Every item here would otherwise surface minutes later as "UE imported, but
    the scene is empty" or "half the objects are missing", with no clue why.
    """
    issues: list[dict] = []
    objects = manifest.get("objects") or []
    if not objects:
        issues.append({"level": "blocker", "code": "no_objects", "detail": "清单里没有任何网格"})
    seen = set()
    for obj in objects:
        oid = str(obj.get("id") or "")
        if not oid:
            issues.append({"level": "blocker", "code": "missing_id", "detail": str(obj)[:120]})
            continue
        if oid in seen:
            issues.append({"level": "blocker", "code": "duplicate_id", "detail": oid})
        seen.add(oid)
        fbx = str(obj.get("fbx") or "")
        if not fbx or not Path(fbx).is_file():
            issues.append({"level": "blocker", "code": "missing_fbx", "detail": oid})
        else:
            try:
                if Path(fbx).stat().st_size < 1024:
                    issues.append({"level": "blocker", "code": "empty_fbx", "detail": oid})
            except OSError:
                issues.append({"level": "blocker", "code": "unreadable_fbx", "detail": oid})
        loc = obj.get("ue_location") or []
        try:
            if len(loc) != 3:
                raise ValueError("not a 3-vector")
            if any(abs(float(v)) > 500000 for v in loc):
                issues.append({"level": "warn", "code": "suspicious_location", "detail": "%s %s" % (oid, loc)})
        except Exception:
            issues.append({"level": "blocker", "code": "bad_location", "detail": "%s %s" % (oid, loc)})
        if not obj.get("material"):
            issues.append({"level": "warn", "code": "no_material", "detail": oid})
    if not (manifest.get("textures") or []):
        issues.append({"level": "warn", "code": "no_textures",
                       "detail": "没有项目贴图，只能使用内置 PBR 集"})
    blockers = [i for i in issues if i["level"] == "blocker"]
    return {
        "ok": not blockers,
        "blockers": len(blockers),
        "warnings": len(issues) - len(blockers),
        "objects": len(objects),
        "issues": issues[:40],
    }


def prepare(settings: dict, project_id: str, project_name: str, manifest: dict, log=lambda m: None) -> dict:
    """Write a runnable UE project + import script; returns all paths."""
    root = engine_root(settings)
    safe = "".join(c for c in project_name if c.isascii() and (c.isalnum() or c in "-_")) or ""
    # A CJK display name can leave nothing but a stray '-' (e.g. "全流程实测-雪山木屋"
    # -> "-"), which produced a project literally named "-.uproject" under ue/-.
    # Require at least one alphanumeric character and strip leading/trailing dashes.
    safe = safe.strip("-_")
    if not any(ch.isalnum() for ch in safe):
        # UE project name must stay ASCII; keep the display name inside the manifest
        safe = "SceneForge_" + str(project_id)[-6:]
    uproject_dir = root / safe
    (uproject_dir / "Content").mkdir(parents=True, exist_ok=True)
    (uproject_dir / "Config").mkdir(parents=True, exist_ok=True)

    uproject = {
        "FileVersion": 3,
        "EngineAssociation": "5.8",
        "Category": "",
        "Description": "SceneForge generated project",
        "Plugins": [
            {"Name": "PythonScriptPlugin", "Enabled": True},
            {"Name": "EditorScriptingUtilities", "Enabled": True},
        ],
    }
    uproject_path = uproject_dir / (safe + ".uproject")
    uproject_path.write_text(json.dumps(uproject, indent=2), encoding="utf-8")

    (uproject_dir / "Config" / "DefaultEngine.ini").write_text(
        "[/Script/EngineSettings.GameMapsSettings]\n"
        "GameDefaultMap=/Game/SceneForge/SceneForge\n"
        "EditorStartupMap=/Game/SceneForge/SceneForge\n"
        "\n[/Script/Engine.RendererSettings]\n"
        "r.AllowStaticLighting=False\n"
        "r.DynamicGlobalIlluminationMethod=1\n"
        "r.ReflectionMethod=1\n"
        "r.GenerateMeshDistanceFields=True\n"
        "r.Nanite.ProjectEnabled=True\n",
        encoding="utf-8",
    )

    report = preflight(manifest)
    (uproject_dir / "preflight.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    for item in report["issues"][:8]:
        log(("问题" if item["level"] == "blocker" else "提示") + "：" + item["code"] + " " + item["detail"])
    if not report["ok"]:
        raise RuntimeError("交付前检查未通过（%d 项阻断）：%s"
                           % (report["blockers"],
                              ", ".join(i["code"] for i in report["issues"] if i["level"] == "blocker")[:200]))

    manifest_path = uproject_dir / "scene_manifest.json"
    result_path = uproject_dir / "ue_result.json"
    if result_path.is_file():
        try:
            result_path.unlink()
        except OSError:
            pass
    manifest = dict(manifest)
    manifest["project_name"] = safe
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    script_path = uproject_dir / "ue_import.py"
    script_path.write_text(
        UE_IMPORT_TEMPLATE.replace("__MANIFEST__", repr(str(manifest_path))).replace("__RESULT__", repr(str(result_path))),
        encoding="utf-8",
    )
    log(f"UE 工程已写入：{uproject_dir}")
    return {
        "dir": str(uproject_dir),
        "uproject": str(uproject_path),
        "manifest": str(manifest_path),
        "result": str(result_path),
        "script": str(script_path),
        "preflight": str(uproject_dir / "preflight.json"),
        "preflight_report": report,
    }


def launch(settings: dict, prepared: dict, log=lambda m: None) -> dict:
    editor = (settings["env"].get("ue_editor") or "").strip()
    if not editor or not Path(editor).is_file():
        return {"ok": False, "detail": "未找到 UnrealEditor.exe，请在设置-环境中配置"}
    uproject = prepared.get("uproject")
    script = prepared.get("script")
    if not uproject or not Path(uproject).is_file():
        return {"ok": False, "detail": "UE 工程文件不存在，请先生成工程"}
    headless = str((settings.get("env") or {}).get("ue_headless") or "").lower() in ("1", "true", "yes")
    cmd = [editor, uproject, f"-ExecutePythonScript={script}", "-nosplash", "-unattended"]
    env = os.environ.copy()
    if headless:
        cmd += ["-nullrhi", "-NoSound", "-stdout", "-FullStdOutLogOutput"]
        env["SF_UE_QUIT"] = "1"
    log("启动 UE：" + " ".join(cmd[:2]) + ("（headless）" if headless else ""))
    out_log = Path(prepared["dir"]) / "ue_launch.log"
    try:
        # Detach the editor from the caller's process tree. A short-lived
        # launcher (CLI verification, automation, a workbench request that
        # returns) would otherwise take the editor down with it on Windows job
        # objects, aborting the import right after the level was saved.
        flags = (getattr(subprocess, "CREATE_NO_WINDOW", 0)
                 | getattr(subprocess, "DETACHED_PROCESS", 0))
        with open(out_log, "ab") as fh:
            proc = subprocess.Popen(cmd, stdout=fh, stderr=fh, cwd=prepared["dir"],
                                    env=env, creationflags=flags)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": f"启动失败：{exc}"}
    return {
        "ok": True,
        "detail": "已启动 UE，首次加载工程需要几分钟（编译着色器）",
        "pid": proc.pid,
        "log": str(out_log),
        "started_at": time.time(),
    }


def read_result(prepared: dict) -> dict | None:
    value = prepared.get("result")
    if isinstance(value, dict):
        # already parsed by an earlier poll
        return value
    path = Path(str(value or ""))
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None