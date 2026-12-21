"""Build the small natural props that no CC0 scan library actually provides.

Poly Haven has 522 models but not a single mushroom, ivy strand, icicle, weed
clump or moss carpet: its "moss"/"grass" assets are alpha-card scans that fall
apart the moment you look at them side-on.  These six slots are simple enough
to model directly, and a real mesh beats a card here because they are viewed
from every angle while scattering.

Each builder works in metres at the real-world size of its catalogue slot, so
the shared normalisation step only has to scale by height.

Called by ``scene_forge.asset_build_nature``::

    blender -b --factory-startup --python sf_build_nature.py -- \
        --kind moss_patch --out model.glb --preview preview.jpg \
        --report report.json --height 0.1 --faces 20000
"""
from __future__ import annotations

import json
import math
import random
import sys

import bpy
from mathutils import Vector


def _args() -> list[str]:
    argv = sys.argv
    return argv[argv.index("--") + 1:] if "--" in argv else []


def _opt(args: list[str], key: str, default=None):
    return args[args.index(key) + 1] if key in args else default


# ------------------------------------------------------------------ materials
def _mat(name: str, rgb, rough: float = 0.9, metallic: float = 0.0,
         spec: float | None = None):
    m = bpy.data.materials.get(name)
    if m:
        return m
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    bsdf = m.node_tree.nodes.get("Principled BSDF")
    if bsdf:
        bsdf.inputs["Base Color"].default_value = (rgb[0], rgb[1], rgb[2], 1.0)
        bsdf.inputs["Roughness"].default_value = rough
        bsdf.inputs["Metallic"].default_value = metallic
        if spec is not None:
            for key in ("Specular IOR Level", "Specular"):
                if key in bsdf.inputs:
                    bsdf.inputs[key].default_value = spec
                    break
    return m


def _assign(obj, mat) -> None:
    obj.data.materials.clear()
    obj.data.materials.append(mat)


def _mesh_from(name: str, verts, faces, mat):
    me = bpy.data.meshes.new(name)
    me.from_pydata(verts, [], faces)
    me.validate()
    me.update()
    obj = bpy.data.objects.new(name, me)
    bpy.context.scene.collection.objects.link(obj)
    obj.data.materials.append(mat)
    return obj


def _sphere(r, loc, scale=(1, 1, 1), subdiv=2):
    bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=subdiv, radius=r, location=loc)
    obj = bpy.context.object
    obj.scale = scale
    bpy.ops.object.shade_smooth()
    return obj


def _cone(r1, r2, depth, loc, rot=(0, 0, 0), verts=10):
    bpy.ops.mesh.primitive_cone_add(vertices=verts, radius1=r1, radius2=r2,
                                    depth=depth, location=loc, rotation=rot)
    return bpy.context.object


# ------------------------------------------------------------------- builders
def build_moss_patch() -> None:
    """A 0.6 x 0.5 x 0.1 m carpet: lumpy cushions over a flat dark base.

    The mound heights are deliberately ~0.1 m so the finished mesh already has
    the aspect ratio of its catalogue slot -- the shared normaliser only scales
    by height, and a flatter build would come out metres wide.
    """
    random.seed(7)
    base = _mat("moss_base", (0.07, 0.09, 0.04), 1.0, spec=0.1)
    tones = [_mat("moss_a", (0.11, 0.22, 0.06), 1.0, spec=0.1),
             _mat("moss_b", (0.08, 0.17, 0.05), 1.0, spec=0.1),
             _mat("moss_c", (0.16, 0.27, 0.09), 1.0, spec=0.1)]

    bpy.ops.mesh.primitive_cylinder_add(vertices=40, radius=0.3, depth=0.014,
                                        location=(0, 0, 0.007))
    disc = bpy.context.object
    disc.scale = (1.0, 0.84, 1.0)
    _assign(disc, base)

    # Mixed radii and heights, jittered off the lattice: even-sized spheres in
    # neat rings read as bubble wrap, which is the one thing moss must not do.
    for i in range(200):
        ang = random.uniform(0, math.tau)
        rad = 0.30 * math.sqrt(random.random())
        x, y = math.cos(ang) * rad, math.sin(ang) * rad * 0.84
        edge = 1.0 - min(1.0, rad / 0.30) ** 2
        # a long tail of small cushions keeps the gaps filled
        r = random.uniform(0.014, 0.030) if random.random() < 0.55 \
            else random.uniform(0.030, 0.055)
        r *= 0.55 + 0.45 * edge
        zs = random.uniform(0.55, 1.05)
        z = 0.005 + r * zs * 0.9
        obj = _sphere(r, (x, y, z),
                      scale=(1.0, random.uniform(0.7, 1.3), zs), subdiv=3)
        obj.rotation_euler = (0, 0, random.uniform(0, math.tau))
        _assign(obj, random.choice(tones))


def _break_up_surface(obj, scale: float, strength: float) -> None:
    """Push vertices along the normal with cloud noise: kills the billiard-ball
    smoothness that smooth-shaded spheres otherwise give away at close range."""
    tex = bpy.data.textures.new("sf_noise", type="CLOUDS")
    tex.noise_scale = scale
    tex.noise_depth = 2
    mod = obj.modifiers.new("sf_disp", "DISPLACE")
    mod.texture = tex
    mod.strength = strength
    mod.mid_level = 0.5
    mod.texture_coords = "LOCAL"
    bpy.ops.object.modifier_apply(modifier=mod.name)


def build_icicle() -> None:
    """One long icicle with two short companions, standing on a small base."""
    random.seed(3)
    ice = _mat("ice", (0.74, 0.86, 0.95), 0.05)
    ice2 = _mat("ice2", (0.63, 0.78, 0.92), 0.08)

    bpy.ops.mesh.primitive_cylinder_add(vertices=12, radius=0.034, depth=0.02,
                                        location=(0, 0, 0.01))
    base = bpy.context.object
    _assign(base, ice2)

    specs = [((0.0, 0.0, 0.42), 0.032, 0.80, (0.02, 0.01, 0)),
             ((0.028, 0.014, 0.18), 0.016, 0.34, (0.06, -0.05, 0)),
             ((-0.024, -0.018, 0.13), 0.013, 0.24, (-0.05, 0.07, 0))]
    for loc, r, depth, rot in specs:
        obj = _cone(r, 0.0015, depth, loc, rot, verts=10)
        _assign(obj, ice if depth > 0.5 else ice2)


def build_mushroom() -> None:
    """Two red-capped mushrooms with white spots, 0.3 m tall."""
    random.seed(11)
    cap = _mat("mush_cap", (0.42, 0.06, 0.04), 0.55)
    stem_m = _mat("mush_stem", (0.86, 0.82, 0.72), 0.75)
    spot = _mat("mush_spot", (0.95, 0.93, 0.88), 0.6)

    for (ox, oy, scale) in ((0.0, 0.0, 1.0), (0.062, 0.036, 0.62)):
        h = 0.30 * scale
        stem_h = h * 0.62
        bpy.ops.mesh.primitive_cone_add(vertices=14, radius1=0.028 * scale,
                                        radius2=0.020 * scale, depth=stem_h,
                                        location=(ox, oy, stem_h / 2))
        st = bpy.context.object
        _assign(st, stem_m)
        bpy.ops.object.shade_smooth()

        cap_r = 0.085 * scale
        bpy.ops.mesh.primitive_uv_sphere_add(segments=24, ring_count=14,
                                             radius=cap_r,
                                             location=(ox, oy, stem_h - cap_r * 0.12))
        cp = bpy.context.object
        cp.scale = (1.0, 1.0, 0.62)
        _assign(cp, cap)
        bpy.ops.object.shade_smooth()

        # spots ride on the dome surface so they read as part of the cap
        for _ in range(9):
            u = random.uniform(-0.85, 0.85)
            v = random.uniform(0, math.tau)
            phi = math.acos(max(-1.0, min(1.0, u)))
            sr = cap_r * 0.94
            px = ox + math.sin(phi) * math.cos(v) * sr
            py = oy + math.sin(phi) * math.sin(v) * sr
            pz = (stem_h - cap_r * 0.12) + math.cos(phi) * sr * 0.62
            if pz < stem_h * 0.55:
                continue
            sp = _sphere(cap_r * random.uniform(0.10, 0.16), (px, py, pz),
                         scale=(1, 1, 0.45), subdiv=1)
            _assign(sp, spot)


def build_vine() -> None:
    """Three trailing strands with leaves hanging along them.

    Leaves are oriented along the strand's own hanging direction instead of
    lying flat in XY: a flat leaf on a vertical stem is seen edge-on from most
    angles, which is what made the first attempt read as a thorny twig.
    """
    random.seed(5)
    stem_m = _mat("vine_stem", (0.18, 0.23, 0.09), 0.95, spec=0.15)
    leaf_mats = [_mat("vine_leaf_a", (0.11, 0.27, 0.07), 0.85, spec=0.2),
                 _mat("vine_leaf_b", (0.16, 0.33, 0.10), 0.82, spec=0.2),
                 _mat("vine_leaf_c", (0.09, 0.22, 0.06), 0.88, spec=0.2)]

    strands = [(-0.055, 0.0, 1.40), (0.02, 0.025, 1.28), (0.06, -0.02, 1.02)]
    for si, (ox, oy, length) in enumerate(strands):
        seg = 36
        verts, faces = [], []
        for i in range(seg + 1):
            t = i / seg
            x = ox + 0.045 * math.sin(t * math.pi * 1.5 + si)
            y = oy + 0.03 * math.sin(t * math.pi * 2.2 + si * 0.7)
            z = length * (1.0 - t)
            r = 0.0055 * (1.0 - 0.3 * t)
            verts += [(x - r, y, z), (x + r, y, z)]
            if i:
                a = (i - 1) * 2
                faces.append((a, a + 1, a + 3, a + 2))
        _mesh_from("vine_stem", verts, faces, stem_m)

        n_leaf = 24 if si == 0 else 18
        for i in range(n_leaf):
            t = 0.03 + 0.95 * (i / max(1, n_leaf - 1))
            bx = ox + 0.045 * math.sin(t * math.pi * 1.5 + si)
            by = oy + 0.03 * math.sin(t * math.pi * 2.2 + si * 0.7)
            bz = length * (1.0 - t)

            side = 1 if i % 2 else -1
            # outward direction, then droop: the blade hangs with the strand
            out = Vector((math.cos(i * 1.1 + si), math.sin(i * 1.1 + si), 0.0))
            droop = (out * 0.55 + Vector((0, 0, -1.0))).normalized()
            cross = droop.cross(out).normalized()

            ll = random.uniform(0.055, 0.085)
            lw = ll * random.uniform(0.55, 0.75)
            # widest at 40% along, tapering to a point at the tip
            profile = [(0.0, 0.0), (0.18, 0.55), (0.40, 1.0), (0.62, 0.72),
                       (0.85, 0.30), (1.0, 0.0)]
            lv = []
            for u, hw in profile:
                p = Vector((bx, by, bz)) + droop * (u * ll) + cross * (hw * lw * 0.5 * side)
                # give the blade a slight fold so it is not a dead-flat cut-out
                p += out * (0.012 * (1.0 - u))
                lv.append(tuple(p))
            # mirror the profile to close the leaf on both sides of the midrib
            mirrored = [(u, -hw) for u, hw in reversed(profile[1:-1])]
            for u, hw in mirrored:
                p = Vector((bx, by, bz)) + droop * (u * ll) + cross * (hw * lw * 0.5 * side)
                p += out * (0.012 * (1.0 - u))
                lv.append(tuple(p))
            _mesh_from("vine_leaf", lv, [tuple(range(len(lv)))],
                       random.choice(leaf_mats))


def build_waterweed() -> None:
    """A bunch of long ribbon blades rising 0.9 m from the substrate."""
    random.seed(13)
    tones = [_mat("weed_a", (0.14, 0.32, 0.14), 0.85),
             _mat("weed_b", (0.10, 0.26, 0.12), 0.88),
             _mat("weed_c", (0.19, 0.38, 0.17), 0.82)]

    for i in range(16):
        ang = random.uniform(0, math.tau)
        rad = 0.17 * math.sqrt(random.random())
        ox, oy = math.cos(ang) * rad, math.sin(ang) * rad * 0.8
        blade_len = random.uniform(0.55, 0.92)
        width = random.uniform(0.020, 0.034)
        lean = random.uniform(-0.16, 0.16)
        twist = random.uniform(0, math.tau)
        seg = 12
        verts, faces = [], []
        for s in range(seg + 1):
            t = s / seg
            z = blade_len * t
            # blades curl away from their base and taper near the tip
            cx = ox + lean * t * t + 0.02 * math.sin(t * 3.1 + twist)
            cy = oy + 0.015 * math.sin(t * 2.4 + twist * 1.7)
            w = width * max(0.04, 1.0 - t ** 1.5)
            verts += [(cx - w, cy, z), (cx + w, cy, z)]
            if s:
                a = (s - 1) * 2
                faces.append((a, a + 1, a + 3, a + 2))
        _mesh_from("weed", verts, faces, random.choice(tones))


def build_fallen_leaves() -> None:
    """A 1.0 x 0.9 x 0.12 m scatter of dry leaves, stacked into a loose pile."""
    random.seed(17)
    tones = [_mat("leaf_a", (0.36, 0.18, 0.06), 0.85),
             _mat("leaf_b", (0.46, 0.26, 0.08), 0.85),
             _mat("leaf_c", (0.28, 0.14, 0.05), 0.88),
             _mat("leaf_d", (0.52, 0.34, 0.12), 0.83)]

    for _ in range(220):
        ang = random.uniform(0, math.tau)
        rad = 0.46 * math.sqrt(random.random())
        cx, cy = math.cos(ang) * rad, math.sin(ang) * rad * 0.9
        ll = random.uniform(0.055, 0.105)
        lw = ll * random.uniform(0.42, 0.58)
        rotz = random.uniform(0, math.tau)
        # leaves pile up: most sit low, a few ride on top of the layer below
        lift = random.uniform(0.0, 0.10) * (1.0 - rad / 0.52) ** 0.7
        tilt = random.uniform(0.0, 0.45)
        pts = [(0.0, 0.0), (0.30, 0.5), (0.68, 0.36), (1.0, 0.0),
               (0.68, -0.36), (0.30, -0.5)]
        verts = []
        for sx, sy in pts:
            px, py = sx * ll, sy * lw
            # cup the blade around its midrib, then tilt and spin in place
            pz = lift + (abs(py) / max(lw, 1e-6)) * 0.012 + px * math.sin(tilt)
            rx = px * math.cos(rotz) - py * math.sin(rotz)
            ry = px * math.sin(rotz) + py * math.cos(rotz)
            verts.append((cx + rx, cy + ry, pz))
        _mesh_from("leaf", verts, [tuple(range(len(pts)))], random.choice(tones))


def build_wallet() -> None:
    """A 0.12 x 0.10 x 0.03 m folded leather wallet, the one slot no CC0
    library had (Grab3D has handbags, Poly Haven has suitcases, neither has a
    wallet).  Small enough that a beveled body plus a fold seam and a strap
    reads correctly at scatter distance."""
    leather = _mat("wallet_leather", (0.19, 0.095, 0.05), 0.85, spec=0.15)
    edge = _mat("wallet_edge", (0.30, 0.16, 0.09), 0.8, spec=0.15)
    stitch = _mat("wallet_stitch", (0.58, 0.45, 0.30), 0.9)
    clasp = _mat("wallet_clasp", (0.42, 0.34, 0.16), 0.35, metallic=0.7)

    bpy.ops.mesh.primitive_cube_add(size=1, location=(0, 0, 0.013))
    body = bpy.context.object
    body.scale = (0.12, 0.10, 0.026)
    bev = body.modifiers.new("wallet_bevel", "BEVEL")
    bev.width, bev.segments = 0.0035, 3
    bpy.ops.object.modifier_apply(modifier=bev.name)
    _assign(body, leather)
    bpy.ops.object.shade_smooth()

    # slightly darker upper flap, offset so the fold is legible from above
    bpy.ops.mesh.primitive_cube_add(size=1, location=(0, 0.023, 0.027))
    flap = bpy.context.object
    flap.scale = (0.116, 0.050, 0.004)
    bev2 = flap.modifiers.new("flap_bevel", "BEVEL")
    bev2.width, bev2.segments = 0.0015, 2
    bpy.ops.object.modifier_apply(modifier=bev2.name)
    _assign(flap, edge)

    # leather strap crossing the fold + a small metal clasp
    bpy.ops.mesh.primitive_cube_add(size=1, location=(0.0, 0.0, 0.029))
    strap = bpy.context.object
    strap.scale = (0.016, 0.102, 0.003)
    _assign(strap, edge)
    bpy.ops.mesh.primitive_cylinder_add(vertices=12, radius=0.006, depth=0.003,
                                        location=(0.0, 0.0, 0.032))
    _assign(bpy.context.object, clasp)

    # stitch dots along the two long edges
    for yy in (-0.040, -0.026, -0.012, 0.002, 0.040):
        for xx in (-0.054, 0.054):
            sp = _sphere(0.0012, (xx, yy, 0.0265), scale=(1, 1, 0.6), subdiv=1)
            _assign(sp, stitch)


BUILDERS = {
    "moss_patch": build_moss_patch,
    "icicle": build_icicle,
    "mushroom": build_mushroom,
    "vine": build_vine,
    "waterweed": build_waterweed,
    "fallen_leaves": build_fallen_leaves,
    "wallet": build_wallet,
}


# -------------------------------------------------------------- post-process
def _tri_count(obj) -> int:
    obj.data.calc_loop_triangles()
    return len(obj.data.loop_triangles)


def _bounds(obj):
    bpy.context.view_layer.update()
    pts = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
    lo = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    hi = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    return lo, hi


def _look_at(obj, target: Vector):
    obj.rotation_euler = (target - obj.location).to_track_quat("-Z", "Y").to_euler()


def _render(scene, preview_path: str, size: float, height: float) -> str:
    scene.render.resolution_x = 512
    scene.render.resolution_y = 512
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "JPEG"
    scene.render.image_settings.quality = 88
    scene.render.filepath = preview_path
    # AgX (the 4.x default) washes saturated base colours out to pastel, which
    # makes a moss carpet read as pale mint.  These previews are for eyeballing
    # asset identity, so keep the authored colour.
    try:
        scene.view_settings.view_transform = "Standard"
        scene.view_settings.look = "None"
        scene.view_settings.exposure = 0.0
    except Exception:  # noqa: BLE001 - older builds may not expose it
        pass
    world = bpy.data.worlds.new("sf_preview_world")
    scene.world = world
    world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    if bg:
        bg.inputs[0].default_value = (0.52, 0.54, 0.57, 1.0)
        bg.inputs[1].default_value = 1.0

    cam_data = bpy.data.cameras.new("sf_cam")
    cam = bpy.data.objects.new("sf_cam", cam_data)
    scene.collection.objects.link(cam)
    scene.camera = cam
    cam_data.type = "ORTHO"
    cam_data.ortho_scale = max(size * 1.35, height * 1.1)
    centre = Vector((0.0, 0.0, height * 0.5))
    dist = max(size, height) * 4.0
    cam.location = (dist * 0.75, -dist * 1.0, dist * 0.45)
    _look_at(cam, centre)

    # Fixed-watt lamps at a distance proportional to size overexpose tiny
    # props: a 12 cm wallet lit like a 60 cm moss patch renders pure white.
    # Keep illuminance constant below 0.6 m, leave larger assets untouched.
    light_scale = min(1.0, (max(size, height) / 0.6) ** 2)
    for pos, energy in (((dist, -dist, dist * 1.1), 320.0 * light_scale),
                        ((-dist * 0.9, -dist * 0.5, dist * 0.5), 110.0 * light_scale)):
        light_data = bpy.data.lights.new("sf_light", "AREA")
        light_data.energy = energy
        light_data.size = max(size, height) * 1.5
        light = bpy.data.objects.new("sf_light", light_data)
        light.location = pos
        scene.collection.objects.link(light)
        _look_at(light, centre)

    for engine in ("BLENDER_EEVEE_NEXT", "BLENDER_EEVEE", "BLENDER_WORKBENCH"):
        try:
            scene.render.engine = engine
            bpy.ops.render.render(write_still=True)
            return engine
        except Exception:  # noqa: BLE001
            continue
    return "none"


def main() -> int:
    args = _args()
    kind = _opt(args, "--kind")
    out = _opt(args, "--out")
    preview = _opt(args, "--preview")
    report = _opt(args, "--report")
    faces = int(_opt(args, "--faces", "20000"))
    height = float(_opt(args, "--height", "1.0"))

    result = {"ok": False, "error": ""}
    try:
        bpy.ops.wm.read_factory_settings(use_empty=True)
        if kind not in BUILDERS:
            raise RuntimeError("未知 kind：" + str(kind))
        BUILDERS[kind]()

        meshes = [o for o in bpy.context.scene.objects if o.type == "MESH"]
        if not meshes:
            raise RuntimeError("没有生成网格")
        for obj in bpy.context.scene.objects:
            obj.select_set(False)
        for obj in meshes:
            obj.select_set(True)
        bpy.context.view_layer.objects.active = meshes[0]
        if len(meshes) > 1:
            bpy.ops.object.join()
        obj = bpy.context.view_layer.objects.active

        before = _tri_count(obj)
        if kind in ("moss_patch", "fallen_leaves"):
            _break_up_surface(obj, 0.020, 0.006)
            before = _tri_count(obj)
        if before > faces:
            mod = obj.modifiers.new("sf_decimate", "DECIMATE")
            mod.decimate_type = "COLLAPSE"
            mod.ratio = max(0.002, float(faces) / float(before))
            mod.use_collapse_triangulate = True
            bpy.ops.object.modifier_apply(modifier=mod.name)
        after = _tri_count(obj)

        bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
        lo, hi = _bounds(obj)
        obj.location = (-(lo.x + hi.x) / 2.0, -(lo.y + hi.y) / 2.0, -lo.z)
        bpy.ops.object.transform_apply(location=True, rotation=False, scale=False)

        lo, hi = _bounds(obj)
        scale = height / max(hi.z - lo.z, 1e-6)
        obj.scale = (scale, scale, scale)
        bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)

        lo, hi = _bounds(obj)
        dims = hi - lo

        bpy.ops.export_scene.gltf(
            filepath=out,
            export_format="GLB",
            use_selection=False,
            export_apply=True,
            export_cameras=False,
            export_lights=False,
        )
        engine = _render(bpy.context.scene, preview, max(dims.x, dims.y), float(dims.z))
        result = {
            "ok": True,
            "faces": after,
            "faces_before": before,
            "verts": len(obj.data.vertices),
            "height": round(float(dims.z), 3),
            "footprint": [round(float(dims.x), 3), round(float(dims.y), 3)],
            "materials": len(obj.data.materials),
            "render_engine": engine,
        }
    except Exception as exc:  # noqa: BLE001
        result = {"ok": False, "error": str(exc)[:400]}

    if report:
        with open(report, "w", encoding="utf-8") as fh:
            json.dump(result, fh, ensure_ascii=False, indent=2)
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
