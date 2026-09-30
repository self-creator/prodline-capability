# -*- coding: utf-8 -*-
"""哨兵：等 1-6b 重出片落地 → 自动做「乱码文字扫描 + 抽帧 + 规格核对」供人工判断。

判据不靠"文件存在"（旧版同名文件还在），而靠 mtime 晚于基准文件 _regen_marker.tmp。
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
import subprocess
import sys
import time
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(_proj_mod().PROJ.as_posix())
E1 = ROOT / "成片/E1"
PROD = ROOT / "产线"
DIAG = E1 / "_lipsync_probe/_diag"
CHK = E1 / "_stylecheck"
FF = _proj_mod().SOFT.as_posix() + r"/ffmpeg/ffmpeg.exe"
MARK = PROD / "_regen_marker.tmp"
WATCH = E1 / "1-6b_红果规格.mp4"
BAND = (1400, 1640)


def out(s):
    print(s, flush=True)


def probe(p):
    r = subprocess.run([FF, "-hide_banner", "-i", str(p)], capture_output=True,
                       text=True, encoding="utf-8", errors="replace")
    dur = ""
    wh = ""
    for line in (r.stderr or "").splitlines():
        if "Duration:" in line:
            dur = line.split("Duration:")[1].split(",")[0].strip()
        if "Video:" in line:
            wh = line.strip()[:110]
    return dur, wh


def text_scan(p):
    cap = cv2.VideoCapture(str(p))
    n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    s = []
    for _ in range(n):
        ok, f = cap.read()
        if not ok:
            break
        g = cv2.cvtColor(f[BAND[0]:BAND[1], :], cv2.COLOR_BGR2GRAY)
        s.append(float(np.percentile(np.abs(cv2.Laplacian(g, cv2.CV_32F)), 99.5)))
    cap.release()
    a = np.array(s)
    med = float(np.median(a))
    thr = med * 1.6
    hot = np.where(a > thr)[0]
    segs = []
    for i in hot:
        if segs and i - segs[-1][1] <= 3:
            segs[-1][1] = i
        else:
            segs.append([i, i])
    return n, med, thr, segs


def main():
    out(f"[哨兵] 等待 {WATCH.name} 重出（基准 {time.strftime('%H:%M:%S') if False else ''}）…")
    t0 = time.time()
    while True:
        if WATCH.exists() and WATCH.stat().st_mtime > MARK.stat().st_mtime:
            break
        if time.time() - t0 > 6 * 3600:
            out("[哨兵] 超 6h 未见新片，退出")
            return 1
        time.sleep(60)

    time.sleep(5)  # 等文件句柄写完
    d, wh = probe(WATCH)
    out(f"\n[哨兵] 1-6b 新片落地  时长 {d}  {wh}")
    n, med, thr, segs = text_scan(WATCH)
    out(f"[哨兵] 乱码文字扫描：{n} 帧  中位 {med:.1f}  阈值 {thr:.1f}")
    out("[哨兵] 高风险帧段：" + ("无 ✅" if not segs else
        "  ".join(f"{a}-{b}" for a, b in segs)))

    CHK.mkdir(parents=True, exist_ok=True)
    total = 0.0
    try:
        h, m, sec = d.split(":")
        total = int(h) * 3600 + int(m) * 60 + float(sec)
    except Exception:
        total = 5.0
    for tag, sec in (("f0", 0.0), ("f8", 0.26), ("f20", 0.63),
                     ("mid", total / 2), ("tail", max(0.0, total - 0.3))):
        subprocess.run([FF, "-y", "-hide_banner", "-loglevel", "error",
                        "-ss", f"{sec:.3f}", "-i", str(WATCH),
                        "-frames:v", "1", "-vf", "scale=300:533",
                        str(CHK / f"NEW_1-6b_{tag}.png")], capture_output=True)
    out(f"[哨兵] 抽帧写入 {CHK} （NEW_1-6b_*.png）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
