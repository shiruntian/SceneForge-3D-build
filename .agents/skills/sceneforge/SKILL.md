---
name: sceneforge
description: Use SceneForge (铸景) for an explicitly requested SceneForge operation, an existing SceneForge project, or a highly detailed 3D asset whose visible sculpted or organic features are difficult to reproduce with code. Skip it for ordinary 3D work, geometric models, distant props, unnoticeable details and speed-first previews.
---

# SceneForge 铸景

## 先判断是否需要调用

- 默认用宿主的建模能力处理规则结构、重复构件、简单道具、远景、快速预演。能用代码得到同样画面时，直接建模，无需探测环境、建工程或启动服务。
- 看最终镜头和实际用途。近景能看清的复杂雕刻、风化纹理或不规则有机轮廓，且代码难以还原时，才把难件单独交给铸景。可旋转展示的单体按用户能放大的近景判断。若用户指定铸景、某个生成器或已有工程，遵循其范围。
- 例如古建院落中，柱网、台阶和屋面用参数化结构，远处石狮直接建模或复用。只有推到面部仍能看到鬃毛与雕纹且代码效果不足的石狮，才考虑图生 3D。
- 读取已有需求，只有会改变结果的关键信息缺失时才询问。按需核实真实原型的尺寸、视角、材料和出处。无需每阶段重新确认。

## 独立单体

1. 用 `sceneforge-mcp` 的 `sf_asset_catalog(action="search", query=..., include_previews=true)` 检查可能匹配的资产。只在轮廓、时代、材质和精度契合时复用。严格按图还原的物件可以直接跳过通用库。
2. 确需高精生成时用 `sf_env_status(probe=true)` 核对 Blender、显存和权重。服务未启动和权重缺失要区分。8 GB 显存逐件处理，先做最能影响画面的一个。避免并发、全场重算或为了探测而加载权重。云端处理、收费或上传参考资料须有用户授权。
3. 用 `sf_single_model_build`。普通库件用 `provider="catalog"`。图生模型明确传 `provider="trellis"`、本地 `ref_image`、实际尺寸 `size=[宽,深,高]`（米）、合适的 `faces`、`strict_assets=true`、`wait=false`。自动模式只查库或生成程序化几何。省略 `id` 会创建独立输出，指定同名文件会覆盖。结果需交付到当前工作区时传绝对 `out_dir`。
4. 保持 MCP 会话，使用 `sf_job_status(job_id=..., wait_seconds=15)` 直到终态。完成时检查 `result.glb` 和预览，结合参考核对轮廓、尺度、背面、贴图和薄片。失败先查原因，只重做问题件。不要把占位几何或未经验证的贴图当作高精成品。

## 场景及已有工程

- 已有工程先读 `sf_project_status` 和相关的 `sf_inspect_visual`。只需要单个资产时无需创建场景。新场景用 `sf_project_create`、`sf_project_brief` 保存关键要求，`sf_reference_add` 导入主图、布局图或细节图。
- 读取 `sceneforge://layout-schema`，按米制、Z 向上、物体中心坐标和角度制写 `sf_layout_set`（建筑外壳支持 `rustic` / `townhouse` / `industrial` / `classical_cn` / `modern` 与 20+ PBR 材质预设）。用白模检查尺度和构图，先通过 `sf_layout_patch`、`sf_shell_patch`、`sf_camera_set` 修正。
- 用 `sf_preflight` 核对缺件和成本，传与 `sf_step3_build` 一致的生成器及对象范围。默认程序化建模、关闭 AI 主建筑。需要按图精建的单件用 `sf_reference_add(role="detail", target_object_id="o03", ...)` 绑定，再指定 `provider="trellis", model_ids=["o03"], hero=false, wait=false`（8 GB 显存下 Hunyuan3D 本地纹理已废弃，勿启用）。任意裸模可用 `sf_model_retexture` 零显存秒级展 UV + 绑定内置或 Poly Haven CC0 PBR 贴图（可先用 `sf_asset_catalog(action="fetch_pbr")` 拉取），必要时用 `sf_model_import` 导入外部资产。零件用 `sf_step4_parts` 局部处理。
- 用 `sf_step5_integrate` 融合，检查多视角图。只改机位或光线用 `mode="rerender"`。用 `sf_step6_deliver(action="audit")` 检查交付项，按要求输出 UE 工程（`prepare_ue`）、或用 `export_package` 一键打包 Unity / Godot / WebGL / Universal 交付包。核实实际文件、许可和待解决的问题。

工具名、参数和示例见 [MCP 速查](references/mcp-tools.md)。面数预算与精修建议见 [建模选型](references/roi-playbook.md)。若宿主暂未挂载工具，可用已运行的本地工作台 `http://127.0.0.1:8770/mcp` 或从仓库根目录以 `python -m scene_forge.mcp_server` 建立持久 stdio 会话。
