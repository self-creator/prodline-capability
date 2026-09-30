#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
gate_ai_flavor.py —— 「观感参考尺」（文本层 + 剪辑层 + 配音层指标）

⚠️ **定位（2026-09-29 用户判定后下调）**：
   · 用户判断：**「AI 味本来就是 AI 做的，可以不要」** —— 不把"去 AI 味"当目标。
   · 所以本脚本**默认不是门禁、不阻断任何流程**（恒 exit 0），只输出指标供参考。
   · 只有显式加 `--strict` 才按门禁判定（exit 2）。**除非有明确诉求，否则别开。**
   · 保留它的理由：里面「**镜头节奏机械度 / 台词口语碎度 / 语速变异**」这几项，与
     "是不是 AI 做的"**无关** —— 那是导演与编剧的基本功（每镜等长、台词发僵，人做的也难看）。
     **当尺子用，别当闸门用。**

⛔ 仍然成立的铁律：**AI 标识必须保留**（2026-09-01 起强制，`ai_label.py` 已实现）——
   摘掉标识是**合规事故**。本脚本从不检标识，也不许拿它当"摘标识"的借口。

判据分三级（遵守本项目铁律：**判不定的事不报 FAIL**）：

  FAIL —— 客观命中，几乎不可能是设计意图
      F1 台词里出现明确的书面/翻译腔 AI 腔词（老北京年代萌娃剧不可能这么说话）
      F2 镜头全长完全相等（≥4 个镜 ≥3 种时长才是人剪的节奏）
  WARN —— 软信号，需人看一眼
      W1 台词 AI 腔词密度偏高      W2 破折号 / 省略号滥用
      W3 台词小句偏长（书面语特征） W4 镜头时长变异系数过低（节奏偏均匀）
  INFO —— **只报指标、不判好坏**（阈值必须先拿真实爆款短剧标定后回填，现在给绝对阈值＝假精度）

纯规则、纯 CPU、零 API、不占 GPU，<1 秒，可与出片队列并行。

用法：
    P="<HOME>/.workbuddy/binaries/python/versions/3.13.12/python.exe"
    "$P" gate_ai_flavor.py --script 编剧/分集剧本/第01集_xxx.md \
        --boards 分镜/黄金三集分镜脚本.md --dialogue 配音/E1_gptsovits/dialogue_manifest.json --ep 1

退出码：默认**恒为 0**（参考尺，不阻断）｜ 加 `--strict` 时：2 = 存在 FAIL | 1 = 用法错误
产物：<_flavor_gate>/<剧本名>_flavor.json
"""
from __future__ import annotations

import argparse
import json
import re
import statistics as st
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from gate_editing import load, parse_boards, parse_script  # noqa: E402

# ── 词表 ──────────────────────────────────────────────────────────────────
# 硬违和：年代/口语剧里出现即明显不对（报告腔 / 翻译腔 / 互联网黑话）
AI_TELLS_HARD = [
    "与此同时", "综上所述", "总而言之", "值得注意的是", "值得一提的是",
    "换句话说", "在某种意义上", "在很大程度上", "不可避免地",
    "赋能", "闭环", "抓手", "颗粒度", "对齐", "拉通", "复盘", "打法",
    "心流", "生态位", "底层逻辑", "方法论", "范式",
    "无疑", "显而易见", "不言而喻", "值得深思", "令人深思",
    "让我们", "我们可以看到", "我们可以", "不妨",
]
# 软信号：单独出现不算错，密度高才可疑
AI_TELLS_SOFT = ["的时代", "的同时", "般的", "不禁", "油然而生", "首先", "其次", "最后", "以及"]

# 口语标记：真人说话的特征词（密度过低 = 书面腔）
SPOKEN_MARKS = ["咋", "甭", "得嘞", "哟", "嗨", "嘿", "哎哟", "哎呀", "我说",
                "那个", "啥", "咱", "嘞", "喽", "呗", "嘛", "忒", "唠", "哎", "嗯"]

# 待标定阈值（**必须用真实爆款短剧标定后回填**，见文件头 INFO 说明）
TH = {
    "soft_per_100": 0.5,    # 软性 AI 腔词密度（每 100 字）超此 → WARN
    "dash_per_100": 2.0,    # 破折号+省略号密度
    "clause_max": 12.0,     # 台词小句平均字数
    "cv_min": 0.10,         # 镜头时长变异系数低于此 → 节奏偏均匀
}
UNCAL = "（**阈值待用真实爆款短剧标定**）"


def nz(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


def cv(xs: list[float]) -> float:
    """变异系数（标准差 / 均值）—— 衡量"均匀程度"，AI 生成物往往偏高一致。"""
    if len(xs) < 2:
        return 0.0
    m = st.mean(xs)
    return (st.pstdev(xs) / m) if m else 0.0


def clauses(text: str) -> list[str]:
    """按中日韩标点切小句。"""
    return [c for c in re.split(r"[，。！？；：、,.!?;:\-—…]+", text or "") if c.strip()]


def collect_texts(script: dict) -> tuple[list[str], list[str]]:
    """返回 (台词文本, 画面/备注文本)。"""
    lines = [nz(l["text"]) for l in (script.get("lines") or []) if nz(l["text"])]
    stage = []
    for sc in script.get("scenes") or []:
        stage.append(sc.get("visual") or "")
        stage.append(sc.get("note") or "")
    return lines, [t for t in stage if t.strip()]


def check(script: dict, boards: dict | None, dialogue: list | None, total_chars: int) -> list[dict]:
    R: list[dict] = []

    def add(level, rid, msg, ev=""):
        R.append({"level": level, "rule": rid, "msg": msg, "evidence": ev})

    lines, stage = collect_texts(script)
    dial_blob = nz("".join(lines))
    stage_blob = nz("".join(stage))
    n_dial = len(dial_blob) or 1

    # ── L1 文本层 ────────────────────────────────────────────────────────
    # F1 硬违和词：台词层命中 = FAIL（剧里不可能这么说话）
    hits_d = [(w, dial_blob.count(w)) for w in AI_TELLS_HARD if w in dial_blob]
    if hits_d:
        add("FAIL", "F1", f"台词里出现 {len(hits_d)} 个明显违和的书面/翻译腔词",
            "；".join(f"「{w}」×{n}" for w, n in hits_d) + "　→ 改成人物会说的口语")
    else:
        add("PASS", "F1", "台词无硬性 AI 腔词")

    # W1 密度（台词 + 画面描述一起算）
    all_blob = dial_blob + stage_blob
    n_all = len(all_blob) or 1
    n_soft = sum(all_blob.count(w) for w in AI_TELLS_SOFT)
    dens_soft = n_soft / n_all * 100
    if dens_soft > TH["soft_per_100"]:
        add("WARN", "W1", f"软性 AI 腔词密度 {dens_soft:.2f}/100 字 偏高" + UNCAL,
            "；".join(f"「{w}」×{all_blob.count(w)}" for w in AI_TELLS_SOFT if w in all_blob))
    else:
        add("PASS", "W1", f"软性 AI 腔词密度正常（{dens_soft:.2f}/100 字）")

    # W2 破折号 / 省略号密度
    dash = dial_blob.count("——") + dial_blob.count("…") / 1.0
    dens_dash = dash / n_dial * 100
    if dens_dash > TH["dash_per_100"]:
        add("WARN", "W2", f"台词破折号/省略号密度 {dens_dash:.2f}/100 字 偏高" + UNCAL,
            f"「——」{dial_blob.count('——')} 处、「…」{dial_blob.count('…')} 处 —— 滥用会显得刻意；"
            f"若是有意的停顿设计，在剧本里写明意图即可降级")
    else:
        add("PASS", "W2", f"台词标点密度正常（{dens_dash:.2f}/100 字）")

    # W3 小句长度（书面语特征）
    cl = [c for t in lines for c in clauses(t)]
    if cl:
        avg_cl = st.mean(len(c) for c in cl)
        if avg_cl > TH["clause_max"]:
            add("WARN", "W3", f"台词小句平均 {avg_cl:.1f} 字，偏长（口语通常更碎）" + UNCAL,
                f"共 {len(cl)} 个小句；最长的几个："
                + "、".join(f"「{c}」({len(c)}字)" for c in sorted(cl, key=len, reverse=True)[:3]))
        else:
            add("PASS", "W3", f"台词小句平均 {avg_cl:.1f} 字，符合口语节奏（{len(cl)} 个小句）")

    # ── L4 剪辑层：镜头时长节奏 ──────────────────────────────────────────
    slots = script.get("timeline") or []
    shots = (boards or {}).get("shots") or []
    durs = [float(s["dur"]) for s in slots if s.get("dur")]
    if not durs and shots:
        durs = [float(re.search(r"(\d+(?:\.\d+)?)", s["dur"]).group(1))
                for s in shots if s.get("dur") and re.search(r"(\d+(?:\.\d+)?)", s["dur"])]
    if len(durs) >= 3:
        c = cv(durs)
        distinct = len(set(durs))
        if distinct == 1:
            add("FAIL", "F2", f"{len(durs)} 个镜头的时长**完全相等**（{durs[0]:g}s）",
                "等长节奏是机器感最强的特征；人为剪辑必然有长短")
        else:
            add("PASS", "F2", f"镜头时长非等长（{distinct} 种时长 / {len(durs)} 个镜）")
        if c < TH["cv_min"]:
            add("WARN", "W4", f"镜头时长变异系数 {c:.3f} 偏低（节奏偏均匀）" + UNCAL,
                f"时长区间 {min(durs):g}–{max(durs):g}s，均值 {st.mean(durs):.1f}s")
        else:
            add("PASS", "W4", f"镜头时长变异系数 {c:.3f}，节奏有起伏"
                              f"（区间 {min(durs):g}–{max(durs):g}s）")
    else:
        add("WARN", "F2/W4", "镜头时长不足 3 个，节奏判据跳过")

    # ── L3 配音层：语速变异（**只报指标**）────────────────────────────────
    if dialogue:
        sp = []
        for d in dialogue:
            ch = len(nz(d.get("text", "")))
            du = float(d.get("dur") or 0)
            if ch and du > 0.05:
                sp.append(ch / du)
        if len(sp) >= 3:
            add("INFO", "I1", f"语速：均值 {st.mean(sp):.2f} 字/秒，变异系数 {cv(sp):.3f}",
                f"区间 {min(sp):.2f}–{max(sp):.2f}；真人基准本项目实测 3.17 字/秒"
                "　（**变异系数低=句句一个调=念稿腔**；阈值待用爆款短剧标定）")
        pauses = [float(d["start"]) for d in dialogue if d.get("start")]
        if len(pauses) >= 3:
            gaps = [round(b - a, 2) for a, b in zip(pauses, pauses[1:])]
            add("INFO", "I2", f"台词间隔：均值 {st.mean(gaps):.2f}s，变异系数 {cv(gaps):.3f}",
                f"区间 {min(gaps)}–{max(gaps)}s（**间隔全等=机械；真人停顿长短不一**）")

    # ── INFO：待标定指标（不判好坏）────────────────────────────────────
    add("INFO", "I3", f"口语标记密度待标定",
        f"命中 {sum(dial_blob.count(w) for w in SPOKEN_MARKS)} 次 / {n_dial} 字台词；"
        f"词表：{'、'.join(SPOKEN_MARKS[:8])}…　（**密度过低=书面腔**，阈值待标定）")
    return R


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--script", required=True)
    ap.add_argument("--boards")
    ap.add_argument("--dialogue", help="dialogue_manifest.json（配音实测 → 语速/停顿指标）")
    ap.add_argument("--ep", type=int, default=1)
    ap.add_argument("--outdir")
    ap.add_argument("--strict", action="store_true",
                    help="按门禁判定（exit 2）。默认只出指标不阻断 —— 用户已判定不追 AI 味")
    a = ap.parse_args()

    sp = Path(a.script)
    if not sp.exists():
        print(f"剧本不存在：{sp}", file=sys.stderr)
        return 1
    raw = load(sp)
    script = parse_script(raw)

    boards = None
    if a.boards:
        bp = Path(a.boards)
        if bp.exists():
            boards = parse_boards(load(bp), a.ep)

    dialogue = None
    if a.dialogue:
        dp = Path(a.dialogue)
        if dp.exists():
            dialogue = json.loads(dp.read_text(encoding="utf-8"))

    res = check(script, boards, dialogue, len(raw))

    icon = {"FAIL": "✗", "WARN": "⚠", "PASS": "✓", "INFO": "·"}
    mode = "门禁模式（--strict）" if a.strict else "参考尺（默认·不阻断）"
    print("═" * 68)
    print(f"观感参考尺（文本 / 剪辑 / 配音）｜ {sp.name}　[{mode}]")
    print("  ※ 用户已判定「不追 AI 味」（本来就是 AI 做的）—— 本脚本默认只出指标，不当闸门。")
    print("  ※ 仍成立的铁律：**AI 标识必须保留**（本脚本从不检标识，也不许当摘标识的借口）。")
    print("═" * 68)
    for r in res:
        print(f"  {icon[r['level']]}  [{r['rule']}] {r['msg']}")
        if r["evidence"]:
            print(f"           ↳ {r['evidence']}")

    fails = [r for r in res if r["level"] == "FAIL"]
    warns = [r for r in res if r["level"] == "WARN"]
    infos = [r for r in res if r["level"] == "INFO"]
    print("─" * 68)
    print(f"FAIL {len(fails)} ｜ WARN {len(warns)} ｜ INFO {len(infos)}"
          f" ｜ PASS {len([r for r in res if r['level'] == 'PASS'])}")
    if fails:
        if a.strict:
            print("→ 拒收（仅在 --strict 下成立）：改文本/节奏，**不要**去动 AI 标识。")
        else:
            print("→ 参考尺不阻断：以上只是指标。真要整改，改文本/节奏，**不要**去动 AI 标识。")

    out = Path(a.outdir) if a.outdir else (HERE / "_flavor_gate")
    out.mkdir(parents=True, exist_ok=True)
    jf = out / f"{sp.stem}_flavor.json"
    jf.write_text(json.dumps(
        {"script": str(sp), "boards": a.boards, "ep": a.ep, "results": res,
         "mode": "strict" if a.strict else "reference",
         "thresholds": TH, "threshold_status": "待标定（需真实爆款短剧回填）",
         "summary": {"FAIL": len(fails), "WARN": len(warns), "INFO": len(infos)}},
        ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"结构化结论：{jf}")
    return (2 if fails else 0) if a.strict else 0


if __name__ == "__main__":
    raise SystemExit(main())
