# 能力仓库 · 边界台账（SCOPE）

> 回答两个问题：**① 这套代码依赖《<PROJECT>》这个项目吗？**
> **② 散落在仓库外面的脚本是什么，属于乱归档吗？**
>
> 建立于 2026-09-30。**只做事实登记，不粉饰**。凡"判不定"的一律标注，不写成结论。

---

## 一、依赖矩阵：哪一层真的项目无关

| 层 | 文件量 | 项目耦合 | 证据 |
|---|---|---|---|
| `kernel/` 内核 | ~700 行 | **零** | 全目录无 `douyin` / `<剧名>` 字眼 |
| `services/` 共享服务 | 8 文件 | **零** | `paths.py` 仅在**注释里**提历史；实现是 env → `cordis.toml` → 推断 三级解析 |
| `plugins/*/index.py` 装配入口 | 14 个 | **零** | 统一 `apply(ctx, config)`，只 inject `paths/logging/cli` |
| `plugins/*/` 实现脚本 | ~150 个 | **有** | 见第二节 |

**结论**：**"产线代码没有依赖这个项目"这句话不成立。**
准确说法是 —— **内核与服务层已做到项目无关；实现层没有，且其中一部分是"项目内容"混进了能力仓库。**

### 1.1 路径耦合（技术债，非"项目特有"）

典型写法：`PROJ = Path(r"<PROJECTS>/<PROJECT>")` 写死在脚本头部。

| 插件 | 含项目路径的文件 / 总文件 |
|---|---|
| `audio-voice` | 20 / 26 |
| `qc-gate` | 14 / 32 |
| `assemble` | 10 / 22 |
| `stage-gates` | 9 / 39 |
| `bootstrap` | 9 / 46（多为清单/资产内的路径真源，属**应当**写死） |
| `queue-runner` | 8 / 12 |
| `lipsync` | 6 / 12 |
| `refs` | 6 / 12 |
| `infra-ops` | 4 / 12 |
| `shot-h3` | 4 / 8 |
| `deliver` | 3 / 9 |
| `watermark` | 2 / 8 |
| **`erase-text`** | **0 / 6** ✅ |
| **`uat-review`** | **0 / 6** ✅ |

- **性质**：不是"项目特有"，是**重构只做了一半** —— 路径定义处（`paths` 服务）建好了，但实现脚本没改成 `ctx.paths.resolve(...)`。
- **影响**：**不阻碍换机**（`bootstrap` 的路径重映射覆盖这些字面量）；但"改目录名要改 N 处"的老问题在这一层仍在。
- **已有记载**：`README.md` 已知边界 §2 已如实承认（"实现脚本尚未逐个改成消费服务"）。

### 1.2 内容耦合 ★ 真·项目特有（README 声明与事实不符）

`README.md` 第 5 行写"**这个仓库里只有能力，没有内容**"，第 103 行写"不覆盖项目内容"。
**但下列项目专有内容实际就在仓库里**：

| 文件 | 项目专有内容 | 性质 |
|---|---|---|
| `plugins/assemble/assemble_e1.py` | 60 处：E1 槽位表、红果规格、角色名 | **本剧专用装配**（只认 `ep`，不认"哪部剧"） |
| `plugins/assemble/_build_e1_v3.py` | 31 处：E1 16 个镜头 prompt（年兽幼崽设定、剧情） | **项目内容**（就当搬走） |
| `plugins/assemble/_build_subs.py` | 12 处：E1 字幕 | 本剧专用 |
| `plugins/assemble/_chain_e1_finish.py` | E1 收尾链 | 本剧专用 |
| `plugins/assemble/_patch_boards.py` | 硬编码 `分镜/黄金三集分镜脚本.md` | 本剧专用 |
| `plugins/assemble/_test_style_*.py` `_test_derived_stale.py` | E1 自测 | 本剧专用 |
| `plugins/audio-voice/cast_roles.py` | AISHELL 说话人→角色映射（队长=SSB1365 等） | **项目内容** |
| `plugins/audio-voice/audition_cast*.py` `audition_captain.py` | 本剧试听清单 | 项目内容 |
| `plugins/qc-gate/gate_beast.py` | 注释举例团子/年糕；实现是**通用** DINOv2 拟人小兽判据 | ⚠ **通用能力，仅默认值带项目味** |

**判据澄清**：`gate_beast.py` / `h3_shot.py` / `run_queue.py` / `qc_gate.py` 里的 `E1`、角色名多数是
**默认值或示例**，可参数化 → 归 1.1 路径类；而 `assemble_e1.py`、`_build_e1_v3.py`、`cast_roles.py`
里的常量是**内容本体** → 归本节。

**处置建议**：拆成 `scope: generic | project` 两类，项目类内容移到项目侧
（`产线/_project_data/`），能力仓库只留**读这份数据**的通用逻辑。**未执行，待裁决**（涉及搬动实现脚本，生产队列在跑）。

---

## 二、仓库外面还有什么（散落清单）

### A. `<PROJECTS>\能力工作流\scripts\`（16 文件，9-28）— ⚠ **是乱归档**

收拢前的**旧版产线脚本**，一股脑留在这里：

| 旧脚本 | 能力仓库有对应？ | 判断 |
|---|---|---|
| `h3_shot.py` | ✅ `plugins/shot-h3/h3_shot.py` | 旧副本 |
| `run_queue.py` | ✅ `plugins/queue-runner/run_queue.py` | 旧副本 |
| `dewatermark.py` | ✅ `plugins/watermark/dewatermark.py` | 旧副本 |
| `wm_check.py` | ✅ 同上插件 | 旧副本 |
| `mix_track.py` | ❌ 搜不到同名 | **疑已并入 `assemble_e1.py` STEP 3 混音** |
| `make_narration.py` | ❌ 搜不到同名 | **疑已并入 `assemble_e1.py` 台词轨** |
| `long_video.py` `gen_video.py` `fast_download.py` `gen.bat` `start_webui.bat` | — | 早期工具 |
| `voice_map.json` | ❌ **与 `配音/voice_map.json` 重名** | ⚠ **真源头冲突风险** |

- **全仓库 grep `能力工作流` → 零引用** ⇒ 事实上的**死代码**。
- **结论：属于乱归档**。`mix_track/make_narration` 需**逐行比对确认**是否已被完全取代（判不定，未下结论），确认后整体移入 `产线/_archive/`。

### B. `<CODE>\` — 部分已收拢、原处故意未删

| 目录 | 状态 |
|---|---|
| `prodline-backup/` | 已收进 `bootstrap/assets/host-tools/`；原处保留是**因每晚计划任务指向它** |
| `cross-check-hub/` | 已在 `assets/host-tools/`；原处仍在（40 文件，含运行日志） |
| `h3-service-boot/` | launcher 单点；在 `infra-ops/boot_launcher_replica.py` 有字节级副本 |
| `pc-inventory/` | 装机体检报告 3 份 → 属**调研产物**，非能力 |

### C. `产线/` 内部 — **不是乱归档，是刻意分区**

- **4 个 `runpy` 垫片**：`h3_shot.py` / `qc_gate.py` / `ref_probe.py` / `_restart_service.py`
  —— **被 git 跟踪**，因运行中的队列把旧绝对路径固化在内存/计划任务里。**勿删**。
- **14 个 `_xxx/` 目录 + `_archive/`（98 文件）**：门禁结果与探针 —— **运行态记录**，按设计留项目侧。
- `_archive/attic/`、`_archive/probes/` 是迁移时**已归位**的旧探针。

### D. 与产线无关的异构目录 — **不是乱归档**

`code/` 下：`FastDL` `qwen-novel` `workflow-guide` `ai-drama` `ai-drama-backend` `cordis4j`
`drama-review-hub`（仅 PLAN.md）`video-stack-survey` `workbuddy-migrate`
—— 独立项目 / 第三方工具 / 调研产物，**只是都住在 `code/` 下**。

### E. 真源头冲突与错位（值得单独处理）

1. ⚠ **`voice_map.json` 两份**：`能力工作流/scripts/`（旧）vs `配音/voice_map.json`（真源）→ 拿错即用错音色。
2. ⚠ **`角色库` 同名两处**：`douyin/角色库/`（**通用题材素材**：A2-重生复仇千金等，非本剧）
   vs `<PROJECT>/角色库/`（本剧 6 角色）→ 同名异指，易拿错。
3. ⚠ **本剧文档放在上级目录**：`红果短剧爆款规则.md`、`春节档萌娃剧本企划_*.md`、`题材/`、`角色卡模板.md`
   在 `douyin/` 而非项目内 → `_接续入口.md` 把它们当"必读"，属**轻度错位**（非乱归档）。

---

## 三、待裁决（三项，均不阻塞生产）

| # | 事项 | 为什么需要你定 |
|---|---|---|
| 1 | 项目内容搬迁（`_build_e1_v3.py` / `cast_roles.py` 等 → `产线/_project_data/`） | 要动实现脚本，**生产队列在跑**，属有取舍的重构 |
| 2 | `能力工作流/scripts/` 归档 | 需先判定 `mix_track/make_narration` 是"漏收现役"还是"已废弃" |
| 3 | 实现脚本路径解耦（150 个脚本改用 `ctx.paths`） | 大范围重写已验证逻辑，宜**分插件、择期、逐批**做 |

> 本文档只登记事实与判断依据；**未改动任何生产脚本**。
