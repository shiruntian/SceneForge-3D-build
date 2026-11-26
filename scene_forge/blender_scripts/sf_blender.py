"""SceneForge Blender worker.

Rebuild in progress
-------------------
The original source of this worker was destroyed by a bad edit
(docs/事故记录-sf_blender源码丢失.md). The compiled code survived and is loaded
through sf_legacy; this file adopts that namespace and replaces functions with
readable source one at a time — right now the vegetation/scatter path and the
model import path.

Everything not redefined here still resolves to the recovered bytecode, so the
pipeline keeps producing identical geometry while the migration continues.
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

import sf_legacy  # noqa: E402

# ---- adopt the recovered implementation -----------------------------------
_NAMESPACE = sf_legacy.load_namespace()
globals().update({k: v for k, v in _NAMESPACE.items() if not k.startswith("__")})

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


def build_scatter_object(name, spec, shells=None):
    """Decompose a grove or a scree field into many individual plants/rocks.

    One blob for "a cedar grove" is the single worst thing image-to-3D produces.
    Instances are cheap, every one keeps its own species, scale and rotation, and
    the count follows the footprint area (see scene_forge/scatter.py).
    """
    plan = scatter.plan(spec, avoid=[])
    available = spec.get("prototypes") or {}
    if available:
        merged = _instances_multi(name, plan, available)
        if merged is not None:
            print("scatter: %s from %d prototype bucket(s), %d instances"
                  % (name, len(available), plan["count"]))
            return merged
    prototype = str(spec.get("prototype") or "")
    if prototype and os.path.isfile(prototype):
        merged = _instances_from_path(name, spec, prototype, plan)
        if merged is not None:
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
    copies = []
    loaded = {}
    templates = []
    for species, group in groups.items():
        path = available.get(species) or available.get("default") or fallback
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
                dup.location = (item["x"], item["y"], template.get("sf_low", 0.0) * height)
                dup.rotation_euler = (0, 0, math.radians(item.get("rot") or 0.0))
                copies.append(dup)
            continue
        try:
            base = globals()["import_mesh_any"](path, "%s_%s" % (name, species))
        except Exception as exc:  # noqa: BLE001
            print("prototype import failed:", species, exc)
            continue
        if base is None:
            continue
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
            dup.location = (item["x"], item["y"], low * height)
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
        dup.location = (item["x"], item["y"], -low)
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


_ORIG_INTEGRATE = globals()["mode_integrate"]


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
sf_legacy.primitive = primitive
sf_legacy.build_single_mesh = build_single_mesh
sf_legacy.make_terrain = make_terrain
sf_legacy.mode_integrate = mode_integrate
bmesh = globals().get("bmesh")
bpy = globals().get("bpy")

if __name__ == "__main__":
    globals()["main"]()
