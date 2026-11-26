"""Visual harness for the facade components (run inside Blender).

    blender -b -P tests/render_components.py -- <out_dir>

Builds one parametric shell per style with a small opening set, lights it like a
hero shot and renders three PNGs. This is deliberately independent of the full
six-step pipeline: a detail change to components.py can be judged in ~20 s
instead of re-running a project.
"""
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scene_forge", "blender_scripts"))

import bpy  # noqa: E402
from mathutils import Vector  # noqa: E402

import sf_blender as sf  # noqa: E402


def clear():
    sf.reset_scene()


def shell_for(style, x):
    return {
        "cx": x, "cy": 0.0, "width": 9.0, "depth": 6.4, "base_z": 0.0,
        "storeys": [3.4, 3.6], "wall": 0.24, "roof": "gable", "roof_rise": 1.9,
        "style": style,
        "openings": [
            {"side": "front", "along": -2.2, "width": 1.3, "height": 1.5, "sill": 0.95, "storey": 0},
            {"side": "front", "along": 0.6, "width": 1.1, "height": 2.2, "sill": 0.0, "storey": 0},
            {"side": "front", "along": 2.4, "width": 1.3, "height": 1.5, "sill": 0.95, "storey": 0},
            {"side": "front", "along": -2.2, "width": 1.3, "height": 1.5, "sill": 0.95, "storey": 1},
            {"side": "front", "along": 0.6, "width": 1.3, "height": 1.5, "sill": 0.95, "storey": 1},
            {"side": "front", "along": 2.4, "width": 1.3, "height": 1.5, "sill": 0.95, "storey": 1},
            {"side": "right", "along": 0.0, "width": 1.2, "height": 1.4, "sill": 0.95, "storey": 0},
            {"side": "right", "along": 0.0, "width": 1.2, "height": 1.4, "sill": 0.95, "storey": 1},
        ],
    }


def setup_render(out, width=960, height=640):
    scene = bpy.context.scene
    scene.render.engine = "BLENDER_EEVEE_NEXT"
    scene.render.resolution_x = width
    scene.render.resolution_y = height
    scene.render.resolution_percentage = 100
    scene.render.film_transparent = False
    scene.render.image_settings.file_format = "PNG"
    scene.render.filepath = out
    scene.view_settings.view_transform = "AgX"
    try:
        scene.view_settings.look = "AgX - Medium High Contrast"
    except Exception:
        pass
    scene.view_settings.exposure = 1.1
    try:
        scene.eevee.taa_render_samples = 48
    except Exception:
        pass
    try:
        scene.eevee.use_raytracing = True
    except Exception:
        pass
    world = scene.world or bpy.data.worlds.new("World")
    scene.world = world
    world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    if bg:
        bg.inputs[0].default_value = (0.36, 0.45, 0.56, 1.0)
        bg.inputs[1].default_value = 1.1


def add_lights(target, radius):
    sun_data = bpy.data.lights.new("Sun", "SUN")
    sun_data.energy = 4.2
    sun_data.angle = math.radians(2.0)
    sun_data.color = (1.0, 0.86, 0.68)
    sun = bpy.data.objects.new("Sun", sun_data)
    bpy.context.scene.collection.objects.link(sun)
    sun.rotation_euler = (math.radians(58), 0, math.radians(-38))
    fill_data = bpy.data.lights.new("Fill", "AREA")
    fill_data.energy = 420 * max(1.0, radius / 8.0) ** 2
    fill_data.size = radius * 1.6
    fill_data.color = (0.62, 0.74, 1.0)
    fill = bpy.data.objects.new("Fill", fill_data)
    bpy.context.scene.collection.objects.link(fill)
    fill.location = Vector(target) + Vector((-radius * 1.2, radius * 1.1, radius * 0.9))
    fill.rotation_euler = (Vector(target) - fill.location).to_track_quat("-Z", "Y").to_euler()


def add_camera(target, radius, height, angle_deg=38.0, fov=46.0):
    cam_data = bpy.data.cameras.new("Cam")
    cam_data.lens_unit = "FOV"
    cam_data.angle = math.radians(fov)
    cam = bpy.data.objects.new("Cam", cam_data)
    bpy.context.scene.collection.objects.link(cam)
    a = math.radians(angle_deg)
    dist = radius * 2.55
    cam.location = Vector(target) + Vector((math.sin(a) * dist, math.cos(a) * dist, height))
    cam.rotation_euler = (Vector(target) - cam.location).to_track_quat("-Z", "Y").to_euler()
    bpy.context.scene.camera = cam


def main():
    args = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    out_dir = args[0] if args else os.path.join(ROOT, "temp", "component_shots")
    os.makedirs(out_dir, exist_ok=True)
    clear()
    styles = [("rustic", -10.5), ("townhouse", 0.0), ("industrial", 10.5)]
    made = 0
    for style, x in styles:
        objs = sf.build_shell(shell_for(style, x), None)
        made += len(objs)
        print("SHELL", style, len(objs), "objects", sum(len(o.data.polygons) for o in objs if o.type == "MESH"))
        for o in objs:
            if o.type == "MESH" and max(o.dimensions) > 5.5:
                print("  BIG", o.name, [round(v, 2) for v in o.dimensions],
                      [round(v, 2) for v in o.location])
    # street furniture: fence, lamp, crates, planter, puddle
    sf.scatter_dressing([shell_for(style, x) for style, x in styles], None, 7)
    # ground first: prepare_meshes() below adds the vertex-colour wear attribute
    # to every mesh in the scene, and a ground created afterwards would render black
    bpy.ops.mesh.primitive_plane_add(size=80, location=(0, 0, -0.01))
    ground = bpy.context.active_object
    ground.data.materials.append(sf.make_material("stone", None))
    # vertex colours (aging/wear) must exist before rendering, otherwise the
    # wear node samples pure black and the whole scene goes dark
    sf.prepare_meshes(1.0, print)
    made += 1
    setup_render(os.path.join(out_dir, "components.png"))
    sf.cinematic_finish()
    add_lights((0, 0, 4), 16.0)
    add_camera((0, 0, 3.2), 16.5, 3.0, angle_deg=34.0, fov=50.0)
    bpy.ops.render.render(write_still=True)
    # close-up on the rustic facade
    add_camera((-10.5, 0, 3.6), 5.0, 2.0, angle_deg=18.0, fov=44.0)
    bpy.context.scene.render.filepath = os.path.join(out_dir, "facade_closeup.png")
    bpy.ops.render.render(write_still=True)
    # roof close-up: tile courses must read as overlapping rows, not a texture
    add_camera((-10.5, 1.6, 8.2), 2.2, 9.6, angle_deg=26.0, fov=42.0)
    bpy.context.scene.render.filepath = os.path.join(out_dir, "roof_closeup.png")
    bpy.ops.render.render(write_still=True)
    print("COMPONENT_SHOTS_DONE", made)


main()
