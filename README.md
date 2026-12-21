# 铸景 SceneForge · 场景铸造台

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB.svg)](requirements.txt)
[![MCP Tools](https://img.shields.io/badge/MCP-27%20Multimodal%20Tools-10B981.svg)](scene_forge/mcp_server.py)
[![Blender 3.6+](https://img.shields.io/badge/Blender-3.6%2B-F5792A.svg)](scene_forge/blender_scripts/sf_core.py)
[![Multi-Engine](https://img.shields.io/badge/Engines-UE5%20%7C%20Unity%20%7C%20Godot%20%7C%20WebGL-0E1128.svg)](scene_forge/providers/exporter.py)
[![8GB VRAM Tested](https://img.shields.io/badge/GPU-8GB%20VRAM%20Tested-76B900.svg)](#显存调度这台机器只有一块-8-gb-卡)

> **Local-first 3D scene & asset pipeline (Blender + TRELLIS.2 / Tripo + CC0 PBR + UE5 / Unity / Godot / WebGL) with a zero-dependency multimodal MCP server (27 tools) and Agent Skill — engineered for 8 GB+ GPUs.**
>
> 把一句场景描述或一组参考资料，按六个可断点、可微调的严格步骤铸成能直接进 **Blender / Unreal Engine 5 / Unity / Godot / WebGL** 的 3D 场景与单体资产，并原生开放给 **Antigravity、Claude、Cursor、Codex、Gemini CLI** 等多模态 AI 智能体调用与视觉打磨。

![SceneForge 实测融合渲染](docs/img/round15_hero.jpg)

---

## 核心特性一览

| 维度 | 能力说明 |
|---|---|
| **多模态 MCP（零依赖）** | 纯 Python 实现 27 个 `sf_*` 工具（同时支持 Stdio 与 Streamable HTTP `/mcp`），内联回传压缩 JPEG 预览图，让大模型亲眼审图并逐轮打磨。 |
| **五大参数化建筑风格 & 20+ PBR 材质** | 覆盖 `rustic`（木石村落）、`townhouse`（欧美街区）、`industrial`（工业赛博）、**`classical_cn`（中式古建：汉白玉须弥座/朱红檐柱/斗拱/琉璃飞檐）** 与 **`modern`（现代玻璃幕墙/铝板竖梃/采光天窗）**，并内置砖/汉白玉/青铜/鎏金/大漆/琉璃瓦/陶土/织物/自发光等 20+ 物理校准材质。 |
| **8 GB 显存实战打磨 & 零显存 PBR 补材质** | 本地 AI 3D 首选 **ComfyUI 原生 TRELLIS.2**（8 GB 显卡原生烘焙 PBR；已废弃 8 GB 跑不动的 Hunyuan3D 本地纹理与畸变正面投影）；新增 **`sf_model_retexture`** 3 秒零显存为任意裸模展 UV + 绑定内置或 Poly Haven CC0 实拍 PBR 贴图（`sf_asset_catalog(action="fetch_pbr")`）。 |
| **反返工细粒度编辑** | `v2:` 几何签名让移动/旋转保留已完成 3D 网格；`sf_reference_add` 可为单个对象/零件/Hero 绑定实拍图；`rerender` 模式几秒微调镜头、曝光、时段与天空色。 |
| **多引擎交付闭环** | 8 维 100 分交付体检 + 自动生成 `licenses.json` 商用许可清单 + 一键生成 **UE5 关卡工程**，或通过 `export_package` 导出带自动导入脚本的 **Unity / Godot 4 / WebGL / Universal** 交付包。 |

---

## 3 分钟快速开始

### 1. 安装依赖（Python 3.12 + Blender 3.6+）
```bash
git clone https://github.com/shiruntian/SceneForge-3D-build.git
cd SceneForge-3D-build
pip install -r requirements.txt
```
复制 [settings.example.json](settings.example.json) 为 `settings.json` 并填写本机 `blender_exe` 路径（未配置 GPU 服务时也可直接跑通本地程序化建模、白模、融合与导出）。

### 2. 启动本地 Web 工作台（同时暴露 `/mcp`）
```bash
python run.py            # 打开 http://127.0.0.1:8770 （MCP HTTP 位于 /mcp）
# Windows 用户也可直接双击 启动.bat（自动优先选择 py -3.12）
```

### 3. 运行自检确认就绪
```bash
python -m unittest discover -s tests -p "test_*_regression.py" -v
python tests/check_all.py
python tests/test_mcp.py
```

### 4. 相关文档导航
- 🔌 **插件与多智能体接入教程（Antigravity / Claude / Cursor / Codex / Gemini CLI）**：[docs/插件与多智能体接入安装教程.md](docs/插件与多智能体接入安装教程.md)
- 🚀 **GitHub 推广、运营与全场景使用方案**：[docs/推广与运营使用方案.md](docs/推广与运营使用方案.md)
- 🤝 **参与贡献与测试规范**：[CONTRIBUTING.md](CONTRIBUTING.md) · 协议：[MIT License](LICENSE)

---

## 多模态 AI 智能体接入（MCP + 按需 Skill + Antigravity 插件）

除了本地 Web 工作台，SceneForge 原生封装为面向多模态大模型与智能体（Antigravity、Claude Desktop / Code、Cursor、Codex、Gemini CLI 等）的 **零依赖 MCP 服务器** 与 **按需 Skill**：

- **Stdio 模式（本地客户端直连）**：
  ```
  py -3.12 -m scene_forge.mcp_server
  ```
- **Streamable HTTP 模式（共享/远程接入）**：
  - 随 `python run.py` 自动挂载在 `http://127.0.0.1:8770/mcp`；
  - 或独立启动：`py -3.12 -m scene_forge.mcp_server --http --port 8771`。
- **配置文件模板**：见根目录 [mcp_config.example.json](mcp_config.example.json) 与详细图文步骤 [docs/插件与多智能体接入安装教程.md](docs/插件与多智能体接入安装教程.md)。
- **内置按需 Skill**：[.agents/skills/sceneforge/SKILL.md](.agents/skills/sceneforge/SKILL.md)（同步可打包为全局 Antigravity 插件 `sceneforge`），遵循清晰的触发边界与执行规范：
  1. **按需介入、避免过度重型化**：常规几何、规则硬表面、远景与快速预演由宿主直接用代码处理；仅在显式指定铸景、维护已有工程，或近景能看清且代码难以还原的复杂雕刻/有机资产时才调用 SceneForge；
  2. **多维参考直通建模**：通过 `sf_project_brief` 固化需求规格，用 `sf_reference_add` 导入主图、总平布局图、多视图或单体细节图；绑定 `target_object_id`（含第 3 步对象、第 4 步零件与 `hero`）后直接驱动定制建模并自动防止通用库覆盖；
  3. **独立异步单体工坊与安全显存调度**：`sf_single_model_build` 支持无工程 ID 异步生成 GLB，由 `sf_job_status` 轮询并内联回传完成预览；本地 3D 生成串行加锁，仅管理本进程拉起的子服务，绝不误杀用户外部服务；
  4. **多模态智能体直写布局与作用域预检**：通过 `sf_layout_set` / `sf_layout_patch` / `sf_shell_patch` / `sf_camera_set` 精排构图与立面（仅移动/旋转对象时保留已完成 3D 网格），用带作用域参数的 `sf_preflight` 核对来源与成本；
  5. **秒级视觉打磨与交付验收**：通过 `sf_step5_integrate(mode="rerender")` 几秒微调曝光、太阳角、时段、天空色与机位，交付前用 `sf_step6_deliver(action="audit")` 做 100 分体检与许可核对。

---

## 最快路径：一键成片

如果你不想逐步选模型：

1. 新建工程，写一句场景描述（例如"雪山脚下的两层木石小屋，石板路，路灯与木栅栏，黄昏"）。
2. 点顶栏 **「一键成片」**。
3. 等它跑完，打开第 6 步的 **「交付体检」** 看分数与下一步清单。

一键成片会按实测显存自动选档（8 GB / 12–16 GB / 24 GB+），决定出图张数与步数、
3D 生成器（优先本地 TRELLIS.2，其次 Hunyuan3D）、规划器与时段；已完成的步骤会跳过，
失败会停下并写清是哪一步、哪个对象、什么原因。最后自动跑交付体检并写出报告。

---

## 交付体检：能不能交，不靠感觉

第 6 步完成后会自动体检，也可以手动点「重新体检」。8 个维度、100 分制、A–D 等级：

| 维度 | 看什么 |
|---|---|
| 完整度 | 六步是否完成、GLB/FBX/Blend 是否都在、清单是否有缺失对象 |
| 真实尺度 | 层高 2.4–4.6 m、门窗收在楼层内、相机高度、有没有巨物/悬空 |
| 几何细节 | 总面数、洞口数量、瓦垄/线脚、街具、程序化占位比例、薄片模型 |
| 材质与贴图 | PBR 套数、GLB 的 UV 覆盖率、材质种类、顶点色老化 |
| 光照与画面 | 时段、雾、HDRI、机位数、引擎侧光照/后处理记录 |
| 引擎交付 | .uproject、预检阻断、UE 导入结果、落位率、Nanite |
| 性能预算 | 面数、网格数、GLB/FBX 体积 |
| 许可与可复现 | stale 步骤、问题列表、许可清单、外部导入模型 |

产物：`integrated/delivery_report.md`（人看）、`delivery_report.json`（机读）、
`licenses.json`（HDRI/PBR/AI/外部模型的许可与商用提示）。有阻断项时等级最高只到 C，
不会出现"画面很绿、其实不能交"。

---

## 六步流水线

| 步骤 | 做什么 | 产出 |
|---|---|---|
| 1 场景图 | 按描述生成多张风格略有差异的场景图（默认 9 张），可调张数 / 比例 / 风格扩散 / 每张偏移；选定一张 | `images/scene/` |
| 2 简模白块 | 借 Blender 按场景图搭白色方块体量，可直接在 Blender 里看；不满意补描述重来 | `models/blockout/`（.blend + 预览 + layout.json） |
| 3 真实模型 | 把每个白块逐个替换成实际模型，逐个列出状态，可对单个模型补充描述并重生成 | `models/scene/<对象id>/`（.glb + 预览） |
| 4 零件批量 | AI 列出细节零件清单（写明放置位置与用途），可删可改；批量建模带计时、进度、暂停/继续 | `models/parts/<零件id>/` |
| 5 场景融合 | 按锚点把零件装进场景，落位可逐项微调，Blender 融合导出 | `integrated/`（.blend/.glb/.fbx/多视角预览/清单） |
| 6 引擎落地 | 生成 UE 工程 + Python 导入脚本，打光、加雾、上材质，可一键导入并打开编辑器 | `ue/<工程名>/` |

每一步都可以暂停、继续、重置；改动上游会让下游标记为「待更新」，不会悄悄用旧结果。

## 工程目录

每个工程一个文件夹，按用途分开：

    projects/<project-id>/
        project.json          进度、步骤状态、清单、任务记录入口
        jobs.json             任务与日志（可恢复）
        images/scene/         场景图
        models/blockout/      场景模型：简模与白色方块（.blend + 预览 + layout.json）
        models/scene/         场景模型：替换后的真实模型
        models/parts/         零件模型
        integrated/           场景模型和零件融合后
        textures/             纹理 / 材质贴图（程序化生成，供 Blender 与 UE 共用）
        backups/              临时备份（zip，融合前自动打）
        temp/                 中间文件
        logs/                 日志

## 每步选模型

第 1/2/3/4/5/6 步各自有 provider + model，互不影响：

- 图像：ComfyUI 本地（SDXL / animagine 检查点）· 云端图像 API · 本地占位合成
- 规划：Ollama 本地 · 云端对话 API · 不调用模型（启发式）
- 模型：**TRELLIS.2 本地（ComfyUI 原生 PBR，8 GB 卡默认）** · Hunyuan3D 本地 · Tripo 云端 · 本地程序化建模
- 引擎：Unreal Engine 5

上游服务不可用时会**降级而不是中断**：图像回退本地占位合成、规划回退启发式、3D 回退程序化建模，
并在任务的日志和模型 notes 里写明原因。

## 外观：明暗 × 强调色 × 文字配色

设置 → 外观，三组独立选项，即时生效并写进 `settings.json`：

- **明暗**：深色 / 浅色 / 跟随系统（跟随系统会监听 `prefers-color-scheme` 变化，不用刷新）。
- **强调色（7 种）**：琥珀、暖金、青绿、天蓝、紫罗兰、玫红、中性。按钮、步骤轨道、进度环、滑杆、选中边框都会跟着换；"中性"就是之前的黑白灰阶效果。
- **文字配色（4 种）**：标准、柔和、高对比、暖米白，只调正文/次要文字，不动强调色。

浅色主题不是简单反色：卡片、输入框、弹窗、表格、预览底色、滚动条和状态徽章都单独调过（完成的绿、失败的虚线红、待更新的虚线金、进行中的强调色）。状态色在浅色下会加深以保证对比度。

主题只影响界面层，生成出来的场景图、Blender 预览、导出的 .glb/.fbx 都不会变；首次渲染前用 `localStorage` 记住上次选择，打开不会闪。

## 删除工程

两个入口，都会二次确认后删掉整个工程文件夹（场景图、模型、零件、融合结果、备份、任务记录），不可恢复：

- 左侧工程卡片右上角的 ✕；
- 右侧「工程」卡片底部的「删除本地工程」按钮。

## 第 2 步：可以读场景图重建体块

「本步模型」里选 **视觉模型（读场景图）**（默认），它会把当前选中的场景图发给视觉模型，按画面里真实的左右布局、透视和物体逐个还原成体块，再交给 Blender 搭白模；输出里会标「视觉重建」。

- 现在这套接的是 **DeepSeek**（`deepseek-flash`，OpenAI 兼容接口，支持图片输入），在设置 → 「视觉模型（读场景图）」里填 Base URL / 模型 / API Key，Key 只存在本地 `settings.json`，界面上打码。
- 视觉调用失败（断网、额度、模型不认图）会自动退回「本地规则布局」，并在任务日志里写明原因，不会悄悄糊过去。
- 坐标约定写死在提示词里：Z 向上、相机在 -Y 朝 +Y 看、画面近处 y 小。模型给的尺寸/位置还会过一遍归一化（楼高、物体落地面、相机在场景外），避免"巨物或悬空"。

## 第 2 步：白模不是最终模型

第 2 步刻意只做**白色体块**（massing），用来看比例和构图，不是成品。默认用本地规则（`本地规则布局`）而不是小模型：街景/室内/风景各有模板，出图稳定、秒级返回；想试大模型可以在「本步模型」里切到 Ollama。

体块是否会显得"就几个柱子"，取决于第 3 步能不能接上 **3D 生成**：
- 没配 3D 生成时，第 3/4 步用「本地程序化建模」——按体块尺寸生成带倒角/楼层带的实体，属于占位，形状级别；
- **默认（第 3 步）**：TRELLIS.2 跑在本机 ComfyUI 0.41 里，同一模型同时生成形状并烘焙 PBR 贴图（baseColor / normal / AO），形状与贴图天然对齐；8 GB 卡用 int8 量化权重 + 512 裁切 + 1024³ 上采样，实测峰值约 7.7 GB，单件约 5–20 分钟。导出的 GLB 以 `native` 模式直接进 Blender，不再做重拓扑或照片投影。
- 也可切到 Hunyuan3D 本地 API 或 Tripo 云端 Key；结构件（墙/屋面/地面）仍走精确参数化建模，不占用 3D 生成。
- 第 4 步的小零件默认仍是程序化建模：TRELLIS.2 单件成本高，逐零件跑不划算。

## 第 1 步出图怎么才不"假"

- **提示词自动改写成英文**：SDXL 只认英文语料，直接把中文描述喂进去会跑偏（曾经出过一张沙漠）。现在每次按描述生成前会先用规划模型（Ollama / 云端对话）改写成一段英文场景提示词，缓存在工程里，描述一改就重新改写。
- **分辨率按显存选**：本机 8 GB，1344×768 会把 ComfyUI 直接 OOM 掉；现在 16:9 固定 1024×576（其它比例同理，全部不超过 0.6 MP、32 的倍数）。
- **每次重新生成都会换种子**：同一批图重复点"重新生成全部"会得到新的一批，而不是同一张；种子和用时都记在工程里。
- **ComfyUI 会自动拉起**：点生成时如果服务没开，应用会自己启动它并等待就绪（约 10–40 秒），不用先去别处开。
- **服务挂了就报错，不再塞占位图**：只有把本步模型显式选成「本地占位合成」才会用占位图；选 ComfyUI 时失败会直接报错并保留断点，重试即可。

单张约 25–45 秒（1024×576 / 26 步），9 张大概 4–7 分钟；任务栏可以暂停、继续、中断。检查点里 `sd_xl_base_1.0` 适合通用场景，`animagine-xl-3.1` 是二次元向。

## 第 3/4 步：接真的 3D 生成（Hunyuan3D）

本机 8 GB 显存可以跑 **Hunyuan3D-2.1**，踩过的坑已经写好（改的是本地 portable 副本，不动线上仓库）：

1. **服务从 2.1 目录起**，不要用老的 2.0 脚本：
   ```
   cd D:\aimodel\Hunyuan3D2\Hunyuan3D2_WinPortable\Hunyuan3D-2.1
   $env:HF_HUB_CACHE  = "...\HuggingFaceHub"      # 权重在这里
   $env:U2NET_HOME    = "...\gradio_cache\u2net"  # 抠图权重，放可写目录
   python_standalone\python.exe -s api_server.py --host 127.0.0.1 --port 8081 \
       --model_path tencent/Hunyuan3D-2.1 --subfolder hunyuan3d-dit-v2-1
   ```
   低显存时可以加 `--low_vram_mode`（会慢，但能跑）。
2. `hy3dshape/hy3dshape/rembg.py`：抠图改成懒加载，u2net 缺失不再拖垮整个服务。
3. `model_worker.py` 改了三处：
   - 涂层管线（paint/纹理）改懒加载——本机没有 triton/custom_rasterizer，纹理阶段本来就跑不起来，别让它拦住形状生成；
   - 背景去除那段原本是**死代码**（先 `convert("RGBA")` 再判断 `mode == "RGB"`，永远不成立），结果把灰底整张图当物体，生成出一块"浮雕板"；已改成按 `remove_background` 参数执行；
   - `generate()` 现在真的把 steps / octree / seed / guidance 传给采样器，之前写死 50 步（单张 40 分钟）。
4. 应用侧：
   - 第 3 步会先把所有参考图跑完（ComfyUI），再 `POST /free` 把显存让给 3D，避免两个模型抢 8 GB；
   - 生成的网格会在 Blender 里**只保留最大连通块**（去掉图生 3D 常见的"地面水洼"），再按体块尺寸归一化；
   - 没有纹理阶段也没关系：用参考图做**正面投影 UV**，把霓虹/窗户贴到网格上，比纯色材质真实得多；
   - 参考图提示词会先用 DeepSeek 把中文物体名翻成英文——中文标签喂 CLIP 会画成"画框里的风景画"，这一点实测过。

实测（RTX 4060 Laptop 8 GB）：5 步 / octree 128 一张约 5.5 分钟，6 步 / 160 约 11 分钟；一张 15 万面左右，预览走 EEVEE。

## 第 6 步：Unreal 落地

生成的工程名会强制 ASCII（中文工程名会让 UE 路径出问题），`.uproject` 只开 `PythonScriptPlugin` 与 `EditorScriptingUtilities`（`FbxAutomation` 在 5.8 里已经不存在，开着会直接崩启动）。
导入脚本做四件事：建关卡 → 导入 FBX（保留 FBX 内嵌材质，没有才用程序化材质）→ 摆位 + 打光/雾/后处理/相机 → 保存并写 `ue_result.json`。

自动化验收可以把设置里的环境变量 `ue_headless` 设成 `1`：应用会用 `-nullrhi -unattended` 启动，脚本跑完自己 `quit_editor`，结果照样落盘。

## 端到端实测结果（赛博夜市工程）

一条真实的链路跑完了：场景图 → 视觉布局 → 16 个真 3D 模型 → 投影贴图 → 融合 → UE 导入。

- 第 3 步：15/16 个对象由 Hunyuan3D-2.1 生成（5 步 / octree 128，单张约 5.5 分钟，总计约 90 分钟），1 个对象（霓虹灯箱）遇到服务端 503 高潮错误自动回退程序化建模。
- 每个网格都会**体素重网格成实心体**（去掉图生 3D 常见的破洞/薄壳）、只保留最大连通块、按规划尺寸等比缩放并落地。
- 没有纹理阶段，所以用**盒式投影**把参考图贴到网格上，并加了一点自发光——夜景霓虹不会死黑。
- 第 5 步：16 个物体融合，Blender EEVEE 渲染三张 1920×1080（俯视 3/4、街内人眼视点、侧后视角）。
- 第 6 步：UE 5.8 headless（`-nullrhi`）导入成功——关卡、16 个静态网格、材质、平行光/天光/雾/后处理体积、相机全部落盘，`ue_result.json` 全绿。

**当前画面能到什么程度**：几何与贴图是"AI 生成体块"水平，能看清楼体、窗格、霓虹、街道与道具，适合做 layout/预演（previs）；离 3A 成片还有差距，主要卡在 8 GB 显存——Hunyuan 只能跑 5 步 / octree 128 的"快速档"，步数上去单张就是 10–20 分钟。要往上走的两条路：换 24 GB 以上显卡把 steps 提到 20–30、octree 256；或接 Tripo 云端（质量高、按次计费）。

## 新建工程实测（冷启动）

刚建了一个空工程「新工程冒烟测试」走了一遍前 3 步，用来确认"新工程会不会照这个流程生成"：

| 步骤 | 结果 | 用时 |
| --- | --- | --- |
| ① 场景图 | 1 张 1024×576，第一次冷启动读超时，自动重试成功 | 约 2 分钟 |
| ② 视觉布局 | DeepSeek 读图 → 16 个块面（临街主楼、木屋、石板水渠、灯笼、雪山） | 约 10 秒 |
| ③ 真实模型 | 参考图 20 秒 → 自动拉起 Hunyuan（约 2 分钟）→ 出模 952 面，无回退 | 约 5 分钟 |

注意冷启动成本：ComfyUI 首次加载 SDXL 约 1 分钟，Hunyuan3D 首次加载权重约 2–5 分钟；热了以后每个模型约 5.5 分钟。第 3 步会**先停掉 Hunyuan 把显存让给 ComfyUI 出参考图，再 free 掉 ComfyUI 并重新拉起 Hunyuan**，否则 8 GB 显存会互相抢。

## 已修复（本轮）

1. **UE 里一律灰模、贴图白导** —— 材质建图引用了 `unreal.MaterialExpressionNormalMap`（UE 5.x Python 里不存在），异常后整体回退成引擎默认材质。现在改成 **母材质 M_SF_Master + 材质实例**：Tint / BaseTex / NormalTex / Roughness 四个参数，法线用 `SAMPLERTYPE_NORMAL` 采样后直连，节点按类名动态查找（缺一个节点只降级一格，不再整张图作废）。
2. **UE 静默丢物体** —— Blender 重名会产生 `sf_treeline_0.001` 这类带点的名字，manifest 记原名、FBX 文件名被清洗成 `sf_treeline_0001`，UE 按原名找不到就跳过（还报 `ok:true`）。现在文件、manifest、UE 资产名**共用一个 sanitizer**（`naming.py`），UE 直接用 id 当资产名。
3. **重跑第 2 步会清空第 3 步成果** —— 以前无条件清空 models/parts/integrated，90 分钟的 3D 生成直接蒸发。现在按"体块签名"差分作废：没动的对象保留模型，只重跑真正变了的。
4. **第 4 步显存交替顺序错误** —— 以前每件道具都是"先 loader Hunyuan 再要 ComfyUI 出参考图"，8 GB 上必炸。现在两遍制。
5. **散布与建筑合并** —— 151 个物体导出成 151 个 FBX，现在按角色合并成 24 个。

## 源码恢复（第十六轮，2026-11-26）

`sf_blender.py` 曾因事故只剩字节码。现在：

- `scene_forge/blender_scripts/sf_core.py`：**95/95 个顶层函数的源码实现**（材质、几何、参数化外壳、融合、渲染、导出、四种模式、main）。
- `sf_blender.py`：入口 + 后续增强（树种、街具、材质分级、电影化收尾），**不再 import 任何 `.pyc`**。
- `sf_legacy.py` / `_recovered/*.pyc`：仅作事故存档，没有调用方。
- 真实工程第 5 步：23 秒、11 个物体、0 缺失；e2e 与自检全绿。
- 细节与差异说明：`docs/源码恢复报告.md`；画面对比：`docs/img/round16_compare.jpg`。

## 已知问题（当前版本）

1. **画质上限**：8 GB 显存只能跑 5–6 步 / octree 128–192，AI 单体模型仍有"手办感"；
   整场约 10 万面、6 套 1K PBR，离 3A 的资产密度与材质复杂度有代差。要再上一档需要
   成品扫描资产库 / 24 GB 卡 / Tripo 云端，以及人工美术。
2. **绝对尺度仍无外部参照**：地平线与相机高度可以从画面读出来，但没有已知尺寸的物体
   （人/车/标尺）做基准，绝对尺度仍可能差一倍；相对比例（层高、门窗、线脚）已经是可用的。
3. **植被/道路/镜头仍是程序化级别**：树是枝干+锥体，没有叶簇卡片与风；路是矩形沥青面 + 路缘石，
   没有路网、车辙、积水遮罩；相机由视觉模型给，缺少镜头清单与景深。
4. **优化链路不完整**：Nanite 已开，但没有 LOD 链、HLOD、贴图压缩/流送预算与 draw call 门禁。
5. **许可**：程序化几何与本地贴图可自由商用；SDXL / Hunyuan3D 生成内容需遵守各自模型许可，
   云端/外部导入模型会在 `licenses.json` 标记"待人工确认"。

## 磁盘与备份

第 5 步原来每次都会把 `models/scene` 整个打包，一个工程跑几次就吃掉 8 GB（实测把 E 盘塞满，导致后续导出直接 `ENOSPC`、FBX 半截、UE 导入失败）。现在：

- 备份只含 `project.json` 与轻量目录，单文件超过 80 MB 跳过，`temp/` 跳过；
- 每个工程只保留最近 3 个备份。

## 环境配置

设置 → 环境与模型，填写后点「检测全部」真实探测（版本号 / HTTP 接口 / 端口）：

| 项 | 默认/说明 |
|---|---|
| Blender | `E:\blender\blender.exe`（3.6.0 实测）无头建模与渲染 |
| 3D 加工管线 | `D:\aimodel\3d-pipeline`，用 forge.py 做重拓扑 / UV / 导出 |
| ComfyUI | `http://127.0.0.1:8188`，目录用于一键启动 |
| Ollama | `http://127.0.0.1:11434`，默认 qwen3-4b-nothink |
| Hunyuan3D | `http://127.0.0.1:8081`，便携版启动「6-启动_API服务模式_带纹理功能.bat」后可用 |
| Tripo | 云端 Key，仿 Tripo 流程：上传参考图 → 建任务 → 轮询 → 下 glb → 加工 |
| Unreal Engine | `D:\UE_5.8\Engine\Binaries\Win64\UnrealEditor.exe` |
| Python | 运行 3d-pipeline 的运行时 |

配置保存在 `settings.json`，工程根目录可在设置里改。

## 显存调度：这台机器只有一块 8 GB 卡

生图和建模**不能同时驻留**，所以每一步只向 `providers/resources.py` 申请它需要的那一个服务：

- 切换服务时杀掉另一个进程，然后用 `nvidia-smi` **实测**显存是否真的释放（不是"应该释放了"）；
- 拿不到 nvidia-smi 时降级为不测量，但流程照常；
- 进程清单走 PowerShell CIM（`wmic` 在 Windows 11 24H2 已被移除）；
- 所有切换串行化，两个任务不可能同时抢卡；
- 第 3/4 步是**两遍制**：先把所有参考图用 ComfyUI 跑完（图像模型独占显存），再整体交给 Hunyuan3D。之前是"一件一张图、一件一个模型"交替，每件都要重载一次模型，8 GB 上必然 OOM。

顶栏右侧的「显存 x.x/8 GB」就是实测值，点开有已用/剩余明细。

## 资产库：同样的模型不重复生成

`assets/library/<kind>/<指纹>/` 里存着生成过的网格（model.glb + preview + meta.json），指纹由"形状/尺寸/材质/描述/生成参数"算出。

- 第 3/4 步在调用 GPU 之前先查库，命中就直接拷进工程（日志写「资产库命中」）；
- 新生成的模型会自动入库，跨工程复用；
- `GET /api/library` 看统计，`POST /api/library/prune` 按"复用次数"淘汰旧条目的；
- 想彻底关掉：`settings.json` 的 `env.library_enabled = false`。

## 模块化立面：白盒变成建筑

外壳不再只是四面墙 + 一个盖子。每栋建筑按参数生成：

- 有真实洞口（布尔挖洞）的墙、楼板、坡/平屋顶；
- 每个门窗一套**框、窗台、窗楣、门扇、门槛、窗棂**；
- 每层一圈**层间线脚**，建筑**基座**与四角**壁柱**，坡屋顶带**檐口与屋脊**；
- 这些线脚用 bmesh 一次性写成 3 个网格（不逐个建对象），再按角色合并成 `SF_SHELL_*`/`SF_TRIM_*`/`SF_GLAZING_*`/`SF_ROOF_*` 四个网格导出。

实测：4 栋楼、约 1000 件线脚的场景，融合渲染从 168 秒降到 **15.6 秒**。

## 布局：一栋楼变成一个片区

第 2 步的规划器现在会给"体块型建筑"补出外壳：

- 带墙体的闭合簇照旧提取；
- **没有墙体描述的楼体/塔/仓/殿**，按体量最大的 2–3 个生成外壳，并为每栋**程序化生成 24–36 个门窗**；
- 只有"位于外壳footprint内且属于外壳该建的东西"才会被跳过——旧逻辑按标签跳过所有"楼/墙/屋"，一栋被识别成外壳，整座城就只剩那一栋；
- 街区内其它大楼体走 `compose_massing`（基座 + 退台 + 顶盖），不再是一个光板盒子。

## 构件库：立面是拼出来的，不是画出来的

`scene_forge/components.py` 是一个纯数据的构件目录：每个构件只返回一组盒子（`u/w/h` 局部坐标 + 尺寸 + 材质 + 名字），不碰 Blender，所以能直接单元测试。

三种风格按场景描述自动选择（也可在视觉 JSON 里指定 `style`）：

| 风格 | 窗 | 门 | 线脚 | 屋顶 |
|---|---|---|---|---|
| `rustic` 木屋/村/雪山 | 木框 + 双侧百叶 + 窗台/窗楣 | 双开木门 + 石门槛 + 踏步 | 腰檐（两层叠涩） | 坡屋顶 + 檐口 + 烟囱 |
| `townhouse` 街道/城/教堂 | 高推拉窗（横档 0.62）+ 石窗楣/窗台/窗楣线 + 深色木窗棂 | 木门 + 门板线 + 石挑檐 + 踏步 | 石线脚（两级） | 坡屋顶 + 老虎窗 + 烟囱 + 屋脊 |
| `industrial` 工业/赛博/仓库 | 金属框 + 2×3 格棂 | 金属板门 + 三道压条 | 金属泛水 | 平屋顶 + 女儿墙 |

**外挂构件**（决定一条街像不像有人住）：

- 阳台（板 + 金属/木栏杆 + 托架），上层窗按概率出现，同一栋楼不会每扇都有；
- 店铺雨篷（带 24° 坡面与挑臂）+ 悬挑招牌（吊杆 + 支架），只出现在首层门上；
- 四角**落水管**（管身 + 落水斗 + 每 2.4 m 一个管卡）；
- 窗下花箱、侧墙**空调外机**（含格栅与支架）、第二根烟囱。

加上每个立面都有的：基座（两级）、转角壁柱与柱头、层间线脚、檐口封檐板、屋脊、门旁壁灯。

构件盒支持可选的 `pitch`（绕立面横轴的角度），雨篷这类倾斜构件因此不需要额外的几何系统。

**墙面材质按楼栋区分**：`rustic` 用木墙、`industrial` 用灰泥、`townhouse` 相邻两栋在石膏与石材之间交替——一条街不再是一排同色的盒子。

![三种风格](docs/img/styles.jpg)

构件按材质批量写成网格（bmesh，不逐个建对象），再按角色合并成 `SF_SHELL_*` / `SF_TRIM_*` / `SF_GLAZING_*` 导出，所以一栋带两三百件线脚的楼仍然只有 3–4 个网格。

## 尺度标定

`scene_forge/metrology.py` 把"米"这件事钉住：

- 由相机（位置/注视点/视场）算出**俯仰角、地平线位置、像素焦距、任意距离处的 px/m**；
- 视觉模型可以在同一份 JSON 里顺带返回 `metrology.horizon` 与 `camera_height_m`（不额外调一次接口），没有就用相机的自洽结果；
- **层高归一**：把"12 m 两层（每层 6 m）"这种规划改成每层 2.7–4.2 m 的真实楼层；已经合理的楼层保持不动；
- **洞口复检**：门窗高度/窗台被夹回自己那一层里，宽度上限 3.2 m；
- 长宽比 > 6 的"建筑"会打日志提醒（多半是把围墙当成了楼）；
- **绝对尺度锚点**：视觉模型同时返回画面里一个真实高度已知的竖直物体（门 ≈ 2.05 m、人 1.7 m、车 1.5 m）的归一化框与高度。由"地平线 + 相机高度"解出它的深度，再反推它的真实高度，比值就是整幅画面的尺度误差；超过 ±10% 就整体缩放布局（物体、外壳、相机、地面一起），并在日志里写清依据。

第 2 步的日志会打印一行，例如：`相机 3.2 m 高 · 48° 视场 · 地平线 0.30 · 10 m 处 115 px/m`。

## UE 交付质量

第 6 步不只是"把网格塞进关卡"，还负责让它在引擎里**正确地**显示：

- **贴图色彩空间**：法线贴图按 `TC_NORMALMAP` + 非 sRGB 导入，粗糙度按 `TC_GRAYSCALE`，基色才走 sRGB。按普通彩色贴图导入的法线会丢符号分布，表面受光从根上就是错的。
- **Nanite**：导入后逐网格开启（优先 `StaticMeshEditorSubsystem`，失败退回属性设置），一栋 1400 件线脚的楼因此仍然可以进真实项目。
- **光照预设**：`dawn / noon / dusk / night` 四套，联动太阳颜色与强度、天光、雾密度、**手动曝光 EV、泛光强度、色彩饱和度与对比度**。以前"夜晚"只是把太阳调暗。
- **交付前预检** `preflight.json`：清单为空、FBX 缺失/空文件、id 重复、坐标异常、无材质、无贴图都会在打开编辑器**之前**判定；有阻断项直接失败并说明原因，不再出现"UE 导入成功但场景是空的"。
- **导入健壮性**：glTF 默认不合并顶点，平面着色模型会变成「每个面一个岛」；导入时强制焊接，且当最大块不足 40% 时不再「保留最大块」（那会把模型删成一个碎渣）。
- **UV 保证**：所有导出网格在导出前统一补齐米制 UV（bmesh 批量网格原本没有 UV 层，在 Blender 里看不出来，到 UE 就变成整面采样同一个像素）。
- **材质老化**：每个网格烘一层 `Col` 顶点色——底部污渍、向上面积灰、向下面积暗、**凸边磨损 / 凹缝积灰**（按顶点曲率）、低频色块差异；Blender 材质与 UE 母材质都把它乘进基色。一套材质因此能服务整条街，而每栋楼的旧化程度不同。
  > 顺序很重要：老化必须在渲染**之前**写完，且要扫到地面/地形（它们与建筑共用材质）。漏了任何一处，顶点色节点读到纯黑，整场会变暗。

## 地形是怎么处理的

一句话：**在 Blender 里程序化建成网格，当普通静态网格导出，UE 里只是摆上去的 StaticMeshActor**。没有用 UE 的 Landscape 系统，也没有在引擎里雕刻。

链路：

1. **规划**：布局 JSON 里地形是独立对象，`prim` 为 `plateau / ridge / slope / terrain`，另有一条 `ground` 记录地块与地面材质。
2. **建模**（`sf_blender.make_terrain`）：按类型用确定性 fbm 噪声生成高度网格——
   - `plateau` 台地：中间平顶、边缘按幂次收边；
   - `ridge` 山脊：沿一条脊线的高斯衰减；
   - `slope` 坡道：单侧线性抬升；
   - `terrain` 缓丘：多倍频噪声 × 边缘衰减。
   边界强制归零、高度钳位、平滑着色，网格分辨率上限 96。
3. **落地**：站在台地上的建筑与道具由 `_plateau_lift` 自动抬升，不会陷进地形。
4. **着色**：地形顶点按**坡度 + 高度**写入**混合掩码**（R=岩石、G=积雪），Blender 与 UE 各有一套三图层材质
   （草 / 岩 / 雪）按掩码插值——这是 Landscape 混合材质里真正有用的那部分。
5. **导出**：地形就是一个普通静态网格（`TER_*`），与建筑一样走 FBX → UE 导入 → Nanite。
6. **UE 侧**：只做导入、摆放、材质实例、布光；**没有 Landscape、没有高度图、没有地形编辑**。

代价（也是下一步要补的）：

- 没有 Landscape 的孔洞/LOD/流送，地形只能是一块有界网格；
- 没有真正的多图层混合材质（草/岩/雪靠顶点色近似，近看会糊）；
- 碰撞是导入时自动生成的，地形这种大网格通常偏重。

如果要接引擎地形，正确做法是：导出 16 位高度图 PNG + 地形尺寸元数据 → 在 UE 用 Landscape 从高度图创建 → 用 Landscape Material 做分层混合。

**为什么没自动化这条路**：UE 5.8 的 Python 接口里没有 `LandscapeEditorSubsystem`、`Landscape` 类也没有 import 入口、`EditorLevelLibrary` 也没有地形函数（已实测）。
也就是说"用 Python 在关卡里造一块 Landscape 并灌高度图"这件事本身不可行，只能在编辑器界面里手动 Import。
因此本方案把 Landscape 里真正影响观感的部分（多图层混合）在网格上实现了，代价是没有孔洞/LOD/流送。

## 真实链路实测（ComfyUI + DeepSeek + Hunyuan3D + Blender + UE 5.8）

一次完整六步实跑的耗时与发现：

| 步骤 | 耗时 | 备注 |
|---|---|---|
| 生成场景图 | 55 s | ComfyUI 自动拉起 |
| 视觉规划 | 70 s | 含布局自检 |
| 生成 3D | 2214 s | **修完后 48 s** |
| 零件规划 / 生成 | 5 s / 1230 s | 两遍制（先出图再上 3D） |
| 融合 | 20 s | |
| UE 工程 | 5 s + 异步 3 min | |

实跑逼出来的四条修正：

- **植被/地形/薄片不再送 image→3D**：`NATIVE_PRIMS` 直接走程序化几何（一棵雪松林原来要 15.6 分钟，还回来一坨白块）；
- **UE 资产名会加数字后缀**（`o04` → `o041`），摆放前必须 `resolve_mesh` 做前缀匹配；
- **锚点深度用观测地平线**，不能用规划相机推出的地平线（两者会打架）；
- 只有真正 kill 过服务才校验显存，否则拉起阶段会误报。

## 云端兜底（本地 8 GB 不够用时）

单图→3D 在 8 GB 卡上对**枝叶、岩体、雕塑、招牌**这类对象只能给近似形体，甚至只回一张「浮雕」。
所以对一个工程会给出**建议升级清单**：

- `GET /api/projects/{pid}/suggestions`：哪些物体、为什么、参考图在哪；
- 界面显示「建议使用更好的模型生成」+ **去混元 3D 生成**（https://3d.hunyuan.tencent.com/creation ，每天 5 次免费）；
- 生成完下载，点**导入**（`POST /api/projects/{pid}/models/{mid}/import`）把它放回原位置，走同一套缩放/贴地/UV/导出。

路面、屋顶、墙体这类基础设施不会被建议——它们本来就该精确建模。

## 失败不再被吞掉

工程里有 `problems` 列表：模型生成失败、参考图失败、融合缺失对象、UE 导入警告都会登记进工程，并在界面顶部显示红条（写清是哪一步、哪个对象、什么原因）。之前这些只写进 JSON，界面上一切"绿"。

## 本轮升级（2026-11-26）：从"纸盒"到可读的街

一次真实工程（雪山小镇街角，11 个物体）重跑第 5 步 51 秒；下面是同一份布局的成片。

![hero](docs/img/round15_hero.jpg)

![street](docs/img/round15_street.jpg)

| 改动 | 落点 | 效果 |
|---|---|---|
| 相机转到入口侧 | `pipeline.orient_camera` | 以前一直拍建筑**背面**，门/雨篷/招牌全在另一边 |
| 瓦垄 + 瓦缝 + 檐沟 + 山墙封檐板 | `components._roof_tiles / roof_details` | 屋顶从"贴图斜面"变成有层次的坡屋面 |
| 木构架 / 隅石 / 工业肋条 | `components.pilasters` | 灰泥墙 + 深色木构，立面有尺度与光影 |
| 窗内暗腔 + 窗帘 | `components._window_interior` | 窗户不再是白色挖洞，暗玻璃能反射天空 |
| 阳台通透栏杆 / 门头挑檐 | `components.balcony / door` | 近景不再像积木 |
| 街具：围栏、路灯、木箱、花箱、踏步石、水洼 | `sf_blender._street_furniture` | 有了人的尺度，夜景有暖光 |
| 沥青路面 + 路缘石 + 排水盖 | `sf_blender._tune_materials / _road_curbs` | 路面从"棕色纸板"变成有边的街 |
| 雪地/植被材质清理 | `sf_blender._tune_materials / _clean_foliage` | 去掉高频噪点与"薄荷绿葡萄" |
| 电影化收尾 | `sf_blender.cinematic_finish` | AgX、对比、雾辉光、软阴影、按真实尺寸缩放 UV |
| 一键成片 + 交付体检 | `auto.py` / `audit.py` / API / UI | 顶栏一个按钮跑六步；第 6 步给 100 分制体检与许可清单 |

近景（同一套构件，灰泥 + 木构 + 隅石）：

![facade](docs/img/round15_facade.png)

视觉回归：`blender -b -P tests/render_components.py -- <输出目录>`，20 秒渲染三种风格 + 近景 + 屋面，不跑整条流水线。

## 技术结构

    run.py                     启动器（Windows 用 selector 事件循环，避开 proactor accept 崩溃）
    scene_forge/
        api.py                 FastAPI 路由；任务暂停/继续/取消；工程文件服务
        pipeline.py            六步编排（幂等、可重入、差分作废、写回进度）
        planner.py             空间布局 / 外壳提取 / 零件清单 / 落位（大模型 + 启发式兜底）
        components.py          立面构件库（门窗/线脚/基座/屋顶细节 × 3 种风格，纯数据）
        metrology.py           单图尺度标定：相机几何、层高归一、洞口复检
        naming.py              统一的资产命名规则（Blender / manifest / UE 共用）
        library.py             内容寻址资产库（跨工程复用生成的网格）
        refviews.py            候选图 / 多视图锁定 / PBR 贴图集
        plans.py               确定性俯视布局图（网格、指北针、比例尺）
        jobs.py                线程任务：进度、暂停、取消、持久化
        config.py              设置与环境探测
        store.py               工程文件夹、原子写、备份、problems
        audit.py               交付体检：8 维 100 分、阻断/提示、许可清单、报告
        auto.py                一键成片：按显存取档、串六步、结束自动体检
        png.py                 PNG 编码 + 程序化场景图/纹理（无 Pillow 依赖）
        providers/
            resources.py       显存调度：单点拥有 ComfyUI / Hunyuan3D，实测释放
            imagegen.py        ComfyUI / 云端图像 / 占位合成
            llm.py             Ollama / OpenAI 兼容对话
            modelgen.py        Hunyuan3D / Tripo / 程序化，统一落到 glb + 查资产库
            blender.py         Blender 无头调用、打开文件、3d-pipeline 加工
            unreal.py          UE 工程骨架 + 母材质/材质实例 + 导入脚本 + 启动
        blender_scripts/
            sf_core.py         源码核心：材质/几何/外壳/融合/渲染/导出/四模式
            sf_blender.py      入口 + 树种/街具/材质分级/电影化增强
    tests/
        check_all.py           命名 / 资产库 / 差分作废 / 外壳 / UE / 体检 / 一键流程自检
        e2e_local.py           免费 provider 的六步端到端跑通（无需 GPU / API）
        render_components.py   Blender 视觉回归：3 风格 + 近景 + 屋面（约 20 秒）
    assets/
        library/               跨工程复用的生成资产
        hdri/                  环境贴图；textures/pbr/ 是程序材质的来源
    web/                       无构建步骤的前端（HTML + CSS + 原生 ES 模块）
    projects/                  所有工程
    ue/                        UE 工程

## 说明与边界

- 第 2/3/4/5 步的预览统一用 Blender Workbench 渲染 JPEG；纹理在 .glb/.blend 和 UE 里生效，预览里只显示材质色。
- 3D 生成服务默认未启动时，第 3/4 步用「本地程序化建模」：按块面尺寸与材质生成带倒角的实体模型，属于占位级别，不是最终美术资产。
- 本机 8 GB 显存跑不了 Hunyuan3D 2.1 的 PBR 纹理阶段（实测 651 s 后回退裸网格）；应用会预检并自动跳过，改用参考色 + 程序化 PBR 材质，模型自带贴图则原样保留。方案对比与 TRELLIS.2 升级清单见 `docs/本地3D模型改进方案-2026-11-27.md`。
- UE 导入脚本会新建关卡、导入网格与贴图、建材质、布光加雾并存盘；首次打开工程需要编译着色器，几十秒到几分钟。
- 「在 Blender 中打开」会启动 Blender GUI 加载对应 .blend，应用本身继续运行。
- 参数、日志、进度都落在工程文件夹里，关掉应用重开可以从断点继续。
