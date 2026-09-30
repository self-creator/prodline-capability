#!/usr/bin/env python
# -*- coding: utf-8 -*-
# not-a-test: 一次性迁移器（留痕用）—— 不产生通过/不通过结论，重复执行会覆盖已重组结果
"""一次性迁移器：把散在 `产线/` 下的 67 个脚本重排成 Cordis 风格的插件树。

    python tools/migrate_from_pipeline.py --check     # 只体检：报告会做什么，不动文件
    python tools/migrate_from_pipeline.py             # 真做

**为什么用脚本而不是手工搬**：搬迁涉及 70+ 文件、8 处跨脚本调用路径、15 处
`HERE.parent` 型深度推算。手工搬无法复核，脚本搬可以 `--check` 复看、可以留审计记录、
也可以在出问题时整体回退。

搬迁的两条硬约束（都源自"生产不能停"）：
  ① **只改会失效的东西**。脚本里硬编码的绝对路径（`<项目根>\\...`）搬完依然正确，
     一律不动 —— 顺手"美化"成相对路径才是真风险。
  ② **正在跑的队列不许断**。运行中的 run_queue 进程把 h3_shot/qc_gate/ref_probe 的
     绝对路径固化在内存里，文件一搬它的下一段就失败 ⇒ 旧位置必须留**转发垫片**。

产物里凡"生成"的（plugin.json / README.md / index.py / cordis.toml / 垫片）都可由本脚本重放，
所以它们不会变成没人敢改的一次性文本。

⚠ **去本地化约定（2026-10-01）** —— 本文件是**迁移审计留痕**，原文里逐条写死了
  源码中的绝对路径字面量（那是"替换什么"的凭据）。为满足
  **"仓库里不出现本机盘符与剧场描述"**，这些字面量已按下列约定换成占位：

      <项目根>   <软件根：SOFT> 写作 <SOFT>    <自研代码根> 写作 <CODE>

  ⇒ 代价如实写明：**本文件的"搬迁/改路径"部分已不可重放**（这些占位匹配不到任何真实源码）。
  迁移已于 2026-09-29 执行完毕；仍然可用的只有**第 4/6 步的产物重生成**。
  **真要重放搬迁，必须先把占位换回真实值** —— 别指望它现在跑得动。
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

CAP = Path(__file__).resolve().parent.parent          # prodline-capability/
PROJ = CAP.parent                                     # 项目根
OLD = PROJ / "产线"                                    # 迁移来源
PLUGINS = CAP / "plugins"
DOCS = CAP / "docs"

# --------------------------------------------------------------------------- #
# 一、插件清单（能力 → 文件）
# --------------------------------------------------------------------------- #
# 分组依据有两条，缺一不可：
#   · **导入簇**：互相 import 的模块必须同目录（老代码靠 `sys.path.insert(0, HERE)` 找兄弟），
#     拆开就会 ImportError。gate_* 全族、qc_gate 与其三个身份/口型门都属同一簇。
#   · **领域**：同一条产线上的同一件事（出片 / 质检 / 装配 / 配音 …）。
PLUGINS_SPEC: list[dict] = [
    # ⚠ 第 14 个能力 `plugins/bootstrap/`（换机装配清单 probe/plan/verify/collect）**不在此表内**：
    #   它是在**下面这次搬迁之后**才新增的，文件与 README 均由人工维护，本器不生成它。
    #   本表是 2026-09-29 那次搬迁的**当时快照** + 后续的必要对齐（见各条 files_note）。
    #   ⇒ 判断"仓库里有几个能力"要看 `plugins/` 目录，**不要数本表的条目**。
    dict(
        name="infra-ops", stage=5, title="托管运维（launcher / 自愈 / 体检）",
        desc="让长跑 GPU 生产进程真正活得下来的那一层：计划任务托管的 launcher、幂等自愈 keeper、锁与进程身份校验、只读体检。",
        status="active", tags=["infra", "ops"],
        files=["_restart_service.py", "boot_launcher_replica.py", "_test_gpu_lock.py", "_test_stall.py"],
        assets=[], docs=[],
        commands=[
            ("infra-status", "_restart_service.py", ["--status"], "出片托管只读体检（WebUI / 三类锁 / 队列 / launcher 一致性）"),
            ("infra-ensure", "_restart_service.py", ["--ensure"], "幂等自愈：队列活着就什么都不做，死了才恢复"),
            ("infra-dry-run", "_restart_service.py", ["--dry-run"], "把恢复流程的判据跑一遍但不动任何文件"),
        ],
        note="""本插件是全项目的**生命线入口**。两条踩出来的硬规则：

- **launcher 是单点**：真身在 `<CODE>\\h3-service-boot\\boot.py`（纯 ASCII 路径，因为
  `schtasks /TR` 只能吃 ASCII）。它**不在任何 git 仓库、也不在项目备份范围内**
  ⇒ 本目录的 `boot_launcher_replica.py` 是字节级副本，`--status` 每次校验一致性。
  **改完真身必须同步副本**，否则体检报"已漂移"。
- **锁必须校验进程身份**，不能只校验 pid 存活：Windows 会复用 PID，只判存活会让
  "另一实例在跑"恒为真 → 自愈**永久静默停摆而外表毫无异常**。""",
    ),
    dict(
        name="shot-h3", stage=10, title="出片（MiniMax H3 单镜生成）",
        desc="本地 H3 竖屏出片：生成 → 生成式超分 x3 → ffmpeg 规整到红果规格（1080x1920 / 30fps / 12Mbps + AAC）。",
        status="active", tags=["gpu", "h3"],
        files=["h3_shot.py", "probe_e1.py"],
        assets=[], docs=[],
        commands=[
            ("shot", "h3_shot.py", [], "生成一段（完整链路）；配 --ref-image 走 Ref2VA native 锁角色形态"),
        ],
        note="""红果硬规格：1080x1920 / ≥25fps / ≥5500kbps / 必须带音轨。

- **角色镜必须走 Ref2VA native**（`--ref-image` 传「定妆照 + 角部形态特写」）——这是唯一能锁住
  角色形态的方式；纯 prompt 已证伪（角会漂成"奶白光滑锥角"）。纯空镜/过场走 segmented 17 帧。
- 单段 native 实测 **7000–9000s 且浮动 ±30%** ⇒ **判"假活"只能用"进度停滞"，绝不能用"绝对耗时"**
  （曾用 7200s 绝对超时杀掉正常推进到 82% 的任务，白烧 2h GPU）。
- 超分接口要求 source_path 在 H3 workspace 内，故超分统一用 workspace 内原始产物，项目目录副本仅作归档。""",
    ),
    dict(
        name="refs", stage=15, title="参考图 / 角色库",
        desc="角色参考图生产与探查：从 AISHELL-3 等素材合成参考音/参考图，参考图归位，Ref2VA 前的可用性探查。",
        status="active", tags=["refs"],
        files=["build_refs_v2.py", "_ref_build_cartoon.py", "_ref_fix_v2.py", "ref_probe.py"],
        assets=[], docs=[],
        commands=[
            ("refs-build", "build_refs_v2.py", [], "构建参考素材（参考音 v2 等）"),
            ("refs-probe", "ref_probe.py", [], "探查参考图/参考音可用性（Ref2VA 前置）"),
        ],
        note="""参考图是**身份一致性的唯一上游**：下游 L3 身份门禁、Ref2VA 形态锁定都依赖它。
参考图本身错了，后面所有门禁都只是在测一个错的基准。""",
    ),
    dict(
        name="queue-runner", stage=20, title="串行队列守护",
        desc="串行跑队列、GPU 不留空档：出片 → 后处理 → 质检 → 不合格换 seed 重出（≤2 轮）→ 下一段。",
        status="active", tags=["gpu", "scheduler"],
        requires=["shot-h3", "stage-gates", "qc-gate"],
        files=["run_queue.py", "_start_queue_when_idle.py"],
        assets=[], docs=[],
        files_note="""> **一次性哨兵不在本仓库**（"等某个镜号重出落地 → 自动跑某某门禁"那类）。
> 它们绑死具体镜号与扫描带，属项目内容 ⇒ 已归位到项目侧 `<项目根>/产线/_project_scripts/`。
> 通用化的部分（队列本身、GPU 空闲后再投）留在这里。""",
        commands=[
            ("queue", "run_queue.py", [], "跑一个队列 JSON（例：run queue -- --queue <队列>.json）"),
            ("queue-when-idle", "_start_queue_when_idle.py", [], "等 GPU 空闲后再投队列"),
        ],
        note="""**改本插件的脚本必须重启队列进程才生效**（队列是长驻进程，不会自读脚本）。

三种"检查"必须分清，混用会导致白烧 GPU：
- **前置门禁**（`gate_prompt`）治"输入错误" → 必须**拒绝出片**退回上游改输入，换 seed 无用。
- **质检钩子**（`qc_gate`）治"生成随机性" → 换 seed 重出，**上限 2 轮**后记录待办继续下一段。
- **假活判据**用「进度停滞」（native 30min / segmented 10min 无推进），**不用绝对耗时**。""",
    ),
    dict(
        name="stage-gates", stage=30, title="七阶段工作流门禁",
        desc="第 0–8 关的规则型门禁：题材体检 / 剧本 / 文本结构 / 提示词 / 接缝 / 场景 / 风格台账 / 原创性 / 成片 / 交付校验。",
        status="active", tags=["gate"],
        files=[
            "pipeline_gate.py", "gate_editing.py", "gate_prompt.py", "gate_text.py",
            "gate_ai_flavor.py", "gate_film.py", "gate_seam.py", "gate_scene.py",
            "gate_refset.py", "gate_originality.py", "gate_delivery.py", "gate_style.py",
            "_style_sheet.py",
        ],
        assets=[],
        docs=["七阶段工作流门禁.md", "七阶段专家编制.md", "七阶段候选录用表.md",
              "创意与来源台账模板.md", "创意孵化_候选表模板.md", "阶段1_题材体检模板.md", "钩子库.md"],
        files_note="""> ⚠ `seam_types.json`（接缝类型表）与 `_style_baseline.json`（逐段画风基线台账）
> **已移出本仓库**：前者是项目侧配置（`<项目根>/产线/seam_types.json`），
> 后者是**逐段运行记录**（随项目增长），都在项目侧。
> 门禁按项目根定位并读；**换剧要换 seam_types，不是改代码**。""",
        commands=[
            ("gate", "pipeline_gate.py", [], "跑七阶段门禁编排（例：run gate -- --ep 1 --from 8a --with-film）"),
            ("gate-style-sheet", "_style_sheet.py", [], "重算画风基线台账"),
        ],
        note="""`gate_editing.py` 是**被最多引用的公共模块**（剧本/分镜解析），改它要连带跑
`gate_text` / `gate_prompt` / `gate_ai_flavor` 的回归。

**声明先行**铁律：`gate_film --script <剧本>` 的静帧声明必须从剧本【静帧】标记**事前推算**，
不能拿实测冻结区间回填 —— 后者是"检测到什么就声明什么"的伪声明，会把真问题洗白。""",
    ),
    dict(
        name="qc-gate", stage=40, title="质检门禁（SIT：造对了吗）",
        desc="成片量化质检 L1–L5：规格 / 完整性 / 空槽占位 / 身份 / 口型 / 文字，全 CPU、20–40s 一段，可与出片并行。",
        status="active", tags=["qc", "sit"],
        requires=["stage-gates"],
        files=[
            "qc_gate.py", "gate_identity.py", "gate_beast.py", "gate_lipsync.py",
            "gate_appearance.py", "_diag_L3.py", "_lip_check.py", "_lip_metric.py",
            "_scan_band.py", "_test_L3_swap.py",
        ],
        assets=[],
        docs=["_L3判据_待决清单.md", "_8c漏扫判据_待决清单.md"],
        files_note="""> **身份/小兽门禁的锚点与标定不在本仓库** —— 它们是用**成片实测**标出来的阈值，
> 属某一部剧的判定基准（换剧必须重标）。运行期落在
> 项目侧 `<项目根>/产线/_anchors/`（`identity_anchors.json` / `beast_anchors.json` /
> `beast_calib.json`），由本插件按项目根定位并读；目录不存在时自动建。
> ⚠ 阈值**只能用成片实测定**，不能用"参考图自比"（自比恒为 1.000，会得出 0.879 这类不实际的值）。""",
        commands=[
            ("qc", "qc_gate.py", [], "跑成片质检（例：run qc -- --all --manifest 产线/shots_manifest.json）"),
            ("qc-identity", "gate_identity.py", [], "只跑 L3 身份门（ArcFace 人脸通道）"),
            ("qc-beast", "gate_beast.py", [], "只跑拟人小兽的身份门（DINOv2，只报 WARN）"),
        ],
        note="""**五态互不等价**，混为一谈是质检体系最常见的自欺：
`PASS` / `WARN` / `FAIL` / `SKIP`（对该段不适用，合法）/ `UNVERIFIED`（该检却没检成）。
段级优先级 `FAIL > UNVERIFIED > WARN > PASS`。**判不定的事不报 FAIL，但必须报 UNVERIFIED**。

两条实测坑：
- **只有人脸通道（ArcFace）判 FAIL**（PASS 0.60 / IMPOSTOR 0.35 / INTRA 0.85）。
  **DINOv2 整体嵌入判别力弱**（同角色 min 0.263 < 跨角色 max 0.681，两分布重叠）→ 最高只报 WARN；
  且两者维度不同（512/384），**绝不能混 stack**。
- **拟人小兽角色**的 ArcFace 不适用（0.40–0.51 噪声，常检不出脸）。
- `blackdetect` **抓不到本项目的空槽占位**（占位是深灰蓝底 + 字幕，不是纯黑）→
  靠 L2b 灰度标准差判据才抓得出（实测 E1 预览版含 24.0s 空槽 = 全片 28%）。""",
    ),
    dict(
        name="lipsync", stage=45, title="口型（LatentSync）",
        desc="给镜头补口型 / 批量补口型 / 口型可用性探查。",
        status="active", tags=["lipsync"],
        files=["lipsync_shot.py", "lipsync_batch.py", "lipsync_probe.py", "_stageB_lipsync_regen.py"],
        assets=[], docs=[],
        commands=[("lipsync", "lipsync_shot.py", [], "给单个镜头补口型")],
        note="""跑在独立的 `<SOFT>\\LatentSync` venv 里，**与出片环境隔离**，避免动到 H3 的依赖。""",
    ),
    dict(
        name="erase-text", stage=50, title="幻觉文字擦除",
        desc="用 CPU 版 video-subtitle-remover（PP-OCRv5 检测 + big-lama 修复）擦掉 AI 生成画面里的幻觉乱码文字。",
        status="active", tags=["cpu", "erase"],
        files=["erase_text.py"],
        assets=[], docs=[],
        commands=[("erase", "erase_text.py", [], "擦字（例：run erase -- --video in.mp4 --out out.mp4 --detect-only）")],
        note="""**全 CPU**，不占 GPU，可与出片队列并行（57min GPU → ≈4min CPU）。

⚠ 处置顺序不能倒：**先补判据，再谈擦除**。`1-7b` 门头春联、`1-8b` 车牌都是 AI 幻觉伪字，
而 L5 报"超阈帧 0"= **漏检** —— 根因是**判据类型**对"大块软边伪字"结构性失效，
不是位置没覆盖到。**"位置覆盖到了" ≠ "这类缺陷检得到"**；没检出的东西同样擦不到。""",
    ),
    dict(
        name="assemble", stage=60, title="粗剪装配",
        desc="按分镜时间轴把素材铺进槽位（缺槽用「待补卡」显式标注）+ 铺台词轨与 BGM，产出节奏预览版与纯净版。",
        status="active", tags=["assemble"],
        files=[
            "assemble_e1.py", "_mk_manifest.py",
            "_test_derived_stale.py", "_test_style_missed.py", "_test_style_precheck.py",
            "_test_content_decoupled.py", "_test_lipsync_naming.py",
        ],
        assets=[],
        docs=[],
        files_note="""> `assemble_e1.py` 是装配主体（**逻辑通用**，内容在项目侧数据包）
> `_mk_manifest.py` 从队列生成段→预期角色/类型/台词清单
> 其余五个是**随能力走的守卫**（回归 / 内容解耦 / 口型命名单一来源），全 CPU、秒级，**改完必跑**

> **剧集专用的一次性构建脚本不在本仓库**（镜头 prompt 生成、字幕、
> 队列接续、分镜补场景号）。它们是**项目内容**而非能力，已归位到
> 项目侧 `<项目根>/产线/_project_scripts/` —— 能力仓库只留"**怎么做**"，
> "**做什么**"（哪一集、哪些镜头、什么台词）留在项目里。""",
        commands=[
            ("assemble", "assemble_e1.py", [], "装配第 1 集（可重跑，自动并入新出的段）"),
            ("manifest", "_mk_manifest.py", [], "从队列生成 shots_manifest.json（质检的身份/台词真值源）"),
        ],
        note="""**装配前五道门禁全部 fail-closed**（rc≠0 不放行）：空槽 · 素材过短 · 派生物新鲜度 · 画风 · **口型**。
（第五道是"口型对不上"事故后补的 —— **前四道全绿照样把片子交出去了**。）

- **派生物溯源**：取用版（如 `<段>-trim_红果规格.mp4`）必须登记 `DERIVED` 表，
  生成时把**源 md5** 写进 `_derived_state.json`；装配前比对，不一致即拒收 ⇒
  源素材重出后忘刷派生物**不会再静默用旧的**（曾因此出过"假绿"）。
- 取用版命名纪律：**ASCII 后缀且置于 `_红果规格` 之前**（门禁段名正则只吃 ASCII），否则 UNCOVERED。
- 裁切三约束：**带音轨 / 码率 ≥5500 / 不可 `-c copy`**（H3 关键帧稀疏会退回片头）。""",
    ),
    dict(
        name="deliver", stage=70, title="交付与合规标识",
        desc="把一条成片变成可发布的交付包：封面候选、发布物料模板、交付清单，以及 AI 生成内容标识。",
        status="active", tags=["deliver", "compliance"],
        files=["deliver.py", "ai_label.py"],
        assets=[], docs=["AI生成内容标识方案.md"],
        commands=[
            ("deliver", "deliver.py", [], "生成交付包（例：run deliver -- --film <成片目录>/<成片文件>.mp4 --ep 1）"),
            ("ai-label", "ai_label.py", [], "生成/校验 AI 生成内容标识"),
        ],
        note="""**刻意不做**的事（守红线）：不自动"定稿"标题（标题是点击率的命门，脚本只给骨架，
最终由人拍板）；不碰剧集备案/资质申报（属人工办理项，只列进清单打勾，不做任何自动判定）。

AI 内容标识是**强制项**，不是可选项。""",
    ),
    dict(
        name="audio-voice", stage=25, title="配音 / 音色 / BGM",
        desc="角色音色生产与选用：Qwen3-TTS 情绪种子 → GPT-SoVITS v2Pro 零样本克隆，参考音修剪、音轨守卫、BGM 取用。",
        status="active", tags=["audio"],
        files=[
            "make_seed_voice.py", "audition_captain.py", "audition_cast.py", "audition_cast_v2.py",
            "cast_roles.py", "audio_guard.py", "seed_voice_guard.py", "fetch_tts_models.py",
            "trim_seeds.py", "probe_audio.py", "fetch_bgm.py",
            "_test_voice_decoupled.py",
        ],
        assets=[], docs=[],
        commands=[
            ("voice-seed", "make_seed_voice.py", [], "用 Qwen3-TTS VoiceDesign 生成角色「情绪种子」参考音"),
            ("voice-cast", "cast_roles.py", [], "建立角色定角表"),
            ("trim-seeds", "trim_seeds.py", [], "把参考音修剪到 ≤9.5s（**必做**，见下）"),
            ("voice-audit", "audio_guard.py", [], "音轨守卫：抽查角色音色是否串味"),
            ("seed-guard", "seed_voice_guard.py", [], "种子音守卫"),
            ("bgm", "fetch_bgm.py", [], "取用 BGM"),
            ("tts-models", "fetch_tts_models.py", [], "拉取 TTS 模型"),
        ],
        note="""音色链路：**10 角色全走 Qwen3-TTS 情绪种子 → GPT-SoVITS v2Pro 零样本克隆**
（AISHELL-3 真人语音库仅作 fallback）。声线真值表在项目侧 `配音/voice_map.json`。

⚠ **参考音硬上限 10 秒**：SoVITS 的 ref_audio 超 10s 一律判 400 Bad Request
（实测 10.09s/10.40s 全挂，3.6–7.72s 全过）⇒ **生成后必须跑 `trim-seeds` 剪到 ≤9.5s**。""",
    ),
    dict(
        name="watermark", stage=35, title="水印检查与去除",
        desc="画面水印/平台 logo 的自查与去除（红果硬规范：无水印、无黑边、无平台 logo）。",
        status="active", tags=["qc", "watermark"],
        files=["wm_check.py", "dewatermark.py"],
        assets=[], docs=[],
        commands=[
            ("wm-check", "wm_check.py", [], "水印自查"),
            ("dewatermark", "dewatermark.py", [], "去除水印"),
        ],
        note="红线判定项：成片带平台 logo 直接不合规，属必须拦的一类。",
    ),
    dict(
        name="uat-review", stage=80, title="UAT 验收复检",
        desc="交付物的三方矩阵复检：受众 / 创作者 / 平台合规 × 混元·DeepSeek·GLM 三家交叉。",
        status="active", tags=["uat"],
        files=["uat_review.py"],
        assets=[], docs=[],
        commands=[("uat", "uat_review.py", [], "跑 UAT 复检（须先过 SIT，未过不得放行）")],
        note="""**硬门槛：SIT 未过不进 UAT**（成片类 UAT 必须带 `--sit-gate`，未过 exit 3）。

只有**三家交叉**才算数：一致 → 过；2:1 → 多数派；家数不足或不完整 → **不得放行并披露**。
"没跑的那家"必须写明原因。**禁止静默跳过、禁止伪造交叉结论。**""",
    ),
]

# 不属于任何插件、但属能力级知识库的文档
DOCS_SPEC: list[tuple[str, str]] = [
    ("产线建设外部最佳实践_github提炼.md", "methodology"),
]

# --------------------------------------------------------------------------- #
# 二、路径补丁（**显式**：逐条写死 old→new，不用正则乱扫）
# --------------------------------------------------------------------------- #
# 搬迁后目录深度从 `产线/x.py` 变成 `prodline-capability/plugins/<plug>/x.py`，深了 2 层。
# 凡是"相对 __file__ 推算项目根"的地方都会算错 —— 这类只有 15 处，逐条列明比正则安全：
# 正则一旦命中意料之外的位置，改出来的错比原样不动更难查。
DEPTH_FIX = [
    "PROJ = HERE.parent",                                       # → PROJ = HERE.parents[2]
    "EP = HERE.parent / \"成片\" / \"E1\"",
    "REF = HERE.parent / \"角色库\" / \"<角色>\" / \"参考图\" / \"01-正面特写.png\"",
    "DEFAULT_ROOT = HERE.parent",
    "ROOT = Path(__file__).resolve().parent.parent          # 项目根",
    "ROOT = Path(__file__).resolve().parent.parent",
    "LEDGER_DEFAULT = Path(__file__).resolve().parent.parent / \"prop_ledger.json\"",
    "for c in (HERE / a.script, HERE.parent / a.script, Path.cwd() / a.script):",
    "for c in (HERE / a.stills_file, HERE.parent / a.stills_file, Path.cwd() / a.stills_file):",
    "ROOT = Path(__file__).resolve().parent\nPROJ = ROOT.parent",
]

CROSS_CALLS: dict[str, list[tuple[str, str]]] = {
    "run_queue.py": [
        ('SHOT_PY = PROJ / "产线" / "h3_shot.py"',
         'SHOT_PY = _PKG / "shot-h3" / "h3_shot.py"          # 搬迁后：走能力仓库，见 _PKG 定义'),
        ('QC_GATE = PROJ / "产线" / "qc_gate.py"',
         'QC_GATE = _PKG / "qc-gate" / "qc_gate.py"'),
        ('subprocess.Popen([sys.executable, str(PROJ / "产线" / "ref_probe.py")],',
         'subprocess.Popen([sys.executable, str(_PKG / "refs" / "ref_probe.py")],'),
    ],
    "ref_probe.py": [
        ('cmd = [PY, str(PROJ / "产线" / "h3_shot.py"),',
         'cmd = [PY, str(_PKG / "shot-h3" / "h3_shot.py"),'),
    ],
    "audio_guard.py": [
        ('CAST_SCRIPT = PROJ / "产线" / "audition_cast.py"', 'CAST_SCRIPT = _HERE / "audition_cast.py"'),
        ('SEED_SCRIPT = PROJ / "产线" / "make_seed_voice.py"', 'SEED_SCRIPT = _HERE / "make_seed_voice.py"'),
    ],
    "seed_voice_guard.py": [
        ('SEED_SCRIPT = PROJ / "产线" / "make_seed_voice.py"', 'SEED_SCRIPT = _HERE / "make_seed_voice.py"'),
    ],
    "_chain_e1_finish.py": [
        ('[sys.executable, str(PROJ / "产线" / "run_queue.py"), "--queue", Q7_JSON],',
         '[sys.executable, str(_PKG / "queue-runner" / "run_queue.py"), "--queue", Q7_JSON],'),
    ],
    "_test_gpu_lock.py": [
        ('RUNQ = Path(r"<项目根>\\产线\\run_queue.py")',
         'RUNQ = Path(__file__).resolve().parent.parent / "queue-runner" / "run_queue.py"'),
    ],
    "_test_stall.py": [
        ('RUNQ = Path(r"<项目根>\\产线\\run_queue.py")',
         'RUNQ = Path(__file__).resolve().parent.parent / "queue-runner" / "run_queue.py"'),
    ],
    "_restart_service.py": [
        ('RUNQ = LINE / "run_queue.py"', 'RUNQ = _PKG / "queue-runner" / "run_queue.py"'),
        ('BOOT_REPLICA = LINE / "boot_launcher_replica.py"', 'BOOT_REPLICA = _HERE / "boot_launcher_replica.py"'),
    ],
    # `qc_gate` 的默认 manifest 原先指向自己所在目录；manifest 是**项目运行数据**（逐段真值），
    # 留在工作区，所以显式指向工作区（`PROJ` 经深度修正后 = 项目根）。
    "qc_gate.py": [
        ('MANIFEST = HERE / "shots_manifest.json"', 'MANIFEST = PROJ / "产线" / "shots_manifest.json"'),
    ],
    # 逐段台账（登记每段画风基线）属**项目运行记录**，会随项目增长 → 留工作区，不进能力仓库。
    "gate_style.py": [
        ('LEDGER = HERE / "_style_baseline.json"', 'LEDGER = PROJ / "产线" / "_style_baseline.json"'),
    ],
    "assemble_e1.py": [
        ('DERIVE_STATE = HERE / "_derived_state.json"',
         'DERIVE_STATE = ROOT / "产线" / "_derived_state.json"   # 派生物登记属运行数据，留工作区'),
    ],
    # `pipeline_gate` 是**跨插件**的编排者：它按裸文件名 + cwd 调各家门禁，
    # 而"外观锚点漂移门"在 qc-gate 插件里（它依赖 qc 的身份嵌入机器）。
    # 跨插件的引用必须**显式**，否则它是否找得到取决于 cwd —— 那正是隐式契约。
    "pipeline_gate.py": [
        # ⚠ 替换串**不能包含原串**，否则重入时会二次替换、自我嵌套（本脚本踩过一次：
        #   `"gate_appearance.py"` → `.../"qc-gate"/"gate_appearance.py"`，新串里含原串）。
        #   故这里用更长的、不自我匹配的上下文作模式。
        ('str(CV_PY), "gate_appearance.py"',
         'str(CV_PY), str(_PKG / "qc-gate" / "gate_appearance.py")'),
        ('HERE / "<队列>.json"', 'PROJ / "产线" / "<队列>.json"'),
        ('HERE / "_style_baseline.json"', 'PROJ / "产线" / "_style_baseline.json"'),
    ],
    "_mk_manifest.py": [
        ('ap.add_argument("--out", default="shots_manifest.json")',
         'ap.add_argument("--out", default=str(PROJ / "产线" / "shots_manifest.json"))'),
    ],
}

# 需要在 `HERE = Path(__file__).resolve().parent` 之后补一行 `_PKG = HERE.parent` 的文件。
# （只有需要**跨插件**取脚本的编排者才需要它；其余插件内部引用同目录，不需要。）
PKG_ANCHOR_AFTER = {
    "pipeline_gate.py": "HERE = Path(__file__).resolve().parent",
    "run_queue.py": 'sys.path.insert(0, str(Path(__file__).resolve().parent))',
}

# 需要在某个锚点行**之后**补一行常量定义的文件。
# 只给两种用途：`_PKG`（跨插件取脚本）与 `_HERE`（本插件目录，老代码里的 HERE 不叫这个名字）。
# ⚠ 锚点必须在该常量**首次使用之前** —— 定义在使用点之后是 NameError，不是"没生效"。
ANCHOR_INJECT: dict[str, list[tuple[str, str]]] = {
    "run_queue.py": [
        ('PROJ = Path(r"<项目根>")',
         '_PKG = Path(__file__).resolve().parent.parent        # plugins/ 目录'),
        # 跨插件导入：queue-runner 要用 stage-gates 的 gate_prompt 做前置门禁。
        # 这是**追加一行**而不是**替换**，所以必须走注入机制 —— 用"替换"实现追加，
        # 替换串必然包含原串，重入就自我嵌套（本脚本的守卫就是为了拦这个）。
        ('sys.path.insert(0, str(Path(__file__).resolve().parent))',
         'sys.path.insert(0, str(_PKG / "stage-gates"))  # 跨插件：前置门禁 gate_prompt 在 stage-gates'),
    ],
    "ref_probe.py": [
        ('PROJ = Path(r"<项目根>")',
         '_PKG = Path(__file__).resolve().parent.parent        # plugins/ 目录'),
    ],
    "_chain_e1_finish.py": [
        ('PROJ = Path(r"<项目根>")',
         '_PKG = Path(__file__).resolve().parent.parent        # plugins/ 目录'),
    ],
    "audio_guard.py": [
        ('PROJ = Path(r"<项目根>")',
         '_HERE = Path(__file__).resolve().parent              # 本插件目录'),
    ],
    "seed_voice_guard.py": [
        ('PROJ = Path(r"<项目根>")',
         '_HERE = Path(__file__).resolve().parent              # 本插件目录'),
    ],
    "_restart_service.py": [
        ('PROJ = Path(r"<项目根>")',
         '_HERE = Path(__file__).resolve().parent              # 本插件目录\n'
         '_PKG = _HERE.parent                                  # plugins/ 目录'),
    ],
    "pipeline_gate.py": [
        ('HERE = Path(__file__).resolve().parent',
         '_PKG = HERE.parent                                   # plugins/ 目录（跨插件引用用）'),
    ],
}

# --------------------------------------------------------------------------- #
# 三、垫片（旧位置必须保留的转发文件）
# --------------------------------------------------------------------------- #
# 判据：**谁在别的进程里被按绝对路径调用，谁就需要垫片**。
#   · 运行中的 run_queue 进程内存里固化着 h3_shot / qc_gate / ref_probe 的绝对路径
#   · 计划任务调 boot.py → boot.py 里固化着 产线/_restart_service.py
SHIMS: list[tuple[str, str, str]] = [
    ("h3_shot.py", "shot-h3", "正在跑的队列进程会在每段出片时按旧路径调它"),
    ("qc_gate.py", "qc-gate", "正在跑的队列进程会在每段完成后按旧路径调它"),
    ("ref_probe.py", "refs", "队列会 Popen 它做参考图探查"),
    ("_restart_service.py", "infra-ops", "计划任务 → boot.py 里固化着 产线/_restart_service.py"),
]


# --------------------------------------------------------------------------- #
def patch_file(path: Path, replacements: list[tuple[str, str]], *, quiet: bool = False) -> list[str]:
    text = path.read_text(encoding="utf-8")
    hits: list[str] = []
    for old, new in replacements:
        # 硬守卫：替换串里含原串 = 重入时自我嵌套（`a` → `x/a` → `x/x/a` …）。
        # 这类错误第一次跑完全看不出来，只在"再跑一次补齐产物"时才现形 —— 所以必须显式拦。
        if old in new:
            raise ValueError(f"替换串包含原串（重入会自我嵌套）: {old!r} → {new!r}")
        if old not in text:
            # 重入时"新串已在"是**正常**的（上次已经改过），不该报成未命中。
            # 把"已完成"和"没找到"混成一个警告，会让人分不清重构到底做完没有。
            hits.append("已应用(跳过)" if new in text else f"⚠ 未命中: {old[:60]!r}")
            continue
        count = text.count(old)
        text = text.replace(old, new)
        hits.append(f"已改({count}处): {old[:56]!r}")
    path.write_text(text, encoding="utf-8")
    if not quiet:
        for h in hits:
            print(f"    {h}")
    return hits


def make_index(plugin: dict) -> str:
    name = plugin["name"]
    lines = [
        "# -*- coding: utf-8 -*-",
        f'"""{plugin["title"]} —— 插件入口（Cordis `apply`）。',
        "",
        f"{plugin['desc']}",
        "",
        "本插件把「可执行命令」登记进 `cli` 服务；实现代码在本目录的成熟脚本里**原样保留**",
        "（搬迁时只改了会失效的路径常量）。这里只做**声明 + 转发**，不重写已验证的逻辑 ——",
        "把可用代码顺手重写一遍，是这类重构里最常见的自伤。",
        '"""',
        "from __future__ import annotations",
        "",
        "import os",
        "import subprocess",
        "import sys",
        "from pathlib import Path",
        "",
        f'PLUGIN_NAME = "{name}"',
        "PLUGIN_DIR = Path(__file__).resolve().parent",
        "",
        "COMMANDS = [",
    ]
    for cmd_name, script, preset, summary in plugin.get("commands", []):
        lines.append(f'    ("{cmd_name}", "{script}", {preset!r}, "{summary}"),')
    lines += [
        "]",
        "",
        "",
        "def _runner(paths, script: str, preset: list[str]):",
        "    def run(argv: list[str]) -> int:",
        "        # ⚠ 强制 UTF-8：计划任务重定向下 stdout 退化为 cp936，脚本里的 ⚠/✓/✗ 会让",
        "        #   整个子进程 UnicodeEncodeError 崩掉（2026-09-30 实锤）。宁可字形难看，绝不能崩。",
        "        env = {**os.environ,",
        '               "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1",',
        '               "PRODLINE_PROJECT": str(paths.project_root)}',
        "        cmd = [sys.executable, str(PLUGIN_DIR / script), *preset, *argv]",
        "        return subprocess.run(cmd, cwd=str(PLUGIN_DIR), env=env).returncode",
        "    return run",
        "",
        "",
        "def apply(ctx, config):",
        '    cli = ctx.get("cli")',
        '    paths = ctx.get("paths")',
        "    for name, script, preset, summary in COMMANDS:",
        "        cli.command(name, summary, _runner(paths, script, preset),",
        "                    plugin=PLUGIN_NAME,",
        '                    example=f"capability.py run {name} -- <参数>")',
        "    ctx.set(\"plugin.scripts\", [s for _, s, _, _ in COMMANDS])",
        "",
    ]
    return "\n".join(lines)


def make_readme(plugin: dict, moved: list[str], assets: list[str], docs: list[str]) -> str:
    out = [f"# {plugin['title']}", "", plugin["desc"], ""]
    out += ["## 元数据", "",
            f"- 插件名：`{plugin['name']}`",
            f"- 产线阶段：{plugin['stage']}",
            f"- 依赖插件：{', '.join(plugin.get('requires', [])) or '无'}",
            f"- 依赖服务：{', '.join(plugin.get('inject', ['paths', 'logging', 'cli']))}",
            f"- 状态：{plugin['status']}", ""]
    if plugin.get("commands"):
        out += ["## 命令", ""]
        for cmd_name, script, _preset, summary in plugin["commands"]:
            out.append(f"- `capability.py run {cmd_name} -- <参数>` — {summary}（`{script}`）")
        out.append("")
    out += ["## 文件", ""]
    for f in moved:
        out.append(f"- `{f}`")
    # 手工补充说明（生成器不生成，但**由本表持有**）——
    # 这样 README 仍可由本脚本重放，而"某个文件为什么在这儿 / 搬到哪去了"的注解不会丢。
    # 用 files_note 而不是往 README 里手工加行：手工加行会被下一次重放**静默抹掉**。
    if plugin.get("files_note"):
        out += ["", plugin["files_note"].strip()]
    if assets:
        out.append("")
        out.append("## 随插件走的标定/台账")
        out.append("")
        out.append("⚠ 这些是**判据参数**，不是运行结果。它们必须和代码同目录："
                   "门禁用 `HERE / <文件名>` 定位，分开就找不到（改了阈值却没人知道自己改了）。")
        out.append("")
        for a in assets:
            out.append(f"- `{a}`")
    if docs:
        out.append("")
        out.append("## 文档")
        out.append("")
        for d in docs:
            out.append(f"- `docs/{d}`")
    if plugin.get("note"):
        out += ["", "## 要点与坑", "", plugin["note"]]
    out.append("")
    return "\n".join(out)


def make_shim(target_rel: str, plugin: str, why: str) -> str:
    return f'''# -*- coding: utf-8 -*-
"""⚠ 过渡垫片 —— 真身已迁到 `prodline-capability/plugins/{plugin}/{target_rel}`

为什么留这一个文件：{why}，
而那个进程把脚本的**绝对路径固化在启动时的内存里**，文件一搬，它的下一步就失败。
垫片只做转发，不改变任何行为。

**什么时候可以删**：确认没有在跑的队列、且已重启过一次托管服务之后
（`capability.py run infra-status` 会告诉你当前有没有生产在跑）。
"""
import runpy
from pathlib import Path

TARGET = Path(__file__).resolve().parent.parent / "prodline-capability" / "plugins" / "{plugin}" / "{target_rel}"
if not TARGET.exists():
    raise SystemExit(f"垫片失效：找不到真身 {{TARGET}}")
runpy.run_path(str(TARGET), run_name="__main__")
'''


def make_cordis_toml() -> str:
    out = [
        "# 基线装配清单（Cordis profile）",
        "#",
        "# 参照 DeepSeek Harness：一个运行实例是按层叠出来的插件树",
        "#     cordis.toml → cordis.local.toml（本机覆盖，不进 git）→ --patch <file>",
        "# 任何一项都能在这里被选、被换、被关掉，而不需要改插件源码。",
        "#",
        "#   capability.py list          看这台机器实际挂载了什么",
        "#   capability.py dump-config   看实际生效的配置与用到的层",
        "",
        "[paths]",
        "# 显式优于推断：不写则按「本仓库位于 <项目根>/prodline-capability/」推断，",
        "# 并在 doctor 里标注为「推断值」。换位置请设环境变量 PRODLINE_PROJECT。",
        '# project_root = "<项目根>"',
        "",
    ]
    for plugin in sorted(PLUGINS_SPEC, key=lambda p: p["stage"]):
        out += [
            f"# ---- 阶段 {plugin['stage']:>2} · {plugin['title']} ----",
            f"[plugins.{plugin['name']}]",
            "enabled = true",
            "",
        ]
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="只报告将要做什么，不改任何文件")
    args = ap.parse_args()

    if not OLD.is_dir():
        print(f"✗ 迁移来源不存在：{OLD}（可能已经搬过了）")
        return 1

    assignments: dict[str, str] = {}
    for plugin in PLUGINS_SPEC:
        for f in plugin["files"] + plugin["assets"] + plugin["docs"]:
            if f in assignments:
                print(f"✗ 文件被两个插件同时认领：{f}（{assignments[f]} 与 {plugin['name']}）")
                return 3
            assignments[f] = plugin["name"]

    # 幂等检查：一个文件要么**还在原位**（待搬），要么**已在目的地**（搬过了）。
    # 两边都没有才算真的找不到 —— 这样本脚本可以重复执行来补生成产物，
    # 而不会因为"已经搬过"就整跑一次失败（重构脚本必须可重入，否则第一次崩了就没法续）。
    def _locate(f: str, plugin_name: str) -> str | None:
        if (OLD / f).exists():
            return "old"
        if (PLUGINS / plugin_name / f).exists() or (PLUGINS / plugin_name / "docs" / f).exists():
            return "moved"
        return None

    missing = [f for f, name in assignments.items() if _locate(f, name) is None]
    if missing:
        print(f"✗ 以下文件既不在 {OLD}、也不在目标插件目录里，迁移会不完整：")
        for f in missing:
            print(f"    {f}")
        return 2

    print(f"计划：{len(assignments)} 个文件 → {len(PLUGINS_SPEC)} 个插件")
    for plugin in sorted(PLUGINS_SPEC, key=lambda p: p["stage"]):
        print(f"  [{plugin['stage']:>2}] {plugin['name']:<14} {len(plugin['files'])} 代码"
              f" / {len(plugin['assets'])} 标定 / {len(plugin['docs'])} 文档")
    print(f"垫片：{len(SHIMS)} 个（护住正在跑的生产）")

    if args.check:
        print("\n--check：未改动任何文件。")
        return 0

    # ---- 1. 建目录 & 搬文件 ----
    PLUGINS.mkdir(parents=True, exist_ok=True)
    moved_by_plugin: dict[str, list[str]] = {}
    for plugin in PLUGINS_SPEC:
        pdir = PLUGINS / plugin["name"]
        pdir.mkdir(parents=True, exist_ok=True)
        moved: list[str] = []
        for f in plugin["files"] + plugin["assets"]:
            src = OLD / f
            dst = pdir / f
            if dst.exists():
                print(f"  · 已存在，跳过：{dst}")
            else:
                shutil.move(str(src), str(dst))
            moved.append(f)
        if plugin["docs"]:
            docdir = pdir / "docs"
            docdir.mkdir(exist_ok=True)
            for d in plugin["docs"]:
                src = OLD / d
                dst = docdir / d
                if dst.exists():
                    continue
                shutil.move(str(src), str(dst))
        moved_by_plugin[plugin["name"]] = moved
        print(f"  ✓ {plugin['name']}: {len(moved)} 个文件")

    for name, bucket in DOCS_SPEC:
        target = DOCS / bucket / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            shutil.move(str(OLD / name), str(target))
        print(f"  ✓ docs/{bucket}/{name}")

    # ---- 2. 修深度推算（先注入锚点，再改引用）----
    print("\n[修路径] 深度推算")
    for plugin in PLUGINS_SPEC:
        for f in plugin["files"]:
            path = PLUGINS / plugin["name"] / f
            text = path.read_text(encoding="utf-8")
            for anchor, extra in ANCHOR_INJECT.get(f, []):
                if anchor not in text:
                    print(f"  ⚠ {f}: 注入锚点未命中 {anchor[:48]!r}")
                elif extra not in text:
                    text = text.replace(anchor, anchor + "\n" + extra, 1)
                    path.write_text(text, encoding="utf-8")
                    print(f"  · {f}: 注入 {extra.split('=')[0].strip()[:40]}")
            hits = []
            for old in DEPTH_FIX:
                if old.startswith("ROOT = Path(__file__).resolve().parent.parent"):
                    new = old.replace("Path(__file__).resolve().parent.parent",
                                      "Path(__file__).resolve().parents[3]")
                elif old.startswith("LEDGER_DEFAULT"):
                    new = old.replace("Path(__file__).resolve().parent.parent",
                                      "Path(__file__).resolve().parents[3]")
                elif old.startswith("ROOT = Path(__file__).resolve().parent\n"):
                    new = old.replace("PROJ = ROOT.parent", "PROJ = ROOT.parents[2]")
                else:
                    new = old.replace("HERE.parent", "HERE.parents[2]")
                # ⚠ 这里也要防自我嵌套：`PROJ = HERE.parent` 是 `PROJ = HERE.parents[2]` 的**子串**，
                #   没有这个判断，重跑一次就变成 `HERE.parents[2]s[2]`（本脚本踩过两次）。
                if old in text and new not in text:
                    text = text.replace(old, new)
                    hits.append(f"{f}: {old.strip()[:52]} → 深 2 层")
            if hits:
                path.write_text(text, encoding="utf-8")
                for h in hits:
                    print(f"  · {h}")

    # ---- 3. 修跨插件调用 ----
    print("\n[修路径] 跨插件调用")
    for fname, repls in CROSS_CALLS.items():
        for plugin in PLUGINS_SPEC:
            candidate = PLUGINS / plugin["name"] / fname
            if candidate.exists():
                print(f"  · {fname}")
                patch_file(candidate, repls)
                break

    # ---- 4. 生成 plugin.json / README.md / index.py ----
    print("\n[生成] 插件元数据")
    for plugin in PLUGINS_SPEC:
        pdir = PLUGINS / plugin["name"]
        meta = {
            "name": plugin["name"], "version": "1.0.0", "title": plugin["title"],
            "description": plugin["desc"], "stage": plugin["stage"],
            "entry": "index.py", "inject": ["paths", "logging", "cli"],
            "provides": [], "requires": plugin.get("requires", []),
            "commands": [{"name": c[0], "summary": c[3], "script": c[1]} for c in plugin.get("commands", [])],
            "status": plugin["status"], "tags": plugin.get("tags", []),
        }
        (pdir / "plugin.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        (pdir / "README.md").write_text(
            make_readme(plugin, moved_by_plugin[plugin["name"]], plugin["assets"], plugin["docs"]),
            encoding="utf-8")
        (pdir / "index.py").write_text(make_index(plugin), encoding="utf-8")
    print(f"  ✓ {len(PLUGINS_SPEC)} 个 plugin.json / README.md / index.py")

    # ---- 5. 垫片 ----
    print("\n[生成] 过渡垫片（护住正在跑的生产）")
    for fname, plugin, why in SHIMS:
        target = OLD / fname
        if target.exists():
            body = target.read_text(encoding="utf-8", errors="replace")
            if "过渡垫片" in body:
                print(f"  · 产线/{fname} 已是垫片（幂等，跳过）")
            else:
                print(f"  ✗ 产线/{fname} 存在但**不是垫片** —— 真身没搬走？请人工确认")
            continue
        target.write_text(make_shim(fname, plugin, why), encoding="utf-8")
        print(f"  ✓ 产线/{fname} → plugins/{plugin}/{fname}")

    # ---- 6. 装配清单 ----
    cordis = CAP / "cordis.toml"
    if not cordis.exists():
        cordis.write_text(make_cordis_toml(), encoding="utf-8")
        print(f"\n[生成] {cordis.relative_to(CAP)}")

    print("\n迁移完成。下一步：capability.py doctor")
    return 0


if __name__ == "__main__":
    sys.exit(main())
