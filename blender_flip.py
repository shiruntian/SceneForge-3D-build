import bpy, math
from mathutils import Vector
bpy.ops.wm.open_mainfile(filepath=r"E:\学习资料\其他\研究\model-build\projects\p20261125-f1xjwd\integrated\scene.blend")
scene = bpy.context.scene
cam = scene.camera
print("camera", cam.name if cam else None, cam.location[:] if cam else None)
target = Vector((0.0, 0.0, 2.6))
# opposite side: +X / +Y
loc = Vector((22.0, 18.0, 8.0))
cam.location = loc
cam.rotation_euler = (target - loc).to_track_quat("-Z", "Y").to_euler()
scene.render.resolution_x = 960
scene.render.resolution_y = 540
scene.render.filepath = r"E:\学习资料\其他\研究\model-build\flip_side.jpg"
bpy.ops.render.render(write_still=True)
print("FLIP_DONE")
