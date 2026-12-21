"""Blender worker: batch-build procedural / modular catalog assets as GLB.

Invoked headless::

    blender.exe -b --python sf_proc_assets.py -- <manifest.json>

manifest.json::

    {
      "out_dir": "assets/library/catalog",
      "textures": {"wood": ".../wood_grain_mat/albedo.png", ...},
      "items": [{"id": "step", "shape": {...}, "material": "stone",
                 "size": [1.2, 0.35, 0.18], "label": "台阶"}]
    }

Writes ``<out_dir>/<id>/model.glb`` and a ``_result.json`` summary. Every
primitive is joined into one mesh, recentered on XY with its lowest point at
z=0, and textured from the 2D catalog materials so a brick is not a flat grey
box.
"""
from __future__ import annotations

import json
import math
import os
import sys
import traceback
from pathlib import Path

import bpy
from mathutils import Vector

BASE_COLORS = {
    "wood": (0.42, 0.27, 0.15, 1.0),
    "brick": (0.55, 0.25, 0.18, 1.0),
    "stone": (0.46, 0.46, 0.44, 1.0),
    "concrete": (0.52, 0.52, 0.50, 1.0),
    "metal": (0.55, 0.58, 0.62, 1.0),
    "plastic": (0.72, 0.24, 0.12, 1.0),
    "glass": (0.78, 0.86, 0.90, 1.0),
    "fabric": (0.44, 0.36, 0.30, 1.0),
    "paper": (0.68, 0.60, 0.46, 1.0),
    "dirt": (0.30, 0.22, 0.15, 1.0),
    "grass": (0.26, 0.42, 0.18, 1.0),
    "foliage": (0.24, 0.40, 0.20, 1.0),
    "rubber": (0.12, 0.12, 0.13, 1.0),
    "ceramic": (0.86, 0.85, 0.80, 1.0),
    "wax": (0.90, 0.86, 0.74, 1.0),
    "asphalt": (0.18, 0.18, 0.19, 1.0),
    "plaster": (0.80, 0.78, 0.72, 1.0),
    "sand": (0.72, 0.64, 0.46, 1.0),
    "water": (0.32, 0.55, 0.68, 1.0),
    "ice": (0.76, 0.88, 0.94, 1.0),
    "emissive": (0.30, 0.85, 0.95, 1.0),
    "grime": (0.25, 0.22, 0.18, 1.0),
    "rust": (0.52, 0.26, 0.12, 1.0),
    "moss": (0.24, 0.38, 0.20, 1.0),
}
METALLIC = {"metal", "glass"}

TEXTURE_FOR = {
    "wood": "wood_grain_mat", "brick": "brick_wall_mat", "metal": "metal_mat",
    "concrete": "concrete_mat", "stone": "concrete_mat", "dirt": "dirt_mat",
    "plaster": "concrete_mat", "asphalt": "concrete_mat", "sand": "dirt_mat",
    "grass": "leaf_texture", "foliage": "leaf_texture", "moss": "leaf_texture",
    "rust": "dirt_mat",
}


# ----------------------------------------------------------------- scene utils
def clear_scene() -> None:
    """Remove objects only.

    Materials and their image datablocks must stay alive: ``mat_cache`` keeps
    one material per name across the whole batch and is reused for every item.
    Deleting them here would leave stale StructRNA references and every item
    after the first would fail with "StructRNA of type Material has been
    removed".
    """
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)


def material_for(name: str, cache: dict, textures: dict) -> object:
    if name in cache:
        return cache[name]
    m = bpy.data.materials.new("MAT_" + name)
    m.use_nodes = True
    bsdf = m.node_tree.nodes.get("Principled BSDF")
    color = BASE_COLORS.get(name, (0.55, 0.55, 0.55, 1.0))
    bsdf.inputs["Base Color"].default_value = color
    bsdf.inputs["Roughness"].default_value = 0.35 if name in METALLIC else 0.78
    bsdf.inputs["Metallic"].default_value = 0.75 if name in METALLIC else 0.0
    key = TEXTURE_FOR.get(name)
    path = textures.get(key or "")
    if path and os.path.isfile(path):
        try:
            node = m.node_tree.nodes.new("ShaderNodeTexImage")
            node.image = bpy.data.images.load(path)
            m.node_tree.links.new(node.outputs["Color"], bsdf.inputs["Base Color"])
        except Exception:
            pass
    cache[name] = m
    return m


def _assign(obj, mat) -> object:
    if mat is not None:
        obj.data.materials.append(mat)
    return obj


def box(name, dims, loc=(0, 0, 0), mat=None, rot=None):
    bpy.ops.mesh.primitive_cube_add(size=1.0, location=loc)
    o = bpy.context.object
    o.name = name
    o.dimensions = dims
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    if rot:
        o.rotation_euler = rot
    return _assign(o, mat)


def cylinder(name, r, depth, loc=(0, 0, 0), mat=None, verts=24, rot=None):
    bpy.ops.mesh.primitive_cylinder_add(vertices=verts, radius=r, depth=depth, location=loc)
    o = bpy.context.object
    o.name = name
    if rot:
        o.rotation_euler = rot
    return _assign(o, mat)


def cone(name, r, h, loc=(0, 0, 0), mat=None, r2=0.0, verts=24):
    bpy.ops.mesh.primitive_cone_add(vertices=verts, radius1=r, radius2=r2, depth=h, location=loc)
    o = bpy.context.object
    o.name = name
    return _assign(o, mat)


def sphere(name, r, loc=(0, 0, 0), mat=None):
    bpy.ops.mesh.primitive_uv_sphere_add(segments=16, ring_count=10, radius=r, location=loc)
    o = bpy.context.object
    o.name = name
    return _assign(o, mat)


def torus(name, r, tube, loc=(0, 0, 0), mat=None, rot=None):
    bpy.ops.mesh.primitive_torus_add(major_segments=32, minor_segments=10,
                                     major_radius=r, minor_radius=tube, location=loc)
    o = bpy.context.object
    o.name = name
    if rot:
        o.rotation_euler = rot
    return _assign(o, mat)


def plane(name, w, d, loc=(0, 0, 0), mat=None, upright=False):
    bpy.ops.mesh.primitive_plane_add(size=1.0, location=loc)
    o = bpy.context.object
    o.name = name
    o.dimensions = (w, d, 1.0) if not upright else (w, 1.0, d)
    if upright:
        o.rotation_euler[0] = math.pi / 2
    bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)
    return _assign(o, mat)


def wedge(name, w, d, h, mat=None):
    verts = [(-w / 2, -d / 2, 0), (w / 2, -d / 2, 0),
             (-w / 2, d / 2, 0), (w / 2, d / 2, 0),
             (-w / 2, d / 2, h), (w / 2, d / 2, h)]
    faces = [(0, 1, 3, 2), (2, 3, 5, 4), (0, 2, 4), (1, 5, 3), (0, 4, 5, 1)]
    mesh = bpy.data.meshes.new(name + "_mesh")
    mesh.from_pydata(verts, [], faces)
    mesh.update()
    o = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(o)
    return _assign(o, mat)


def along_x(o):
    o.rotation_euler[1] = math.pi / 2
    return o


# ------------------------------------------------------------------- builders
def build(shape: dict, mat) -> list:
    p = dict(shape)
    prim = p.get("prim", "box")
    parts: list = []

    def B(*a, **kw):
        parts.append(box(*a, mat=mat, **kw))

    def C(*a, **kw):
        parts.append(cylinder(*a, mat=mat, **kw))

    def T(*a, **kw):
        parts.append(torus(*a, mat=mat, **kw))

    if prim == "box":
        dims = p.get("dims") or [1, 1, 1]
        B("body", dims, rot=(0, 0, math.pi / 2) if p.get("rotate") else None)
        if p.get("buttons"):
            for i in range(3):
                C("btn%d" % i, 0.018, 0.02,
                  (-0.08 + i * 0.08, -dims[1] / 2 - 0.01, 0.02), verts=12,
                  rot=(math.pi / 2, 0, 0))
        if p.get("hollow"):
            B("rim", [dims[0], dims[1], 0.02], (0, 0, dims[2] / 2))
    elif prim == "cylinder":
        r, d = p.get("r", 0.2), p.get("depth", 1.0)
        C("body", r, d, (0, 0, d / 2), verts=p.get("verts", 24))
        if p.get("cap"):
            C("cap", r * 0.45, d * 0.08, (0, 0, d + d * 0.04), verts=16)
    elif prim == "cone":
        parts.append(cone("body", p.get("r", 0.2), p.get("h", 0.7),
                          (0, 0, p.get("h", 0.7) / 2), mat))
        B("base", [p.get("r", 0.2) * 2.4, p.get("r", 0.2) * 2.4, 0.03])
    elif prim == "sphere":
        parts.append(sphere("body", p.get("r", 0.3), (0, 0, p.get("r", 0.3)), mat))
    elif prim == "torus":
        T("body", p.get("r", 0.25), p.get("tube", 0.04),
          (0, 0, p.get("tube", 0.04)))
    elif prim == "plane":
        parts.append(plane("body", p.get("w", 1.0), p.get("d", 1.0),
                           mat=mat, upright=bool(p.get("upright"))))
    elif prim == "wedge":
        parts.append(wedge("body", p.get("w", 2.0), p.get("d", 2.0),
                           p.get("h", 0.8), mat))
    elif prim == "pipe":
        L, r = p.get("length", 2.0), p.get("r", 0.12)
        parts.append(along_x(cylinder("tube", r, L, (0, 0, r + 0.02), mat, verts=24)))
        for i, x in enumerate((-L / 2 + 0.06, L / 2 - 0.06)):
            parts.append(along_x(cylinder("collar%d" % i, r * 1.25, 0.07,
                                          (x, 0, r + 0.02), mat, verts=24)))
    elif prim == "elbow":
        L, r = p.get("length", 0.4), p.get("r", 0.1)
        parts.append(along_x(cylinder("seg1", r, L, (-L / 2, 0, r), mat, verts=20)))
        C("seg2", r, L, (L / 2, 0, r + L / 2), verts=20)
        parts.append(sphere("joint", r * 1.2, (0, 0, r), mat))
    elif prim == "flange":
        r = p.get("r", 0.2)
        C("disc", r, p.get("thickness", 0.06), (0, 0, p.get("thickness", 0.06) / 2),
          verts=32)
        for i in range(int(p.get("holes", 8))):
            a = math.tau * i / int(p.get("holes", 8))
            C("bolt%d" % i, r * 0.07, p.get("thickness", 0.06) * 1.3,
              (math.cos(a) * r * 0.78, math.sin(a) * r * 0.78,
               p.get("thickness", 0.06) / 2), verts=8)
    elif prim == "valve":
        r = p.get("r", 0.22)
        C("stem", r * 0.22, p.get("h", 0.55), (0, 0, p.get("h", 0.55) / 2), verts=16)
        T("wheel", r, r * 0.11, (0, 0, p.get("h", 0.55)))
        B("base", [r * 1.6, r * 1.6, 0.08])
    elif prim == "drum":
        r, h = p.get("r", 0.3), p.get("h", 0.9)
        C("body", r, h, (0, 0, h / 2), verts=32)
        for i, z in enumerate((h * 0.22, h * 0.78)):
            T("rib%d" % i, r * 1.02, 0.02, (0, 0, z))
    elif prim == "gear":
        r, t = p.get("r", 0.24), p.get("thickness", 0.08)
        C("body", r * 0.82, t, (0, 0, t / 2), verts=32)
        for i in range(int(p.get("teeth", 16))):
            a = math.tau * i / int(p.get("teeth", 16))
            B("tooth%d" % i, [r * 0.24, r * 0.22, t],
              (math.cos(a) * r * 0.9, math.sin(a) * r * 0.9, t / 2))
        C("bore", r * 0.22, t * 1.2, (0, 0, t / 2), verts=16)
    elif prim == "heatsink":
        w, d, h = p.get("w", 0.4), p.get("d", 0.3), p.get("h", 0.2)
        B("base", [w, d, h * 0.18])
        for i in range(int(p.get("fins", 8))):
            x = -w / 2 + (i + 0.5) * w / int(p.get("fins", 8))
            B("fin%d" % i, [w / int(p.get("fins", 8)) * 0.35, d * 0.95, h * 0.82],
              (x, 0, h * 0.18 + h * 0.41))
    elif prim == "grille":
        w, d = p.get("w", 0.6), p.get("d", 0.6)
        B("frame0", [w, 0.035, 0.05], (0, -d / 2, 0.025))
        B("frame1", [w, 0.035, 0.05], (0, d / 2, 0.025))
        B("frame2", [0.035, d, 0.05], (-w / 2, 0, 0.025))
        B("frame3", [0.035, d, 0.05], (w / 2, 0, 0.025))
        for i in range(int(p.get("bars", 6))):
            y = -d / 2 + (i + 1) * d / (int(p.get("bars", 6)) + 1)
            B("bar%d" % i, [w * 0.94, 0.018, 0.03], (0, y, 0.03))
    elif prim == "louvre":
        w, h = p.get("w", 0.6), p.get("h", 0.6)
        B("frame", [w, 0.04, h], (0, 0, h / 2))
        for i in range(int(p.get("slats", 6))):
            z = (i + 0.5) * h / int(p.get("slats", 6))
            B("slat%d" % i, [w * 0.9, 0.055, 0.018], (0, -0.03, z),
              rot=(math.radians(28), 0, 0))
    elif prim == "pallet":
        w, d, h = p.get("w", 1.2), p.get("d", 0.8), p.get("h", 0.15)
        for i in range(3):
            B("blockrow%d" % i, [0.12, d, h * 0.55],
              (-w / 2 + 0.1 + i * (w - 0.2) / 2, 0, h * 0.275))
        for i in range(5):
            x = -w / 2 + (i + 0.5) * w / 5
            B("slat%d" % i, [w / 5 * 0.82, d, h * 0.3], (x, 0, h * 0.85))
    elif prim == "stairs":
        w = p.get("w", 1.2)
        n = int(p.get("steps", 6))
        rise, run = p.get("rise", 0.18), p.get("run", 0.32)
        for i in range(n):
            B("step%d" % i, [w, run, rise * (i + 1)],
              (0, -n * run / 2 + (i + 0.5) * run, rise * (i + 1) / 2))
    elif prim == "railing":
        L, h = p.get("length", 2.0), p.get("h", 1.0)
        for x in (-L / 2, L / 2):
            C("post", 0.03, h, (x, 0, h / 2), verts=12)
        for z in (h * 0.45, h * 0.95):
            parts.append(along_x(cylinder("rail", 0.022, L, (0, 0, z), mat, verts=12)))
        if p.get("balusters"):
            for i in range(9):
                x = -L / 2 + (i + 0.5) * L / 9
                C("bal%d" % i, 0.012, h * 0.9, (x, 0, h * 0.45), verts=8)
    elif prim == "fence":
        L, h = p.get("length", 2.0), p.get("h", 1.2)
        for x in (-L / 2, L / 2):
            B("post", [0.1, 0.1, h], (x, 0, h / 2))
        for z in (h * 0.35, h * 0.75):
            B("rail", [L, 0.06, 0.12], (0, 0, z))
    elif prim == "mesh":
        w, h = p.get("w", 2.0), p.get("h", 1.6)
        for x in (-w / 2, w / 2):
            C("post", 0.035, h, (x, 0, h / 2), verts=10)
        for i in range(9):
            x = -w / 2 + i * w / 8
            parts.append(along_x(cylinder("diag", 0.004, w * 0.9,
                                          (0, 0, h * 0.1 + i * h * 0.1), mat, verts=6)))
        B("top", [w, 0.03, 0.03], (0, 0, h))
    elif prim == "streetlamp":
        h = p.get("h", 6.0)
        C("pole", 0.07, h, (0, 0, h / 2), verts=16)
        parts.append(along_x(cylinder("arm", 0.045, 1.0, (0.5, 0, h), mat, verts=12)))
        B("head", [0.5, 0.24, 0.12], (0.9, 0, h - 0.06))
    elif prim == "pole":
        h = p.get("h", 7.0)
        C("pole", 0.11, h, (0, 0, h / 2), verts=14)
        if p.get("crossarm"):
            B("arm", [1.2, 0.1, 0.1], (0, 0, h - 0.5))
            for x in (-0.45, 0.45):
                C("ins", 0.05, 0.14, (x, 0, h - 0.35), verts=10)
    elif prim == "signpost":
        w, h = p.get("w", 1.2), p.get("h", 2.4)
        C("post", 0.035, h, (0, 0, h / 2), verts=12)
        parts.append(plane("board", w, h * 0.35, (0, 0.03, h * 0.8),
                           mat, upright=True))
    elif prim == "billboard":
        w, h = p.get("w", 4.0), p.get("h", 3.0)
        parts.append(plane("panel", w, h, (0, 0, h / 2 + 0.6), mat, upright=True))
        for x in (-w * 0.35, w * 0.35):
            C("leg", 0.09, h * 0.5, (x, 0, h * 0.25), verts=12)
    elif prim == "signboard":
        w, h = p.get("w", 0.9), p.get("h", 0.5)
        parts.append(plane("board", w, h, (0, 0, h / 2 + 0.2), mat, upright=True))
        B("bracket", [0.05, 0.3, 0.05], (0, -0.15, h + 0.2))
    elif prim == "urack":
        w, h = p.get("w", 0.8), p.get("h", 0.8)
        parts.append(torus("u", w / 2, 0.022, (0, 0, h / 2), mat,
                           rot=(math.pi / 2, 0, 0)))
    elif prim == "lamp":
        r, h = p.get("r", 0.16), p.get("h", 0.55)
        C("base", r * 0.8, 0.03, (0, 0, 0.015), verts=24)
        C("stem", 0.018, h * 0.6, (0, 0, h * 0.33), verts=12)
        parts.append(cone("shade", r, h * 0.35, (0, 0, h * 0.78), mat, r2=r * 0.55))
    elif prim == "table":
        w, d, h = p.get("w", 1.4), p.get("d", 0.8), p.get("h", 0.75)
        B("top", [w, d, 0.05], (0, 0, h))
        for x in (-w / 2 + 0.06, w / 2 - 0.06):
            for y in (-d / 2 + 0.06, d / 2 - 0.06):
                B("leg", [0.06, 0.06, h], (x, y, h / 2))
    elif prim == "chair":
        w, d, h = p.get("w", 0.45), p.get("d", 0.45), p.get("h", 0.9)
        B("seat", [w, d, 0.05], (0, 0, h * 0.48))
        for x in (-w / 2 + 0.04, w / 2 - 0.04):
            for y in (-d / 2 + 0.04, d / 2 - 0.04):
                B("leg", [0.04, 0.04, h * 0.48], (x, y, h * 0.24))
        B("back", [w, 0.05, h * 0.45], (0, d / 2 - 0.03, h * 0.75))
    elif prim == "stool":
        r, h = p.get("r", 0.2), p.get("h", 0.5)
        C("seat", r, 0.05, (0, 0, h), verts=24)
        for i in range(3):
            a = math.tau * i / 3
            C("leg%d" % i, 0.02, h, (math.cos(a) * r * 0.7,
                                     math.sin(a) * r * 0.7, h / 2), verts=8)
    elif prim == "sofa":
        w, d, h = p.get("w", 1.8), p.get("d", 0.9), p.get("h", 0.85)
        B("base", [w, d, h * 0.45], (0, 0, h * 0.225))
        B("back", [w, 0.18, h * 0.55], (0, d / 2 - 0.09, h * 0.7))
        for x in (-w / 2 + 0.09, w / 2 - 0.09):
            B("arm", [0.18, d, h * 0.35], (x, 0, h * 0.45))
        for x in (-w * 0.22, w * 0.22):
            B("cushion", [w * 0.42, d * 0.8, 0.1], (x, -0.03, h * 0.5))
    elif prim == "bed":
        w, d, h = p.get("w", 2.0), p.get("d", 1.0), p.get("h", 0.9)
        B("frame", [w, d, h * 0.3], (0, 0, h * 0.15))
        B("mattress", [w * 0.96, d * 0.94, 0.18], (0, 0, h * 0.38))
        B("headboard", [w, 0.1, h * 0.9], (0, d / 2, h * 0.45))
    elif prim == "shelf":
        w, d, h = p.get("w", 1.2), p.get("d", 0.5), p.get("h", 2.0)
        for x in (-w / 2, w / 2):
            B("side", [0.04, d, h], (x, 0, h / 2))
        for i in range(int(p.get("tiers", 4))):
            z = (i + 0.5) * h / int(p.get("tiers", 4))
            B("tier%d" % i, [w, d, 0.035], (0, 0, z))
    elif prim == "cabinet":
        w, d, h = p.get("w", 1.0), p.get("d", 0.5), p.get("h", 1.6)
        B("body", [w, d, h], (0, 0, h / 2))
        for x in (-w / 4, w / 4):
            B("door", [w / 2 - 0.03, 0.025, h - 0.08], (x, -d / 2 - 0.012, h / 2))
    elif prim == "tray":
        w, d, h = p.get("w", 2.0), p.get("d", 0.3), p.get("h", 0.15)
        B("base", [w, d, 0.02])
        for y in (-d / 2, d / 2):
            B("wall", [w, 0.02, h], (0, y, h / 2))
        for i in range(3):
            parts.append(along_x(cylinder("cable%d" % i, 0.018, w,
                                          (0, -d / 4 + i * d / 4, h * 0.55),
                                          mat, verts=8)))
    elif prim == "barricade":
        w, h = p.get("w", 1.8), p.get("h", 1.0)
        B("board", [w, 0.08, 0.22], (0, 0, h * 0.7))
        for x in (-w * 0.35, w * 0.35):
            B("leg", [0.07, 0.07, h * 0.8], (x, 0, h * 0.4), rot=(0.18, 0, 0))
            B("foot", [0.35, 0.4, 0.05], (x, 0, 0.025))
    elif prim == "doorframe":
        w, h = p.get("w", 1.0), p.get("h", 2.1)
        for x in (-w / 2, w / 2):
            B("jamb", [0.08, 0.12, h], (x, 0, h / 2))
        B("lintel", [w + 0.08, 0.12, 0.1], (0, 0, h))
        for y in (-0.03, 0.03):
            B("pane", [w - 0.2, 0.02, h * 0.4], (0, y, h * 0.72))
    else:
        B("body", p.get("dims") or [1, 1, 1])
    return [o for o in parts if o is not None]


# --------------------------------------------------------------------- export
def recenter(obj) -> None:
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    # Bake inherited location/rotation/scale from join() into vertices first
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    bpy.context.view_layer.update()
    pts = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
    lo = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    hi = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    centre = (lo + hi) / 2.0
    for v in obj.data.vertices:
        v.co.x -= centre.x
        v.co.y -= centre.y
        v.co.z -= lo.z
    obj.data.update()


def make_one(item: dict, out_dir: Path, textures: dict, mat_cache: dict) -> str:
    clear_scene()
    mat = material_for(item.get("material") or "stone", mat_cache, textures)
    parts = build(item.get("shape") or {}, mat)
    if not parts:
        raise RuntimeError("no geometry produced")
    bpy.ops.object.select_all(action="DESELECT")
    for o in parts:
        o.select_set(True)
    bpy.context.view_layer.objects.active = parts[0]
    if len(parts) > 1:
        bpy.ops.object.join()
    obj = bpy.context.view_layer.objects.active
    obj.name = item["id"]
    recenter(obj)
    dst = out_dir / item["id"]
    dst.mkdir(parents=True, exist_ok=True)
    glb = dst / "model.glb"
    bpy.ops.export_scene.gltf(filepath=str(glb), export_format="GLB",
                              use_selection=False, export_yup=True)
    if not glb.is_file() or glb.stat().st_size < 1024:
        raise RuntimeError("GLB export too small")
    return str(glb)


def main() -> int:
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    if not argv:
        print("usage: blender -b --python sf_proc_assets.py -- <manifest.json>")
        return 2
    manifest = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    out_dir = Path(manifest["out_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)
    textures = manifest.get("textures") or {}
    results, failures = [], []
    cache = {}
    for item in manifest.get("items", []):
        try:
            path = make_one(item, out_dir, textures, cache)
            results.append({"id": item["id"], "ok": True, "glb": path})
            print("built", item["id"], path, flush=True)
        except Exception as exc:  # noqa: BLE001
            failures.append({"id": item["id"], "error": str(exc)[:200]})
            print("FAILED", item["id"], str(exc)[:200], flush=True)
            traceback.print_exc()
    (out_dir / "_result.json").write_text(
        json.dumps({"built": results, "failed": failures}, ensure_ascii=False, indent=2),
        encoding="utf-8")
    print("summary: %d built, %d failed" % (len(results), len(failures)), flush=True)
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
