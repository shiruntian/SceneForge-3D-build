"""SceneForge Blender worker.

One script, four modes, always driven headless from the app:

    blender -b -P sf_blender.py -- --mode blockout --plan plan.json --out x.blend --render y.png
    blender -b -P sf_blender.py -- --mode model   --spec spec.json --out-dir models --preview p.png
    blender -b -P sf_blender.py -- --mode part    --spec spec.json --out-dir parts  --preview p.png
    blender -b -P sf_blender.py -- --mode integrate --manifest m.json --out-dir integrated --render-views 2

Every mode prints a single line "REPORT_JSON:{...}" as its contract, the same
convention the 3d-pipeline uses, so the app never has to parse Blender chatter.
"""
import bmesh
import bpy
import json
import math
import os
import random
import sys
import time
import traceback

import mathutils
from mathutils import Matrix, Vector
from mathutils.bvhtree import BVHTree

# the app package lives two levels up; reuse its naming rules instead of
# inventing a second sanitiser that drifts from the manifest/UE side
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
try:
    from scene_forge import components, scatter
except Exception:  # noqa: BLE001
    components = None

try:
    from scene_forge.naming import safe_name, unique_name
except Exception:  # noqa: BLE001 - Blender can still run the script standalone
    import re as _re

    def safe_name(text, fallback="obj", maxlen=48):
        out = _re.sub(r"[^A-Za-z0-9_-]+", "_", str(text or "")).strip("_-")
        out = _re.sub(r"_{2,}", "_", out)
        if not out:
            return fallback
        return ("n" + out if out[0].isdigit() else out)[:maxlen]

    def unique_name(text, used, fallback="obj", maxlen=48, start=2):
        base = safe_name(text, fallback, maxlen)
        name, index = base, start
        while name.lower() in used:
            name = "%s_%d" % (base, index)
            index += 1
        used.add(name.lower())
        return name

BLOCK_COLOR = (0.87, 0.87, 0.86, 1.0)
GROUND_COLOR = (0.16, 0.17, 0.16, 1.0)

SURFACE_WORDS = (
    ("water", ("河", "湖", "水", "溪", "海", "池塘", "运河")),
    ("road", ("路", "街", "道", "径", "巷", "车道", "桥面")),
    ("paving", ("铺地", "广场", "石板", "地砖", "平台面", "庭院")),
    ("grass", ("草", "草地", "草坪", "绿地", "苔", "野地")),
    ("sand", ("沙", "沙漠", "沙滩", "碎石地", "荒滩")),
)


def surface_kind(label: str) -> str | None:
    text = str(label or "")
    for kind, words in SURFACE_WORDS:
        if any(w in text for w in words):
            return kind
    return None


MATERIAL_RGB = {
    "stone": (0.52, 0.51, 0.49),
    "moss": (0.34, 0.44, 0.26),
    "wood": (0.35, 0.24, 0.14),
    "metal": (0.42, 0.44, 0.47),
    "plaster": (0.78, 0.75, 0.69),
    "sand": (0.68, 0.58, 0.43),
    "foliage": (0.34, 0.48, 0.26),
    "tile": (0.45, 0.45, 0.43),
    "water": (0.10, 0.26, 0.34),
    "grass": (0.26, 0.40, 0.22),
    "asphalt": (0.24, 0.24, 0.25),
}

MATERIAL_ROUGH = {
    "stone": 0.92,
    "moss": 1.0,
    "wood": 0.78,
    "metal": 0.32,
    "plaster": 0.85,
    "sand": 1.0,
    "foliage": 0.95,
    "tile": 0.55,
}


# --------------------------------------------------------------------- utils
def parse_args():
    argv = sys.argv
    if "--" in argv:
        argv = argv[argv.index("--") + 1:]
    else:
        argv = []
    args = {}
    key = None
    for token in argv:
        if token.startswith("--"):
            key = token[2:]
            args[key] = True
        elif key:
            args[key] = token
            key = None
    return args


def read_json(path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def write_json(path, data):
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)


def report(payload):
    print("REPORT_JSON:" + json.dumps(payload, ensure_ascii=False))


def reset_scene():
    bpy.ops.wm.read_factory_settings(use_empty=True)


def ensure_dirs(*paths):
    for p in paths:
        if p:
            os.makedirs(p, exist_ok=True)


# ----------------------------------------------------------------- materials
def load_texture(texture_dir, kind):
    if not texture_dir or not kind:
        return None
    path = os.path.join(texture_dir, kind + ".png")
    if not os.path.isfile(path):
        return None
    try:
        return bpy.data.images.load(path, check_existing=True)
    except Exception:
        return None


NOISE_SCALE = {
    "wood": 26.0, "stone": 11.0, "concrete": 8.0, "metal": 60.0,
    "glass": 5.0, "sand": 34.0, "moss": 18.0, "foliage": 22.0, "fabric": 40.0,
}


def add_surface_detail(mat, kind, rough):
    """Procedural micro-detail: without it every surface reads as moulded
    plastic, which is most of the 'handmade' look."""
    try:
        nodes = mat.node_tree.nodes
        links = mat.node_tree.links
        bsdf = nodes.get("Principled BSDF")
        if bsdf is None:
            return mat
        scale = NOISE_SCALE.get(kind, 16.0)
        coord = nodes.new("ShaderNodeTexCoord")
        coord.location = (-900, -260)

        grain = nodes.new("ShaderNodeTexNoise")
        grain.location = (-700, -160)
        grain.inputs["Scale"].default_value = scale
        grain.inputs["Detail"].default_value = 6.0
        grain.inputs["Roughness"].default_value = 0.62
        links.new(coord.outputs["Object"], grain.inputs["Vector"])

        bump = nodes.new("ShaderNodeBump")
        bump.location = (-380, -240)
        bump.inputs["Strength"].default_value = 0.28 if kind != "glass" else 0.05
        bump.inputs["Distance"].default_value = 0.012
        links.new(grain.outputs["Fac"], bump.inputs["Height"])
        links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])

        # roughness breakup keeps highlights from looking uniform
        ramp = nodes.new("ShaderNodeValToRGB")
        ramp.location = (-700, 40)
        ramp.color_ramp.elements[0].position = 0.32
        ramp.color_ramp.elements[0].color = (max(0.05, rough - 0.14),) * 3 + (1.0,)
        ramp.color_ramp.elements[1].position = 0.78
        ramp.color_ramp.elements[1].color = (min(0.98, rough + 0.12),) * 3 + (1.0,)
        links.new(grain.outputs["Fac"], ramp.inputs["Fac"])
        links.new(ramp.outputs["Color"], bsdf.inputs["Roughness"])
        return mat
    except Exception as exc:  # noqa: BLE001
        print("add_surface_detail failed:", exc)
        return mat


PBR_ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "assets", "textures", "pbr")
PBR_FOLDER = {
    "plaster": "plaster", "stone": "concrete", "concrete": "concrete", "wood": "wood",
    "roof": "roof", "metal": "metal", "snow": "snow", "tile": "concrete", "glass": "",
    "sand": "", "moss": "", "foliage": "",
}
PBR_TILE_M = {"plaster": 3.0, "concrete": 2.5, "wood": 1.5, "roof": 1.2, "metal": 1.0, "snow": 13.0}
# per-kind tiling warp: large outdoor surfaces need the most break-up
PBR_WARP_SCALE = {"snow": 0.35, "concrete": 0.5, "stone": 0.5, "plaster": 0.8, "roof": 1.6}
PBR_WARP_AMOUNT = {"snow": 0.16, "concrete": 0.1, "stone": 0.1, "plaster": 0.04, "roof": 0.03}


def pbr_maps(kind: str) -> tuple[str, str, str] | None:
    """Real CC0 PBR sets (Poly Haven) beat any procedural noise for looks, and
    object-space mapping means no UV unwrap is needed."""
    folder = PBR_FOLDER.get(kind or "", "")
    if not folder:
        return None
    base = os.path.join(PBR_ROOT, folder)
    paths = (
        os.path.join(base, f"{folder}_diff.png"),
        os.path.join(base, f"{folder}_nor.png"),
        os.path.join(base, f"{folder}_rough.png"),
    )
    return paths if all(os.path.isfile(p) for p in paths) else None


def ensure_metric_uv(obj, cube_size=1.0):
    """Object-space mapping collapses to stripes on vertical faces (X or Y is
    constant there), so every surface gets metric UVs instead: one UV unit is
    one metre, which makes the tile scale below meaningful on all six sides."""
    if obj is None or obj.type != "MESH":
        return False
    try:
        if not obj.data.uv_layers:
            obj.data.uv_layers.new(name="UVMap")
        bpy.context.view_layer.objects.active = obj
        obj.select_set(True)
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_all(action="SELECT")
        bpy.ops.uv.cube_project(cube_size=cube_size, correct_aspect=True, scale_to_bounds=False)
        bpy.ops.object.mode_set(mode="OBJECT")
        obj.select_set(False)
        return True
    except Exception as exc:  # noqa: BLE001
        print("uv unwrap failed:", obj.name, exc)
        try:
            bpy.ops.object.mode_set(mode="OBJECT")
        except Exception:
            pass
        return False


def apply_pbr(mat, kind: str, tint=None) -> bool:
    maps = pbr_maps(kind)
    if not maps:
        return False
    try:
        nodes = mat.node_tree.nodes
        links = mat.node_tree.links
        bsdf = nodes.get("Principled BSDF")
        if bsdf is None:
            return False
        diff = bpy.data.images.load(maps[0], check_existing=True)
        nor = bpy.data.images.load(maps[1], check_existing=True)
        rough = bpy.data.images.load(maps[2], check_existing=True)
        coord = nodes.new("ShaderNodeTexCoord")
        mapping = nodes.new("ShaderNodeMapping")
        scale = 1.0 / float(PBR_TILE_M.get(kind, 2.0))
        mapping.inputs["Scale"].default_value = (scale, scale, scale)
        # a low-frequency warp hides the grid that plain tiling leaves on large
        # surfaces such as a snow field or a concrete floor
        warp = nodes.new("ShaderNodeTexNoise")
        warp.noise_dimensions = "3D"
        warp.inputs["Scale"].default_value = float(PBR_WARP_SCALE.get(kind, 0.9))
        warp.inputs["Detail"].default_value = 2.0
        warp.location = (-820, -520)
        warp_amount = nodes.new("ShaderNodeVectorMath")
        warp_amount.operation = "SCALE"
        warp_amount.inputs["Scale"].default_value = float(PBR_WARP_AMOUNT.get(kind, 0.06))
        warp_amount.location = (-640, -520)
        links.new(coord.outputs["UV"], warp.inputs["Vector"])
        links.new(warp.outputs["Color"], warp_amount.inputs["Vector"])
        warp_sum = nodes.new("ShaderNodeVectorMath")
        warp_sum.operation = "ADD"
        warp_sum.location = (-460, -420)
        links.new(coord.outputs["UV"], warp_sum.inputs[0])
        links.new(warp_amount.outputs["Vector"], warp_sum.inputs[1])
        links.new(warp_sum.outputs["Vector"], mapping.inputs["Vector"])

        tex = nodes.new("ShaderNodeTexImage")
        tex.image = diff
        tex.location = (-520, 200)
        links.new(mapping.outputs["Vector"], tex.inputs["Vector"])
        if tint:
            # a raw scanned albedo is near white, which clips under a bright sky;
            # multiplying by the kind's own tone keeps materials distinguishable
            mix = nodes.new("ShaderNodeMixRGB")
            mix.blend_type = "MULTIPLY"
            # 0.45 left the raw scan in charge, so timber joinery came out bright
            # orange next to pale plaster. Joinery and metalwork take the kind's
            # own tone almost fully; masonry keeps the scan's detail.
            mix.inputs["Fac"].default_value = 0.88 if str(kind) in ("wood", "metal", "roof") else 0.5
            mix.inputs["Color2"].default_value = (tint[0], tint[1], tint[2], 1.0)
            mix.location = (-300, 200)
            links.new(tex.outputs["Color"], mix.inputs["Color1"])
            links.new(mix.outputs["Color"], bsdf.inputs["Base Color"])
        else:
            links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])

        rtex = nodes.new("ShaderNodeTexImage")
        rtex.image = rough
        rtex.image.colorspace_settings.name = "Non-Color"
        rtex.location = (-520, -60)
        links.new(mapping.outputs["Vector"], rtex.inputs["Vector"])
        links.new(rtex.outputs["Color"], bsdf.inputs["Roughness"])

        ntex = nodes.new("ShaderNodeTexImage")
        ntex.image = nor
        ntex.image.colorspace_settings.name = "Non-Color"
        ntex.location = (-520, -320)
        links.new(mapping.outputs["Vector"], ntex.inputs["Vector"])
        nmap = nodes.new("ShaderNodeNormalMap")
        links.new(ntex.outputs["Color"], nmap.inputs["Color"])
        links.new(nmap.outputs["Normal"], bsdf.inputs["Normal"])
        return True
    except Exception as exc:  # noqa: BLE001
        print("apply_pbr failed:", exc)
        return False


_MAT_CACHE: dict = {}


def _add_vertex_wear(mat):
    """Multiply whatever feeds Base Color by the "Col" attribute.

    Without a colour attribute on the mesh the node reads black, so every caller
    that enables this must bake the attribute first (see apply_aging).
    """
    try:
        nodes = mat.node_tree.nodes
        links = mat.node_tree.links
        bsdf = nodes.get("Principled BSDF")
        if bsdf is None:
            return
        socket = bsdf.inputs["Base Color"]
        src = socket.links[0].from_socket if socket.links else None
        vcol = nodes.new("ShaderNodeVertexColor")
        vcol.layer_name = "Col"
        vcol.location = (-260, 420)
        mul = nodes.new("ShaderNodeVectorMath")
        mul.operation = "MULTIPLY"
        mul.location = (-60, 300)
        if src is not None:
            links.new(src, mul.inputs[0])
        else:
            col = socket.default_value
            mul.inputs[0].default_value = (float(col[0]), float(col[1]), float(col[2]))
        links.new(vcol.outputs["Color"], mul.inputs[1])
        links.new(mul.outputs["Vector"], socket)
    except Exception as exc:  # noqa: BLE001
        print("vertex wear failed:", exc)


_TERRAIN_MAT = {}


def make_terrain_material(texture_dir=None):
    """Three-layer terrain: grass / rock / snow blended by the baked masks.

    Unreal cannot create a real Landscape from Python (no LandscapeEditorSubsystem
    and no import entry point on the Landscape actor), so the mesh terrain gets
    the part of a Landscape material that actually matters: several albedo layers
    blended by slope and height instead of one texture multiplied by a tint.
    """
    key = str(texture_dir or "")
    cached = _TERRAIN_MAT.get(key)
    if cached is not None:
        try:
            cached.name
            return cached
        except Exception:  # noqa: BLE001
            _TERRAIN_MAT.pop(key, None)
    mat = bpy.data.materials.new(name="SF_terrain")
    mat.use_nodes = True
    nodes = mat.node_tree.nodes
    links = mat.node_tree.links
    bsdf = nodes.get("Principled BSDF")
    if bsdf is None:
        return make_material("moss", texture_dir, role="shell")
    grass_img = load_texture(texture_dir, "moss")
    rock_img = load_texture(texture_dir, "stone")
    snow_img = load_texture(texture_dir, "plaster")
    try:
        bsdf.inputs["Roughness"].default_value = 0.92
        vcol = nodes.new("ShaderNodeVertexColor")
        vcol.layer_name = "Col"
        vcol.location = (-1200, 200)
        sep = nodes.new("ShaderNodeSeparateRGB")
        sep.location = (-1000, 200)
        links.new(vcol.outputs["Color"], sep.inputs["Image"])

        def image_node(image, y, tint):
            if image is not None:
                tex = nodes.new("ShaderNodeTexImage")
                tex.image = image
                tex.location = (-900, y)
                return tex.outputs["Color"]
            rgb = nodes.new("ShaderNodeRGB")
            rgb.outputs[0].default_value = (*tint, 1.0)
            rgb.location = (-900, y)
            return rgb.outputs[0]

        grass_out = image_node(grass_img, 420, (0.30, 0.42, 0.22))
        rock_out = image_node(rock_img, 180, (0.46, 0.45, 0.43))
        snow_out = image_node(snow_img, -60, (0.90, 0.92, 0.94))

        mix_rock = nodes.new("ShaderNodeMixRGB")
        mix_rock.blend_type = "MIX"
        mix_rock.location = (-600, 300)
        links.new(sep.outputs["R"], mix_rock.inputs["Fac"])
        links.new(grass_out, mix_rock.inputs["Color1"])
        links.new(rock_out, mix_rock.inputs["Color2"])

        mix_snow = nodes.new("ShaderNodeMixRGB")
        mix_snow.blend_type = "MIX"
        mix_snow.location = (-380, 260)
        links.new(sep.outputs["G"], mix_snow.inputs["Fac"])
        links.new(mix_rock.outputs["Color"], mix_snow.inputs["Color1"])
        links.new(snow_out, mix_snow.inputs["Color2"])

        # fine break-up so a flat area does not read as one colour
        noise = nodes.new("ShaderNodeTexNoise")
        noise.location = (-600, -120)
        noise.inputs["Scale"].default_value = 6.0
        noise.inputs["Detail"].default_value = 4.0
        mix_break = nodes.new("ShaderNodeMixRGB")
        mix_break.blend_type = "MULTIPLY"
        mix_break.inputs["Fac"].default_value = 0.22
        mix_break.location = (-160, 240)
        links.new(mix_snow.outputs["Color"], mix_break.inputs["Color1"])
        links.new(noise.outputs["Color"], mix_break.inputs["Color2"])
        links.new(mix_break.outputs["Color"], bsdf.inputs["Base Color"])
        mat.diffuse_color = (0.36, 0.40, 0.28, 1.0)
    except Exception as exc:  # noqa: BLE001
        print("terrain material failed:", exc)
    _TERRAIN_MAT[key] = mat
    return mat


def make_material(kind, texture_dir=None, name_prefix="SF", role="trim"):
    """Materials are shared: a facade now emits hundreds of small parts, and one
    fresh node tree + three PBR texture loads per part turns a 5 second build
    into minutes."""
    key = (name_prefix, str(kind), str(role), str(texture_dir or ""))
    cached = _MAT_CACHE.get(key)
    if cached is not None:
        try:
            cached.name  # a purged datablock raises
            return cached
        except Exception:  # noqa: BLE001
            _MAT_CACHE.pop(key, None)
    mat = _build_material(kind, texture_dir, name_prefix, role)
    _MAT_CACHE[key] = mat
    return mat


def _build_material(kind, texture_dir=None, name_prefix="SF", role="trim"):
    """Build the node tree, then (for opaque surfaces) multiply in the wear layer.

    The wear node has to be wired last: the base-colour socket is rewritten by
    the PBR and fallback-texture paths, and a link made earlier is simply replaced.
    """
    mat = _build_material_nodes(kind, texture_dir, name_prefix, role)
    if mat is not None and str(kind) not in ("glass", "water"):
        _add_vertex_wear(mat)
    return mat


def _build_material_nodes(kind, texture_dir=None, name_prefix="SF", role="trim"):
    mat = bpy.data.materials.new(name=f"{name_prefix}_{kind}")
    mat.use_nodes = True
    rgb = MATERIAL_RGB.get(kind, MATERIAL_RGB["stone"])
    rough = MATERIAL_ROUGH.get(kind, 0.8)
    nodes = mat.node_tree.nodes
    links = mat.node_tree.links
    bsdf = nodes.get("Principled BSDF")
    if bsdf is None:
        bsdf = nodes.new("ShaderNodeBsdfPrincipled")
        out = nodes.get("Material Output") or nodes.new("ShaderNodeOutputMaterial")
        links.new(bsdf.outputs[0], out.inputs[0])
    if kind == "water":
        # still water: dark teal base, very low roughness so it catches the sky;
        # no texture folder exists for water, so this branch bypasses PBR maps
        bsdf.inputs["Base Color"].default_value = (*rgb, 1.0)
        bsdf.inputs["Roughness"].default_value = 0.05
        if "Metallic" in bsdf.inputs:
            bsdf.inputs["Metallic"].default_value = 0.0
        if "Specular IOR Level" in bsdf.inputs:
            bsdf.inputs["Specular IOR Level"].default_value = 0.85
        elif "Specular" in bsdf.inputs:
            bsdf.inputs["Specular"].default_value = 0.85
        if "IOR" in bsdf.inputs:
            bsdf.inputs["IOR"].default_value = 1.33
        mat.diffuse_color = (*rgb, 1.0)
        return mat
    if kind == "glass":
        # an opaque "glass" pane reads as a wall filling the opening, which is
        # exactly what the boolean cut is supposed to avoid
        bsdf.inputs["Base Color"].default_value = (0.62, 0.74, 0.8, 1.0)
        bsdf.inputs["Roughness"].default_value = 0.06
        if "Alpha" in bsdf.inputs:
            bsdf.inputs["Alpha"].default_value = 0.16
        if "IOR" in bsdf.inputs:
            bsdf.inputs["IOR"].default_value = 1.45
        for attr, value in (("blend_method", "BLEND"), ("show_transparent_back", False),
                            ("use_backface_culling", True), ("surface_render_method", "BLENDED")):
            try:
                setattr(mat, attr, value)
            except Exception:
                pass
        mat.diffuse_color = (0.62, 0.74, 0.8, 0.22)
        return mat
    bsdf.inputs["Base Color"].default_value = (*rgb, 1.0)
    bsdf.inputs["Roughness"].default_value = rough
    if "Metallic" in bsdf.inputs:
        bsdf.inputs["Metallic"].default_value = 0.55 if kind == "metal" else 0.0
    pbr_kind = "plaster" if (role == "shell" and kind not in ("roof", "snow", "metal")) else kind
    if apply_pbr(mat, pbr_kind, tint=rgb):
        mat.diffuse_color = (*rgb, 1.0)
        return mat
    image = load_texture(texture_dir, "plaster" if role == "shell" and kind not in SHELL_KINDS else kind)
    if image is not None:
        tex = nodes.new("ShaderNodeTexImage")
        tex.image = image
        tex.location = (-420, 180)
        tex.interpolation = "Smart"
        links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
        bump = nodes.new("ShaderNodeBump")
        bump.inputs["Strength"].default_value = 0.18
        bump.location = (-220, -200)
        links.new(tex.outputs["Color"], bump.inputs["Height"])
        links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])
    mat.diffuse_color = (*rgb, 1.0)
    add_surface_detail(mat, "plaster" if role == "shell" else kind, rough)
    return mat


def make_block_material(tone=0.0):
    mat = bpy.data.materials.new(name="SF_blockwork")
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    shade = max(0.55, min(1.0, 0.88 + tone))
    bsdf.inputs["Base Color"].default_value = (shade, shade, shade * 0.99, 1.0)
    bsdf.inputs["Roughness"].default_value = 0.78
    mat.diffuse_color = (shade, shade, shade * 0.99, 1.0)
    return mat


# ------------------------------------------------------------------ geometry
def new_mesh_object(name):
    mesh = bpy.data.meshes.new(name)
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    return obj


# ---------------------------------------------------------------- terrain
TERRAIN_WORDS = (
    ("plateau", ("悬崖", "断崖", "崖", "台地", "高台", "堤岸", "土台")),
    ("ridge", ("山脊", "峡谷", "山岭", "山脉", "远山", "背山")),
    ("slope", ("坡道", "斜坡", "缓坡", "河岸", "斜堤")),
    ("terrain", ("地形", "丘陵", "山坡", "起伏", "雪原", "草地", "荒原", "谷地")),
)


def terrain_kind(label: str, prim: str = "") -> str | None:
    """Which terrain form a plain-language label asks for."""
    text = str(label or "")
    prim = (prim or "").lower()
    if prim in ("terrain", "plateau", "ridge", "slope"):
        return prim
    for kind, words in TERRAIN_WORDS:
        if any(w in text for w in words):
            return kind
    return None


def _hash2(ix: int, iy: int, seed: int) -> float:
    n = (ix * 374761393 + iy * 668265263 + (seed or 0) * 2246822519) & 0xFFFFFFFF
    n = (n ^ (n >> 13)) * 1274126177 & 0xFFFFFFFF
    return ((n ^ (n >> 16)) & 0xFFFF) / 65535.0


def _value_noise(x: float, y: float, seed: int) -> float:
    ix, iy = math.floor(x), math.floor(y)
    fx, fy = x - ix, y - iy
    sx = fx * fx * (3 - 2 * fx)
    sy = fy * fy * (3 - 2 * fy)
    v00 = _hash2(ix, iy, seed)
    v10 = _hash2(ix + 1, iy, seed)
    v01 = _hash2(ix, iy + 1, seed)
    v11 = _hash2(ix + 1, iy + 1, seed)
    v0 = v00 + (v10 - v00) * sx
    v1 = v01 + (v11 - v01) * sx
    return v0 + (v1 - v0) * sy


def _fbm(u: float, v: float, seed: int, octaves: int = 4) -> float:
    total, amp, norm, freq = 0.0, 1.0, 0.0, 1.0
    for i in range(octaves):
        total += amp * _value_noise(u * freq, v * freq, seed + i * 977)
        norm += amp
        amp *= 0.5
        freq *= 2.0
    return total / max(norm, 1e-6)


def make_terrain(name, x, y, height, kind="terrain", seed=0, top_z=None, res=40):
    """Deterministic height grid: same layout always gives the same terrain.

    Stable by construction: fixed resolution cap, edges forced to zero, height
    clamped, and no random operators, so a re-run reproduces the same mesh.
    """
    x = max(1.0, float(x))
    y = max(1.0, float(y))
    height = max(0.2, float(height))
    top = float(top_z if top_z is not None else height)
    res = int(max(12, min(96, res)))
    nx = max(6, int(res * (x / max(x, y))))
    ny = max(6, int(res * (y / max(x, y))))
    mesh = bpy.data.meshes.new(name)
    verts, faces = [], []
    for j in range(ny + 1):
        for i in range(nx + 1):
            u = i / nx - 0.5
            v = j / ny - 0.5
            # edge falloff keeps terrain edges on the ground plane
            edge = min(1.0, 2.0 - 2.0 * max(abs(u), abs(v)) * 2.0)
            edge = max(0.0, min(1.0, edge))
            if kind == "plateau":
                r = max(abs(u), abs(v)) * 2.0
                h = top * (1.0 if r < 0.62 else max(0.0, 1.0 - (r - 0.62) / 0.34) ** 1.6)
                h *= 1.0 + 0.04 * (_fbm(u * 6, v * 6, seed, 2) - 0.5)
            elif kind == "ridge":
                ridge = math.exp(-((abs(u) * 3.4) ** 1.7))
                h = top * ridge * (0.55 + 0.45 * _fbm(u * 3, v * 3, seed, 3))
            elif kind == "slope":
                h = top * max(0.0, min(1.0, (v + 0.5))) * edge
            else:
                h = height * (0.25 + 0.75 * _fbm(u * 2.2 + 11, v * 2.2 + 7, seed, 4)) * edge
            h = max(0.0, min(h, max(height, top) * 1.15))
            verts.append((u * x, v * y, h))
    for j in range(ny):
        for i in range(nx):
            a = j * (nx + 1) + i
            b = a + 1
            c = a + (nx + 1)
            d = c + 1
            faces.append((a, b, d, c))
    mesh.from_pydata(verts, [], faces)
    mesh.validate()
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    bpy.context.view_layer.objects.active = obj
    for poly in mesh.polygons:
        poly.use_smooth = True
    obj["sf_terrain"] = kind
    obj["sf_top"] = float(top)
    obj["sf_params"] = {"kind": kind, "x": float(x), "y": float(y), "height": float(height),
                        "top": float(top), "seed": int(seed or 0)}
    return obj


def primitive(name, prim, size, detail_seed=0):
    """Create a primitive whose local dimensions match size = (x, y, z)."""
    x, y, z = [max(0.04, float(v)) for v in size]
    prim = (prim or "box").lower()

    if prim in ("box", "wall", "plane"):
        if prim == "plane":
            z = max(0.02, z)
        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0, 0, 0))
        obj = bpy.context.active_object
        obj.name = name
        obj.scale = (x, y, z)
        bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
        if prim == "wall":
            obj = rough_top(obj, detail_seed)
        return obj

    if prim == "cylinder":
        bpy.ops.mesh.primitive_cylinder_add(vertices=18, radius=1.0, depth=1.0, location=(0, 0, 0))
        obj = bpy.context.active_object
        obj.name = name
        obj.scale = (x / 2.0, y / 2.0, z)
        bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
        return obj

    if prim == "cone":
        bpy.ops.mesh.primitive_cone_add(vertices=16, radius1=1.0, radius2=0.0, depth=1.0, location=(0, 0, 0))
        obj = bpy.context.active_object
        obj.name = name
        obj.scale = (x / 2.0, y / 2.0, z)
        bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
        return obj

    if prim == "sphere":
        bpy.ops.mesh.primitive_uv_sphere_add(segments=24, ring_count=14, radius=1.0, location=(0, 0, 0))
        obj = bpy.context.active_object
        obj.name = name
        obj.scale = (x / 2.0, y / 2.0, z / 2.0)
        bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
        return obj

    if prim == "arch":
        return make_arch(name, x, y, z)

    if prim == "pole":
        return make_pole(name, x, y, z)
    if prim == "stairs":
        return make_stairs(name, x, y, z)
    if prim == "rail":
        return make_rail(name, x, y, z)

    if prim in ("rock", "blob"):
        return make_rock(name, x, y, z, detail_seed)

    if prim == "foliage":
        return make_foliage(name, x, y, z, detail_seed)

    # unknown primitive: fall back to a box
    return primitive(name, "box", size, detail_seed)


def rough_top(obj, seed=0):
    """Break the top edge of a wall so massing does not read as CAD boxes."""
    rng = random.Random(seed or 7)
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.verts.ensure_lookup_table()
    top_z = max(v.co.z for v in bm.verts)
    for v in bm.verts:
        if abs(v.co.z - top_z) < 1e-4:
            v.co.z -= rng.uniform(0.0, 0.22) * (0.4 + 0.6 * abs(v.co.x))
            v.co.x += rng.uniform(-0.05, 0.05)
    bm.to_mesh(obj.data)
    bm.free()
    return obj


def make_arch(name, x, y, z):
    """Two piers plus a segmented arc — cheap, robust, no booleans."""
    obj = new_mesh_object(name)
    bm = bmesh.new()
    pier_w = max(0.18, x * 0.16)
    open_w = max(0.3, x - pier_w * 2)
    arc_r = open_w / 2.0
    spring = max(z * 0.45, z - arc_r - 0.02)
    thick = max(0.1, y)

    def extrude(pts):
        verts = [bm.verts.new(p) for p in pts]
        face = bm.faces.new(verts)
        geom = bmesh.ops.extrude_face_region(bm, geom=[face])
        for v in [g for g in geom["geom"] if isinstance(g, bmesh.types.BMVert)]:
            v.co.y += thick

    for sign in (-1, 1):
        px = sign * (open_w / 2.0 + pier_w / 2.0)
        extrude([
            (px - pier_w / 2, -thick / 2, 0.0),
            (px + pier_w / 2, -thick / 2, 0.0),
            (px + pier_w / 2, -thick / 2, spring),
            (px - pier_w / 2, -thick / 2, spring),
        ])

    seg = 10
    inner = open_w / 2.0
    outer = inner + pier_w
    for i in range(seg):
        a0 = math.pi * i / seg
        a1 = math.pi * (i + 1) / seg
        extrude([
            (inner * math.cos(a0), -thick / 2, spring + inner * math.sin(a0)),
            (inner * math.cos(a1), -thick / 2, spring + inner * math.sin(a1)),
            (outer * math.cos(a1), -thick / 2, spring + outer * math.sin(a1)),
            (outer * math.cos(a0), -thick / 2, spring + outer * math.sin(a0)),
        ])

    bm.normal_update()
    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()
    return obj


def make_rock(name, x, y, z, seed=0):
    rng = random.Random((seed or 3) * 31 + 7)
    bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=2, radius=1.0, location=(0, 0, 0))
    obj = bpy.context.active_object
    obj.name = name
    obj.scale = (x / 2.0, y / 2.0, z / 2.0)
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    for v in bm.verts:
        v.co *= rng.uniform(0.78, 1.12)
        v.co.z = max(v.co.z, -z / 2.0)
    bm.to_mesh(obj.data)
    bm.free()
    bpy.ops.object.shade_flat()
    return obj


def make_foliage(name, x, y, z, seed=0):
    rng = random.Random((seed or 5) * 17 + 3)
    root = new_mesh_object(name)
    parts = []
    trunk_h = z * 0.30
    bpy.ops.mesh.primitive_cylinder_add(vertices=10, radius=min(x, y) * 0.16, depth=trunk_h,
                                        location=(0, 0, trunk_h / 2))
    trunk = bpy.context.active_object
    trunk.name = name + "_trunk"
    parts.append(trunk)
    clusters = 5 if z > 2.6 else 4
    for i in range(clusters):
        # crowns that start low and stay wide read as foliage; a narrow stack on
        # a long bare trunk reads as a lollipop
        cz = trunk_h * 0.55 + (z - trunk_h * 0.55) * (0.08 + 0.74 * i / max(clusters - 1, 1))
        rad = max(0.3, x * (0.46 - 0.055 * i) * rng.uniform(0.92, 1.12))
        bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=2, radius=rad,
                                              location=(rng.uniform(-x * 0.18, x * 0.18),
                                                        rng.uniform(-y * 0.18, y * 0.18), cz))
        blob = bpy.context.active_object
        blob.name = f"{name}_crown{i}"
        blob.scale = (1.0, 1.0, rng.uniform(0.62, 0.82))
        bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
        for v in blob.data.vertices:
            v.co *= rng.uniform(0.9, 1.1)
        parts.append(blob)
    bpy.ops.object.select_all(action="DESELECT")
    for p in parts:
        p.select_set(True)
    bpy.context.view_layer.objects.active = parts[0]
    bpy.ops.object.join()
    joined = bpy.context.active_object
    joined.name = name
    return joined


def add_interior_light(spec, look=(1.0, 0.74, 0.48), power=None):
    """A warm lamp inside the shell: without it every window is a black hole and
    the openings read as holes in a cardboard box."""
    cx = float(spec.get("cx") or 0.0)
    cy = float(spec.get("cy") or 0.0)
    width = float(spec.get("width") or 6.0)
    depth = float(spec.get("depth") or 6.0)
    height = max(2.4, sum(float(z) for z in (spec.get("storeys") or [2.6])) * 0.55)
    ldata = bpy.data.lights.new(name="SF_Interior", type="AREA")
    ldata.energy = float(power if power is not None else max(45.0, width * depth * 4.5))
    ldata.color = look
    ldata.shape = "RECTANGLE"
    ldata.size = max(1.2, width * 0.42)
    ldata.size_y = max(1.2, depth * 0.42)
    light = bpy.data.objects.new("SF_Interior", ldata)
    bpy.context.scene.collection.objects.link(light)
    light.location = (cx, cy, height)
    return light


def scatter_dressing(shell_specs, texture_dir, seed=0):
    """Rocks, bushes and a distant tree line.

    A single building on an empty plane reads as a product shot; a few dozen
    cheap primitives around it give scale and depth for almost no render cost.
    """
    rng = random.Random((seed or 1) * 97 + 13)
    made = []
    stone_mat = make_material("stone", texture_dir)
    foliage_mat = make_material("foliage", texture_dir)
    for spec in shell_specs:
        cx = float(spec.get("cx") or 0.0)
        cy = float(spec.get("cy") or 0.0)
        span = max(float(spec.get("width") or 6.0), float(spec.get("depth") or 6.0))
        for i in range(12):
            ang = rng.uniform(0.0, math.tau)
            dist = rng.uniform(span * 0.75, span * 2.3)
            sx = cx + math.cos(ang) * dist
            sy = cy + math.sin(ang) * dist
            size = rng.uniform(0.3, 0.85)
            try:
                rock = make_rock("sf_rock_%d" % i, size * 1.5, size, size * 0.8, seed=i + 1)
                rock.location = (sx, sy, size * 0.3)
                assign_material(rock, stone_mat)
                made.append(rock)
            except Exception as exc:  # noqa: BLE001
                print("rock scatter failed:", exc)
            # grass tufts along the base: the cheapest way to stop a wall from
            # meeting the ground with a hard, empty line
            if i % 2 == 0:
                try:
                    for blade in range(4):
                        h = rng.uniform(0.22, 0.45)
                        tuft = primitive("sf_grass_%d_%d" % (i, blade), "cone",
                                         (rng.uniform(0.10, 0.18),) * 2 + (h,), i * 7 + blade)
                        tuft.location = (
                            sx + rng.uniform(-0.5, 0.5),
                            sy + rng.uniform(-0.5, 0.5),
                            h * 0.45,
                        )
                        assign_material(tuft, foliage_mat)
                        made.append(tuft)
                except Exception as exc:  # noqa: BLE001
                    print("grass scatter failed:", exc)
            if i % 3 == 0:
                try:
                    bush = make_foliage("sf_bush_%d" % i, size * 1.9, size * 1.9, size * 2.0, seed=i + 5)
                    bush.location = (sx + 0.5, sy - 0.4, 0.0)
                    assign_material(bush, foliage_mat)
                    made.append(bush)
                except Exception as exc:  # noqa: BLE001
                    print("bush scatter failed:", exc)
        # far tree line: silhouette value only, cheap enough to keep instant
        for i in range(16):
            ang = math.tau * i / 16.0 + rng.uniform(-0.07, 0.07)
            dist = rng.uniform(span * 3.6, span * 6.2)
            height = rng.uniform(3.6, 6.6)
            try:
                tree = make_foliage("sf_treeline_%d" % i, height * 0.42, height * 0.42, height, seed=i + 11)
                tree.location = (cx + math.cos(ang) * dist, cy + math.sin(ang) * dist, 0.0)
                assign_material(tree, foliage_mat)
                made.append(tree)
            except Exception as exc:  # noqa: BLE001
                print("treeline failed:", exc)
    return made


def _join_block(parent, size, offset):
    """Add a local-space block to a massing object and join it in."""
    bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 0.0, 0.0))
    blk = bpy.context.active_object
    blk.scale = (float(size[0]), float(size[1]), float(size[2]))
    blk.location = (float(offset[0]), float(offset[1]), float(offset[2]))
    bpy.ops.object.transform_apply(location=True, rotation=False, scale=True)
    bpy.ops.object.select_all(action="DESELECT")
    blk.select_set(True)
    parent.select_set(True)
    bpy.context.view_layer.objects.active = parent
    bpy.ops.object.join()
    return bpy.context.active_object


def hollow_shell(obj, size, label, wall=0.22, open_front=True):
    """Rooms read as rooms only when they are hollow: floor, ceiling and walls
    instead of one solid cube. The front wall stays open for a cutaway."""
    try:
        sx, sy, sz = [float(v) for v in size]
        t = max(0.12, min(wall, min(sx, sy) * 0.08))
        # wipe the solid block first, otherwise walls are added around a full cube
        bpy.ops.object.select_all(action="DESELECT")
        obj.select_set(True)
        bpy.context.view_layer.objects.active = obj
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_all(action="SELECT")
        bpy.ops.mesh.delete(type="VERT")
        bpy.ops.object.mode_set(mode="OBJECT")
        parts = obj
        parts = _join_block(parts, (sx * 0.96, sy * 0.96, t * 1.2), (0.0, 0.0, -sz / 2 + t * 0.6))
        parts = _join_block(parts, (sx * 0.96, sy * 0.96, t * 1.2), (0.0, 0.0, sz / 2 - t * 0.6))
        parts = _join_block(parts, (sx * 0.96, t, sz), (0.0, sy / 2 - t / 2, 0.0))
        parts = _join_block(parts, (t, sy * 0.96, sz), (-sx / 2 + t / 2, 0.0, 0.0))
        parts = _join_block(parts, (t, sy * 0.96, sz), (sx / 2 - t / 2, 0.0, 0.0))
        if open_front:
            parts = _join_block(parts, (sx * 0.96, t, sz * 0.18), (0.0, -sy / 2 + t / 2, -sz / 2 + sz * 0.09))
        return parts
    except Exception as exc:  # noqa: BLE001
        print("hollow_shell failed:", exc)
        return obj


def compose_massing(obj, size, label, seed=0):
    """A blockout block should already read as a building: plinth, stacked
    setbacks, roof cap and an optional wing instead of one plain column."""
    try:
        rng = random.Random(seed)
        x, y, z = [float(v) for v in size]
        parts = obj
        parts = _join_block(parts, (x * 1.06, y * 1.06, 0.28), (0.0, 0.0, -z / 2 + 0.14))
        roof_h = 0.32
        parts = _join_block(parts, (x * 0.92, y * 0.92, roof_h), (0.0, 0.0, z / 2 + roof_h / 2))
        if z > 5.0:
            upper_h = z * rng.uniform(0.28, 0.38)
            sx = rng.uniform(0.62, 0.82)
            sy = rng.uniform(0.62, 0.82)
            parts = _join_block(parts, (x * sx, y * sy, upper_h), (0.0, 0.0, z / 2 - upper_h / 2))
            if rng.random() < 0.55:
                wing_h = z * rng.uniform(0.35, 0.55)
                wx, wy = x * rng.uniform(0.3, 0.45), y * rng.uniform(0.35, 0.5)
                ox = (x / 2 + wx / 2) * rng.choice((-1.0, 1.0)) * 0.9
                parts = _join_block(parts, (wx, wy, wing_h), (ox, rng.uniform(-0.2, 0.2) * y, -z / 2 + wing_h / 2))
        # a few punched openings so the facade is not a blank slab
        for i in range(rng.randint(2, 4)):
            wy = rng.uniform(0.3, 0.62)
            parts = _join_block(
                parts,
                (x * 0.16, 0.18, z * 0.1),
                ((i - 1.5) * x * 0.18, -y / 2 - 0.05, -z / 2 + z * wy),
            )
        return parts
    except Exception as exc:  # noqa: BLE001
        print("compose_massing failed:", exc)
        return obj


def add_storey_bands(obj, size, floors=3):
    """Thin horizontal bands on a massing box so it reads as a multi-storey block."""
    x, y, z = [max(0.1, float(v)) for v in size]
    parts = [obj]
    for i in range(1, floors):
        fz = -z / 2 + z * i / floors
        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 0.0, fz))
        band = bpy.context.active_object
        band.scale = (x * 1.03, y * 1.03, 0.16)
        bpy.ops.object.transform_apply(location=True, rotation=False, scale=True)
        parts.append(band)
    bpy.ops.object.select_all(action="DESELECT")
    for p in parts:
        p.select_set(True)
    bpy.context.view_layer.objects.active = parts[0]
    bpy.ops.object.join()
    joined = bpy.context.active_object
    joined.name = obj.name
    return joined


def add_bevel(obj, width=0.02, segments=2, angle=40.0):
    if obj.type != "MESH":
        return
    mod = obj.modifiers.new("SF_bevel", "BEVEL")
    mod.width = max(0.004, width)
    mod.segments = segments
    mod.limit_method = "ANGLE"
    mod.angle_limit = math.radians(angle)
    try:
        bpy.context.view_layer.objects.active = obj
        bpy.ops.object.modifier_apply(modifier=mod.name)
    except Exception:
        obj.modifiers.remove(mod)


TEX_TILE_M = {
    "wood": 1.0, "stone": 1.6, "concrete": 2.0, "metal": 1.2, "sand": 3.0,
    "moss": 3.0, "tile": 1.2, "glass": 2.0, "fabric": 0.8, "foliage": 1.5,
}


SHELL_KINDS = {"plaster", "concrete", "stone"}


def fit_uv_scale(obj, kind, role="trim"):
    """Scale the UVs so one texture tile covers a fixed number of metres.
    Without this, a 10 m wall and a 0.5 m rail get the same one-tile UV and
    the wood grain turns into giant stripes."""
    try:
        mesh = obj.data
        if not mesh or not mesh.uv_layers:
            return obj
        tile = 4.0 if role == "shell" else TEX_TILE_M.get(kind or "stone", 1.6)
        dims = obj.dimensions
        side = max(dims.x, dims.y, dims.z, 0.2)
        su = max(0.5, min(6.0, max(dims.x, dims.y) / tile))
        sv = max(0.5, min(6.0, max(side * 0.9, dims.z) / tile))
        uvs = mesh.uv_layers.active.data
        for d in uvs:
            d.uv[0] *= su
            d.uv[1] *= sv
    except Exception as exc:  # noqa: BLE001
        print("fit_uv_scale failed:", exc)
    return obj


def unwrap(obj):
    """Metric cube projection: one UV unit is one metre, so a texture mapped with
    scale 1/tile repeats every `tile` metres regardless of object size. Smart
    project normalises to 0..1 and would stretch the texture across whole walls."""
    if obj.type != "MESH":
        return
    try:
        bpy.context.view_layer.objects.active = obj
        obj.select_set(True)
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_all(action="SELECT")
        bpy.ops.uv.cube_project(cube_size=1.0, correct_aspect=True, scale_to_bounds=False)
        bpy.ops.object.mode_set(mode="OBJECT")
        obj.select_set(False)
    except Exception:
        try:
            bpy.ops.object.mode_set(mode="OBJECT")
        except Exception:
            pass


def shade(obj, smooth=True, angle=38.0):
    if obj.type != "MESH":
        return
    if smooth:
        bpy.ops.object.select_all(action="DESELECT")
        obj.select_set(True)
        bpy.context.view_layer.objects.active = obj
        bpy.ops.object.shade_smooth()
        # Blender 4.1 removed the auto-smooth properties in favour of a modifier
        if hasattr(obj.data, "use_auto_smooth"):
            obj.data.use_auto_smooth = True
            obj.data.auto_smooth_angle = math.radians(angle)


def assign_material(obj, mat):
    if obj.type != "MESH":
        return
    obj.data.materials.clear()
    obj.data.materials.append(mat)
    for poly in obj.data.polygons:
        poly.material_index = 0


def place(obj, pos, rot_deg=(0, 0, 0)):
    obj.location = (float(pos[0]), float(pos[1]), float(pos[2]))
    obj.rotation_euler = (
        math.radians(float(rot_deg[0])),
        math.radians(float(rot_deg[1])),
        math.radians(float(rot_deg[2])),
    )


def scene_bounds(objects):
    try:
        bpy.context.view_layer.update()
    except Exception:
        pass
    lo = Vector((1e9, 1e9, 1e9))
    hi = Vector((-1e9, -1e9, -1e9))
    for obj in objects:
        if obj.type != "MESH" or obj.name.startswith("SF_Ground"):
            continue
        for corner in obj.bound_box:
            world = obj.matrix_world @ Vector(corner)
            lo = Vector((min(lo[i], world[i]) for i in range(3)))
            hi = Vector((max(hi[i], world[i]) for i in range(3)))
    if lo.x > hi.x:
        return Vector((-6, -6, 0)), Vector((6, 10, 4))
    return lo, hi


# -------------------------------------------------------------------- camera
def _fit_distance(look_at, direction, radius, hfov, vfov, low, high, dist0):
    """Push the camera back until the content bounding box fits the frame."""
    dist = max(dist0, radius * 0.6)
    for _ in range(8):
        cam_pos = look_at + direction * dist
        rot = (look_at - cam_pos).to_track_quat("-Z", "Y")
        inv = rot.to_matrix().inverted()
        worst = 0.0
        for cx in (low.x, high.x):
            for cy in (low.y, high.y):
                for cz in (low.z, high.z):
                    rel = Vector((cx, cy, cz)) - cam_pos
                    local = inv @ rel
                    depth = -local.z
                    if depth <= 0.1:
                        worst = max(worst, 2.0)
                        continue
                    half_w = depth * math.tan(hfov / 2.0)
                    half_h = depth * math.tan(vfov / 2.0)
                    worst = max(worst, abs(local.x) / max(half_w, 1e-5), abs(local.y) / max(half_h, 1e-5))
        if worst <= 0.9:
            return dist
        dist *= max(1.08, min(2.5, worst * 1.08))
    return dist


class _SkipFit(Exception):
    """Internal: a locked camera is not reframed by the bounds fit."""


def make_camera_and_lights(bounds, camera_cfg=None, fov=None, mode="blockout"):
    lo, hi = bounds
    center = (lo + hi) * 0.5
    diag = max((hi - lo).length, 1.5)
    cam_cfg = camera_cfg or {}
    authored = Vector(cam_cfg.get("position") or [0.0, -13.0, 3.0])
    authored_look = Vector(cam_cfg.get("look_at") or [center.x, center.y, center.z])
    authored_dist = (authored - authored_look).length
    lo, hi = bounds
    margin = 1.2
    authored_inside = (
        lo.x - margin <= authored.x <= hi.x + margin
        and lo.y - margin <= authored.y <= hi.y + margin
        and lo.z - margin <= authored.z <= hi.z + margin
    )

    # a locked camera is used verbatim: close-ups for QC cannot be "helpfully"
    # reframed, and the fit below would push them back out again
    locked = bool(cam_cfg.get("lock")) and bool(cam_cfg.get("position"))
    if locked:
        look_at = authored_look
        cam_pos = authored
        dist = max(authored_dist, 0.5)
    # the authored camera from the planner is not trustworthy for a massing
    # preview: always frame the whole block from a 3/4 angle instead
    elif False and mode == "blockout" and not authored_inside and diag > 24.0:
        # the plan authored this viewpoint on purpose (street / room): keep it
        look_at = authored_look
        cam_pos = authored
        dist = max(authored_dist, diag * 0.25)
    else:
        look_at = Vector((center.x, center.y, max(0.2, center.z * 0.95)))
        flat = Vector((authored.x - look_at.x, authored.y - look_at.y, 0.0))
        if flat.length < 0.5:
            flat = Vector((0.0, -1.0, 0.0))
        azimuth = math.atan2(flat.x, -flat.y)
        if mode == "blockout":
            azimuth += math.radians(16.0)
            elevation = math.radians(20.0)
            # frame the bounding sphere: a fixed diag multiple clips big massing
            radius = max((hi - lo).length / 2.0, 1.5)
            fov_deg = fov or cam_cfg.get("fov") or 48
            vfov = 2.0 * math.atan(math.tan(math.radians(fov_deg) / 2.0) * 9.0 / 16.0)
            _dir = Vector((
                math.sin(azimuth) * math.cos(elevation),
                -math.cos(azimuth) * math.cos(elevation),
                math.sin(elevation),
            ))
            dist = _fit_distance(look_at, _dir, radius, math.radians(fov_deg), vfov, lo, hi, radius * 1.6)
        elif mode == "integrate":
            # frame the bounding sphere so nothing is cropped regardless of layout
            radius = max((hi - lo).length / 2.0, 1.5)
            fov_deg = fov or cam_cfg.get("fov") or 48
            dist = radius * 3.0
            azimuth += math.radians(22.0)
            elevation = math.radians(24.0)
        else:
            elevation = math.radians(9.0)
            dist = diag * 1.25
        direction = Vector(
            (
                math.sin(azimuth) * math.cos(elevation),
                -math.cos(azimuth) * math.cos(elevation),
                math.sin(elevation),
            )
        )
        cam_pos = look_at + direction * dist

    cam_data = bpy.data.cameras.new("SF_Camera")
    cam = bpy.data.objects.new("SF_Camera", cam_data)
    bpy.context.scene.collection.objects.link(cam)
    cam.location = cam_pos
    cam.rotation_euler = (look_at - cam_pos).to_track_quat("-Z", "Y").to_euler()
    cam_data.lens_unit = "FOV"
    cam_data.angle = math.radians(fov or cam_cfg.get("fov") or 48)
    # never crop the content: push the camera back until the bounds fit
    try:
        if locked:
            raise _SkipFit()
        _look = look_at.copy()
        _dir = (cam.location - _look)
        if _dir.length > 0.01:
            _dir.normalize()
            _radius = max((hi - lo).length / 2.0, 1.0)
            _hfov = math.radians(fov or (cam_cfg.get("fov") if isinstance(cam_cfg, dict) else None) or 48.0)
            _vfov = 2.0 * math.atan(math.tan(_hfov / 2.0) * 9.0 / 16.0)
            _dist = _fit_distance(_look, _dir, _radius, _hfov, _vfov, lo, hi, (cam.location - _look).length)
            cam.location = _look + _dir * _dist
    except _SkipFit:
        pass
    except Exception as exc:  # noqa: BLE001
        print("camera fit failed:", exc)
    bpy.context.scene.camera = cam

    cinematic = mode in ("integrate", "cinematic")


def make_conifer(name, radius, height, seed=0):
    """One conifer: a short trunk under stacked cone tiers (reads as a cedar)."""
    rng = random.Random((seed or 3) * 13 + 5)
    height = max(1.2, float(height))
    radius = max(0.18, float(radius))
    parts = []
    trunk_h = height * 0.22
    bpy.ops.mesh.primitive_cylinder_add(vertices=8, radius=radius * 0.30, depth=trunk_h,
                                        location=(0, 0, trunk_h * 0.5))
    trunk = bpy.context.active_object
    trunk.name = name + "_t"
    parts.append(trunk)
    tiers = 4 if height > 6.0 else 3
    for i in range(tiers):
        frac = i / float(max(tiers - 1, 1))
        base_z = trunk_h * (0.6 + 0.4 * frac) + (height - trunk_h) * 0.62 * frac
        tier_r = radius * (1.0 - 0.19 * i) * rng.uniform(0.92, 1.08)
        tier_h = (height - trunk_h) * (0.52 - 0.05 * i)
        bpy.ops.mesh.primitive_cone_add(vertices=12, radius1=tier_r, radius2=0.0, depth=tier_h,
                                        location=(rng.uniform(-0.05, 0.05) * radius,
                                                  rng.uniform(-0.05, 0.05) * radius,
                                                  base_z + tier_h * 0.5))
        cone = bpy.context.active_object
        cone.name = "%s_c%d" % (name, i)
        parts.append(cone)
    bpy.ops.object.select_all(action="DESELECT")
    for part in parts:
        part.select_set(True)
    bpy.context.view_layer.objects.active = parts[0]
    bpy.ops.object.join()
    obj = bpy.context.view_layer.objects.active
    obj.name = name
    return obj


def build_scatter_object(name, spec, shells=None):
    """Decompose a grove / scree field into many individual instances.

    One blob for "a cedar grove" is the single worst thing image-to-3D produces,
    so the aggregate is built as dozens of small trees or rocks instead. Geometry
    is cheap (a few thousand faces), the silhouette is real, and each instance
    keeps its own scale and rotation.
    """
    centre = spec.get("pos") or [0.0, 0.0, 0.0]
    cx, cy = float(centre[0]), float(centre[1])
    avoid = []
    for shell in shells or []:
        try:
            avoid.append({"cx": float(shell.get("cx") or 0.0), "cy": float(shell.get("cy") or 0.0),
                          "width": float(shell.get("width") or 0.0),
                          "depth": float(shell.get("depth") or 0.0)})
        except Exception:
            continue
    local = {"id": spec.get("id"), "label": spec.get("label"), "prim": spec.get("prim"),
             "size": spec.get("size"), "pos": [0.0, 0.0, 0.0]}
    moved = [{"cx": v["cx"] - cx, "cy": v["cy"] - cy, "width": v["width"], "depth": v["depth"]}
             for v in avoid]
    plan = scatter.plan(local, avoid=moved)
    parts = []
    for i, item in enumerate(plan["items"]):
        if plan["prototype"] == "rock":
            obj = make_rock("%s_r%d" % (name, i), item["r"] * 2.0, item["r"] * 2.0, item["h"], seed=i + 3)
            obj.location = (item["x"], item["y"], item["h"] * 0.42)
        else:
            obj = make_conifer("%s_t%d" % (name, i), item["r"], item["h"], seed=i + 5)
            obj.location = (item["x"], item["y"], 0.0)
        try:
            obj.rotation_euler = (0, 0, math.radians(item["rot"]))
        except Exception:
            pass
        parts.append(obj)
    if not parts:
        return primitive(name, spec.get("prim") or "foliage", spec.get("size") or [2, 2, 4], 5)
    bpy.ops.object.select_all(action="DESELECT")
    for part in parts:
        part.select_set(True)
    bpy.context.view_layer.objects.active = parts[0]
    bpy.ops.object.join()
    obj = bpy.context.view_layer.objects.active
    obj.name = name
    obj["sf_scatter"] = {"prototype": plan["prototype"], "count": plan["count"]}
    print("scatter:", name, plan["prototype"], plan["count"], "instances")
    return obj
