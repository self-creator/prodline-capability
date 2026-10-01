#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""textshield.py —— 剧情文字保护（防擦字流水线抹掉**必须存在**的字）

═══ 为什么要有这道 ═══
`erase-text` = PP-OCRv5 检测画面文字 → big-lama **重绘**修复。
它对"AI 幻觉乱码"是对的，但对**字本身是剧情本体**的剧是灾难。典型类型：

  · 道具铭文（会随设定**逐笔消失**的那种）
  · 册页 / 名录上的**人名**
  · 建筑或器物上的**刻字**
  · 灯具 / 法器上浮出的**名字**
  · 告示墙 / 榜文上的**赏格**
  · 账册与契约

擦字是**重绘**，抹错了**不可逆**。而且 L5 文字门会把"有字"报成超阈 ⇒ 误报与误擦叠加。

═══ 声明先行（机器不得自己猜哪些字该留）═══
    <项目根>/产线/_project_data/drama_ext.json
    {
      "text_shields": {
        "<镜号>": [{"box": [120, 300, 840, 220], "expect": "<该处应有之字>", "why": "<为何不能擦>"}]
      }
    }
box = [x, y, w, h]，坐标系按**成片 1080×1920**。
（`<...>` 为占位；真实值只在项目侧 —— 台词 / 道具字属内容，不进能力仓库。）

用法：
    python textshield.py --list --ep 1              # 列出本集保护区
    python textshield.py --check --l5 产线/_qc/E1_L5.json --ep 1
退出码：0 正常 ｜ 2 保护区与 L5 命中冲突需人工裁决 ｜ 3 用法/输入错误
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import drama_cfg


def _out_dir() -> Path:
    d = drama_cfg.workspace() / "_drama"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _shields(ep: str):
    m = drama_cfg.get("text_shields") or {}
    return m.get(str(ep), m.get("all", []))


def _inside(box, hit) -> bool:
    """hit 支持 [x,y,w,h] 或 {"x":..,"y":..} 或 {"box":[..]}。"""
    bx, by, bw, bh = box
    h = hit
    if isinstance(hit, dict):
        h = hit.get("box") or [hit.get("x"), hit.get("y"),
                               hit.get("w"), hit.get("h")]
    if not isinstance(h, (list, tuple)) or len(h) < 4:
        return False
    try:
        hx, hy, hw, hh = [float(v) for v in h[:4]]
    except Exception:
        return False
    # 中心点落在保护框内即视为受保护
    cx, cy = hx + hw / 2, hy + hh / 2
    return bx <= cx <= bx + bw and by <= cy <= by + bh


def main() -> int:
    ap = argparse.ArgumentParser(description="剧情文字保护")
    ap.add_argument("--ep", default="1")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--list", action="store_true")
    g.add_argument("--check", action="store_true")
    ap.add_argument("--l5", metavar="JSON", help="L5 文字门报告")
    a = ap.parse_args()

    sh = _shields(a.ep)

    if a.list:
        print("== 剧情文字保护区 ==")
        if not sh:
            print("  （项目侧未声明 ⇒ 本集无保护区；擦字流水线将按原样处理全部文字）")
            print(f"  配置位置：{drama_cfg.cfg_path()}")
            return 0
        for s in sh:
            print(f"  · 期望文字「{s.get('expect','')}」box={s.get('box')} —— {s.get('why','')}")
        p = _out_dir() / f"E{a.ep}_textshield.json"
        p.write_text(json.dumps({"ep": a.ep, "shields": sh},
                                ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"  已导出：{p}")
        return 0

    # --check
    if not a.l5:
        print("用法错误：--check 需要 --l5 <L5报告.json>")
        return 3
    src = Path(a.l5)
    if not src.exists():
        print(f"用法错误：L5 报告不存在 {src}")
        return 3
    try:
        rep = json.loads(src.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"输入错误：解析失败 {type(e).__name__}")
        return 3

    hits = []
    def collect(n):
        if isinstance(n, dict):
            if "box" in n or ("x" in n and "y" in n):
                hits.append(n)
            for v in n.values():
                collect(v)
        elif isinstance(n, list):
            for it in n:
                collect(it)
    collect(rep)

    protected, exposed = [], []
    for h in hits:
        (protected if any(_inside(s.get("box", [0, 0, 0, 0]), h) for s in sh) else exposed).append(h)

    print("== 剧情文字保护核对 ==")
    print(f"  L5 命中 {len(hits)} 处")
    print(f"  ✅ 落在保护区内（**预期文字，不得擦**）：{len(protected)}")
    print(f"  ⚠ 保护区外（**疑似幻觉乱码，可擦**）：{len(exposed)}")
    if exposed:
        print("  处置：保护区外的交给 erase-text；**保护区内的必须先人工确认再动手**。")
    if not sh and hits:
        print("  ⚠ 本集未声明保护区，而 L5 有命中 ⇒ 无法区分「预期文字」与「幻觉乱码」，"
              "**不得直接跑擦字**")
        return 2
    p = _out_dir() / f"E{a.ep}_textshield_check.json"
    p.write_text(json.dumps({"ep": a.ep, "protected": protected, "exposed": exposed},
                            ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"  已导出：{p}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
