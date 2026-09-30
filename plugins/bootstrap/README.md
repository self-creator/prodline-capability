# bootstrap —— 装机能力（外部依赖装配与验收）

> **它回答什么**：换一台电脑，`git clone` 这个能力仓库之后，**能不能把产线装回来**？
>
> 短答：**代码能，软件不能自动全装** —— 但装上这张清单之后，装什么、从哪来、
> 什么版本、打哪些补丁、哪些必须手动，**全都写死了**，不再依赖"上一台机器的记忆"。

## 为什么需要它

`git clone` 只带得走**能力代码**（约 1 MB）。跑起来还需要：

| 类别 | 体量 | 在 git 里吗 |
|---|---|---|
| 能力代码（plugins/kernel/services） | 1 MB | ✅ 是 |
| 外部软件（ComfyUI / H3 / LatentSync / VSR / SoVITS…） | 约 380 GB | ❌ 只能靠清单重建 |
| 模型权重（H3 / LatentSync / Qwen3-TTS / GGUF / AISHELL） | 数十 GB | ❌ 且**各自许可不同** |
| 系统装配（计划任务 / Deploy Key / 驱动） | —— | ❌ 必须人工 |
| 重建脚本（install.bat / _manual_install.py …） | 数十 KB | ⚠️ 原本散在 `<SOFT>\*`，**一个都不在 git** → 已收进 `assets/` |

最后一行是真问题：D 盘是**租赁机的数据盘，到期清空**。不收进来，换机就永久失传。

## 四个命令

```bash
 python capability.py run bootstrap-probe      # 本机现状（只读，逐项五态）
 python capability.py run bootstrap-plan       # 分层装配计划
 python capability.py run bootstrap-verify     # 硬判据验收（缺失即 rc=3）
 python capability.py run bootstrap-collect    # 反向采集本机真值，查清单漂移
```

也可直接跑（不装配内核）：

```bash
python plugins/bootstrap/probe.py --probe [--verbose] [--json]
python plugins/bootstrap/probe.py --collect [--write]   # --write 回填 pin
```

## 判据只有五态，且**判不定不报 FAIL**

| 态 | 含义 |
|---|---|
| `OK` | 判据通过 |
| `MISSING` | 明确缺失（路径不存在、命令返回非零） |
| `UNVERIFIED` | **判不定**：命令跑不起来 / 超时 / 无权限 → 不算失败，照实说"判不定" |
| `SERVICE_DOWN` | 依赖在、**服务没起**（如 H3 7860 / SoVITS 9880）→ 运维动作，不是装配缺口 |
| `SKIP` | 无判据（纯人工/纯内容项） |

把 `SERVICE_DOWN` 单列，是因为"依赖没装"和"装了但没启动"是两件不同的事——
混在一起，报告就会把"服务没开"说成"环境不全"，让人去重装本来好好的东西。

## 三层分级（决定"自动"能自动到什么程度）

| layer | 含义 | 换机动作 |
|---|---|---|
| `bundled` | 仓库自带 | `git clone` 到手 |
| `scriptable` | 有脚本 + 源可达 | 按 `--plan` 第 1 步跑；耗时主要是下载 |
| `manual` | 凭据 / 超大包 / 系统设置 | **必须人工**，见 `--plan` 第 2 步 |

诚实结论：**当前这台机器**的 `scriptable` 层全绿，`manual` 层还差 2 项
（`Prodline_GitBackup` 任务未安装、SoVITS 服务未启动）。
（GitHub Deploy Key 已于 2026-10-01 授权，本行随之更新 —— 清单要跟着实测走。）

## 目录

```
plugins/bootstrap/
├── manifest.toml    ★ 唯一真源：22 条外部依赖（来源/版本/路径/体积/许可/装法/判据/补丁）
├── PATCHES.md       ★ 对第三方软件做过的改动（重装后必须重打的那几处）
├── probe.py         四个动词的实现（只读、零 GPU、不碰生产）
├── index.py         内核接线（登记 4 条命令）
└── assets/
    ├── README.md            每个重建件的来源与用途
    ├── rebuild/             11 个安装/重建脚本（原在 <SOFT>\*）
    └── host-tools/          不在任何 git 仓库的基建件
        ├── repo-backup/         每晚离机备份（push.py + install_task.cmd）
        └── cross-check-hub/     UAT 三模型交叉复检执行器
```

## 换机实操（按顺序）

1. `git clone` 能力仓库 + 建好项目目录结构
2. 装底座：显卡驱动 → Python 3.11.9 → uv → Git → FFmpeg（`manifest.toml` §0/§1）
3. `bootstrap-probe` —— 看清缺什么
4. `bootstrap-plan` —— 按第 1 步装 `scriptable` 层（**每装一个，回去读它的 `patches`，
   照 `PATCHES.md` 重打补丁**）
5. 按第 2 步做 `manual` 层（Deploy Key / 计划任务 / SoVITS 包）
6. `bootstrap-verify` —— 必需项全绿才算装完
7. `bootstrap-collect` —— 若这台的版本与清单不符，`--write` 回填并提交

## 两个已知边界（照实说）

1. **不覆盖项目内容**。`成片/ 角色库/ 场景库/ 配音/ 编剧/ 分镜/` 是**产物不是能力**，
   不在本仓库、也不由本清单安装。换机需自行携带（外接盘 / 另建私有库）。
   装完产线而没有内容，等于空转。
2. **不覆盖 agent 知识**。产线相关 skill（H3 链路 / 配音 / 口型 / 擦字 / 门禁 / UAT /
   托管运维 / 能力仓库结构 / 装机 …）在 `~/.workbuddy/skills/`，**不在本仓库**，同样需另行携带。
   ⚠ **数量会持续增长，本文件不写死数字**（写死必然漂移 → 失效）。迁移时按目录实到实迁。
