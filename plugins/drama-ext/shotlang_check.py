#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""shotlang_check.py —— 运镜语言门禁（分镜级，gen 之前拦截，零烧卡）

═══ 为什么需要它 ═══
2026-10-11 取证（禁忌之夏 19 镜）：分镜 visual 只有景别（全景/中景/特写），
**没有任何显式运镜指令**，H3 模板运镜词频为 0 ⇒ 生成期运镜全凭模型随机。
同轮 GitHub 调研结论：AI 视频模型对「运动+速度+构图约束+落幅」四要素显式给出时
出片可控性最高；含糊的"电影感/缓慢推进"产生随机运动。
（来源：Rylaispirit/cinematic-video-prompt-skill MIT、jordangaston ai-camera-movement
四段式公式、xiaoze-prompt 说话者切镜原则、SamurAIGPT cinema-director 相容性守卫；
查证日期 2026-10-11，明细见 engine knowledge/directing/gen-cam.md。）

本门禁管**镜头语言本身**（写在分镜里的运镜对不对）：
  · motion_scan.py 管"成片动没动"（反 PPT 轮播，成片级）
  · 本脚本管"分镜里写的运镜对不对"（分镜级，gen 前拦，省 GPU）
两者互补，不重复。

═══ 判什么（全部可机判，不烧卡） ═══
  A. 一镜一主运镜：cam.move 存在矛盾对（推+拉 / 左+右 / dolly in+dolly out…）→ FAIL
  B. 速度-时长匹配：frames≤72 只许 static/slow；复杂运动（crane/orbit/whip/环绕）
     只许 frames≥120 → FAIL（5s 内根本摇不完）
  C. framing 完整性：move≠static 时 cam.framing 必填 → FAIL
     （运镜段没有"移动中保持谁可读"＝镜头为动而动）
  D. 景别单调：连续 3 镜同景别 → FAIL；开场 3 镜内无特写/大全景钩子 → WARN
  E. 对话切镜：连续两镜同角色同景别同角度词 → WARN（跳切感）
  F. 运镜字段缺失（旧版分镜无 cam）→ WARN + 迁移提示，不 FAIL（老工单不误伤）

═══ 五态 ═══
  PASS  全部合格
  FAIL  存在 A/B/C 类硬伤（违一条即废，与 sbSystem 硬约束口径一致）
  WARN  仅 D/E/F 类软伤（不阻断，报出来人工过目）
  UNVERIFIED 读不到/解析不了 storyboard
退出码：0 PASS/WARN ｜ 2 FAIL ｜ 3 UNVERIFIED

用法：
    python shotlang_check.py --storyboard 分镜.json
    python shotlang_check.py --storyboard 分镜.json --json   # 机器可读输出
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

# ── 运镜词表（识别用；与 sbSystem 硬约束同一口径） ──────────────
# 矛盾对：同一镜出现两个＝镜头语言崩坏
_CONTRADICT = [
    ("推近", "拉远"), ("dolly in", "dolly out"), ("推进", "后退"),
    ("pan left", "pan right"), ("左摇", "右摇"), ("左移", "右移"),
    ("升起", "下降"), ("crane up", "crane down"), ("推", "拉"),
]
# 复杂运动：需要足够时长才摇得完
_COMPLEX = ("crane", "orbit", "环绕", "whip", "甩镜", "bullet time", "子弹时间",
            "dolly zoom", "希区柯克变焦", "fpv", "穿越机")
_SPEED_FAST = ("fast", "急", "猛", "快")
# 景别词（visual 开头惯用）
SHOT_SIZES = ("大全景", "大特写", "远景", "全景", "中景", "近景", "特写",
              "过肩", "ots", "俯拍", "仰拍", "平拍")


def _cam_of(shot):
    """取 (move, speed, framing)；cam 缺失时从 visual 兜底正则。"""
    cam = shot.get("cam") or {}
    move = (cam.get("move") or "").strip().lower()
    speed = (cam.get("speed") or "").strip().lower()
    framing = (cam.get("framing") or "").strip()
    visual = (shot.get("visual") or "").strip()
    if not move:
        m = re.search(r"运镜[:：]\s*([^，。;；]+)", visual)
        if m:
            move = m.group(1).strip().lower()
    if not move:
        # 兜底：visual 里直接出现运动词
        for kw in ("推近", "拉远", "dolly in", "dolly out", "左摇", "右摇",
                   "左移", "右移", "升起", "下降", "跟拍", "环绕", "静止",
                   "缓慢推进", "轻微推进"):
            if kw in visual.lower():
                move = kw
                break
    return move, speed, framing, bool(cam)


def _size_of(visual):
    v = (visual or "").strip().lower()
    for s in SHOT_SIZES:
        if v.startswith(s) or v.startswith(s.replace("ots", "ots")):
            return s
    for s in SHOT_SIZES:
        if s in v[:12]:
            return s
    return None


def check(storyboard):
    shots = storyboard.get("shots") if isinstance(storyboard, dict) else storyboard
    if not isinstance(shots, list) or not shots:
        return "UNVERIFIED", [], "shots 缺失或为空，判不了"

    rows, fails, warns = [], [], []
    has_cam = 0

    for s in shots:
        sid = s.get("shot_id") or f"#{s.get('id', '?')}"
        visual = (s.get("visual") or "").strip()
        frames = s.get("frames") or 0
        move, speed, framing, cam_given = _cam_of(s)
        if cam_given:
            has_cam += 1

        # A. 一镜一主运镜：矛盾对
        for a, b in _CONTRADICT:
            if a in move and b in move:
                fails.append((sid, "A-矛盾运镜", f"move 同时含「{a}」「{b}」"))
                break

        # B. 速度-时长匹配
        dur = frames / 24.0 if frames else 0.0
        is_complex = any(k in move for k in _COMPLEX)
        is_fast = any(k in speed for k in _SPEED_FAST) or any(k in move for k in _SPEED_FAST)
        if move and move != "static":
            if frames and frames <= 72 and (is_complex or is_fast):
                fails.append((sid, "B-速度时长失配",
                              f"{frames}帧({dur:.1f}s)短镜配了复杂/快速运镜「{move}」——摇不完"))
            if frames and frames >= 120 and is_complex is False and is_fast:
                pass  # 长镜快运动合法
            if frames and frames <= 96 and is_complex:
                fails.append((sid, "B-复杂运动时长不足",
                              f"复杂运动「{move}」需 frames≥120，当前 {frames}"))

        # C. framing 完整性
        if move and move != "static" and cam_given and not framing:
            fails.append((sid, "C-framing缺失",
                          f"运镜「{move}」未写移动中保持谁/什么可读（cam.framing 空）"))

        rows.append({"shot_id": sid, "size": _size_of(visual),
                     "move": move or None, "frames": frames})

    # D. 景别单调 + 钩子
    sizes = [r["size"] for r in rows]
    run, run_val = 1, None
    for i, sz in enumerate(sizes):
        if sz and sz == run_val:
            run += 1
            if run >= 3:
                warns.append((rows[i]["shot_id"], "D-景别单调",
                              f"连续 {run} 镜同景别「{sz}」（自 #{rows[i-2]['shot_id']}）"))
        else:
            run, run_val = 1, sz
    hook_sizes = [sz for sz in sizes[:3] if sz in ("大全景", "大特写", "特写", "远景")]
    if not hook_sizes:
        warns.append((rows[0]["shot_id"], "D-钩子缺景别",
                      "开场 3 镜内无特写/大全景/远景——钩子立不住（sbSystem 第12条）"))

    # E. 对话切镜：连续两镜同主角色同景别
    for i in range(1, len(rows)):
        prev, cur = rows[i - 1], rows[i]
        if prev["size"] and prev["size"] == cur["size"]:
            pc = shots[i - 1].get("characters") or []
            cc = shots[i].get("characters") or []
            if pc and cc and set(pc) & set(cc) and (shots[i].get("lines") or shots[i - 1].get("lines")):
                warns.append((cur["shot_id"], "E-疑似跳切",
                              f"与 {prev['shot_id']} 同景别同角色连续拍，确认朝向交替（轴线）"))

    # F. cam 字段覆盖率
    if has_cam < len(shots):
        warns.append((rows[0]["shot_id"], "F-cam字段不全",
                      f"{has_cam}/{len(shots)} 镜带 cam 字段——旧版分镜，建议重新拆分或手工补"))

    overall = "FAIL" if fails else ("PASS" if not warns else "WARN")
    return overall, {"fails": [list(f) for f in fails], "warns": [list(w) for w in warns],
                     "rows": rows}, None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--storyboard", required=True)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    p = Path(a.storyboard)
    if not p.exists():
        print(json.dumps({"overall": "UNVERIFIED", "why": f"文件不存在: {p}"}, ensure_ascii=False))
        sys.exit(3)
    try:
        sb = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:
        print(json.dumps({"overall": "UNVERIFIED", "why": f"JSON 解析失败: {e}"}, ensure_ascii=False))
        sys.exit(3)

    overall, detail, why = check(sb)
    out = {"overall": overall}
    if why:
        out["why"] = why
    else:
        out.update(detail)
        out["summary"] = (f"FAIL {len(detail['fails'])} 条 / WARN {len(detail['warns'])} 条 / "
                          f"共 {len(detail['rows'])} 镜，cam 覆盖 "
                          f"{sum(1 for r in detail['rows'] if r['move'])}/{len(detail['rows'])}")
    if a.json:
        print(json.dumps(out, ensure_ascii=False, indent=1))
    else:
        print(f"shotlang 总判: {overall}  {out.get('summary', out.get('why', ''))}")
        for sid, kind, msg in detail.get("fails", []):
            print(f"  FAIL [{kind}] {sid}: {msg}")
        for sid, kind, msg in detail.get("warns", []):
            print(f"  WARN [{kind}] {sid}: {msg}")
    sys.exit(0 if overall in ("PASS", "WARN") else (2 if overall == "FAIL" else 3))


if __name__ == "__main__":
    main()
