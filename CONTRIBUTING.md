# Contributing to SceneForge (铸景)

欢迎提交 Issue、讨论和 Pull Request！

## 开发环境准备

1. 安装 **Python 3.12** 与 **Blender 3.6+**（推荐 3.6 LTS，用于无头建模、导出与渲染）。
2. 克隆仓库并安装依赖：
   ```bash
   git clone https://github.com/shiruntian/SceneForge-3D-build.git
   cd SceneForge-3D-build
   pip install -r requirements.txt
   ```
3. 复制 [settings.example.json](settings.example.json) 为 `settings.json` 并填入本机 `blender_exe` 路径（`settings.json` 已在 `.gitignore` 中，切勿提交个人密钥）。

## 提交前必跑校验

在提交 PR 前，请确保以下命令全部通过：

```bash
# 1. 字节码语法检查
python -m compileall -q scene_forge tests

# 2. 离线回归测试（任务并发、预检队列、缓存/生成、进程归属，无需 GPU）
python -m unittest discover -s tests -p "test_*_regression.py" -v

# 3. 核心架构与回归断言
python tests/check_all.py

# 4. MCP Stdio + Streamable HTTP 全链路联调（需要 Blender）
python tests/test_mcp.py

# 5. 纯免费本地端到端链路（需要 Blender）
python tests/e2e_local.py
```

## 贡献方向推荐

- **建筑风格与构件库**：在 `scene_forge/components.py` 扩展中式古建、日式、地中海、科幻等参数化立面风格与屋顶构件；
- **资产库与 CC0 源映射**：扩展 `scene_forge/asset_catalog.py` 与 `asset_fetch.py` 中的 CC0 公共领域扫描件映射；
- **引擎导出适配**：完善 Unreal Engine 5、Unity、Godot 导入脚本与材质管线；
- **多智能体 MCP / Skill 生态**：补充更多 MCP 客户端接入范例与高质量工作流模板。
