#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""faceless_rule.py —— 无脸角色的 L3 豁免（**外挂 wrapper，不改 qc-gate 源码**）

═══ 为什么它是"外挂"而不是直接改 gate_identity ═══
有的剧存在按设定**不该有可识别人脸**的角色（例：上半张脸不建模、靠道具阴影常驻遮挡；
或完全不建脸模，只以手 / 袖 / 背影 / 碑出现）。而 `gate_identity.py` 的判据是：
有效人脸帧比例不足 ⇒ 判 **UNVERIFIED**；`pipeline-flow` 的 flow-ready 总闸又是
**FAIL/UNVERIFIED/STALE/MISSING 任一不放行** ⇒ 这类角色的每一个镜头都会卡死整条流水线。

正确修法是给"无脸角色镜"开合法 SKIP 通道（qc-gate 五态里本来就有 `SKIP` = 对该段不适用）。

⭐ 2026-10-01 **后续**：`gate_identity.py` 已原生支持该通道（`faceless_chars` +
`faceless_max_ratio`），**新流程直接跑 L3 即可**。本模块保留两个用途：
  ① 生成项目侧声明文件（`--declare`）
  ② 给**尚未重跑的历史 L3 报告**做改判（`--apply`）
⚠ 两套逻辑不得长期并存判同一批数据 —— 那是"门禁核的与实际用的分叉"的老坑。
新数据一律走 L3 原生通道，本模块只做声明生成与历史报告补判。

═══ 声明先行（机器不得自己宣布"这个角色没有脸"）═══
哪些角色没有脸、哪些段属无脸镜，必须由**项目侧配置**声明：
    <项目根>/产线/_project_data/drama_ext.json
    {
      "faceless_chars": ["<角色A>", "<角色B>"],
      "faceless_segs": {"<集>": ["<镜号>", "<镜号>"]}
    }
（`<...>` 一律为**占位**，真实值在项目侧；本仓库不写具体内容。）
没声明 ⇒ 本模块**什么都不改**（缺省值守恒）。

用法：
    python faceless_rule.py --declare --ep 1      # 生成声明文件
    python faceless_rule.py --apply 产线/_qc/E1_L3.json --ep 1
退出码：0 正常 ｜ 3 用法/输入错误
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import drama_cfg

OUT_DIRNAME = "_drama"


def out_dir() -> Path:
    d = drama_cfg.workspace() / OUT_DIRNAME
    d.mkdir(parents=True, exist_ok=True)
    return d


def declare(ep: str) -> Path:
    chars = drama_cfg.get("faceless_chars") or []
    segs = (drama_cfg.get("faceless_segs") or {}).get(str(ep), [])
    obj = {
        "ep": ep,
        "faceless_chars": chars,
        "faceless_segs": segs,
        "rule": "这些段的 L3 身份门不适用（判据在该类镜头上结构性失明）⇒ 改判 SKIP，不是 PASS",
        "source": str(drama_cfg.cfg_path()),
    }
    p = out_dir() / f"E{ep}_faceless.json"
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def _walk_verdicts(node, segs: set, chars: list):
    """在任意结构的 L3 报告里找 verdict 字段并改判。返回改动计数。"""
    n = 0
    if isinstance(node, dict):
        seg = str(node.get("seg") or node.get("segment") or node.get("shot") or "")
        v = node.get("verdict")
        if v == "UNVERIFIED" and seg and seg in segs:
            hit = True
            if chars:
                c = str(node.get("char") or node.get("character") or "")
                # 声明了角色时才按角色过滤；段级声明优先
                hit = (not c) or (c in chars)
            if hit:
                node["verdict"] = "SKIP"
                node["verdict_original"] = "UNVERIFIED"
                node["skipped_by"] = "drama-ext/faceless_rule"
                node["note"] = "无脸角色镜：L3 不适用（非 PASS，是 SKIP）"
                n += 1
        for v2 in node.values():
            n += _walk_verdicts(v2, segs, chars)
    elif isinstance(node, list):
        for it in node:
            n += _walk_verdicts(it, segs, chars)
    return n


def main() -> int:
    ap = argparse.ArgumentParser(description="无脸角色的 L3 豁免（外挂 wrapper）")
    ap.add_argument("--ep", required=True)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--declare", action="store_true", help="生成声明文件")
    g.add_argument("--apply", metavar="L3_JSON", help="在 L3 报告上改判")
    a = ap.parse_args()

    if a.declare:
        p = declare(a.ep)
        obj = json.loads(p.read_text(encoding="utf-8"))
        print("== 无脸豁免声明 ==")
        print(f"  角色：{obj['faceless_chars'] or '（未声明）'}")
        print(f"  第 {a.ep} 集无脸段：{obj['faceless_segs'] or '（未声明）'}")
        print(f"  已写入：{p}")
        if not obj["faceless_chars"] and not obj["faceless_segs"]:
            print("  ⚠ 项目侧未配置 ⇒ 本模块不会改判任何东西（缺省值守恒）")
        return 0

    src = Path(a.apply)
    if not src.exists():
        print(f"用法错误：L3 报告不存在 {src}")
        return 3
    try:
        obj = json.loads(src.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"输入错误：{src} 解析失败 {type(e).__name__}")
        return 3

    chars = drama_cfg.get("faceless_chars") or []
    segs = set((drama_cfg.get("faceless_segs") or {}).get(str(a.ep), []))
    if not segs:
        print(f"第 {a.ep} 集未声明无脸段 ⇒ 原样不动")
        return 0

    n = _walk_verdicts(obj, segs, chars)
    dst = out_dir() / f"E{a.ep}_L3_faceless.json"
    dst.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    print("== 无脸豁免改判 ==")
    print(f"  声明无脸段：{sorted(segs)}")
    print(f"  改判 UNVERIFIED → SKIP：**{n}** 处")
    print(f"  输出：{dst}")
    print("  ⚠ SKIP ≠ PASS：它表示「该判据对本段不适用」，不等于身份没问题。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
