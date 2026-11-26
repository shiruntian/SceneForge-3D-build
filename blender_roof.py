import bpy
from mathutils import Vector
bpy.ops.wm.open_mainfile(filepath=r"E:\学习资料\其他\研究\model-build\projects\p20261125-f1xjwd\integrated\scene.blend")
scene = bpy.context.scene
keep = {"ROOF_gable"}
for o in bpy.data.objects:
    if o.type == "MESH" and o.name not in keep:
        o.hide_render = True
cam = scene.camera
target = Vector((0.0, 0.0, 5.2))
loc = Vector((9.0, -9.0, 9.0))
cam.location = loc
cam.rotation_euler = (target - loc).to_track_quat("-Z", "Y").to_euler()
scene.render.resolution_x = 800
scene.render.resolution_y = 600
scene.render.filepath = r"E:\学习资料\其他\研究\model-build\roof_only.jpg"
bpy.ops.render.render(write_still=True)
roof = bpy.data.objects.get("ROOF_gable")
print("roof verts", len(roof.data.vertices), "polys", len(roof.data.polygons), "uv", [l.name for l in roof.data.uv_layers])
print("ROOF_DONE")
