# 短剧产线能力 · pipeline capabilities

把一条 AI 短剧产线的能力，从具体项目里抽出来，做成**可插拔的插件树**。

> **一句话边界**：这个仓库里**只有能力**，没有内容。
> 成片、参考图、参考音、BGM 这些是**某个短剧项目**的素材；队列、日志、锁、质检结果是它的
> **运行记录**。两者都留在项目侧，不跟着能力走 —— 否则"复用能力"就会变成"连素材一起搬"。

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

python tools/selftest_kernel.py            # 内核契约自测（9 条断言）
```

---

## 目录结构

```
产线能力/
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
│   └── <name>/
│       ├── plugin.json       元数据与依赖声明（加载器读的唯一契约）
│       ├── index.py          apply(ctx, config)：登记服务/命令
│       ├── README.md         职责 / 命令 / 要点与坑
│       └── <实现>.py         成熟代码，原样保留
│
├── docs/                   方法论（跨插件）
└── tools/                  selftest_kernel.py · migrate_from_pipeline.py（迁移审计留痕）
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

- 本仓库默认位于 `<项目根>/产线能力/`；项目根按位置推断，**可用环境变量 `PRODLINE_PROJECT`
  或 `cordis.toml` 的 `[paths] project_root` 显式指定**（`doctor` 会把"推断值"标出来）。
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
