# 短剧产线能力 · pipeline capabilities

把一条 AI 短剧产线的能力，从具体项目里抽出来，做成**可插拔的插件树**。

> **一句话边界**：这个仓库**以能力为主**，但现状**尚未做到零内容**。
> 素材（成片、参考图、参考音、BGM）与运行记录（队列、日志、锁、质检结果）**都留在项目侧**，
> 不跟着能力走 —— 否则"复用能力"就会变成"连素材一起搬"。
>
> ⚠ **如实说明**：**内核与服务层已做到项目无关**。
> **内容耦合**正在收敛 —— 2026-09-30 已把**装配内容**（槽位表/台词/派生物，→ `E1_assemble.json`）
> 与**配音内容**（定角映射/试听清单，→ `voice_data.json`）从实现脚本里外置到项目侧
> （`产线/_project_data/`）；**仍在仓库内的**：镜头 prompt（`_build_e1_v3.py`）等 A 类脚本。
> 完整清单与处置建议见 **[SCOPE.md](SCOPE.md)**。
>
> 📌 **内容外置范式**：能力脚本只留"**怎么做**"，"**做什么**"放数据包；
> 用 `PRODLINE_EP_DATA` / `PRODLINE_VOICE_DATA` 换数据包即可换剧。有回归测试守着
> （`_test_content_decoupled.py` 用 AST 判定"代码内无内容字面量"）。

判断一个文件该不该进来的问法：**"换个项目、换台机器，它还有用吗？"**

---

## 底座：Cordis 风格的插件内核

参照 **DeepSeek Harness（dsh）** 的架构主张 —— *"dsh ≈ Cordis 插件框架 + 一堆官方插件"*，
内核只管三件事，其余全是插件：

| Cordis 内核的三项职责 | 本仓库的落点 |
|---|---|
| 插件向共享 **Context 贡献服务（Service）** | `kernel/context.py` 的 `ctx.provide()` / 依赖注入 |
| 插件用**类型化事件（Event）**协作 | `ctx.on/emit/parallel/bail/waterfall`（沿 Context 树冒泡） |
| 每次注册都是**可逆副作用（Effect）** | `ctx.effect()` / `ctx.on_cleanup()`，卸载时 LIFO 撤销 |

于是，这里**没有需要打补丁的"特权内核"**：加一项能力 = 往 `plugins/` 里加一个目录，
不改内核，也不改别的插件。想摘掉一项能力 = 在装配清单里把它关掉。

细节与设计权衡见 [`ARCHITECTURE.md`](ARCHITECTURE.md)。

---

## 能力清单

| 阶段 | 插件 | 能力 | 主要命令 |
|---:|---|---|---|
| 1 | `bootstrap` | **装机**：外部依赖清单 / 反向采集 / 分层装配计划 / 硬判据验收 | `bootstrap-probe` `bootstrap-plan` `bootstrap-verify` `bootstrap-collect` |
| 5 | `infra-ops` | 托管运维：launcher / 幂等自愈 / 三类锁 / 只读体检 | `infra-status` `infra-ensure` |
| 10 | `shot-h3` | 出片：H3 生成 → 超分 → 规整到红果规格 | `shot` |
| 15 | `refs` | 参考图/参考音生产与探查（身份一致性的上游） | `refs-build` `refs-probe` |
| 20 | `queue-runner` | 串行队列守护：出片 → 质检 → 不合格换 seed 重出 | `queue` |
| 25 | `audio-voice` | 配音/音色/BGM：Qwen3-TTS 情绪种子 → SoVITS 零样本克隆 | `voice-seed` `voice-cast` `trim-seeds` |
| 30 | `stage-gates` | 七阶段工作流门禁（第 0–8 关规则型门禁） | `gate` |
| 35 | `watermark` | 水印检查与去除 | `wm-check` `dewatermark` |
| 40 | `qc-gate` | 成片量化质检 L1–L5（全 CPU，可与出片并行） | `qc` `qc-identity` `qc-beast` |
| 45 | `lipsync` | 口型（LatentSync） | `lipsync` |
| 50 | `erase-text` | 幻觉文字擦除（PP-OCRv5 + big-lama，全 CPU） | `erase` |
| 60 | `assemble` | 粗剪装配（槽位铺排 + 台词轨 + BGM） | `assemble` `manifest` |
| 70 | `deliver` | 交付包与 AI 内容标识 | `deliver` `ai-label` |
| 80 | `uat-review` | UAT 三方矩阵复检 | `uat` |

每个插件目录里都有一份自己的 `README.md`，写明**职责 / 命令 / 要点与坑**。

---

## 快速开始

```bash
python capability.py list                  # 这台机器实际挂载了哪些能力
python capability.py doctor                # 自检：路径 / 运行时 / 插件树 / 生产互斥
python capability.py dump-config           # 实际生效的装配配置与用到的层
python capability.py info qc-gate          # 某个能力的详情 + 它的 README
python capability.py run qc -- --all       # 执行某个能力登记的命令
python capability.py run bootstrap-probe   # 本机基础设施体检（换机第一步）

python tools/run_tests.py                   # 全量回归（判据由仓库自动发现，见下）
python tools/selftest_kernel.py            # 内核契约自测（15 条断言）
```

⭐ **全量回归只有一个入口**：`tools/run_tests.py`。
判据**不是一份手工清单** —— 运行器自己扫仓库，靠两条自声明规则发现：
① 文件头注释 `regression: direct` / `regression: selftest`（取的是**真注释记号**，
不是正则扫原文，故文档里举例不会误触发）；② 文件名约定 `_test_*.py` / `selftest_*.py`。
依赖产线 venv 的判据用 `interpreter: qc` 自声明解释器（路径经 `proj.py` 解析，
机器路径**不写进仓库**）。

⭐ **`tools/` 顶层必须二选一表态**：是判据，或写 `# not-a-test: <理由>`（**理由不得为空** ——
空理由就是静默豁免）。不表态 = 拒判。理由：一个忘了声明的新判据会**静默缺席**，
而漏跑一个判据的输出与"全部通过"**逐字相同**。

⭐ **"判据形状"的文件名在哪儿都要表态**：文件名匹配
`gate_* / check_* / audit_* / verify_* / guard_* / _test_* / selftest_*` 的脚本，
**即使不在 `plugins/` 顶层**，也必须二选一 —— 进套件，或在
**`tools/test_manifest.json`** 里登记「为什么它不进回归套件」（理由不得为空）。
未登记 / 理由为空 / 条目指向已不存在的文件 ⇒ **一律拒判 rc=3**。
为什么用**清单**而不是给每个门禁本体加注释：那二十余个 `gate_*.py` 是**产线门禁本体**，
改源码会动到门禁指纹与派生新鲜度，属**停线窗口**的事，不该夹在一次推送里做。

⚠ 边界如实：**名字不像判据**的实现脚本（`plugins/` 下 78 个索引/库/流程件）仍只**披露计数**。
本节只保证"看起来是判据的东西不会无声漏跑"，不等于"所有脚本都已表态"。

发现面自身也有自检：

```bash
python tools/run_tests.py --list            # 只列出判据，不运行
python tools/run_tests.py --selftest        # 给"发现面"自己做体检（造样本逐条判对/判错）
```

---

## 出站闸门：推送前预检（`tools/preflight.py`）

备份脚本在**两个时刻**各跑一次预检 —— 这不是冗余，两次的**结论强度不同**：

| 时机 | 扫描对象 | 作用 |
|---|---|---|
| 提交前（0.5） | 工作树（索引 ∪ 未跟踪） | **快速反馈**：早失败、少做无用功 |
| **提交后 · 推送前（3.5）** | **临时工作树**（把该提交 `git worktree add` 检出到临时目录，**在那边跑完整预检**） | **权威判定**：五项检查天然作用在同一棵树上，不存在分项口径问题 |

⚠ 为什么权威层是"换 ROOT"而不是"在预检里切模式"：曾让预检按提交号扫，但只做到**局部** ——
语法/内容泄漏走提交树，断链与内容解耦仍读工作树，于是"唯一权威扫描对象 = 提交树"这句
**在实现上只兑现了一部分**（复检三家一致判为"口径名不副实"）。换成临时工作树后，
五项检查**天然同源**，不需要靠约定维持一致。临时工作树用完即清，不留 `git worktree` 登记。

权威层还要求预检交出**回执**（`--receipt`），里面记着**被检对象的 tree sha**、
**本次运行的 `run_id`** 与**时间戳**；备份脚本**自己重算** `git rev-parse HEAD^{tree}` 并比对 ——
若对不上/受检文件数为 0/没有回执/`run_id` 不是本次的/回执超过新鲜度上限（900s），**一律拒推**。
为什么要有这一层：光靠"输出里有标记"仍是**自声明**，一个 `sys.exit(0)` 的桩也能打印标记；
只有把判据绑到**被检对象 + 本次运行**上，桩才无法蒙混（也不能拿上一轮的回执顶包）。

若权威层拒绝，备份脚本会**回滚本次提交**（`reset --mixed`，工作树内容保留）——
否则那段没过闸的内容会留在本地历史里，下次推送照样带上去。
⚠ 回滚目标是**提交之前**的 sha；目标等于当前 HEAD 时**直接判失败** ——
那种 `reset` 会返回 0 但什么都没退，报"已回滚"就是**伪成功**（这条由自检抓出并加了守卫）。
⚠ 整段推送流程由 `push.lock` 串行化：并发推送会与"拒绝后回滚"打架。

**回滚失败 ⇒ 停线**（`push_state.json` 里的 `blocked` 标记）：坏提交留在树上时，
之后**每一次**权威复核都必拒。若链路继续跑，只是每晚重复失败一次，而"`last_success`
不再刷新"这件事**只在有人主动看 `--health` 时才可见** —— 那就是"看起来还在备份、其实早已停摆"。
=> 置位后**阻断后续运行**（rc=8，挡在取锁/联网/预检**之前**），`--health` 单独报一档 rc=4
（与"断供"分得开：混在一起会让人去查网络，真正要做的是一条 `git reset`）；
人工 `git reset --mixed <上一个干净提交>` 后 `python push.py --unblock` 解停。

**检查项**：P1 语法 / P2 交叉引用断链 / P3 内容解耦 / P4 内容泄漏（A1 内容本体 · A2 内容资产名
· A3 路径耦合技术债，A1/A2 命中即阻断）/ P5 远端可见性 / P6 权威树回执。

⚠ **P5 是 fail-closed**：只有"探到 200（公开库）"和"探到 404（匿名不可读 ⇒ 按私有处理）"
两种结论能放行；**探不到一律拒推**。理由是探测失败时匿名视角下「私有」与「公开」**同形** ——
放行等于赌它不是公开库，而本仓库历史含本机路径与旧目录名，泄漏不可逆、少一晚备份可恢复。

⚠ **声明例外必须"用过"**（`tools/leak_allowlist.json`，第十轮新增）：
例外只存**串摘要**，所以一条过期例外**内容未知、且不会被收回** —— 它是一张免罪符。
失效场景很现实：某文件里的本机路径被清掉后例外却留着，将来同一串**回归**时会被**静默豁免**。
⇒ 逐条判"本次扫描到底用上没用上"，**一条都没用上即拒推**；处置只有一行：删掉那条。
判定是**确定的**（用过没用上，扫描过程自己知道），不适用"判不定不报 FAIL"。
另外「**没扫成**」与「扫过、没有孤儿」是两件事：前者返回"无从判定"而不是"零孤儿"，
否则"没扫"会被读成"干净"。

---

## 换机装配：从 GitHub 拉下来之后

> 本仓库**只带得走能力代码**（约 1 MB）。跑起来还要约 380 GB 的外部软件与权重，
> 它们**不在 git 里** —— 所以仓库里放了一张**声明式依赖清单**。

```bash
python capability.py run bootstrap-probe    # ① 看清这台机器缺什么（只读）
python capability.py run bootstrap-plan     # ② 分层装配计划（可自动 / 须人工）
python capability.py run bootstrap-verify   # ③ 验收：required 缺失即 rc=3
python capability.py run bootstrap-collect  # ④ 反向采集本机真值，查清单是否漂移
```

**三层分级**（决定"自动"能自动到什么程度）：

| layer | 含义 | 换机动作 |
|---|---|---|
| `bundled` | 仓库自带 | `git clone` 到手 |
| `scriptable` | 有脚本 + 源可达 | 按 `--plan` 第 1 步跑（耗时主要在下载） |
| `manual` | 凭据 / 超大包 / 系统设置 | **必须人工**，见 `--plan` 第 2 步 |

**关键文件**：
- `plugins/bootstrap/manifest.toml` —— 22 条外部依赖的**唯一真源**
  （来源 URL / 实测版本 pin / 装到哪 / 体积 / **许可** / 装法 / 可执行判据 / 关联补丁）
- `plugins/bootstrap/PATCHES.md` —— **我们对第三方软件做过的改动**。分清两类：
  **改了上游代码**的（LatentSync 的 4 处）**重装后必须重打，漏一处就崩或联网挂**；
  只是**用法/配置**的（VSR 的 import 顺序与 mkldnn 开关、ComfyUI 的量化 checkpoint）按文档用即可。
- `plugins/bootstrap/assets/` —— 从 `<SOFT>\*` 与 `<CODE>\*` **收拢回来的重建脚本**
  （`install.bat` / `_manual_install.py` / `_patch_insightface.py` / `push.py` / 交叉复检工具…）。
  它们原本**一个都不在任何 git 仓库**，而 D 盘是租赁机数据盘、到期清空。

**五态判据**（沿用本项目铁律「判不定的事不报 FAIL」）：
`OK` / `MISSING` / `UNVERIFIED`（判不定，不算失败）/ `SERVICE_DOWN`（依赖在、服务没起）/
`SKIP`。把 `SERVICE_DOWN` 单列，是为了不把"服务没开"误报成"环境不全"。

⚠ **两个边界**：本清单不覆盖**项目内容**（成片/角色库/配音/编剧/分镜 —— 是产物不是能力），
也不覆盖 **agent 知识**（`~/.workbuddy/skills/` 下的产线相关 skill；**数量持续增长，
以目录实际内容为准**）。二者换机都需另行携带。

---

## 目录结构

```
prodline-capability/
├── capability.py           统一入口（装配器：list / info / doctor / dump-config / run）
├── cordis.toml             基线装配清单（进 git，团队共享）
├── cordis.local.toml       本机覆盖层（不进 git）
│
├── kernel/                 ★ 内核（只做三件事）
│   ├── context.py            Context / 服务注册 / 依赖注入 / 事件 / 可逆副作用 / Fiber
│   ├── loader.py             插件发现 → 依赖拓扑排序 → 挂载（单插件失败被隔离）
│   └── config.py             装配分层（cordis.toml → .local → --patch），深合并
│
├── services/               ★ 共享服务（插件之间的协作契约）
│   ├── paths.py              全仓库唯一的路径定义处
│   ├── logging.py            日志 + stdio 编码加固（GBK 崩溃的根上解法）
│   ├── process.py            进程存活 / **进程身份**（防 PID 复用）
│   ├── locks.py              三类锁的语义（gpu / guard / keeper）
│   ├── provenance.py         派生物溯源（源 md5，防"静默用旧版"）
│   ├── media.py              ffprobe 探测 + 红果规格三态判定
│   └── cli.py                命令注册表
│
├── plugins/                ★ 一个能力 = 一个插件
│   ├── bootstrap/            ★ 装机能力（唯一"非业务"插件）：
│   │     manifest.toml         22 条外部依赖的唯一真源
│   │     PATCHES.md            对第三方软件的改动台账
│   │     probe.py              probe / plan / verify / collect
│   │     assets/rebuild/       从 <SOFT>\* 收拢的 11 个重建脚本
│   │     assets/host-tools/    不在任何 git 仓库的基建件（备份工具、交叉复检）
│   └── <name>/
│       ├── plugin.json       元数据与依赖声明（加载器读的唯一契约）
│       ├── index.py          apply(ctx, config)：登记服务/命令
│       ├── README.md         职责 / 命令 / 要点与坑
│       └── <实现>.py         成熟代码，原样保留
│
├── docs/                   方法论（跨插件）
└── tools/                  run_tests.py（全量回归唯一入口）· preflight.py（推送前预检）
                            test_manifest.json（判据形状脚本的"为何不在套件里"登记表）
                            selftest_kernel.py（内核契约）· check_refs.py（断链）
                            decouple_paths.py（路径解耦）· leak_allowlist.json（泄漏声明例外）
```

---

## 加一个新能力

1. `mkdir plugins/<name> && cd plugins/<name>`
2. 写 `plugin.json`（`name` / `title` / `description` / `stage` / `inject` / `requires` / `commands`）
3. 写 `index.py`：`def apply(ctx, config)` 里用 `ctx.get("cli").command(...)` 登记命令
4. 写 `README.md`（**必须写"要点与坑"** —— 只说"做什么"的 README 对下一个人没用）
5. 在 `cordis.toml` 里登记一行

**内核不需要改。** 如果发现"必须改内核才能加这个能力"，那说明内核的抽象错了，
该改的是内核，而不是绕过它。

---

## 与项目的关系

- 本仓库是**通用产品**，与项目解耦 —— 2026-10-01 从 `<项目根>/<旧目录名>/` 迁到
  `<能力仓库根>/`（理由：通用能力不该住在某个项目里，也不该叫项目名）。
- **项目根由使用方显式给定**，三条路（优先级从高到低）：环境变量 `PRODLINE_PROJECT`、
  `cordis.toml` 的 `[paths] project_root`、仓库根的 `project.txt`（一行路径，不进 git）。
  **都没有时 `proj.py` 当场报错** —— 不猜。因为"按上级目录推断"在迁出后必然算错，
  而一个"看着合理其实是错的"路径会变成**假绿**，比报错危险得多。
- **运行态工作区**是 `<项目根>/产线/`：队列 JSON、日志、锁、状态、质检结果都在那里。
  本仓库不写它，只读它。
- **过渡垫片**：`<项目根>/产线/` 下有几个转发文件（`h3_shot.py` / `qc_gate.py` /
  `ref_probe.py` / `_restart_service.py`）。它们存在的原因是**迁移时有队列正在跑**，
  而那些进程把脚本的绝对路径固化在启动时的内存里。确认没有在跑的队列后可以删除，
  判据：`capability.py run infra-status`。

---

## 已知边界（照实说，不粉饰）

1. **多数插件是"工具型"而非"服务型"**。它们之间没有服务契约，但确有**顺序**契约
   （如 `qc-gate` 运行时要 import `stage-gates` 的 `gate_editing`）。这类依赖用
   `requires` 表达，而不是硬套服务注入 —— 硬套会造出一个**不存在的假契约**。
2. **插件实现仍是目录内的扁平模块**（老代码靠 `sys.path.insert(0, HERE)` 找兄弟，
   导入簇不能拆）。它们**尚未**逐个改成 `from kernel import ...` 消费服务。
   内核与服务层是**真实的、被 CLI 装配路径执行的**，但实现脚本的主体逻辑仍是原样代码。
   这是刻意的取舍：**先把"停在跑生产"的前提下完成收拢，再逐个演化**，
   而不是在队列运行时大规模重写已验证的逻辑。
3. **标定文件随插件走，逐段台账留在项目侧**。阈值/锚点（身份锚点、兽锚点、画风基线模板）
   是判据参数，跟能力走；而 `_style_baseline.json`（逐段登记）、`_derived_state.json`
   （派生物 md5 登记）是**会随项目增长的运行记录**，留在项目工作区。
4. **装配只在"未就位"时才是优势**。换机装配这套东西**不会让当前机器跑得更好** ——
   它的价值全部兑现于"这台机器没了"的那一天。所以它天然容易被推迟，
   也正因如此必须**把清单进 git 当作纪律**（依赖会变、补丁会加，清单跟不上就等于没有）。
5. **注入是"一次性触发"，不是"依赖变化即重算"**。`inject(deps, cb)` 在 deps 全部就绪时
   执行**一次**即出列；此后依赖被 `replace` / 撤销**不会重新触发**，已建立的 child 也不拆。
   本文件原先写作"任一依赖被替换/撤销则重新结算" —— 那是**过度声称**，
   2026-09-30 三模型复检指出后已据实修正（见 [SCOPE.md](SCOPE.md) §4.1）。
6. ⚠ **锁文件格式两套并存（已知不一致）**：`services/locks.py` 写入端写的是 FILETIME 整数，
   而生产中的 `.gpu_lock` 实际是**人可读本地时间**。服务层因此只能对持有者身份**保守判定**
   —— 判不出 → 按"可能有生产"处理（宁可不动，也不误报"没有生产在跑"）。
   **统一格式（或统一判据）需拍板**：实际生效的自愈判据在 `plugins/infra-ops/` 里另有一套。
7. **实现脚本仍是原样代码**（见 §2）→ 故此文件所述的"零耦合"只对 `kernel/`、`services/`
   与 `plugins/*/index.py` 成立，**不覆盖实现脚本**。完整边界台账见 [SCOPE.md](SCOPE.md)。
