#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""motion_scan.py —— 运动量判据（反「图片轮播」）

═══ 为什么需要它 ═══
红果对漫剧的公开红线是定性的：「单纯 PPT 式静态图片滚动配文字」判低质不予通过。
而产线里已有一条更严的内部口径（`plugins/assemble/assemble_e1.py` L493/L496-497）：

    · 红果禁 >2s 静态，成片前必须补真实运动
    · 连续 3 秒内是否有**真实运动**（角色动作/环境运动/镜头运动）？三者全无＝图片轮播，直接否决
    · **当前 Ken Burns 只是预览替身，不计入合格**

问题：那条判据目前只是**打印在槽位表里给人看的提示**，不在装配前五道 fail-closed 门禁之列
（五道是：空槽 / 素材过短 / 派生物新鲜度 / 画风 / 口型）。而 `assemble_e1.py` 此刻
**正在被别的优化改动中** ⇒ 本模块走**外挂**：独立读成片，独立出判据，不动 assemble 一行。

═══ 怎么区分「真实运动」与「单层推拉 zoompan」═══
用**运动的空间分布**，而不是运动量本身：
  · 单层 zoompan（整画面统一缩放/平移）⇒ 帧差在**全画面近似均匀** ⇒ 网格变异系数 CV 低
  · 真实运动（角色动作 / 视差层间位移 / 粒子）⇒ 帧差**局部集中** ⇒ CV 高

⚠ **诚实边界**：这是**启发式**，不是精确的分类器。快速横摇、大幅推拉都可能被判成
"疑似 zoompan"。所以它报 **WARN 而非 FAIL**，最终以人眼为准 —— 与仓库五态铁律一致
（判不定的事不报 FAIL，但必须报出来）。

═══ 五态 ═══
  PASS      每个窗口都有合格运动，且无超阈静止
  FAIL      存在 > max_still_sec 的连续「非合格运动」，或某个 window_sec 窗口内全无合格运动
  WARN      有疑似单层推拉的段（不阻断，但**不计入合格**）
  UNVERIFIED 读不到/打不开视频 ⇒ 判不了（必须报，不得静默当通过）

用法：
    python motion_scan.py --video 成片/E1/1-1_红果规格.mp4
    python motion_scan.py --dir 成片/E1 --json
退出码：0 PASS/WARN ｜ 2 FAIL ｜ 3 UNVERIFIED
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import drama_cfg

try:
    import cv2
    import numpy as np
except Exception as e:  # pragma: no cover
    cv2 = None
    np = None
    _IMPORT_ERR = f"{type(e).__name__}: {e}"


GRID_W, GRID_H = 9, 16      # 9:16 竖屏
SAMPLE_FPS = 6.0            # 抽样帧率（够用且快）


def _grid_motion(prev_g, cur_g):
    """返回 (整体运动量, 网格变异系数)。"""
    d = cv2.absdiff(prev_g, cur_g).astype(np.float32) / 255.0
    h, w = d.shape
    mean = float(d.mean())
    if mean <= 1e-6:
        return 0.0, 0.0
    # 切成 GRID_W x GRID_H 块（用 reshape 到可整除尺寸，避免边界噪声）
    ch, cw = h // GRID_H, w // GRID_W
    if ch < 2 or cw < 2:
        return mean, 0.0
    blocks = d[:ch * GRID_H, :cw * GRID_W].reshape(GRID_H, ch, GRID_W, cw)
    cell = blocks.mean(axis=(1, 3))
    sd = float(cell.std())
    cv = sd / float(cell.mean()) if cell.mean() > 1e-6 else 0.0
    return mean, cv


def scan(video: Path, max_still: float, window: float,
         still_thr: float, cv_thr: float):
    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        return {"verdict": "UNVERIFIED", "rc": 3,
                "reason": f"打不开视频：{video.name}"}
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    step = max(1, int(round(fps / SAMPLE_FPS)))

    prev = None
    samples = []          # (t_sec, mean, cv)
    idx = 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        if idx % step == 0:
            g = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            g = cv2.resize(g, (144, 256), interpolation=cv2.INTER_AREA)
            if prev is not None:
                m, c = _grid_motion(prev, g)
                samples.append((idx / fps, m, c))
            prev = g
        idx += 1
    cap.release()

    if len(samples) < 2:
        return {"verdict": "UNVERIFIED", "rc": 3,
                "reason": f"可抽样帧不足（{len(samples)}），无法判定"}

    # 逐样本定性：STILL(静止) / ZOOMPAN_SUSPECT(均匀位移，疑似单层推拉) / MOTION(合格)
    qual = []
    for t, m, c in samples:
        if m < still_thr:
            qual.append((t, "STILL", m, c))
        elif c < cv_thr:
            qual.append((t, "ZOOMPAN_SUSPECT", m, c))
        else:
            qual.append((t, "MOTION", m, c))

    # ① 最长连续「非合格运动」时长
    worst = 0.0
    cur_start = None
    runs = []
    for i, (t, k, m, c) in enumerate(qual):
        if k != "MOTION":
            if cur_start is None:
                cur_start = t
        else:
            if cur_start is not None:
                runs.append((cur_start, t))
                cur_start = None
    if cur_start is not None:
        runs.append((cur_start, qual[-1][0]))
    for a, b in runs:
        worst = max(worst, b - a)

    # ② 任意 window 内是否全无合格运动
    bad_windows = []
    for i, (t, k, m, c) in enumerate(qual):
        win = [q for q in qual if t <= q[0] < t + window]
        if len(win) >= 2 and all(q[1] != "MOTION" for q in win):
            bad_windows.append(round(t, 2))

    n_suspect = sum(1 for q in qual if q[1] == "ZOOMPAN_SUSPECT")
    n_still = sum(1 for q in qual if q[1] == "STILL")

    fail = (worst > max_still) or bool(bad_windows)
    verdict = "FAIL" if fail else ("WARN" if n_suspect else "PASS")
    return {
        "video": video.name,
        "verdict": verdict,
        "rc": 2 if fail else 0,
        "duration_sec": round(qual[-1][0], 2),
        "samples": len(qual),
        "longest_nonmotion_sec": round(worst, 2),
        "max_still_sec": max_still,
        "bad_windows": bad_windows[:12],
        "still_samples": n_still,
        "zoompan_suspect_samples": n_suspect,
        "reason": ("连续非合格运动 %.2fs > %.2fs" % (worst, max_still)) if worst > max_still
                  else (f"{len(bad_windows)} 个 {window}s 窗口内全无合格运动" if bad_windows else ""),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="运动量判据（反图片轮播）")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--video", help="单个视频")
    g.add_argument("--dir", help="目录下所有 mp4")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    if cv2 is None:
        print(f"UNVERIFIED：缺少 cv2/numpy（{_IMPORT_ERR}）。"
              f"请用 capability.py run motion-scan 走 PYTHON_QC 解释器。")
        return 3

    max_still = float(drama_cfg.get("max_still_sec"))
    window = float(drama_cfg.get("window_sec"))
    still_thr = float(drama_cfg.get("still_motion_thr"))
    cv_thr = float(drama_cfg.get("cv_zoompan_thr"))

    vids = []
    if a.video:
        vids = [Path(a.video)]
    else:
        vids = sorted(Path(a.dir).glob("*.mp4"))
    if not vids:
        print("UNVERIFIED：没有找到视频")
        return 3

    results = [scan(v, max_still, window, still_thr, cv_thr) for v in vids]
    if a.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        print("== 运动量判据（反图片轮播）==")
        print(f"  阈值：连续静止 ≤ {max_still}s ｜ 窗口 {window}s ｜ "
              f"静止线 {still_thr} ｜ zoompan 疑似线 CV<{cv_thr}")
        for r in results:
            if r["verdict"] == "UNVERIFIED":
                print(f"  ⚠ {r['video']}：UNVERIFIED — {r['reason']}")
                continue
            flag = {"PASS": "✓", "WARN": "⚠", "FAIL": "✗"}[r["verdict"]]
            print(f"  {flag} {r['video']}：{r['verdict']} ｜ "
                  f"最长非合格 {r['longest_nonmotion_sec']}s ｜ "
                  f"静止样本 {r['still_samples']} ｜ 疑似推拉 {r['zoompan_suspect_samples']}"
                  + (f" ｜ {r['reason']}" if r["reason"] else ""))

    rc = 0
    for r in results:
        rc = max(rc, r["rc"] if r["verdict"] != "UNVERIFIED" else 3)
    return rc


if __name__ == "__main__":
    sys.exit(main())
