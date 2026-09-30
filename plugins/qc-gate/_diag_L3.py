#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""L3_identity intra_min 诊断：查段内不一致到底出在哪一帧。

假设：Ref2VA 出片的**第 0 帧常是参考图本身**（见 _style_baseline.json 对 1-9b 的注记），
而 gate_identity.sample_frames 用 np.linspace(0, total-1, 12) **把第 0 帧也抽进来** →
「参考图(插画) vs 生成帧」的嵌入距离会被计入 intra_min，把正常段压到阈值以下。

验证：逐帧打印 intra（该帧到段内中位嵌入的余弦）+ 与参考图的余弦，
并与一个 PASS 段（1-2b）对照。

用 CV_PY 跑（<SOFT>/LatentSync/.venv/Scripts/python.exe，带 insightface/cv2）。
"""
import sys
from pathlib import Path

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

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import gate_identity as gi  # noqa: E402

EP = Path(_proj_mod().PROJ.as_posix()) / "成片" / "E1"
# ⚠ 原为 `HERE.parents[2] / "角色库"` —— 一条**硬位置假设**（能力仓库迁出后
#   parents[2] 不再是项目根，会静默指错）。改用 proj.py；默认取 cast.json 的默认人类角色。
_refs = _proj_mod().cast_refs(_proj_mod().cast_default("human"))
REF = _refs[0] if _refs else Path(_proj_mod().PROJ.as_posix()) / "角色库" / "_缺_cast.json_"
N = 12


def cos(a, b):
    return float(np.dot(a, b))


def analyze(seg: str, char: str = None):
    char = char or _proj_mod().cast_default("human")
    path = EP / f"{seg}_红果规格.mp4"
    if not path.exists():
        print(f"⚠ 缺 {path.name}")
        return
    frames = gi.sample_frames(str(path), N)
    idxs, embs = [], []
    for i, f in frames:
        e = gi.emb_of(f)
        if e is not None:
            idxs.append(i)
            embs.append(e)
    if not embs:
        print(f"■ {seg}  无脸")
        return
    E = np.stack(embs)
    med = E / np.linalg.norm(E, axis=1, keepdims=True)
    med = np.median(med, axis=0)
    med = med / np.linalg.norm(med)
    intra = [cos(e, med) for e in E]

    ref_e = None
    if REF.exists():
        import cv2
        # 中文路径不能用 cv2.imread（静默返回 None）→ np.fromfile + imdecode
        raw = np.fromfile(str(REF), dtype=np.uint8)
        img = cv2.imdecode(raw, cv2.IMREAD_COLOR)
        ref_e = gi.emb_of(img) if img is not None else None
        if ref_e is None:
            print(f"⚠ 参考图未检出人脸：{REF}")

    print(f"\n■ {seg}  抽到 {len(embs)}/{len(frames)} 帧有脸   intra_t=0.85")
    print(f"  {'帧号':>5s} {'intra':>7s} {'vs参考图':>9s}")
    for i, e, v in sorted(zip(idxs, embs, intra), key=lambda t: t[2]):
        rs = f"{cos(e, ref_e):9.3f}" if ref_e is not None else "        -"
        flag = "  ← 最低" if v == min(intra) else ("  ← 第0帧(参考图位置)" if i == 0 else "")
        print(f"  {i:5d} {v:7.3f} {rs}{flag}")
    print(f"  intra_min={min(intra):.3f}  intra_mean={float(np.mean(intra)):.3f}")
    if ref_e is not None:
        print(f"  ★ 参考图 vs 段内中位 = {cos(ref_e, med):.3f}")


if __name__ == "__main__":
    for seg in (sys.argv[1:] or ["1-4A", "1-2b"]):
        analyze(seg)
