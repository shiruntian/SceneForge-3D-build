import sys, os, bpy
sys.path.insert(0, r"E:\学习资料\其他\研究\model-build\scene_forge\blender_scripts")
import sf_blender as m
bpy.ops.wm.read_factory_settings(use_empty=True)
for kind in ("terrain", "plateau", "ridge", "slope"):
    obj = m.make_terrain("T_" + kind, 24, 18, 6, kind, 7, top_z=8 if kind == "plateau" else 6)
    zs = [v.co.z for v in obj.data.vertices]
    print("TERRAIN", kind, "verts", len(obj.data.vertices), "faces", len(obj.data.polygons),
          "z", round(min(zs), 2), round(max(zs), 2))
print("TERRAIN_OK")
