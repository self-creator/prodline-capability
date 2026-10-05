# -*- coding: utf-8 -*-
"""synth_rigid.py 纯函数单测（零网络、零 GPU）。

只验算法正确性——不再重演 EP01 踩过的两个坑：
  · speed_factor 必须 >1 才提速变短（方向）；
  · 镜级倍率必须是 total/avail（不是 avail/total，越压越慢）。
以及时间轴锚定（跨镜零重叠）与终验（重叠/溢出检测）。
"""
import os
import sys
import json
from collections import OrderedDict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import synth_rigid as S


def _mk_plan(speeds_durs, base_speed=1.0):
    """构造 plan（带 measured duration），speed 初始=base_speed。"""
    plan = []
    for i, (sid, dur) in enumerate(speeds_durs):
        plan.append({"index": i, "who": "r", "text": "x", "shot": sid,
                     "shot_start": 0.0, "shot_end": 5.17,
                     "base_speed": base_speed, "speed": base_speed,
                     "start": 0.0, "end": 0.0, "duration": dur,
                     "file": "line_%02d.wav" % i, "compressed": False})
    return plan


def test_mult_direction():
    """镜级倍率 total/avail：超窗时 speed 必须 >1（提速变短）。"""
    win = OrderedDict([("1", (0.0, 5.17, 5.17))])
    # 两句各 3.5s + intra_gap 0.2 → total 7.2 > avail(5.17-0.30-0.05=4.82) → 必须提速
    plan = _mk_plan([("1", 3.5), ("1", 3.5)])
    re_synth = S.compress_shot([0, 1], plan, win, 0.30, 0.20, 4.85, 3.0, 3.5)
    # 断言：被要求重合成的句，其新 speed 必须 > 原 base_speed（提速，不是减速）
    assert plan[0]["speed"] > 1.0, "倍率方向错：超窗却没提速 (speed=%.2f)" % plan[0]["speed"]
    assert plan[0]["speed"] == plan[1]["speed"]
    # mult = total/avail = 7.2/4.82 ≈ 1.494，封顶 3.0 不触顶
    assert abs(plan[0]["speed"] - (7.2 / 4.82)) < 0.01, "mult 应为 total/avail，实得 %.3f" % plan[0]["speed"]
    print("[OK] test_mult_direction：提速方向 + total/avail 正确 (mult=%.3f)" % plan[0]["speed"])


def test_no_compress_when_fits():
    """镜内不超窗 → 不提速（speed 保持 base_speed）。"""
    win = OrderedDict([("1", (0.0, 5.17, 5.17))])
    plan = _mk_plan([("1", 1.0), ("1", 1.0)])  # total 2.2 < 4.82
    S.compress_shot([0, 1], plan, win, 0.30, 0.20, 4.85, 3.0, 3.5)
    assert plan[0]["speed"] == 1.0, "不超窗不应提速"
    print("[OK] test_no_compress_when_fits")


def test_iter_fallback_caps():
    """单句超 max_line_sec → 迭代提速直到触 speed_hard 封顶（不无限提速）。"""
    win = OrderedDict([("1", (0.0, 5.17, 5.17))])
    plan = _mk_plan([("1", 6.0)])  # 一句 6s > max_line_sec 4.85
    re_synth = S.compress_shot([0], plan, win, 0.30, 0.20, 4.85, 3.0, 3.5)
    # 迭代后 speed 应触封顶 3.5（因为 6s 即使 *1.1 多轮也压不进 4.85，最终被 min(3.5,...) 截断）
    assert plan[0]["speed"] <= 3.5 + 1e-9, "迭代提速应封顶在 speed_hard"
    assert plan[0]["speed"] > 1.0, "长句必须提速"
    print("[OK] test_iter_fallback_caps：迭代提速触封顶 %.2f" % plan[0]["speed"])


def test_timeline_anchor_no_overlap():
    """跨镜零重叠：下一镜首句起点 >= 上一镜末句 end + shot_gap。"""
    win = OrderedDict([("1", (0.0, 5.17, 5.17)), ("2", (5.17, 10.34, 5.17))])
    plan = _mk_plan([("1", 2.0), ("1", 2.0), ("2", 1.0)])
    S.build_timeline(plan, win, 0.30, 0.20, 0.12)
    # 镜1首句锚到 0+0.30=0.30；镜2首句锚到 5.17+0.30=5.47，且 >= 镜1末句end+0.12
    assert abs(plan[0]["start"] - 0.30) < 1e-6, "镜1首句应锚到 shot_start+lead_in"
    assert plan[2]["shot"] == "2"
    assert plan[2]["start"] >= plan[1]["end"] + 0.12 - 1e-6, "跨镜必须零重叠"
    print("[OK] test_timeline_anchor_no_overlap：跨镜零重叠 (镜2起 %.2f >= 镜1末 %.2f)"
          % (plan[2]["start"], plan[1]["end"]))


def test_verify_detects_overlap():
    """终验能抓出跨句重叠（硬伤）。"""
    win = OrderedDict([("1", (0.0, 5.17, 5.17))])
    plan = _mk_plan([("1", 2.0), ("1", 2.0)])
    # 手动制造重叠：第二句起点早于第一句 end
    plan[0]["end"] = 3.0
    plan[1]["start"] = 2.5  # 重叠
    stat = S.verify(plan, win, 0.35, 1.30)
    assert stat["overlaps"] >= 1, "应检出跨句重叠"
    print("[OK] test_verify_detects_overlap：检出重叠 %d" % stat["overlaps"])


if __name__ == "__main__":
    tests = [test_mult_direction, test_no_compress_when_fits, test_iter_fallback_caps,
             test_timeline_anchor_no_overlap, test_verify_detects_overlap]
    fails = 0
    for t in tests:
        try:
            t()
        except AssertionError as e:
            fails += 1
            print("[FAIL] %s: %s" % (t.__name__, e))
    print("\n%d/%d 通过" % (len(tests) - fails, len(tests)))
    sys.exit(1 if fails else 0)
