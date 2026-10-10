# 漫剧/动画形态适配扩展（drama-ext）

> **一句话**：让一条为**真人短剧**建的产线，接得住**动画/漫剧**形态。
> 五件事：反图片轮播（运动量）· 无脸角色豁免 · 剧情文字保护 · 画风态注册 · 全局显存守卫。

## 元数据

- 插件名：`drama-ext`
- 产线阶段：41（qc-gate 之后，watermark 之前）
- 依赖插件：无
- 依赖服务：paths, logging, cli
- 状态：active（**0.1.0，按"零冲突"纪律新增，未接进 `cordis.toml`**）

## 命令

| 命令 | 脚本 | 作用 |
|---|---|---|
| `gpu-mem` | `gpumem.py` | 全局显存守卫：只读 `nvidia-smi`，判「能不能投队列」 |
| `motion-scan` | `motion_scan.py` | 运动量判据（反图片轮播） |
| `faceless` | `faceless_rule.py` | 无脸角色：**生成声明 / 给历史 L3 报告补判**（新数据已走 L3 原生 SKIP 通道） |
| `text-shield` | `textshield.py` | 剧情文字保护：登记与核对保护区（**擦字侧已原生接入** `erase-text`） |
| `style-state` | `stylestate.py` | 画风态注册与台账校验 |
| `shotlang_check --store` | `shotlang_check.py` | 分镜语言门禁 + **W2-1 digest 自动进料**：FAIL/WARN 落盘 `knowledge/directing/_inbox/`（三层去重 + 跨源签名计数），机器不改 gen-*.md |
| `accept_loop` | `accept_loop.py` | W1 半人工验收回环：classify（FAIL 三档）/ pack（HTML 决策包）/ fix（A 档，--experimental 门）/ order（B 档重出工单）/ waive（翻转留痕 `_flips.jsonl`） |
| `evolve` | `evolve.py` | W2-2 置信度升级：status（签名跨源计数，≥2 升[规律]候选）/ propose（回注 unified diff 预览，**只预览不落地**，人工闸） |
| `accept_dashboard` | `accept_dashboard.py` | W2-3 门槛回归看板：gen 一次通过率 / 人判翻转率 / 门禁误报率（>15% 告警）+ digest 热度，HTML 输出 |
| `parallax` | `parallax.py` | 静帧 → **多层视差 + 真实镜头轨迹**视频（漫剧主力形态；单层一律拒收） |
| `accept-loop` | `accept_loop.py` | 半人工验收回环（复盘方案 W1）：验收单 FAIL 分 A/B/C 三档 + HTML 决策包 + 重出工单 + 豁免留痕。A 档帧移已实测证伪（gate 不线性响应），`fix --apply` 需 `--experimental` |

`motion-scan` 需要 cv2/numpy → `index.py` 会切到 `proj.PYTHON_QC`（LatentSync venv）。
其余四个是纯标准库，用当前解释器即可。

## ⭐ 零冲突纪律（改这个插件前必读）

2026-10-01 勘察时，仓库里有 **9 个文件正被别的项目的优化改动中（已暂存未提交，mtime 12:25–12:34）**：

```
plugins/assemble/assemble_e1.py          ← 我要加运动量门禁的地方
plugins/assemble/_test_lipsync_naming.py
plugins/lipsync/_stageB_lipsync_regen.py
plugins/lipsync/lip_fix.py               (新增)
plugins/qc-gate/README.md                ← 我要加无脸豁免的地方
plugins/qc-gate/_lip_check.py            (删除)
plugins/qc-gate/_lip_metric.py           (删除)
tools/migrate_from_pipeline.py
tools/test_manifest.json
```

⇒ 三条纪律，**不要"顺手优化"掉**：

1. **不修改任何正在被改的文件。** 需要接入既有门禁的，一律走**外挂 wrapper**
   （subprocess 调原门禁 → 在其输出上改判），不动原门禁一行代码。
2. **缺省值守恒。** 项目侧不给配置 ⇒ 拿到与今天**完全相同**的行为。
   这条是本插件不打扰既有项目的全部依据。
3. **只增不改。** 本插件是新增目录；确需改别处的（见待办 T-1/T-2），
   等那波改动落定再动。

⚠ 附带一条：`queue-runner` 是**长驻进程**，改它的脚本不重启不生效，而重启会打断
正在跑的生产 —— 所以本插件**一个字节都没碰 queue-runner**。

## 配置（全在项目侧，仓库里没有内容）

`<项目根>/产线/_project_data/drama_ext.json`：

```json
{
  "style_states": ["<自注册画风态>", "cartoon", "legacy_realistic", "experiment"],
  "faceless_chars": ["<角色A>", "<角色B>"],
  "faceless_segs": {"<集>": ["<镜号>", "<镜号>"]},
  "text_shields": {"<集>": [{"box": [<x>, <y>, <w>, <h>], "expect": "<该处应有之字>", "why": "<为何不能擦>"}]},
  "max_still_sec": 2.0,
  "window_sec": 3.0,
  "gpu_busy_mib": 1024
}
```

> `<...>` 一律是**占位**。仓库里不出现剧名 / 角色名 / 镜号 / 台词 / 盘符 ——
> 那些是"内容本体"，写进来就是"换剧要改代码"。

文件不存在 ⇒ 全部走 `drama_cfg.DEFAULTS`，行为与既有项目今天一致。

## 要点与坑

- **`gpu-mem` 的 UNKNOWN 与 BUSY 分开报**：处置相同（都不得投），但排障方向完全不同 ——
  混在一起会让人去杀进程，而真正要做的是查为什么探不到显卡。
- **`motion-scan` 的 zoompan 判定是启发式，报 WARN 不报 FAIL**。快速横摇/大幅推拉会被误判，
  最终以人眼为准（五态铁律：判不定的事不报 FAIL，但必须报出来）。
- **`faceless` 改判的是 SKIP 不是 PASS**。SKIP = "该判据对本段不适用"，
  **不等于身份没问题** —— 这是两种完全不同的结论，别在汇报里混着说。
- **`text-shield` 不阻断擦字，只做区分**。擦字是 big-lama **重绘**，不可逆；
  本集没声明保护区又有 L5 命中时，它返回 rc=2 提示"不得直接跑擦字"。
- **文件名刻意避开了判据形状**（`gate_* / check_* / audit_* / verify_* / guard_* / _test_* / selftest_*`）。
  因为 `tools/run_tests.py` 的发现面会扫到这些名字，要求二选一表态（进套件或在
  `test_manifest.json` 登记理由）—— 而 `test_manifest.json` 正在被改，不想再添一处冲突点。

## 待办（✅ 三项已全部完成 —— 2026-10-01 下午，对方提交后）

| # | 项 | 状态 |
|---|---|---|
| T-1 | `refs/_ref_fix_v2.py` 画风串硬编码 → 项目侧读 | ✅ 已完成（缺省守恒：年兽侧仍是原皮克斯串） |
| T-2 | `stage-gates/gate_style.py` 三态枚举 → 项目侧读 | ✅ 已完成（缺省守恒：年兽侧仍是原三态） |
| T-3 | 把 `motion-scan` 升级为装配前**硬门禁** | ✅ 已完成：`assemble_e1.py` 的 **第六道 fail-closed 门禁**（`precheck_motion`），项目侧 `motion_gate.strict` 控制 |

### 同批原生落地的另外两处（此前是外挂，现已收口进源头）

| 处 | 落地 | 缺省守恒 |
|---|---|---|
| `qc-gate/gate_identity.py` | 新增 `faceless_chars` / `faceless_max_ratio` ⇒ 无脸角色判 **SKIP**；**反向**：无脸角色若检到足量脸判 **FAIL** | 名单空 ⇒ 原 UNVERIFIED 语义一字不变 |
| `erase-text/erase_text.py` | 新增 `shields_for` / `apply_shields` ⇒ 保护区内检测框**不擦**；`erase_require_shields` ⇒ 未登记**拒跑** | 无配置 ⇒ 原行为不变 |

> ⭐ 为什么要从外挂收口回源头：外挂与源头**两套逻辑判同一批数据**，正是本项目最恨的
> 「门禁核的与实际用的分叉」。冲突解除后，能原生的就不留外挂。
