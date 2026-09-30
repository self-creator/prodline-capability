# 产线建设外部最佳实践（GitHub 提炼）

> 2026-09-29 ｜ 用途：给「七阶段工作流」找外部参照系，补我们还没想到的闸
> 检索方式：GitHub Search API 按「短剧产线 / 视频生成流水线 / 多模型复检 / QC 门」四路检索，
> 命中后**下载正文逐条读**（不看星数），只在副本里提炼，不直接引用其代码。

---

## 0. 结论速览

1. **三个 MIT 仓库真正对口**，其中 `ouyangevan/codex-short-drama-pipeline-skill` 的「**三道交付门**」与我们已建的七阶段门禁**同构**。
2. 它明写的一句，**与我们上一轮的实测结论互为独立印证**：
   > *"For normal short-drama production, **model-authored gate claims are not sufficient.** Prefer an executable validator or host hook."*
   > （模型自己声称"我检查过了"不算数，要可执行的校验器。）
   我们上一轮的结论是「**规则门禁 <1 秒抓到的黑场对撞，UAT 三家全漏**」——同一个道理，两种独立路径得出。
3. 提炼 **9 条可落地建议**，其中 **3 条直指我们现有缺口**（参考图无角色标注 / 缺道具台账 / 缺时间密度判据）。
4. 另有 1 条**警告**：`frozen-tail padding`（用冻结尾帧补时长）在其体系里是 **QC 失败**——这条直接指向我们的「静帧」槽。

---

## 1. 候选核验表

| 仓库 | ★ | 许可 | 命中的点 | 采用 |
|---|---|---|---|---|
| `ouyangevan/codex-short-drama-pipeline-skill` | 5 | **MIT** | **三道交付门**、QC 阻断项库（37KB，18 类）、常见失败库、帧相位、道具台账 | **方法论全采**（战斗章节除外） |
| `IvenKooLab/comfy-agent` | 26 | **MIT** | 同款 **MiniMax H3** 工作流（T2V/I2V/W4A8/4 步）、**镜头接龙**（尾帧续拍）、角色 LoRA 绑定、优先级排队 | **技术手法采**（接龙、批次账本） |
| `weeduon/ai-short-drama-studio` | 2 | **MIT** | **多模型复检**（review.py，并行调 5 家取均分）、13 个角色化流水线阶段、`data_replay`（完播/追更/AB） | 局部参考（并行调用、阶段角色表） |

> 星数低 ≠ 无价值：已实测 `codex-short-drama-pipeline-skill` 的 QC 库比多数高星仓库更成体系。
> 三个仓库**都带 LICENSE**（此前录用的 `shuohao-skills` 也是 Apache-2.0）。
> 反面教训（上一轮已记）：`machina-exm/film-studio-skills`、`liangdabiao/Seedance2-Storyboard-Generator` **无 LICENSE**，不能商用采用。

---

## 2. 九条可落地建议

每条格式：**外部依据 → 我们的现状 → 动作**。

### ① 三道交付门（比我们多两道）

**外部**：它把交付拆成三道、且**任一道不过就 `allowed_output = blocked_report_only`**（只能出报告，不能出交付物）：

| 门 | 管什么 |
|---|---|
| `knowledge_gate` | 本阶段的规则读全了吗（读的不是搜索结果，是**实际打开的正文**） |
| `asset_gate` | 核心角色/场景资产够吗（**单张定妆照不算角色资产包**） |
| `qc_gate` | 产物逐项过阻断项了吗（**未检查 = QC_UNVERIFIED，同样不许交付**） |

**我们现状**：只有 `qc_gate` 的等价物（L1–L5）+ 规则关（`gate_text`/`gate_editing`/`gate_prompt`）。
**缺口**：没有 `asset_gate` 的形式化——我们靠人工记忆「角色库/参考图」齐不齐。
**动作（P1）**：`qc_gate.py` 增 `asset_gate` 前置——出片前校验该段 `ref` 指向的参考图**存在且非空白**；说话镜额外要求有口型参考。

### ② 「未检查 ≠ 通过」——QC_UNVERIFIED 是独立状态

**外部**：`qc_gate` 有四种取值 `PASS / FAIL / QC_UNVERIFIED / N/A`。**「没检查」不等于「通过」**。
**我们的现状**：`qc_gate.py` 只有 PASS/WARN/FAIL；某段若因故跳过质检，日志里没有明确记号，容易被默认当"没事"。
**动作（P0，成本极低）**：`qc_gate.py` 结尾输出 `QC_UNVERIFIED` 状态位；`run_queue.py` 把它记成待检清单，**不进"已完成"计数**。

### ③ 参考图必须带「顺序 + 角色」标注 ★我们的缺口

**外部**（Prompt Blockers，反复出现 5 条）：
- *reference uploads without order and role labels are invalid*
- 每张上传图必须标注：**角色参考 / 场景参考 / 道具参考 / 起始帧 / 结束帧 / 动作参考**
- `@image1`/`@video1` 这类句柄**不带角色标注就是无效输入**
- 图序与角色名**不得互相矛盾**

**我们现状**：队列里 `ref` 是**裸路径数组**，无序、无角色标注：
```json
"ref": ["角色库/小兽主角/参考图/00-定妆照.png", "角色库/小兽主角/参考图/06-角部形态特写.png"]
```
**问题**：H3 的 Ref2VA 是按**传入顺序**吃参考图的。我们靠「路径里碰巧带着角色名」在人类可读层面自证，但**生成端拿到的只是一个顺序**；一旦有人调整数组顺序，或一张图被换成别的角色的，**没有任何东西会报错**。
**动作（P0）**：`ref` 支持两种写法——兼容旧的裸字符串，新增带标注的对象：
```json
"ref": [{"path": "角色库/小兽主角/参考图/00-定妆照.png", "role": "character", "name": "小兽主角", "order": 1}]
```
`gate_prompt.py` 新增 **F8**：同段 `ref` 内出现**不同角色名**、或 `order` 重号 → FAIL；裸字符串 → WARN 提示补标注。

### ④ 帧相位与物理链（直击我们的「静帧」问题）

**外部**（Physical Logic / Prompt Blockers）：
- **起始帧不能是中间动作帧**（例：动作是"杯子从手里滑落"，起始帧却是杯子已在半空 → 无效）
- **结束帧/结果帧不能再当同一因果的起点帧**
- 起止帧之间**跳过必要中间相位** → 必须补中间帧或拆镜
- **起止帧必须构成可信的物理链**

**我们现状**：E1 的「静帧槽」被判为语义冲突（场 11 标静帧却写"伸手捻灭"、场 14 标静帧却要"抬头对台词"）——`gate_editing.py` 抓到了，但**判据是「静帧不该有过程动作」**，没有"帧相位"这个概念。
**动作（P1）**：把 `gate_editing` 的静帧判据**升格为帧相位判据**——对"因果类"镜头（有 起→变→果 结构的），强制要求声明「起始帧 / 中间帧 / 结束帧」各对应哪个因果相位。

### ⑤ ⚠ 用冻结尾帧补时长 = QC 失败

**外部**：*"Frozen-tail padding used to cover dialogue is a QC failure unless explicitly approved as a deliberate freeze-frame effect."*
**为什么这条对我们重要**：我们 E1 有明确的**静帧槽**设计（1-8 就叫 `prompt_1-8_静帧.txt`），而且 `gate_editing` 报的正是**静帧槽被塞进动作**。外部体系把这件事定性为**失败**，而不是"风格"。
**但要分清**：我们是**有意**用静帧做节奏停顿（合规、有备注），它禁的是**无声偷懒式**用冻结帧凑时长去盖台词。→ 我们的静帧槽**必须逐条写明"这是刻意的停顿设计"**，否则在外部审片口径下会被判失败。
**动作（P0）**：`shots_manifest.json` 的静帧段，备注里补一句设计意图；`gate_editing.py` 的 A3 规则改为**区分「有意图声明的静帧」与「无声明静帧」**——后者才 FAIL。

### ⑥ 道具 / 证据台账 ★我们的缺口

**外部**：`03C_prop_and_evidence_ledger.md` —— 每个道具要跟踪 **owner / 首次出现 / 物理状态 / 近景要求 / 后续计划**；剧本反转若依赖某道具，而它**不在台账里** → 直接阻断。
**我们现状**：UAT 的**创作者视角独立抓到**「场 5 饺子量连续变化难维持」——这正是"道具状态无台账"导致的。
**动作（P1）**：建 `产线/prop_ledger.json`（道具 → 出现在哪些槽 → 数量/状态 → 是否可复用），`gate_text.py` 增一条：跨槽同一道具的数量/状态**声明不一致** → FAIL。

### ⑦ 观众理解地图（3 秒知识节拍 / 信息增量 / 无声可读）

**外部**（`04I_audience_comprehension_map.md`）：每个镜头必须有 **3 秒知识节拍 / 信息增量 / 观众疑问 / 无声可读性 / 反转伏笔-兑现**。
**我们现状**：UAT 的**受众视角**独立抓到「前 3 秒非冲突」「39–54 秒有 15 秒无台词」「『关你三天，就没人来了』一遍听不懂」——**三条都落在这一格**。
**动作（P1）**：`uat_review.py --stage script` 的受众 scope lock 里，**显式加入"逐槽 3 秒知识节拍"清单项**（现在是靠模型自发想到）。

### ⑧ 时间密度上限 + 重试纪律（印证我们已做的两件事）

**外部**：
- *"more than 3 clear beats in 5 seconds, or more than 6 clear beats in 8–10 seconds"* → 必须拆镜或加时长
- *"Do not repair a failed fight by rewriting everything. **Preserve the successful story, identity, scene, style, and reference bindings; change one primary variable per retry.**"*
- *"If Fast fails twice... **escalate route or split the shot** instead of continuing to lengthen the prompt."*

**我们的现状**：`run_queue.py` 的 `QC_MAX_ROUNDS=2`（不合格→换 seed 重出，≤2 轮后停）**与它完全一致**；换 seed = 只改一个主变量，也一致。→ **两条独立印证我们做对了**。
**唯一增量**：我们缺「**时间密度**」判据。E1 槽长 2–16 秒，槽 16（16 秒）里塞了几个拍没人算过。
**动作（P1）**：`gate_text.py` 增 **T9 时间密度**：`时长 ≤5s 且 动作拍 >3` 或 `8–10s 且 >6` → FAIL。

### ⑨ 字幕时间必须来自实际音频 + 成片交付三件套

**外部**：
- *"captions are timed from script estimates instead of **actual audio timing from TTS word boundaries**"* → 阻断项
- 成片交付必须：**技术探针**（分辨率/时长/帧率/音视频流）+ **抽帧巡检**（开头/中段/高潮/结尾）+ **落盘最终 QC 报告**（列出过关项、失败项、修复、残余风险）

**我们现状**：✅ 我们已有 `dialogue_manifest.json`（逐句实测 `start/end/dur`）——**正好就是"实际音频时间"**，符合其要求；QC 报告也在落盘。
**动作（P2）**：字幕实现时**只允许用 `dialogue_manifest` 的时间轴**，禁止按字数估算（我们上一轮已实测：shuohao 的 4.5 字/秒公式对 E1 平均偏短 30%，估算路线已被证伪）。

### ⑩ 镜头接龙（尾帧续拍）— 从另一个仓库来

**外部**（`IvenKooLab/comfy-agent`）：产线里的「**镜头接龙**」——抽上一镜的尾帧作为下一镜的起始帧续拍，**长镜头无缝衔接**；技术对应 `return_last_frame`。
**我们的现状**：槽 1-10 是 **16 秒**，我们**拆成 1-10a/b/c/d 四段**独立生成。四段之间靠 prompt 描述维持连续——这是**接缝风险的来源**。

> **⚠ 2026-09-29 裁定：本产线【不采用】接龙，理由是可验证的接口互斥（非偏好）。**
> · 锁角唯一正解是 **Ref2VA**（`references`），其硬约束 `conditioning_mode="text"` **禁止** `start_image_path`；
> · 接龙需 `conditioning_mode="first"`；二者**接口级互斥** —— `h3_shot.py` 已实现"Ref2VA 时忽略 `--start-image`"（否则 HTTP 422）；
> · 弃 Ref2VA 换接龙 = 回到"文字描述压不住形态漂移"（1-5a 纯 prompt 锁角**已实测证伪**）；
> · 且接力**并不更省**：实测 `1-4cond` 720s ≈ 常规 segmented 620s（同量级）。
> **替代方案（已落地）**：不改生成方式，把"接缝到底接得上吗"从"指望"变成"可验证" ——
> `产线/gate_seam.py`（阶段 8a）：按同镜号自动配对相邻段，取「前段末帧 / 后段首帧」跑
> 色调·亮度·帧差三道判据，**按 `seam_types.json` 的 CONT/CUT 声明分流**（CONT 接缝须无感；CUT 本就该跳）。
> 空镜/过场（`segmented`）若将来要用接龙，**同样必须过此门禁**。

---

## 3. 共识升级：场 10「八人同框」现在是**四下独立命中**

| 来源 | 机制 | 命中 |
|---|---|---|
| `gate_text.py` T8 | 剧本槽表人数统计 | 「八个人」 |
| shuohao `crowd` 门 | 同框 >3 人 | 场 10 |
| UAT 创作者视角 | 语义审查 | 「2 人一眨眼变 8 人」 |
| 外部 QC 库 ⑧ | 时间密度/人数控制 | 同框人数超限 |

**四个完全不同的机制指向同一处** → 这是 E1 全片**信号最强**的一条，优先级应高于任何单方可疑项。

---

## 4. 不采纳 / 存疑（写明理由）

| 内容 | 为什么不采 |
|---|---|
| 战斗 / 仙侠 / 3D 国漫 动作体系（占该仓库 ~40%） | 本项目不拍打斗，无对应产物 |
| Seedance / 即梦 专属 provider 规则 | 我们用本地 MiniMax H3，路线不同 |
| 640×352 · 5 秒 · 4 步 的低分辨率工作流 | 我们要 1080×1920 / ≥25fps / ≥5500kbps（红果规格） |
| 多模型复检「取均分 ≥85 判过」 | 比我们弱：我们已用**角色×家矩阵 + fail-closed + 合规一票否决**；均分制会把一家的硬伤淹掉 |
| 「四个分镜拍压缩进 5 秒」类密度规则直接照搬 | 我们的槽长 2–16 秒、节奏更慢，需用**本项目实测语速 3.17 字/秒**重标定（同 shuohao 教训） |

**一条方法论上的自我提醒**：外部规则库再全，它的阈值也是**别人家的成片**标出来的。我们所有能用的阈值（L3 0.60/0.35、L4 去基线、L2 像素占比、语速 3.17）**都必须是本项目实测**——这条已写进 SIT skill 的「接入外部规则门的验收姿势」。

---

## 5. 落地建议（按性价比）

| 优先级 | 动作 | 成本 |
|---|---|---|
| **P0** | `ref` 角色标注 + `gate_prompt` F8（同段混角色/order 重号 → FAIL） | 小，挡身份崩坏 |
| **P0** | `qc_gate` 增 `QC_UNVERIFIED` 状态位 + 接入 `run_queue` 待检清单 | 极小 |
| **P0** | 静帧槽补「刻意停顿」意图声明；`gate_editing` A3 区分有无声明 | 极小 |
| **P1** | `asset_gate` 前置（出片前校验 ref 文件存在且非空白） | 小 |
| **P1** | `gate_text` T9 时间密度（5s>3 拍 / 8–10s>6 拍） | 小 |
| **P1** | `prop_ledger.json` 道具台账 + `gate_text` 跨槽状态一致性 | 中 |
| **P1** | UAT 受众 scope lock 加「逐槽 3 秒知识节拍」 | 小 |
| **P2** | 长槽改「镜头接龙」（尾帧续拍） | 中，E2 起 |
| **P2** | 字幕只用 `dialogue_manifest` 实测时间轴 | 随字幕阶段 |

---

## 6. 证据位置

- 外部正文副本（**已下载，可直接复读**）：`产线/_expert_cand/_gh_gold/`
  - `cc_SKILL.md`（三道交付门）、`cc_qc-gates.md`（37KB 阻断项库，18 类）、
    `cc_failure_cases.md`（常见失败库）、`cc_boundaries.md`
  - `ca_README_zh.md`、`ca_h3_i2v.json`（同款 H3 工作流）
  - `ws_review.py`、`ws_engine.py`（多模型复检、13 阶段角色链）
- 上一轮的仓库级录用：`产线/七阶段候选录用表.md`
- 门禁总表：`产线/七阶段工作流门禁.md`
