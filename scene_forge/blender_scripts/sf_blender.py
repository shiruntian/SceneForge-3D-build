"""SceneForge Blender worker (source entry point).

The 2024 source-loss incident left this worker running from recovered bytecode.
Round 16 rebuilt the missing functions as `sf_core.py`; this file imports that
source namespace and layers the later improvements on top (species scatter,
street furniture, material grading, cinematic finish). No .pyc is loaded.
"""
import math
import os
import random
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
for _path in (_ROOT, _HERE):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from scene_forge import scatter  # noqa: E402

import sf_core  # noqa: E402

# ---- adopt the recovered implementation -----------------------------------
_NAMESPACE = {k: v for k, v in vars(sf_core).items() if not k.startswith("__")}
globals().update(_NAMESPACE)

# a true black material for shadow gaps and window cavities: the existing
# "metal" is a light grey and disappears against a roof at noon
_MAT_RGB = globals().get("MATERIAL_RGB")
if isinstance(_MAT_RGB, dict):
    _MAT_RGB.setdefault("shadow", (0.024, 0.016, 0.011))
_MAT_ROUGH = globals().get("MATERIAL_ROUGH")
if isinstance(_MAT_ROUGH, dict):
    _MAT_ROUGH.setdefault("shadow", 0.92)

_FALLBACK_PRIMITIVE = globals()["primitive"]
_FALLBACK_BUILD_SINGLE = globals()["build_single_mesh"]

# ---- vegetation -----------------------------------------------------------
# Several species instead of one cone: a grove where every tree is the same
# silhouette reads as a texture, not as a forest.
SPECIES_TREE = ("cedar", "fir", "pine", "broadleaf")
SPECIES_ROCK = ("boulder", "slab", "pebble")


def tree_species(label: str, seed: int) -> str:
    text = str(label or "")
    if "雪松" in text or "杉" in text:
        return "cedar"
    if "松" in text:
        return "pine"
    if "阔叶" in text or "梧桐" in text or "樱" in text:
        return "broadleaf"
    if "灌" in text or "矮" in text:
        return "shrub"
    return SPECIES_TREE[seed % len(SPECIES_TREE)]


def _join_parts(parts, name):
    if not parts:
        return None
    bpy.ops.object.select_all(action="DESELECT")
    for part in parts:
        part.select_set(True)
    bpy.context.view_layer.objects.active = parts[0]
    bpy.ops.object.join()
    obj = bpy.context.view_layer.objects.active
    obj.name = name
    return obj


def make_conifer(name, radius, height, seed=0, species="cedar"):
    """A conifer built from a trunk plus stacked cone tiers."""
    rng = random.Random((seed or 3) * 13 + 5)
    height = max(1.2, float(height))
    radius = max(0.18, float(radius))
    narrow = species == "cedar"
    parts = []
    trunk_h = height * (0.20 if narrow else 0.28)
    bpy.ops.mesh.primitive_cylinder_add(vertices=8, radius=radius * 0.28, depth=trunk_h,
                                        location=(0, 0, trunk_h * 0.5))
    trunk = bpy.context.active_object
    trunk.name = name + "_t"
    parts.append(trunk)
    tiers = 5 if narrow else 3
    width = 1.0 if narrow else 1.25
    for i in range(tiers):
        frac = i / float(max(tiers - 1, 1))
        base_z = trunk_h * (0.55 + 0.45 * frac) + (height - trunk_h) * (0.72 if narrow else 0.55) * frac
        tier_r = radius * width * (1.0 - (0.17 if narrow else 0.22) * i) * rng.uniform(0.92, 1.08)
        tier_h = (height - trunk_h) * ((0.46 if narrow else 0.55) - 0.04 * i)
        bpy.ops.mesh.primitive_cone_add(vertices=12, radius1=tier_r, radius2=0.0, depth=tier_h,
                                        location=(rng.uniform(-0.06, 0.06) * radius,
                                                  rng.uniform(-0.06, 0.06) * radius,
                                                  base_z + tier_h * 0.5))
        cone = bpy.context.active_object
        cone.name = "%s_c%d" % (name, i)
        parts.append(cone)
    return _join_parts(parts, name)


def make_broadleaf(name, radius, height, seed=0):
    """A rounded crown: trunk plus overlapping blobs (reads as a deciduous tree)."""
    rng = random.Random((seed or 3) * 29 + 11)
    height = max(1.2, float(height))
    radius = max(0.25, float(radius))
    parts = []
    trunk_h = height * 0.42
    bpy.ops.mesh.primitive_cylinder_add(vertices=8, radius=radius * 0.22, depth=trunk_h,
                                        location=(0, 0, trunk_h * 0.5))
    trunk = bpy.context.active_object
    trunk.name = name + "_t"
    parts.append(trunk)
    blobs = 3
    for i in range(blobs):
        cz = trunk_h * 0.85 + (height - trunk_h) * (0.18 + 0.62 * i / max(blobs - 1, 1))
        br = radius * (1.0 - 0.16 * i) * rng.uniform(0.88, 1.12)
        bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=2, radius=br,
                                              location=(rng.uniform(-radius * 0.35, radius * 0.35),
                                                        rng.uniform(-radius * 0.35, radius * 0.35), cz))
        crown = bpy.context.active_object
        crown.name = "%s_b%d" % (name, i)
        crown.scale = (1.0, 1.0, rng.uniform(0.72, 0.95))
        bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
        for v in crown.data.vertices:
            v.co *= rng.uniform(0.9, 1.1)
        parts.append(crown)
    return _join_parts(parts, name)


def make_shrub(name, radius, height, seed=0):
    rng = random.Random((seed or 7) * 31 + 3)
    radius = max(0.2, float(radius))
    height = max(0.4, float(height))
    parts = []
    for i in range(3):
        br = radius * rng.uniform(0.55, 0.95)
        bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=2, radius=br,
                                              location=(rng.uniform(-radius, radius),
                                                        rng.uniform(-radius, radius),
                                                        height * rng.uniform(0.35, 0.75)))
        blob = bpy.context.active_object
        blob.name = "%s_s%d" % (name, i)
        blob.scale = (1.0, 1.0, rng.uniform(0.6, 0.9))
        bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
        parts.append(blob)
    return _join_parts(parts, name)


def make_boulder(name, radius, height, seed=0, species="boulder"):
    rng = random.Random((seed or 3) * 37 + 7)
    bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=2, radius=1.0, location=(0, 0, 0))
    obj = bpy.context.active_object
    obj.name = name
    flat = 0.45 if species == "slab" else (0.75 if species == "pebble" else 1.0)
    obj.scale = (radius, radius * rng.uniform(0.75, 1.0), height * flat)
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    for v in bm.verts:
        v.co *= rng.uniform(0.76, 1.16)
        v.co.z = max(v.co.z, -height * 0.5)
    bm.to_mesh(obj.data)
    bm.free()
    bpy.ops.object.shade_flat()
    return obj


def build_instance(name, item, species, seed):
    """One plant or rock, placed at the plan's coordinates (relative to origin)."""
    kind = item.get("kind")
    if kind == "rock" or species in SPECIES_ROCK:
        obj = make_boulder(name, item["r"], item["h"], seed, species if species in SPECIES_ROCK else "boulder")
        obj.location = (item["x"], item["y"], item["h"] * 0.42)
    elif species == "shrub":
        obj = make_shrub(name, item["r"], item["h"], seed)
        obj.location = (item["x"], item["y"], 0.0)
    elif species == "broadleaf":
        obj = make_broadleaf(name, item["r"], item["h"], seed)
        obj.location = (item["x"], item["y"], 0.0)
    else:
        obj = make_conifer(name, item["r"], item["h"], seed, species)
        obj.location = (item["x"], item["y"], 0.0)
    try:
        obj.rotation_euler = (0, 0, math.radians(item.get("rot") or 0.0))
    except Exception:
        pass
    return obj


def _mark_library_pbr(obj, plan, buckets):
    """Flag a grove built from the prebuilt species library.

    mode_integrate() deliberately skips the flat procedural material for meshes
    that already carry baked albedo/normal/AO. Without this tag the join result
    loses it, and every TRELLIS.2 tree renders as a flat green blob.
    """
    obj["sf_pbr"] = True
    obj["sf_scatter"] = {"prototype": plan["prototype"],
                         "count": plan["count"], "library": int(buckets)}
    return obj


def build_scatter_object(name, spec, shells=None):
    """Decompose a grove or a scree field into many individual plants/rocks.

    One blob for "a cedar grove" is the single worst thing image-to-3D produces.
    Instances are cheap, every one keeps its own species, scale and rotation, and
    the count follows the footprint area (see scene_forge/scatter.py).
    """
    # Plan in LOCAL space. mode_integrate() positions the finished grove at
    # spec["pos"] afterwards; feeding the absolute pos into scatter.plan()
    # baked those coordinates into every instance and then shifted the whole
    # join again, pushing library groves out of the camera frame.
    local = dict(spec)
    local["pos"] = [0.0, 0.0, 0.0]
    plan = scatter.plan(local, avoid=[])
    # Filter instances that overlap buildings in world space so trees never
    # spawn inside shells, while keeping the plan itself in local coordinates.
    if shells and plan.get("items"):
        ox = float((spec.get("pos") or [0.0, 0.0, 0.0])[0])
        oy = float((spec.get("pos") or [0.0, 0.0, 0.0])[1])
        kept_items = [
            it for it in plan["items"]
            if not scatter._blocked(ox + float(it["x"]), oy + float(it["y"]), shells)
        ]
        if kept_items:
            plan = {**plan, "items": kept_items, "count": len(kept_items)}
    available = spec.get("prototypes") or {}
    if available:
        merged = _instances_multi(name, plan, available)
        if merged is not None:
            _mark_library_pbr(merged, plan, len(available))
            print("scatter: %s from %d prototype bucket(s), %d instances"
                  % (name, len(available), plan["count"]))
            return merged
    prototype = str(spec.get("prototype") or "")
    if prototype and os.path.isfile(prototype):
        merged = _instances_from_path(name, spec, prototype, plan)
        if merged is not None:
            _mark_library_pbr(merged, plan, 1)
            print("scatter: %s prototype from %s, %d instances"
                  % (name, os.path.basename(prototype), plan["count"]))
            return merged
    seed_base = int(globals().get("png_seed", lambda _t: 7)(str(spec.get("label") or name)))
    parts = []
    for index, item in enumerate(plan["items"]):
        species = item.get("species") or (
            tree_species(spec.get("label"), index + seed_base)
            if item.get("kind") != "rock" else "boulder")
        try:
            parts.append(build_instance("%s_i%d" % (name, index), item, species, seed_base + index))
        except Exception as exc:  # noqa: BLE001
            print("instance failed:", exc)
    if not parts:
        return _FALLBACK_PRIMITIVE(name, spec.get("prim") or "foliage",
                                   spec.get("size") or [2, 2, 4], 5)
    obj = _join_parts(parts, name)
    obj["sf_scatter"] = {"prototype": plan["prototype"], "count": len(parts)}
    print("scatter:", name, plan["prototype"], len(parts), "instances")
    return obj


# the layout entry behind the current PROPP name, so the scatter path can see
# its prototype: the recovered props loop only passes (name, prim, size, seed)
_OBJECT_CACHE = {}


def _remember_objects(manifest: dict):
    _OBJECT_CACHE.clear()
    for obj in (manifest or {}).get("objects") or []:
        _OBJECT_CACHE[str(obj.get("id") or "")] = obj


def _spec_for_prop(name, prim, size):
    ident = str(name)
    if ident.startswith("PROP_"):
        ident = ident[5:]
    ident = ident.split("_", 1)[0]
    obj = _OBJECT_CACHE.get(ident) or {}
    spec = dict(obj)
    spec.setdefault("id", ident)
    spec.setdefault("label", obj.get("label") or name)
    spec["prim"] = prim or obj.get("prim") or "box"
    spec["size"] = list(size or obj.get("size") or [1, 1, 1])
    return spec


def primitive(name, prim, size, detail_seed=0):
    """Scatter-aware replacement for the original primitive builder.

    Only the procedural prop path (names starting with PROP_) is intercepted: the
    shells and every other exact shape keep using the recovered implementation.
    """
    if str(prim or "").lower() in ("foliage", "rock") and str(name).startswith("PROP_"):
        spec = _spec_for_prop(name, prim, size)
        if scatter.is_aggregate(spec):
            return build_scatter_object(name, spec, None)
    return _FALLBACK_PRIMITIVE(name, prim, size, detail_seed)


def build_single_mesh(spec, texture_dir, raw_path=None, use_texture=True):
    """Cloud imports of a grove become instances of the one good model.

    Generating a cedar grove as a single mesh always comes back as a relief; a
    single tree generated in the cloud is worth copying sixty times instead.
    """
    if raw_path and scatter.is_aggregate(spec or {}):
        # an imported grove model is reduced to ONE instance: step 5 scatters it
        # using the project prototype, so replicating here would multiply twice
        try:
            plan = scatter.plan(spec, avoid=[])
            items = plan.get("items") or []
            if items:
                height = max(1.0, float(items[0]["h"]))
                obj = globals()["import_mesh_any"](raw_path, "SF_" + str(spec.get("id") or "proto"))
                if obj is not None:
                    # weld first: a flat-shaded glTF arrives as one island per face
                    bpy.ops.object.select_all(action="DESELECT")
                    obj.select_set(True)
                    bpy.context.view_layer.objects.active = obj
                    try:
                        bpy.ops.object.mode_set(mode="EDIT")
                        bpy.ops.mesh.select_all(action="SELECT")
                        bpy.ops.mesh.remove_doubles(threshold=1e-4)
                        bpy.ops.mesh.normals_make_consistent(inside=False)
                        bpy.ops.object.mode_set(mode="OBJECT")
                    except Exception:
                        pass
                    bpy.context.view_layer.update()
                    factor = height / max(float(obj.dimensions.z), 1e-4)
                    obj.scale = (factor, factor, factor)
                    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
                    bpy.context.view_layer.update()
                    low = min(float(v.co.z) for v in obj.data.vertices) if obj.data.vertices else 0.0
                    obj.location = (0.0, 0.0, -low)
                    obj.name = "SF_" + str(spec.get("id") or "proto")
                    if not obj.data.materials:
                        obj.data.materials.append(make_material(str(spec.get("material") or "foliage"), texture_dir))
                    print("prototype normalised:", obj.name, len(obj.data.polygons), [round(v, 2) for v in obj.dimensions])
                    return obj, "imported"
        except Exception as exc:  # noqa: BLE001
            print("single-instance normalise failed:", exc)
    return _FALLBACK_BUILD_SINGLE(spec, texture_dir, raw_path, use_texture)


def _instances_multi(name, plan, available):
    """Instance a grove with one prototype per species bucket.

    Importing a cedar must not turn every broadleaf into a cedar: each species
    keeps its own prototype, and items without one fall back to any bucket.
    """
    items = plan.get("items") or []
    if not items:
        return None
    groups = {}
    for item in items:
        groups.setdefault(str(item.get("species") or "default"), []).append(item)
    fallback = next(iter(available.values()))
    strict = os.environ.get("SF_STRICT_ASSETS", "").lower() in ("1", "true", "yes", "on")
    copies = []
    loaded = {}
    templates = []
    for species, group in groups.items():
        path = available.get(species) or available.get("default")
        if not path and species in ("slab", "pebble") and available.get("boulder"):
            # Rock sub-variants reuse the boulder species mesh cleanly under strict mode
            path = available.get("boulder")
        if not path:
            if strict:
                # A grove of the wrong tree is worse than a visible gap: it
                # reads as "the scene is done" while the brief is not met.
                print("STRICT_MISSING_SPECIES:", species, "(bucket skipped)")
                continue
            path = fallback
        if not path or not os.path.isfile(path):
            continue
        if path in loaded:
            # two species labels pointing at one prototype: import it once
            template = loaded[path]
            for item in group:
                dup = template.copy()
                dup.data = template.data.copy()
                bpy.context.scene.collection.objects.link(dup)
                height = max(0.4, float(item.get("h") or 1.0))
                dup.scale = (height, height, height)
                dup.location = (item["x"], item["y"], -template.get("sf_low", 0.0) * height)
                dup.rotation_euler = (0, 0, math.radians(item.get("rot") or 0.0))
                copies.append(dup)
            continue
        try:
            base = globals()["import_mesh_any"](path, "%s_%s" % (name, species), weld=False)
        except Exception as exc:  # noqa: BLE001
            print("prototype import failed:", species, exc)
            continue
        if base is None:
            continue
        # Clone materials with species-unique names so joining multi-species
        # groves never collapses two TRELLIS "material_0" slots into one.
        for mi, mat in enumerate(list(base.data.materials)):
            if mat is not None:
                mcopy = mat.copy()
                mcopy.name = "SF_%s_%d" % (species, mi)
                base.data.materials[mi] = mcopy
        bpy.context.view_layer.update()
        factor = 1.0 / max(float(base.dimensions.z), 1e-4)
        base.scale = (factor, factor, factor)
        bpy.ops.object.select_all(action="DESELECT")
        base.select_set(True)
        bpy.context.view_layer.objects.active = base
        bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
        bpy.context.view_layer.update()
        low = min(float(v.co.z) for v in base.data.vertices) if base.data.vertices else 0.0
        base["sf_low"] = low
        template = base
        loaded[path] = template
        templates.append(template)
        for item in group:
            dup = template.copy()
            dup.data = template.data.copy()
            bpy.context.scene.collection.objects.link(dup)
            height = max(0.4, float(item.get("h") or 1.0))
            dup.scale = (height, height, height)
            dup.location = (item["x"], item["y"], -low * height)
            dup.rotation_euler = (0, 0, math.radians(item.get("rot") or 0.0))
            copies.append(dup)
    for template in templates:
        try:
            bpy.data.objects.remove(template, do_unlink=True)
        except Exception:
            pass
    if not copies:
        return None
    return _join_parts(copies, name)


def _instances_from_path(name, spec, path, plan):
    """Import one mesh and copy it onto the plan's points.

    This is what makes a single good prototype worth generating: one cedar from
    the cloud becomes the whole grove, with per-copy scale and rotation.
    """
    items = plan.get("items") or []
    if len(items) < 2:
        return None
    try:
        base = globals()["import_mesh_any"](path, name + "_proto")
    except Exception as exc:  # noqa: BLE001
        print("prototype import failed:", exc)
        return None
    if base is None:
        return None
    target_h = max(0.8, float(items[0]["h"]))
    bpy.context.view_layer.update()
    factor = target_h / max(float(base.dimensions.z), 1e-4)
    base.scale = (factor, factor, factor)
    bpy.ops.object.select_all(action="DESELECT")
    base.select_set(True)
    bpy.context.view_layer.objects.active = base
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    bpy.context.view_layer.update()
    low = min(float(v.co.z) for v in base.data.vertices) if base.data.vertices else 0.0
    base.location = (items[0]["x"], items[0]["y"], -low)
    base.rotation_euler = (0, 0, math.radians(items[0].get("rot") or 0.0))
    copies = [base]
    for item in items[1:]:
        dup = base.copy()
        dup.data = base.data.copy()
        bpy.context.scene.collection.objects.link(dup)
        k = max(0.4, float(item.get("h") or target_h)) / max(target_h, 1e-4)
        dup.scale = (k, k, k)
        dup.location = (item["x"], item["y"], -low * k)
        dup.rotation_euler = (0, 0, math.radians(item.get("rot") or 0.0))
        copies.append(dup)
    return _join_parts(copies, name)


def _scatter_from_mesh(spec, texture_dir, raw_path, use_texture):
    plan = scatter.plan(spec, avoid=[])
    items = plan.get("items") or []
    if len(items) < 2:
        return _FALLBACK_BUILD_SINGLE(spec, texture_dir, raw_path, use_texture)
    # import once, normalise to a single instance, then copy: routing the base
    # through the full single-mesh path would re-fit it to the grove's size
    base = globals()["import_mesh_any"](raw_path, "SF_" + str(spec.get("id") or "grove") + "_proto")
    if base is None:
        return _FALLBACK_BUILD_SINGLE(spec, texture_dir, raw_path, use_texture)
    target_h = max(0.8, float(items[0]["h"]))
    bpy.context.view_layer.update()
    factor = target_h / max(float(base.dimensions.z), 1e-4)
    base.scale = (factor, factor, factor)
    bpy.ops.object.select_all(action="DESELECT")
    base.select_set(True)
    bpy.context.view_layer.objects.active = base
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    bpy.context.view_layer.update()
    low = min(float(v.co.z) for v in base.data.vertices) if base.data.vertices else 0.0
    base.location = (items[0]["x"], items[0]["y"], -low)
    base.rotation_euler = (0, 0, math.radians(items[0].get("rot") or 0.0))
    copies = [base]
    for item in items[1:]:
        dup = base.copy()
        dup.data = base.data.copy()
        bpy.context.scene.collection.objects.link(dup)
        dup.location = (item["x"], item["y"], 0.0)
        dup.rotation_euler = (0, 0, math.radians(item.get("rot") or 0.0))
        dup.scale = (item["scale"],) * 3
        copies.append(dup)
    merged = _join_parts(copies, base.name)
    print("scatter from mesh:", plan["prototype"], len(copies), "instances")
    return merged, "imported"


_ORIG_SCATTER = globals()["scatter_dressing"]


def _bx(size, loc, rot=(0.0, 0.0, 0.0)):
    return (tuple(float(v) for v in size), tuple(float(v) for v in loc), tuple(float(v) for v in rot))


def _front_side(spec):
    """The facade with the most openings is the one the street faces."""
    counts = {}
    for opening in spec.get("openings") or []:
        side = str(opening.get("side") or "front")
        counts[side] = counts.get(side, 0) + 1
    if not counts:
        return "front"
    return max(counts, key=counts.get)


def _street_frame(spec):
    """Return (origin_x, origin_y, along, outward, span) for the street facade."""
    cx, cy = float(spec.get("cx") or 0.0), float(spec.get("cy") or 0.0)
    w = max(3.0, float(spec.get("width") or 6.0))
    d = max(3.0, float(spec.get("depth") or 6.0))
    side = _front_side(spec)
    if side == "back":
        return (cx, cy - d / 2, (1.0, 0.0), (0.0, -1.0), w)
    if side == "left":
        return (cx - w / 2, cy, (0.0, 1.0), (-1.0, 0.0), d)
    if side == "right":
        return (cx + w / 2, cy, (0.0, 1.0), (1.0, 0.0), d)
    return (cx, cy + d / 2, (1.0, 0.0), (0.0, 1.0), w)


def _door_along(spec, side):
    for opening in spec.get("openings") or []:
        if str(opening.get("side")) == side and float(opening.get("sill") or 0.0) <= 0.05:
            return float(opening.get("along") or 0.0)
    return 0.0


def _glow_material(name="SF_lamp_glow", color=(1.0, 0.74, 0.40), strength=4.0):
    mat = bpy.data.materials.get(name) or bpy.data.materials.new(name)
    mat.use_nodes = True
    tree = mat.node_tree
    tree.nodes.clear()
    out = tree.nodes.new("ShaderNodeOutputMaterial")
    emit = tree.nodes.new("ShaderNodeEmission")
    emit.inputs["Color"].default_value = (color[0], color[1], color[2], 1.0)
    emit.inputs["Strength"].default_value = strength
    tree.links.new(emit.outputs[0], out.inputs[0])
    return mat


def _street_furniture(spec, texture_dir, made):
    """Fence, lamp, crates, planter, stepping stones and a puddle around a shell.

    These are the objects that give a scene its scale: a 2.8 m lamp next to a
    door tells the viewer how big the door is, and a fence turns a building on a
    plane into a plot. All of it is batched into four meshes, so the cost is
    Python time, not GPU time — which is exactly the budget this machine has.
    """
    if float(spec.get("width") or 0) < 4.0 and float(spec.get("depth") or 0) < 4.0:
        return made
    # only a building with an entrance gets a front garden: fencing every barn
    # in a row produces overlapping fences between neighbours
    if not any(float(op.get("sill") or 0.0) <= 0.05 for op in (spec.get("openings") or [])):
        return made
    ox, oy, along, outward, span = _street_frame(spec)
    side = _front_side(spec)
    door = _door_along(spec, side)
    wood, metal, stone, foliage_boxes, glass_boxes = [], [], [], [], []
    front = 2.35
    # ---- fence: posts + two rails, with a gap in front of the door ----------
    if span >= 5.0:
        start, end = -span / 2 - 1.1, span / 2 + 1.1
        gap_lo, gap_hi = door - 1.15, door + 1.15
        x = start
        while x <= end:
            if not (gap_lo - 0.3 <= x <= gap_hi + 0.3):
                px = ox + along[0] * x + outward[0] * front
                py = oy + along[1] * x + outward[1] * front
                wood.append(_bx((0.11, 0.11, 1.15), (px, py, 0.575)))
                wood.append(_bx((0.17, 0.17, 0.05), (px, py, 1.17)))
            x += 1.35
        for z in (0.52, 0.98):
            for lo, hi in ((start, gap_lo), (gap_hi, end)):
                length = hi - lo
                if length <= 0.2:
                    continue
                mid = (lo + hi) / 2
                px = ox + along[0] * mid + outward[0] * front
                py = oy + along[1] * mid + outward[1] * front
                if abs(along[0]) > 0.5:
                    wood.append(_bx((length, 0.06, 0.08), (px, py, z)))
                else:
                    wood.append(_bx((0.06, length, 0.08), (px, py, z)))
    # ---- stepping stones from the door to the gate --------------------------
    for i in range(4):
        t = 0.55 + i * 0.55
        px = ox + along[0] * door + outward[0] * t
        py = oy + along[1] * door + outward[1] * t
        stone.append(_bx((0.62 + 0.05 * (i % 2), 0.44, 0.06), (px, py, 0.03),
                         (0.0, 0.0, 12.0 * (i - 1))))
    # ---- lamp post: the scale reference the scene was missing ---------------
    lamp_along = door + 3.6
    lx = ox + along[0] * lamp_along + outward[0] * (front - 0.5)
    ly = oy + along[1] * lamp_along + outward[1] * (front - 0.5)
    metal.append(_bx((0.12, 0.12, 3.05), (lx, ly, 1.52)))
    metal.append(_bx((0.34, 0.34, 0.08), (lx, ly, 0.04)))
    arm = 0.42
    arm_size = (arm, 0.07, 0.07) if abs(outward[0]) > 0.5 else (0.07, arm, 0.07)
    metal.append(_bx(arm_size, (lx + outward[0] * arm / 2, ly + outward[1] * arm / 2, 3.02)))
    hx, hy = lx + outward[0] * arm, ly + outward[1] * arm
    metal.append(_bx((0.30, 0.30, 0.06), (hx, hy, 2.94)))
    glass_boxes.append(_bx((0.22, 0.22, 0.30), (hx, hy, 2.78)))
    metal.append(_bx((0.26, 0.26, 0.05), (hx, hy, 2.60)))
    try:
        lamp = bpy.data.lights.new("SF_lamp_light", "POINT")
        lamp.energy = 42.0
        lamp.color = (1.0, 0.72, 0.42)
        lamp.shadow_soft_size = 0.35
        lamp_obj = bpy.data.objects.new("SF_lamp_light", lamp)
        lamp_obj.location = (hx, hy, 2.76)
        bpy.context.scene.collection.objects.link(lamp_obj)
    except Exception as exc:  # noqa: BLE001
        print("lamp light failed:", exc)
    # ---- crates and a planter beside the door -------------------------------
    crate_along = door - 2.05
    for i, (dz, size) in enumerate(((0.28, 0.55), (0.80, 0.46))):
        px = ox + along[0] * (crate_along + (0.12 if i else 0)) + outward[0] * 0.78
        py = oy + along[1] * (crate_along + (0.12 if i else 0)) + outward[1] * 0.78
        wood.append(_bx((size, size, size), (px, py, dz)))
        wood.append(_bx((size * 1.02, 0.045, 0.045), (px, py, dz + size * 0.26)))
    planter = door + 1.55
    px = ox + along[0] * planter + outward[0] * 0.62
    py = oy + along[1] * planter + outward[1] * 0.62
    stone.append(_bx((0.72, 0.5, 0.42), (px, py, 0.21)))
    foliage_boxes.append(_bx((0.62, 0.4, 0.16), (px, py, 0.48)))
    # ---- a puddle: EEVEE picks up the sky, which reads as wet ground --------
    try:
        bpy.ops.mesh.primitive_cylinder_add(
            vertices=12, radius=0.85, depth=0.025,
            location=(ox + along[0] * (door - 3.3) + outward[0] * 1.25,
                      oy + along[1] * (door - 3.3) + outward[1] * 1.25, 0.012))
        puddle = bpy.context.active_object
        puddle.name = "SF_puddle"
        puddle.data.materials.append(make_material("water", texture_dir))
        made.append(puddle)
    except Exception as exc:  # noqa: BLE001
        print("puddle failed:", exc)
    for name, boxes, kind, role in (
        ("SF_street_wood", wood, "wood", "trim"),
        ("SF_street_metal", metal, "metal", "trim"),
        ("SF_street_stone", stone, "stone", "trim"),
        ("SF_street_foliage", foliage_boxes, "foliage", "trim"),
    ):
        if not boxes:
            continue
        try:
            made.append(build_boxes_mesh(name, boxes, kind, texture_dir, role))
        except Exception as exc:  # noqa: BLE001
            print("%s failed: %s" % (name, exc))
    if glass_boxes:
        try:
            shade = build_boxes_mesh("SF_lamp_glass", glass_boxes, "glass", texture_dir, "trim")
            shade.data.materials.clear()
            shade.data.materials.append(_glow_material())
            made.append(shade)
        except Exception as exc:  # noqa: BLE001
            print("lamp glass failed:", exc)
    return made


def scatter_dressing(shell_specs, texture_dir, seed=0):
    """Original scatter plus a street that still reads at eye level."""
    made = list(_ORIG_SCATTER(shell_specs, texture_dir, seed))
    # the recovered scatter creates bushes/treelines without any material: they
    # render as engine grey (and look like pale grapes). Bind the right one.
    foliage = make_material("foliage", texture_dir)
    stone = make_material("stone", texture_dir)
    for obj in made:
        if obj.type != "MESH" or obj.data.materials:
            continue
        kind = "stone" if "rock" in obj.name.lower() else "foliage"
        obj.data.materials.append(stone if kind == "stone" else foliage)
    if os.environ.get("SF_SKIP_STREET_FURNITURE") != "1":
        for spec in shell_specs or []:
            try:
                _street_furniture(spec, texture_dir, made)
            except Exception as exc:  # noqa: BLE001
                print("street furniture failed:", exc)
    print("street: %d props" % (len(made)))
    return made


_NAMESPACE["scatter_dressing"] = scatter_dressing
sf_core.scatter_dressing = scatter_dressing

_ORIG_INTEGRATE = globals()["mode_integrate"]

# ---- render finish --------------------------------------------------------
# Real-world texture size per material, in metres per UV tile. The worker's
# metric UV is 1 m/tile, which makes a 1024 px roof texture repeat every metre:
# ~8 cm tiles, i.e. high-frequency noise that reads as "cardboard". Scaling the
# UVs by material is the cheapest single upgrade to perceived quality.
UV_SCALE = {
    "roof": 2.6, "tile": 2.2, "wood": 1.5, "plaster": 2.6,
    "stone": 2.2, "concrete": 2.2, "metal": 1.4, "snow": 4.0, "sand": 2.0,
}


def _material_kind(obj):
    for slot in obj.material_slots:
        name = str((slot.material.name if slot.material else "") or "")
        if "_" in name:
            return name.rsplit("_", 1)[-1].lower()
    return ""


def tune_texture_scale():
    """Scale metric UVs per material so tiles/bricks/planks are life-sized.

    Metric UVs start at 1 UV unit = 1 m; dividing by UV_SCALE (metres per tile)
    makes one texture repeat every ``factor`` metres instead of every metre.
    """
    touched = 0
    for obj in bpy.context.scene.objects:
        if obj.type != "MESH" or obj.get("sf_uv_scaled"):
            continue
        if obj.get("sf_pbr") or obj.get("sf_catalog") or obj.get("sf_preserve_mesh"):
            continue
        # Only scale SceneForge's own SF_* procedural materials, never baked AI UVs
        if not any(slot.material and str(slot.material.name or "").startswith("SF_")
                   for slot in obj.material_slots):
            continue
        factor = UV_SCALE.get(_material_kind(obj), 1.0)
        if abs(factor - 1.0) < 0.01:
            continue
        for layer in obj.data.uv_layers:
            for datum in layer.data:
                datum.uv[0] /= factor
                datum.uv[1] /= factor
        obj["sf_uv_scaled"] = 1
        touched += 1
    return touched


def _add_glare(scene):
    """Fog-glow bloom through the compositor: EEVEE Next has no bloom panel."""
    try:
        scene.use_nodes = True
        tree = scene.node_tree
        tree.nodes.clear()
        layers = tree.nodes.new("CompositorNodeRLayers")
        glare = tree.nodes.new("CompositorNodeGlare")
        glare.glare_type = "FOG_GLOW"
        glare.quality = "HIGH"
        glare.threshold = 1.0
        glare.size = 7
        glare.mix = -0.35
        comp = tree.nodes.new("CompositorNodeComposite")
        tree.links.new(layers.outputs["Image"], glare.inputs["Image"])
        tree.links.new(glare.outputs["Image"], comp.inputs["Image"])
        return True
    except Exception as exc:  # noqa: BLE001
        print("glare failed:", exc)
        return False


def _unlink_base_color(mat, bsdf):
    try:
        for link in list(mat.node_tree.links):
            if link.to_socket == bsdf.inputs["Base Color"]:
                mat.node_tree.links.remove(link)
    except Exception:
        pass


def _swap_shell_walls():
    """Plaster walls + timber frame instead of a solid orange wooden box.

    The shell merged its wall meshes into one object with two material slots
    (stone base + wood walls). On a rustic building the wood slot covers every
    wall, so the whole house renders as saturated orange. Swapping that slot for
    plaster keeps the dark timber trim (a different object) and gives the facade
    the light/dark contrast that reads as architecture.
    """
    wall = None
    swapped = 0
    for obj in bpy.context.scene.objects:
        if obj.type != "MESH" or not obj.name.startswith("SF_SHELL"):
            continue
        for slot in obj.material_slots:
            mat = slot.material
            if mat is None or not str(mat.name).lower().endswith("_wood"):
                continue
            if wall is None:
                wall = make_material("plaster", None)
            slot.material = wall
            swapped += 1
    if swapped:
        print("shell walls: %d wood slot(s) -> plaster" % swapped)


def _white_vertex_color(obj):
    """New meshes must carry a neutral Col attribute: the material multiplies by
    it, and a missing attribute samples black (the scene goes dark)."""
    try:
        mesh = obj.data
        attr = mesh.color_attributes.get("Col")
        if attr is None:
            attr = mesh.color_attributes.new(name="Col", type="BYTE_COLOR", domain="CORNER")
        for datum in attr.data:
            datum.color = (1.0, 1.0, 1.0, 1.0)
    except Exception as exc:  # noqa: BLE001
        print("vertex colour seed failed:", exc)


def _road_curbs():
    """A road needs an edge. Without a curb a plane of asphalt reads as a rug."""
    from mathutils import Vector

    stone, metal = [], []
    for obj in bpy.context.scene.objects:
        if obj.type != "MESH":
            continue
        if not any(s.material and str(s.material.name).lower().endswith("_asphalt")
                   for s in obj.material_slots):
            continue
        corners = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
        xs = [c.x for c in corners]
        ys = [c.y for c in corners]
        minx, maxx, miny, maxy = min(xs), max(xs), min(ys), max(ys)
        w, d = maxx - minx, maxy - miny
        if w < 1.2 or d < 1.2:
            continue
        if w >= d:
            for y in (miny + 0.07, maxy - 0.07):
                stone.append(((w, 0.14, 0.075), ((minx + maxx) / 2, y, 0.038), (0, 0, 0)))
        else:
            for x in (minx + 0.07, maxx - 0.07):
                stone.append(((0.14, d, 0.075), (x, (miny + maxy) / 2, 0.038), (0, 0, 0)))
        # a drain cover: one small dark square makes the surface read as a street
        metal.append(((0.72, 0.5, 0.025),
                      ((minx + maxx) / 2 + 0.9, (miny + maxy) / 2, 0.016), (0, 0, 0)))
    try:
        if stone:
            curb = build_boxes_mesh("SF_road_curb", stone, "concrete", None, "trim")
            _white_vertex_color(curb)
            curb["sf_kind"] = "curb"
            curb["sf_label"] = "路缘石"
        if metal:
            detail = build_boxes_mesh("SF_road_detail", metal, "metal", None, "trim")
            _white_vertex_color(detail)
            detail["sf_kind"] = "curb"
            detail["sf_label"] = "排水盖"
    except Exception as exc:  # noqa: BLE001
        print("road curbs failed:", exc)


def _clean_foliage():
    """Replace the foliage material with a flat dark green.

    The generated foliage texture is a bright leaf pattern; on a 4 m cone at
    30 m it averages to pale mint, which is why the treeline looked like grapes.
    A simple dark material with vertex-colour variation reads as a silhouette.
    """
    mat = bpy.data.materials.get("SF_foliage_clean")
    if mat is None:
        mat = bpy.data.materials.new("SF_foliage_clean")
        mat.use_nodes = True
        bsdf = mat.node_tree.nodes.get("Principled BSDF")
        if bsdf:
            bsdf.inputs["Base Color"].default_value = (0.022, 0.055, 0.018, 1.0)
            bsdf.inputs["Roughness"].default_value = 0.96
            if "Metallic" in bsdf.inputs:
                bsdf.inputs["Metallic"].default_value = 0.0
    swapped = 0
    for obj in bpy.context.scene.objects:
        if obj.type != "MESH":
            continue
        for slot in obj.material_slots:
            if slot.material and "foliage" in str(slot.material.name).lower():
                slot.material = mat
                swapped += 1
    if swapped:
        print("foliage: %d slot(s) -> clean green" % swapped)


def _tune_materials():
    """Darken glass and water so they read as materials, not as lit paper.

    The old glass was 16% alpha over a bright world: every window became a white
    cut-out. A dark base plus a real reflection is what makes a pane read.
    """
    for mat in bpy.data.materials:
        if not mat.use_nodes:
            continue
        bsdf = mat.node_tree.nodes.get("Principled BSDF")
        if bsdf is None:
            continue
        name = str(mat.name or "").lower()
        try:
            if name.endswith("_glass"):
                bsdf.inputs["Base Color"].default_value = (0.09, 0.13, 0.16, 1.0)
                bsdf.inputs["Roughness"].default_value = 0.07
                if "Alpha" in bsdf.inputs:
                    bsdf.inputs["Alpha"].default_value = 0.42
                if "Metallic" in bsdf.inputs:
                    bsdf.inputs["Metallic"].default_value = 0.0
            elif name.endswith("_water"):
                bsdf.inputs["Base Color"].default_value = (0.035, 0.06, 0.075, 1.0)
                bsdf.inputs["Roughness"].default_value = 0.12
                if "Metallic" in bsdf.inputs:
                    bsdf.inputs["Metallic"].default_value = 0.0
            elif "snow" in name:
                # a 1024 px snow texture at 1 m/tile turns the ground into TV
                # static; the clean read is a bright, almost textureless surface
                _unlink_base_color(mat, bsdf)
                bsdf.inputs["Base Color"].default_value = (0.86, 0.89, 0.93, 1.0)
                bsdf.inputs["Roughness"].default_value = 0.92
            elif name.endswith("_asphalt"):
                # the asphalt slot was pointed at plaster_diff (brown): that is
                # why every road looked like a sheet of cardboard
                _unlink_base_color(mat, bsdf)
                bsdf.inputs["Base Color"].default_value = (0.085, 0.09, 0.10, 1.0)
                bsdf.inputs["Roughness"].default_value = 0.95
            elif "foliage" in name:
                _unlink_base_color(mat, bsdf)
                bsdf.inputs["Base Color"].default_value = (0.022, 0.055, 0.018, 1.0)
                bsdf.inputs["Roughness"].default_value = 0.95
        except Exception:
            continue


def cinematic_finish():
    """Last pass before the first frame: grade, sampling, shadows, texture scale.

    This runs once per Blender process (each integrate call is its own process),
    so multi-view renders keep identical settings.
    """
    scene = bpy.context.scene
    _swap_shell_walls()
    _clean_foliage()
    # Road curbs are modelled but left off by default: on an L-shaped plot the
    # two road slabs meet at odd angles and a raised curb reads as a loose beam
    # lying on the snow. Set SF_ROAD_CURBS=1 to bring them back.
    if os.environ.get("SF_ROAD_CURBS") == "1":
        _road_curbs()
    changed = tune_texture_scale()
    _tune_materials()
    try:
        scene.view_settings.view_transform = "AgX"
        scene.view_settings.look = "AgX - Medium High Contrast"
        scene.view_settings.exposure = 0.85
    except Exception as exc:  # noqa: BLE001
        print("colour management failed:", exc)
    try:
        scene.eevee.taa_render_samples = max(48, int(getattr(scene.eevee, "taa_render_samples", 32)))
    except Exception:
        pass
    for attr, value in (("use_raytracing", True), ("use_shadows", True),
                        ("use_volumetric_shadows", True), ("shadow_ray_count", 2),
                        ("shadow_step_count", 8)):
        try:
            setattr(scene.eevee, attr, value)
        except Exception:
            pass
    try:
        scene.eevee.ray_tracing_options.use_denoise = True
        scene.eevee.ray_tracing_options.resolution_scale = "1"
    except Exception:
        pass
    # a sun without a soft angle casts razor shadows that read as a game engine
    for light in bpy.data.lights:
        if light.type == "SUN":
            try:
                light.angle = max(float(light.angle or 0.0), math.radians(3.0))
                light.use_shadow = True
            except Exception:
                pass
    _add_glare(scene)
    print("cinematic finish: uv-scaled %d meshes" % changed)


_ORIG_RENDER_TO = globals()["render_to"]
_FINISHED = {"done": False}


def render_to(path):
    engine = str(getattr(bpy.context.scene.render, "engine", "") or "")
    if not _FINISHED["done"] and engine != "BLENDER_WORKBENCH":
        try:
            cinematic_finish()
        except Exception as exc:  # noqa: BLE001
            print("cinematic finish failed:", exc)
        _FINISHED["done"] = True
    return _ORIG_RENDER_TO(path)


_NAMESPACE["render_to"] = render_to
sf_core.render_to = render_to

def mode_integrate(args):
    """Read the layout before the recovered integration runs.

    The props loop only hands (name, prim, size) to primitive(), so the manifest is
    stashed here and looked up by object id when a grove is scattered.
    """
    try:
        import json as _json

        with open(args["manifest"], encoding="utf-8") as fh:
            _remember_objects(_json.load(fh))
    except Exception as exc:  # noqa: BLE001
        print("manifest preload failed:", exc)
    return _ORIG_INTEGRATE(args)


_ORIG_TERRAIN = globals()["make_terrain"]


def make_terrain(name, x, y, height, kind="terrain", seed=0, top_z=None, res=40):
    """Terrain, plus the rocks that belong on it.

    A bare heightfield reads as a smooth green sheet; real ridges are strewn with
    boulders. Stones are raycast onto the finished surface so they sit on the
    slope instead of floating through it.
    """
    obj = _ORIG_TERRAIN(name, x, y, height, kind, seed, top_z, res)
    try:
        # a heightfield is a sheet from the side; drop a skirt so the ridge reads
        # as a landform instead of a curtain
        _solidify_terrain(obj, depth=max(2.0, float(height) * 0.35))
    except Exception as exc:  # noqa: BLE001
        print("terrain skirt failed:", exc)
    try:
        if kind in ("ridge", "terrain") and float(x) * float(y) >= 200.0:
            count = int(max(8, min(42, (float(x) * float(y)) / 26.0)))
            stud_rocks(obj, count, seed or 3)
    except Exception as exc:  # noqa: BLE001
        print("ridge rocks failed:", exc)
    return obj


def _solidify_terrain(obj, depth=3.0):
    """Extrude the boundary of a heightfield down to a base plane."""
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.edges.ensure_lookup_table()
    boundary = [edge for edge in bm.edges if len(edge.link_faces) == 1]
    if not boundary:
        bm.free()
        return 0
    made = 0
    for edge in boundary:
        v1, v2 = edge.verts
        try:
            a = bm.verts.new((v1.co.x, v1.co.y, -float(depth)))
            b = bm.verts.new((v2.co.x, v2.co.y, -float(depth)))
            bm.faces.new((v1, v2, b, a))
            made += 1
        except Exception:
            continue
    bm.normal_update()
    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()
    return made


def stud_rocks(terrain, count, seed=3):
    """Drop boulders on a terrain mesh, keeping them on the surface."""
    from mathutils.bvhtree import BVHTree


    rng = random.Random((seed or 3) * 53 + 17)
    # build the tree straight from the mesh: BVHTree.FromObject needs a settled
    # depsgraph and silently returns nothing while the object is still dirty
    try:
        mesh = terrain.data
        verts = [(v.co.x, v.co.y, v.co.z) for v in mesh.vertices]
        faces = [list(poly.vertices) for poly in mesh.polygons]
        tree = BVHTree.FromPolygons(verts, faces, all_triangles=False, epsilon=0.0)
    except Exception as exc:  # noqa: BLE001
        print("ridge bvh failed:", exc)
        return 0
    if tree is None:
        print("ridge bvh empty")
        return 0
    xs = [v.co.x for v in terrain.data.vertices]
    ys = [v.co.y for v in terrain.data.vertices]
    if not xs or not ys:
        return 0
    top = max(v.co.z for v in terrain.data.vertices) + 2.0
    parts = []
    for i in range(count):
        px = rng.uniform(min(xs) * 0.9, max(xs) * 0.9)
        py = rng.uniform(min(ys) * 0.9, max(ys) * 0.9)
        hit, normal, index, dist = tree.ray_cast(Vector((px, py, top)), Vector((0, 0, -1)), 400.0)
        if hit is None:
            continue
        size = rng.uniform(0.6, 2.2)
        try:
            rock = make_boulder("%s_rock%d" % (terrain.name[:24], i), size, size * rng.uniform(0.6, 1.1),
                                seed + i, SPECIES_ROCK[i % len(SPECIES_ROCK)])
        except Exception as exc:  # noqa: BLE001
            print("ridge rock build failed:", exc)
            continue
        rock.location = (hit.x, hit.y, hit.z - size * 0.28)
        rock.rotation_euler = (0, 0, math.radians(rng.uniform(0, 360)))
        parts.append(rock)
    if not parts:
        return 0
    bpy.ops.object.select_all(action="DESELECT")
    terrain.select_set(True)
    for part in parts:
        part.select_set(True)
    bpy.context.view_layer.objects.active = terrain
    bpy.ops.object.join()
    print("ridge rocks:", len(parts), "on", terrain.name[:28])
    return len(parts)


# ---- patch the recovered namespace so bytecode callers use the new code ----
_NAMESPACE["primitive"] = primitive
_NAMESPACE["build_single_mesh"] = build_single_mesh
_NAMESPACE["make_terrain"] = make_terrain
_NAMESPACE["mode_integrate"] = mode_integrate
sf_core.primitive = primitive
sf_core.build_single_mesh = build_single_mesh
sf_core.build_scatter_object = build_scatter_object
sf_core.make_terrain = make_terrain
sf_core.mode_integrate = mode_integrate
bmesh = globals().get("bmesh")
bpy = globals().get("bpy")

if __name__ == "__main__":
    globals()["main"]()
