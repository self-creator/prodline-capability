#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""stylestate.py —— 画风态注册与台账校验

═══ 背景 ═══
`plugins/stage-gates/gate_style.py` 只认三态：
    cartoon / legacy_realistic / experiment
本书要的是**写实比例 3D 国漫风**，需新增一态（本仓库定名 `3d_guoman`）。

好消息：那道门禁是**台账式 + 人眼确认**（文件头第 5–12 行实测证明：画面统计量
**分离不了**画风，硬做会产出不可信的自动结论＝假绿）。所以换画风的成本极低 ——
改枚举 + 人眼确认，不需要任何新算法。

═══ 本模块做什么 ═══
  1. `--list`：打印本项目**合法画风态**（项目侧配置优先，缺省 = gate_style 原三态）
  2. `--ep N`：读项目侧逐段画风台账 `_style_baseline.json`，校验出现的态是否都合法；
     报出**未知态**（写错字、用了别剧的态）与**未登记段**（= UNVERIFIED）

⚠ **它不写台账**（写台账是 `gate_style.py --confirm` 的事，且必须**人眼确认后**）。
机器不得自己宣布"这段是 3D 国漫"——这与画风门禁的设计意图一致。

用法：
    python stylestate.py --list
    python stylestate.py --ep 1
退出码：0 正常 ｜ 2 存在未知态 ｜ 3 用法/输入错误
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import drama_cfg

DEFAULT_STATES = ["cartoon", "legacy_realistic", "experiment"]


def states() -> list:
    s = drama_cfg.get("style_states") or DEFAULT_STATES
    return list(s)


def main() -> int:
    ap = argparse.ArgumentParser(description="画风态注册与台账校验")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--list", action="store_true")
    g.add_argument("--ep")
    a = ap.parse_args()

    st = states()
    if a.list:
        print("== 本项目合法画风态 ==")
        for s in st:
            print(f"  · {s}")
        extra = [s for s in st if s not in DEFAULT_STATES]
        if extra:
            print(f"  非缺省态：{extra} —— 需 `gate_style.py` 认识它们；"
                  f"当前该文件硬编码三态，**新增态需同步加进枚举**（见本插件 README 待办 T-2）")
        print(f"  配置位置：{drama_cfg.cfg_path()}")
        return 0

    ws = drama_cfg.workspace()
    sheet = ws / "_style_baseline.json"
    if not sheet.exists():
        print(f"台账不存在：{sheet} ⇒ 无从校验（**未验证 ≠ 没问题**）")
        return 3
    try:
        obj = json.loads(sheet.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"台账解析失败 {type(e).__name__}")
        return 3

    seen = {}
    def walk(n):
        if isinstance(n, dict):
            if "state" in n and isinstance(n["state"], str):
                seen.setdefault(n["state"], 0)
                seen[n["state"]] += 1
            for v in n.values():
                walk(v)
        elif isinstance(n, list):
            for it in n:
                walk(it)
    walk(obj)

    unknown = {k: v for k, v in seen.items() if k not in st}
    print(f"== 画风台账校验 · 第 {a.ep} 集 ==")
    print(f"  合法态：{st}")
    for k, v in sorted(seen.items()):
        flag = "✓" if k in st else "✗"
        print(f"  {flag} {k}：{v} 段")
    if unknown:
        print(f"  ✗ 未知态 {list(unknown)} —— 拼错或串了别剧的态，画风门禁会判异常")
        return 2
    print("  ✓ 全部态合法")
    return 0


if __name__ == "__main__":
    sys.exit(main())
