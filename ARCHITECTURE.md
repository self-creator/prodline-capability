# 底座设计：Cordis 风格的插件内核

> 本文回答一个问题：**为什么是这套结构，以及每一处设计取舍的代价是什么。**
> 只写"实现了什么"的架构文档，对下一个人没用 —— 有用的是"为什么不那样做"。

## 〇、参照对象与查证

本仓库的底座参照 **DeepSeek Harness（dsh）** 的架构主张。其官方表述（2026-09-30 查证）：

| 出处 | 原文要点 |
|---|---|
| <https://deepseek.com/harness/en> | "Cordis kernel — The Cordis kernel manages plugin mounting, unmounting, and dependencies. Agent capabilities live in the plugins." / "Everything is a plugin." |
| <https://deepseekharness.online/en/guide/architecture> | "Cordis offers spatiotemporal composability: the meta-framework handles only plugin loading/unloading and dependencies; every concrete component is a distinct Cordis plugin; plugins cooperate through Cordis services and events." / "There is no privileged kernel to patch." / "every registration is a reversible side effect, undone when its plugin unloads." |
| 同上（架构说明） | dsh 的配置是**分层叠加**的：`profile → bundle → cordis.patch.yml → --patch`；一条 `dsh --profile web --dump-config` 可以打印出**这台机器实际会启动的配置树**。 |

**采纳什么、不采纳什么**（不是照搬）：

- **采纳**：薄内核 + 一切皆插件 + 服务注入决定依赖（而非装载顺序）+ 注册皆可逆副作用 + 装配分层 + `dump-config` 可查。
- **采纳**：`requires` 与 `inject` 分离（理由见第四节 —— 这是 dsh 没直接讲、但本项目必须自己解决的一处）。
- **不采纳**：TypeScript/Node 生态、npm 包分发、热重载与"运行时自我改造"。本仓库是**本地产线工具**，
  需要的是"改一个脚本不用改别处"和"摘掉一个能力不用动内核"，不是运行时的动态重组。
  照搬一个面向插件市场的运行时，只会给一条已在生产中的产线增加故障面。
- **不采纳**：`cordis.yml` 的文件格式。改用 TOML（标准库 `tomllib` 直读，**零第三方依赖**）。
  一条要在无网沙箱里跑的生产线上，多一个第三方依赖就是多一个会失效的点。

---

## 一、内核的三项职责 → 本实现映射

内核代码约 700 行（`kernel/`），只做三件事：

### 1) 服务（Service）—— 插件把能力贡献给共享 Context

```python
def apply(ctx, config):
    ctx.provide("paths", Paths(project_root))      # 贡献
    ctx.get("cli").command("qc", ...)              # 取用别人贡献的
```

插件之间**不互相 import**，而是通过声明 `inject` 取用服务。于是"换掉一个实现"只要换提供者，
消费方自动改用新实现 —— 这是"可插拔"的实际含义，也是"谁依赖谁不由文件顺序决定"的实现方式。

### 2) 事件（Event）—— 类型化协作

`ctx.on(name, fn)` 注册；四种触发语义：

| 方法 | 语义 | 典型用途 |
|---|---|---|
| `emit` | 全部触发，丢弃返回值，**近处（本作用域）优先** | 通知 |
| `parallel` | 全部触发，**收集**返回值 | "各插件各投一票" |
| `bail` | **短路**：第一个非 None 即终止 | "谁能处理谁处理" |
| `waterfall` | **串接**：上一个的返回值作为下一个的入参 | 中间件式改写 |
| `broadcast` | 向**本作用域及全部后代**广播（与 emit 反向） | 关停、统一遥测 |

事件沿 Context 树**向上冒泡**（与 DOM 一致），因此"子插件能听到父级的事件，反之不能"。
需要向下通知时用 `broadcast` —— 它是本实现显式补的一条路径，没有改 `emit` 的语义。

### 3) 可逆副作用（Effect）—— 卸载是真的卸载

```python
ctx.provide("qc", service)          # 卸载时自动撤销
ctx.on("film.done", handler)        # 卸载时自动摘掉
ctx.effect(lambda: open_and_return_closer())   # 任意资源，注册即生效、卸载即撤销
```

撤销按 **LIFO** 执行，并且**幂等**（重复 `dispose()` 不会重复撤销）。
`Fiber` 是插件的一次"挂载实例"，状态机 `PENDING → LOADING → ACTIVE → FAILED/DISPOSED`。

---

## 二、服务的可见性：**默认全局**，`isolate` 才是作用域

这是本实现里最容易做错、也最重要的一条语义。

**默认注册到整棵树的根，全局可见。** 理由：服务存在的意义就是让插件**协作**；
如果默认只在插件自己的作用域可见，插件之间就无法互相取用服务，整个架构立刻不成立
（`capability.py` 连各插件登记的命令都收集不到）。

需要"只在本作用域可见"时显式 `isolate=True`：子作用域的注册会**遮蔽**全局同名服务，
且不泄漏给父级。用于同能力多实例、A/B 两套实现并存。

> **代价（照实说）**：全局默认意味着一个插件注册的服务名如果撞车，会**直接报错**
> （`ServiceExistsError`），除非显式 `replace=True`。这是刻意的 —— 静默覆盖会让行为
> 取决于装载顺序，而"不依赖顺序"正是内核存在的理由。
> 换句话说：**宁可装配期就炸，也不要在生产中途行为漂移。**

---

## 三、装配分层：`cordis.toml` → `cordis.local.toml` → `--patch`

```
cordis.toml          基线（进 git，团队共享）
cordis.local.toml    本机覆盖（不进 git）
--patch <file.toml>  命令行追加层（可多次）
```

按顺序**深合并**：`[plugins.qc-gate] enabled = false` 只关掉这一个插件，
其余插件与它们各自的 config 原样保留。

`capability.py dump-config` 会把**实际生效的配置**与**用到的层**一起打出来。
这条命令不是装饰：配置分层最大的风险是"以为读的是 A 层，实际生效的是 B 层"，
不把生效结果打出来，排查时会一直在错的地方找。

---

## 四、依赖的两种来源：`requires` 与 `inject`（为什么不能只有一种）

| 声明 | 粒度 | 含义 | 例子 |
|---|---|---|---|
| `inject` | **服务级** | 我要 `paths` 服务可用 | `qc-gate` 要 `paths` / `logging` / `cli` |
| `requires` | **插件级** | 我要某个插件先挂上 | `queue-runner` 要 `shot-h3`、`stage-gates`、`qc-gate` |

**为什么不能只用服务注入**：本仓库的多数插件是"**工具型**"而非"服务型"。
它们之间没有服务契约，但确有**顺序**契约 —— 例如 `qc-gate` 运行时要用
`sys.path` 动态 import `stage-gates` 里的 `gate_editing`。这是**真实存在的依赖**，
但不是一个服务契约。

把这类依赖硬套成服务注入，会造出一个**不存在的假契约**：
`stage-gates` 并不"提供 `gate_editing` 服务"，它只是凑巧有一批同目录的脚本。
用 `requires` 表达"顺序 + 可导入"，才是诚实的说法。

> 这是一个 dsh 没有直接回答的问题（它的官方插件基本都是服务提供者，且统一在 TS 模块体系里）。
> 本地脚本型产线的现实是"多数能力是可执行工具"，所以必须把这两种依赖分开表达。

**循环依赖必须报错**，而不是取一个"看起来能跑"的顺序 —— 隐式的环一旦被静默打断，
行为就取决于字典遍历顺序，那是最难查的一类 bug。

---

## 五、插件契约：一个目录 = 一个能力

```
plugins/<name>/
  plugin.json     name / title / description / stage / inject / provides / requires / commands
  index.py        def apply(ctx, config)  ← 唯一入口
  README.md       职责 / 命令 / **要点与坑**
  <实现>.py       成熟代码，原样保留
```

以**文件路径**载入插件（而非包 import），于是插件目录名可以带连字符（`qc-gate`）：
**目录名对人可读，模块名对 Python 合法，两者不必互相迁就。**

---

## 六、内核刻意**不做**的事

薄内核的价值有一半来自"拒绝"：

| 不做 | 理由 |
|---|---|
| 不做业务逻辑 | 判定标准：*"去掉它，插件树还转得动吗？"* 转得动，就不该在内核里。 |
| 不做自动恢复/重试 | 恢复策略是**能力**（见 `infra-ops` 插件），不是内核职责。内核只保证"卸载干净"。 |
| 不做顺序隐式推断 | 依赖必须**显式声明**。让内核去猜，就会造出"换了装载顺序才现形"的故障。 |
| 不做静默降级 | 依赖缺失**照实报**（`loader.report` 里 `warnings` / `failed` 分列），不装作成功。 |
| 不吞异常 | 单个插件失败被**隔离**并记录 traceback；但绝不把失败变成"看起来正常"。 |

---

## 七、契约是可执行的：`tools/selftest_kernel.py`

内核的语义不会报错地漂移，只会**让行为"变得不太一样"**。所以九条契约写成了断言：

```
1  服务默认全局可见 / isolate 才就近遮蔽
1b 卸载子级不误伤父级、撤销自身注册
2  重复提供同名服务必须报错（不静默覆盖）
3  依赖注入：依赖不全不执行
4  事件：冒泡(近→远) / 短路 / 串接
5  副作用可逆：卸载时撤销
6  插件树：单插件失败被隔离
7  卸载即撤销自身注册（且幂等）
8  parent 类型守卫（防 Context('root') 这类语义错）
```

**这不是覆盖率测试**，只钉住契约。价值是当场兑现的：写内核第一版时，
第 1 条（服务可见性做成了子作用域）与第 8 条（`Context("root")` 把字符串当父级）
都是被这组断言抓出来的 —— 前者会让**整个架构不成立**，而它在手工点测里完全不显眼。

---

## 八、迁移期间的两条硬约束

这次重构是在**一条正在跑 GPU 生产的产线**上做的（队列已连续跑了数小时，单段 2–3h）。
所以有两条不可协商的约束：

1. **只改会失效的东西。** 脚本里硬编码的绝对路径搬完依然正确，一律不动。
   把 70 个文件里"顺手美化"成相对路径，才是真正的风险来源。
2. **旧位置必须留转发垫片。** 运行中的队列进程把 `h3_shot` / `qc_gate` / `ref_probe`
   的绝对路径**固化在启动时的内存里**；计划任务里固化着 `产线/_restart_service.py`。
   文件一搬，它们的下一步就失败。垫片只做 `runpy.run_path` 转发，不改变任何行为。

> 一个附带的教训：写这种重构脚本时，**"替换串包含原串"会导致重入时自我嵌套**
> （`PROJ = HERE.parent` → `HERE.parents[2]` → `HERE.parents[2]s[2]`）。
> 它第一次跑完全看不出来，只在"再跑一次补齐产物"时现形。
> 现在 `patch_file` 里有显式守卫直接抛错，退出码来自编译器而不是肉眼。

---

## 九、装机清单：为什么"依赖"也必须进仓库

前八节讲的是**插件树怎么组织**。这一节讲一个更容易被忽略的问题：
**这套插件树，落到一台新电脑上根本跑不起来。**

### 9.1 问题的形状

`git clone` 带得走 1 MB 代码，带不走：
- 约 380 GB 外部软件（ComfyUI 230G、H3-ONNX 88G、LatentSync 14G、SoVITS 14G…）
- 数十 GB 模型权重（且**各许可不同**：Apache-2.0 / MIT / GPL-3.0 / MiniMax 社区许可）
- 系统级装配（计划任务、Deploy Key、显卡驱动）
- **重建脚本本身**（`install.bat` / `_manual_install.py` / `_patch_insightface.py`…）
  —— 它们原本散在 `D:\soft\*`，**一个都不在任何 git 仓库**

最后一条最阴：D 盘是**租赁机的数据盘，到期清空**。也就是说"怎么装"这件事
曾经只存在于**一台会消失的机器**的磁盘上。

### 9.2 取舍一：不承诺"一键全自动"

业界同类做法（conda `environment.yml` / `Brewfile` / WinGet Configuration）都在
**声明式清单 + 幂等 apply** 这条线上。本项目采用同样的路线，但**明确承认三层**：

| layer | 谁来做 | 为什么不能更多 |
|---|---|---|
| `bundled` | git | —— |
| `scriptable` | 脚本 | 源可达就能重建，但**下载耗时不可压缩**（H3 权重 8.8G、ComfyUI models 224G） |
| `manual` | **人** | 凭据必须人工授权；`schtasks.exe` 被本机策略拉黑；8 GB 整合包与 19 GB 数据集需人工取件 |

把 `manual` 层**列出来**，比假装能全自动有用 —— 否则第一次换机必在"凭据从哪来"卡住。
所以 `--plan` 把第 2 步（人工）与第 1 步（脚本）分开输出，不做成一件事。

### 9.3 取舍二：补丁单独立账，且分清"改了代码"与"只是配置"

重装回来的是**上游原版**，我们的改动不在里面。`PATCHES.md` 因此必须区分：

- **源码修改**（如 LatentSync 的 VAE 离线化、去 `rmtree`、insightface 可选导入）
  → **漏打即崩或联网挂**；其中改 `site-packages` 的那条，**重装该库就会被覆盖，必须重跑补丁脚本**。
- **用法约束**（如 VSR 必须 `torch` 先于 `paddle` 导入）
  → 代码没改，但**顺序本身就是契约**，改顺序会崩。这类最容易被当成"随手写的"而丢失。
- **配置**（如 ComfyUI 换 nvfp4 AWQ 编码器省 10.7 GiB 内存）
  → 不动上游，改工作流即可。

三类的"重打成本"和"漏掉的后果"完全不同，混成"一些优化"就丧失了可操作性。

### 9.4 取舍三：判据五态，且 `SERVICE_DOWN` 必须单列

沿用本项目铁律「**判不定的事不报 FAIL**」：
`OK` / `MISSING` / `UNVERIFIED` / `SERVICE_DOWN` / `SKIP`。

其中 `SERVICE_DOWN`（依赖在、服务没起，如 H3 7860 / SoVITS 9880）**必须与 MISSING 分开**：
混在一起，报告会把"服务没开"说成"环境不全"，于是人去重装本来好好的东西。
这个区分做过实测 —— `--verify` 曾把**第一条判据（恰好通过的）**当失败原因打印，
是一个"看着合理、实为误导"的 bug，已修。

### 9.5 取舍四：清单要能**反向采集**，不能只靠手写

`Brewfile` 的价值一半在 `brew bundle dump`（从现有机器导出）。
本清单同理提供 `--collect`：从实际安装里读 git commit / python 版本 / 工具版本，
与清单的 `pin` 比对并报漂移。

配套一个判据细节：比对**不能做字符串精确相等**——
`uv 0.12.19 (bea138450 2026-09-24 …)` 与 pin `0.12.19` 说的是同一件事，
精确匹配会误报漂移；**误报多了，真漂移就没人看**。故按"字符串互相包含 **或** 版本号有交集"判定。

### 9.6 代价与边界

- 这套东西**不会让当前机器跑得更好**，价值全部兑现于"这台机器没了"的那天
  → 天然容易被推迟，所以必须**把清单进 git 当作纪律**。依赖会变、补丁会加，清单跟不上等于没有。
- **不覆盖项目内容**（成片/角色库/配音/编剧/分镜 —— 是产物不是能力），
  也不覆盖 **agent 知识**（`~/.workbuddy/skills/`）。二者换机都需另行携带。
