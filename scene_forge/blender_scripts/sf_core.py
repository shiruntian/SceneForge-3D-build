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
    "roof": (0.26, 0.27, 0.29),
    "snow": (0.90, 0.92, 0.95),
    "shadow": (0.04, 0.04, 0.05),
    "brick": (0.48, 0.21, 0.16),
    "marble": (0.86, 0.85, 0.82),
    "bronze": (0.32, 0.25, 0.16),
    "gold": (0.82, 0.64, 0.22),
    "lacquer": (0.46, 0.09, 0.08),
    "glazed_tile": (0.76, 0.56, 0.14),
    "terracotta": (0.58, 0.29, 0.19),
    "concrete": (0.56, 0.57, 0.56),
    "fabric": (0.48, 0.34, 0.26),
    "emissive": (1.0, 0.78, 0.45),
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
    "roof": 0.68,
    "snow": 0.82,
    "shadow": 0.98,
    "brick": 0.86,
    "marble": 0.28,
    "bronze": 0.36,
    "gold": 0.22,
    "lacquer": 0.24,
    "glazed_tile": 0.18,
    "terracotta": 0.76,
    "concrete": 0.82,
    "fabric": 0.92,
    "emissive": 0.25,
}

MATERIAL_METALLIC = {
    "metal": 0.65,
    "bronze": 0.88,
    "gold": 0.95,
}

MATERIAL_COAT = {
    "marble": 0.25,
    "lacquer": 0.65,
    "glazed_tile": 0.78,
}


PALETTE_ACTIVE = False


def _hex_rgb_unit(value, fallback=(0.5, 0.5, 0.5)):
    try:
        s = str(value).strip().lstrip("#")
        return tuple(int(s[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
    except Exception:
        return fallback


def _mix3(a, b, t):
    return tuple(a[i] * (1.0 - t) + b[i] * t for i in range(3))


def apply_reference_palette(palette) -> dict:
    """Retint the procedural materials from the reference colour card.

    Step 2's vision model already extracts the photo's dominant colours, but
    the Blender worker used to ignore them: a warm amber log cabin became a
    near-black box with a white snow lawn. The palette is ordered by visual
    weight (warm accent, cool mass, light, dark), so a single override covers
    walls, roof, stone, ground and foliage at once.
    """
    pal = [str(x).strip() for x in (palette or [])
           if str(x).strip().startswith("#") and len(str(x).strip()) == 7]
    if len(pal) < 2:
        return {}
    warm = _hex_rgb_unit(pal[0], (0.88, 0.54, 0.27))
    cool = _hex_rgb_unit(pal[1], (0.23, 0.29, 0.36))
    light = _hex_rgb_unit(pal[2], (0.91, 0.89, 0.85)) if len(pal) > 2 else (0.91, 0.89, 0.85)
    dark = _hex_rgb_unit(pal[3], (0.29, 0.21, 0.16)) if len(pal) > 3 else (0.29, 0.21, 0.16)
    override = {
        "wood": _mix3(warm, light, 0.22),
        "plaster": _mix3(light, warm, 0.10),
        "roof": _mix3(dark, cool, 0.28),
        "tile": _mix3(dark, cool, 0.28),
        "stone": _mix3(cool, dark, 0.22),
        "metal": _mix3(cool, dark, 0.35),
        "foliage": (0.13, 0.24, 0.16),
        "grass": _mix3(warm, light, 0.32),
        "moss": _mix3(warm, light, 0.32),
        "snow": _mix3(light, warm, 0.08),
        "sand": _mix3(warm, light, 0.25),
        "water": _mix3(cool, (0.10, 0.26, 0.34), 0.40),
        "asphalt": _mix3(dark, cool, 0.40),
    }
    global PALETTE_ACTIVE
    MATERIAL_RGB.update(override)
    PALETTE_ACTIVE = True
    print("palette:", pal, "-> wood", tuple(round(v, 2) for v in override["wood"]))
    return override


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
    "glass": 5.0, "sand": 34.0, "moss": 18.0, "foliage": 22.0, "fabric": 44.0,
    "brick": 14.0, "marble": 6.5, "bronze": 48.0, "gold": 55.0,
    "lacquer": 32.0, "glazed_tile": 18.0, "terracotta": 16.0, "shadow": 12.0,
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
    "sand": "", "moss": "", "foliage": "", "shadow": "", "emissive": "",
    "brick": "concrete", "marble": "plaster", "bronze": "metal", "gold": "metal",
    "lacquer": "wood", "glazed_tile": "roof", "terracotta": "plaster", "fabric": "",
}
PBR_TILE_M = {
    "plaster": 3.0, "concrete": 2.5, "wood": 1.5, "roof": 1.2, "metal": 1.0, "snow": 13.0,
    "brick": 1.8, "marble": 2.2, "bronze": 1.0, "gold": 1.0, "lacquer": 1.6,
    "glazed_tile": 1.0, "terracotta": 1.8, "fabric": 0.8,
}
# per-kind tiling warp: large outdoor surfaces need the most break-up
PBR_WARP_SCALE = {"snow": 0.35, "concrete": 0.5, "stone": 0.5, "plaster": 0.8, "roof": 1.6, "marble": 0.6}
PBR_WARP_AMOUNT = {"snow": 0.16, "concrete": 0.1, "stone": 0.1, "plaster": 0.04, "roof": 0.03, "marble": 0.03}


def _find_pbr_in_dir(base: str, stem: str = "") -> tuple[str, str, str] | None:
    """Locate (diff, nor, rough) image files inside a PBR texture directory."""
    if not base or not os.path.isdir(base):
        return None
    candidates = []
    if stem:
        candidates.append((f"{stem}_diff", f"{stem}_nor", f"{stem}_rough"))
    folder_name = os.path.basename(os.path.normpath(base))
    if folder_name and folder_name != stem:
        candidates.append((f"{folder_name}_diff", f"{folder_name}_nor", f"{folder_name}_rough"))
    candidates.extend([
        ("albedo", "normal", "roughness"),
        ("diff", "nor", "rough"),
        ("diffuse", "normal", "roughness"),
    ])
    for d_stem, n_stem, r_stem in candidates:
        found = []
        for s in (d_stem, n_stem, r_stem):
            hit = None
            for ext in (".png", ".jpg", ".jpeg", ".webp"):
                p = os.path.join(base, s + ext)
                if os.path.isfile(p):
                    hit = p
                    break
            if not hit:
                break
            found.append(hit)
        if len(found) == 3:
            return (found[0], found[1], found[2])
    return None


def pbr_maps(kind: str, custom_dir: str | None = None) -> tuple[str, str, str] | None:
    """Real CC0 PBR sets (Poly Haven) beat any procedural noise for looks.

    Lookup order:
      1. Explicit custom PBR directory (for standalone retexturing)
      2. Dedicated downloaded PBR folder ``assets/textures/pbr/<kind>/``
      3. Built-in fallback folder mapped in ``PBR_FOLDER``
    """
    if custom_dir:
        hit = _find_pbr_in_dir(str(custom_dir))
        if hit:
            return hit
    k = str(kind or "").strip().lower()
    if not k:
        return None
    direct = _find_pbr_in_dir(os.path.join(PBR_ROOT, k), k)
    if direct:
        return direct
    folder = PBR_FOLDER.get(k, "")
    if not folder:
        return None
    return _find_pbr_in_dir(os.path.join(PBR_ROOT, folder), folder)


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


def apply_pbr(mat, kind: str, tint=None, custom_dir: str | None = None,
              uv_scale: float | None = None, tint_strength: float | None = None) -> bool:
    maps = pbr_maps(kind, custom_dir=custom_dir)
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
        scale = float(uv_scale) if (uv_scale is not None and float(uv_scale) > 0) else (
            1.0 / float(PBR_TILE_M.get(kind, 2.0))
        )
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
            # orange next to pale plaster. Joinery, lacquer, metalwork and glazed tiles
            # take the kind's own tone strongly; masonry keeps the scan's detail.
            default_fac = 0.88 if str(kind) in (
                "wood", "metal", "roof", "lacquer", "glazed_tile", "bronze", "gold", "brick", "terracotta"
            ) else 0.5
            mix.inputs["Fac"].default_value = float(default_fac if tint_strength is None else tint_strength)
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
        # For glossy presets (lacquer / glazed_tile / marble / gold), clamp roughness
        # toward the material's target range so scanned rough maps don't turn glaze chalky.
        target_rough = MATERIAL_ROUGH.get(str(kind))
        if target_rough is not None and target_rough <= 0.38:
            rramp = nodes.new("ShaderNodeMapRange")
            rramp.location = (-280, -60)
            rramp.inputs["To Min"].default_value = max(0.06, target_rough - 0.10)
            rramp.inputs["To Max"].default_value = min(0.65, target_rough + 0.16)
            links.new(rtex.outputs["Color"], rramp.inputs["Value"])
            links.new(rramp.outputs["Result"], bsdf.inputs["Roughness"])
        else:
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
    that enables this must bake the attribute first (see apply_aging). When the
    reference palette is driving the materials, that wear layer just reads as
    dirt and crushes the warm midtones to near-black - skip it.
    """
    if PALETTE_ACTIVE:
        return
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
    if mat is not None and str(kind) not in ("glass", "water", "emissive", "shadow"):
        _add_vertex_wear(mat)
    return mat


def _set_bsdf_input(bsdf, names, value):
    for n in names:
        if n in bsdf.inputs:
            bsdf.inputs[n].default_value = value
            return True
    return False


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
    if kind == "emissive":
        bsdf.inputs["Base Color"].default_value = (*rgb, 1.0)
        bsdf.inputs["Roughness"].default_value = 0.25
        _set_bsdf_input(bsdf, ("Emission Color", "Emission"), (*rgb, 1.0))
        _set_bsdf_input(bsdf, ("Emission Strength",), 4.5)
        mat.diffuse_color = (*rgb, 1.0)
        return mat
    if kind == "shadow":
        bsdf.inputs["Base Color"].default_value = (*rgb, 1.0)
        bsdf.inputs["Roughness"].default_value = 0.98
        _set_bsdf_input(bsdf, ("Specular IOR Level", "Specular"), 0.02)
        mat.diffuse_color = (*rgb, 1.0)
        return mat
    if kind == "water":
        # still water: dark teal base, very low roughness so it catches the sky;
        # no texture folder exists for water, so this branch bypasses PBR maps
        bsdf.inputs["Base Color"].default_value = (*rgb, 1.0)
        bsdf.inputs["Roughness"].default_value = 0.05
        _set_bsdf_input(bsdf, ("Metallic",), 0.0)
        _set_bsdf_input(bsdf, ("Specular IOR Level", "Specular"), 0.85)
        _set_bsdf_input(bsdf, ("IOR",), 1.33)
        mat.diffuse_color = (*rgb, 1.0)
        return mat
    if kind == "glass":
        # an opaque "glass" pane reads as a wall filling the opening, which is
        # exactly what the boolean cut is supposed to avoid
        bsdf.inputs["Base Color"].default_value = (0.62, 0.74, 0.8, 1.0)
        bsdf.inputs["Roughness"].default_value = 0.06
        _set_bsdf_input(bsdf, ("Alpha",), 0.16)
        _set_bsdf_input(bsdf, ("IOR",), 1.45)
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
    _set_bsdf_input(bsdf, ("Metallic",), MATERIAL_METALLIC.get(str(kind), 0.0))
    if str(kind) in MATERIAL_COAT:
        _set_bsdf_input(bsdf, ("Coat Weight", "Clearcoat"), MATERIAL_COAT[str(kind)])
        _set_bsdf_input(bsdf, ("Coat Roughness", "Clearcoat Roughness"), 0.14)
    if str(kind) == "fabric":
        _set_bsdf_input(bsdf, ("Sheen Weight", "Sheen"), 0.45)
    if texture_dir is False:  # Explicit untextured export. None still uses built-in PBR.
        mat.diffuse_color = (*rgb, 1.0)
        return mat
    _keep_shell = ("roof", "snow", "metal", "wood", "brick", "marble", "concrete",
                   "lacquer", "glazed_tile", "terracotta", "bronze", "gold")
    pbr_kind = "plaster" if (role == "shell" and kind not in _keep_shell) else kind
    if apply_pbr(mat, pbr_kind, tint=rgb):
        mat.diffuse_color = (*rgb, 1.0)
        return mat
    image = load_texture(texture_dir, "plaster" if role == "shell" and kind not in SHELL_KINDS and kind not in _keep_shell else kind)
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
    add_surface_detail(mat, "plaster" if role == "shell" and kind not in _keep_shell else kind, rough)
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
            # the reference is a near-eye-level three-quarter view; 24 degrees
            # read as a drone shot and lost the cedar framing on the right
            elevation = math.radians(13.0)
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
    cam_data.angle = math.radians(cam_cfg.get("fov") or fov or 48)
    # never crop the content: push the camera back until the bounds fit
    try:
        if locked:
            raise _SkipFit()
        _look = look_at.copy()
        _dir = (cam.location - _look)
        if _dir.length > 0.01:
            _dir.normalize()
            _radius = max((hi - lo).length / 2.0, 1.0)
            _hfov = math.radians((cam_cfg.get("fov") if isinstance(cam_cfg, dict) else None) or fov or 48.0)
            _vfov = 2.0 * math.atan(math.tan(_hfov / 2.0) * 9.0 / 16.0)
            _dist = _fit_distance(_look, _dir, _radius, _hfov, _vfov, lo, hi, (cam.location - _look).length)
            cam.location = _look + _dir * _dist
    except _SkipFit:
        pass
    except Exception as exc:  # noqa: BLE001
        print("camera fit failed:", exc)
    if mode == "integrate" and not locked:
        # modest breathing room: 1.40 pushed the cabin so far away that the
        # facade detail (and the warm windows) disappeared from the hero frame
        cam.location = look_at + (cam.location - look_at) * 1.12
    bpy.context.scene.camera = cam

    # ---- lights and world (the recovered source lost this tail) -----------
    try:
        world = bpy.context.scene.world or bpy.data.worlds.new("SF_World")
        bpy.context.scene.world = world
        world.use_nodes = True
        tree = world.node_tree
        tree.nodes.clear()
        out = tree.nodes.new("ShaderNodeOutputWorld")
        bg = tree.nodes.new("ShaderNodeBackground")
        tod = str(os.environ.get("SF_TOD") or "dusk").lower()
        warm = mode != "model" and tod in ("dusk", "golden", "dawn")
        fallback = (0.91, 0.64, 0.36) if warm else (0.20, 0.26, 0.33)
        if mode == "model":
            fallback = (0.21, 0.22, 0.24)
        sky = _hex_rgb_unit(os.environ.get("SF_SKY_BOTTOM") or "", fallback)
        bg.inputs["Color"].default_value = (*sky, 1.0)
        bg.inputs["Strength"].default_value = 1.0
        tree.links.new(bg.outputs["Background"], out.inputs["Surface"])
    except Exception as exc:  # noqa: BLE001
        print("world failed:", exc)

    try:
        tod = str(os.environ.get("SF_TOD") or "dusk").lower()
        warm = mode != "model" and tod in ("dusk", "golden", "dawn")
        azimuth = math.atan2(cam_pos.x - center.x, -(cam_pos.y - center.y))
        sun_data = bpy.data.lights.new("SF_Sun", "SUN")
        sun_data.energy = 7.0 if warm else 5.6
        sun_data.angle = math.radians(4.0 if warm else 3.0)
        sun_data.color = (1.0, 0.70, 0.40) if warm else (1.0, 0.86, 0.72)
        sun = bpy.data.objects.new("SF_Sun", sun_data)
        bpy.context.scene.collection.objects.link(sun)
        # aim the key from the camera side: the old azimuth formula put the sun
        # behind the building, so the facade the user looks at was in shadow
        to_cam = Vector((cam_pos.x - center.x, cam_pos.y - center.y, 0.0))
        if to_cam.length < 0.1:
            to_cam = Vector((0.0, -1.0, 0.0))
        to_cam.normalize()
        # a low sun is what makes golden-hour rim light and long shadows
        sun_height = diag * (0.90 if warm else 1.2)
        sun_pos = center + to_cam * (diag * 1.2) + Vector((0.0, 0.0, sun_height))
        sun.rotation_euler = (center - sun_pos).to_track_quat("-Z", "Y").to_euler()
        fill_data = bpy.data.lights.new("SF_Fill", "AREA")
        fill_data.energy = max(140.0, diag * diag * (1.25 if warm else 1.4))
        fill_data.size = max(2.0, diag * 0.9)
        fill_data.color = (0.55, 0.67, 0.90) if warm else (0.62, 0.74, 1.0)
        fill = bpy.data.objects.new("SF_Fill", fill_data)
        bpy.context.scene.collection.objects.link(fill)
        fill.location = (center.x - (cam_pos.x - center.x) * 0.4,
                         center.y - (cam_pos.y - center.y) * 0.4,
                         center.z + diag * 0.55)
        fill.rotation_euler = (center - fill.location).to_track_quat("-Z", "Y").to_euler()
        rim_data = bpy.data.lights.new("SF_Rim", "AREA")
        rim_data.energy = max(150.0, diag * diag * (1.2 if warm else 0.8))
        rim_data.size = max(2.0, diag * 0.6)
        rim_data.color = (1.0, 0.68, 0.38) if warm else (1.0, 0.78, 0.55)
        rim = bpy.data.objects.new("SF_Rim", rim_data)
        bpy.context.scene.collection.objects.link(rim)
        rim.location = (center.x + (cam_pos.x - center.x) * 1.1,
                        center.y + (cam_pos.y - center.y) * 1.1,
                        center.z + diag * 0.35)
        rim.rotation_euler = (center - rim.location).to_track_quat("-Z", "Y").to_euler()
        # a soft frontal fill: the low golden sun lights the roof, but the
        # facade the camera looks at used to fall into near-black shadow
        front_data = bpy.data.lights.new("SF_KeyFront", "AREA")
        front_data.energy = max(140.0, diag * diag * 0.95)
        front_data.size = max(3.0, diag * 0.85)
        front_data.color = (1.0, 0.90, 0.76) if warm else (1.0, 0.97, 0.92)
        front = bpy.data.objects.new("SF_KeyFront", front_data)
        bpy.context.scene.collection.objects.link(front)
        front.location = (cam_pos.x, cam_pos.y, center.z + diag * 0.55)
        front.rotation_euler = (center - front.location).to_track_quat("-Z", "Y").to_euler()
        # A broad overhead softbox: the visible sky is deliberately darker at
        # the zenith, so the world alone no longer lights the ground enough.
        amb_data = bpy.data.lights.new("SF_Ambient", "AREA")
        amb_data.energy = max(600.0, diag * diag * 2.0)
        amb_data.size = max(8.0, diag * 1.4)
        amb_data.color = (0.94, 0.90, 0.84) if warm else (1.0, 1.0, 1.0)
        amb = bpy.data.objects.new("SF_Ambient", amb_data)
        bpy.context.scene.collection.objects.link(amb)
        amb.location = (center.x, center.y, center.z + diag * 1.4)
        amb.rotation_euler = (center - amb.location).to_track_quat("-Z", "Y").to_euler()
    except Exception as exc:  # noqa: BLE001
        print("lights failed:", exc)

    if mode in ("integrate", "cinematic"):
        add_fog(center, diag, cam.location, 0.0022)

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


_PROTO_MESH_CACHE: dict = {}


def _proto_mesh(path):
    """Import a species GLB once and normalise it to a 1 m tall template.

    Every instance then just shares this mesh datablock and scales by its own
    declared height, so 40 trees cost one import, not 40 imports. `weld=False`
    preserves the baked PBR normal/AO maps exactly as TRELLIS.2 exported them.
    """
    key = str(path)
    cached = _PROTO_MESH_CACHE.get(key)
    if cached is not None and cached.name in bpy.data.meshes:
        return cached
    obj = import_mesh_any(key, "SF_proto_tpl", weld=False)
    normalise_to_size(obj, [1, 1, 1])
    bpy.context.view_layer.update()
    # a generator may export a tree lying on its side: force Z height to 1 m so
    # instances scale from their declared height, not from their widest axis
    z = float(obj.dimensions.z)
    if 1e-4 < z < 0.97:
        f = min(1.0 / z, 3.0)
        obj.scale = (f, f, f)
        bpy.ops.object.select_all(action="DESELECT")
        obj.select_set(True)
        bpy.context.view_layer.objects.active = obj
        bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
        bpy.context.view_layer.update()
        lo = min((obj.matrix_world @ Vector(c)).z for c in obj.bound_box)
        obj.location.z -= lo
        bpy.ops.object.transform_apply(location=True, rotation=False, scale=False)
    mesh = obj.data
    stem = safe_name(os.path.basename(os.path.dirname(key)) or os.path.basename(key),
                     fallback="asset", maxlen=18)
    mesh.name = "SF_proto_" + stem
    # build_scatter_object() joins every instance of a grove into one object,
    # and Blender deduplicates materials by name. TRELLIS.2 exports every tree
    # as "material_0", so a cedar + fir grove would otherwise both sample the
    # first tree's baked albedo/normal. Give each species its own material names.
    for i, mat in enumerate(list(mesh.materials)):
        if mat is None:
            continue
        dup = mat.copy()
        dup.name = "SF_%s_%d" % (stem, i)
        mesh.materials[i] = dup
    mesh.use_fake_user = True
    _PROTO_MESH_CACHE[key] = mesh
    bpy.data.objects.remove(obj, do_unlink=True)
    return mesh


def _prototype_instance(name, path, item):
    mesh = _proto_mesh(path)
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    h = max(0.25, float(item.get("h") or 1.0))
    obj.scale = (h, h, h)
    obj.location = (float(item.get("x") or 0.0), float(item.get("y") or 0.0), 0.0)
    try:
        obj.rotation_euler.z = math.radians(float(item.get("rot") or 0.0))
    except Exception:
        pass
    return obj


def build_scatter_object(name, spec, shells=None):
    """Decompose a grove / scree field into many individual instances.

    One blob for "a cedar grove" is the single worst thing image-to-3D produces,
    so the aggregate is built as dozens of small trees or rocks instead. When
    the prebuilt species library has a mesh for an instance's species tag we use
    that baked-PBR asset; procedural cones remain the fallback, so the scene
    still builds before the offline prebuild has run.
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
             "size": spec.get("size"), "pos": [0.0, 0.0, 0.0],
             "count": spec.get("count"), "species": spec.get("species")}
    moved = [{"cx": v["cx"] - cx, "cy": v["cy"] - cy, "width": v["width"], "depth": v["depth"]}
             for v in avoid]
    plan = scatter.plan(local, avoid=moved)
    prototypes = dict(spec.get("prototypes") or {})
    single = str(spec.get("prototype") or "")
    parts = []
    used_lib = 0
    for i, item in enumerate(plan["items"]):
        sp = str(item.get("species") or "")
        path = prototypes.get(sp) or prototypes.get("default") or single
        if path and os.path.isfile(str(path)):
            try:
                parts.append(_prototype_instance("%s_p%d" % (name, i), str(path), item))
                used_lib += 1
                continue
            except Exception as exc:  # noqa: BLE001
                print("prototype failed:", exc)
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
    obj["sf_scatter"] = {"prototype": plan["prototype"], "count": plan["count"], "library": used_lib}
    print("scatter:", name, plan["prototype"], plan["count"], "instances,", used_lib, "from species library")
    return obj


# ===========================================================================
# Source reconstruction (round 16). Everything below used to live only in the
# recovered .pyc. The implementations are behaviour-compatible rewrites, not a
# line-by-line decompile: same contract (REPORT_JSON, object tags, material
# roles), readable source, no bytecode dependency.
# ===========================================================================


def png_seed(text: str) -> int:
    """Stable 32-bit seed from a label (FNV-1a)."""
    h = 2166136261
    for ch in str(text or ""):
        h = ((h ^ ord(ch)) * 16777619) & 0xFFFFFFFF
    return h


# ------------------------------------------------------------------ imports
def import_mesh_any(path, label="imported", weld=True):
    """Import glb/gltf/fbx/obj/ply/stl and return one mesh object.

    ``weld=False`` keeps the generator's own topology. This matters for
    TRELLIS.2: its PBR normal/AO maps were baked against that exact topology,
    and remove_doubles would collapse coincident vertices across UV seams.
    """
    before = set(bpy.context.scene.objects)
    ext = os.path.splitext(str(path))[1].lower()
    if ext in (".glb", ".gltf"):
        bpy.ops.import_scene.gltf(filepath=path, merge_vertices=bool(weld))
    elif ext == ".fbx":
        bpy.ops.import_scene.fbx(filepath=path)
    elif ext == ".obj":
        try:
            bpy.ops.wm.obj_import(filepath=path)
        except Exception:
            bpy.ops.import_scene.obj(filepath=path)
    elif ext == ".ply":
        bpy.ops.wm.ply_import(filepath=path)
    elif ext == ".stl":
        bpy.ops.wm.stl_import(filepath=path)
    else:
        raise RuntimeError("unsupported mesh format: " + ext)
    new = [o for o in bpy.context.scene.objects if o not in before and o.type == "MESH"]
    if not new:
        raise RuntimeError("import produced no mesh: " + os.path.basename(str(path)))
    bpy.ops.object.select_all(action="DESELECT")
    for obj in new:
        obj.select_set(True)
    bpy.context.view_layer.objects.active = new[0]
    if len(new) > 1:
        bpy.ops.object.join()
    obj = bpy.context.view_layer.objects.active
    obj.name = safe_name(label or "imported")
    # glTF is flat-shaded by default: every face becomes its own island unless
    # the vertices are welded. The old pipeline lost 90% of a model to this.
    # Generators that baked PBR against their own UV layout must opt out.
    if weld:
        try:
            bpy.ops.object.mode_set(mode="EDIT")
            bpy.ops.mesh.select_all(action="SELECT")
            bpy.ops.mesh.remove_doubles(threshold=1e-4)
            bpy.ops.mesh.normals_make_consistent(inside=False)
            bpy.ops.object.mode_set(mode="OBJECT")
        except Exception:
            try:
                bpy.ops.object.mode_set(mode="OBJECT")
            except Exception:
                pass
    bpy.context.view_layer.update()
    return obj


def normalise_to_size(obj, size):
    """Fit uniformly *inside* the planned box, origin at bounds, feet on Z=0.

    Scaling to the largest planned dimension used to turn a wide fireplace
    (read from a chimney crop) into a 4.6 m wide monster. A per-axis fit keeps
    the generator's proportions while guaranteeing no axis exceeds the plan.
    """
    target = [max(1e-4, float(v)) for v in (size or [1, 1, 1])][:3]
    while len(target) < 3:
        target.append(target[-1])
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.origin_set(type="ORIGIN_GEOMETRY", center="BOUNDS")
    obj.location = (0.0, 0.0, 0.0)
    bpy.context.view_layer.update()
    dims = [max(1e-4, float(v)) for v in obj.dimensions][:3]
    while len(dims) < 3:
        dims.append(dims[-1])
    factor = min(target[i] / dims[i] for i in range(3))
    if not (0.0 < factor < 1e6):
        factor = max(target) / max(dims)
    obj.scale = (factor, factor, factor)
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    bpy.context.view_layer.update()
    lo = min((obj.matrix_world @ Vector(c)).z for c in obj.bound_box)
    obj.location.z -= lo
    bpy.ops.object.transform_apply(location=True, rotation=False, scale=True)
    return obj


# ------------------------------------------------------------ shell helpers
SHELL_LABEL_WORDS = ("楼", "建筑", "房", "墙", "屋", "塔", "仓", "殿", "店铺", "主体", "体块")


def _is_shell_label(label):
    text = str(label or "")
    return any(word in text for word in SHELL_LABEL_WORDS)


def _inside_shell(x, y, shells, margin=0.0):
    for shell in shells or []:
        cx = float(shell.get("cx") or 0.0)
        cy = float(shell.get("cy") or 0.0)
        w = float(shell.get("width") or 6.0)
        d = float(shell.get("depth") or 6.0)
        if abs(float(x) - cx) <= w / 2 + margin and abs(float(y) - cy) <= d / 2 + margin:
            return True
    return False


def _shell_provides(label, x, y, shells, margin, source_id=""):
    """True when the parametric shell already builds this planned object.

    Matching the source id is decisive; otherwise a building-surface label
    *inside* the footprint is still the shell's job. Returning False as soon as
    a source id was present let the planned roof prism survive on top of the
    parametric roof (a 12 m flat disc floating above the tiles).
    """
    for shell in shells or []:
        sid = str(shell.get("source_id") or "")
        if source_id and sid and sid == str(source_id):
            return True
    return _is_shell_label(label) and _inside_shell(x, y, shells, margin)


def _smoothstep(lo, hi, value):
    if hi <= lo:
        return 1.0 if value >= hi else 0.0
    t = max(0.0, min(1.0, (float(value) - float(lo)) / (float(hi) - float(lo))))
    return t * t * (3.0 - 2.0 * t)


def _vertex_convexity(mesh):
    """Per-vertex convexity from the mean neighbour offset along the normal."""
    coords = [v.co.copy() for v in mesh.vertices]
    normals = [v.normal.copy() for v in mesh.vertices]
    neighbours = [[] for _ in mesh.vertices]
    for edge in mesh.edges:
        a, b = edge.vertices
        neighbours[a].append(b)
        neighbours[b].append(a)
    out = []
    for index, vertex in enumerate(mesh.vertices):
        normal = normals[index]
        near = neighbours[index]
        if not near:
            out.append(0.0)
            continue
        acc = 0.0
        for other in near[:8]:
            acc += (coords[other] - coords[index]).dot(normal)
        acc /= min(8, len(near))
        out.append(max(-1.0, min(1.0, acc * 2.0)))
    return out


def _metric_uv_from_faces(mesh, tile=1.0):
    """Box-projected metric UVs. Batched bmesh meshes have no UV layer at all;
    without this every face samples one texel in Unreal."""
    if not mesh.uv_layers:
        mesh.uv_layers.new(name="UVMap")
    layer = mesh.uv_layers.active
    if layer is None:
        return mesh
    data = layer.data
    scale = max(0.01, float(tile))
    for poly in mesh.polygons:
        n = poly.normal
        ax = max(range(3), key=lambda i: abs(n[i]))
        for li in poly.loop_indices:
            co = mesh.vertices[mesh.loops[li].vertex_index].co
            if ax == 0:
                u, v = co.y, co.z
            elif ax == 1:
                u, v = co.x, co.z
            else:
                u, v = co.x, co.y
            data[li].uv = (u / scale, v / scale)
    return mesh


def build_boxes_mesh(name, boxes, material_kind, texture_dir=None, role="trim"):
    """Batch many oriented boxes into one mesh (the only fast way to build trim)."""
    if not boxes:
        return None
    mesh = bpy.data.meshes.new(name)
    bm = bmesh.new()
    try:
        for item in boxes:
            size, loc = item[0], item[1]
            rot = item[2] if len(item) > 2 else None
            mat = Matrix.Translation(Vector(loc))
            if rot:
                rx, ry, rz = (float(rot[0]), float(rot[1]), float(rot[2]))
                if rx:
                    mat = mat @ Matrix.Rotation(math.radians(rx), 4, "X")
                if ry:
                    mat = mat @ Matrix.Rotation(math.radians(ry), 4, "Y")
                if rz:
                    mat = mat @ Matrix.Rotation(math.radians(rz), 4, "Z")
            mat = mat @ Matrix.Diagonal(Vector(size)).to_4x4()
            bmesh.ops.create_cube(bm, size=1.0, matrix=mat)
    except Exception as exc:
        print("box batch failed:", exc)
    bm.to_mesh(mesh)
    bm.free()
    _metric_uv_from_faces(mesh)
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    obj.data.materials.append(make_material(material_kind, texture_dir, role=role))
    obj["sf_role"] = str(role)
    obj["sf_kind"] = str(material_kind)
    return obj


def make_roof_prism(name, cx, cy, width, depth, z0, rise, material_kind, texture_dir):
    """Watertight gable prism: ridge along X, slopes down ±Y."""
    w = max(0.5, float(width))
    d = max(0.5, float(depth))
    r = max(0.05, float(rise))
    verts = [
        (-w / 2, -d / 2, 0.0), (w / 2, -d / 2, 0.0),
        (w / 2, d / 2, 0.0), (-w / 2, d / 2, 0.0),
        (-w / 2, 0.0, r), (w / 2, 0.0, r),
    ]
    faces = [(0, 3, 2, 1), (0, 1, 5, 4), (3, 2, 5, 4), (0, 4, 3), (1, 2, 5)]
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(verts, [], faces)
    mesh.validate()
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    obj.location = (float(cx), float(cy), float(z0))
    for poly in mesh.polygons:
        poly.use_smooth = False
    ensure_metric_uv(obj, cube_size=1.0)
    obj.data.materials.append(make_material(material_kind, texture_dir, role="trim"))
    obj["sf_role"] = "roof"
    obj["sf_kind"] = "roof"
    return obj


# ------------------------------------------------------------------- shell
def _cube_object(name, size, loc, material, role, kind):
    mesh = bpy.data.meshes.new(name)
    bm = bmesh.new()
    mat = Matrix.Translation(Vector(loc)) @ Matrix.Diagonal(Vector(size)).to_4x4()
    bmesh.ops.create_cube(bm, size=1.0, matrix=mat)
    bm.to_mesh(mesh)
    bm.free()
    _metric_uv_from_faces(mesh)
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    obj.data.materials.append(material)
    obj["sf_role"] = str(role)
    obj["sf_kind"] = str(kind)
    return obj


def _side_box(box, side, cx, cy, width, depth, wall, zbase, along=0.0):
    """Component box (side space) -> world (size, loc, rot) tuple.

    ``build_boxes_mesh`` applies ``T @ Rx @ Ry @ Rz @ Diag(size)``.
    For left/right walls, ``Rz(±90°)`` rotates local X (``su``) onto world ±Y
    and local Y (``sw``) onto world ∓X, so ``size`` stays ``(su, sw, sh)`` and
    outward tilt ``pitch`` rotates around world Y (``ry``).
    """
    u = float(box.get("u") or 0.0)
    w = float(box.get("w") or 0.0)
    h = float(box.get("h") or 0.0)
    su = float(box.get("su") or 0.01)
    sw = float(box.get("sw") or 0.01)
    sh = float(box.get("sh") or 0.01)
    pitch = float(box.get("pitch") or 0.0)
    al = float(along or 0.0)
    half_w, half_d = width / 2.0, depth / 2.0
    if side == "foot":
        return ((su, sw, sh), (cx + u, cy + w, zbase + h), (pitch, 0.0, 0.0))
    if side == "back":
        return ((su, sw, sh), (cx + al - u, cy - half_d + wall / 2 - w, zbase + h), (-pitch, 0.0, 180.0))
    if side == "right":
        return ((su, sw, sh), (cx + half_w - wall / 2 + w, cy + al - u, zbase + h), (0.0, -pitch, -90.0))
    if side == "left":
        return ((su, sw, sh), (cx - half_w + wall / 2 - w, cy + al + u, zbase + h), (0.0, pitch, 90.0))
    return ((su, sw, sh), (cx + al + u, cy + half_d - wall / 2 + w, zbase + h), (pitch, 0.0, 0.0))


def _cut_openings(obj, side, openings, storey_idx, cx, cy, width, depth, wall, zbase):
    """Boolean the real openings out of one wall slab."""
    cutters = []
    for op in openings:
        if int(op.get("storey") or 0) != int(storey_idx):
            continue
        if str(op.get("side") or "front") != side:
            continue
        ow = max(0.4, float(op.get("width") or 1.0))
        oh = max(0.4, float(op.get("height") or 1.0))
        sill = max(0.0, float(op.get("sill") or 0.0))
        along = float(op.get("along") or 0.0)
        cz = zbase + sill + oh / 2
        if side in ("front", "back"):
            sign = 1.0 if side == "front" else -1.0
            loc = (cx + along, cy + sign * (depth / 2 - wall / 2), cz)
            size = (ow, wall + 0.3, oh)
        else:
            sign = 1.0 if side == "right" else -1.0
            loc = (cx + sign * (width / 2 - wall / 2), cy + along, cz)
            size = (wall + 0.3, ow, oh)
        cutter = _cube_object("SF_hole", size, loc, make_material("stone", None), "tmp", "hole")
        cutters.append(cutter)
    if not cutters:
        return obj
    bpy.ops.object.select_all(action="DESELECT")
    for cutter in cutters:
        cutter.select_set(True)
    bpy.context.view_layer.objects.active = cutters[0]
    if len(cutters) > 1:
        bpy.ops.object.join()
    cutter = bpy.context.view_layer.objects.active
    try:
        mod = obj.modifiers.new(name="BOOLEAN", type="BOOLEAN")
        mod.operation = "DIFFERENCE"
        mod.solver = "EXACT"
        mod.object = cutter
        bpy.context.view_layer.objects.active = obj
        bpy.ops.object.modifier_apply(modifier=mod.name)
    except Exception as exc:  # noqa: BLE001
        print("shell hole failed:", exc)
    try:
        bpy.data.objects.remove(cutter, do_unlink=True)
    except Exception:
        pass
    return obj


def build_shell(shell, texture_dir=None, shell_index=0):
    """One parametric building: walls with real holes, slabs, roof and a facade
    assembled from `scene_forge/components.py`.
    """
    if components is None:
        raise RuntimeError("components module is unavailable")
    made = []
    cx = float(shell.get("cx") or 0.0)
    cy = float(shell.get("cy") or 0.0)
    width = max(2.0, float(shell.get("width") or 8.0))
    depth = max(2.0, float(shell.get("depth") or 6.0))
    wall = max(0.12, float(shell.get("wall") or 0.24))
    base = float(shell.get("base_z") or 0.0)
    storeys = [max(1.8, float(h)) for h in (shell.get("storeys") or [3.0])]
    total_h = sum(storeys)
    roof_z = base + total_h
    style = str(shell.get("style") or "townhouse")
    if style not in components.STYLES:
        style = "townhouse"
    openings = shell.get("openings") or []
    if style == "rustic":
        wall_kind = "wood"
    elif style == "classical_cn":
        wall_kind = "lacquer"
    elif style == "modern":
        wall_kind = "concrete" if shell_index % 2 == 0 else "plaster"
    elif style == "industrial":
        wall_kind = "plaster"
    else:
        wall_kind = "stone" if shell_index % 2 else "plaster"
    roof = str(shell.get("roof") or ("flat" if style == "modern" else "gable"))
    rise = max(0.2, float(shell.get("roof_rise") or (2.2 if style == "classical_cn" else 1.2)))
    rng = random.Random(png_seed(str(shell.get("source_id") or shell_index)))
    wall_mat = make_material(wall_kind, texture_dir, role="shell")
    slab_kind = "marble" if style == "classical_cn" else ("concrete" if style == "modern" else "stone")
    stone_mat = make_material(slab_kind, texture_dir, role="shell")
    batches = {}

    def add_box(kind, item, role="trim"):
        batches.setdefault((str(kind), str(role)), []).append(item)

    # ---- slabs and walls ---------------------------------------------------
    z = base
    for storey_index, storey_h in enumerate(storeys):
        slab = _cube_object("SLAB_%d" % storey_index, (width, depth, 0.24),
                            (cx, cy, z - 0.12), stone_mat, "shell", "stone")
        made.append(slab)
        wall_specs = (
            ("front", (width, wall, storey_h), (cx, cy + depth / 2 - wall / 2, z + storey_h / 2)),
            ("back", (width, wall, storey_h), (cx, cy - depth / 2 + wall / 2, z + storey_h / 2)),
            ("left", (wall, depth - 2 * wall, storey_h), (cx - width / 2 + wall / 2, cy, z + storey_h / 2)),
            ("right", (wall, depth - 2 * wall, storey_h), (cx + width / 2 - wall / 2, cy, z + storey_h / 2)),
        )
        for side, size, loc in wall_specs:
            obj = _cube_object("WALL_%d_%s" % (storey_index, side), size, loc,
                               wall_mat, "shell", wall_kind)
            _cut_openings(obj, side, openings, storey_index, cx, cy, width, depth, wall, z)
            made.append(obj)
        z += storey_h

    # ---- roof --------------------------------------------------------------
    if roof == "flat" or style == "modern":
        flat_kind = "concrete" if style == "modern" else "stone"
        roof_obj = _cube_object("ROOF_flat", (width + 0.5, depth + 0.5, 0.2),
                                (cx, cy, roof_z + 0.1), make_material(flat_kind, texture_dir, role="trim"),
                                "roof", flat_kind)
        made.append(roof_obj)
    else:
        roof_kind = "glazed_tile" if style == "classical_cn" else "roof"
        eave_pad = 1.4 if style == "classical_cn" else 0.5
        roof_obj = make_roof_prism("ROOF_gable", cx, cy, width + eave_pad, depth + eave_pad,
                                   roof_z, rise, roof_kind, texture_dir)
        made.append(roof_obj)

    # ---- facade components -------------------------------------------------
    for op in openings:
        side = str(op.get("side") or "front")
        idx = int(op.get("storey") or 0)
        if idx >= len(storeys):
            continue
        ow = max(0.5, float(op.get("width") or 1.0))
        oh = max(0.5, float(op.get("height") or 1.2))
        sill = max(0.0, float(op.get("sill") or 0.0))
        along = float(op.get("along") or 0.0)
        zbase = base + sum(storeys[:idx]) + sill
        seed = png_seed("%s|%s|%s|%s" % (shell_index, side, idx, along))
        is_door = sill <= 0.05 and oh >= 1.5 and ow >= 0.8
        boxes = components.door(style, ow, oh, wall, seed) if is_door else \
            components.window(style, ow, oh, wall, seed)
        for box in boxes:
            add_box(box.get("kind") or "stone", _side_box(box, side, cx, cy, width, depth, wall, zbase, along))
        if is_door:
            for box in components.wall_light(style, wall, ow):
                add_box(box.get("kind") or "metal", _side_box(box, side, cx, cy, width, depth, wall, zbase + 0.0, along))
            if style not in ("classical_cn", "modern"):
                if rng.random() < 0.45:
                    for box in components.awning(style, ow, wall):
                        add_box(box.get("kind") or "metal", _side_box(box, side, cx, cy, width, depth, wall, zbase, along))
                elif rng.random() < 0.35:
                    for box in components.shop_sign(style, ow, wall):
                        add_box(box.get("kind") or "metal", _side_box(box, side, cx, cy, width, depth, wall, zbase, along))
        else:
            if idx > 0 and style not in ("industrial", "classical_cn") and rng.random() < 0.22:
                for box in components.balcony(style, ow, wall, seed):
                    add_box(box.get("kind") or "stone", _side_box(box, side, cx, cy, width, depth, wall, zbase, along))
            if style not in ("classical_cn", "modern") and rng.random() < 0.18:
                for box in components.flower_box(style, ow, wall, seed):
                    add_box(box.get("kind") or "wood", _side_box(box, side, cx, cy, width, depth, wall, zbase, along))
            if style == "industrial" and rng.random() < 0.18:
                for box in components.ac_unit(style, wall, seed):
                    add_box(box.get("kind") or "metal", _side_box(box, side, cx, cy, width, depth, wall, zbase, along))

    # ---- plinth, pilasters, storey bands ----------------------------------
    for box in components.plinth(style, width, depth):
        add_box(box.get("kind") or "stone", _side_box(box, "foot", cx, cy, width, depth, wall, 0.0))
    for box in components.pilasters(style, width, depth, total_h, base):
        add_box(box.get("kind") or "stone", _side_box(box, "foot", cx, cy, width, depth, wall, 0.0))
    z = base
    for idx, storey_h in enumerate(storeys):
        if idx:
            for side in ("front", "back", "left", "right"):
                span_side = (width + 0.16) if side in ("front", "back") else (depth + 0.16)
                for box in components.storey_band(style, wall):
                    b = dict(box)
                    if float(b.get("su") or 0.0) <= 0.05:
                        b["su"] = span_side
                    add_box(b.get("kind") or "stone", _side_box(b, side, cx, cy, width, depth, wall, z))
        z += storey_h
    for box in components.roof_details(style, width, depth, roof_z, rise, roof != "flat"):
        add_box(box.get("kind") or "roof", _side_box(box, "foot", cx, cy, width, depth, wall, 0.0))
    if style not in ("industrial", "classical_cn", "modern") and roof != "flat":
        for box in components.chimney_stack(style, width, depth, roof_z, rise):
            add_box(box.get("kind") or "stone", _side_box(box, "foot", cx, cy, width, depth, wall, 0.0))
    if style not in ("classical_cn", "modern"):
        for sx in (-1, 1):
            for sy in (-1, 1):
                for box in components.downpipe(total_h, u=sx * (width / 2 + 0.05), w=sy * (depth / 2 + 0.05)):
                    add_box(box.get("kind") or "metal", _side_box(box, "foot", cx, cy, width, depth, wall, 0.0))

    # ---- batch the facade into a handful of meshes -------------------------
    # interior glow: a dark window at dusk reads as a hole; one warm point light
    # per bay gives the glass something to transmit
    for lx in (-width * 0.24, width * 0.24):
        try:
            data = bpy.data.lights.new("SF_room_%d" % shell_index, "POINT")
            data.energy = 38.0
            data.color = (1.0, 0.70, 0.42)
            data.shadow_soft_size = 0.45
            lamp = bpy.data.objects.new("SF_room_%d" % shell_index, data)
            lamp.location = (cx + lx, cy, base + min(2.2, total_h * 0.45))
            bpy.context.scene.collection.objects.link(lamp)
        except Exception as exc:  # noqa: BLE001
            print("room light failed:", exc)

    for (kind, role), boxes in batches.items():
        try:
            obj = build_boxes_mesh("SHELL_%d_%s" % (shell_index, kind), boxes, kind, texture_dir, role)
            if obj is not None:
                if kind == "glass":
                    obj["sf_role"] = "glazing"
                obj["sf_label"] = "窗玻璃" if kind == "glass" else "建筑线脚"
                made.append(obj)
        except Exception as exc:  # noqa: BLE001
            print("shell batch failed:", kind, exc)
    return made


def cut_wall_openings(placed, texture_dir=None):
    """Walls are already booleans in build_shell; keep the hook for older paths."""
    return placed


def dim_axis_gap(wdim, wall, panel):
    thin = 0 if wdim.x <= wdim.y else 1
    return abs(panel.location[thin] - wall.location[thin])


def make_gable_roof(placed, roof_z, footprint, texture_dir=None):
    """Add a gable prism over a massing building (compose_massing path)."""
    try:
        lo, hi = footprint
        cx = (float(lo[0]) + float(hi[0])) / 2
        cy = (float(lo[1]) + float(hi[1])) / 2
        width = max(1.0, float(hi[0]) - float(lo[0]))
        depth = max(1.0, float(hi[1]) - float(lo[1]))
        rise = max(0.8, min(width, depth) * 0.28)
        roof = make_roof_prism("ROOF_gable", cx, cy, width + 0.4, depth + 0.4,
                              roof_z, rise, "roof", texture_dir)
        placed.append(roof)
        return roof
    except Exception as exc:  # noqa: BLE001
        print("gable roof failed:", exc)
        return None


# ------------------------------------------------------- aging / AO / UV
def _noise3(x, y, z, seed=0):
    return (_value_noise(float(x) * 0.35 + seed, float(y) * 0.35, seed)
            + _value_noise(float(z) * 0.4, float(x) * 0.2, seed + 7)) * 0.5


def _hemisphere_dirs(count=6):
    dirs = []
    golden = math.pi * (3.0 - math.sqrt(5.0))
    for i in range(max(1, int(count))):
        t = (i + 0.5) / max(1, int(count))
        r = math.sqrt(max(0.0, 1.0 - t * t))
        theta = golden * i
        dirs.append(Vector((math.cos(theta) * r, math.sin(theta) * r, t)))
    return dirs


def scene_bvh():
    verts, faces = [], []
    for obj in bpy.context.scene.objects:
        if obj.type != "MESH":
            continue
        base = len(verts)
        mat = obj.matrix_world
        verts.extend([tuple(mat @ v.co) for v in obj.data.vertices])
        for poly in obj.data.polygons:
            faces.append([base + i for i in poly.vertices])
    if not faces:
        return None
    try:
        return BVHTree.FromPolygons(verts, faces, all_triangles=False, epsilon=0.0)
    except Exception as exc:  # noqa: BLE001
        print("scene bvh failed:", exc)
        return None


def _ao_factor(bvh, co, normal, rays=4, reach=2.2):
    if bvh is None:
        return 0.9
    try:
        quat = normal.to_track_quat("Z", "Y")
    except Exception:
        return 0.9
    origin = co + normal * 0.02
    hits = 0
    for direction in _hemisphere_dirs(rays):
        world_dir = quat @ direction
        try:
            hit = bvh.ray_cast(origin, world_dir, reach)
        except Exception:
            hit = (None,)
        if hit and hit[0] is not None:
            hits += 1
    return max(0.35, 1.0 - 0.7 * hits / max(1, rays))


def _write_colors(obj, per_vertex):
    mesh = obj.data
    attr = mesh.color_attributes.get("Col")
    if attr is None:
        try:
            attr = mesh.color_attributes.new(name="Col", type="FLOAT_COLOR", domain="CORNER")
        except Exception:
            return
    for poly in mesh.polygons:
        for li in poly.loop_indices:
            vi = mesh.loops[li].vertex_index
            color = per_vertex[vi] if vi < len(per_vertex) else (0.9, 0.9, 0.9)
            attr.data[li].color = (color[0], color[1], color[2], 1.0)


def apply_terrain_shading(obj, strength=1.0):
    """R = rock mask (slope), G = snow mask (height), B = low-frequency variation."""
    mesh = obj.data
    if not mesh.vertices:
        return obj
    mat = obj.matrix_world
    world = [mat @ v.co for v in mesh.vertices]
    zs = [p.z for p in world]
    lo, hi = min(zs), max(zs)
    span = max(0.5, hi - lo)
    colors = []
    for i, vertex in enumerate(mesh.vertices):
        normal = (mat.to_3x3() @ vertex.normal).normalized()
        h = (world[i].z - lo) / span
        rock = _smoothstep(0.72, 0.35, normal.z) * 0.9
        snow = _smoothstep(0.58, 0.86, h)
        var = 0.5 + 0.25 * _noise3(world[i].x, world[i].y, world[i].z, 3)
        colors.append((min(1.0, rock), min(1.0, snow), max(0.0, min(1.0, var))))
    _write_colors(obj, colors)
    obj["sf_terrain_shaded"] = 1
    return obj


def apply_aging(obj, strength=1.0, tint=None, bvh=None):
    """Bake dirt, downward shadow, edge wear and AO into a Col vertex colour.

    The material multiplies base colour by this attribute, so one material can
    serve a whole street while every building ages differently.
    """
    mesh = obj.data
    if not mesh.vertices:
        return obj
    mat = obj.matrix_world
    world = [mat @ v.co for v in mesh.vertices]
    zs = [p.z for p in world]
    lo, hi = min(zs), max(zs)
    span = max(0.6, hi - lo)
    convex = _vertex_convexity(mesh)
    colors = []
    tint = tint or (1.0, 1.0, 1.0)
    for i, vertex in enumerate(mesh.vertices):
        normal = (mat.to_3x3() @ vertex.normal).normalized()
        h = (world[i].z - lo) / span
        dirt = 0.74 + 0.22 * _smoothstep(0.0, 0.5, h)
        dust = 1.0 - 0.10 * max(0.0, normal.z)
        under = 1.0 - 0.12 * max(0.0, -normal.z)
        wear = 1.0 + 0.12 * max(0.0, convex[i]) - 0.12 * max(0.0, -convex[i])
        noise = 0.93 + 0.07 * _noise3(world[i].x, world[i].y, world[i].z, 11)
        ao = _ao_factor(bvh, world[i], normal, rays=4)
        shade = max(0.35, min(1.05, dirt * dust * under * wear * noise * ao))
        shade = 1.0 - (1.0 - shade) * max(0.1, min(1.0, float(strength)))
        colors.append((shade * tint[0], shade * tint[1], shade * tint[2]))
    _write_colors(obj, colors)
    obj["sf_aged"] = 1
    return obj


def _is_external_pbr(obj):
    """True when an object carries baked/external PBR textures (TRELLIS/catalog/
    imported) rather than SceneForge's own SF_* procedural materials.

    SceneForge's SF_* materials wire VertexColor("Col") into Base Color when
    PALETTE_ACTIVE is False, so skipping apply_aging() on them caused missing
    "Col" attributes to evaluate to pitch black (0, 0, 0).
    """
    if obj is None or obj.type != "MESH":
        return False
    if obj.get("sf_pbr") or obj.get("sf_catalog") or obj.get("sf_preserve_mesh"):
        return True
    has_ext = False
    for slot in obj.material_slots:
        mat = slot.material
        if not mat or not mat.use_nodes:
            continue
        if any(n.type == "TEX_IMAGE" for n in mat.node_tree.nodes):
            name = str(mat.name or "")
            if not (name.startswith("SF_") or name.startswith("BLK_")):
                has_ext = True
    return has_ext


def prepare_meshes(strength=1.0, log=print):
    bvh = scene_bvh()
    aged = 0
    uv = 0
    for obj in list(bpy.context.scene.objects):
        if obj.type != "MESH":
            continue
        try:
            if not obj.data.uv_layers:
                _metric_uv_from_faces(obj.data)
                uv += 1
            mats = " ".join(str(s.material.name).lower() for s in obj.material_slots if s.material)
            if "terrain" in mats:
                apply_terrain_shading(obj, strength)
            elif _is_external_pbr(obj):
                # a painted external/AI asset already has baked albedo; extra COLOR_0 would tint it
                continue
            elif not any(k in mats for k in ("glass", "water", "shadow", "lamp_glow")):
                apply_aging(obj, strength, bvh=bvh)
                aged += 1
        except Exception as exc:  # noqa: BLE001
            log("aging failed %s: %s" % (obj.name, exc))
    log("prepare: %d UV, %d aged" % (uv, aged))
    return {"uv": uv, "aged": aged}


def merge_shell_groups(placed, texture_dir=None):
    """Join shell/trim pieces by role: one building = a few meshes, not hundreds."""
    for role, name, label, kind in (
        ("shell", "SF_SHELL_0", "墙体与楼板", "shell"),
        ("trim", "SF_TRIM_0", "建筑线脚", "trim"),
    ):
        group = [o for o in placed if o and o.name in bpy.data.objects and o.get("sf_role") == role]
        if len(group) <= 1:
            if group:
                group[0].name = name
                group[0]["sf_label"] = label
                group[0]["sf_kind"] = kind
            continue
        bpy.ops.object.select_all(action="DESELECT")
        for obj in group:
            obj.select_set(True)
        bpy.context.view_layer.objects.active = group[0]
        try:
            bpy.ops.object.join()
            merged = bpy.context.view_layer.objects.active
            merged.name = name
            merged["sf_role"] = role
            merged["sf_kind"] = kind
            merged["sf_label"] = label
            _metric_uv_from_faces(merged.data)
            placed[:] = [o for o in placed if o not in group[1:]]
        except Exception as exc:  # noqa: BLE001
            print("merge %s failed: %s" % (role, exc))
    return placed


def _avg_color(image):
    try:
        pixels = list(image.pixels)
        if not pixels:
            return (0.6, 0.6, 0.6)
        step = max(4, len(pixels) // 4000)
        samples = pixels[0::step]
        n = max(1, len(samples) // 4)
        r = sum(samples[i * 4] for i in range(n)) / n
        g = sum(samples[i * 4 + 1] for i in range(n)) / n
        b = sum(samples[i * 4 + 2] for i in range(n)) / n
        return (r, g, b)
    except Exception:
        return (0.6, 0.6, 0.6)


def project_front_uv(obj, image_path, name="ref"):
    """Project the reference image from the front: AI meshes have no real UVs."""
    try:
        image = bpy.data.images.load(str(image_path), check_existing=True)
    except Exception:
        return obj
    mesh = obj.data
    if not mesh.uv_layers:
        mesh.uv_layers.new(name="UVMap")
    layer = mesh.uv_layers.active.data
    mat = obj.matrix_world
    pts = [mat @ v.co for v in mesh.vertices]
    minx, maxx = min(p.x for p in pts), max(p.x for p in pts)
    minz, maxz = min(p.z for p in pts), max(p.z for p in pts)
    sx = max(1e-4, maxx - minx)
    sz = max(1e-4, maxz - minz)
    for poly in mesh.polygons:
        for li in poly.loop_indices:
            co = pts[mesh.loops[li].vertex_index]
            layer[li].uv = ((co.x - minx) / sx, (co.z - minz) / sz)
    material = bpy.data.materials.new(name="SF_%s_proj" % name)
    material.use_nodes = True
    nodes = material.node_tree.nodes
    links = material.node_tree.links
    nodes.clear()
    out = nodes.new("ShaderNodeOutputMaterial")
    bsdf = nodes.new("ShaderNodeBsdfPrincipled")
    tex = nodes.new("ShaderNodeTexImage")
    tex.image = image
    tex.interpolation = "Smart"
    tex.extension = "EXTEND"
    links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
    links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])
    bsdf.inputs["Roughness"].default_value = 0.72
    obj.data.materials.clear()
    obj.data.materials.append(material)
    obj["sf_ref_projected"] = 1
    return obj


def _is_closed(obj):
    try:
        bm = bmesh.new()
        bm.from_mesh(obj.data)
        boundary = [e for e in bm.edges if len(e.link_faces) == 1]
        bm.free()
        return not boundary
    except Exception:
        return False


def solidify_voxel(obj, target_faces=20000):
    """Close a thin/open AI mesh without destroying a good one."""
    try:
        if _is_closed(obj):
            return obj
        bpy.ops.object.select_all(action="DESELECT")
        obj.select_set(True)
        bpy.context.view_layer.objects.active = obj
        mod = obj.modifiers.new(name="SF_SOLID", type="SOLIDIFY")
        mod.thickness = max(0.01, min(0.08, max(obj.dimensions) * 0.02))
        bpy.ops.object.modifier_apply(modifier=mod.name)
    except Exception as exc:  # noqa: BLE001
        print("solidify failed:", exc)
    return obj


def keep_largest_component(obj):
    """Drop the ground puddle that image-to-3D loves to add; keep all if split."""
    try:
        mesh = obj.data
        bm = bmesh.new()
        bm.from_mesh(mesh)
        bm.verts.ensure_lookup_table()
        seen = set()
        groups = []
        for face in bm.faces:
            if face.index in seen:
                continue
            stack = [face]
            group = []
            while stack:
                cur = stack.pop()
                if cur.index in seen:
                    continue
                seen.add(cur.index)
                group.append(cur)
                for edge in cur.edges:
                    for other in edge.link_faces:
                        if other.index not in seen:
                            stack.append(other)
            groups.append(group)
        if len(groups) > 1:
            largest = max(groups, key=len)
            if len(largest) / max(1, len(bm.faces)) >= 0.4:
                drop = [f for g in groups if g is not largest for f in g]
                bmesh.ops.delete(bm, geom=drop, context="FACES")
        bm.to_mesh(mesh)
        bm.free()
        mesh.update()
    except Exception as exc:  # noqa: BLE001
        print("largest component failed:", exc)
    return obj


# ------------------------------------------------------------ surfaces
SURFACE_MATERIAL = {
    "water": "water", "road": "asphalt", "paving": "stone",
    "grass": "grass", "sand": "sand",
}


def make_surface(name, w, d, kind, texture_dir=None, z=0.0, rot_z=0.0,
                 center=(0.0, 0.0), terrains=None, res=8):
    """A paved/water/grass patch as a slightly subdivided grid."""
    width = max(0.5, float(w))
    depth = max(0.5, float(d))
    nx = max(2, min(24, int(float(res or 8))))
    ny = max(2, min(24, int(float(res or 8))))
    verts, faces = [], []
    for iy in range(ny + 1):
        for ix in range(nx + 1):
            x = -width / 2 + width * ix / nx
            y = -depth / 2 + depth * iy / ny
            verts.append((x, y, 0.0))
    for iy in range(ny):
        for ix in range(nx):
            a = iy * (nx + 1) + ix
            faces.append((a, a + 1, a + nx + 2, a + nx + 1))
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(verts, [], faces)
    mesh.validate()
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    obj.location = (float(center[0]), float(center[1]), float(z) + 0.012)
    obj.rotation_euler = (0.0, 0.0, math.radians(float(rot_z or 0.0)))
    _metric_uv_from_faces(mesh, tile=2.2)
    mat_kind = SURFACE_MATERIAL.get(str(kind), "stone")
    obj.data.materials.append(make_material(mat_kind, texture_dir, role="trim"))
    obj["sf_role"] = "surface"
    obj["sf_kind"] = str(kind or "paving")
    return obj


def make_ground(cfg, texture_dir=None, material_override=None):
    cfg = cfg or {}
    width = max(4.0, float(cfg.get("width") or 40.0))
    depth = max(4.0, float(cfg.get("depth") or 40.0))
    kind = str(material_override or cfg.get("material") or "snow")
    mesh = bpy.data.meshes.new("SF_Ground")
    verts = [(-width / 2, -depth / 2, 0), (width / 2, -depth / 2, 0),
             (width / 2, depth / 2, 0), (-width / 2, depth / 2, 0)]
    mesh.from_pydata(verts, [], [(0, 1, 2, 3)])
    mesh.update()
    obj = bpy.data.objects.new("SF_Ground_" + kind, mesh)
    bpy.context.scene.collection.objects.link(obj)
    obj.location = (0.0, 0.0, -0.02)
    _metric_uv_from_faces(mesh, tile=4.0 if kind == "snow" else 2.5)
    obj.data.materials.append(make_material(kind, texture_dir, role="shell"))
    obj["sf_role"] = "ground"
    obj["sf_kind"] = kind
    obj["sf_manifest"] = False
    return obj


# --------------------------------------------------------------- render
def _world_hdri():
    """HDRI for lighting only; camera rays see a clean two-stop gradient sky.

    The old world displayed the HDRI itself, so dusk (venice_sunset) painted a
    European brick skyline behind a mountain cabin. Splitting camera rays from
    lighting rays keeps real environment light without any foreign props, and
    the visible sky is built from the reference palette instead.
    """
    image_path = os.environ.get("SF_HDRI") or ""
    tod = str(os.environ.get("SF_TOD") or "dusk").lower()
    warm = tod in ("dusk", "golden", "dawn")
    top = _hex_rgb_unit(os.environ.get("SF_SKY_TOP") or "",
                        (0.23, 0.29, 0.36) if warm else (0.42, 0.54, 0.65))
    top = tuple(min(1.0, v * 1.18 + 0.06) for v in top)  # keep environment light up
    bottom = _hex_rgb_unit(os.environ.get("SF_SKY_BOTTOM") or "",
                           (0.91, 0.64, 0.36) if warm else (0.78, 0.85, 0.89))
    world = bpy.context.scene.world or bpy.data.worlds.new("World")
    bpy.context.scene.world = world
    world.use_nodes = True
    tree = world.node_tree
    tree.nodes.clear()
    out = tree.nodes.new("ShaderNodeOutputWorld")
    sky_bg = tree.nodes.new("ShaderNodeBackground")
    sky_bg.inputs["Strength"].default_value = 1.85
    try:
        coord = tree.nodes.new("ShaderNodeTexCoord")
        sep = tree.nodes.new("ShaderNodeSeparateXYZ")
        ramp = tree.nodes.new("ShaderNodeValToRGB")
        ramp.color_ramp.elements[0].position = 0.0
        ramp.color_ramp.elements[0].color = (*bottom, 1.0)
        ramp.color_ramp.elements[1].position = 0.68
        ramp.color_ramp.elements[1].color = (*top, 1.0)
        # "Window" is screen space (0..1, Y = bottom -> top) and reliably
        # varies in EEVEE world shaders; Generated / Normal can be constant.
        tree.links.new(coord.outputs["Window"], sep.inputs["Vector"])
        tree.links.new(sep.outputs["Y"], ramp.inputs["Fac"])
        tree.links.new(ramp.outputs["Color"], sky_bg.inputs["Color"])
    except Exception as exc:  # noqa: BLE001
        print("sky gradient failed:", exc)
        sky_bg.inputs["Color"].default_value = (*bottom, 1.0)

    # EEVEE's Light Path "Is Camera Ray" is not reliable: mixing the HDRI into
    # camera rays put a whole foreign skyline behind the cabin and left the
    # ground badly underlit. The camera now sees only the palette-driven sky;
    # set SF_HDRI_CAMERA=1 to opt back into the raw HDRI background.
    if os.environ.get("SF_HDRI_CAMERA") == "1" and image_path and os.path.isfile(image_path):
        try:
            image = bpy.data.images.load(image_path, check_existing=True)
            env_bg = tree.nodes.new("ShaderNodeBackground")
            env = tree.nodes.new("ShaderNodeTexEnvironment")
            mapping = tree.nodes.new("ShaderNodeMapping")
            coord2 = tree.nodes.new("ShaderNodeTexCoord")
            env.image = image
            env_bg.inputs["Strength"].default_value = float(os.environ.get("SF_HDRI_STRENGTH") or 1.0)
            mapping.inputs["Rotation"].default_value[2] = math.radians(
                float(os.environ.get("SF_HDRI_ROT") or 0.0))
            tree.links.new(coord2.outputs["Generated"], mapping.inputs["Vector"])
            tree.links.new(mapping.outputs["Vector"], env.inputs["Vector"])
            tree.links.new(env.outputs["Color"], env_bg.inputs["Color"])
            tree.links.new(env_bg.outputs["Background"], out.inputs["Surface"])
            return image_path
        except Exception as exc:  # noqa: BLE001
            print("hdri failed:", exc)
    tree.links.new(sky_bg.outputs["Background"], out.inputs["Surface"])
    return "gradient"


def add_fog(center, diag, camera_pos, density=0.0025):
    """A large volume cube: cheap aerial perspective for EEVEE."""
    try:
        bpy.ops.mesh.primitive_cube_add(size=max(20.0, float(diag) * 3.2),
                                        location=(center.x, center.y, center.z))
        obj = bpy.context.active_object
        obj.name = "SF_Fog"
        mat = bpy.data.materials.new("SF_Fog_volume")
        mat.use_nodes = True
        tree = mat.node_tree
        tree.nodes.clear()
        out = tree.nodes.new("ShaderNodeOutputMaterial")
        vol = tree.nodes.new("ShaderNodeVolumeScatter")
        fog_rgb = _hex_rgb_unit(os.environ.get("SF_FOG_COLOR") or "", (0.72, 0.63, 0.52))
        vol.inputs["Color"].default_value = (*fog_rgb, 1.0)
        vol.inputs["Density"].default_value = max(0.0002, float(density))
        vol.inputs["Anisotropy"].default_value = 0.35
        tree.links.new(vol.outputs[0], out.inputs["Volume"])
        obj.data.materials.append(mat)
        obj["sf_manifest"] = False
        return obj
    except Exception as exc:  # noqa: BLE001
        print("fog failed:", exc)
        return None


def setup_render(path, width=1920, height=1080, mode="integrate", engine="EEVEE"):
    scene = bpy.context.scene
    scene.render.resolution_x = int(width)
    scene.render.resolution_y = int(height)
    scene.render.resolution_percentage = 100
    scene.render.film_transparent = False
    scene.render.image_settings.file_format = "JPEG"
    try:
        scene.render.image_settings.quality = 92
    except Exception:
        pass
    scene.render.filepath = path
    if str(engine).upper().startswith("WORK") or mode == "blockout":
        scene.render.engine = "BLENDER_WORKBENCH"
        shading = scene.display.shading
        shading.light = "STUDIO"
        shading.color_type = "MATERIAL"
        shading.show_shadows = True
        shading.show_cavity = True
        scene.display.render_aa = "8"
    else:
        req = str(os.environ.get("SF_RENDER_ENGINE") or engine or "EEVEE").upper()
        if req == "CYCLES":
            scene.render.engine = "CYCLES"
        else:
            try:
                scene.render.engine = "BLENDER_EEVEE_NEXT"
            except Exception:
                scene.render.engine = "BLENDER_EEVEE"
        try:
            scene.eevee.taa_render_samples = (16 if mode == "model" else
                                              max(32, int(getattr(scene.eevee, "taa_render_samples", 32))))
        except Exception:
            pass
        try:
            # Preserve exposure if cinematic_finish or caller already tuned it
            if abs(float(scene.view_settings.exposure)) < 1e-4:
                scene.view_settings.exposure = 0.35
            scene.view_settings.gamma = 1.0
        except Exception:
            pass
        if mode != "model":
            _world_hdri()
    return path


def render_to(path):
    scene = bpy.context.scene
    scene.render.filepath = path
    bpy.ops.render.render(write_still=True)
    return path


def save_blend(path):
    bpy.ops.wm.save_as_mainfile(filepath=path)
    return path


def export_glb(path, selection=None):
    bpy.ops.object.select_all(action="DESELECT")
    if selection is None:
        selection = [o for o in bpy.context.scene.objects if o.type == "MESH"]
    selection = [o for o in selection if not o.name.startswith("SF_Fog")]
    for obj in selection:
        obj.select_set(True)
    if selection:
        bpy.context.view_layer.objects.active = selection[0]
    bpy.ops.export_scene.gltf(filepath=path, export_format="GLB", use_selection=True,
                              export_apply=True)
    return path


def export_fbx(path, selection=None):
    bpy.ops.object.select_all(action="DESELECT")
    if selection is None:
        selection = [o for o in bpy.context.scene.objects if o.type == "MESH"]
    selection = [o for o in selection if not o.name.startswith("SF_Fog")]
    for obj in selection:
        obj.select_set(True)
    if selection:
        bpy.context.view_layer.objects.active = selection[0]
    bpy.ops.export_scene.fbx(
        filepath=path, use_selection=True, object_types={"MESH"},
        apply_scale_options="FBX_SCALE_ALL", path_mode="COPY", embed_textures=True,
        mesh_smooth_type="FACE", add_leaf_bones=False,
    )
    return path


# ------------------------------------------------------------ single mesh
def _has_image_texture(obj):
    try:
        for slot in obj.material_slots:
            mat = slot.material
            if not mat or not mat.use_nodes:
                continue
            for node in mat.node_tree.nodes:
                if node.bl_idname == "ShaderNodeTexImage" and getattr(node, "image", None):
                    return True
    except Exception:
        pass
    return False


def _decimate_to(obj, target):
    """Bring image-to-3D meshes back to the requested budget.

    Hunyuan3D happily returns 80k triangles for a crate; without this the
    integrated scene doubles its face count and every later edit gets slower.
    Collapse keeps UVs, so a painted mesh survives the reduction.
    """
    try:
        faces = len(obj.data.polygons)
        target = max(400, int(target or 0))
        if faces <= target * 1.6:
            return obj
        ratio = max(0.05, min(1.0, target / float(faces)))
        bpy.ops.object.select_all(action="DESELECT")
        obj.select_set(True)
        bpy.context.view_layer.objects.active = obj
        mod = obj.modifiers.new(name="SF_decimate", type="DECIMATE")
        mod.decimate_type = "COLLAPSE"
        mod.ratio = ratio
        mod.use_collapse_triangulate = True
        bpy.ops.object.modifier_apply(modifier=mod.name)
        print("decimate:", obj.name, faces, "->", len(obj.data.polygons))
    except Exception as exc:  # noqa: BLE001
        print("decimate failed:", exc)
    return obj


def _shade_smooth(obj):
    try:
        for poly in obj.data.polygons:
            poly.use_smooth = True
        if hasattr(bpy.ops.object, "shade_smooth_by_angle"):
            bpy.context.view_layer.objects.active = obj
            bpy.ops.object.shade_smooth_by_angle(angle=math.radians(38.0))
    except Exception:
        pass
    return obj


def _tinted_material(kind, texture_dir, tint):
    """A per-asset copy of a PBR material, multiplied toward the reference tone."""
    base = make_material(kind or "stone", texture_dir)
    if not tint or base is None:
        return base
    try:
        mat = base.copy()
        mat.name = (base.name or "SF_mat") + "_ref"
        nodes, links = mat.node_tree.nodes, mat.node_tree.links
        bsdf = nodes.get("Principled BSDF")
        if bsdf is None:
            return mat
        socket = bsdf.inputs["Base Color"]
        src = socket.links[0].from_socket if socket.links else None
        mix = nodes.new("ShaderNodeMixRGB")
        mix.blend_type = "MULTIPLY"
        mix.inputs["Fac"].default_value = 0.55
        mix.inputs["Color2"].default_value = (tint[0], tint[1], tint[2], 1.0)
        if src is not None:
            links.new(src, mix.inputs["Color1"])
        else:
            col = socket.default_value
            mix.inputs["Color1"].default_value = (col[0], col[1], col[2], 1.0)
        links.new(mix.outputs["Color"], socket)
        return mat
    except Exception as exc:  # noqa: BLE001
        print("tint material failed:", exc)
        return base


def _apply_reference_material(obj, spec, texture_dir):
    tint = spec.get("ref_tint")
    mat = _tinted_material(str(spec.get("material") or "stone"), texture_dir, tint)
    if mat is not None:
        obj.data.materials.clear()
        obj.data.materials.append(mat)
    return obj


def _simple_furniture(spec, texture_dir):
    """Use a measured frame and planks for plain seating and tables."""
    label = str(spec.get("label") or spec.get("name") or "").lower().strip()
    if str(spec.get("prim") or "box") != "box":
        return None
    table = label.endswith(("木桌", "餐桌", "方桌", "书桌", "茶几", "dining table", "wooden table"))
    seat = label.endswith(("木凳", "长凳", "长椅", "木椅", "餐椅", "公园椅", "bench", "wooden chair", "stool"))
    if not (table or seat) or label.endswith(("workbench", "圆木凳")):
        return None
    w, d, h = (float(v) for v in (spec.get("size") or [1, 1, 1]))
    if min(w, d, h) <= 0:
        return None
    back = seat and h > 0.62 and "无靠背" not in label and not label.endswith("stool")
    top = min(0.46, h * 0.55) if back else h
    leg = min(w * 0.11, d * 0.12, top * 0.14)
    thick = leg * 0.7
    x, y = w / 2 - leg, d / 2 - leg
    under = top - thick
    boxes = []
    for sign in (-1, 1):
        for side in (-1, 1):
            boxes.append(((leg, leg, under), (sign * x, side * y, under / 2)))
        boxes.append(((2 * x - leg, leg * 0.6, leg), (0, sign * y, under - leg / 2)))
        boxes.append(((leg * 0.6, 2 * y - leg, leg), (sign * x, 0, under - leg / 2)))
        if back:
            boxes.append(((leg, leg, h - top), (sign * x, d / 2 - leg / 2, (h + top) / 2)))
    count = 1 if table else 5
    gap = leg * 0.11
    plank = (d - gap * (count - 1)) / count
    for i in range(count):
        boxes.append(((w, plank, thick), (0, (i - (count - 1) / 2) * (plank + gap), top - thick / 2)))
    if back:
        pitch = (h - top) / 4
        for i in range(3):
            boxes.append(((w, thick, pitch * 0.84), (0, d / 2 - leg - thick / 2, h - pitch * (i + 0.42))))
    obj = build_boxes_mesh("SF_" + str(spec.get("id") or "obj"), boxes, spec.get("material") or "wood", texture_dir)
    if spec.get("material") == "wood":
        # The scan runs along V. Align the grain with horizontal boards.
        uv = obj.data.uv_layers.active.data
        for poly in obj.data.polygons:
            if poly.center.z >= under - leg:
                for loop in poly.loop_indices:
                    u, v = uv[loop].uv
                    uv[loop].uv = (-v, u)
    add_bevel(obj, min(0.006, leg * 0.09), segments=2)
    return obj


def build_single_mesh(spec, texture_dir=None, raw_path=None, use_texture=True):
    """Produce one object for a spec, from an imported mesh or procedurally."""
    spec = spec or {}
    oid = str(spec.get("id") or "obj")
    size = spec.get("size") or [1, 1, 1]
    if not use_texture:
        texture_dir = False
    if raw_path and os.path.isfile(str(raw_path)):
        # TRELLIS.2 already remeshed, unwrapped, decimated and baked PBR maps
        # against this exact topology. Re-welding, re-meshing or decimating here
        # would invalidate the normal map and stretch the UVs. Keep the mesh as
        # exported and only normalise its scale.
        preserve = bool(spec.get("sf_preserve_mesh"))
        obj = import_mesh_any(raw_path, "SF_" + oid, weld=not preserve)
        if not preserve:
            if not _is_closed(obj):
                solidify_voxel(obj, max(4000, int(spec.get("faces") or 12000)))
            keep_largest_component(obj)
            _decimate_to(obj, int(spec.get("faces") or 12000))
        _shade_smooth(obj)
        normalise_to_size(obj, size)
        ref = str(spec.get("ref_image") or "")
        textured = _has_image_texture(obj)
        mode = str(spec.get("texture_mode") or ("native" if textured else "material")).lower()
        if not use_texture:
            assign_material(obj, make_material(str(spec.get("material") or "stone"), False))
        elif textured:
            # Keep native PBR. Never project a photo on top of baked textures.
            pass
        elif mode == "project" and spec.get("allow_deprecated_project") and ref and os.path.isfile(ref):
            project_front_uv(obj, ref, oid)
        else:
            _apply_reference_material(obj, spec, texture_dir)
        return obj, "imported"
    furniture = _simple_furniture(spec, texture_dir)
    if furniture is not None:
        return furniture, "procedural"
    obj = primitive(oid, str(spec.get("prim") or "box"), size,
                    png_seed(oid + str(spec.get("name") or "")) % 997)
    if obj is None:
        raise RuntimeError("procedural build failed: " + oid)
    obj.name = "SF_" + oid
    if spec.get("prim") in ("sphere", "cylinder", "cone"):
        _shade_smooth(obj)
    if spec.get("ref_tint"):
        _apply_reference_material(obj, spec, texture_dir)
    elif not obj.data.materials:
        obj.data.materials.append(make_material(str(spec.get("material") or "stone"), texture_dir))
    if not obj.data.uv_layers:
        _metric_uv_from_faces(obj.data)
    return obj, "procedural"


def mode_single(args):
    started = time.time()
    spec = read_json(args["spec"])
    texture_dir = args.get("textures")
    reset_scene()
    obj, source = build_single_mesh(spec, texture_dir, args.get("raw"),
                                    use_texture=spec.get("use_texture", True) and not args.get("no_texture"))
    # Centre the actual mesh and bake ground contact for standalone GLB/FBX
    # consumers too. Primitives may be centred at z=0 while imports are grounded.
    lo, hi = scene_bounds([obj])
    obj.location -= Vector(((lo.x + hi.x) / 2, (lo.y + hi.y) / 2, lo.z))
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    # painted external/AI meshes already carry their colour; a COLOR_0 attribute
    # would be multiplied into base colour again by most glTF viewers.
    # SceneForge SF_* materials wire VertexColor("Col") so they must receive aging.
    if not _is_external_pbr(obj):
        apply_aging(obj, 0.85)
    oid = str(spec.get("id") or "obj")
    obj["sf_id"] = oid
    obj["sf_label"] = spec.get("name") or spec.get("label") or oid
    preview = None
    if args.get("preview"):
        lo, hi = scene_bounds([obj])
        # Fit in unit space: the scene camera's metre-scale minimum distance
        # otherwise leaves a tiny figurine occupying just a few pixels.
        scale = max((hi - lo).length, 1e-4)
        center = (lo + hi) * 0.5
        half = (hi - lo) / (2 * scale)
        direction = Vector((1.15, -2.0, 0.92)).normalized()
        hfov = math.radians(42)
        vfov = 2 * math.atan(math.tan(hfov / 2) * 540 / 720)
        distance = scale * _fit_distance(Vector((0, 0, 0)), direction, 0.5,
                                         hfov, vfov, -half, half, 0.8)
        make_camera_and_lights((lo, hi), {"position": center + direction * distance,
                                          "look_at": center, "lock": True}, fov=42, mode="model")
        bpy.context.scene.camera.data.clip_start = min(0.05, scale * 0.01)
        setup_render(args["preview"], 720, 540, "model", "EEVEE")
        render_to(args["preview"])
        preview = args["preview"]
    out_dir = args.get("out-dir") or "."
    os.makedirs(out_dir, exist_ok=True)
    glb = os.path.join(out_dir, oid + ".glb")
    export_glb(glb, [obj])
    fbx = ""
    if args.get("fbx"):
        fbx = os.path.join(out_dir, oid + ".fbx")
        export_fbx(fbx, [obj])
    dims = [round(float(v), 3) for v in obj.dimensions]
    return {
        "mode": args.get("mode") or "model",
        "id": oid,
        "source": source,
        "glb": glb,
        "fbx": fbx,
        "preview": preview,
        "faces": len(obj.data.polygons),
        "verts": len(obj.data.vertices),
        "dims": dims,
        "seconds": round(time.time() - started, 2),
    }


# -------------------------------------------------------------- blockout
def _blockout_object(spec, material, rng):
    prim = str(spec.get("prim") or "box")
    size = spec.get("size") or [2, 2, 2]
    name = "BLK_" + safe_name(str(spec.get("id") or spec.get("label") or "o"))
    obj = primitive(name, prim if prim not in ("terrain",) else "box", size, rng.randint(1, 999))
    if obj is None:
        return None
    obj.name = name
    if not obj.data.materials:
        obj.data.materials.append(material)
    obj["sf_id"] = spec.get("id")
    obj["sf_label"] = spec.get("label")
    obj["sf_kind"] = "block"
    place(obj, spec.get("pos") or [0, 0, 0], spec.get("rot") or [0, 0, 0])
    return obj


def mode_blockout(args):
    started = time.time()
    plan = read_json(args["plan"])
    texture_dir = args.get("textures")
    reset_scene()
    rng = random.Random(11)
    block_mat = make_block_material(0.0)
    objects = []
    for spec in plan.get("objects") or []:
        kind = terrain_kind(spec.get("label"), spec.get("prim"))
        if kind:
            try:
                pos = spec.get("pos") or [0, 0, 0]
                size = spec.get("size") or [10, 10, 4]
                obj = make_terrain("TER_" + safe_name(str(spec.get("id") or "t")),
                                   size[0], size[1], size[2], kind,
                                   rng.randint(1, 999), 0.0, 40)
                obj.location = (float(pos[0]), float(pos[1]), max(0.0, float(pos[2]) - float(size[2]) * 0.5))
                obj["sf_id"] = spec.get("id")
                obj["sf_label"] = spec.get("label")
                obj["sf_kind"] = "terrain"
                objects.append(obj)
            except Exception as exc:  # noqa: BLE001
                print("blockout terrain failed:", exc)
            continue
        obj = _blockout_object(spec, block_mat, rng)
        if obj:
            objects.append(obj)
    # site plane so the massing is not floating in the void
    ground = _cube_object("BLK_site", (80.0, 80.0, 0.2), (0.0, 0.0, -0.2),
                          make_block_material(-0.10), "block", "block")
    objects.append(ground)
    lo, hi = scene_bounds(objects[:-1] or objects)
    make_camera_and_lights((lo, hi), plan.get("camera") or {}, fov=52, mode="blockout")
    if args.get("render"):
        setup_render(args["render"], 1280, 720, "blockout", "WORKBENCH")
        render_to(args["render"])
    if args.get("out"):
        save_blend(args["out"])
    if args.get("glb"):
        export_glb(args["glb"], [o for o in objects if o.type == "MESH"])
    meshes = objects[:-1]
    return {
        "objects": [{"id": o.get("sf_id") or o.name, "name": o.name,
                     "label": o.get("sf_label") or o.name} for o in meshes],
        "names": [o.name for o in meshes],
        "count": len(meshes),
        "blend": args.get("out") or "",
        "preview": args.get("render") or "",
        "seconds": round(time.time() - started, 2),
    }


# ------------------------------------------------------------- integrate
def _angle_deg(rot):
    """Normalise Euler rotation list in degrees (planner & parts both use degrees)."""
    out = []
    for value in (rot or [0, 0, 0])[:3]:
        try:
            v = float(value)
        except Exception:
            v = 0.0
        out.append(v)
    while len(out) < 3:
        out.append(0.0)
    return out


def _set_tag(obj, ident=None, label=None, kind=None, manifest=True):
    if ident is not None:
        obj["sf_id"] = str(ident)
    if label is not None:
        obj["sf_label"] = str(label)
    if kind is not None:
        obj["sf_kind"] = str(kind)
    obj["sf_manifest"] = bool(manifest)
    return obj


def _shell_span(shells):
    """Largest footprint edge of the dominant shell (the scene scale reference)."""
    if not shells:
        return 7.0
    main = max(shells, key=lambda s: float(s.get("width") or 0.0)
               * float(s.get("depth") or 0.0))
    return max(float(main.get("width") or 6.0),
               float(main.get("depth") or 6.0), 1.0)


def _grove_xy(pos, shells):
    """Seat a prebuilt library grove on a ring around the dominant shell.

    The planner emits grove centres on an absolute grid (y up to 30 m) while
    the integration camera frames only the hero shell. Without re-seating, the
    trees land behind the lens and the main render shows only the procedural
    dressing trees. The original bearing from the hero is preserved so the
    left / right / rear distribution of the plan survives.
    """
    if not shells:
        return float(pos[0]), float(pos[1])
    main = max(shells, key=lambda s: float(s.get("width") or 0.0)
               * float(s.get("depth") or 0.0))
    cx = float(main.get("cx") or 0.0)
    cy = float(main.get("cy") or 0.0)
    span = _shell_span(shells)
    dx = float(pos[0]) - cx
    dy = float(pos[1]) - cy
    length = math.hypot(dx, dy)
    if length < 1e-4:
        return (cx + span * 1.1, cy + span * 0.6)
    ring = span * 1.85
    return (cx + dx / length * ring, cy + dy / length * ring)


def _frame_bounds(shells, solids):
    if shells:
        xs, ys = [], []
        top = 0.0
        base = 0.0
        for shell in shells:
            cx = float(shell.get("cx") or 0.0)
            cy = float(shell.get("cy") or 0.0)
            w = float(shell.get("width") or 6.0)
            d = float(shell.get("depth") or 6.0)
            xs += [cx - w / 2, cx + w / 2]
            ys += [cy - d / 2, cy + d / 2]
            base = min(base, float(shell.get("base_z") or 0.0))
            top = max(top, float(shell.get("base_z") or 0.0)
                      + sum(float(v) for v in (shell.get("storeys") or [3.0]))
                      + float(shell.get("roof_rise") or 1.2))
        if xs:
            return Vector((min(xs), min(ys), base)), Vector((max(xs), max(ys), top))
    if solids:
        return scene_bounds(solids)
    return Vector((-8, -8, 0)), Vector((8, 8, 6))


def _merge_dressing(objs, texture_dir):
    objs = [o for o in objs if o is not None and o.name in bpy.data.objects]
    prefixes = ("sf_treeline", "sf_bush", "sf_rock", "sf_grass")
    for obj in list(bpy.context.scene.objects):
        if obj.type == "MESH" and any(obj.name.lower().startswith(p) for p in prefixes) and obj not in objs:
            objs.append(obj)
    if not objs:
        return None
    foliage = make_material("foliage", texture_dir)
    stone = make_material("stone", texture_dir)
    for obj in list(objs):
        if obj.type == "MESH" and len(obj.data.vertices) == 0:
            try:
                bpy.data.objects.remove(obj, do_unlink=True)
            except Exception:
                pass
            objs.remove(obj)
    for obj in objs:
        if obj.type == "MESH" and not obj.data.materials:
            obj.data.materials.append(stone if "rock" in obj.name.lower() else foliage)
    bpy.ops.object.select_all(action="DESELECT")
    for obj in objs:
        if obj.type == "MESH":
            obj.select_set(True)
    meshes = [o for o in objs if o.type == "MESH"]
    if not meshes:
        return None
    bpy.context.view_layer.objects.active = meshes[0]
    if len(meshes) > 1:
        bpy.ops.object.join()
    merged = bpy.context.view_layer.objects.active
    merged.name = "SF_DRESSING_0"
    _metric_uv_from_faces(merged.data)
    _set_tag(merged, "SF_DRESSING_0", "环境植被与碎石", "dressing")
    return merged


def _record(obj, fbx_path, kind=None, label=None):
    world = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
    lo = [min(p.x for p in world), min(p.y for p in world), min(p.z for p in world)]
    hi = [max(p.x for p in world), max(p.y for p in world), max(p.z for p in world)]
    loc = obj.matrix_world.translation
    dims = obj.dimensions
    return {
        "id": obj.name,
        "source_id": str(obj.get("sf_id") or obj.name),
        "name": obj.name,
        "label": str(label or obj.get("sf_label") or obj.name),
        "kind": str(kind or obj.get("sf_kind") or "mesh"),
        "fbx": fbx_path,
        "location": [round(float(v), 4) for v in loc],
        "bounds": {"min": [round(v, 4) for v in lo], "max": [round(v, 4) for v in hi]},
        "rotation": [round(float(v), 4) for v in obj.rotation_euler],
        "scale": [round(float(v), 4) for v in obj.scale],
        "dimensions": [round(float(v), 4) for v in dims],
        "materials": [s.material.name for s in obj.material_slots if s.material],
        "faces": len(obj.data.polygons),
        "verts": len(obj.data.vertices),
    }


def _shell_box(name, size, loc, material_kind="stone", texture_dir=None, role="shell",
               bevel=0.0, metric_uv=True):
    """Single box object with an optional bevel (older shell paths call this)."""
    obj = _cube_object(name, size, loc, make_material(material_kind, texture_dir, role=role),
                       role, material_kind)
    if bevel:
        try:
            mod = obj.modifiers.new(name="SF_bevel", type="BEVEL")
            mod.width = float(bevel)
            mod.segments = 2
            bpy.context.view_layer.objects.active = obj
            bpy.ops.object.modifier_apply(modifier=mod.name)
        except Exception:
            pass
    if not metric_uv and obj.data.uv_layers:
        obj.data.uv_layers.remove(obj.data.uv_layers[0])
    return obj


def alive_objects(objects):
    out = []
    dropped = 0
    for obj in objects or []:
        try:
            obj.name
            out.append(obj)
        except Exception:
            dropped += 1
    if dropped:
        print("dropped dead references:", dropped)
    return out


def _terrain_height_at(specs, x, y):
    """Approximate terrain height for surface snapping (max of fbm patches)."""
    best = 0.0
    for index, spec in enumerate(specs or []):
        try:
            pos = spec.get("pos") or [0, 0, 0]
            size = spec.get("size") or [20, 20, 6]
            seed = png_seed(str(spec.get("id") or index)) % 97
            u = (float(x) - float(pos[0])) / max(1.0, float(size[0]))
            v = (float(y) - float(pos[1])) / max(1.0, float(size[1]))
            if abs(u) > 0.5 or abs(v) > 0.5:
                continue
            best = max(best, float(pos[2]) + _fbm(u, v, seed) * float(size[2]) * 0.5)
        except Exception:
            continue
    return best


def make_pole(name, sx, sy, sz, seed=0):
    """Build a centred pole/post sized to (sx, sy, sz)."""
    try:
        r = max(0.03, min(float(sx), float(sy)) * 0.5)
        h = max(0.3, float(sz))
        bpy.ops.mesh.primitive_cylinder_add(vertices=10, radius=r, depth=h, location=(0.0, 0.0, h * 0.5))
        obj = bpy.context.active_object
        obj.name = name
        obj.data.materials.append(make_material("metal", None))
        return obj
    except Exception as exc:  # noqa: BLE001
        print("pole failed:", exc)
        return None


def make_stairs(name, sx, sy, sz, steps=0):
    """Build a flight of stairs fitting (sx, sy, sz), centred on XY, base at Z=0."""
    w = max(0.5, float(sx))
    d = max(0.6, float(sy))
    h = max(0.2, float(sz))
    n = int(steps) if int(steps or 0) > 0 else max(3, min(20, int(round(h / 0.18))))
    run = d / n
    rise = h / n
    boxes = []
    for i in range(n):
        sh = rise * (i + 1)
        cy = -d * 0.5 + run * (i + 0.5)
        boxes.append(((w, run * 1.02, sh), (0.0, cy, sh * 0.5), (0, 0, 0)))
    return build_boxes_mesh(name, boxes, "stone", None, "trim")


def make_rail(name, sx, sy, sz, seed=0):
    """Build a railing/fence fitting (sx, sy, sz), centred on XY, base at Z=0."""
    w = max(0.4, float(sx))
    d = max(0.08, float(sy))
    h = max(0.4, float(sz))
    along_x = w >= d
    span = w if along_x else d
    thick = min(0.10, d if along_x else w)
    posts = max(2, min(16, int(round(span / 1.2)) + 1))
    boxes = []
    for i in range(posts):
        t = -span * 0.5 + span * i / max(1, posts - 1)
        loc = (t, 0.0, h * 0.5) if along_x else (0.0, t, h * 0.5)
        boxes.append(((thick, thick, h), loc, (0, 0, 0)))
    for frac in (0.45, 0.92):
        rsize = (span, thick * 0.75, 0.06) if along_x else (thick * 0.75, span, 0.06)
        boxes.append((rsize, (0.0, 0.0, h * frac), (0, 0, 0)))
    return build_boxes_mesh(name, boxes, "wood", None, "trim")


def _is_interior(spec):
    """Interior furniture is not placed in an exterior scene."""
    spec = spec or {}
    cat = str(spec.get("category") or "").lower()
    if cat in ("interior", "furniture", "indoor"):
        return True
    text = str(spec.get("label") or "") + " " + str(spec.get("prim") or "")
    return any(k in text for k in ("室内", "桌", "椅", "床", "柜", "沙发", "地毯"))


def _shape_for_label(label, prim):
    text = str(label or "")
    if any(k in text for k in ("拱", "桥洞", "门洞")):
        return "arch"
    if any(k in text for k in ("岩", "石", "山")):
        return "rock"
    if any(k in text for k in ("树", "林", "灌", "草")):
        return "blob"
    return str(prim or "box")


def mode_integrate(args):
    started = time.time()
    data = read_json(args["manifest"])
    texture_dir = args.get("textures")
    out_dir = args.get("out-dir") or "."
    os.makedirs(out_dir, exist_ok=True)
    reset_scene()
    apply_reference_palette(data.get("palette"))
    objects = data.get("objects") or []
    models = data.get("models") or []
    parts = data.get("parts") or []
    shells = data.get("shells") or ([data["shell"]] if data.get("shell") else [])
    model_ids = {str(m.get("id")) for m in models}
    part_ids = {str(p.get("id")) for p in parts}
    shell_ids = {str(s.get("source_id")) for s in shells if s.get("source_id")}
    missing = []
    placed = []
    frame_solids = []
    terrain = []

    # ---- terrain first: buildings are lifted/grounded against it -----------
    terrain_specs = []
    for seed_index, spec in enumerate(objects):
        kind = terrain_kind(spec.get("label"), spec.get("prim"))
        if not kind:
            continue
        pos = spec.get("pos") or [0, 0, 0]
        size = spec.get("size") or [20, 20, 6]
        try:
            obj = make_terrain("TER_" + safe_name(str(spec.get("id") or "t")),
                               size[0], size[1], size[2], kind,
                               png_seed(str(spec.get("id"))) % 999, 0.0, 40)
            obj.location = (float(pos[0]), float(pos[1]), max(0.0, float(pos[2]) - float(size[2]) * 0.5))
            obj.rotation_euler = (0.0, 0.0, math.radians(_angle_deg(spec.get("rot"))[2]))
            _set_tag(obj, spec.get("id"), spec.get("label"), "terrain")
            placed.append(obj)
            terrain.append(obj)
            terrain_specs.append(spec)
        except Exception as exc:  # noqa: BLE001
            missing.append({"id": spec.get("id"), "label": spec.get("label"), "why": str(exc)[:120]})

    # ---- parametric shells / hero replacement ------------------------------
    hero_path = str(data.get("hero") or "")
    hero_label = str(data.get("hero_label") or "主体建筑")
    use_hero = (bool(hero_path) and bool(data.get("hero_replace_shell", True))
                and os.path.isfile(hero_path))
    dominant_idx = 0
    if shells:
        dominant_idx = max(range(len(shells)),
                           key=lambda i: float(shells[i].get("width") or 0) * float(shells[i].get("depth") or 0))
    for index, shell in enumerate(shells):
        if use_hero and index == dominant_idx:
            try:
                obj = import_mesh_any(hero_path, "SF_HERO_%d" % index, weld=False)
                storeys_h = [max(1.8, float(h)) for h in (shell.get("storeys") or [3.0])]
                # TRELLIS.2 exports the cabin in its own proportions (here
                # 5.17 x 6.0 x 3.35 m).  A per-axis "contain" fit is pinned by
                # the depth axis at factor 1.0, leaving the hero ~25% narrower
                # and ~40% shorter than the planned shell it replaces.  A
                # uniform fill keeps the baked mesh's proportions (and its
                # normal/AO maps) intact while restoring the intended mass.
                fill = max(0.5, min(2.0, float(data.get("hero_fill") or 1.0)))
                h = sum(storeys_h) + float(shell.get("roof_rise") or 1.2)
                target = [float(shell.get("width") or 8.0) * fill,
                          float(shell.get("depth") or 6.0) * fill, h * fill]
                normalise_to_size(obj, target)
                obj["sf_pbr"] = True
                obj["sf_preserve_mesh"] = True
                place(obj, [float(shell.get("cx") or 0.0), float(shell.get("cy") or 0.0),
                            float(shell.get("base_z") or 0.0)], (0, 0, 0))
                obj.name = safe_name("SF_HERO_%d" % index)
                _set_tag(obj, str(shell.get("source_id") or ""), hero_label, "model")
                placed.append(obj)
                frame_solids.append(obj)
                print("hero shell replaced:", hero_path)
                continue
            except Exception as exc:  # noqa: BLE001 - shell fallback must stay
                print("hero failed, falling back to shell:", exc)
        try:
            made = build_shell(shell, texture_dir, index)
            for obj in made:
                if obj.get("sf_role") == "shell":
                    _set_tag(obj, None, "墙体与楼板", "shell")
                elif obj.get("sf_role") == "roof":
                    _set_tag(obj, None, "坡屋顶", "roof")
                elif obj.get("sf_role") == "glazing":
                    _set_tag(obj, None, "窗玻璃", "glazing")
                else:
                    _set_tag(obj, None, "建筑线脚", "trim")
            placed += made
            frame_solids += made
        except Exception as exc:  # noqa: BLE001
            missing.append({"id": "shell%d" % index, "label": "外壳", "why": str(exc)[:200]})

    # ---- real models -------------------------------------------------------
    for item in models:
        try:
            path = str(item.get("file") or "")
            if not os.path.isfile(path):
                raise RuntimeError("file missing")
            obj = import_mesh_any(path, "SF_" + str(item.get("id")),
                                  weld=not bool(item.get("preserve")))
            if item.get("preserve"):
                obj["sf_preserve_mesh"] = True
            sz = item.get("size") or [1, 1, 1]
            normalise_to_size(obj, sz)
            if not obj.data.materials:
                obj.data.materials.append(make_material(str(item.get("material") or "stone"), texture_dir))
            # normalise_to_size places feet at local z=0 while pos[2] is centre
            mpos = list(item.get("pos") or [0, 0, 0])
            while len(mpos) < 3:
                mpos.append(0.0)
            mpos[2] = max(0.0, float(mpos[2]) - float(sz[2]) * 0.5)
            place(obj, mpos, _angle_deg(item.get("rot")))
            obj.name = safe_name("SF_" + str(item.get("id")))
            _set_tag(obj, item.get("id"), item.get("label"), "model")
            placed.append(obj)
            frame_solids.append(obj)
        except Exception as exc:  # noqa: BLE001
            missing.append({"id": item.get("id"), "label": item.get("label"), "why": str(exc)[:160]})

    # ---- parts -------------------------------------------------------------
    for item in parts:
        try:
            # A finished catalog mesh beats the step-4 procedural part whenever
            # the label matched; weld=False keeps its baked PBR UV seams intact.
            catalog_path = str(item.get("catalog_model") or "")
            from_catalog = bool(catalog_path) and os.path.isfile(catalog_path)
            path = catalog_path if from_catalog else str(item.get("file") or "")
            if not os.path.isfile(path):
                raise RuntimeError("file missing")
            obj = import_mesh_any(path, "PRT_" + safe_name(str(item.get("id"))),
                                  weld=not from_catalog)
            normalise_to_size(obj, item.get("size") or [0.6, 0.6, 0.6])
            extra = float(item.get("scale") or 1.0)
            if abs(extra - 1.0) > 1e-3:
                obj.scale = (extra, extra, extra)
                bpy.ops.object.select_all(action="DESELECT")
                obj.select_set(True)
                bpy.context.view_layer.objects.active = obj
                bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
            if not obj.data.materials:
                obj.data.materials.append(make_material(str(item.get("material") or "stone"), texture_dir))
            place(obj, item.get("pos") or [0, 0, 0], _angle_deg(item.get("rot")))
            obj.name = safe_name("PRT_%s_%s" % (item.get("id"), item.get("name") or "part"))
            _set_tag(obj, item.get("id"), item.get("name"), "part")
            placed.append(obj)
        except Exception as exc:  # noqa: BLE001
            missing.append({"id": item.get("id"), "label": item.get("name"), "why": str(exc)[:160]})

    # ---- procedural objects the shell/models do not cover ------------------
    for spec in objects:
        ident = str(spec.get("id") or "")
        label = str(spec.get("label") or "")
        if terrain_kind(label, spec.get("prim")):
            continue
        sp_sz = spec.get("size") or [1, 1, 1]
        is_flat_plane = str(spec.get("prim")) == "plane" and float(sp_sz[2] if len(sp_sz) > 2 else 0.1) <= 0.5
        if surface_kind(label) or is_flat_plane:
            continue
        if ident in model_ids or ident in part_ids or ident in shell_ids:
            continue
        pos = spec.get("pos") or [0, 0, 0]
        if _shell_provides(label, float(pos[0]), float(pos[1]), shells, 0.6, ident):
            continue
        try:
            name = "PRP_%s_%s" % (ident, safe_name(label or "obj", maxlen=20))
            catalog_path = str(spec.get("prototype") or "")
            if scatter is not None and scatter.is_aggregate(spec):
                obj = build_scatter_object(name, spec, shells)
            elif catalog_path and os.path.isfile(catalog_path):
                try:
                    obj = import_mesh_any(catalog_path, name, weld=False)
                    normalise_to_size(obj, spec.get("size") or [1, 1, 1])
                    obj["sf_catalog"] = str(spec.get("catalog_id") or "")
                except Exception as exc:  # noqa: BLE001 - never drop the prop
                    print("catalog asset failed, using primitive:", exc)
                    obj = primitive(name, str(spec.get("prim") or "box"),
                                    spec.get("size") or [1, 1, 1],
                                    png_seed(ident + label) % 997)
            else:
                obj = primitive(name, str(spec.get("prim") or "box"),
                                spec.get("size") or [1, 1, 1],
                                png_seed(ident + label) % 997)
            if obj is None or len(obj.data.vertices) == 0:
                if obj is not None:
                    try:
                        bpy.data.objects.remove(obj, do_unlink=True)
                    except Exception:
                        pass
                continue
            obj.name = name
            # species-library instances already carry baked PBR; overwriting
            # their materials with a flat procedural colour would undo the whole
            # point of prebuilding them
            # species-library groves and catalog meshes already carry baked PBR;
            # overwriting them with a flat procedural colour would undo the
            # whole point of prebuilding them. sf_pbr is the worker-agnostic
            # marker: the sf_blender overlay joins library instances into a new
            # object, and bpy's join() drops ID properties from the active part,
            # so sf_scatter alone cannot be trusted here.
            library_pbr = (bool(obj.get("sf_pbr"))
                           or int(dict(obj.get("sf_scatter") or {}).get("library") or 0)
                           or bool(obj.get("sf_catalog")))
            if not library_pbr:
                obj.data.materials.clear()
                obj.data.materials.append(make_material(str(spec.get("material") or "stone"), texture_dir))
            # procedural primitives build upward from z=0 (trees, rocks), while
            # the plan's pos is the object's centre: setting location=pos lifted
            # every grove half its height into the air. Centre the bounds instead.
            bpy.context.view_layer.update()
            zs = [(obj.matrix_world @ Vector(c)).z for c in obj.bound_box]
            library_grove = (bool(obj.get("sf_pbr"))
                             or int(dict(obj.get("sf_scatter") or {}).get("library") or 0) > 0)
            if library_grove:
                # The worker already grounds each library instance at z=0, so
                # pos.z (a primitive centre height) would lift the whole grove
                # ~15 m and its base disc would read as a floating "UFO" in the
                # side views. Re-seat it into the hero-centred camera frame too.
                gx, gy = _grove_xy(pos, shells)
                obj.location = (gx, gy, 0.0)
                bpy.context.view_layer.update()
                # TRELLIS.2 trees are authored at up to 17 m and a 6-copy fir
                # cluster spans 16 m; once pulled next to a 7 m cabin that
                # fills the whole frame. Cap the grove to the hero's scale.
                cap = _shell_span(shells) * 0.85
                cur = max(float(obj.dimensions.x), float(obj.dimensions.y),
                          float(obj.dimensions.z), 1e-4)
                if cur > cap:
                    k = cap / cur
                    obj.scale = tuple(float(s) * k for s in obj.scale)
                    bpy.context.view_layer.update()
                zs = [(obj.matrix_world @ Vector(c)).z for c in obj.bound_box]
                obj.location = (gx, gy, float(obj.location.z) - min(zs))
            else:
                obj.location = (float(pos[0]), float(pos[1]),
                                float(pos[2]) - (min(zs) + max(zs)) / 2.0)
            obj.rotation_euler = (0.0, 0.0, math.radians(_angle_deg(spec.get("rot"))[2]))
            _set_tag(obj, ident, label, "prop")
            placed.append(obj)
            if not _is_interior(spec):
                frame_solids.append(obj)
        except Exception as exc:  # noqa: BLE001
            missing.append({"id": ident, "label": label, "why": str(exc)[:120]})

    # ---- surfaces ----------------------------------------------------------
    for spec in objects:
        label = str(spec.get("label") or "")
        kind = surface_kind(label)
        sp_sz = spec.get("size") or [10, 10, 0.1]
        is_flat_plane = str(spec.get("prim")) == "plane" and float(sp_sz[2] if len(sp_sz) > 2 else 0.1) <= 0.5
        if not kind and not is_flat_plane:
            continue
        if str(spec.get("id")) in shell_ids:
            continue
        pos = spec.get("pos") or [0, 0, 0]
        if _inside_shell(float(pos[0]), float(pos[1]), shells, -0.5) and kind != "water":
            continue
        try:
            size = spec.get("size") or [10, 10, 0.1]
            name = "SUR_%s_%s" % (spec.get("id"), safe_name(kind or "paving", maxlen=12))
            obj = make_surface(name, size[0], size[1], kind or "paving", texture_dir,
                               float(pos[2] or 0.0), _angle_deg(spec.get("rot"))[2],
                               (float(pos[0]), float(pos[1])), terrain, 8)
            _set_tag(obj, spec.get("id"), label, "surface")
            placed.append(obj)
        except Exception as exc:  # noqa: BLE001
            missing.append({"id": spec.get("id"), "label": label, "why": str(exc)[:120]})

    # ---- ground and dressing ----------------------------------------------
    ground_cfg = data.get("ground") or {}
    # the scatter extends well past a 50 m plot; a small ground leaves the far
    # treeline floating against the sky. The delivery footprint is unchanged.
    visual_ground = dict(ground_cfg)
    visual_ground["width"] = max(150.0, float(ground_cfg.get("width") or 0.0))
    visual_ground["depth"] = max(150.0, float(ground_cfg.get("depth") or 0.0))
    make_ground(visual_ground, texture_dir, ground_cfg.get("material"))
    if not data.get("skip_dressing"):
        try:
            if data.get("skip_street_furniture"):
                os.environ["SF_SKIP_STREET_FURNITURE"] = "1"
            else:
                os.environ.pop("SF_SKIP_STREET_FURNITURE", None)
            dress = scatter_dressing(shells, texture_dir, 11)
            merged_dress = _merge_dressing(dress, texture_dir)
            if merged_dress is not None:
                placed.append(merged_dress)
        except Exception as exc:  # noqa: BLE001
            print("dressing failed:", exc)

    placed = merge_shell_groups(placed, texture_dir)
    prepare_meshes(1.0, print)

    # ---- camera, lights, renders ------------------------------------------
    lo, hi = _frame_bounds(shells, frame_solids)
    make_camera_and_lights((lo, hi), data.get("camera") or {}, fov=52, mode="integrate")
    render_path = args.get("render") or os.path.join(out_dir, "integrate.jpg")
    setup_render(render_path, 1920, 1080, "integrate", "EEVEE")
    render_to(render_path)
    views = [render_path]

    cam = bpy.context.scene.camera
    if cam is not None and shells:
        main = max(shells, key=lambda s: float(s.get("width") or 0) * float(s.get("depth") or 0))
        cx = float(main.get("cx") or 0.0)
        cy = float(main.get("cy") or 0.0)
        w = float(main.get("width") or 6.0)
        d = float(main.get("depth") or 6.0)
        height = sum(float(v) for v in (main.get("storeys") or [3.0]))
        street = os.path.join(out_dir, "integrate_street.jpg")
        cam.location = (cx + w * 0.35, cy + d / 2 + 18.0, 1.65)
        cam.data.angle = math.radians(68.0)
        target = Vector((cx, cy - d * 0.15, max(1.6, height * 0.40)))
        cam.rotation_euler = (target - Vector(cam.location)).to_track_quat("-Z", "Y").to_euler()
        setup_render(street, 1920, 1080, "integrate", "EEVEE")
        render_to(street)
        views.append(street)

        view1 = os.path.join(out_dir, "integrate_view1.jpg")
        span = max(w, d)
        cam.location = (cx - span * 2.4, cy - span * 1.9, max(3.2, height * 1.35))
        cam.data.angle = math.radians(58.0)
        target = Vector((cx, cy, max(1.8, height * 0.42)))
        cam.rotation_euler = (target - Vector(cam.location)).to_track_quat("-Z", "Y").to_euler()
        setup_render(view1, 1920, 1080, "integrate", "EEVEE")
        render_to(view1)
        views.append(view1)

    # ---- export -----------------------------------------------------------
    blend_path = args.get("blend") or os.path.join(out_dir, "scene.blend")
    save_blend(blend_path)
    glb_path = args.get("glb") or os.path.join(out_dir, "scene.glb")
    fbx_path = args.get("fbx") or os.path.join(out_dir, "scene.fbx")
    meshes = [o for o in bpy.context.scene.objects if o.type == "MESH"]
    export_glb(glb_path, meshes)
    export_fbx(fbx_path, meshes)

    mesh_dir = os.path.join(out_dir, "meshes")
    os.makedirs(mesh_dir, exist_ok=True)
    records = []
    terrain_paths = []
    for obj in meshes:
        if obj.get("sf_manifest") is False or len(obj.data.vertices) == 0:
            continue
        record = _record(obj, "")
        fname = safe_name(obj.name) + ".fbx"
        target = os.path.join(mesh_dir, fname)
        try:
            export_fbx(target, [obj])
            record["fbx"] = os.path.abspath(target)
        except Exception as exc:  # noqa: BLE001
            record["fbx"] = ""
            print("per-object fbx failed:", obj.name, exc)
        if record["kind"] == "terrain":
            terrain_paths.append(record["fbx"])
        records.append(record)

    manifest_out = args.get("manifest-out") or os.path.join(out_dir, "integrated_manifest.json")
    write_json(manifest_out, {
        "blend": os.path.abspath(blend_path),
        "glb": os.path.abspath(glb_path),
        "fbx": os.path.abspath(fbx_path),
        "views": views,
        "objects": records,
        "missing": missing,
        "camera": data.get("camera") or {},
        "ground": ground_cfg,
    })
    return {
        "object_count": len(records),
        "views": views,
        "terrain": terrain_paths,
        "missing": missing,
        "seconds": round(time.time() - started, 1),
        "mesh_dir": mesh_dir,
    }


def mode_rerender(args):
    """Fast look-dev polish pass on an existing .blend without rebuilding meshes.

    Opens ``args['blend']``, applies optional camera / lighting / exposure /
    sky overrides from ``args['patch']`` (JSON), renders a fresh preview JPG
    (plus optional extra views), and saves the updated .blend if requested.
    """
    started = time.time()
    blend_path = str(args.get("blend") or "")
    if not blend_path or not os.path.isfile(blend_path):
        raise RuntimeError("scene.blend 不存在：" + blend_path)
    bpy.ops.wm.open_mainfile(filepath=blend_path)
    patch = read_json(args["patch"]) if args.get("patch") and os.path.isfile(args["patch"]) else {}
    scene = bpy.context.scene
    cam = scene.camera
    cam_cfg = patch.get("camera") or {}
    if cam is not None and cam_cfg:
        pos = cam_cfg.get("position")
        look = cam_cfg.get("look_at")
        if isinstance(pos, (list, tuple)) and len(pos) >= 3:
            cam.location = (float(pos[0]), float(pos[1]), float(pos[2]))
        if isinstance(look, (list, tuple)) and len(look) >= 3:
            target = Vector((float(look[0]), float(look[1]), float(look[2])))
            cam.rotation_euler = (target - Vector(cam.location)).to_track_quat("-Z", "Y").to_euler()
        if cam_cfg.get("fov") is not None:
            cam.data.lens_unit = "FOV"
            cam.data.angle = math.radians(max(18.0, min(110.0, float(cam_cfg["fov"]))))
    # Optional sun/exposure/sky tweaks
    if patch.get("exposure") is not None:
        try:
            scene.view_settings.exposure = float(patch["exposure"])
        except Exception:
            pass
    sun_energy = patch.get("sun_energy")
    sun_rot = patch.get("sun_rotation_deg")
    if sun_energy is not None or sun_rot is not None:
        for obj in bpy.data.objects:
            if obj.type == "LIGHT" and obj.data.type == "SUN":
                if sun_energy is not None:
                    obj.data.energy = float(sun_energy)
                if isinstance(sun_rot, (list, tuple)) and len(sun_rot) >= 3:
                    obj.rotation_euler = tuple(math.radians(float(v)) for v in sun_rot[:3])
    if patch.get("save_blend"):
        save_blend(blend_path)
    render_path = str(args.get("render") or os.path.join(os.path.dirname(blend_path), "rerender.jpg"))
    width = int(patch.get("width") or 1280)
    height = int(patch.get("height") or 720)
    setup_render(render_path, width, height, "integrate", "EEVEE")
    if patch.get("exposure") is not None:
        try:
            scene.view_settings.exposure = float(patch["exposure"])
        except Exception:
            pass
    render_to(render_path)
    return {
        "preview": render_path,
        "blend": blend_path,
        "width": width,
        "height": height,
        "seconds": round(time.time() - started, 1),
    }


def _smart_uv_unwrap(obj):
    """Smart UV projection for arbitrary bare/sculpted meshes."""
    if obj is None or obj.type != "MESH":
        return False
    try:
        if not obj.data.uv_layers:
            obj.data.uv_layers.new(name="UVMap")
        bpy.ops.object.select_all(action="DESELECT")
        bpy.context.view_layer.objects.active = obj
        obj.select_set(True)
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_all(action="SELECT")
        bpy.ops.uv.smart_project(angle_limit=math.radians(66.0), island_margin=0.02)
        bpy.ops.object.mode_set(mode="OBJECT")
        obj.select_set(False)
        return True
    except Exception as exc:  # noqa: BLE001
        print("smart uv failed:", obj.name, exc)
        try:
            bpy.ops.object.mode_set(mode="OBJECT")
        except Exception:
            pass
        return ensure_metric_uv(obj)


def _make_custom_retexture_material(kind: str, spec: dict, texture_dir=None):
    """Build a standalone PBR material supporting preset, custom PBR folder, or explicit map files."""
    mat = bpy.data.materials.new(name=f"SF_retex_{kind}")
    mat.use_nodes = True
    nodes = mat.node_tree.nodes
    links = mat.node_tree.links
    bsdf = nodes.get("Principled BSDF")
    if bsdf is None:
        bsdf = nodes.new("ShaderNodeBsdfPrincipled")
        out = nodes.get("Material Output") or nodes.new("Material Output")
        links.new(bsdf.outputs[0], out.inputs[0])

    rgb = MATERIAL_RGB.get(kind, MATERIAL_RGB["stone"])
    raw_tint = spec.get("tint")
    if isinstance(raw_tint, str) and raw_tint.strip():
        rgb = _hex_rgb_unit(raw_tint, rgb)
    elif isinstance(raw_tint, (list, tuple)) and len(raw_tint) >= 3:
        vals = [float(v) for v in raw_tint[:3]]
        rgb = tuple(v / 255.0 if max(vals) > 1.0 else v for v in vals)
    rough = float(spec.get("roughness") if spec.get("roughness") is not None else MATERIAL_ROUGH.get(kind, 0.72))
    metallic = float(spec.get("metallic") if spec.get("metallic") is not None else MATERIAL_METALLIC.get(kind, 0.0))

    if kind in ("water", "glass", "emissive", "shadow"):
        return make_material(kind, texture_dir, name_prefix="SF_retex", role="trim")

    bsdf.inputs["Base Color"].default_value = (*rgb, 1.0)
    bsdf.inputs["Roughness"].default_value = rough
    _set_bsdf_input(bsdf, ("Metallic",), metallic)
    if kind in MATERIAL_COAT:
        _set_bsdf_input(bsdf, ("Coat Weight", "Clearcoat"), MATERIAL_COAT[kind])
        _set_bsdf_input(bsdf, ("Coat Roughness", "Clearcoat Roughness"), 0.14)
    if kind == "fabric":
        _set_bsdf_input(bsdf, ("Sheen Weight", "Sheen"), 0.45)

    uv_scale = spec.get("uv_scale")
    tint_strength = spec.get("tint_strength")
    albedo_p = str(spec.get("albedo") or "").strip()
    normal_p = str(spec.get("normal") or "").strip()
    rough_p = str(spec.get("roughness_map") or spec.get("rough_map") or "").strip()
    pbr_dir = str(spec.get("pbr_dir") or "").strip() or None

    wired = False
    if albedo_p and os.path.isfile(albedo_p):
        coord = nodes.new("ShaderNodeTexCoord")
        mapping = nodes.new("ShaderNodeMapping")
        sc = float(uv_scale) if (uv_scale is not None and float(uv_scale) > 0) else 1.0
        mapping.inputs["Scale"].default_value = (sc, sc, sc)
        links.new(coord.outputs["UV"], mapping.inputs["Vector"])
        tex = nodes.new("ShaderNodeTexImage")
        tex.image = bpy.data.images.load(albedo_p, check_existing=True)
        links.new(mapping.outputs["Vector"], tex.inputs["Vector"])
        if raw_tint:
            mix = nodes.new("ShaderNodeMixRGB")
            mix.blend_type = "MULTIPLY"
            mix.inputs["Fac"].default_value = float(0.45 if tint_strength is None else tint_strength)
            mix.inputs["Color2"].default_value = (*rgb, 1.0)
            links.new(tex.outputs["Color"], mix.inputs["Color1"])
            links.new(mix.outputs["Color"], bsdf.inputs["Base Color"])
        else:
            links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
        if rough_p and os.path.isfile(rough_p):
            rtex = nodes.new("ShaderNodeTexImage")
            rtex.image = bpy.data.images.load(rough_p, check_existing=True)
            rtex.image.colorspace_settings.name = "Non-Color"
            links.new(mapping.outputs["Vector"], rtex.inputs["Vector"])
            links.new(rtex.outputs["Color"], bsdf.inputs["Roughness"])
        if normal_p and os.path.isfile(normal_p):
            ntex = nodes.new("ShaderNodeTexImage")
            ntex.image = bpy.data.images.load(normal_p, check_existing=True)
            ntex.image.colorspace_settings.name = "Non-Color"
            links.new(mapping.outputs["Vector"], ntex.inputs["Vector"])
            nmap = nodes.new("ShaderNodeNormalMap")
            links.new(ntex.outputs["Color"], nmap.inputs["Color"])
            links.new(nmap.outputs["Normal"], bsdf.inputs["Normal"])
        wired = True
    else:
        use_tint = rgb if (raw_tint is not None or not pbr_dir) else None
        wired = apply_pbr(mat, kind, tint=use_tint, custom_dir=pbr_dir,
                          uv_scale=uv_scale, tint_strength=tint_strength)
        if not wired:
            img = load_texture(texture_dir, kind)
            if img is not None:
                tex = nodes.new("ShaderNodeTexImage")
                tex.image = img
                links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
                bump = nodes.new("ShaderNodeBump")
                bump.inputs["Strength"].default_value = 0.22
                links.new(tex.outputs["Color"], bump.inputs["Height"])
                links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])
                wired = True
            else:
                add_surface_detail(mat, kind, rough)

    mat.diffuse_color = (*rgb, 1.0)
    if float(spec.get("wear", 0.75)) > 0.02:
        _add_vertex_wear(mat)
    return mat


def mode_retexture(args):
    """Apply clean UVs + CC0/custom PBR textures + AO wear to any bare mesh with 0 GPU."""
    started = time.time()
    spec = read_json(args["spec"])
    src = str(spec.get("src") or args.get("raw") or "")
    if not src or not os.path.isfile(src):
        raise RuntimeError("待贴图网格不存在：" + src)
    oid = str(spec.get("id") or os.path.splitext(os.path.basename(src))[0] or "retextured")
    kind = str(spec.get("material") or "stone").strip().lower()
    uv_mode = str(spec.get("uv_mode") or "metric").strip().lower()
    wear = max(0.0, min(1.0, float(spec.get("wear", 0.75))))
    texture_dir = args.get("textures")

    reset_scene()
    obj = import_mesh_any(src, "SF_" + safe_name(oid), weld=False)
    _shade_smooth(obj)
    if spec.get("target_size"):
        normalise_to_size(obj, spec["target_size"])
    if not spec.get("keep_position"):
        lo, hi = scene_bounds([obj])
        obj.location -= Vector(((lo.x + hi.x) / 2, (lo.y + hi.y) / 2, lo.z))
        bpy.ops.object.select_all(action="DESELECT")
        obj.select_set(True)
        bpy.context.view_layer.objects.active = obj
        bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)

    # Generate clean UV coordinates unless caller preserves existing UVs
    if uv_mode == "smart":
        _smart_uv_unwrap(obj)
    elif uv_mode == "keep":
        if not obj.data.uv_layers:
            ensure_metric_uv(obj)
    else:
        ensure_metric_uv(obj)

    mat = _make_custom_retexture_material(kind, spec, texture_dir=texture_dir)
    assign_material(obj, mat)
    if wear > 0.02 and kind not in ("glass", "water", "emissive", "shadow"):
        apply_aging(obj, wear)

    # Pack images so the exported .glb is 100% self-contained
    try:
        bpy.ops.file.pack_all()
    except Exception:
        pass

    obj["sf_id"] = oid
    obj["sf_label"] = spec.get("label") or oid
    obj["sf_pbr"] = True

    preview = None
    if args.get("preview"):
        lo, hi = scene_bounds([obj])
        scale = max((hi - lo).length, 1e-4)
        center = (lo + hi) * 0.5
        half = (hi - lo) / (2 * scale)
        direction = Vector((1.15, -2.0, 0.92)).normalized()
        hfov = math.radians(42)
        vfov = 2 * math.atan(math.tan(hfov / 2) * 540 / 720)
        distance = scale * _fit_distance(Vector((0, 0, 0)), direction, 0.5,
                                         hfov, vfov, -half, half, 0.8)
        make_camera_and_lights((lo, hi), {"position": center + direction * distance,
                                          "look_at": center, "lock": True}, fov=42, mode="model")
        bpy.context.scene.camera.data.clip_start = min(0.05, scale * 0.01)
        setup_render(args["preview"], 720, 540, "model", "EEVEE")
        render_to(args["preview"])
        preview = args["preview"]

    out_dir = args.get("out-dir") or os.path.dirname(src) or "."
    os.makedirs(out_dir, exist_ok=True)
    out_name = safe_name(spec.get("out_name") or oid)
    glb = os.path.join(out_dir, out_name + ".glb")
    export_glb(glb, [obj])
    fbx = ""
    if args.get("fbx") or spec.get("export_fbx"):
        fbx = os.path.join(out_dir, out_name + ".fbx")
        export_fbx(fbx, [obj])
    dims = [round(float(v), 3) for v in obj.dimensions]
    return {
        "mode": "retexture",
        "id": oid,
        "material": kind,
        "uv_mode": uv_mode,
        "glb": glb,
        "fbx": fbx,
        "preview": preview,
        "faces": len(obj.data.polygons),
        "verts": len(obj.data.vertices),
        "dims": dims,
        "textured": _has_image_texture(obj),
        "seconds": round(time.time() - started, 2),
    }


def main():
    args = parse_args()
    mode = str(args.get("mode") or "blockout")
    modes = {"blockout": mode_blockout, "model": mode_single,
             "part": mode_single, "integrate": mode_integrate,
             "rerender": mode_rerender, "retexture": mode_retexture}
    fn = modes.get(mode)
    if fn is None:
        report({"ok": False, "mode": mode, "error": "unknown mode: " + mode})
        return
    try:
        result = fn(args) or {}
    except Exception:
        report({"ok": False, "mode": mode, "error": str(sys.exc_info()[1]),
                "trace": traceback.format_exc()[-4000:]})
        return
    payload = {"ok": True, "mode": mode}
    payload.update(result or {})
    report(payload)


if __name__ == "__main__":
    main()






