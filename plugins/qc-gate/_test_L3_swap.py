#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""L3 判据破坏性测试：人造「换脸」必须被判 FAIL（否则就是漏放）。

做法：拿一个真人段（1-2b，顾长守）做基底，把中间 40 帧整体替换成**另一个角色的
参考图**（钱总）→ 制造一段「明明白白换了个人」的区间，然后跑 check_shot(char=顾长守)。

预期：
  · 换入的帧会让 sim_to_char 掉、top_other(钱总) 抬 → 走硬 FAIL 分支；
  · 至少不能出现「WARN/PASS」这种放过。

用法：CV_PY _test_L3_swap.py
"""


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
import os
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
PROJ = Path(_proj_mod().PROJ.as_posix())
sys.path.insert(0, str(HERE))

SRC = PROJ / "成片" / "E1" / "1-2b_红果规格.mp4"
OTHER_REF = PROJ / "角色库" / "钱总" / "参考图" / "00-定妆照.png"
OUT = HERE / "_keep" / "_test_L3_swap.mp4"
SWAP = (40, 80)

PY = _proj_mod().LATENTSYNC_ROOT.as_posix() + r"/.venv/Scripts/python.exe"


def imread_u(p):
    return cv2.imdecode(np.fromfile(str(p), dtype=np.uint8), cv2.IMREAD_COLOR)


def build():
    ref = imread_u(OTHER_REF)
    if ref is None:
        raise SystemExit(f"读不到参考图：{OTHER_REF}")
    cap = cv2.VideoCapture(str(SRC))
    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    ref = cv2.resize(ref, (w, h))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    vw = cv2.VideoWriter(str(OUT), cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))
    i, n = 0, 0
    while True:
        ok, f = cap.read()
        if not ok:
            break
        if SWAP[0] <= i < SWAP[1]:
            f = ref.copy()
        vw.write(f)
        i += 1
        n += 1
    cap.release()
    vw.release()
    print(f"✓ 合成 {OUT.name}：{n} 帧，其中 f{SWAP[0]}-f{SWAP[1]-1} 换成「钱总」参考图")
    return OUT


def main():
    v = build()
    cmd = [PY, str(HERE / "gate_identity.py"), "--video", str(v), "--char", "顾长守"]
    p = subprocess.run(cmd, cwd=str(HERE), capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    lines = [l for l in (p.stdout or "").splitlines()
             if not any(k in l for k in ("Applied providers", "find model", "set det-size", "model ignore"))]
    print("\n".join(lines))
    print(f"\nrc={p.returncode}（期望 2 = 判 FAIL）")
    if "FAIL" in (p.stdout or ""):
        print("✓ 破坏性测试通过：人造换脸被判 FAIL")
        return 0
    print("✗ 破坏性测试**失败**：人造换脸没有被判 FAIL（漏放！）")
    return 1


if __name__ == "__main__":
    sys.exit(main())
