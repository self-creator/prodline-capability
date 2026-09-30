# -*- coding: utf-8 -*-
"""gate_beast.py —— 拟人小兽角色一致性门禁（DINOv2 图像嵌入）

背景：`gate_identity.py` 用 ArcFace 判人脸，对人类角色分离带清晰（0.70 vs 0.06）；
但**拟人小兽角色没有"人脸"这种强结构** —— 实测兽脸与兽角色参考图只有
0.40~0.51（噪声级），且经常根本检不出脸（实测某小兽段抽 12 帧，有脸 0 帧）。
→ 换成通用图像嵌入 **DINOv2-small**（ViT-S/14, 88MB, ONNX, CPU 可跑，不抢 GPU）。

与 gate_identity 的差异：
  · 特征：DINOv2 CLS embedding（非人脸，全图/主体区域）
  · 判据：同 `gate_identity` 的结构 —— ① 与角色锚点相似度 ② 段内一致性
  · 阈值：**必须由成片实测标定**（DINOv2 的自然图像基线与 ArcFace 完全不同，
          绝不能照搬 0.60；参考图自比恒为 1.000 也不能用来定阈值）

预处理：Xenova/dinov2-small 导出为 224×224 输入、ImageNet mean/std。
  本脚本提供两种取景：
    full   —— 整帧直接 resize 224×224（保留全画面，段内一致性最稳）
    center —— 短边缩 256 后中心裁 224（DINOv2 原始预处理，更聚焦主体）
  默认 full（竖屏短剧里主体常偏上/偏下，center 裁会切掉人物）。

用法：
  python gate_beast.py --calib                       # 建锚点 + 实测定阈值
  python gate_beast.py --video 成片/<集>/<段>_红果规格.mp4 --char <小兽角色>
  python gate_beast.py --shots <段>:<角色>,<段>:<角色> --json _qc_beast.json
退出码：0 = 全部 PASS；2 = 存在 FAIL
环境：<SOFT>/LatentSync/.venv/Scripts/python.exe（onnxruntime + cv2 + numpy，全 CPU）
模型：<SOFT>/LatentSync/checkpoints/dinov2/dinov2-small.onnx

⚠ 角色名来自项目侧 `产线/_project_data/cast.json`（**不在本文件里**）。
"""
from __future__ import annotations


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
import glob
import json
import os
import sys

import cv2
import numpy as np

CHAR_DIR = _proj_mod().PROJ.as_posix() + r"/角色库"
E1 = _proj_mod().PROJ.as_posix() + r"/成片/E1"
MODEL = _proj_mod().LATENTSYNC_ROOT.as_posix() + r"/checkpoints/dinov2/dinov2-small.onnx"
HERE = os.path.dirname(os.path.abspath(__file__))
_PJ = _proj_mod()
# ⚠ 锚点是**从本项目的角色参考图算出来的**（键就是本项目角色名）⇒ 属**内容**，放项目侧。
ANCHOR_F = str(_PJ.WORKSPACE / "_anchors" / "beast_anchors.json")
CALIB_F = str(_PJ.WORKSPACE / "_anchors" / "beast_calib.json")

# 需要走本脚本的角色（人类走 gate_identity.py）。
# ⚠ **不写死角色名** —— 读项目侧 `产线/_project_data/cast.json` 的 `kind.beast`。
BEAST = _PJ.cast_names("beast")
_DEFAULT_CHAR = _PJ.cast_default("beast")
MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32) * 255.0
STD = np.array([0.229, 0.224, 0.225], dtype=np.float32) * 255.0
SZ = 224

_SESS = None


def sess():
    global _SESS
    if _SESS is None:
        import onnxruntime as ort
        so = ort.SessionOptions()
        so.intra_op_num_threads = max(2, (os.cpu_count() or 4) // 2)  # 别把出片 CPU 抢光
        _SESS = ort.InferenceSession(MODEL, so, providers=["CPUExecutionProvider"])
    return _SESS


def imread_u(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


def prep(img, view="full"):
    """BGR uint8 → NCHW float32（ImageNet 归一化）"""
    if view == "center":
        h, w = img.shape[:2]
        s = 256 / min(h, w)
        img = cv2.resize(img, (int(round(w * s)), int(round(h * s))),
                         interpolation=cv2.INTER_CUBIC)
        h, w = img.shape[:2]
        y0, x0 = (h - SZ) // 2, (w - SZ) // 2
        img = img[y0:y0 + SZ, x0:x0 + SZ]
    else:
        img = cv2.resize(img, (SZ, SZ), interpolation=cv2.INTER_CUBIC)
    x = cv2.cvtColor(img, cv2.COLOR_BGR2RGB).astype(np.float32)
    x = (x - MEAN) / STD
    return np.transpose(x, (2, 0, 1))[None].astype(np.float32)


def norm(v):
    n = float(np.linalg.norm(v))
    return v / n if n > 0 else v


def cos(a, b):
    return float(np.dot(a, b))


def emb_batch(imgs, view="full"):
    x = np.concatenate([prep(i, view) for i in imgs], axis=0)
    out = sess().run(None, {sess().get_inputs()[0].name: x})
    # 取 pooler_output（CLS token）优先；否则 last_hidden_state 的 CLS
    vec = None
    for o in out:
        a = np.asarray(o)
        if a.ndim == 2 and a.shape[1] > 64:       # (B, D) → pooler
            vec = a
            break
        if a.ndim == 3:                            # (B, T, D) → 取 CLS
            vec = a[:, 0, :]
    if vec is None:
        raise RuntimeError(f"无法从 DINOv2 输出取嵌入，输出形状={[np.asarray(o).shape for o in out]}")
    return np.stack([norm(v.astype(np.float32)) for v in vec])


def emb_of(img, view="full"):
    return emb_batch([img], view)[0]


# ---------------- 锚点 ----------------
def ref_images(char):
    d = os.path.join(CHAR_DIR, char, "参考图")
    out = []
    for p in sorted(glob.glob(os.path.join(d, "*.png")) + glob.glob(os.path.join(d, "*.jpg"))):
        if ".orig." in os.path.basename(p):
            continue
        out.append(p)
    return out


def build_anchors(view="full", verbose=True):
    anchors, per = {}, {}
    for char in BEAST:
        imgs = ref_images(char)
        if not imgs:
            continue
        es = []
        for p in imgs:
            im = imread_u(p)
            if im is not None:
                es.append(emb_of(im, view))
        if es:
            anchors[char] = norm(np.mean(np.stack(es), axis=0))
            per[char] = len(es)
            if verbose:
                print(f"  锚点 {char}: {len(es)}/{len(imgs)} 张参考图")
    os.makedirs(os.path.dirname(ANCHOR_F), exist_ok=True)
    with open(ANCHOR_F, "w", encoding="utf-8") as w:
        json.dump({"view": view, "anchors": {k: v.tolist() for k, v in anchors.items()}}, w)
        w.write("\n")
    return anchors


def load_anchors():
    if os.path.exists(ANCHOR_F):
        d = json.load(open(ANCHOR_F, encoding="utf-8"))
        src = d.get("anchors", d)
        anchors = {k: norm(np.array(v, dtype=np.float32)) for k, v in src.items()}
    else:
        anchors = build_anchors(verbose=False)
    if not anchors:
        # 同 gate_identity：**空锚点 = 判据无效**（2026-10-01 三模型复检一致指出）。
        # 空锚点下 `check_shot` 的 `anchors.get(char)` 恒为 None → 整关形同虚设，
        # 报告却显示"无误" —— 「没判」被当成「判过了」。
        raise SystemExit(
            f"✗ 兽类锚点为空（`{ANCHOR_F}` 不存在，且无法从角色库重建）\n"
            f"  → 兽类身份判据**无法成立**，fail-closed。")
    return anchors


# ---------------- 视频核查 ----------------
MIN_INFO_STD = 8.0
"""灰度 std 低于此值 = 近乎无画面信息（全黑/纯色/极暗门板）。
DINOv2 在这类帧上输出的是噪声级嵌入 → 会把"段内一致性"拉到 0.4x。
实锤：某段（小兽主角扒门缝，前 60 帧是暗门板 f0 std=4.4 / f30 std=5.3，后段特写 std=61~64）
      未过滤时 intra_min=0.48（假报警），过滤后只剩有效画面帧。
→ 抽帧时跳过低信息帧，并把跳过数如实记录（不静默）。"""


def sample_frames(video, n, min_info=MIN_INFO_STD):
    """均匀抽帧 → 过滤低信息帧 → 返回 ([(帧号, 图)], 被跳过的低信息帧数)"""
    cap = cv2.VideoCapture(video)
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    if total <= 0:
        cap.release()
        return [], 0
    cand = []
    for i in np.linspace(0, total - 1, max(n * 2, 24)).astype(int):
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(i))
        ok, f = cap.read()
        if not ok:
            continue
        g = cv2.cvtColor(cv2.resize(f, (120, 213)), cv2.COLOR_BGR2GRAY)
        cand.append((int(i), f, float(g.std())))
    cap.release()
    keep = [c for c in cand if c[2] >= min_info]
    skipped = len(cand) - len(keep)
    if len(keep) < max(6, n // 2):
        keep = cand          # 整段都是夜戏/极暗 → 不筛（但下面照实报告）
    idx = np.linspace(0, len(keep) - 1, min(n, len(keep))).astype(int)
    return [(c[0], c[1]) for c in (keep[i] for i in idx)], skipped


STABILITY_MIN = 0.90
"""镜型稳定性下限：相邻抽取帧嵌入相似度的中位数。
低于它 = 本段是推镜/切镜/明暗剧变（如 1-9a 从全暗门板推近到特写），
此时「段内一致性」低是**构图变了**、不是角色漂移 → 该判据不适用，必须跳过并说明。
这是 2026-09-29 实测教训：1-9a 未加门控时 intra_min=0.34 被误判为漂移。
"""


def check_shot(path, char, anchors, n=12, pass_t=None, intra_t=None, view="full"):
    frames, skipped = sample_frames(path, n)
    if not frames:
        return {"video": os.path.basename(path), "verdict": "ERROR", "note": "读不到帧"}
    E = emb_batch([f for _, f in frames], view)
    res = {"video": os.path.basename(path), "char": char,
           "frames_sampled": len(frames), "skipped_lowinfo": skipped, "view": view}
    tgt = anchors.get(char)
    if tgt is None:
        res.update(verdict="NOANCHOR", note=f"没有 {char} 的兽类锚点")
        return res
    sims = [cos(e, tgt) for e in E]
    med = norm(np.median(E, axis=0))
    intra = [cos(e, med) for e in E]
    stability = (float(np.median([cos(E[i], E[i + 1]) for i in range(len(E) - 1)]))
                 if len(E) > 1 else 1.0)
    others = {c: cos(np.mean(E, axis=0), a) for c, a in anchors.items() if c != char}
    top_other = max(others, key=others.get) if others else None

    res.update({
        "sim_to_char": [round(s, 3) for s in sims],
        "sim_min": round(min(sims), 3), "sim_mean": round(float(np.mean(sims)), 3),
        "intra_min": round(min(intra), 3), "intra_mean": round(float(np.mean(intra)), 3),
        "stability": round(stability, 3),
        "top_other": top_other,
        "top_other_sim": round(others[top_other], 3) if top_other else None,
    })
    # 判据用**均值**而非最小值：兽类中景/前景占比小的镜里，个别帧天然低分
    # （1-9a 未过滤暗帧 + 用 min 时 sim_min=-0.028，纯误报）；均值对"整段是否在场"更稳。
    bad, notes = [], []
    if pass_t is not None and float(np.mean(sims)) < pass_t:
        bad.append(f"与{char}相似度均值 {float(np.mean(sims)):.3f} < {pass_t}（该角色可能没在场）")
    if intra_t is not None:
        if stability >= STABILITY_MIN:
            if float(np.mean(intra)) < intra_t:
                bad.append(f"段内一致性均值 {float(np.mean(intra)):.3f} < {intra_t}（段内漂移/换兽）")
        else:
            notes.append(f"镜型不稳定（相邻帧相似中位 {stability:.2f} < {STABILITY_MIN}："
                         f"推镜/切镜/明暗剧变）→ 段内一致性判据不适用已跳过，请人眼看 contact sheet")
    res["verdict"] = "PASS" if not bad else "FAIL"
    res["reasons"] = bad + notes
    res["notes"] = notes
    return res


# ---------------- 标定 ----------------
def calib(view="full", n=12):
    print("■ 建兽类锚点（DINOv2）…")
    A = build_anchors(view=view)
    names = sorted(A)
    print("\n■ 兽类锚点两两余弦（DINOv2 的自然图像基线普遍偏高，务必看分离度）")
    print("        " + "".join(f"{n[:6]:>9}" for n in names))
    for a in names:
        print(f"{a:>7} " + "".join(f"{cos(A[a], A[b]):9.3f}" for b in names))

    print(f"\n■ 成片实测（每段抽 {n} 帧，view={view}）")
    rows = []
    for char in names:
        for p in sorted(glob.glob(os.path.join(E1, f"*_红果规格.mp4"))):
            base = os.path.basename(p)
            shot = base.replace("_红果规格.mp4", "")
            rows.append((shot, char, p))
    data = {}
    for shot, char, p in rows:
        if shot.split("-")[0] != "1":
            continue
        r = check_shot(p, char, A, n=n, view=view)
        data.setdefault(shot, {})[char] = r
    shots = sorted(data, key=lambda s: (len(s), s))
    print(f"\n{'段':<8}" + "".join(f"{c:>22}" for c in names) + "   最像")
    for s in shots:
        cells = []
        tot = {}
        for c in names:
            r = data[s].get(c) or {}
            cells.append(f"{r.get('sim_mean', float('nan')):>7.3f}/{r.get('intra_mean', float('nan')):<6.3f}")
            if "top_other_sim" in r:
                tot[c] = r.get("top_other_sim")
        print(f"{s:<8}" + "".join(f"{c:>22}" for c in cells))
    print("\n（每格 = 与锚点均值 / 段内一致性均值）")
    print("→ 兽类阈值需按上表的「该出现 vs 不该出现」分离带定，勿套用人脸 0.60。")
    os.makedirs(os.path.dirname(CALIB_F), exist_ok=True)
    with open(CALIB_F, "w", encoding="utf-8") as w:
        json.dump({"view": view, "data": data}, w, ensure_ascii=False, indent=2)
        w.write("\n")
    print(f"→ {CALIB_F}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--calib", action="store_true")
    ap.add_argument("--video")
    ap.add_argument("--shots", help="段:角色，逗号分隔，如 <段>:<角色>")
    ap.add_argument("--dir", default=E1)
    ap.add_argument("--char", default=_DEFAULT_CHAR,
                    help="角色名（默认取项目侧 cast.json 的 defaults.beast）")
    ap.add_argument("--n", type=int, default=12)
    ap.add_argument("--view", default="full", choices=["full", "center"])
    ap.add_argument("--pass-t", type=float, default=0.30,
                    help="与锚点相似度下限（2026-09-29 实测标定：该出现 0.53~0.74 / 不该出现 0.11~0.25）")
    ap.add_argument("--intra-t", type=float, default=0.90,
                    help="段内一致性下限（兽类特写常态 0.97~0.99；空镜/远景会低，不适用）")
    ap.add_argument("--json")
    a = ap.parse_args()

    if not os.path.exists(MODEL):
        raise SystemExit(f"缺 DINOv2 模型：{MODEL}")
    if a.calib:
        calib(view=a.view, n=a.n)
        return

    anchors = load_anchors()
    print(f"■ 兽类锚点：{', '.join(sorted(anchors))}  (view={a.view})")
    targets = []
    if a.video:
        targets.append((os.path.basename(a.video).replace("_红果规格.mp4", ""), a.video, a.char))
    if a.shots:
        for item in a.shots.split(","):
            s, ch = item.split(":", 1) if ":" in item else (item, a.char)
            for suf in ("_红果规格.mp4", "_raw.mp4", ".mp4"):
                p = os.path.join(a.dir, s + suf)
                if os.path.exists(p):
                    targets.append((s, p, ch.strip()))
                    break
    if not targets:
        raise SystemExit("给 --video 或 --shots")

    results = []
    for name, path, ch in targets:
        r = check_shot(path, ch, anchors, n=a.n, pass_t=a.pass_t,
                       intra_t=a.intra_t, view=a.view)
        r["shot"] = name
        results.append(r)
        mark = {"PASS": "✓", "FAIL": "✗"}.get(r.get("verdict"), "?")
        print(f"\n{mark} {name}  [{r.get('verdict')}]  {ch}  抽{r.get('frames_sampled')}帧")
        if "sim_min" in r:
            print(f"    与{ch}: min {r['sim_min']} / mean {r['sim_mean']}"
                  f"   段内一致性: min {r['intra_min']} / mean {r['intra_mean']}")
            print(f"    最像他人: {r['top_other']} {r['top_other_sim']}")
            for b in r.get("reasons", []):
                print(f"    ↳ {b}")
        else:
            print(f"    {r.get('note','')}")

    if a.json:
        with open(a.json, "w", encoding="utf-8") as w:
            json.dump(results, w, ensure_ascii=False, indent=2)
        print(f"\n→ {a.json}")
    bad = [r for r in results if r.get("verdict") == "FAIL"]
    print(f"\n汇总：{len(results)-len(bad)} PASS / {len(bad)} FAIL")
    sys.exit(2 if bad else 0)


if __name__ == "__main__":
    main()
