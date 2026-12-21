# SceneForge MCP 工具、资源与 Prompt 速查表

服务器名：`sceneforge-mcp`（支持 Stdio `python -m scene_forge.mcp_server` 与 Streamable HTTP `POST /mcp`）。

## 一、全部 27 个 MCP 工具

| 分组 | 工具名 | 核心作用 | 是否回传视觉图 |
|---|---|---|---|
| 环境与咨询 | `sf_env_status` | 探测 GPU 显存、Blender/ComfyUI/TRELLIS.2/Hunyuan3D/Tripo/Ollama/UE5 与资产库状态 | 否 |
| 环境与咨询 | `sf_recommend_plan` | 结合当前已收集的 `brief` 输出待灵活澄清的维度、多维参考资料清单（布局图/多视图/细节图）与可见细节的投入建议 | 否 |
| 工程与需求档案 | `sf_project_list` | 列出全部本地工程及六步进度 | 否 |
| 工程与需求档案 | `sf_project_create` | 新建工程（可一并传入 `brief` 需求规格）并返回待澄清维度与规划建议 | 否 |
| 工程与需求档案 | `sf_project_brief` | **读写灵活需求档案**（目标平台、面数预算、`target_faces`、美术风格、使用场景、导出格式、质量优先策略、现实原型、联网考据笔记与定制阶段规划） | 否 |
| 工程与需求档案 | `sf_project_status` | 查看工程完整状态（含 `brief_spec`、参考图包 `references`、步骤、对象、外壳、模型、零件、融合、体检与任务） | 否 |
| 参考资料与审图 | `sf_reference_add` | **多维参考图入库**（支持本地路径 / HTTP(S) 图片 URL / base64；role 可选 `primary`/`layout_plan`/`multi_view`/`elevation`/`detail`/`prototype`；传 `target_object_id` 可直接绑定第 3 步单体参考图并跳过通用库替换） | **是** |
| 参考资料与审图 | `sf_inspect_visual` | 读取并内联返回工程参考包或渲染预览图（`auto`/`references`/`images`/`selected`/`layout_map`/`blockout`/`hero`/`models`/`parts`/`integrated`/`path`） | **是** |
| 任务控制 | `sf_job_status` | 查询异步后台任务进度与日志（`wait_seconds` 0–30 秒短轮询） | 单体完成时是 |
| 任务控制 | `sf_job_control` | 暂停（`pause`）、继续（`resume`）或取消（`cancel`）后台任务 | 否 |
| 第 1 步 概念图 | `sf_step1_generate` | 生成多张场景概念参考图（ComfyUI / 云端 / 占位） | 同步时是 |
| 第 1 步 概念图 | `sf_step1_import_image` | 导入主参考图（支持本地路径 / HTTP(S) URL / base64） | **是** |
| 第 1 步 概念图 | `sf_step1_select` | 选定第 1 步候选图（如 `img_01`） | **是** |
| 第 2 步 布局白模 | `sf_step2_build` | 调内置规划器自动规划布局并搭白模+2D俯视图（自动注入 `aux_uploads` 布局/多视图参考） | **是** |
| 第 2 步 布局白模 | `sf_layout_set` | **多模态智能体直写精确 3D 布局 JSON**，按真实尺度标定、生成 2D 俯视图与 Blender 白模 | **是** |
| 第 2 步 布局白模 | `sf_layout_patch` | 细粒度增/删/改对象、改地面/配色/风格；**仅改 `pos`/`rot` 自动保留已有 3D 模型** | **是** |
| 第 2 步 布局白模 | `sf_shell_patch` | 细粒度修改参数化建筑外壳（`storeys` / `roof` / `roof_rise` / `style` / `openings`） | 否 |
| 第 2 步 布局白模 | `sf_camera_set` | 设置并锁定机位（`position` / `look_at` / `fov` / `lock=true`） | 否 |
| 第 3 步 预检与模型 | `sf_preflight` | 按 provider、hero、use_catalog、model_ids 核对来源和成本 | 否 |
| 第 3 步 预检与模型 | `sf_asset_catalog` | 搜索 192 通用库（`search`）、查统计（`stats`）、拉取 Poly Haven / Grab3D CC0 模型（`fetch_cc0`）或拉取 Poly Haven CC0 PBR 实拍贴图包（`list_pbr` / `fetch_pbr`，0 显存） | 可选 |
| 第 3 步 预检与模型 | `sf_step3_build` | 替换白块为真实 3D 模型（支持 `model_ids` 局部重磨、`hero` 开关、`faces`、`use_catalog`、`force_ai`） | 同步时是 |
| 第 3 步 预检与模型 | `sf_model_import` | 导入外部高精 GLB/FBX/OBJ 到指定对象槽位并保留原生 PBR 材质 | **是** |
| 零显存 PBR 贴图 | `sf_model_retexture` | **零显存裸模上 PBR 材质（~3 秒）**：为工程内 `model_id` 或任意本地裸模自动展 UV（`metric`/`smart`）、绑定内置/Poly Haven CC0/自定义 PBR 贴图与 AO 做旧，导出自包含 PBR GLB/FBX | **是** |
| 单体模型工坊 | `sf_single_model_build` | 独立生成 GLB。auto 仅复用或程序化，ref_image 须显式指定 AI provider | 同步时是 |
| 第 4 步 细节零件 | `sf_step4_parts` | 零件清单管理与建模（`plan` / `add` / `update` / `delete` / `build` / `regenerate`） | 否 |
| 第 5 步 融合打磨 | `sf_step5_integrate` | `mode="integrate"` 全量融合导出；`mode="rerender"` 基于已有 `scene.blend` 秒级微调曝光/镜头/时段/太阳角/天空色 | **是** |
| 第 6 步 体检落地 | `sf_step6_deliver` | `audit` 100 分交付体检与许可清单、`export_package`（Unity/Godot/WebGL/Universal 开箱交付包）、`prepare_ue` / `launch_ue` / `refresh_ue`、`open_blender` | 否 |

## 二、MCP 资源（Resources）

- `sceneforge://env` — 本机显存、服务状态、通用资产库与树种库概览
- `sceneforge://projects` — 全部本地工程清单
- `sceneforge://layout-schema` — 第 2 步 3D 布局 JSON 规范（坐标系、可用 `prim` / `material` / `style` 与示例）

## 三、内置交互 Prompt 模板

- `guided-scene-build(brief)` — 先布局和机位，按需逐件精建
- `guided-single-model(asset_brief)` — 单件精建与预览检查
- `polish-existing-scene(project_id)` — 对照 `brief_spec` 与参考资料包的已有工程深度诊断与打磨

## 四、高频调用示例

### 1) 写入灵活需求规格与考据笔记（`sf_project_brief`）
```json
{
  "project_id": "20261221_xxxx",
  "target_platform": "PC端",
  "poly_budget": "高模（UE5 Nanite 高精度）",
  "target_faces": 80000,
  "art_style": "历史考据写实 PBR",
  "use_case": "UE游戏开发",
  "export_formats": ["uproject", "fbx", "glb"],
  "quality_priority": "fidelity_first",
  "real_world_prototype": "北京故宫太和殿及太和殿广场中轴线",
  "scope_focus": "太和殿主殿 + 三层汉白玉须弥座台基 + 丹陛御路 + 殿前铜狮/鎏金铜缸与广场近景",
  "time_of_day": "golden",
  "reference_notes": [
    "太和殿面阔十一间（约 63.96 m）、进深五间（约 37.2 m），重檐庑殿顶，通高约 35.05 m",
    "三层汉白玉须弥座台基总高约 8.13 m，配三出陛与汉白玉望柱栏板"
  ]
}
```

### 2) 入库多维参考图并绑定单体建模参考（`sf_reference_add`）
```json
{
  "project_id": "20261221_xxxx",
  "role": "detail",
  "label": "太和殿殿前鎏金铜狮特写",
  "url": "https://example.org/forbidden-city-bronze-lion.jpg",
  "notes": "明清铜狮坐姿与须弥座比例，表面古铜做旧光泽",
  "target_object_id": "o04"
}
```

### 3) 秒级视觉打磨（`sf_step5_integrate` rerender）
```json
{
  "project_id": "20261221_xxxx",
  "mode": "rerender",
  "time_of_day": "golden",
  "exposure": 0.55,
  "sun_energy": 4.2,
  "sun_rotation_deg": [68, 0, 38],
  "camera": {"position": [0.0, -42.0, 4.5], "look_at": [0.0, 12.0, 14.0], "fov": 42},
  "replace_primary": true,
  "save_blend": true
}
```

### 4) 有明确近景需求，且代码难以还原的单件

在 `sf_recommend_plan` 中可用 `brief.extra.detail_visible=true` 和 `brief.extra.procedural_sufficient=false` 记录判断。`quality_priority="fast_draft"` 优先轻量路线。确定需要高精生成后再调用 `sf_single_model_build`，示例路径需替换为已有文件。

```json
{
  "name": "雕花铜狮",
  "provider": "trellis",
  "size": [0.24, 0.32, 0.38],
  "ref_image": "E:/references/bronze-lion.png",
  "faces": 30000,
  "strict_assets": true,
  "wait": false
}
```

独立单体无需工程 ID。保留服务进程，调用 `sf_job_status` 轮询返回的 `job_id`，成功后读取 `result.glb` 与预览。命中缓存时 `provider="library"`。要调整造型，可换图或修改 `seed`。
