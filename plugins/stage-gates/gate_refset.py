# -*- coding: utf-8 -*-
"""gate_refset.py —— 阶段 4：角色参考图集批量体检（一次跑完全部角色）

为什么需要
──────────
参考图是整条链的**输入**：Ref2VA 吃的就是它。出片一段要 1.8–2.5 小时 GPU，
但重出一张参考图只要约 1 分钟 —— **上游错，下游全废**，这是最便宜的一关。
此前只有单图验过（`_scan_band.py` 查乱码），**图集级从未体检过**：
一张"不像自己"的参考图会混在 16 张里，没人发现，直到 60 集都漂了。

判据（遵守本项目铁律：**判不定的事不报 FAIL**）
────────────────────────────────────────────
  R1 文件卫生   正式图 vs 废弃/中间产物（.orig / _废弃_ / _thumb_ / _t.）混排
  R2 图规格     分辨率短边、长宽比（竖版/方图/异常）
  R3 幻觉文字   复用 `_scan_band.py` 判据（高对比硬边小图形 = AI 幻觉字符）
  R4 同角色跨图 每张图 vs **留一法**锚点的相似度 → 抓"图集里混进一张不像自己的"
  R5 跨角色可分 角色锚点两两相似度 → 太像 = 观众分不清是谁
  R6 画风离散   全角色参考图的色相/饱和度统计离散度 → 画风不统一

双通道嵌入
──────────
  人形角色检到脸 → 用 insightface（ArcFace，对"脸像不像"最敏感）
  检不到脸（兽形/侧脸/大远景） → 回退 DINOv2-small（整体形貌）
  报告里如实写出每个角色走的是哪条通道、人脸检出率多少。

环境：<SOFT>/LatentSync/.venv/Scripts/python.exe（cv2 + insightface + onnxruntime，全 CPU）
用法：
  python gate_refset.py --calib              # 只出分布，用于标定阈值
  python gate_refset.py                      # 全角色体检
  python gate_refset.py --char <角色>        # 单角色
  python gate_refset.py --json _refset.json
退出码：0 = 无 FAIL ｜ 1 = 用法错 ｜ 2 = 存在 FAIL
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
ROOT_FACE = _proj_mod().LATENTSYNC_ROOT.as_posix() + r"/checkpoints/auxiliary"
MODEL = _proj_mod().LATENTSYNC_ROOT.as_posix() + r"/checkpoints/dinov2/dinov2-small.onnx"
HERE = os.path.dirname(os.path.abspath(__file__))
# ⚠ 锚点是从**本项目参考图**算出来的（键是角色名）⇒ 属内容，放项目侧。
ANCHOR_F = str(_proj_mod().WORKSPACE / "_anchors" / "refset_anchors.json")

# ── 阈值：2026-09-29 **实测标定**（6 角色 / 30 张正式参考图，勿凭感觉改）──────
#   同角色跨图[DINOv2] min 0.263 / 中位 0.754 ｜ [ArcFace] min 0.436 / 中位 0.877
#   跨角色锚点[DINOv2] max 0.681              ｜ [ArcFace] max 0.517
#   ⚠️ 结论：DINOv2 整体嵌入**判别力弱**（同角色 min < 跨角色 max，两分布重叠）——
#      它受「特写 vs 全身」构图差异影响极大。故：**只有人脸通道判 FAIL，
#      整体通道最高只报到 WARN**（判不定的事不报 FAIL，本项目铁律）。
TH = {
    "min_side": 512,            # 短边低于此 → 放大后糊，WARN
    "min_refs": 3,              # 正式参考图少于 3 张 → 参考不足，WARN
    "intra_warn_face": 0.50,    # 人脸：某张与该角色其余图相似度低于此 → WARN（情绪/形态图豁免）
    "intra_fail_face": 0.35,    # 人脸：低于此 → FAIL（这张脸不属于这个角色）
    "intra_warn_dino": 0.45,    # 整体：低于此 → WARN（**不判 FAIL**）
    "impostor_warn_dino": 0.72,  # 整体通道跨角色
    "impostor_fail_dino": 0.82,
    "impostor_warn_face": 0.58,  # 人脸通道跨角色
    "impostor_fail_face": 0.75,
    "hallu_ratio": 1.5,         # 幻觉分相对同角色中位数倍数
    "hallu_abs": 55.0,          # 且绝对值高于此才算（避免糊图蒙中）
    "face_rate_min": 0.34,      # 人脸检出率低于此 → 该角色走 DINOv2 通道
}

# ── 角色出场级（2026-09-29 新增）：参考图的作用是锁「出镜形象」───────────────
#   **不出镜的角色不需要 3 张**。判据不是"图少就补"，而是"这个角色到底怎么出镜"。
#
#   实测：某个「剪影级」角色全剧**不给脸** —— 剧本明写「8 秒立住（不给脸）」，
#   后续场景只有「车窗降一条缝 · 窗内剪影不给脸」，台词是**画外音**。
#   → 其参考图集只承担「锁车型 + 锁剪影轮廓」，2 张（定妆照 + 情绪照）已足够。
#
#   ⚠️ 本项目裁定：**不补第 3 张，改阈值分级**。理由有三 ——
#     ① 无出镜需求 → 补图是形式动作，不产生任何画面收益；
#     ② 新图与原图的身份一致性**同样无从验证**（不给脸 ⇒ 人脸通道本来就不适用），
#        强行补只会给图集引入噪声；
#     ③ 「张数」这类阈值本就是**假设**（原 min_refs=3 是拍脑袋定的），
#        碰到反例应当**修正假设**，而不是扭曲现实去迎合假设。
# 角色 → 出场级（决定「至少几张参考图」）。⚠ **不写死角色名** ——
# 读项目侧 `产线/_project_data/cast.json` 的 `tier`（换剧不改代码）。
ROLE_TIER = _proj_mod().cast_tier()
TIER_MIN_REFS = {"lead": 3, "support": 3, "silhouette": 2}
TIER_LABEL = {"lead": "主角（露脸·多镜）", "support": "配角（露脸）",
              "silhouette": "剪影级（不给脸/画外音）"}

EXCLUDE_MARK = (".orig.", "_废弃_", "_thumb_", "_t.png", "_t.jpg", "_tmp", "_bak", "_old")
# 「情绪/形态图」：脸与定妆照**本来就不该一样**（刻意设计的变化）。
# 实测依据：小兽角色的 `07-蔫版情绪` 与 `00-定妆照` 人眼是同一只（毛色/角/眼/服饰全一致），
# 但 ArcFace 仅 0.436 —— 差的是表情+构图+背景。对这类图低于阈值只记 INFO，不报 WARN。
VARIANT_MARK = ("情绪", "蔫", "大战", "战斗", "形态", "特写", "凶相", "显形", "变装")
IMG_EXT = (".png", ".jpg", ".jpeg", ".webp")

_APP = None
_SESS = None
MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32) * 255.0
STD = np.array([0.229, 0.224, 0.225], dtype=np.float32) * 255.0
SZ = 224


# ────────────────────────── 基础工具 ──────────────────────────
def app():
    global _APP
    if _APP is None:
        from insightface.app import FaceAnalysis
        a = FaceAnalysis(allowed_modules=["detection", "recognition"], root=ROOT_FACE,
                         providers=["CPUExecutionProvider"])
        a.prepare(ctx_id=-1, det_size=(640, 640))
        _APP = a
    return _APP


def sess():
    global _SESS
    if _SESS is None:
        import onnxruntime as ort
        _SESS = ort.InferenceSession(MODEL, providers=["CPUExecutionProvider"])
    return _SESS


def imread_u(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


def norm(v):
    n = float(np.linalg.norm(v))
    return v / n if n > 0 else v


def cos(a, b):
    return float(np.dot(a, b))


def dino_emb(img):
    """DINOv2-small 整体嵌入（224×224，ImageNet 归一化）"""
    x = cv2.resize(img, (SZ, SZ), interpolation=cv2.INTER_CUBIC)
    x = cv2.cvtColor(x, cv2.COLOR_BGR2RGB).astype(np.float32)
    x = (x - MEAN) / STD
    x = x.transpose(2, 0, 1)[None]
    out = sess().run(None, {sess().get_inputs()[0].name: x})[0]
    return norm(np.asarray(out, dtype=np.float32).reshape(-1))


def face_emb(img):
    """最大脸的 L2 归一化嵌入；无脸 → None"""
    try:
        fs = app().get(img)
    except Exception:
        return None
    if not fs:
        return None
    f = max(fs, key=lambda x: (x.bbox[2] - x.bbox[0]) * (x.bbox[3] - x.bbox[1]))
    return f.normed_embedding.astype(np.float32)


def emb_of(img):
    """双通道：返回 (face_vec|None, dino_vec)。

    ⚠️ 两条通道**维度不同**（ArcFace 512 / DINOv2 384），**绝不能混在一起 stack**。
    所以本脚本一律「按通道分组比对」：人脸组内比、整体通道全体比，两个数都报。
    """
    fv = face_emb(img)
    return (norm(fv) if fv is not None else None), dino_emb(img)


def halluc_score(img):
    """幻觉文字分：复用 `_scan_band.py` 判据（Laplacian 99.5 分位）。
    AI 幻觉字符 = 高对比硬边小图形，会在这一项上抬升。全图扫。"""
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    return float(np.percentile(np.abs(cv2.Laplacian(g, cv2.CV_32F)), 99.5))


def color_stat(img):
    """画风统计：HSV 的色相圆均值、饱和均值、明度均值"""
    small = cv2.resize(img, (128, 128), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV).astype(np.float32)
    h = hsv[:, :, 0] * (2 * np.pi / 180.0)
    return {
        "hue": float(np.arctan2(np.sin(h).mean(), np.cos(h).mean()) * 180 / np.pi % 180),
        "sat": float(hsv[:, :, 1].mean()),
        "val": float(hsv[:, :, 2].mean()),
    }


def hue_dist(a, b):
    d = abs(a - b) % 180
    return min(d, 180 - d)


# ────────────────────────── 图集枚举 ──────────────────────────
def list_chars():
    return sorted(d for d in os.listdir(CHAR_DIR)
                  if os.path.isdir(os.path.join(CHAR_DIR, d)) and not d.startswith("_"))


def gather(char):
    """返回 (正式图, 被排除的图)。正式图排除 .orig / _废弃_ / _thumb_ / _t. 等。"""
    d = os.path.join(CHAR_DIR, char, "参考图")
    formal, skipped = [], []
    if not os.path.isdir(d):
        return formal, skipped
    for p in sorted(glob.glob(os.path.join(d, "*"))):
        if not p.lower().endswith(IMG_EXT):
            continue
        base = os.path.basename(p).lower()
        (skipped if any(m in base for m in EXCLUDE_MARK) else formal).append(p)
    return formal, skipped


# ────────────────────────── 体检 ──────────────────────────
def check_char(char, recs_by_char, warns, fails, passes, infos):
    formal, skipped = gather(char)
    if not formal:
        fails.append(("R0", f"{char}：参考图目录为空或不存在", ""))
        return None

    # R1 文件卫生 + 出场级参考数
    tier = ROLE_TIER.get(char, "support")
    need = TIER_MIN_REFS[tier]
    if skipped:
        infos.append(("R1", f"{char}：跳过 {len(skipped)} 个非正式文件（.orig/废弃/缩略图）",
                      "、".join(os.path.basename(x) for x in skipped[:6])))
    if len(formal) < need:
        warns.append(("R1", f"{char}[{TIER_LABEL[tier]}]：正式参考图仅 {len(formal)} 张"
                            f"（< 该出场级所需 {need} 张），参考不足",
                      "、".join(os.path.basename(x) for x in formal)
                      + f"　→ 按「出镜形象需求」核定，不是按统一张数"))
    elif tier == "silhouette":
        infos.append(("R1", f"{char}[{TIER_LABEL[tier]}]：{len(formal)} 张正式参考图"
                            f"（该级阀值 {need} 张）—— 剪影级不适用人脸一致性判据",
                      "依据：剧本明写「不给脸」，参考图仅用于锁车型/剪影轮廓"))

    recs = []
    for p in formal:
        im = imread_u(p)
        if im is None:
            fails.append(("R0", f"{char}/{os.path.basename(p)}：读取失败", ""))
            continue
        h, w = im.shape[:2]
        fv, dv = emb_of(im)
        recs.append({
            "file": os.path.basename(p), "path": p, "w": w, "h": h,
            "vec_face": fv, "vec_dino": dv,
            "chan": "face" if fv is not None else "dino",
            "variant": any(m in os.path.basename(p) for m in VARIANT_MARK),
            "hallu": halluc_score(im),
            "color": color_stat(im),
        })

    if not recs:
        return None
    recs_by_char[char] = recs

    # R2 图规格
    for r in recs:
        short, long_ = min(r["w"], r["h"]), max(r["w"], r["h"])
        if short < TH["min_side"]:
            warns.append(("R2", f"{char}/{r['file']}：短边 {short}px < {TH['min_side']}，放大后易糊",
                          f"{r['w']}×{r['h']}"))
        ratio = long_ / short
        if ratio > 2.2:
            infos.append(("R2", f"{char}/{r['file']}：长宽比 {ratio:.2f} 偏极端", f"{r['w']}×{r['h']}"))

    # 人脸检出率 → 通道判定（**唯一判定点**，R2 与 R4 共用，避免两处结论打架）
    face_n = sum(1 for r in recs if r["chan"] == "face")
    rate = face_n / len(recs)
    use_face = face_n >= 3 and rate >= TH["face_rate_min"]
    if use_face:
        chan_note = "人脸通道（ArcFace）"
    elif face_n:
        chan_note = (f"整体通道（DINOv2）—— 人脸仅检出 {face_n}/{len(recs)} 张"
                     f"（不足 3 张，无法做人脸判定）")
    else:
        chan_note = "整体通道（DINOv2）—— 未检出人脸"
    passes.append(("R2", f"{char}：{len(recs)} 张正式参考图，人脸检出 {face_n}/{len(recs)}"
                         f"（{rate:.0%}）→ 走{chan_note}",
                   f"规格示例 {recs[0]['w']}×{recs[0]['h']}"))

    # R3 幻觉文字（相对同角色中位数）
    med = float(np.median([r["hallu"] for r in recs]))
    for r in recs:
        if med > 0 and r["hallu"] > med * TH["hallu_ratio"] and r["hallu"] > TH["hallu_abs"]:
            warns.append(("R3", f"{char}/{r['file']}：高对比硬边密度 {r['hallu']:.0f}（中位 {med:.0f}）"
                                f" → 疑似幻觉文字/乱码，人工确认",
                          "判据同 _scan_band（Laplacian 99.5 分位）"))

    # R4 同角色跨图（留一法，**分通道**：人脸组内比 + 整体通道全体比）
    def loo_map(sub, key):
        ok = [r for r in sub if r[key] is not None]
        out = {}
        for i, r in enumerate(ok):
            others = [x[key] for j, x in enumerate(ok) if j != i]
            if not others:
                continue
            out[r["file"]] = cos(r[key], norm(np.mean(np.stack(others), axis=0)))
        return out

    m_dino, m_face = loo_map(recs, "vec_dino"), loo_map(recs, "vec_face")
    for r in recs:
        r["intra_dino"] = round(m_dino[r["file"]], 3) if r["file"] in m_dino else None
        r["intra_face"] = round(m_face[r["file"]], 3) if r["file"] in m_face else None

    # 主判罚通道（复用上面唯一的 use_face 判定）
    prim_key, prim = ("face", m_face) if use_face else ("dino", m_dino)
    w_th = TH["intra_warn_face"] if use_face else TH["intra_warn_dino"]
    f_th = TH["intra_fail_face"] if use_face else None      # 整体通道不判 FAIL
    by_file = {r["file"]: r for r in recs}
    excused = 0
    silhouette = (tier == "silhouette")
    for f, s in sorted(prim.items(), key=lambda x: x[1]):
        v = by_file[f]["variant"]
        if v:
            excused += 1
        if silhouette:
            continue          # 剪影级：不给脸，不判「是不是同一个人」（判据不适用，不是"通过"）
        if not v and f_th is not None and s < f_th:
            fails.append(("R4", f"{char}/{f}：与同角色其余图相似度 {s:.3f} < {f_th}"
                                f" → 这张脸不属于该角色", f"通道={prim_key}（留一法）"))
        elif s < w_th:
            if v:
                infos.append(("R4", f"{char}/{f}：相似度 {s:.3f}（**情绪/形态图**，脸部差异属预期内）",
                              f"通道={prim_key}；名字含 {'/'.join(m for m in VARIANT_MARK if m in f)}"))
            else:
                notes = "通道=" + prim_key + "（留一法）"
                if not use_face:
                    notes += "；整体通道受构图差异影响，只报 WARN 不判死"
                warns.append(("R4", f"{char}/{f}：与同角色其余图相似度偏低 {s:.3f}（< {w_th}）", notes))
    if silhouette:
        infos.append(("R4", f"{char}[{TIER_LABEL[tier]}]：**不适用**跨图身份一致性判据"
                            f"（不给脸 → 人脸通道无意义，整体通道只锁剪影轮廓）",
                      f"{len(recs)} 张；按出场级豁免，非「通过」也非「失败」"))
    elif prim:
        vals = list(prim.values())
        other_n = len(m_dino) if prim_key == "face" else len(m_face)
        passes.append(("R4", f"{char}：同角色跨图相似度[{prim_key}] 最小 {min(vals):.3f} / 均值 "
                             f"{float(np.mean(vals)):.3f}",
                       f"{len(vals)} 张参与留一法；另一通道样本 {other_n} 张"
                       + (f"；{excused} 张情绪/形态图已豁免" if excused else "")))
    nf = [r["file"] for r in recs if r["vec_face"] is None]
    if use_face and nf:
        infos.append(("R4", f"{char}：{len(nf)} 张检不到脸（对锁脸无贡献，仅锁服装/体型）",
                      "、".join(nf[:6])))
    return recs


def cross_char(recs_by_char, warns, fails, passes, infos):
    """R5 跨角色可分性 + R6 画风离散度（**分通道**求锚点）"""
    def anchors_of(key):
        out = {}
        for c, recs in recs_by_char.items():
            vs = [r[key] for r in recs if r[key] is not None]
            if len(vs) >= 2:
                out[c] = norm(np.mean(np.stack(vs), axis=0))
        return out

    def pairs_of(anchors):
        names = sorted(anchors)
        return sorted(((cos(anchors[a], anchors[b]), a, b)
                       for i, a in enumerate(names) for b in names[i + 1:]), reverse=True)

    a_dino, a_face = anchors_of("vec_dino"), anchors_of("vec_face")

    # 主判罚用整体通道（全体角色可比）；人脸通道单独报一行（若有 ≥2 个角色检到脸）
    ps = pairs_of(a_dino)
    if ps:
        worst, lowest = ps[0], ps[-1]
        if worst[0] > TH["impostor_fail_dino"]:
            fails.append(("R5", f"角色 {worst[1]} 与 {worst[2]} 参考图相似度 {worst[0]:.3f} > "
                                f"{TH['impostor_fail_dino']} → 视觉上几乎同一只/同一人",
                          "观众分不清谁是谁；建议拉开造型差异"))
        elif worst[0] > TH["impostor_warn_dino"]:
            warns.append(("R5", f"角色 {worst[1]} 与 {worst[2]} 参考图相似度偏高 {worst[0]:.3f}"
                                f"（> {TH['impostor_warn_dino']}）",
                          "跨集出现时可能被认成同一角色；整体通道，仅提示"))
        passes.append(("R5", f"跨角色可分[整体]：最高相似对 {worst[1]}↔{worst[2]} {worst[0]:.3f}"
                             f"（最低 {lowest[1]}↔{lowest[2]} {lowest[0]:.3f}）",
                       f"{len(ps)} 对，锚点 {len(a_dino)} 个（DINOv2）"))
    if len(a_face) >= 2:
        pf = pairs_of(a_face)
        w = pf[0]
        ev = (f"{len(pf)} 对，锚点 {len(a_face)} 个（ArcFace）"
              f"—— 人脸最像的两个角色最容易混淆")
        msg = (f"跨角色可分[人脸]：最高相似对 {w[1]}↔{w[2]} {w[0]:.3f}"
               f"（最低 {pf[-1][1]}↔{pf[-1][2]} {pf[-1][0]:.3f}）")
        if w[0] > TH["impostor_fail_face"]:
            fails.append(("R5", msg, ev))
        elif w[0] > TH["impostor_warn_face"]:
            warns.append(("R5", msg, ev))
        else:
            passes.append(("R5", msg, ev))
    else:
        infos.append(("R5", "人脸通道角色锚点不足 2 个，跨角色人脸可比性无法评估（兽形角色居多）", ""))

    # R6 画风离散：全角色色相/饱和统计
    hues, sats = [], []
    for c, recs in recs_by_char.items():
        for r in recs:
            hues.append(r["color"]["hue"])
            sats.append(r["color"]["sat"])
    if hues:
        hn = np.array(hues) * (2 * np.pi / 180)
        R = float(np.hypot(np.sin(hn).mean(), np.cos(hn).mean()))
        circ_std = float(np.sqrt(-2 * np.log(max(R, 1e-9))) * 180 / np.pi)
        sv = float(np.std(sats))
        passes.append(("R6", f"画风统计：色相圆标准差 {circ_std:.1f}°、饱和 std {sv:.1f}",
                       f"{len(hues)} 张图；离散度过大 = 参考图来自不同画风批次"))
        if sv > 45:
            warns.append(("R6", f"饱和度离散度 {sv:.1f} 偏大 → 参考图疑似混入不同画风批次", ""))
    return a_dino


# ────────────────────────── 标定 ──────────────────────────
def calib():
    recs_by_char = {}
    W, F, P, I = [], [], [], []
    for c in list_chars():
        check_char(c, recs_by_char, W, F, P, I)
    print("═" * 72)
    print("阶段 4 参考图集『阈值标定』——拿真实分布定阈值，不拍脑袋")
    print("═" * 72)
    intra_d, intra_f, face_rates = [], [], []
    for c, recs in recs_by_char.items():
        dv = [r["intra_dino"] for r in recs if r.get("intra_dino") is not None]
        fv = [r["intra_face"] for r in recs if r.get("intra_face") is not None]
        fr = sum(1 for r in recs if r["chan"] == "face") / len(recs)
        face_rates.append((fr, c))
        intra_d.extend(dv)
        intra_f.extend(fv)
        s = f"  {c:<6} n={len(recs):<3} 人脸率 {fr:>4.0%}"
        if dv:
            s += f"  DINOv2 min {min(dv):.3f}/均 {float(np.mean(dv)):.3f}"
        if fv:
            s += f"  ArcFace min {min(fv):.3f}/均 {float(np.mean(fv)):.3f}"
        print(s)
    # 跨角色（分通道）
    def anc(key):
        o = {}
        for c, recs in recs_by_char.items():
            vs = [r[key] for r in recs if r[key] is not None]
            if len(vs) >= 2:
                o[c] = norm(np.mean(np.stack(vs), axis=0))
        return o

    for key, tag in (("vec_dino", "DINOv2"), ("vec_face", "ArcFace")):
        A = anc(key)
        n = sorted(A)
        cross = [cos(A[a], A[b]) for i, a in enumerate(n) for b in n[i + 1:]]
        if cross:
            print(f"  跨角色[{tag}] 锚点：min {min(cross):.3f} / 中位 {np.median(cross):.3f}"
                  f" / max {max(cross):.3f}   (n={len(cross)}，锚点 {len(n)} 个)")
    print()
    if intra_d:
        print(f"  同角色跨图[DINOv2]：min {min(intra_d):.3f} / 中位 {np.median(intra_d):.3f}"
              f" / max {max(intra_d):.3f}   (n={len(intra_d)})")
    if intra_f:
        print(f"  同角色跨图[ArcFace]：min {min(intra_f):.3f} / 中位 {np.median(intra_f):.3f}"
              f" / max {max(intra_f):.3f}   (n={len(intra_f)})")
    print(f"  人脸检出率：max {max(face_rates)[0]:.0%}（{max(face_rates)[1]}）"
          f" / min {min(face_rates)[0]:.0%}（{min(face_rates)[1]}）")
    print()
    print("  → 标定建议：intra_fail 取『同角色 min』之下留余量；impostor_warn 取『跨角色 max』之上。")
    print()

    # ── 可直接粘贴的 TH 建议块（**标定脚本化**：不再靠人肉眼读数、手填阈值）──────
    # 余量规则固定下来，换集/换画风时重跑 --calib 即可复现同一套推导，避免"凭感觉改阈值"。
    def _r(x):
        return round(float(x), 3)

    sug = {}
    if intra_f:
        sug["intra_warn_face"] = _r(min(intra_f) - 0.02)     # 低于同角色最低者一点 → WARN
        sug["intra_fail_face"] = _r(min(intra_f) - 0.15)     # 再低一截才判"不是这个角色"
    if intra_d:
        sug["intra_warn_dino"] = _r(min(intra_d) - 0.02)
    # 跨角色：留 0.05 余量在"当前最高相似对"之上，避免刚标定完就误报
    for key, wkey, fkey in (("vec_dino", "impostor_warn_dino", "impostor_fail_dino"),
                            ("vec_face", "impostor_warn_face", "impostor_fail_face")):
        A = anc(key)
        n = sorted(A)
        cross = [cos(A[a], A[b]) for i, a in enumerate(n) for b in n[i + 1:]]
        if cross:
            sug[wkey] = _r(max(cross) + 0.05)
            sug[fkey] = _r(max(cross) + 0.15)
    print("  ┌─ 可直接粘贴进 TH 的建议值（余量规则固定：同角色 −0.02/−0.15、跨角色 +0.05/+0.15）─")
    for k, v in sug.items():
        cur = TH.get(k)
        flag = "" if cur is None or abs(float(cur) - v) < 0.02 else f"   ← 现值 {cur}（差距 >0.02，建议复核）"
        print(f"  │   \"{k}\": {v},{flag}")
    print("  └─ 用法：重跑 `gate_refset.py --calib` 后对照本块更新 TH；"
          "**换画风/换角色集必须重标定**（阈值与画风强相关）")
    return 0


# ────────────────────────── 主流程 ──────────────────────────
def main():
    ap = argparse.ArgumentParser(description="阶段 4：角色参考图集批量体检")
    ap.add_argument("--calib", action="store_true", help="只出分布，用于标定阈值")
    ap.add_argument("--char", help="只体检某个角色")
    ap.add_argument("--json", help="结构化结论输出路径")
    a = ap.parse_args()

    if a.calib:
        return calib()

    chars = [a.char] if a.char else list_chars()
    recs_by_char = {}
    W, F, P, I = [], [], [], []
    for c in chars:
        check_char(c, recs_by_char, W, F, P, I)
    anchors = cross_char(recs_by_char, W, F, P, I) if len(recs_by_char) > 1 else {}

    print("═" * 72)
    print(f"阶段 4 角色参考图集体检 ｜ {len(recs_by_char)} 个角色 / "
          f"{sum(len(v) for v in recs_by_char.values())} 张正式参考图")
    print("  ※ 参考图是整条链的输入：重出 1 张图 ≈ 1 分钟，重出 1 段视频 = 1.8–2.5 小时")
    print("═" * 72)
    for lvl, items in (("✗ FAIL", F), ("⚠ WARN", W), ("✓ PASS", P), ("· INFO", I)):
        for tag, msg, ev in items:
            print(f"  {lvl}  [{tag}] {msg}")
            if ev:
                print(f"           ↳ {ev}")
    print("─" * 72)
    print(f"FAIL {len(F)} ｜ WARN {len(W)} ｜ PASS {len(P)} ｜ INFO {len(I)}")
    print("阈值状态：已实测标定（2026-09-29，6 角色 / 30 张正式参考图）")
    if F:
        print("→ 拒收：参考图集有问题会污染下游全部镜头。先修图集，再出片。")

    if a.json:
        out = {
            "stage": 4, "chars": {},
            "thresholds": TH, "threshold_status": "待标定",
            "summary": {"FAIL": len(F), "WARN": len(W), "PASS": len(P), "INFO": len(I)},
            "results": [{"level": l, "rule": t, "msg": m, "evidence": e}
                        for l, arr in (("FAIL", F), ("WARN", W), ("PASS", P), ("INFO", I))
                        for t, m, e in arr],
        }
        for c, recs in recs_by_char.items():
            out["chars"][c] = [{"file": r["file"], "size": [r["w"], r["h"]],
                                "channel": r["chan"],
                                "intra_dino": r.get("intra_dino"),
                                "intra_face": r.get("intra_face"),
                                "hallu": round(r["hallu"], 1), "color": r["color"]}
                               for r in recs]
        if anchors:
            os.makedirs(os.path.dirname(ANCHOR_F), exist_ok=True)
            with open(ANCHOR_F, "w", encoding="utf-8") as w:
                json.dump({k: v.tolist() for k, v in anchors.items()}, w,
                          ensure_ascii=False, indent=2)
                w.write("\n")
            out["anchors_saved"] = ANCHOR_F
        with open(a.json, "w", encoding="utf-8") as w:
            json.dump(out, w, ensure_ascii=False, indent=2)
        print(f"结构化结论：{a.json}")
    return 2 if F else 0


if __name__ == "__main__":
    sys.exit(main())
