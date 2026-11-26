import bpy, sys, json, math
sys.path.insert(0, r"E:\学习资料\其他\研究\model-build\scene_forge\blender_scripts")
import sf_blender as sf
sf.reset_scene()
shell = {"cx":0,"cy":0,"width":5.0,"depth":4.4,"base_z":0,"storeys":[3.0],"wall":0.24,"roof":"gable","roof_rise":1.32,"openings":[]}
made = sf.build_shell(shell, None)
print("MADE", len(made))
for o in made:
    if o.name.startswith("ROOF") or o.name.startswith("RIDGE"):
        print("  ", o.name, "loc", [round(v,2) for v in o.location], "rot", [round(math.degrees(v),1) for v in o.rotation_euler], "dim", [round(v,2) for v in o.dimensions])
