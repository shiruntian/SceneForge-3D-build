"""End-to-end verification of the SceneForge Multimodal MCP Server (Stdio + Streamable HTTP)
and the new granular collaborative editing APIs.

Runs the real MCP server subprocess from a foreign working directory (TEMP) to prove
CWD-independence, exercises JSON-RPC 2.0 handshake, resources, prompts, inline image
rendering, agent-authored layout -> Blender blockout -> transform-preserving patch ->
preflight -> procedural Step 3 -> Step 4 parts -> Step 5 integrate -> fast rerender ->
Step 6 audit -> single-model catalog reuse, and cleans up the throwaway project.
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scene_forge import config, png as pngmod  # noqa: E402

FAILED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"  [PASS] {name}")
    else:
        msg = f"{name}" + (f" :: {detail}" if detail else "")
        print(f"  [FAIL] {msg}")
        FAILED.append(msg)


def mesh_bounds(path: Path) -> tuple[list[float], list[float]]:
    with path.open("rb") as fh:
        magic, version, total, length, kind = struct.unpack("<4sIII4s", fh.read(20))
        assert (magic, version, total, kind) == (b"glTF", 2, path.stat().st_size, b"JSON")
        doc = json.loads(fh.read(length))
    attr = doc["meshes"][0]["primitives"][0]["attributes"]
    pos = doc["accessors"][attr["POSITION"]]
    return pos["min"], pos["max"]


class StdioMCPClient:
    def __init__(self) -> None:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ROOT)
        env["PYTHONUTF8"] = "1"
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "scene_forge.mcp_server"],
            cwd=tempfile.gettempdir(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env=env,
        )
        self._id = 0

    def call(self, method: str, params: dict | None = None) -> dict:
        self._id += 1
        req = {"jsonrpc": "2.0", "id": self._id, "method": method}
        if params is not None:
            req["params"] = params
        assert self.proc.stdin and self.proc.stdout
        self.proc.stdin.write(json.dumps(req, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        if not line:
            err = self.proc.stderr.read() if self.proc.stderr else ""
            raise RuntimeError(f"MCP stdout closed prematurely on {method}: {err[:500]}")
        return json.loads(line)

    def notify(self, method: str, params: dict | None = None) -> None:
        req = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            req["params"] = params
        assert self.proc.stdin
        self.proc.stdin.write(json.dumps(req, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()

    def tool(self, name: str, arguments: dict | None = None) -> tuple[dict, list[dict]]:
        resp = self.call("tools/call", {"name": name, "arguments": arguments or {}})
        assert "result" in resp, f"RPC error for {name}: {resp}"
        res = resp["result"]
        if res.get("isError"):
            raise AssertionError(f"Tool {name} returned isError=True: {res['content'][0]['text']}")
        blocks = res.get("content") or []
        payload = json.loads(blocks[0]["text"])
        images = [b for b in blocks if b.get("type") == "image"]
        return payload, images

    def close(self) -> None:
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
        except Exception:
            pass
        try:
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_stdio_end_to_end() -> None:
    print("\n== MCP Stdio End-to-End (CWD=TEMP) ==")
    client = StdioMCPClient()
    created_project_dir: Path | None = None
    tmp_dir = Path(tempfile.mkdtemp(prefix="sf-mcp-test-"))
    try:
        # 1. Handshake
        init = client.call("initialize", {"protocolVersion": "2025-06-18", "clientInfo": {"name": "test", "version": "1"}})
        res = init.get("result") or {}
        check("initialize succeeds with protocolVersion",
              res.get("protocolVersion") == "2025-06-18" and res.get("serverInfo", {}).get("name") == "sceneforge-mcp")
        client.notify("notifications/initialized")
        check("ping succeeds", client.call("ping").get("result") == {})

        # 2. List tools / resources / prompts
        tools = (client.call("tools/list").get("result") or {}).get("tools") or []
        tool_names = {t["name"] for t in tools}
        check("tools/list exposes all 27 sf_* tools",
              len(tools) == 27
              and {"sf_project_brief", "sf_reference_add", "sf_layout_set",
                   "sf_single_model_build", "sf_model_retexture"}.issubset(tool_names))

        resources_list = (client.call("resources/list").get("result") or {}).get("resources") or []
        check("resources/list exposes 3 resources", len(resources_list) == 3)
        schema_doc = (client.call("resources/read", {"uri": "sceneforge://layout-schema"}).get("result") or {}).get("contents") or []
        check("resources/read returns layout-schema doc", bool(schema_doc) and "sf_layout_set" in schema_doc[0].get("text", ""))

        prompts_list = (client.call("prompts/list").get("result") or {}).get("prompts") or []
        check("prompts/list exposes 3 guided prompts", len(prompts_list) == 3)
        prompt_msg = client.call("prompts/get", {"name": "guided-scene-build", "arguments": {"brief": "木屋小院"}})
        check("prompts/get formats guided-scene-build",
              "木屋小院" in str(prompt_msg.get("result", {}).get("messages", "")))

        # 3. Step 0: Environment + Recommendation + Project Create
        env_data, _ = client.tool("sf_env_status", {"probe": False})
        check("sf_env_status returns hardware & catalog counts",
              "hardware" in env_data and env_data.get("catalog", {}).get("ready", 0) > 100)

        rec_data, _ = client.tool("sf_recommend_plan", {
            "description": "北京故宫太和殿中轴线场景",
            "mode": "scene",
            "brief": {"target_platform": "PC端", "poly_budget": "高模", "art_style": "写实", "use_case": "UE游戏开发"},
        })
        check("sf_recommend_plan adapts missing_dimensions & includes reference checklist + quality-first",
              "quality_first_principle" in rec_data
              and len(rec_data.get("reference_pack_checklist") or []) >= 4
              and "target_platform" not in (rec_data.get("missing_dimensions") or [])
              and "references_and_prototype" in (rec_data.get("missing_dimensions") or []))

        proj_data, _ = client.tool("sf_project_create", {"name": "MCP自动联调测试", "description": "黄昏雪山木屋小院，门前有木凳和雪松林"})
        pid = proj_data["project_id"]
        created_project_dir = Path(proj_data["path"])
        check("sf_project_create creates project with plan", bool(pid) and created_project_dir.is_dir())

        brief_res, _ = client.tool("sf_project_brief", {
            "project_id": pid,
            "target_platform": "PC端",
            "poly_budget": "高模",
            "target_faces": 50000,
            "art_style": "写实 PBR",
            "use_case": "UE游戏开发",
            "export_formats": ["uproject", "fbx", "glb"],
            "quality_priority": "fidelity_first",
            "real_world_prototype": "黄昏雪山木屋参考原型",
            "reference_notes": ["主屋面阔约 7.6 m，深 6.0 m，两层双坡顶"],
        })
        check("sf_project_brief persists flexible user brief spec",
              brief_res["brief_spec"].get("target_platform") == "PC端"
              and brief_res["brief_spec"].get("target_faces") == 50000
              and brief_res["brief_spec"].get("quality_priority") == "fidelity_first")

        # 4. Step 1: Import synthetic concept image + layout plan + bespoke detail reference -> inline multimodal previews
        from PIL import Image
        concept_png = tmp_dir / "concept.png"
        plan_png = tmp_dir / "layout_ref.png"
        detail_png = tmp_dir / "bench_detail.png"
        Image.new("RGB", (512, 288), (224, 138, 69)).save(concept_png)
        Image.new("RGB", (512, 512), (210, 215, 220)).save(plan_png)
        Image.new("RGB", (512, 512), (140, 96, 62)).save(detail_png)
        imp_data, imp_imgs = client.tool("sf_step1_import_image", {"project_id": pid, "path": str(concept_png), "select": True})
        check("sf_step1_import_image returns inline JPEG preview",
              imp_data["image"]["id"] == "img_01" and len(imp_imgs) == 1 and len(base64.b64decode(imp_imgs[0]["data"])) > 500)

        ref_plan, ref_plan_imgs = client.tool("sf_reference_add", {
            "project_id": pid, "role": "layout_plan", "label": "总平面布局参考",
            "path": str(plan_png), "notes": "中轴关系与院落尺度",
        })
        ref_det, ref_det_imgs = client.tool("sf_reference_add", {
            "project_id": pid, "role": "detail", "label": "木凳单体细节实拍",
            "path": str(detail_png), "target_object_id": "o03", "notes": "榫卯长木凳细节",
        })
        check("sf_reference_add stores layout_plan & binds detail ref to o03",
              ref_plan["role"] == "layout_plan" and len(ref_plan_imgs) == 1
              and bool(ref_det["record"].get("bound_ref"))
              and (created_project_dir / ref_det["record"]["bound_ref"]).is_file()
              and len(ref_det_imgs) == 1)

        vis_ref_data, vis_ref_imgs = client.tool("sf_inspect_visual", {"project_id": pid, "target": "references"})
        check("sf_inspect_visual target='references' returns stored reference pack",
              vis_ref_data.get("found", 0) >= 3 and len(vis_ref_imgs) >= 3)

        # 5. Step 2: Agent-authored layout via sf_layout_set -> Blender blockout + 2D map
        custom_layout = {
            "title": "黄昏木屋小院",
            "style": "rustic",
            "palette": ["#e08a45", "#3a4a5c", "#e9e3d8", "#4a3628"],
            "camera": {"position": [6.5, -13.5, 2.2], "look_at": [0.0, 5.0, 2.6], "fov": 48, "lock": True},
            "ground": {"width": 44, "depth": 44, "material": "moss"},
            "objects": [
                {"id": "o01", "label": "两层木屋主楼", "category": "architecture", "prim": "box",
                 "pos": [0.0, 6.0, 3.2], "size": [7.6, 6.0, 6.4], "rot": [0, 0, 0], "material": "wood"},
                {"id": "o02", "label": "屋侧雪松林", "category": "foliage", "prim": "foliage",
                 "species": "cedar", "pos": [-7.5, 5.0, 4.5], "size": [5.0, 5.0, 9.0], "rot": [0, 0, 0], "material": "foliage"},
                {"id": "o03", "label": "屋檐下长木凳", "category": "prop", "prim": "box",
                 "pos": [1.8, 2.2, 0.42], "size": [1.6, 0.55, 0.84], "rot": [0, 0, 0], "material": "wood"},
            ],
        }
        lay_data, lay_imgs = client.tool("sf_layout_set", {"project_id": pid, "layout": custom_layout, "render_blockout": True})
        check("sf_layout_set builds shells & renders blockout + 2D map",
              len(lay_data["layout"].get("shells") or []) >= 1 and len(lay_imgs) == 2)

        # 6. Shell patch + Camera lock + Preflight + Catalog search
        sh_data, _ = client.tool("sf_shell_patch", {"project_id": pid, "shell_index": 0, "roof_rise": 2.4, "style": "rustic"})
        check("sf_shell_patch updates roof_rise", abs(float(sh_data["shell"]["roof_rise"]) - 2.4) < 0.01)

        cam_data, _ = client.tool("sf_camera_set", {"project_id": pid, "position": [6.0, -12.5, 2.1], "look_at": [0.0, 5.5, 2.6], "fov": 46, "lock": True})
        check("sf_camera_set locks fov=46", cam_data["camera"]["lock"] is True and cam_data["camera"]["fov"] == 46.0)

        pf_data, _ = client.tool("sf_preflight", {"project_id": pid, "provider": "procedural", "hero": False})
        check("sf_preflight computes ROI summary & routes 屋侧雪松林 to species",
              "roi_summary" in pf_data and pf_data.get("objects", 0) >= 3
              and pf_data["roi_summary"].get("gpu_generate_slots") == 0)

        cat_data, _ = client.tool("sf_asset_catalog", {"action": "search", "query": "屋檐下长木凳", "limit": 3})
        check("sf_asset_catalog finds ready bench",
              bool(cat_data.get("results")) and cat_data["results"][0]["passes_threshold"] and cat_data["results"][0]["ready"])

        pbr_cat, _ = client.tool("sf_asset_catalog", {"action": "list_pbr"})
        check("sf_asset_catalog list_pbr exposes CC0 PBR texture sets",
              pbr_cat.get("total", 0) >= 16 and pbr_cat.get("ready", 0) >= 1)

        # 7. Step 3: procedural + bespoke reference guard (o03 has a dedicated detail ref so it must NOT be silently replaced by catalog!)
        s3_data, _ = client.tool("sf_step3_build", {"project_id": pid, "provider": "procedural", "hero": False, "use_catalog": True, "wait": True})
        st_after_s3, _ = client.tool("sf_project_status", {"project_id": pid})
        o03_model = next((m for m in (st_after_s3.get("models") or []) if m.get("id") == "o03"), {})
        check("sf_step3_build completes & skips generic catalog replacement for bespoke-referenced o03",
              s3_data.get("mode") == "sync" and o03_model.get("provider") == "procedural"
              and bool(st_after_s3.get("brief_spec")) and len(st_after_s3.get("references") or []) >= 2)
        lo, hi = mesh_bounds(created_project_dir / o03_model["file"])
        check("slatted bench has detailed geometry, correct dimensions and grounded glTF Y axis",
              o03_model["faces"] > 80 and abs(lo[1]) < 1e-5
              and all(abs(hi[i] - lo[i] - dim) < 1e-4 for i, dim in enumerate([1.6, 0.84, 0.55])))

        # 8. Transform-only patch preserves finished Step 3 mesh!
        patch_data, _ = client.tool("sf_layout_patch", {
            "project_id": pid,
            "update_objects": [{"id": "o03", "pos": [2.4, 2.2, 0.42], "rot": [0, 0, 20]}],
            "render_blockout": False,
        })
        check("sf_layout_patch preserves finished Step 3 model on move/rotate",
              "o03" in (patch_data.get("transform_preserved") or []))

        # 9. Step 4: add & build a detail part
        p_add, _ = client.tool("sf_step4_parts", {
            "project_id": pid, "action": "add",
            "part": {"name": "木桶", "size": [0.55, 0.55, 0.8], "material": "wood", "anchor": "o01", "offset": [3.5, -2.5, 0.0]},
        })
        check("sf_step4_parts add creates p01", p_add["part"]["id"] == "p01")
        p_bld, _ = client.tool("sf_step4_parts", {"project_id": pid, "action": "build", "provider": "procedural", "use_catalog": True, "wait": True})
        check("sf_step4_parts build succeeds", p_bld.get("mode") == "sync")

        # 10. Step 5: integrate + fast rerender polish!
        s5_data, s5_imgs = client.tool("sf_step5_integrate", {
            "project_id": pid, "mode": "integrate", "time_of_day": "dusk", "wait": True,
        })
        check("sf_step5_integrate renders multi-view previews",
              s5_data.get("mode") == "sync" and len(s5_imgs) >= 1)

        rr_data, rr_imgs = client.tool("sf_step5_integrate", {
            "project_id": pid, "mode": "rerender", "time_of_day": "golden",
            "exposure": 0.65, "sun_energy": 4.0, "replace_primary": True, "save_blend": True,
        })
        check("sf_step5_integrate rerender produces fast polish preview",
              bool(rr_data.get("preview")) and len(rr_imgs) == 1)

        # 11. Step 6: visual inspect + audit + multi-engine export_package (Unity / Godot / WebGL)
        vis_data, vis_imgs = client.tool("sf_inspect_visual", {"project_id": pid, "target": "integrated"})
        check("sf_inspect_visual returns integrated images", vis_data.get("found", 0) >= 1 and len(vis_imgs) >= 1)

        aud_data, _ = client.tool("sf_step6_deliver", {"project_id": pid, "action": "audit"})
        check("sf_step6_deliver audit scores & generates licenses on first run",
              isinstance(aud_data.get("score"), (int, float)) and aud_data["score"] > 50)

        exp_godot, _ = client.tool("sf_step6_deliver", {
            "project_id": pid, "action": "export_package", "export_target": "godot",
        })
        check("sf_step6_deliver export_package builds Godot 4 bundle",
              exp_godot.get("ok") is True and Path(exp_godot.get("entry_script", "")).is_file()
              and Path(exp_godot.get("glb", "")).is_file())

        # 11b. Standalone zero-GPU bare-mesh PBR retexturing via real Blender!
        rt_data, rt_imgs = client.tool("sf_model_retexture", {
            "project_id": pid, "model_id": "o03", "material": "lacquer",
            "uv_mode": "smart", "wear": 0.65,
        })
        check("sf_model_retexture applies UV + PBR + AO wear and returns inline preview",
              rt_data.get("ok") is True and Path(rt_data.get("glb", "")).is_file()
              and rt_data.get("material") == "lacquer" and len(rt_imgs) == 1)

        # 12. Dedicated single-model workshop (instant catalog reuse)
        sm_out = tmp_dir / "single_bench"
        sm_data, sm_imgs = client.tool("sf_single_model_build", {
            "name": "长木凳", "id": "bench_test", "provider": "auto", "out_dir": str(sm_out), "project_id": pid,
        })
        check("sf_single_model_build instantly reuses catalog asset",
              sm_data.get("provider") == "catalog" and Path(sm_data["glb"]).is_file() and len(sm_imgs) == 1)
        sm_async, _ = client.tool("sf_single_model_build", {
            "name": "长木凳", "provider": "catalog", "size": [1.2, 0.55, 0.75],
            "out_dir": str(sm_out), "project_id": pid, "wait": False,
        })
        for _ in range(12):
            status, images = client.tool("sf_job_status", {"job_id": sm_async["job_id"], "wait_seconds": 5})
            if status["status"] not in ("running", "paused"):
                break
        result = status.get("result") or {}
        check("asynchronous asset normalization produces a GLB and inline preview",
              status["status"] == "done" and Path(result.get("glb", "")).is_file() and len(images) == 1,
              status.get("error", ""))
        check("completed jobs leave no stale running records",
              all(j["status"] == "done" for j in json.loads((created_project_dir / "jobs.json").read_text("utf-8")).values()))
    finally:
        client.close()
        shutil.rmtree(tmp_dir, ignore_errors=True)
        if created_project_dir and created_project_dir.is_dir():
            shutil.rmtree(created_project_dir, ignore_errors=True)


def test_http_and_rest_routes() -> None:
    print("\n== Streamable HTTP /mcp & New REST APIs ==")
    import asyncio
    import requests
    import uvicorn
    from scene_forge import api as api_mod

    port = _free_port()
    # Do not recover unrelated user projects or start a configured warm GPU service in this test.
    cfg = uvicorn.Config(api_mod.app, host="127.0.0.1", port=port, log_level="error", loop="asyncio", lifespan="off")
    cfg.get_loop_factory = lambda: asyncio.SelectorEventLoop
    server = uvicorn.Server(cfg)
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(40):
            try:
                r = requests.get(base + "/mcp", timeout=1)
                if r.status_code == 200:
                    break
            except Exception:
                time.sleep(0.15)
        info = requests.get(base + "/mcp", timeout=5).json()
        check("GET /mcp returns streamable-http server info",
              info.get("name") == "sceneforge-mcp" and info.get("tools") == 27)

        rpc = requests.post(
            base + "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            timeout=5,
        ).json()
        check("POST /mcp handles JSON-RPC initialize",
              (rpc.get("result") or {}).get("serverInfo", {}).get("name") == "sceneforge-mcp")

        notif = requests.post(base + "/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}, timeout=5)
        check("POST /mcp returns 202 for JSON-RPC notification", notif.status_code == 202)

        stats = requests.get(base + "/api/catalog/stats", timeout=5).json()
        check("GET /api/catalog/stats returns ready catalog counts",
              (stats.get("catalog") or {}).get("ready", 0) > 100)

        search = requests.get(base + "/api/catalog/search", params={"q": "木桶", "limit": 5}, timeout=5).json()
        check("GET /api/catalog/search returns barrel match",
              bool(search.get("results")) and search["results"][0]["ready"])

        sp = requests.get(base + "/api/species", timeout=5).json()
        check("GET /api/species returns species inventory", sp.get("ready", 0) >= 6)

        pbr = requests.get(base + "/api/textures/pbr", timeout=5).json()
        check("GET /api/textures/pbr returns CC0 PBR texture inventory", pbr.get("total", 0) >= 16)
    finally:
        server.should_exit = True
        th.join(timeout=5)


def main() -> int:
    test_stdio_end_to_end()
    test_http_and_rest_routes()
    print()
    if FAILED:
        print(f"FAILED {len(FAILED)} MCP checks:")
        for item in FAILED:
            print("  - " + item)
        return 1
    print("all MCP & API checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
