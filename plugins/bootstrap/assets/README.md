# assets —— 从各软件目录收拢回来的重建件

> **为什么有这个目录**：这些脚本原本散落在 `D:\soft\*` 和 `<CODE>\*` 里，
> **一个都不在任何 git 仓库**。D 盘是租赁机的数据盘，到期清空 —— 也就是说，
> 只要不收进来，换台电脑这几个文件就永久消失，"自动装配"就无从谈起。
>
> 收拢原则：**原样复制，不改内容**（改了就与上游实际跑的版本不一致，
> 下次排障会对不上）。来源与判据写在 `../manifest.toml` 与 `../PATCHES.md`。
>
> 收拢时间：2026-09-30

## rebuild/ —— 安装重建脚本（来源：各软件的安装目录）

| 文件 | 原始位置 | 用途 |
|---|---|---|
| `h3_install.bat` | `D:\soft\MinimaxH3-ONNX\install.bat` | H3 工作台环境安装（uv sync --locked，自动检测 NVIDIA 卡加 gpu extra） |
| `h3_start_webui.bat` | `D:\soft\MinimaxH3-ONNX\start_webui.bat` | 用现有 `.venv` 起 WebUI（7860） |
| `h3_fast_download.py` | `D:\soft\MinimaxH3-ONNX\fast_download.py` | **多连接分块下载器**（断点续传；下完按精确字节数改名，跳过工作台自己的下载步骤） |
| `latentsync_manual_install.py` | `D:\soft\LatentSync\_manual_install.py` | LatentSync 纯 Python 包手工装（绕开无 wheel 的坑） |
| `latentsync_check_env.py` | `D:\soft\LatentSync\_check_env.py` | 环境自检。**默认不碰 CUDA**，加 `--cuda` 才检测（见 PATCHES `latentsync-checkenv-cuda`） |
| `latentsync_patch_insightface.py` | `D:\soft\LatentSync\_patch_insightface.py` | insightface 可选导入补丁。**重装 insightface 后必须重跑** |
| `latentsync_constraints.txt` | `D:\soft\LatentSync\constraints.txt` | 钉版本的依赖约束 |
| `comfyui_setup_h3_opt.py` | `D:\soft\ComfyUI\_setup_h3_opt.py` | ComfyUI 侧 H3 优化落地（nvfp4 AWQ 编码器等） |
| `comfyui_download_v41_ms.sh` | `D:\soft\ComfyUI\download_v41_ms.sh` | V4.1 模型清单下载（ModelScope 源，9 模型 66GB） |
| `comfyui_dl_h3_opt.sh` | `D:\soft\ComfyUI\_dl_h3_opt.sh` | H3 优化用的权重下载 |
| `vsr_env.sh` | 项目内 `产线/_archive/env_setup/_p0_vsr_env.sh` | VSR 纯 CPU 环境搭建（uv 建 venv → tuna 源装 torch → 跳 GUI 依赖 → paddle） |

## host-tools/ —— 本机独有、且**不在任何 git 仓库**的基建件

这两件不属于"第三方软件安装"，但同样"换机就丢"，所以一并收进来。

### `prodline-backup/` —— 每晚离机备份（来源：`<CODE>\prodline-backup\`）

| 文件 | 用途 |
|---|---|
| `push.py` | 提交本地改动并推能力仓库到 GitHub；含**媒体守卫**（缺能力标记或暂存区含媒体 → 拒推 rc=3） |
| `install_task.cmd` | 装 `Prodline_GitBackup` 计划任务（每晚 21:00）。**需人工双击**：`schtasks.exe` 在本机被安全策略拉黑 |
| `run_backup.cmd` | 计划任务实际调用的入口 |
| `README.md` | 原工具说明 |

⚠ 未收：`push.log` / `push_state.json` / `__pycache__`（运行态，非资产）。

### `cross-check-hub/` —— 三模型交叉复检执行器（来源：`<CODE>\cross-check-hub\`）

UAT 阶段"三家交叉"（混元 / DeepSeek / GLM）的执行枢纽，`short-drama-uat-review` skill 依赖它。

| 文件 | 用途 |
|---|---|
| `cross-check.mjs` | 主执行器（退出码 0=三家一致通过 / 2=不通过或不完整 / 1=用法错误） |
| `drama-review.mjs` | 短剧专用评审入口（角色矩阵） |
| `review-lib.mjs` | 裁决解析（矛盾检测正则的**唯一修复处**，别再写第二份） |
| `dimensions.js` | 评审维度定义（逻辑/安全/性能/页面/合规/架构/数据） |
| `_mk_payload.py`、`_t_*.mjs`、`_replay_verdict.mjs` | 载荷构造与自测 |
| `package.json` / `package-lock.json` | 依赖声明（`@tencent-ai/workbuddy-cloud-sdk`） |
| `复检体系升级_角色矩阵.md` | 角色矩阵设计说明 |

⚠ 未收（**有意的边界**）：
- `config.json` —— 原项目 `.gitignore` 忽略它（含 endpoint 与 publishableKey）。换机后需重建：
  `{"endpoint": "<重新连接云服务时获得>", "publishableKey": "wbpk_...", "applicationId": "wbapp_..."}`。
  装法见 skill `cloud-service`。
- `node_modules/`（5MB，重跑 `npm install` 即可）
- 各类 `*_payload.json` 与 `*.log` —— 属**项目复检载荷与痕迹**，不是工具本体。

### `workbuddy-migrate/` —— WorkBuddy 配置与记忆的备份/恢复（来源：`<CODE>\workbuddy-migrate\`）

把 `~/.workbuddy\`（`MEMORY.md` / `SOUL·IDENTITY·USER.md` / `settings.json` / `skills` / `experts`
/ `teams` / `connectors`）加工作区 memory，一键备份到本地盘 + U 盘，**带 MD5 校验**
（本机 U 盘实测偶发写坏，不一致自动重拷一次）。

| 文件 | 用途 |
|---|---|
| `backup.ps1` | 备份主体。`-Projects <目录>` 可把项目打成 git bundle 一并备份 |
| `restore.ps1` | 恢复：`.\restore.ps1 -Source <目标>\latest` |
| `backup.bat` / `restore.bat` | 双击包装。⚠ 含 `pause`，**自动化请直接调 `.ps1`**（`.bat` 会挂住） |
| `README.md` | 原工具说明 |

⚠ 未收：`backup/`（**1.1 GB 备份产物，非工具本体**）、`_bk_last.log` / `_bk_last.txt`（运行日志）。

⚠ **与 `prodline-backup/` 是两件事、互相补位，缺一不可**：
`prodline-backup` 每晚把**能力仓库（代码）**推到 GitHub；本工具备份的是 **agent 侧配置与记忆**
（`~/.workbuddy\`）—— **代码在 GitHub 上，记忆却只在这台机器上**。

⚠ **`-Projects` 会显著放大体积**：`.gitignore` 只挡未来，**历史里提交过的媒体照样进 bundle**
（本项目实测 `.git` 508 MB → bundle ≈ 507 MB；不带 `-Projects` 时每份快照仅 ~560 KB）。
