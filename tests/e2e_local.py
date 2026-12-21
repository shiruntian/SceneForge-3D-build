"""End-to-end run on a throwaway project with free providers (no GPU, no API).

Proves: step 2 builds shells from bodies, step 3/4 model procedurally, step 5
integrates, and a step-2 re-run keeps the models whose geometry did not move.
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scene_forge import config, jobs, pipeline, store  # noqa: E402

DESC = "雪山脚下的木屋，两层，右侧有柴堆和木栅栏，远处是雪松林与山脊，黄昏暖光"


def run(project, settings, step, fn, params=None):
    job = jobs.Job(project, step, "e2e", "端到端测试")
    started = time.time()
    fn(project, settings, params or {}, job)
    return round(time.time() - started, 1)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="sf-e2e-"))
    settings = config.load_settings()
    settings["env"]["projects_root"] = str(tmp)
    settings["steps"]["2"]["provider"] = "none"      # heuristic layout, no vision API
    settings["steps"]["2"]["multi_view"] = False
    settings["steps"]["2"]["layout_selfcheck"] = False
    settings["steps"]["3"]["provider"] = "procedural"
    settings["steps"]["4"]["provider"] = "procedural"
    settings["steps"]["4"]["limit"] = 4
    settings["steps"]["5"]["texture_scheme"] = "procedural"

    project = store.Project.create("端到端测试", DESC, root=tmp)
    scene = project.dir("images/scene")
    scene.mkdir(parents=True, exist_ok=True)
    dummy = scene / "img_01.png"
    dummy.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 1024)
    project.data["selected_image"] = {"id": "img_01", "index": 0, "file": "images/scene/img_01.png",
                                      "width": 1024, "height": 576}
    project.save()

    t2 = run(project, settings, 2, pipeline.run_step2)
    objects = project.data.get("layout", {}).get("objects") or []
    shells = project.data.get("layout", {}).get("shells") or []
    print(f"step2 {t2}s objects={len(objects)} shells={len(shells)}")
    for shell in shells:
        print("   shell from=%s size=%.1fx%.1f storeys=%s openings=%d" % (
            shell.get("from") or "walls", shell.get("width", 0), shell.get("depth", 0),
            shell.get("storeys"), len(shell.get("openings") or [])))
    if not shells:
        print("FAIL: no shell planned")
        return 1
    if not (project.dir("models/blockout") / "blockout.jpg").is_file():
        print("FAIL: blockout preview missing")
        return 1

    t3 = run(project, settings, 3, pipeline.run_step3)
    models = [m for m in project.data.get("models") or [] if m.get("status") == "done"]
    print(f"step3 {t3}s models={len(models)}")
    if not models:
        print("FAIL: no model built")
        return 1

    # re-running step 2 with unchanged geometry must keep those models
    t2b = run(project, settings, 2, pipeline.run_step2)
    kept = [m for m in project.data.get("models") or [] if m.get("status") == "done"]
    print(f"step2 rerun {t2b}s kept models={len(kept)} (was {len(models)})")
    if len(kept) != len(models):
        print("FAIL: a layout re-run threw away usable models")
        return 1

    # moving one object must keep its model and sync the new position (v2 sig),
    # while changing its planned size must invalidate exactly that one model
    layout = project.data["layout"]
    target_id = models[0]["id"]
    moved = next(o for o in layout["objects"] if o["id"] == target_id)
    new_pos = [float(moved["pos"][0]) + 4.0, float(moved["pos"][1]), float(moved["pos"][2])]
    moved["pos"] = list(new_pos)
    project.save()
    pipeline.reconcile_models(project, layout)
    kept_moved = [m for m in project.data.get("models") or [] if m.get("status") == "done"]
    synced = next((m for m in kept_moved if m["id"] == target_id), {})
    print(f"after moving one object: kept={len(kept_moved)}")
    if len(kept_moved) != len(kept) or synced.get("pos") != new_pos:
        print("FAIL: moving an object should keep its model and sync pos")
        return 1

    moved["size"] = [float(moved["size"][0]) + 2.0, float(moved["size"][1]), float(moved["size"][2])]
    project.save()
    pipeline.reconcile_models(project, layout)
    kept2 = [m for m in project.data.get("models") or [] if m.get("status") == "done"]
    print(f"after resizing one object: kept={len(kept2)}")
    if len(kept2) >= len(kept):
        print("FAIL: resizing an object did not invalidate its model")
        return 1

    t4 = run(project, settings, 4, pipeline.run_step4)
    parts = [p for p in project.data.get("parts") or [] if p.get("status") == "done"]
    print(f"step4 {t4}s parts={len(parts)}")

    t5 = run(project, settings, 5, pipeline.run_step5)
    integrated = project.data.get("integrated") or {}
    print(f"step5 {t5}s objects={integrated.get('object_count')} missing={len(integrated.get('missing') or [])}")
    for key in ("blend", "glb", "fbx", "preview"):
        rel = integrated.get(key)
        if not rel or not project.abs(rel).is_file():
            print(f"FAIL: integrated {key} missing")
            return 1

    problems = project.data.get("problems") or []
    print(f"problems reported: {len(problems)}")
    for item in problems[:6]:
        print("   -", item.get("step"), item.get("message")[:90])

    manifest = pipeline.build_engine_manifest(project, settings, {"time_of_day": "dusk"})
    locs = [o["ue_location"] for o in manifest["objects"]]
    bad = [loc for loc in locs if abs(loc[2]) > 50000 or abs(loc[0]) > 20000]
    print(f"engine manifest objects={len(locs)} out-of-range={len(bad)}")
    if bad:
        print("FAIL: implausible UE location", bad[:3])
        return 1

    shutil.rmtree(tmp, ignore_errors=True)
    print("E2E OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
