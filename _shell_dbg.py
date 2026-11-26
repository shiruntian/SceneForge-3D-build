import bpy, sys, json
sys.path.insert(0, r"E:\学习资料\其他\研究\model-build\scene_forge\blender_scripts")
import sf_blender as sf
sf.reset_scene()
shell = json.loads(sys.argv[-1])
made = sf.build_shell(shell, None)
print("MADE", len(made))
for o in made:
    print("  ", o.name, [round(v,2) for v in o.location], [round(v,2) for v in o.dimensions])
