# assets —— 从各软件目录收拢回来的重建件

> **为什么有这个目录**：这些脚本原本散落在 `<软件根>\*` 和 `<自研代码根>\*` 里，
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
| `h3_install.bat` | `<软件根>\MinimaxH3-ONNX\install.bat` | H3 工作台环境安装（uv sync --locked，自动检测 NVIDIA 卡加 gpu extra） |
| `h3_start_webui.bat` | `<软件根>\MinimaxH3-ONNX\start_webui.bat` | 用现有 `.venv` 起 WebUI（7860） |
| `h3_fast_download.py` | `<软件根>\MinimaxH3-ONNX\fast_download.py` | **多连接分块下载器**（断点续传；下完按精确字节数改名，跳过工作台自己的下载步骤） |
| `latentsync_manual_install.py` | `<软件根>\LatentSync\_manual_install.py` | LatentSync 纯 Python 包手工装（绕开无 wheel 的坑） |
| `latentsync_check_env.py` | `<软件根>\LatentSync\_check_env.py` | 环境自检。**默认不碰 CUDA**，加 `--cuda` 才检测（见 PATCHES `latentsync-checkenv-cuda`） |
| `latentsync_patch_insightface.py` | `<软件根>\LatentSync\_patch_insightface.py` | insightface 可选导入补丁。**重装 insightface 后必须重跑** |
| `latentsync_constraints.txt` | `<软件根>\LatentSync\constraints.txt` | 钉版本的依赖约束 |
| `comfyui_setup_h3_opt.py` | `<软件根>\ComfyUI\_setup_h3_opt.py` | ComfyUI 侧 H3 优化落地（nvfp4 AWQ 编码器等） |
| `comfyui_download_v41_ms.sh` | `<软件根>\ComfyUI\download_v41_ms.sh` | V4.1 模型清单下载（ModelScope 源，9 模型 66GB） |
| `comfyui_dl_h3_opt.sh` | `<软件根>\ComfyUI\_dl_h3_opt.sh` | H3 优化用的权重下载 |
| `vsr_env.sh` | 项目内 `产线/_archive/env_setup/_p0_vsr_env.sh` | VSR 纯 CPU 环境搭建（uv 建 venv → tuna 源装 torch → 跳 GUI 依赖 → paddle） |

## host-tools/ —— 本机独有、且**不在任何 git 仓库**的基建件

这两件不属于"第三方软件安装"，但同样"换机就丢"，所以一并收进来。

### `repo-backup/` —— 每晚离机备份

> 来源：本机 `<自研代码根>\repo-backup\`。**2026-10-01 已两边统一**：磁盘原件就地改为本名
> （旧名**含项目名**，而它是通用工具），并用本存档覆盖其内容 —— 现在**存档与磁盘逐字节一致**。

| 文件 | 用途 |
|---|---|
| `push.py` | 提交本地改动并推能力仓库到 GitHub；含**媒体守卫**（缺能力标记或暂存区含媒体 → 拒推 rc=3）。另有 `--health` 判"备份还活着吗" |
| `install_task.cmd` | 装 `Prodline_GitBackup` 计划任务（每晚 21:00）。**需人工双击**：`schtasks.exe` 在本机被安全策略拉黑 |
| `run_backup.cmd` | 计划任务实际调用的入口（动态定位 python，`%*` 透传） |
| `README.md` | 原工具说明 |

⚠⚠ **两份 `.cmd` 必须保持纯 ASCII**（2026-10-01 实测的真缺陷）：cmd.exe 按"读每一行时**当前**的
码页"解析批处理文件，码页切换（`chcp`）之前的非 ASCII 注释会按本地码页被误解码，
多字节字符塌缩出杂散分隔符（`&` `|` `>`）→ **碎片被当成命令执行**
（实测输出一串 "'...' 不是内部或外部命令"）。对"无人值守的每晚备份"这是不可接受的：
**乱码碎片 = 一条非预期命令**。中文说明写进 README，不要写进 `.cmd`。

⭐ **"备份断供"必须看得见**（2026-10-01 V3 三模型复检，DeepSeek / GLM 一致）：
备份失败原本只写进 `push.log`，而**没人会主动去看** ⇒ "静默断备数周"是比"某晚没推成功"
严重得多的故障（本机是租的、D 盘到期清空，断供 = 代码没有异地副本）。
⇒ `push.py --health` 把"最近一次成功备份是多久以前"变成**退出码**
（`0`=健康 ｜ `1`=从未成功 ｜ `2`=超过 3 天没成功 ｜ `3`=无法判定），
并挂进装机体检当**硬判据**；每次运行的结果写进 `push_state.json`。

✅ **一致性已修（2026-10-01）**：此前存档与磁盘是两版（任务名一个含旧项目名、一个不含；
路径一个写死一个自定位）→ 会导致**装了任务却永久假红**。现已统一，并**实测**磁盘版可跑
（`push.py --status` 正常、能正确定位到能力仓库）。

⚠ 装机时**只有一样本机配置非做不可**：磁盘目录下的 `repo_path.txt`
（一行 = 能力仓库根；**本机指针，不进 git**）。因为本工具**住在仓库之外**，
"向上找标记"式自定位不成立；缺这个指针 → 守卫**拒推 rc=3**（宁可今晚不备份，也不推到错的地方）。

⚠ 未收：`push.log` / `push_state.json` / `repo_path.txt` / `__pycache__`（运行态或本机态，非资产）。

### `cross-check-hub/` —— 三模型交叉复检执行器（来源：`<自研代码根>\cross-check-hub\`）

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

### `workbuddy-migrate/` —— WorkBuddy 配置与记忆的备份/恢复（来源：`<自研代码根>\workbuddy-migrate\`）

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

⚠ **与 `repo-backup/` 是两件事、互相补位，缺一不可**：
`repo-backup` 每晚把**能力仓库（代码）**推到 GitHub；本工具备份的是 **agent 侧配置与记忆**
（`~/.workbuddy\`）—— **代码在 GitHub 上，记忆却只在这台机器上**。

⚠ **`-Projects` 会显著放大体积**：`.gitignore` 只挡未来，**历史里提交过的媒体照样进 bundle**
（本项目实测 `.git` 508 MB → bundle ≈ 507 MB；不带 `-Projects` 时每份快照仅 ~560 KB）。
