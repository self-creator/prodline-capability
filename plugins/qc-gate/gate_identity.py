# -*- coding: utf-8 -*-
"""gate_identity.py —— 角色一致性（换脸 / 漂移）自动门禁

背景：口型有 SyncNet、乱码有高频扫描、规格有 ffprobe，但**"这段里的人还是不是该出现的那个角色"
一直只能靠人眼**（用户报过的"三排不是一个人"就是这类）。本脚本把这条也变成机器判据。

原理：ArcFace(w600k_r50, buffalo_l) 人脸嵌入的余弦相似度。两类核查：
  ① 跨段核查：成片人脸 vs「角色参考图锚点」→ 抓"这段换人了"
  ② 段内核查：段内逐帧人脸 vs 段内中位嵌入 → 抓"段内漂移/换脸"（同一段里前后不是一个人）
     —— ② 比 ① 更灵敏，因为基线是同段自身，不受镜头角度/光照影响。

用法：
  # 1) 标定：算全角色参考图之间的相似度矩阵 → 给出可用阈值（先跑这个）
  python gate_identity.py --calib
  # 2) 核查一段（raw 或红果规格都行）
  python gate_identity.py --video 成片/<集>/<段>_红果规格.mp4 --char <角色>
  # 3) 批量 + 出 JSON（可接重出队列：退出码 2 = 有 FAIL）
  python gate_identity.py --shots <段>,<段> --dir 成片/<集> --char <角色> --json _qc_identity.json

环境：<SOFT>/LatentSync/.venv/Scripts/python.exe（insightface 0.7.3 + onnxruntime，全 CPU 不抢 GPU）
模型：<SOFT>/LatentSync/checkpoints/auxiliary/models/buffalo_l/{det_10g,w600k_r50}.onnx
退出码：0 = 全部 PASS；2 = 存在 FAIL

⚠ 角色名来自项目侧 `产线/_project_data/cast.json`（**不在本文件里**）。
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
import glob
import json
import os
import sys

import cv2
import numpy as np

CHAR_DIR = _proj_mod().PROJ.as_posix() + r"/角色库"
E1 = _proj_mod().PROJ.as_posix() + r"/成片/E1"
ROOT = _proj_mod().LATENTSYNC_ROOT.as_posix() + r"/checkpoints/auxiliary"
HERE = os.path.dirname(os.path.abspath(__file__))
_PJ = _proj_mod()
# ⚠ 锚点是**从本项目的角色参考图算出来的**（键就是本项目角色名）⇒ 属**内容**，放项目侧。
#   （阈值 PASS_T/IMPOSTOR_T/INTRA_T 才是通用参数，留在本文件。）
ANCHOR_F = str(_PJ.WORKSPACE / "_anchors" / "identity_anchors.json")

_APP = None


def app():
    global _APP
    if _APP is None:
        from insightface.app import FaceAnalysis
        a = FaceAnalysis(allowed_modules=["detection", "recognition"], root=ROOT,
                         providers=["CPUExecutionProvider"])
        a.prepare(ctx_id=-1, det_size=(640, 640))
        _APP = a
    return _APP


def imread_u(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


def emb_of(img):
    """最大脸的 L2 归一化嵌入；无脸 → None"""
    fs = app().get(img)
    if not fs:
        return None
    f = max(fs, key=lambda x: (x.bbox[2] - x.bbox[0]) * (x.bbox[3] - x.bbox[1]))
    return f.normed_embedding.astype(np.float32)


def norm(v):
    n = float(np.linalg.norm(v))
    return v / n if n > 0 else v


def cos(a, b):
    return float(np.dot(a, b))


# ---------------- 锚点（角色参考图 → 平均嵌入） ----------------
def ref_images(char):
    d = os.path.join(CHAR_DIR, char, "参考图")
    out = []
    for p in sorted(glob.glob(os.path.join(d, "*.png")) + glob.glob(os.path.join(d, "*.jpg"))):
        if ".orig." in os.path.basename(p):
            continue
        out.append(p)
    return out


def build_anchors(verbose=True):
    anchors, per_img = {}, {}
    for char in sorted(os.listdir(CHAR_DIR)):
        imgs = ref_images(char)
        if not imgs:
            continue
        es, used = [], []
        for p in imgs:
            im = imread_u(p)
            if im is None:
                continue
            e = emb_of(im)
            if e is not None:
                es.append(e)
                used.append(os.path.basename(p))
        if es:
            anchors[char] = norm(np.mean(np.stack(es), axis=0))
            per_img[char] = used
            if verbose:
                print(f"  锚点 {char}: 用图 {len(used)}/{len(imgs)}  {used}")
    os.makedirs(os.path.dirname(ANCHOR_F), exist_ok=True)
    with open(ANCHOR_F, "w", encoding="utf-8") as w:
        json.dump({k: v.tolist() for k, v in anchors.items()}, w)
        w.write("\n")
    return anchors


def load_anchors():
    if os.path.exists(ANCHOR_F):
        d = json.load(open(ANCHOR_F, encoding="utf-8"))
        anchors = {k: norm(np.array(v, dtype=np.float32)) for k, v in d.items()}
    else:
        anchors = build_anchors(verbose=False)
    if not anchors:
        # ⭐ **空锚点 = 判据无效，不是"通过"**（2026-10-01 三模型交叉复检一致指出）。
        #    没有锚点时 `check_shot` 里 `anchors.get(char)` 恒为 None → 整关**形同虚设**，
        #    而报告上会显示"FAIL 0" —— 这正是本项目最恨的一类假绿：**它根本没判**。
        raise SystemExit(
            f"✗ 身份锚点为空（`{ANCHOR_F}` 不存在，且无法从角色库重建）\n"
            f"  → 身份判据**无法成立**，fail-closed。\n"
            f"  先做标定：gate_identity.py --calib")
    return anchors


# ---------------- 无脸角色（项目侧声明） ----------------
def faceless_chars() -> set:
    """项目侧声明的「按设定**不该有可识别人脸**」的角色名单。

    ⭐ **缺省值守恒**：没有该配置 ⇒ 空名单 ⇒ 下面三条改动**全部不生效**，
    一切行为与本次改造前**逐字一致**（既有的 UNVERIFIED / NOFACE 语义一丝不改）。

    为什么要开这条通道（2026-10-01）：有的剧存在**按设定就不该有可识别人脸**的角色 ——
      例一：上半张脸不建模（道具阴影常驻 + 逆光 + 焦点打在道具面上）
      例二：完全不建脸模，只以手 / 袖 / 背影 / 碑等局部资产出现
    ⚠ 名单由**项目侧配置**给出（见 `faceless_chars`），本仓库**不出现任何角色名** ——
      角色名是内容，进仓库就变成"换剧要改代码"。
    而本门禁的 UNVERIFIED 判据是「有效脸帧占比不足 = 判据可能在最差帧失明」。
    于是**设定上无脸 ⇒ 必然 UNVERIFIED ⇒ 放行总闸（FAIL / UNVERIFIED 任一不放行）
    把每一个相关镜头全部卡死**。这不是"抓到了问题"，是**判据与设定打架** ——
    硬跑下去的结果是要么永远红灯，要么被人手动 bypass（那才是真正的假绿）。

    ⚠ 但 **SKIP 不是豁免**：名单内的角色一旦**检出足量人脸**，那是真问题
    —— "不该有脸的镜头出了脸"说明建模/出图阶段就破了设定，**后期救不回来**。
    故该情形判 **FAIL**，不是 PASS。SKIP 只发给"确实没脸"的镜头。
    """
    try:
        pd = _proj_mod().PROJECT_DATA
        p = os.path.join(str(pd), "drama_ext.json")
        if not os.path.exists(p):
            return set()
        obj = json.load(open(p, encoding="utf-8"))
        v = (obj or {}).get("faceless_chars") or []
        return set(v) if isinstance(v, list) else set()
    except Exception:      # noqa: BLE001 —— 读不出 = 没配，走缺省；不得因此炸掉判据
        return set()


def faceless_max_ratio() -> float:
    """无脸角色**允许的最高脸帧占比**（检测器误检容忍）。缺省 0.25，项目侧可覆盖。

    为什么不是"检出 1 帧就算破设定"：人脸检测器对道具阴影 / 颈部 / 逆光剪影有
    **稳定的低比例误检**。零容忍 ⇒ 每个相关镜头都红灯 ⇒ 最后一定被人手动 bypass
    —— 那才是真正的假绿。宁可留 25% 的误检余量，也要让 FAIL 保持**可信**。
    """
    def _default() -> float:
        return 0.25
    try:
        p2 = os.path.join(str(_proj_mod().PROJECT_DATA), "drama_ext.json")
        if not os.path.exists(p2):
            return _default()
        v = (json.load(open(p2, encoding="utf-8")) or {}).get("faceless_max_face_ratio")
        return float(v) if isinstance(v, (int, float)) else _default()
    except Exception:      # noqa: BLE001
        return _default()


# ---------------- 标定 ----------------
def calib():
    print("■ 建锚点 …")
    A = build_anchors()
    names = sorted(A)
    print("\n■ 角色参考图锚点两两余弦相似度（自己 vs 自己应接近 1.0，他人应明显低）")
    print("        " + "".join(f"{n[:4]:>8}" for n in names))
    for a in names:
        row = "".join(f"{cos(A[a], A[b]):8.3f}" for b in names)
        print(f"{a[:6]:>7} {row}")
    off = [cos(A[a], A[b]) for i, a in enumerate(names) for b in names[i + 1:]]
    if off:
        print(f"\n  跨角色锚点相似度 = {min(off):.3f} ~ {max(off):.3f}  (均值 {np.mean(off):.3f})")
        print("  ⚠️ 参考图两两是「同一角色不同角度」，自比恒为 1.000，**不能用来定阈值**。")
    print("\n  ── 阈值只能由「成片实测」定（以下是本机实测标定）──")
    print("     真该角色出现的段：与角色锚点 0.70 ~ 0.79")
    print("     不该出现的段    ：与角色锚点 0.04 ~ 0.06（该段实为另一角色，其锚点 0.507）")
    print("     段内一致性（同段逐帧 vs 段内中位）常态 0.92 ~ 0.98")
    print("\n  → 建议：PASS_T = 0.60    IMPOSTOR_T = 0.35    INTRA_T = 0.85")
    print("     分离带清晰（0.70 vs 0.06），且与「最像他人」交叉验证可识别整段换人。")
    print(f"\n锚点已存 {ANCHOR_F}")


# ---------------- 视频核查 ----------------
def sample_frames(video, n):
    cap = cv2.VideoCapture(video)
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    if total <= 0:
        cap.release()
        return []
    idxs = np.linspace(0, total - 1, n).astype(int)
    out = []
    for i in idxs:
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(i))
        ok, f = cap.read()
        if ok:
            out.append((int(i), f))
    cap.release()
    return out


def video_meta(path):
    cap = cv2.VideoCapture(str(path))
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
    cap.release()
    return total, fps


def _grab(path, idxs):
    """按给定帧号取帧（顺序读，避免逐帧 seek 的精度问题）。"""
    want = sorted({int(i) for i in idxs})
    cap = cv2.VideoCapture(str(path))
    out, cur = [], 0
    for i in want:
        if i < cur:
            cap.set(cv2.CAP_PROP_POS_FRAMES, i)
            cur = i
        while cur < i:
            cap.grab()
            cur += 1
        ok, f = cap.read()
        cur += 1
        if ok:
            out.append((i, f))
    cap.release()
    return out


def check_shot(path, char, anchors, n=12, pass_t=0.60, impostor_t=0.35, intra_t=0.85,
               margin_min=0.15, min_face_ratio=0.75, densify_span=1, densify_step=4,
               persist_t=1.5):
    """段内身份/漂移核查（V2，2026-09-30 按三模型交叉复检意见重写）。

    为什么要改成两级判定（血泪，2026-09-30 1-4A）：
      `intra_min` 是 12 点采样上的**最小值**，对单帧离群零容忍；而说话镜天然存在
      转头/夸张表情帧 —— ArcFace 对姿态敏感，单帧 embedding 偏移会把它压到阈值下。
      V1 直接判 FAIL，而 FAIL 在 run_queue 里会**自动触发换 seed 重出（约 2 小时独占 GPU）**。
      1-4A 就因此差点被重出，而它当时是**已验证合格**的（墨镜刚修好）。
      ⇒ 判 FAIL 的分支必须比 WARN 保守得多：**代价决定严格度**。

    V2 的设计（对齐三模型复检提的 5 个缺口）：
      ① 抽帧唯一来源：本函数返回的 `frames`/`frame_labels` 就是举证图要画的帧
         （V1 判据抽 12 帧、举证图只画 6 帧，恰好漏掉出问题的 f140 → 「报了 FAIL 却看不出问题」）。
      ② 缺脸不静默剔除：记录 `frames_without_face`；有效脸帧占比 < min_face_ratio
         时返回 **UNVERIFIED**（判据可能在最差帧失明，不能当 PASS/FAIL）。
      ③ 状态机显式分层，优先级互斥：
         · **硬 FAIL 只认被独立佐证的身份证据**：更像他人 / 与角色相似度**中位**低于阈值
           （整段都不像）/ 最差帧"与本人−最像他人"余量不足 / 弱帧占比 >40% /
           加密重采实测弱区间**持续** > `persist_t` 秒
         · 其余"有弱帧但身份证据未被佐证"→ **WARN**（交人过目，不触发重出）
           —— **不用「低于阈值的帧数 ≥2」当 FAIL 条件**：实测 1-5b 的 prompt 明确要求
           「身体原本侧对镜头→猛地回头」，姿态变化持续约 0.4s、必然命中 ≥2 个采样点，
           但人就是同一个人。**极值帧数不是身份证据。**
      ④ 弱区间时长用**全段加密重采**实测（约 0.9s 的真换脸可能只命中 1 个采样点，
         「命中 1 个采样点」≠「事件只持续 1 帧」），超过 `persist_t` 才升级 FAIL。
         ⚠ 必须扫**全段**：只扫最差帧 ±1 个采样间隔时窗宽≈0.93s < persist_t=1.5s，
         该 FAIL 分支永不可达，且报出的 run_sec 是"被窗宽截断的下界"（会误导人）。
      ⑤ 举证图与判据同源、标注每帧数值、高亮最差帧（见 frame_labels / outlier_frames）。

    已知边界（写下来免得日后误信）：
      · `intra` 以**段内中位嵌入**为基线 → 对「全段缓慢漂移」天然盲视（中位会跟着漂）。
        身份主证仍是与角色锚点的 `sim`，二者职责不可互替。
      · 阈值（0.85 / 0.94 / 0.15）目前只有 4 段实测支撑，属**弱标定**，待多集数据重标。
    """
    fl = faceless_chars()      # 项目侧「按设定无脸」的角色；空集 = 本通道完全不生效
    frames = sample_frames(path, n)
    embs, keep = [], []
    for i, f in frames:
        e = emb_of(f)
        if e is not None:
            embs.append(e)
            keep.append(i)
    no_face = [i for i, _ in frames if i not in set(keep)]
    res = {"video": os.path.basename(path), "frames_sampled": len(frames),
           "frames_with_face": len(embs), "frames_without_face": no_face}
    if not embs:
        if char in fl:
            res.update(verdict="SKIP",
                       note=f"「{char}」按设定**无脸**，检不到脸 = **符合设定**"
                            f"（不是判据失明），本项按 SKIP 放行")
            return res
        res.update(verdict="NOFACE", note="抽到的帧里没检到人脸（纯空镜或脸太小）")
        return res
    E = np.stack(embs)
    tgt = anchors.get(char)
    if tgt is None:
        res.update(verdict="NOANCHOR", note=f"没有 {char} 的锚点")
        return res

    sims = [cos(e, tgt) for e in E]
    # 段内一致性：以段内中位嵌入为基线
    med = norm(np.median(E, axis=0))
    intra = [cos(e, med) for e in E]
    # 冒充者：与"其它角色"锚点的最高分（若高于自身分 → 更像别人 = 换脸）
    others = {c: cos(np.mean(E, axis=0), a) for c, a in anchors.items() if c != char}
    top_other = max(others, key=others.get) if others else None
    top_other_sim = others[top_other] if top_other else 0.0
    intra_mean = float(np.mean(intra))
    n_below = sum(1 for v in intra if v < intra_t)
    ok_k = int(np.argmin(intra))
    outlier_f = keep[ok_k]
    margin = sims[ok_k] - top_other_sim
    near = [keep[j] for j in range(len(intra))
            if j != ok_k and abs(j - ok_k) <= densify_span and intra[j] < intra_t + 0.02]

    res.update({
        "char": char,
        "frames": keep,
        "sim_to_char": [round(s, 3) for s in sims],
        "sim_min": round(min(sims), 3), "sim_mean": round(float(np.mean(sims)), 3),
        "intra_per_frame": [round(v, 3) for v in intra],
        "intra_min": round(min(intra), 3), "intra_mean": round(intra_mean, 3),
        "intra_below_count": n_below,
        "outlier_frames": [outlier_f],
        "outlier_sim_to_char": round(sims[ok_k], 3),
        "outlier_margin_vs_other": round(margin, 3),
        "neighbor_low_frames": near,
        "top_other": top_other, "top_other_sim": round(top_other_sim, 3) if top_other else None,
        "pass_t": pass_t, "impostor_t": impostor_t, "intra_t": intra_t,
        "margin_min": margin_min, "persist_t": persist_t,
        "frame_labels": {i: f".{v:.3f}/.{s:.3f}"
                         for i, v, s in zip(keep, intra, sims)},
    })

    # ⓪ 无脸角色专用分支（**必须排在 ① 之前**："按设定无脸"与"判据失明"是两回事）
    #    · 检不到脸 / 只有零星误检 ⇒ **符合设定** → `SKIP`（合法放行，不计入盲区）
    #    · 检到足量脸 ⇒ **设定被破** → `FAIL`（建模/出图阶段就错了，后期救不回来）
    #    ⚠ 为什么不能让无脸角色走 ①：① 的语义是"判据可能失明"，而这里判据**没失明** ——
    #      它就是该没脸。混用会让总闸把每个合规镜头都判成 UNVERIFIED 而卡死。
    ratio = len(embs) / max(1, len(frames))
    if char in fl:
        thr = faceless_max_ratio()
        if ratio > thr:
            res.update(verdict="FAIL",
                       reasons=[f"「{char}」按设定**不得出现可识别人脸**，却在 "
                                f"{len(embs)}/{len(frames)} 帧（{ratio:.0%}）上检出了脸，"
                                f"超过误检容忍 {thr:.0%} —— 建模/出图阶段就破了设定，"
                                f"后期救不回来，必须重出"])
        else:
            res.update(verdict="SKIP",
                       note=f"「{char}」按设定**无脸**：有效脸帧 {len(embs)}/{len(frames)}"
                            f"（{ratio:.0%}）≤ 误检容忍 {thr:.0%} ⇒ **符合设定**，本项按 SKIP 放行"
                            + (f"（零星命中帧 {keep}，多为误检）" if keep else ""))
        return res

    # ① 有效脸帧不足 → 盲区（不是 PASS 也不是 FAIL）
    if ratio < min_face_ratio:
        res.update(verdict="UNVERIFIED",
                   reasons=[f"有效人脸帧 {len(embs)}/{len(frames)} < "
                            f"{min_face_ratio:.0%}（缺脸帧 {no_face}）——"
                            f"判据可能在最差帧失明，本项**未判**，需人工过目"])
        return res

    # ② 硬 FAIL —— 只有「身份证据被**独立佐证**」才 FAIL。
    #    为什么不用「低于阈值的帧数 ≥2」：实测 1-5b 的 prompt 明确写「身体原本侧对镜头
    #    →猛地回头」，姿态变化持续约 0.4s（>2 个采样点），同样会把 intra/sim 压下去，
    #    但人是同一个人。**极值帧数不是身份证据**，只有下列独立信号才是。
    sim_med = float(np.median(sims))
    weak_sim = [keep[j] for j in range(len(intra)) if sims[j] < pass_t]
    weak_intra = [keep[j] for j in range(len(intra)) if intra[j] < intra_t]
    res.update({"sim_median": round(sim_med, 3),
                "weak_sim_frames": weak_sim, "weak_intra_frames": weak_intra,
                "weak_intra_ratio": round(len(weak_intra) / max(1, len(intra)), 3)})

    hard = []
    if top_other and top_other_sim > max(pass_t, impostor_t):
        hard.append(f"更接近「{top_other}」({top_other_sim:.3f})")
    if sim_med < pass_t:
        hard.append(f"与{char}相似度**中位** {sim_med:.3f} < {pass_t}"
                    f"→ 整段都不像本人（非个别帧）")
    if n_below >= 1 and margin < margin_min:
        hard.append(f"最差帧 f{outlier_f} 身份余量不足：与{char} {sims[ok_k]:.3f} − "
                    f"最像他人 {top_other_sim:.3f} = {margin:.3f} < {margin_min}"
                    f"（身份证据不硬，不按姿态噪声放过）")
    if len(weak_intra) / max(1, len(intra)) > 0.4:
        hard.append(f"{len(weak_intra)}/{len(intra)} 帧（>40%）段内一致性低于 {intra_t}"
                    f"→ 整段不稳定，非局部姿态节拍")
    if hard:
        res["verdict"] = "FAIL"
        res["reasons"] = hard
        return res

    if not weak_sim and not weak_intra:
        res["verdict"] = "PASS"
        res["reasons"] = []
        return res

    # ③ 有弱帧但身份证据未被佐证 → 加密重采，量「弱区间」的真实时长
    total, fps = video_meta(path)
    spacing = (total - 1) / (n - 1) if n > 1 else 0
    det = {"method": "densify", "spacing_frames": round(spacing, 2), "fps": round(fps, 3)}
    if total > n and fps > 0:
        # ⚠ 2026-09-30 自纠错：原实现只扫最差帧 ±1 个采样间隔（≈0.93s），
        #   而 persist_t=1.5s ⇒ 「持续 >persist_t → FAIL」**永不可达**（死分支），
        #   且报出来的 run_sec 其实是"被窗宽截断的下界"，属**会误导人的度量**。
        #   改为**扫全段**（步长 densify_step），run_sec 才是真实的弱区间时长。
        lo, hi = 0, total - 1
        got = _grab(path, range(lo, hi + 1, densify_step))
        di, de = [], []
        for i, f in got:
            e = emb_of(f)
            if e is not None:
                di.append(i)
                de.append(cos(e, med))
        best, cur = 0, 0
        for v in de:
            cur = cur + 1 if v < intra_t else 0
            best = max(best, cur)
        run_sec = (best * densify_step) / fps if best else 0.0
        det.update({"range": [lo, hi], "step": densify_step,
                    "sampled": len(di), "intra": [round(v, 3) for v in de],
                    "run_frames_est": best * densify_step, "run_sec": round(run_sec, 3)})
        if best and run_sec > persist_t:
            res.update(verdict="FAIL", densify=det,
                       reasons=[f"全段加密重采发现弱区间**持续**约 {run_sec:.2f}s"
                                f"（> {persist_t}s）→ 持续漂移，非局部姿态节拍"])
            return res
    else:
        det["note"] = "段太短或 fps 未知，跳过加密重采（时长不可测）"
    res.update(verdict="WARN", densify=det,
               reasons=[f"弱帧：段内一致性 {weak_intra or '无'} / 与{char}相似度 {weak_sim or '无'}"
                        f"（最低 {min(intra):.3f} @f{outlier_f}）；但身份证据**未被佐证**"
                        f"（中位相似度 {sim_med:.3f} ≥ {pass_t}，最像他人 {top_other} {top_other_sim:.3f}，"
                        f"弱帧占比 {len(weak_intra)/max(1,len(intra)):.0%} ≤40%，"
                        f"加密重采弱区间 {det.get('run_sec', '?')}s ≤ {persist_t}s）"
                        f"→ **交人过目，不自动重出**（重出解决不了姿态/景别导致的相似度下降）"])
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--calib", action="store_true")
    ap.add_argument("--video")
    ap.add_argument("--shots", help="逗号分隔；支持 <段>:<角色> 形式")
    ap.add_argument("--dir", default=E1)
    ap.add_argument("--char", default=_proj_mod().cast_default("human"),
                    help="角色名（默认取项目侧 cast.json 的 defaults.human）")
    ap.add_argument("--n", type=int, default=12, help="每段抽帧数")
    ap.add_argument("--pass-t", type=float, default=0.60)
    ap.add_argument("--impostor-t", type=float, default=0.35)
    ap.add_argument("--intra-t", type=float, default=0.85)
    ap.add_argument("--json")
    a = ap.parse_args()

    if a.calib:
        calib()
        return

    anchors = load_anchors()
    print(f"■ 锚点 {len(anchors)} 个：{', '.join(sorted(anchors))}")
    vids = []
    if a.video:
        vids.append((a.video, a.char))
    if a.shots:
        for item in a.shots.split(","):
            if ":" in item:
                s, ch = item.split(":", 1)
            else:
                s, ch = item, a.char
            for suf in ("_红果规格.mp4", "_raw.mp4", ".mp4"):
                p = os.path.join(a.dir, s + suf)
                if os.path.exists(p):
                    vids.append((p, ch.strip()))
                    break
    if not vids:
        raise SystemExit("给 --video 或 --shots")

    results = []
    for v, ch in vids:
        r = check_shot(v, ch, anchors, n=a.n, pass_t=a.pass_t,
                       impostor_t=a.impostor_t, intra_t=a.intra_t)
        results.append(r)
        mark = {"PASS": "✓", "WARN": "!", "FAIL": "✗",
                "SKIP": "⊘", "UNVERIFIED": "?", "NOFACE": "·", "NOANCHOR": "·"}.get(
                    r.get("verdict"), "?")
        print(f"\n{mark} {r['video']}  [{r.get('verdict')}]  抽{r['frames_sampled']}帧/有脸{r['frames_with_face']}")
        if r.get("frames_with_face"):
            print(f"    与{r['char']}: min {r['sim_min']} / mean {r['sim_mean']}"
                  f"   段内一致性: min {r['intra_min']} / mean {r['intra_mean']}"
                  f"（低于阈值 {r.get('intra_below_count')} 帧）")
            print(f"    最像他人: {r['top_other']} {r['top_other_sim']}")
            if r.get("densify"):
                print(f"    加密重采: {r['densify']}")
            for b in r.get("reasons", []):
                print(f"    ↳ {b}")
        else:
            print(f"    {r.get('note','')}")

    if a.json:
        with open(a.json, "w", encoding="utf-8") as w:
            json.dump(results, w, ensure_ascii=False, indent=2)
        print(f"\n→ {a.json}")
    bad = [r for r in results if r.get("verdict") == "FAIL"]
    unv = [r for r in results if r.get("verdict") == "UNVERIFIED"]
    warn = [r for r in results if r.get("verdict") == "WARN"]
    skip = [r for r in results if r.get("verdict") == "SKIP"]
    other = [r for r in results if r.get("verdict") in ("NOFACE", "NOANCHOR")]
    npass = len(results) - len(bad) - len(unv) - len(warn) - len(skip) - len(other)
    print(f"\n汇总：{npass} PASS / {len(warn)} WARN / {len(bad)} FAIL / {len(unv)} UNVERIFIED"
          f" / {len(skip)} SKIP / {len(other)} 未判（无脸·无锚点）")
    if skip:
        print("  SKIP 明细（按设定无脸 ⇒ 合法放行。**必须留痕**："
              '否则名单会退化成「想免检就加进名单」的暗门）')
        for r in skip:
            print(f"      ⊘ {r['video']}  {r.get('note','')}")
    # rc 契约：0 PASS（含 WARN / **SKIP**）｜2 FAIL｜3 仅有 UNVERIFIED（盲区，不短路）
    # ⚠ SKIP 归入 rc=0 的理由：它是「判据**不适用**」，判定是明确的（确实没脸），
    #   不是「没判」。若把 SKIP 算作 UNVERIFIED，无脸角色的每个镜头都会卡死总闸。
    if bad:
        sys.exit(2)
    sys.exit(3 if unv else 0)


if __name__ == "__main__":
    main()
