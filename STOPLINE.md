# 停线窗口执行手册

> 把待裁决的 6 项在**一次停线窗口**内安全完成。
> 原则：**短、明确、可回滚**。高风险重构（内容拆解）**不塞进窗口**，单独排期。

本手册由 2026-09-30 的准备阶段产出，全部脚本已就绪、已离线验证。

---

## 一、什么时候算「停线」

三条判据**同时**成立，缺一不可：

| # | 判据 | 命令 |
|---|---|---|
| 1 | 队列进程已退出 | `powershell -c "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" \| Select ProcessId,CommandLine"` — 应无 `run_queue.py` |
| 2 | `.gpu_lock` 不存在 | `ls 产线/.gpu_lock`（正常退出会 unlink） |
| 3 | GPU 空闲 | `nvidia-smi --query-gpu=utilization.gpu,memory.used --format=csv,noheader` — 显存应 < 1GiB |

⚠️ **判据 2 有残留时不要直接删** —— 先 `python capability.py doctor | grep -A3 生产互斥`。
   新判据会把"判不出身份"的锁报成 `True`（保守），那是**设计如此**，不是故障。

⛔ **绝不用「绝对耗时」判停线**。本项目 2026-09-28 曾据此杀掉一个正常推进（82%）的任务，
   白烧 2h GPU。判"卡住"只能靠**两次采样同一进度值做差**。

---

## 二、执行前（基线）

```bash
cd <能力仓库根>
git rev-parse --short HEAD        # ← 记下回滚点
git status --short                # 应干净；有改动先提交或 stash
python tools/selftest_kernel.py   # 应 15 条全绿
python capability.py doctor       # 记下「项目根/能力仓库根」
```

**回滚**：任一步出问题 → `git checkout -- .`（回到本节记录的状态）。
因为**每一步都是一次独立提交**，也可 `git reset --hard <commit>`。

---

## 三、执行顺序（风险从低到高）

### 步骤 1 —— 路径解耦（第 3 项，126 处）

```bash
python tools/decouple_paths.py            # 先看报告：必须 0 处不等值、0 处分隔符差异
python tools/decouple_paths.py --apply
python tools/selftest_kernel.py
python capability.py doctor
```

**为什么安全**：替换表达式在本机**取值逐字节相同**（报告里的"不等值/分隔符差异"计数就是证据）。
**验证**：`doctor` 输出的"项目根/能力仓库根"与执行前**完全一致**。
**回滚**：`git checkout -- plugins/`

### 步骤 2 —— 锁判据与格式统一（第 1+2 项）

```bash
python tools/stopline_patches.py          # dry-run：8 处锚点应全部 ✓
python tools/stopline_patches.py --apply
python -m py_compile plugins/queue-runner/run_queue.py plugins/infra-ops/_restart_service.py
python tools/selftest_kernel.py
python plugins/infra-ops/_restart_service.py --status
```

**改了什么**：三方判据（`run_queue` / keeper / `services.locks`）收敛到
`services/process.py::classify_lock`；锁第二行从「人可读时间」改为「出生指纹」。
**验证**：`--status` 正常；`.gpu_lock` 若存在，新写入应为**三行**（pid / 指纹 / 时间）。
**回滚**：`git checkout -- plugins/`

### 步骤 3 —— 处理旧格式残留锁（仅当存在）

新判据把旧格式（第二行是人可读时间）判 `unknown` → **保守不动**。
好处是不会误清；代价是不会自动清。**确认无队列在跑**后手工清：

```bash
# ⚠ 先跑第一节的三条判据，确认停线；再执行
rm -f 产线/.gpu_lock 产线/.guard_lock
python capability.py doctor | grep -A3 生产互斥    # 应变成「.gpu_lock 不存在」
```

### 步骤 4 —— 复现换机演练（第 5 项）

见 **附录 A**。此步**不碰生产**，纯验证换代后可用性。

### 步骤 5 —— 内容搬迁 A 类（第 4 项的低风险部分）

见 **附录 B**。⚠️ 只做 A 类（无运行时引用的一次性构建脚本）；
   B 类是**拆解重构**，需单独排期，不在本窗口做。

---

## 四、执行后

```bash
python tools/selftest_kernel.py     # 15 条全绿
python capability.py doctor         # 无 FAIL
python capability.py list | tail -3 # 14 插件仍在
git add -A && git commit -m "..."   # 每步一次提交，便于二分回滚
```

**复跑队列**（确认端到端）：
```bash
cd <项目根>/产线
python run_queue.py --queue <队列>.json --skip-finish \
    --script <剧本>.md --style-hint 3D卡通
```
⚠️ 启动后**盯 5 分钟**：
  · `.gpu_lock` 内容应为**三行**（pid / 出生指纹 / 人可读时间）
  · `queue.log` 应有推进

---

## 附录 A：换机演练（可重复执行）

目的：证明「把本仓库拷到别的盘符/层级后，链路仍可用」。

```bash
FAKE="C:/tmp/prodline-fakehost"
rm -rf "$FAKE"; mkdir -p "$FAKE"
cp -r <能力仓库根> "$FAKE/prodline-capability"
rm -rf "$FAKE/prodline-capability/.git"
cd "$FAKE/prodline-capability"

# ⭐ 2026-10-01 起：本仓库是**通用产品**，项目根**必须显式给定**（不再按"上级目录"推断）。
#   所以这一步要验证的恰恰是「不指定 → 明确报错」「指定 → 正确解析」：
rm -f project.txt; unset PRODLINE_PROJECT
python proj.py                    # ✗ 应**报错**「项目根未定」← 这是对的，不是 bug
printf '<项目根>\n' > project.txt
python proj.py                    # ✓ project_root 应 = <项目根>
python capability.py doctor       # 14 插件全挂载；项目根标「已显式指定」
python capability.py run bootstrap-probe   # scriptable 层应就位（外部软件仍在本机 <SOFT>）
python plugins/queue-runner/run_queue.py --help     # ← 能加载 = 换机可用（关键）

```

**2026-09-30 实测结论**：内核 + 14 插件可移植；`bootstrap` 清单在换目录后依然有效。
但**未替换前**的 42 个脚本写死旧路径 —— 这正是步骤 1 要修的。

---

## 附录 B：内容搬迁清单（第 4 项）

### A 类 —— ✅ **2026-10-01 已移出**（无运行时引用）

| 原位置 | 性质 | 现位置 |
|---|---|---|
| `plugins/assemble/_build_e1_v3.py` | 镜头 prompt + 队列生成（**内容本体**） | `<项目根>/产线/_project_scripts/` |
| `plugins/assemble/_build_subs.py` | 台词字幕 SRT/ASS 生成 | 同上 |
| `plugins/assemble/_chain_e1_finish.py` | 队列接续守护 | 同上 |
| `plugins/assemble/_patch_boards.py` | 分镜表补场景编号 | 同上 |

**为什么放 `_project_scripts/` 而不是原计划的 `_project_data/build/`**：
`_project_data/` 的定位是**数据**（JSON 数据包），而这四个是**代码**。混在一起会让
"内容外置范式（数据包 = `_project_data/<域>.json`）"的判据含糊。故另开一处放**项目专有的脚本**。

**搬迁时改了什么**：只改了一处 —— 原来它们靠 `_proj_mod()` 向上找**能力仓库**的 `proj.py`；
现在它们住在项目里，改为**自包含定位**（向上找到含 `产线/` 的目录 = 项目根，可用
`PRODLINE_PROJECT` 覆盖）。`_chain_e1_finish.py` 另需借能力仓库的 `run_queue.py`，
改用 `PRODLINE_CAPABILITY` 显式给定（找不到就报错，不猜）。
逻辑一行未动。顺带给 `_patch_boards.py` 补了 `__main__` 守卫（它原先**一 import 就改写分镜表**）。

### B 类 —— ✅ 2026-09-30 已完成（见 SCOPE §6.4）

| 文件 | 做了什么 |
|---|---|
| `plugins/assemble/assemble_e1.py` | **注册为对外命令**（`plugin.json` 的 `script`），故 **不动文件名/调用方式**；改成"逻辑留 + 内容外置" → `产线/_project_data/E1_assemble.json` |
| `plugins/audio-voice/cast_roles.py` | 同上（命令 `voice-cast`）→ `产线/_project_data/voice_data.json`；**并补了顺序守卫**（见下） |
| `plugins/audio-voice/audition_*.py` | 被 `audio_guard.py`（`CAST_SCRIPT`）引用 → 文件名不变，只把试听清单外置到同一数据包 |

⚠ **本次新增的两条守卫**（都是重构时查出来的真缺陷，不是重构引入的）：

1. **顺序守卫** —— `voice-cast`（定角）必须早于 `voice-seed`（情绪种子）。
   反着跑会把已定案的**情绪种子**参考音覆盖回 AISHELL。现已 **fail-closed**：不点名就拒收，
   要显式 `--force`，并提示"之后必须重跑 `voice-seed`"。
   > 与"口型链静默未运行"同型：**顺序错了不报错，只悄悄把好数据换成旧数据**。
2. **命名单一来源** —— `_sr/<shot>_口型_红果规格.mp4`：
   `_口型` 必须插在规格后缀**之前**。旧实现追加到末尾，与门禁核的名字不一致 → **fail-open**
   （口型做了、门禁放行、装配用不上）。现取用/清单/门禁三方共用 `sr_variant()`。

回归测试（改动后必跑，全 CPU、秒级）：
```
plugins/assemble/_test_content_decoupled.py   # 代码内无内容字面量 + 值来自数据包
plugins/assemble/_test_lipsync_naming.py      # 生成/取用/门禁 三方同名
plugins/assemble/_test_derived_stale.py      # 派生物溯源（既有）plugins/assemble/_test_style_missed.py        # 画风漏扫/真源比对（既有）
plugins/assemble/_test_style_precheck.py      # 画风门禁放行判据（既有）
plugins/audio-voice/_test_voice_decoupled.py  # 配音内容外置 + 顺序守卫（实跑验证）
```

### ⚠️ 判定注意（别误伤）

`gate_beast.py` / `h3_shot.py` / `run_queue.py` / `qc_gate.py` 里的 `E1`、角色名
**多数是默认值或示例**，本身是**通用能力** —— 别判成"项目特有"而白搬。
判据：**该常量能否经配置/参数注入？** 能 → 路径类（属步骤 1）；只能是内容本体 → 内容类。
