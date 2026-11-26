import bpy, json
bpy.ops.wm.open_mainfile(filepath=r"E:\学习资料\其他\研究\model-build\projects\p20261125-f1xjwd\integrated\scene.blend")
rows = []
for o in bpy.data.objects:
    if o.type != "MESH":
        continue
    rows.append({"name": o.name, "kind": str(o.get("sf_kind")), "label": str(o.get("sf_label")),
                 "mats": [m.name for m in o.data.materials if m],
                 "dims": [round(v, 2) for v in o.dimensions]})
with open(r"E:\学习资料\其他\研究\model-build\scene_dump.json", "w", encoding="utf-8") as fh:
    fh.write(json.dumps(rows, ensure_ascii=False, indent=1))
print("PROBE_DONE")
