# -*- coding: utf-8 -*-
"""在 raw（360x640）上扫"乱码文字带"的高频能量，定位乱码帧。

沿用 `_text_detect.py` 的判据（AI 幻觉字符 = 高对比硬边小图形 →
带内 Laplacian 99.5 分位显著抬升），但：
  1. 直接吃 raw（24fps / 360x640），避免红果规格(30fps)帧号换算
  2. 波段按比例重算：红果规格 1080x1920 的 1400–1640（胸口）→ 640 高的 467–547
用法：python _scan_band.py <video> [y0 y1]
"""
import sys
import cv2
import numpy as np

v = sys.argv[1]
y0 = int(sys.argv[2]) if len(sys.argv) > 2 else 420
y1 = int(sys.argv[3]) if len(sys.argv) > 3 else 580

cap = cv2.VideoCapture(v)
n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
scores = []
while True:
    ok, f = cap.read()
    if not ok:
        break
    g = cv2.cvtColor(f[y0:y1, :], cv2.COLOR_BGR2GRAY)
    scores.append(float(np.percentile(np.abs(cv2.Laplacian(g, cv2.CV_32F)), 99.5)))
cap.release()

s = np.array(scores)
med = float(np.median(s))
thr = med * 1.6
hot = np.where(s > thr)[0]
segs = []
for i in hot:
    if segs and i - segs[-1][1] <= 3:
        segs[-1][1] = i
    else:
        segs.append([i, i])

print(f"■ {v.split('/')[-1]}  {n}帧 @{fps:.0f}fps  带 y={y0}-{y1}")
print(f"  中位 {med:.1f}   阈值 {thr:.1f}   超阈帧 {len(hot)}")
print("  高风险帧段: " + ("无" if not segs else
      "  ".join(f"f{a}-{b}({b-a+1}帧, {a/fps:.2f}-{b/fps:.2f}s)" for a, b in segs)))
top = np.argsort(s)[::-1][:12]
print("  Top12 单帧: " + "  ".join(f"f{i}({s[i]:.0f})" for i in sorted(top)))
