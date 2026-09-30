#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""gate_appearance.py —— 阶段 7/8 附加：角色**外观锚点漂移**门禁（眼部遮挡类）

═══ 为什么需要它（2026-09-29 实测事故） ═══
E1 段 `1-4A` 的顾长守**全段 5.17s 戴黑色墨镜**，而角色卡锚点是
「白色卷袖汗衫＋深蓝色布围裙＋白毛巾搭肩＋**浓白眉毛**」，参考图 `01-正面特写.png`
与三版 prompt 均无墨镜 → 是 H3 生成端的**幻觉配件**。
但该段的 `_qc` 报告 **L1/L2/L3/L4/L5 全 PASS** —— 因为现有五关里没有一关在看"配件"：
  · `L3_identity` 用 ArcFace 算的是「**这张脸是不是顾长守**」。墨镜只遮眼球，
    不改变脸型/眉骨/鼻型/下颌等几何 → 身份嵌入几乎不受影响 → **结构性抓不到**；
  · `L4` 只看嘴部口型；`L5` 只找乱码文字。
→ 「锚点外配件」（墨镜 / 眼罩 / 口罩 / 遮眼刘海）在现有门禁里是**全盲区**。

═══ 判据（本文件只解决"眼部遮挡"这一类，边界见下）═══
正常眼睛 = 左右**两个分离的深色小块**（瞳孔/虹膜）+ 大片亮眼白
戴墨镜   = 横跨双眼的**一条连续深色带**
→ 在「眼睛水平条带」内按**局部相对暗阈值**（V < 本带中位数×0.62 —— 抗光照）
  统计暗像素占比 `eye_dark`。

标定值（E1 实测，每段抽 7 帧取中位数）：
    1-4A(墨镜) **0.408** | 1-2b 0.203 | 1-5b 0.107 | 1-6b 0.193 | 1-9b 0.109
    1-3 0.143 | 1-5a 0.137 | 1-6a 0.202 | 1-9a 0.148
  注意 1-5b 是**暗态镜**（顾长守处在暗光里）却只有 0.107 —— 证明"相对阈值"确已抵消光照。
  → 分离带 [0.257, 0.366]，阈值 **0.30** 落在中段。

═══ 能力边界（必须如实写进报告，不让门禁显得"没检出问题"）═══
  · **只覆盖眼部遮挡**。帽子 / 围巾 / 服装配色变化 / 发型长度 等漂移**不在本判据范围**；
    其中"服装/发型"应走 `gate_refset.py` 的整体嵌入一致性，"兽角形态"走 `gate_beast.py`。
  · 阈值由**单个**墨镜样本标定（E1 目前仅此 1 例）→ 因此**只报 WARN、不报 FAIL**，
    进 `_qc_todo.md` 待人工过目，由人决定是否重出（遵守项目铁律「判不定的事不报 FAIL」）。
  · 人脸过小（脸框 < MIN_FACE_PX）或未检出人脸 → **SKIP 并显式记录**（不静默通过）。
  · 侧脸/大幅低头会让 5 点关键点漂移 → 可能误报，故不给 FAIL。

用法：
    P=_proj_mod().LATENTSYNC_ROOT.as_posix() + r"/.venv/Scripts/python.exe"
    "$P" gate_appearance.py --shot 1-4A
    "$P" gate_appearance.py --shots 1-2b,1-4A,1-9b
    "$P" gate_appearance.py --ep 1                # 扫全片所有正式段
    "$P" gate_appearance.py --ep 1 --strict       # WARN 也返回 rc=2
    "$P" gate_appearance.py --shot 1-4A --debug   # 打印逐帧指标 + 落盘 ROI 举证图

退出码：0 = 无 WARN（默认）｜1 = 用法/文件错误｜2 = 有 WARN，或 --strict 下有任何非 PASS
产物：<_qc>/<段>_appearance.json（+ --debug 时 <段>_appearance_roi.png 举证图）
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
import argparse
import json
import os
import re
import sys
from pathlib import Path

import numpy as np
import cv2

HERE = Path(__file__).resolve().parent
PROJ = Path(_proj_mod().PROJ.as_posix())

TH = {
    # 眼部条带"相对暗像素"占比：中位数 ≥ 此值 → 疑似眼部遮挡
    # 实测分离带 [0.257(正常最大), 0.366(墨镜最小)]，取中段
    "eye_dark_warn": 0.30,
    # 脸框像素面积下限：低于此值眼部条带太小、统计不可靠 → SKIP（不是 PASS）
    "min_face_px": 30000,
    "n_frames": 7,
}

# ⚠ 后缀必须同时吃**大写**：1-4A / 1-4B 是实测踩到的漏扫坑 —— 只写 [a-z] 会把这两个
#   正式段静默漏掉，而报告照出 "WARN 0" 的**假绿**（比漏检更危险）。
#   仍只允许**单个字母**后缀 → `1-4cond`（4 字母实验版）自然排除，符合预期。
VID_RE = re.compile(r"^(?P<seg>\d+-\d+[A-Za-z]?)_(?P<var>红果规格|raw|无原声)\.mp4$")


def _rp(p: str) -> Path:
    """路径解析：先按 cwd，再按项目根（修"从 产线/ 跑相对路径落到项目外"的老坑）。"""
    q = Path(p)
    if q.is_absolute():
        return q
    if q.exists():
        return q
    return PROJ / p


def _app():
    """复用 gate_identity 的 insightface 实例（detection 模块自带 5 点 kps，够用）。

    注意 insightface 的 FaceAnalysis 只加载 detection 时，`face.kps` 由 SCRFD 原生输出
    （左眼/右眼/鼻尖/左嘴角/右嘴角），无需再加载 landmark 子模型。
    """
    sys.path.insert(0, str(HERE))
    import gate_identity as gi
    return gi


def band_stats(im, x0, y0, x1, y1):
    H, W = im.shape[:2]
    x0, y0 = max(0, int(x0)), max(0, int(y0))
    x1, y1 = min(W, int(x1)), min(H, int(y1))
    if (x1 - x0) < 4 or (y1 - y0) < 3:
        return None
    r = im[y0:y1, x0:x1]
    V = cv2.cvtColor(r, cv2.COLOR_BGR2HSV)[:, :, 2].astype(np.float32) / 255.0
    thr = float(np.median(V)) * 0.62              # 局部相对暗阈值（抗光照）
    dark = V < thr
    col = dark.mean(axis=0)                       # 每列的暗像素占比
    return {
        "mean": round(float(V.mean()), 4),
        "std": round(float(V.std()), 4),
        "dark": round(float(dark.mean()), 4),                       # 主判据 eye_dark
        "darkcol": round(float((col > 0.55).mean()), 4),            # 佐证：整列偏暗的列占比
        "roi": (x0, y0, x1, y1),
    }


def eye_metrics(im, face):
    """取「眼睛水平条带」（宽 1.9 眼距 / 高 0.62 眼距，中心＝双眼中点）。"""
    kps = face.kps
    le, re = np.array(kps[0], float), np.array(kps[1], float)
    ed = float(np.linalg.norm(le - re))
    if ed < 3:
        return None
    cx, cy = (le + re) / 2
    st = band_stats(im, cx - ed * 0.95, cy - ed * 0.31, cx + ed * 0.95, cy + ed * 0.31)
    if st:
        b = face.bbox
        st["face_px"] = int((b[2] - b[0]) * (b[3] - b[1]))
    return st


def scan_shot(path: Path, n_frames=None, want_roi_png=False):
    gi = _app()
    n_frames = n_frames or TH["n_frames"]
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        return {"status": "UNVERIFIED", "reasons": [f"无法打开视频：{path.name}"]}
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    rows, rois, first_im = [], [], None
    for i in range(n_frames):
        k = (i + 1) / (n_frames + 1)
        cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, int(total * k)))
        ok, im = cap.read()
        if not ok:
            continue
        fs = gi.app().get(im)
        if not fs:
            continue
        f = max(fs, key=lambda x: (x.bbox[2] - x.bbox[0]) * (x.bbox[3] - x.bbox[1]))
        m = eye_metrics(im, f)
        if m:
            rows.append(m)
            if want_roi_png and first_im is None:
                first_im = im.copy()
                rois.append(m["roi"])
        elif want_roi_png and first_im is None:
            first_im = im.copy()
    cap.release()

    if not rows:
        return {"status": "SKIP", "reasons": ["全片未检出人脸"],
                "note": "空镜/纯景物镜，外观锚点判据不适用"}

    face_px = int(np.median([r["face_px"] for r in rows]))
    eye_dark = float(np.median([r["dark"] for r in rows]))
    darkcol = float(np.median([r["darkcol"] for r in rows]))
    r = {
        "n_frames_used": len(rows),
        "face_px_median": face_px,
        "eye_dark_median": round(eye_dark, 4),
        "eye_dark_all": [r["dark"] for r in rows],
        "darkcol_median": round(darkcol, 4),
        "eye_std_median": round(float(np.median([r["std"] for r in rows])), 4),
        "threshold": TH["eye_dark_warn"],
    }

    if face_px < TH["min_face_px"]:
        r["status"] = "SKIP"
        r["reasons"] = [
            f"人脸过小（脸框中位 {face_px} px < {TH['min_face_px']}）→ "
            f"眼部条带统计不可靠，**本段未做外观锚点判定**（非通过）"
        ]
        return r

    hit = eye_dark >= TH["eye_dark_warn"]
    r["status"] = "WARN" if hit else "PASS"
    if hit:
        strong = darkcol > 0.10
        r["reasons"] = [
            f"**疑似眼部遮挡物**：眼睛水平条带内「相对暗像素」占比中位 {eye_dark:.3f} "
            f"≥ 阈值 {TH['eye_dark_warn']}（`darkcol` {darkcol:.3f}"
            + ("，佐证：整列偏暗的列占比也超 0.10，更像**连续深色带**而非两个瞳孔）"
               if strong else "）")
            + "。请抽帧人眼确认是否出现墨镜/眼罩/遮眼刘海等**锚点外配件**。"
        ]
        r["hint"] = ("已实测样本：顾长守 1-4A(戴墨镜)=0.408；"
                     "正常段 0.107–0.203；暗态镜 1-5b=0.107")
    else:
        r["reasons"] = [f"眼部条带相对暗占比 {eye_dark:.3f} < {TH['eye_dark_warn']}（正常区间）"]

    if want_roi_png and first_im is not None and rois:
        x0, y0, x1, y1 = rois[0]
        vis = first_im.copy()
        cv2.rectangle(vis, (x0, y0), (x1, y1), (0, 0, 255), 4)
        r["_roi_png"] = vis
    return r


def resolve_shots(args):
    """返回 [(seg, Path)]。--shot/--shots 直给；--ep 扫成片目录。"""
    if args.shot or args.shots:
        names = [s.strip() for s in ((args.shots or args.shot).split(",")) if s.strip()]
        out = []
        for nm in names:
            found = None
            for d in (HERE / "_shots", PROJ / "成片" / f"E{args.ep}",
                      PROJ / "成片", Path.cwd()):
                for cand in (d / f"{nm}_红果规格.mp4", d / f"{nm}.mp4"):
                    if cand.exists():
                        found = cand
                        break
                if found:
                    break
            out.append((nm, found))
        return out
    d = PROJ / "成片" / f"E{args.ep}"
    if not d.exists():
        return []
    best = {}
    pri = {"红果规格": 0, "raw": 1, "无原声": 2}
    for f in sorted(d.glob("*.mp4")):
        m = VID_RE.match(f.name)
        if not m:
            continue
        seg, var = m.group("seg"), m.group("var")
        if seg not in best or pri[var] < pri[best[seg][0]]:
            best[seg] = (var, f)
    return [(s, v[1]) for s, v in best.items()]


def main():
    ap = argparse.ArgumentParser(description="角色外观锚点漂移门禁（眼部遮挡类）")
    ap.add_argument("--shot")
    ap.add_argument("--shots")
    ap.add_argument("--ep", type=int, default=1)
    ap.add_argument("--json-dir", default=None)
    ap.add_argument("--strict", action="store_true", help="有 WARN 也返回 rc=2")
    ap.add_argument("--debug", action="store_true", help="落盘 ROI 举证图")
    a = ap.parse_args()

    targets = resolve_shots(a)
    if not targets:
        print("✗ 未找到目标段；请给 --shot/--shots，或确认 成片/E<ep>/ 存在")
        return 1

    out_dir = _rp(a.json_dir) if a.json_dir else (PROJ / "成片" / f"E{a.ep}" / "_qc")
    out_dir.mkdir(parents=True, exist_ok=True)

    # ---------- 漏扫自检（盲区显式化）----------
    # 目录里存在的成片段 vs 本次真正扫到的段；差集必须打出来。
    # 由来：1-4A/1-4B 曾因 [a-z] 不匹配大写被静默漏扫，报告出假绿。
    d_ep = PROJ / "成片" / f"E{a.ep}"
    on_disk = {f.name[: -len("_红果规格.mp4")] for f in d_ep.glob("*_红果规格.mp4")} if d_ep.exists() else set()
    scanned = {seg for seg, _ in targets}
    missed = sorted(on_disk - scanned)

    print(f"═══ 角色外观锚点漂移门禁（眼部遮挡类）· E{a.ep} ═══")
    print(f"判据：眼睛水平条带内「相对暗像素」占比中位 ≥ {TH['eye_dark_warn']} → 疑似墨镜类配件")
    print(f"边界：仅眼部遮挡；帽/围巾/服装/发型不在本判据；脸框 < {TH['min_face_px']} px 视为判不定(SKIP)")
    print()

    summary, nw, ns, unv = [], 0, 0, 0
    for seg, path in targets:
        if path is None or not Path(path).exists():
            st = {"status": "UNVERIFIED", "reasons": ["成片段缺失"]}
            print(f"  {seg:<7} UNVERIFIED  成片段缺失")
            unv += 1
        else:
            st = scan_shot(Path(path), want_roi_png=a.debug)
            tag = st["status"]
            extra = ""
            if tag == "PASS":
                extra = f"eye_dark={st.get('eye_dark_median')}"
            elif tag == "WARN":
                extra = f"eye_dark={st.get('eye_dark_median')}  {st['reasons'][0][:70]}…"
                nw += 1
            elif tag == "SKIP":
                extra = st["reasons"][0][:60]
                ns += 1
            else:
                unv += 1
            print(f"  {seg:<7} {tag:<11} {extra}")
            if a.debug and st.get("_roi_png") is not None:
                # ⚠ cv2.imwrite 对**中文路径**在 Windows 上会静默失败（返回 False 不抛错）
                #   → 统一走 imencode + tofile（同 gate_identity.imread_u 的绕行思路）
                ok, buf = cv2.imencode(".png", st.pop("_roi_png"))
                if ok:
                    buf.tofile(str(out_dir / f"{seg}_appearance_roi.png"))
        st.pop("_roi_png", None)
        st["shot"] = seg
        summary.append(st)
        (out_dir / f"{seg}_appearance.json").write_text(
            json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")

    print()
    print(f"汇总：WARN {nw} ｜ SKIP {ns}（判不定，已显式记录）｜ UNVERIFIED {unv} ｜ "
          f"共 {len(targets)} 段")
    if missed:
        print(f"⚠ **漏扫自检**：成片目录里还有 {len(missed)} 个「*_红果规格.mp4」未被本次扫描 → "
              f"{missed}")
        print("   若其中有正式段（而非 1-4cond 这类实验版），说明段名匹配规则漏了它，"
              "此时『WARN 0』是**假绿**，不可当作通过。")
    else:
        print("✓ 漏扫自检：成片目录里的所有「*_红果规格.mp4」都已进入本次扫描")
    print(f"报告目录：{out_dir}")
    if nw:
        print("⚠ 有 WARN：请抽帧人眼确认；确认是锚点外配件 → 重出该段（本判据不给 FAIL，"
              "因阈值由单个样本标定）")

    # rc 契约（与项目既有语义一致：新增判据**不得**默认改变调用方的"合格/不合格"判断）：
    #   0 = 无 WARN
    #   1 = 用法/文件错误
    #   3 = 有 WARN 或 UNVERIFIED → 交 pipeline_gate 映射为 **UNVERIFIED（需人工确认）**，
    #       **不短路**后续关卡（本判据阈值由单个样本标定，不应擅自判死一段 GPU 产物）
    #   2 = 仅 --strict 时出现（把"疑似"当"不合格"处理，供装配前强制把关用）
    if a.strict and (nw or unv):
        return 2
    if nw or unv:
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
