# -*- coding: utf-8 -*-
"""生成「段 → 预期角色 / 是否说话 / 角色类型」清单（QC 判据的基准表）。

为什么需要它：某段被身份门禁判 FAIL 其实是**正确**的（它是另一只小兽的镜头，
不是本段该出现的主角），但机器若不知道"本段该出现谁"，就会把它当误报。
→ 质检只对"该出现的角色"判，空镜/群像镜不判身份。

预期角色的两个来源（优先级从高到低）：
  1. 队列项 ref 字段里的角色目录：`角色库/<角色>/参考图/...`（Ref2VA 锁的就是它）
  2. prompt 文本里的 `[角色: X]` 标记（无 ref 的轻量段）
两者都没有 → 视为空镜/群像镜（expected = null，只做段内一致性，不做跨角色比对）

⚠ **角色名不在本文件里** —— 从项目侧 `产线/_project_data/cast.json` 读（换剧不改代码）。

用法：python _mk_manifest.py [--queue <队列>.json] [--out shots_manifest.json]
"""
from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent

# --- 路径真相源（由 tools/decouple_paths.py 注入；单一真相源 = <能力仓库根>/proj.py）---
def _proj_mod():
    """返回路径真相源模块。换机只需设 PRODLINE_PROJECT / PRODLINE_SOFT。"""
    import sys as _s
    from pathlib import Path as _P
    for _p in _P(__file__).resolve().parents:
        if (_p / "proj.py").exists():
            if str(_p) not in _s.path:
                _s.path.insert(0, str(_p))
            import proj
            return proj
    raise RuntimeError("找不到 proj.py（能力仓库根 — 路径真相源缺失）")
# --- 注入结束 ---
# ⚠ 2026-10-01 修：原来是 `PROJ = HERE.parents[2]` —— 一条**硬位置假设**
#   （plugins/assemble/ 往上两级 = 仓库根 = 项目根）。能力仓库迁到
#   <能力仓库根>\ 后，parents[2] 变成 <CODE>，
#   **静默指错且不报错**。改用 proj.py（位置无关）。
_PJ = _proj_mod()
PROJ = Path(_PJ.PROJ.as_posix())

# 角色 → 类型。人类走 ArcFace 人脸嵌入；拟人小兽 ArcFace 无效，走 DINOv2 图像嵌入。
# ⚠ **角色名是项目内容，不写在这里** —— 读 `<项目根>/产线/_project_data/cast.json`。
#   写死角色名会让"通用产品"退化成"某部剧的私有脚本"（换剧就得改代码）。
HUMAN = set(_PJ.cast_names("human"))
BEAST = set(_PJ.cast_names("beast"))

SPEAK_KEYS = ["说话", "开口", "台词", "对白", "说：", "镜头前说", "张口"]
OBJ_KEYS = ["环境/群像镜", "不出现主要角色正脸特写"]


def char_from_ref(refs):
    for r in refs or []:
        m = re.search(r"角色库[/\\]([^/\\]+)[/\\]", r)
        if m:
            return m.group(1)
    return None


def char_from_prompt(text):
    m = re.search(r"\[角色:\s*([^\]\s]+)\s*\]", text)
    return m.group(1) if m else None


def build(queue_path: Path):
    queue = json.loads(queue_path.read_text(encoding="utf-8"))
    items = []
    for it in queue:
        shot = it["shot"]
        pf = Path(it["prompt"])
        pf = pf if pf.is_absolute() else PROJ / pf
        text = pf.read_text(encoding="utf-8") if pf.exists() else ""
        ref_char = char_from_ref(it.get("ref"))
        pr_char = char_from_prompt(text)
        expected = ref_char or pr_char
        speak = any(k in text for k in SPEAK_KEYS)
        is_object = (expected is None) and any(k in text for k in OBJ_KEYS)
        kind = ("human" if expected in HUMAN else "beast" if expected in BEAST
                else "unknown" if expected else "none")
        items.append({
            "shot": shot,
            "expected_char": expected,
            "char_source": "ref" if ref_char else ("prompt" if pr_char else None),
            "kind": kind,               # human / beast / none
            "speak": bool(speak),       # 是否有台词 → 决定是否跑口型门禁
            "object_shot": bool(is_object),
            "duration": it.get("duration"),
            "seed": it.get("seed"),
            "steps": it.get("steps", 4),
            "native": bool(it.get("native") or it.get("ref")),
            "prompt": it["prompt"],
        })
    return items


def main():
    ap = argparse.ArgumentParser()
    # ⭐ 默认队列名**不写在这里** —— 它是项目内容，从
    #    `<项目根>/产线/_project_data/pipeline.json` 的 `active_queue` 读。
    #    取不到就报错要求显式给（不猜一个看着合理的名字）。
    _aq = _PJ.project_data("pipeline").get("active_queue")
    ap.add_argument("--queue", default=_aq,
                    help="队列 JSON（默认取项目侧 pipeline.json 的 active_queue）")
    ap.add_argument("--out", default=str(PROJ / "产线" / "shots_manifest.json"))
    a = ap.parse_args()
    if not a.queue:
        ap.error("缺 --queue，且项目侧 pipeline.json 未配置 active_queue "
                 "（生成 manifest 需要知道『在役的是哪个队列』）")

    qp = Path(a.queue)
    if not qp.is_absolute():
        qp = HERE / qp
    items = build(qp)
    out = Path(a.out)
    if not out.is_absolute():
        out = HERE / out
    payload = {
        "queue": qp.name,
        "note": "段→预期角色表。expected_char=null 表示空镜/群像镜，只做段内一致性，不做跨角色身份比对。",
        "items": items,
    }
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"→ {out}   共 {len(items)} 段")
    print(f"{'段':<8}{'预期角色':<10}{'类型':<8}{'来源':<7}{'说话':<6}{'空镜':<6}{'时长':<7}{'seed'}")
    for x in items:
        print(f"{x['shot']:<8}{str(x['expected_char']):<10}{x['kind']:<8}"
              f"{str(x['char_source']):<7}{'是' if x['speak'] else '-':<6}"
              f"{'是' if x['object_shot'] else '-':<6}{x['duration']:<7}{x['seed']}")
    n_h = sum(1 for x in items if x["kind"] == "human")
    n_b = sum(1 for x in items if x["kind"] == "beast")
    n_n = sum(1 for x in items if x["kind"] == "none")
    print(f"\n人类镜 {n_h} / 兽类镜 {n_b} / 空镜 {n_n} | 说话镜 "
          f"{sum(1 for x in items if x['speak'])}："
          f"{', '.join(x['shot'] for x in items if x['speak'])}")


if __name__ == "__main__":
    main()
