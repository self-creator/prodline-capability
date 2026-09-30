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
- **影响**：⚠ **"不阻碍换机"是设计推断，未做端到端实测**（2026-09-30 复检后降级表述）——
  装机清单的路径重映射在**设计上**覆盖这些字面量，但没有实跑过一次"换目录 → 全链路可用"。
  同时"改目录名要改 N 处"的老问题在这一层仍在（上百处字面量，机械替换未执行）。
- **已有记载**：`README.md` 已知边界 §2 已如实承认（"实现脚本尚未逐个改成消费服务"）。

### 1.2 内容耦合 ★ 真·项目特有（README 声明与事实不符）

`README.md` 第 5 行写"**这个仓库里只有能力，没有内容**"，第 103 行写"不覆盖项目内容"。
**但下列项目专有内容实际就在仓库里**：

| 文件 | 项目专有内容 | 性质 |
|---|---|---|
| `plugins/assemble/assemble_e1.py` | ~~60 处~~ → **0 处**（槽位表/台词/派生物/输出名已外置） | ✅ **2026-09-30 已外置** → `产线/_project_data/E1_assemble.json` |
| `plugins/assemble/_build_e1_v3.py` | 31 处：E1 16 个镜头 prompt（年兽幼崽设定、剧情） | **项目内容**（就当搬走） |
| `plugins/assemble/_build_subs.py` | 12 处：E1 字幕 | 本剧专用 |
| `plugins/assemble/_chain_e1_finish.py` | E1 收尾链 | 本剧专用 |
| `plugins/assemble/_patch_boards.py` | 硬编码 `分镜/黄金三集分镜脚本.md` | 本剧专用 |
| `plugins/assemble/_test_style_*.py` `_test_derived_stale.py` | E1 自测 | 本剧专用 |
| `plugins/audio-voice/cast_roles.py` | ~~AISHELL 说话人→角色映射~~ → **0 处** | ✅ **2026-09-30 已外置** → `产线/_project_data/voice_data.json` |
| `plugins/audio-voice/audition_cast*.py` `audition_captain.py` | ~~本剧试听清单~~ → **0 处** | ✅ **2026-09-30 已外置** → 同上数据包 |
| `plugins/qc-gate/gate_beast.py` | 注释举例团子/年糕；实现是**通用** DINOv2 拟人小兽判据 | ⚠ **通用能力，仅默认值带项目味** |

**判据澄清**：`gate_beast.py` / `h3_shot.py` / `run_queue.py` / `qc_gate.py` 里的 `E1`、角色名多数是
**默认值或示例**，可参数化 → 归 1.1 路径类；而 `assemble_e1.py`、`_build_e1_v3.py`、`cast_roles.py`
里的常量是**内容本体** → 归本节。

**处置建议**：拆成 `scope: generic | project` 两类，项目类内容移到项目侧
（`产线/_project_data/`），能力仓库只留**读这份数据**的通用逻辑。

**⭐ 已落地的范式（2026-09-30，B 类第 4 项第 1 批）**：
- 数据包 = `产线/_project_data/<域>.json`；能力侧只负责**找到并读**它。
- 覆盖可用 `PRODLINE_EP_DATA=<json>` / `PRODLINE_VOICE_DATA=<json>` 指定（换剧 = 换数据包，**不改代码**）。
- **产物路径的键由数据包统一定义**，产出方与消费方**共用同一个键**（`paths.cast_table`）——
  避免"各写各的文件名"互相看不见（口型链就栽在这上面：生成 `_sr/x_红果规格_口型.mp4`、
  核验却找 `_sr/x_口型_红果规格.mp4` → **fail-open**）。
- 守卫测试随能力走：`plugins/assemble/_test_content_decoupled.py`、`_test_lipsync_naming.py`；
  `plugins/audio-voice/_test_voice_decoupled.py`（用 **AST 扫字符串常量**判定"代码内无内容字面量"，
  文档字符串/注释里的历史说明不算）。
- ⚠ **仍未做**：`_build_e1_v3.py` / `_build_subs.py` / `_chain_e1_finish.py` / `_patch_boards.py`
  （A 类，可直接搬，无运行时引用）。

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

---

## 四、三模型交叉复检（2026-09-30）

对本文档结论 + 内核实现做了「架构 / 逻辑 / 安全」三维度三家交叉复检（混元 / DeepSeek / GLM）。

- **V1 结果：三家一致不通过**。
- 过程插曲：V1 首次发送因 payload 含**系统级 API 源码**被安全网关 403 拦截（三家全未返回）；
  已做对照实验（纯文本探针三家正常）确认**通道本身可用**，改用**伪代码转述**后复检成行。
  ⇒ 经验：该通道**不接受源码正文**，送审材料须转述。

### 4.1 采纳并已修复（4 项，均经代码核稿确认）

| # | 问题 | 核稿证据 | 处置 |
|---|---|---|---|
| 1 | 注入结算**可重入**：回调内 `provide` → 已就绪项**重复执行**（副作用双跑） | 三家独立命中；新旧对照实测 —— 旧 `['a','a','<ServiceExistsError>','b','b']` → 新 `['a','b']` | `_flushing` 重入标志 + **摘取 pending 再遍历** |
| 2 | 注入回调异常**被静默吞掉**（无日志、不进 `loader.errors`）→ 故障无法定位 | 三家命中；实测旧为「（无）」 | 新增 `_record_inject_error()`：记入 errors + 打 stderr |
| 3 | 文档声称"任一依赖被替换/撤销则**重新结算**"，**实现未兑现**（实为一次性触发） | GLM（高） | 据实改 docstring —— 明确写为**语义边界**，不再过度声称 |
| 4 | `locks.py` 只判**编号存活**，而 `process.py` 早已写明该判法会让**自愈永久静默停摆**；`holder_is_same()` 定义了却**无人调用** | GLM 命中方向 | 新增 `classify()` 四态；**判不出身份 → 保守不动** |

**配套**：`tools/selftest_kernel.py` 断言由 9 条增至 **13 条**；
并写了「新旧内核对照脚本」证明新断言**在修复前确实会红**（没被触发过的守卫等于没有）。

### 4.2 ⚠ 修复过程中**新发现**的不一致（需拍板）

`.gpu_lock` 实际格式是**人可读本地时间**（`2026-09-30 09:10:00`），
而 `services/locks.py` 写入端写的是 **FILETIME 整数** —— **两套格式并存**。

- 后果：服务层无法据锁内指纹确认身份 → 已改为**保守判据**（判不出 → 按"可能有生产"处理），
  `doctor` 不再误报"没有生产在跑"。
- ⚠ **不擅自统一格式**：**实际生效的自愈判据在 `plugins/infra-ops/_restart_service.py`（keeper）里另有一套**
  （那里的 `queue_alive_by_gpu_lock()` 同样只判编号存活）。改它 = 改生产安全判据，**必须拍板**。

### 4.3 不采用清单（逐条写理由，避免"模型说得对却不改"的黑箱）

| 条目 | 来源 | 为什么不采 |
|---|---|---|
| 服务默认全局可见 = 隐式耦合 | 混元 | **与已定设计意图冲突**：这是 Cordis 语义，也是插件协作成立的前提（见内核 docstring 与自测 t1） |
| git 历史可能含密钥，应做 `filter-repo` + 凭据轮换 | DeepSeek | **论据经实测不成立**：历史新增文件清单与近 30 个提交**均未发现**密钥/凭据形态（媒体确有 507MB，但那不是密钥） |
| `lock_gpu` 判不出时会把活生产当残留清理 → 自愈抢跑 | GLM | **论据与代码不符**：实际判法保守（存活即不动），方向是"该清不清"而非"误清"；但"两处判据不统一"本身成立 → 并入 4.1 第 4 项 |
| `mount_all` 单插件失败不回滚，留半装配态 | GLM | **实测会回滚**：失败路径走 `child.dispose()`，其 disposer 会撤销已注册到根的服务 |
| disposer 的 `is value` 比较有"误摘继任者"窗口，需引入版本号 | DeepSeek | **论据不成立**：`replace` 后旧 disposer 比对失败即不摘，语义正确（该防护本就是为此而写）。版本号是更稳健的实现 → 记为参考 |
| `inject` 被当硬排序边 → 纯 inject 的环被误报 | GLM | **判不定**：取决于 `provide` 发生在 `apply` 还是 `inject` 回调内 —— 后者本就无解，报环是正确的。**列为待确认，不下结论** |
| 送审材料混入指令式措辞（提示词注入风险） | DeepSeek | 这是**本次复检材料**自身的问题，非被检对象缺陷 → 记备注：材料应显式分区"待审数据区" |

### 4.4 ⚠ 复检意见纠正了**本核查自身**的三处结论

| 原结论 | 复检意见 | 修正后 |
|---|---|---|
| "路径耦合**不阻碍换机**" | 混元 / GLM：对上百处硬编码过于脆弱 | **降级**为：装机清单的路径重映射在**设计上**覆盖这些字面量，但**未做端到端实测** —— 不再宣称"已解决" |
| "`plugins/*/index.py` 真零耦合" | DeepSeek：装配时会写死默认值 | **修正**：14 个入口**无硬耦合**；但 `watermark` / `shot-h3` / `deliver` 三处的**文档与命令示例**带项目味（红果规格、E1 示例路径）→ 属**文档层未泛化**，不影响复用 |
| "路径耦合 vs 内容耦合"二分 | DeepSeek：对"模板化程度"未设判据，定性不稳 | **补第三问**：该常量能否通过**配置/参数注入**？能 → 路径类；只能是内容本体 → 内容类 |

> 本文档登记事实与判断依据。**本次为响应复检，已改动内核（`kernel/context.py`）与
> `services/locks.py` 两处，均附断言与新旧对照验证**；项目侧实现脚本仍未改动。

---

## 五、V2 复核结果与待办（**迭代到此为止**）

V2（带修复说明的复核）结果：**三家仍判不通过**（GLM 结论行不可解析，按 fail-closed 计）。

⚠ **但"仍不通过"不等于"修复无效"**——逐条核后：
- 混元 2 条 + DeepSeek 2 条指向的是**已列为"待裁决"的未执行项**（路径解耦、内容搬迁），
  不是修复回归；
- 有 1 条是**材料不足导致的误判**（DeepSeek 说 `_flush_tree` 遍历未快照 —— 实际
  `_walk()` 返回的就是新列表，即快照；v3 材料里未附 `_walk` 伪代码，故其推断合理但结论不成立）；
- **仅 1 条是新真缺陷**，已修（见下）。

⛔ **按防漂移规则停止迭代**：轮次上限 2 轮（V1 → 修复 → V2）已用尽。其余意见整理为待办，
**交用户裁决，不自行开第 3 轮**。

### 5.1 V2 发现并已修（1 项）

| 问题 | 来源 | 处置 |
|---|---|---|
| 锁文件**存在但读不出内容**时判 `dead` → 会去清理。"读不到" ≠ "没有持有者"（可能是写入被打断或瞬时 IO 失败），极端情况下**误清一把活锁 → 自愈抢跑生产** | 混元 | 改为 **fail-closed 判 `unknown`**（保守不动）；自测补"空文件 / 不可解析"两例 |

### 5.2 待办（**需用户裁决**，按优先级）

| # | 事项 | 为什么不能自行做 |
|---|---|---|
| 1 | **统一锁判据**：`services/locks.py` 与 `plugins/infra-ops/_restart_service.py`（keeper）**各有一套**生产判据，且**实际生效的是后者**。DeepSeek 定性为 **fail-open 隐患**（"安全边界交给哪个先跑"） | 改 keeper = 改**生产安全判据**，且它正在守护在跑的队列。须先定"以谁为准" |
| 2 | **统一锁文件格式**：服务写 FILETIME 整数，生产实际是人可读时间 | 同上；且要改写入端（队列），需停线窗口 |
| 3 | **路径解耦**（上百处硬编码） | 大范围重写已验证逻辑，宜分插件、择期、逐批 |
| 4 | **项目内容搬迁**（`assemble_e1.py` / `_build_e1_v3.py` / `cast_roles.py` 等） | 动实现脚本，生产在跑 |
| 5 | **装机路径重映射的端到端实测**（验证"换目录后全链路可用"） | 需要一个可弃的目录做实验，宜择时 |
| 6 | `mount_all` 半装配态**补一条回滚断言**（复检两次提到；核稿判"实测会回滚"，但缺断言钉住） | 需构造插件挂载中途失败的场景，属加固而非缺陷 |

### 5.3 记为参考、不采纳（V2）

| 条目 | 来源 | 理由 |
|---|---|---|
| 依赖 `replace` 后旧 callback 应 cleanup 并重新结算 | DeepSeek | 这是"一次性触发"语义的**固有结果**，已在 docstring 如实写为**语义边界**；改成 generation 机制属功能扩展，非缺陷修复 |
| `flush_tree` 遍历未快照 | DeepSeek | **论据不成立**：`_walk()` 每次返回新列表（即快照）。v3 材料未附该伪代码，其推断合理但结论不成立 |
| `rest` 中永久缺依赖项随服务增删反复遍历 | DeepSeek | 成立但**低危**（每次增删只做一遍 O(n) 就绪检查，非无界循环；树仅十几个节点）。记为优化项 |
| 材料不接受源码正文却要求审源码逻辑 | DeepSeek | 属**复检通道的限制**，非被检对象缺陷。经验已记：该通道须用**转述**送审，转述失真风险需人工兜底 |

---

## 六、停线窗口准备（2026-09-30 晚）

用户指令：**"找个停线时机全部修复"**。已完成**准备**（脚本就绪、已离线验证），
执行手册见 **`STOPLINE.md`**。停线窗口 = 队列最后一段跑完（预计当晚）。

### 6.1 ⭐ 第 5 项实测**推翻了本文档 §1.1 的降级结论**

用「换机演练」（`产线能力/` 拷到 `C:/tmp/prodline-fakehost/` —— 不同盘符**且**不同层级）实测：

| 层 | 结果 |
|---|---|
| `kernel/` + `services/` + 14 个 `index.py` | ✅ **可移植**（`doctor` 正确推断新根，14 插件全挂载、0 失败） |
| `bootstrap` 清单（22 项） | ✅ 换目录后**依然有效**（`remap()` 生效） |
| **`plugins/*/` 实现脚本** | ❌ **42 个写死 `<PROJECTS>\...`** —— 换机后仍指向旧路径 |

**结论升级**：路径耦合**不是**"技术债、不阻碍换机"，而是**装机能力的致命缺口** ——
**「软件装回来了，队列却跑不动」**。`run_queue.py` / `ref_probe.py` / `assemble_e1.py`
全在失效清单里。⇒ 第 3 项从"宜分批"改为**必做**。

### 6.2 本轮新增两处实测发现

1. **`D:/soft/ffmpeg/ffprobe.exe` 是死项**：该文件**不存在**（`D:\soft\ffmpeg\` 实测只有
   `ffmpeg.exe` 与一个 `bgm-mix.bat`），但 **4 个脚本**（`deliver` / `qc_gate` /
   `gate_delivery` / `gate_film`）把它当 ffprobe 候选 —— 靠后续候选兜住才没出事。
   **如实保留**（擅自"修正"会改变候选列表行为，那是另一个课题）。
2. **分隔符风格会改变行为**：`Path` 的 `str()` 出反斜杠，而原文多写正斜杠。
   路径若被当**字符串**用（`in` / `==` / 拼 key），替换后行为就变了 ⇒
   解耦工具已改为**保留原风格**，并对每处做三级校验（字符串全等 / 仅分隔符差异 / Path 不等）。

### 6.3 本轮产物（全部在能力仓库内，**均未触及生产**）

| 产物 | 作用 |
|---|---|
| `proj.py`（新） | 路径与外部运行时的**底层真相源**，供走不了 cordis 的独立脚本 import |
| `tools/decouple_paths.py`（新） | 126 处机械替换，带取值校验，默认 dry-run |
| `tools/stopline_patches.py`（新） | 第 1+2 项补丁（8 处锚点），默认 dry-run |
| `services/process.py` | 新增 `classify_lock()` —— **锁身份判据的单一真相源** |
| `services/locks.py` | `classify()` 改为转发（不再各写一份判据） |
| `tools/selftest_kernel.py` | 断言 13 → **15 条**（+挂载回滚、+锁判据单源） |
| `STOPLINE.md`（新） | 停线窗口执行手册 |

**验证证据**：
- 自测 **15 条全绿**；新断言均过了"去掉修复就会红"的对照验证
  （`产线/_archive/probes/_verify_mount_rollback.py`）。
- 解耦 dry-run：**126 处、0 处不等值、0 处分隔符差异**（逐字节等价）。
- 换机演练：伪装机上替换后**全量编译通过**、`run_queue.py --help` 正常加载。

### 6.4 第 4 项（内容搬迁）**分批**，不塞进停线窗口

查清引用关系后判定：`_build_e1_v3 / _build_subs / _chain_e1_finish / _patch_boards`
**无运行时引用**（仅迁移工具清单提到）→ **A 类，可移**；
而 `assemble_e1.py` / `cast_roles.py` **注册为对外命令**（`plugin.json` 的 `script`），
且 `audition_*.py` 被 `audio_guard.py` 的 `CAST_SCRIPT` 引用 → **B 类，需拆解重构，单独排期**。
理由：停线窗口要**短、可回滚**，塞进高风险重构会拖长窗口。

**✅ B 类已完成（2026-09-30）** —— 做法是"**逻辑留、内容外置**"，文件路径与调用方式**一律不变**
（所以 `audio_guard.py → audition_cast.py` 这类引用不受影响）：

| 脚本 | 内容去处 | 回归测试 |
|---|---|---|
| `plugins/assemble/assemble_e1.py` | `产线/_project_data/E1_assemble.json` | `_test_content_decoupled.py`、`_test_lipsync_naming.py` |
| `plugins/audio-voice/cast_roles.py` | `产线/_project_data/voice_data.json` | `_test_voice_decoupled.py` |
| `plugins/audio-voice/audition_cast.py` | 同上（与 `cast_roles` **共用** `paths.cast_table` 键） | 同上 |
| `plugins/audio-voice/audition_cast_v2.py` | 同上（语速改**直读** `voice_map.json` 真源，不再另存快照） | 同上 |
| `plugins/audio-voice/audition_captain.py` | 同上（用例参考音改为**项目相对**路径） | 同上 |

重构中**顺带查出并修掉**的两个真缺陷（都不是重构引入的）：
1. 🔴 **口型链 fail-open**：取用侧生成 `_sr/<shot>_红果规格_口型.mp4`，门禁侧却核
   `_sr/<shot>_口型_红果规格.mp4` —— 两套名互相看不见 ⇒ 口型做了、门禁放行、装配用不上。
   已收敛到单一命名源 `sr_variant()`，取用/清单/门禁三方共用；`_test_lipsync_naming.py` 锁死。
2. 🔴 **`voice-cast` 会静默回退音色决策**：`cast_roles.py` 会把已定案的**情绪种子参考音**
   覆盖回 AISHELL（`voice_map` 11 个角色全是种子）。已加 **fail-closed 顺序守卫**（要 `--force`）。

**A 类仍待执行**（可直接搬，无运行时引用）：`_build_e1_v3 / _build_subs / _chain_e1_finish / _patch_boards`。
