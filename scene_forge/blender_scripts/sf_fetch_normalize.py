"""Normalise a downloaded (external) mesh into a SceneForge library asset.

Called by ``scene_forge.asset_fetch`` through::

    blender -b --factory-startup --python sf_fetch_normalize.py -- \
        --src model.gltf --out model.glb --preview preview.jpg \
        --report report.json --faces 40000 --height 7.5 --label 阔叶树

What it does, in order:

1. import the glTF (textures resolve relative to the .gltf file)
2. join every mesh into one object so a single decimate is enough
3. collapse-decimate down to ``--faces`` triangles when the source is denser
4. normalise the transform: centred on XY, base sitting on z=0, scaled to
   ``--height`` metres (the runtime re-scales per instance, this is the base)
5. export a self-contained GLB with textures embedded
6. render a 512 px preview on a neutral grey backdrop

Nothing here touches an existing library entry: ``asset_fetch`` decides where
the outputs land and refuses to overwrite unless ``--force`` is used.
"""
from __future__ import annotations

import json
import math
import sys

import bpy
from mathutils import Vector


def _args() -> list[str]:
    argv = sys.argv
    return argv[argv.index("--") + 1:] if "--" in argv else []


def _opt(args: list[str], key: str, default=None):
    return args[args.index(key) + 1] if key in args else default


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
    """Render a preview, degrading to Workbench if EEVEE cannot start."""

    def setup_common():
        scene.render.resolution_x = 512
        scene.render.resolution_y = 512
        scene.render.resolution_percentage = 100
        scene.render.film_transparent = False
        scene.render.image_settings.file_format = "JPEG"
        scene.render.image_settings.quality = 88
        scene.render.filepath = preview_path
        world = bpy.data.worlds.new("sf_preview_world")
        scene.world = world
        world.use_nodes = True
        bg = world.node_tree.nodes.get("Background")
        if bg:
            bg.inputs[0].default_value = (0.52, 0.54, 0.57, 1.0)
            bg.inputs[1].default_value = 1.0

    setup_common()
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

    # Lamps sit at a distance proportional to the asset size; a small prop
    # otherwise receives the same wattage as a tree and blows out to white.
    light_scale = min(1.0, (max(size, height) / 0.6) ** 2)
    for pos, energy in (((dist, -dist, dist * 1.1), 900.0 * light_scale),
                        ((-dist * 0.9, -dist * 0.5, dist * 0.5), 320.0 * light_scale)):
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
        except Exception:  # noqa: BLE001 - headless GL is dodgy, try the next one
            continue
    return "none"


def main() -> int:
    args = _args()
    src = _opt(args, "--src")
    out = _opt(args, "--out")
    preview = _opt(args, "--preview")
    report = _opt(args, "--report")
    faces = int(_opt(args, "--faces", "40000"))
    height = float(_opt(args, "--height", "1.0"))

    result = {"ok": False, "error": ""}
    try:
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.import_scene.gltf(filepath=src)

        meshes = [o for o in bpy.context.scene.objects if o.type == "MESH"]
        if not meshes:
            raise RuntimeError("导入后没有网格对象")
        for obj in bpy.context.scene.objects:
            obj.select_set(False)
        for obj in meshes:
            obj.select_set(True)
        bpy.context.view_layer.objects.active = meshes[0]
        if len(meshes) > 1:
            bpy.ops.object.join()
        obj = bpy.context.view_layer.objects.active

        before = _tri_count(obj)
        if before > faces:
            ratio = max(0.002, float(faces) / float(before))
            mod = obj.modifiers.new("sf_decimate", "DECIMATE")
            mod.decimate_type = "COLLAPSE"
            mod.ratio = ratio
            mod.use_collapse_triangulate = True
            bpy.ops.object.modifier_apply(modifier=mod.name)
        after = _tri_count(obj)

        bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
        lo, hi = _bounds(obj)
        dims = hi - lo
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
            export_image_format="JPEG",
            export_jpeg_quality=82,
        )

        engine = _render(bpy.context.scene, preview, max(dims.x, dims.y), float(dims.z))
        result = {
            "ok": True,
            "faces": after,
            "faces_before": before,
            "verts": len(obj.data.vertices),
            "height": round(float(dims.z), 3),
            "footprint": [round(float(dims.x), 3), round(float(dims.y), 3)],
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
