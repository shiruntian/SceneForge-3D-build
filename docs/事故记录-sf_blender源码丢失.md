# 事故记录 · sf_blender.py 源码丢失

时间：2026-11-26 21:24

## 发生了什么

我用 `read` 读取 `sf_blender.py`（默认只返回约 50 KB），随后把读到的内容整体写回文件。
文件从约 3300 行被截断为 1373 行，约 2000 行（build_shell、mode_integrate、mode_blockout、
build_single_mesh、prepare_meshes、merge_shell_groups 等 51 个函数）丢失。

## 为什么没能直接恢复

- 没有 git 仓库；
- 没有系统还原点 / 卷影副本（vssadmin 无权限且无快照）；
- 没有云同步目录；
- 会话日志里只存了截断后的工具输出（最大字符串 54 KB），不含完整文件。

## 现在的状态

运行能力已恢复：`scene_forge/blender_scripts/sf_blender.py` 变成一个加载器，
从 `_recovered/` 里执行保存下来的字节码（Blender 3.11 的那份）。

验证：融合渲染正常、85 项自检全绿、无 GPU 端到端通过。

## 备份位置（三份）

1. `scene_forge/blender_scripts/_recovered/`（加载器读取这里）
2. `temp/pyc_backup/`
3. `桌面/sf_blender_recovered/`

## 待办

依据 `.pyc` 里的函数清单与反汇编逐函数重建可读源码（51 个函数，约 2000 行），
之后才能继续改这个模块（包括拆分大件为多个实例的 scatter 功能）。
