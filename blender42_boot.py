import bpy, addon_utils, json, os
report = {"enabled": False, "server_running": False, "error": None}
try:
    addon_utils.enable("dsh_blender_bridge", default_set=True)
    report["enabled"] = True
except Exception as exc:
    report["error"] = "enable: " + str(exc)

def _start():
    try:
        bpy.ops.dshbb.start_server()
    except Exception as exc:
        report["error"] = (report["error"] or "") + " | start: " + str(exc)
    try:
        srv = getattr(bpy.types, "dshbb_server", None)
        report["server_running"] = bool(srv and srv.running)
    except Exception:
        pass
    with open(r"E:\学习资料\其他\研究\model-build\blender42_boot.json", "w", encoding="utf-8") as fh:
        fh.write(json.dumps(report, ensure_ascii=False))
    return None

bpy.app.timers.register(_start, first_interval=1.5)
