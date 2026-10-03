# -*- coding: utf-8 -*-
"""qc_gate.py —— 成片质检统一入口（L1–L5，全 CPU，不抢出片 GPU）

设计原则（见《E1质检体系_自动把关设计.md》）：
  能算的别问模型；判据必须带参照物；便宜的在前，贵的在后。
  L1–L5 全部可量化、可复现、可标定，合计约 20–40s/段，GPU 零占用。
  只有 L6（语义兜底）才动 VLM，且只判"一眼假"，本脚本不含（留接口）。

五道关：
  L1 规格    ffprobe：1080×1920 / fps≥25 / 码率≥5500kbps / 有音轨
  L2 完整性  OpenCV：静帧（帧差≈0）、黑帧、闪烁（亮度突变）
  L3 身份    人类 → gate_identity(ArcFace)；兽类 → gate_beast(DINOv2)
             —— 只对 manifest 里"本段该出现的角色"判（空镜/群像镜跳过）
  L4 口型    仅对"有台词"的段跑 gate_lipsync（SyncNet offset，|offset|≤1 帧）
  L5 文字    胸口带高频能量扫描（AI 幻觉乱码）→ 命中则建议/执行擦字

── 门状态语义（2026-09-29 新增：`QC_UNVERIFIED`）─────────────────────────
  四种状态**互不等价**，混为一谈是质检体系最常见的自欺：

    PASS        检了，合格。
    WARN        检了，有软信号（可上线，需人看一眼）。
    FAIL        检了，不合格 → 可直接接重出队列。
    SKIP        该关**对本段不适用**（如无台词段不判口型）→ 合法，不是问题。
    UNVERIFIED  **该检却没检成** —— 缺输入 / 缺依赖 / 门禁自身异常。

  ⚠️ 为什么必须把 UNVERIFIED 单列：**「没检查」既不等于「通过」，也不等于「警告」**。
    过去门禁自身异常时我们返回 WARN —— 那是错的：WARN 会被当成"检过且有软问题"，
    于是"根本没检"这件事在报告里**完全不可见**，上线时无人知道哪几段其实是盲区。
    外部 QC 实践同样把「未检查」列为独立门状态。

  落点：门禁异常（except）→ UNVERIFIED；视频缺件 → UNVERIFIED（缺件 ≠ 检过不合格）。
  段级 verdict 优先级：**FAIL > UNVERIFIED > WARN > PASS**。

产出：
  <outdir>/<段>_qc.json   —— 结构化结论（含各关指标 + reasons）
  <outdir>/<段>_qc.png    —— contact sheet（抽 6 帧横排），人能一眼看完
  <outdir>/_qc_summary.json / _qc_todo.md —— 汇总 + **待检清单**（UNVERIFIED 项）
退出码：0 = 全 PASS（WARN/SKIP 不算失败）；2 = 存在 FAIL（可直接接重出队列）；
        3 = 存在 UNVERIFIED（**盲区**，需补检或补件）—— **仅当显式带 `--strict-unverified`**，
        默认仍为 0，以免在跑的旧调用方（把非 0 一律当 FAIL）误判「未验证」为「不合格」。

用法：
  python qc_gate.py --shot 1-3
  python qc_gate.py --shots 1-1,1-2b,1-3 --json-dir 成片/E1/_qc
  python qc_gate.py --all --manifest shots_manifest.json
  python qc_gate.py --shot 1-3 --erase          # 命中乱码时直接调 erase_text.py 擦除
环境：<SOFT>/LatentSync/.venv/Scripts/python.exe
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
import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
PROJ = Path(_proj_mod().PROJ.as_posix())
E1 = PROJ / "成片" / "E1"
MANIFEST = PROJ / "产线" / "shots_manifest.json"

FFPROBE_CANDS = [
    _proj_mod().H3_ROOT.as_posix() + r"/.h3-workbench/bin/ffprobe.exe",
    _proj_mod().SOFT.as_posix() + r"/ffmpeg/ffprobe.exe",
]
VSR_PY = _proj_mod().VSR_ROOT.as_posix() + r"/.venv/Scripts/python.exe"

# ---------------- 阈值（全部来自实测标定，勿凭感觉改） ----------------
TH = {
    "width": 1080, "height": 1920,
    "fps_min": 25.0,
    "kbps_min": 5500.0,
    "static_diff": 0.60,      # 相邻帧平均绝对差（仅作参考指标，不再用做静帧判据）
    "static_changed_pct": 0.50,  # 【静帧判据】相邻帧有效变化像素占比(%) < 此值 → 静帧
    #   ↑ 2026-09-29 实测：帧差"均值"对说话特写极不敏感（嘴部只占几个像素）——
    #     1-2b（主角说话）帧差均值 0.498 被误判静帧，但变化像素占比实为 3.23%（正常）。
    #     各段实测：1-2b 3.23 / 1-3 7.86 / 1-9a 7.72 / 1-6b 5.53 / 1-5a 25.1 / 1-4A 37.1；
    #     真死帧该值 ≈ 0 → 阈值 0.5% 有 6 倍余量。
    "black_ratio": 0.50,      # 近黑帧占比超此值 → 死片
    "flicker_p95": 60.0,      # 亮度一阶差 p95 超此值 → 闪烁（WARN，不直接 FAIL）
    "text_band": (0.65, 0.91),  # 胸口带（对应 640 高的 y=420–580）
    "text_mult": 1.6,          # 高频能量 > 中位 × 1.6 → 粗筛超阈帧
    "stroke_max_cc": 0.05,     # 笔画性精筛：单连通域面积占比 > 5% band = 纹样而非文字
    "id_pass_t": 0.60, "id_impostor_t": 0.35, "id_intra_t": 0.85,  # 人类（实测标定）
    # 兽类（DINOv2，2026-09-29 实测标定）：
    #   · 与锚点相似度【均值】：该出现小兽主角 0.47~0.74，不该出现 0.11~0.25 → PASS_T = 0.35
    #     用均值不用 min：中景/门缝镜里个别帧天然低分（1-9a 的 sim_min 为负值，纯误报）
    #   · 段内一致性【均值】：兽类特写常态 0.97~0.99 → 但中景/推镜镜会自然降到 0.79
    #     （1-9a 门缝中景实测 0.788），故兽类阈值取宽松的 0.70：
    #     DINOv2 全图嵌入的一致性主要反映"构图/光影是否稳定"，不是身份本身；
    #     严判段内漂移交给人类角色的 ArcFace（实测 0.92~0.98 很干净），兽类只做粗筛。
    "beast_pass_t": 0.35, "beast_intra_t": 0.70,
    "beast_view": "full",
    # ── L4 口型：判据用「相对基线」而非绝对值（2026-09-29 实测）──
    #   H3 生成产物**本身带约 2~3 帧音画偏移**（画面超前于音轨），实测：
    #     1-2b  raw=-2.0 / 红果规格=-2.0      1-4A  raw=-3.0 / 红果规格=-2.0
    #   → 是链路固有偏差（raw 与后处理产物一致 ⇒ 重出无法改善），测量抖动 ±1 帧。
    #   故判据 = |offset − bias| ≤ tol；这 2 帧应在装配/口型环节统一补偿。
    #   ⚠ 配音（音轨重新生成、口型重对）之后，应把 lip_bias_frames 归零、tol 收回 1，
    #     改回绝对判据 —— 那时音画本就该是严格对齐的。
    "lip_offset_max": 1,
    "lip_bias_frames": -2.0,
    "lip_bias_tol": 2.0,
}


def find_ffprobe():
    for c in FFPROBE_CANDS:
        if os.path.exists(c):
            try:
                p = subprocess.run([c, "-version"], capture_output=True, text=True, timeout=20)
                if p.returncode == 0:
                    return c
            except Exception:
                pass
    raise RuntimeError("未找到可用 ffprobe")


FFPROBE = find_ffprobe()


def ffprobe_json(path):
    p = subprocess.run([FFPROBE, "-v", "error", "-show_streams", "-show_format",
                        "-of", "json", str(path)],
                       capture_output=True, text=True, timeout=60)
    return json.loads(p.stdout or "{}")


# ---------------- L1 规格 ----------------
def _rate(raw) -> float | None:
    """把 ffprobe 的 `num/den` 有理数解析成**有限**浮点；解析不出/非有限返回 None。

    ⚠ 为什么要 `math.isfinite`：`1e400/1` → inf、`nan/1` → nan，而 `inf < 25` 与
      `nan < 25` **都是 False** ⇒ 只写"小于下限才报错"的判据会**静默放行**一张
      帧率根本读不出来的片子（fail-open）。⇒ 只认有限数值。
    """
    try:
        n, _, dn = str(raw or "").partition("/")
        val = float(n) / float(dn or 1) if (n or dn) else 0.0
    except (ValueError, ZeroDivisionError, TypeError):
        return None
    return val if math.isfinite(val) else None


def _kbps(fmt: dict, streams: list) -> float | None:
    """码率（kbps）：先取容器级；**VBR / 部分封装常缺失** ⇒ 回退按各 stream 汇总。

    仍拿不到返回 **None**（= 不可得），由调用方标 UNVERIFIED ——
    「码率读不到」是**没检成**，不是"码率 0 所以不合格"，两者绝不能混。
    """
    raw = fmt.get("bit_rate")
    if raw and str(raw).strip().isdigit():
        return int(raw) / 1000.0
    tot = 0
    for s in streams:
        sb = s.get("bit_rate")
        if sb and str(sb).strip().isdigit():
            tot += int(sb)
    return tot / 1000.0 if tot else None


def l1_spec(path):
    d = ffprobe_json(path)
    streams = d.get("streams") or []
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    fmt = d.get("format", {})
    if not v:
        return {"status": "FAIL", "reasons": ["没有视频流"]}
    # ⚠ `r_frame_rate` 在 VFR / 部分封装里恒为 `0/1`（实测：读出来 fps=0 被误判 FAIL）
    #   ⇒ 无效时**回退** `avg_frame_rate`；两个都无效才判"不可解析"。
    fps = _rate(v.get("r_frame_rate"))
    if fps is None or fps <= 0:
        fps = _rate(v.get("avg_frame_rate"))
    fps_ok = fps is not None and fps > 0
    kbps = _kbps(fmt, streams)
    W, H = int(v.get("width") or 0), int(v.get("height") or 0)
    reasons, unverified = [], []
    if (W, H) != (TH["width"], TH["height"]):
        reasons.append(f"分辨率 {W}×{H} ≠ {TH['width']}×{TH['height']}")
    if not fps_ok:
        unverified.append(f"帧率不可解析（r_frame_rate={v.get('r_frame_rate')!r} / "
                          f"avg_frame_rate={v.get('avg_frame_rate')!r}）⇒ 未验证，不得当合格")
    elif fps < TH["fps_min"]:
        reasons.append(f"帧率 {fps:.2f} < {TH['fps_min']}")
    if kbps is None:
        unverified.append("码率不可得（容器与各 stream 均无 bit_rate）⇒ 未验证，不得当合格")
    elif kbps < TH["kbps_min"]:
        reasons.append(f"码率 {kbps:.0f}kbps < {TH['kbps_min']:.0f}kbps")
    if not a:
        reasons.append("无音轨")
    return {"status": "FAIL" if reasons else ("UNVERIFIED" if unverified else "PASS"),
            "reasons": reasons + unverified, "unverified": unverified,
            "width": W, "height": H, "fps": round(fps, 3) if fps_ok else None,
            "kbps": round(kbps, 1) if kbps is not None else None, "has_audio": bool(a),
            "nb_frames": int(v.get("nb_frames") or 0),
            "duration": float(fmt.get("duration") or 0)}


# ---------------- L2 完整性 ----------------
def l2_integrity(path):
    cap = cv2.VideoCapture(str(path))
    prev, diffs, changed, lums, nblack, n = None, [], [], [], 0, 0
    while True:
        ok, f = cap.read()
        if not ok:
            break
        g = cv2.cvtColor(cv2.resize(f, (160, 284)), cv2.COLOR_BGR2GRAY).astype(np.float32)
        lums.append(float(g.mean()))
        if float((g < 8).mean()) > 0.98:
            nblack += 1
        if prev is not None:
            d = np.abs(g - prev)
            diffs.append(float(d.mean()))
            changed.append(float((d > 3).mean() * 100))   # 有效变化像素占比(%)
        prev = g
        n += 1
    cap.release()
    if n == 0:
        return {"status": "FAIL", "reasons": ["读不到帧（文件损坏）"]}
    med_diff = float(np.median(diffs)) if diffs else 0.0
    med_changed = float(np.median(changed)) if changed else 0.0
    black_ratio = nblack / n
    p95_lum = float(np.percentile(np.abs(np.diff(lums)), 95)) if len(lums) > 2 else 0.0
    reasons, warns = [], []
    if med_changed < TH["static_changed_pct"]:
        reasons.append(f"疑似静帧：有效变化像素占比中位 {med_changed:.2f}% "
                       f"< {TH['static_changed_pct']}%（帧差均值 {med_diff:.2f} 仅参考）")
    if black_ratio > TH["black_ratio"]:
        reasons.append(f"近黑帧占比 {black_ratio:.2f} > {TH['black_ratio']}")
    if p95_lum > TH["flicker_p95"]:
        warns.append(f"亮度突变 p95 {p95_lum:.0f} > {TH['flicker_p95']}（闪烁嫌疑）")
    st = "FAIL" if reasons else ("WARN" if warns else "PASS")
    return {"status": st, "reasons": reasons + warns, "frames": n,
            "median_frame_diff": round(med_diff, 3),
            "median_changed_pct": round(med_changed, 2),
            "black_ratio": round(black_ratio, 3),
            "lum_jump_p95": round(p95_lum, 1)}


# ---------------- L3 身份 ----------------
def l3_identity(path, expected, kind):
    if not expected or kind == "none":
        return {"status": "SKIP", "reasons": ["空镜/群像镜，不做角色身份判定"],
                "note": "如需抓段内漂移，可对本段单跑 gate_beast.py"}
    try:
        if kind == "human":
            import gate_identity as gi
            anchors = gi.load_anchors()
            r = gi.check_shot(str(path), expected, anchors, n=12,
                              pass_t=TH["id_pass_t"], impostor_t=TH["id_impostor_t"],
                              intra_t=TH["id_intra_t"])
            # ⚠ 未知 verdict 一律落 **UNVERIFIED**，不落 WARN。
            #   WARN 会被读成"检过、有软问题"；而"门禁返回了个我不认识的值"其实是
            #   **这一关根本没检成**（未检查 ≠ 警告）。落 WARN 会让盲区在报告里隐形。
            _VMAP = {"PASS": "PASS", "FAIL": "FAIL",
                     "WARN": "WARN", "UNVERIFIED": "UNVERIFIED"}
            r["status"] = _VMAP.get(r.get("verdict"), "UNVERIFIED")
            if r.get("verdict") in _VMAP:
                r["reasons"] = r.get("reasons") or ([r.get("note")] if r.get("note") else [])
            else:
                r["reasons"] = [f"身份门禁返回未知 verdict {r.get('verdict')!r}"
                                f" ⇒ 按**未检查**处理（未检查 ≠ 警告）"]
            r["model"] = "ArcFace w600k_r50"
            return r
        import gate_beast as gb
        anchors = gb.load_anchors()
        r = gb.check_shot(str(path), expected, anchors, n=12,
                          pass_t=TH["beast_pass_t"], intra_t=TH["beast_intra_t"],
                          view=TH["beast_view"])
        # 同人类分支：未知 verdict ⇒ UNVERIFIED（未检查 ≠ 警告），见上方注释。
        r["status"] = (r["verdict"] if r.get("verdict") in ("PASS", "FAIL", "UNVERIFIED")
                       else "UNVERIFIED")
        if r["status"] == "UNVERIFIED" and r.get("verdict") != "UNVERIFIED":
            r["reasons"] = [f"兽类门禁返回未知 verdict {r.get('verdict')!r}"
                            f" ⇒ 按**未检查**处理（未检查 ≠ 警告）"]
        else:
            r["reasons"] = r.get("reasons") or ([r.get("note")] if r.get("note") else [])
        r["model"] = "DINOv2-small"
        return r
    except Exception as e:  # noqa: BLE001
        # ⚠️ 不是 WARN —— 门禁自身异常 = **这一关根本没检成**，属于盲区。
        #    WARN 会被读成"检过且有软问题"，让"没检"这件事在报告里彻底隐形。
        return {"status": "UNVERIFIED",
                "reasons": [f"身份门禁未完成（异常）：{type(e).__name__}: {e}"]}


# ---------------- L4 口型 ----------------
def l4_lipsync(path, shot):
    try:
        import gate_lipsync as gl
        # ⚠ work 目录必须纯 ASCII（用 shot 名，不用文件名）：文件名含中文（"…_红果规格"）时
        #   gate_lipsync 内部用 shell 调 ffmpeg 抽帧/抽音频会产出空文件 →
        #   下游 np.stack([]) 抛 `ValueError: need at least one array to stack`
        #   （2026-09-29 实踩：qc_gate 传中文 stem → 两段说话镜口型全 WARN，单跑则正常）
        work = os.path.join(_proj_mod().LATENTSYNC_ROOT.as_posix() + r"/_gate_tmp", f"qc_{shot}")
        r = gl.score(str(path), work, device="cpu")
        raw = float(r.get("offset") or 0.0)
        corr = raw - TH["lip_bias_frames"]
        r["offset_raw"] = raw
        r["offset_corrected"] = round(corr, 2)
        r["bias"] = TH["lip_bias_frames"]
        ok_face = float(r.get("face_rate") or 0) >= gl.TH_FACE_MIN
        ok_off = abs(corr) <= TH["lip_bias_tol"]
        r["status"] = "PASS" if (ok_face and ok_off) else "FAIL"
        why = []
        if not ok_face:
            why.append(f"检出人脸帧占比 {r.get('face_rate')} < {gl.TH_FACE_MIN}")
        if not ok_off:
            d = int(round(corr))
            why.append(f"偏离基线 {corr:+.1f} 帧超 ±{TH['lip_bias_tol']}"
                       f"（原始 offset {raw:+.1f}，基线 {TH['lip_bias_frames']:+.1f}）")
        r["reasons"] = why
        return r
    except Exception as e:  # noqa: BLE001
        # 同 L3：口型门禁跑不起来 = 本关未完成，不能报 WARN（WARN 会被当成"检过"）
        return {"status": "UNVERIFIED",
                "reasons": [f"口型门禁未完成（异常）：{type(e).__name__}: {e}"]}


def _stroke_like(gray_band):
    """判定 band 内的高频结构是否呈「文字笔画」特征 —— 孤立小连通域 + 分散分布。

    为什么需要第二级判据（2026-09-29 实锤）：
      仅用「高频能量超阈」会把**道具/服饰上的真实纹样**当乱码。1-9a（小兽主角扒门缝）胸前
      是带金色花纹与「福」字的红围兜 → 43 帧 (f108–154) 全被误报，实际画面完全正常。
    区分依据：
      · AI 幻觉伪汉字 = 高对比硬边、**孤立小块**、分散、背景多为平滑面
      · 服饰/道具纹样 = 连片、成规律、**单个连通域面积占比大**
    返回 (是否像文字, 连通域数, 最大连通域面积占比)
    """
    b = cv2.GaussianBlur(gray_band, (0, 0), 3.0)
    res = cv2.absdiff(gray_band, b).astype(np.float32)
    thr = max(10.0, float(res.mean() + 4 * res.std()))
    m = (res > thr).astype(np.uint8)
    n, _, stats, _ = cv2.connectedComponentsWithStats(m, 8)
    if n <= 1:
        return False, 0, 0.0
    areas = stats[1:, cv2.CC_STAT_AREA].astype(np.float64)
    A = float(gray_band.size)
    small = int((areas < 0.004 * A).sum())
    max_ratio = float(areas.max() / A)
    ok = (3 <= len(areas) <= 300) and max_ratio < TH["stroke_max_cc"] and small >= 3
    return bool(ok), int(len(areas)), round(max_ratio, 4)


# ---------------- L5 文字 ----------------
def l5_text(path):
    """高频能量粗筛 → 笔画性精筛（两级判据，降低道具纹样假阳）。"""
    cap = cv2.VideoCapture(str(path))
    n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    scores, bands = [], []
    while True:
        ok, f = cap.read()
        if not ok:
            break
        H = f.shape[0]
        y0, y1 = int(TH["text_band"][0] * H), int(TH["text_band"][1] * H)
        g = cv2.cvtColor(f[y0:y1, :], cv2.COLOR_BGR2GRAY)
        scores.append(float(np.percentile(np.abs(cv2.Laplacian(g, cv2.CV_32F)), 99.5)))
        bands.append(cv2.resize(g, (g.shape[1] // 2, g.shape[0] // 2)))  # 半分辨率存，省内存
    cap.release()
    if not scores:
        return {"status": "WARN", "reasons": ["读不到帧"]}
    s = np.array(scores)
    med = float(np.median(s))
    thr = med * TH["text_mult"]
    hot = [int(i) for i in np.where(s > thr)[0]]
    stroke = []
    for i in hot[:60]:
        ok, ncc, mr = _stroke_like(bands[i])
        if ok:
            stroke.append((i, ncc, mr))
    r = {"status": "PASS", "frames": n, "band_median": round(med, 1),
         "band_threshold": round(thr, 1), "hot_count": len(hot),
         "hot_frames": hot[:40], "stroke_frames": [i for i, _, _ in stroke][:40],
         "stroke_count": len(stroke), "reasons": []}
    if stroke:
        # ⚠️ 不判 FAIL、也不自动擦（2026-09-29 实锤）：
        #    1-9a 的「43 帧高频异常」经放大核查是**小兽主角胸前围兜上的金色纹样/福字装饰**，
        #    画面完全正常。道具/服饰上的真实文字与 AI 幻觉伪汉字在"高频小块"这一特征上
        #    **统计上无法区分** → 自动擦会把围兜纹样一起抹掉（LAMA 修复成一片模糊）。
        #    故降级为 WARN：给出待确认提示 + 生成放大举证图，由人一眼判定后再决定擦不擦。
        r["status"] = "WARN"
        r["reasons"] = [f"检出 {len(stroke)} 帧「文字样」高频块：f{stroke[0][0]}–f{stroke[-1][0]}"
                        f"（可能是 AI 幻觉乱码，也可能是道具/服饰上的真实纹样文字）"
                        f"→ 请看 <段>_band.png 放大图确认；确认是乱码再擦字"]
        f0, f1 = max(0, stroke[0][0] - 2), stroke[-1][0] + 2
        r["fix"] = (f"确认是乱码后擦字（不重出）：python erase_text.py --video <本片> "
                    f"--frames {f0}-{f1} --fast-det")
        r["stroke_frames"] = [i for i, _, _ in stroke][:40]
    elif hot:
        r["status"] = "WARN"
        r["reasons"] = [f"{len(hot)} 帧高频超阈但**未过笔画性检验** "
                        f"（多为服饰纹样/道具文字/场景细节，非幻觉乱码）"]
    return r


# ---------------- contact sheet ----------------
def contact_sheet(path, out_png, n=6, cols=6, w=200, idxs=None, labels=None, highlight=()):
    """抽帧拼图。**idxs/labels/highlight 用于让举证图与判据同源**。

    2026-09-30 血泪：L3 判据抽 12 帧、本图却固定抽 6 帧（0/30/61/92/123/154），
    恰好漏掉真正出问题的 f140 → 出现「报了 FAIL 却看不出问题」的错位。
    现在由调用方把 L3 的抽帧结果传进来，并把每帧的 intra/sim 标在图上、离群帧加框。
    """
    cap = cv2.VideoCapture(str(path))
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    want = [int(i) for i in idxs] if idxs else list(np.linspace(0, max(0, total - 1), n).astype(int))
    picks = []
    for i in want:
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(i))
        ok, f = cap.read()
        if ok:
            picks.append((int(i), f))
    cap.release()
    if not picks:
        return None
    cols = max(1, min(cols, len(picks)))
    rows = (len(picks) + cols - 1) // cols
    h = int(w * picks[0][1].shape[0] / picks[0][1].shape[1])
    canvas = np.zeros((rows * (h + 22), cols * w, 3), dtype=np.uint8)
    hl = set(int(i) for i in (highlight or ()))
    for k, (fi, f) in enumerate(picks):
        r, c = divmod(k, cols)
        t = cv2.resize(f, (w, h))
        y = r * (h + 22)
        canvas[y:y + h, c * w:(c + 1) * w] = t
        bar = (40, 40, 40)
        if fi in hl:
            bar = (60, 60, 210)                     # BGR≈红：离群帧
            cv2.rectangle(canvas, (c * w, y), ((c + 1) * w - 1, y + h - 1), (60, 60, 210), 2)
        cv2.rectangle(canvas, (c * w, y + h), ((c + 1) * w, y + h + 22), bar, -1)
        lb = (labels or {}).get(fi, "")
        cv2.putText(canvas, f"f{fi} {lb}".strip(), (c * w + 4, y + h + 16),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.38, (235, 235, 235), 1, cv2.LINE_AA)
    cv2.imencode(".png", canvas)[1].tofile(str(out_png))
    return str(out_png)


def band_sheet(path, out_png, frames, band=None, maxn=4, w=420):
    """把命中帧的「文字带」放大横排 —— 让人一眼判定是 AI 幻觉乱码还是道具/服饰文字。

    为什么必须有这张图：L5 的高频判据无法区分二者（1-9a 的围兜金纹被命中 43 帧）。
    举证成本 1 张图，比"误擦道具纹样"或"漏掉真乱码"都便宜。
    """
    band = band or TH["text_band"]
    if not frames:
        return None
    cap = cv2.VideoCapture(str(path))
    picks = []
    for i in frames[:maxn]:
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(i))
        ok, f = cap.read()
        if not ok:
            continue
        H, W = f.shape[:2]
        y0, y1 = int(band[0] * H), int(band[1] * H)
        g = f[y0:y1, :]
        picks.append((int(i),
                      cv2.resize(f, (w, int(w * H / W))),
                      cv2.resize(g, (w * 2, int(w * 2 * g.shape[0] / g.shape[1])))))
    cap.release()
    if not picks:
        return None
    cw = w * 2
    hh = max(a.shape[0] + b.shape[0] + 26 for _, a, b in picks)
    canvas = np.zeros((hh, cw * len(picks), 3), dtype=np.uint8)
    for k, (i, a, b) in enumerate(picks):
        x = k * cw
        canvas[:a.shape[0], x + (cw - a.shape[1]) // 2: x + (cw - a.shape[1]) // 2 + a.shape[1]] = a
        yy = a.shape[0] + 26
        canvas[yy:yy + b.shape[0], x:x + b.shape[1]] = b
        cv2.putText(canvas, f"f{i}", (x + 8, a.shape[0] + 18),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 255), 2, cv2.LINE_AA)
    cv2.imencode(".png", canvas)[1].tofile(str(out_png))
    return str(out_png)


# ---------------- 单段主流程 ----------------
def run_shot(shot, src, meta, outdir, do_erase=False):
    t0 = time.time()
    expected = (meta or {}).get("expected_char")
    kind = (meta or {}).get("kind", "none")
    speak = bool((meta or {}).get("speak"))
    print(f"\n════ {shot}  [{kind}/{expected or '空镜'}{'/说话' if speak else ''}]  {src.name}")
    res = {"shot": shot, "file": src.name, "expected_char": expected, "kind": kind,
           "speak": speak, "source": (meta or {}).get("char_source")}

    res["L1_spec"] = l1_spec(src)
    print(f"  L1 规格      {res['L1_spec']['status']:<10}"
          f" {res['L1_spec'].get('width')}×{res['L1_spec'].get('height')}"
          f" @{res['L1_spec'].get('fps')}fps {res['L1_spec'].get('kbps')}kbps")

    res["L2_integrity"] = l2_integrity(src)
    print(f"  L2 完整性    {res['L2_integrity']['status']:<10}"
          f" 帧差中位 {res['L2_integrity'].get('median_frame_diff')}"
          f"  亮度跳变p95 {res['L2_integrity'].get('lum_jump_p95')}")

    res["L3_identity"] = l3_identity(src, expected, kind)
    r3 = res["L3_identity"]
    if meta is None and r3.get("status") == "SKIP":
        # manifest 里没有本段 → 不知道该出现谁 → 身份关**未执行**（不是"不适用"）
        r3["status"] = "UNVERIFIED"
        r3["reasons"] = ["manifest 无本段记录 → 无法确定该出现谁，身份关未执行"]
    extra = ""
    if "sim_mean" in r3:
        extra = f" 与{expected} {r3['sim_min']}~{r3['sim_mean']}  段内 {r3.get('intra_min')}"
    print(f"  L3 身份      {r3['status']:<10} {extra}")

    if speak:
        res["L4_lipsync"] = l4_lipsync(src, shot)
        r4 = res["L4_lipsync"]
        print(f"  L4 口型      {r4['status']:<10} offset 原始 {r4.get('offset_raw')}"
              f" / 去基线后 {r4.get('offset_corrected')} 帧")
    else:
        res["L4_lipsync"] = {"status": "SKIP", "reasons": ["本段无台词，不判口型"]}
        print("  L4 口型      SKIP  本段无台词")

    res["L5_text"] = l5_text(src)
    r5 = res["L5_text"]
    print(f"  L5 文字      {r5['status']:<10} 超阈帧 {r5.get('hot_count')}"
          + (f"  ← {r5['reasons'][0]}" if r5.get("reasons") else ""))

    sheet = outdir / f"{shot}_qc.png"
    l3 = res.get("L3_identity") or {}
    # 举证图与 L3 判据**同源同帧**（含离群帧高亮 + 每帧 intra/sim 标注）
    contact_sheet(src, sheet,
                  idxs=l3.get("frames") or None,
                  labels=l3.get("frame_labels") or None,
                  highlight=l3.get("outlier_frames") or ())
    res["contact_sheet"] = sheet.name
    if r5.get("hot_count"):
        bp = outdir / f"{shot}_band.png"
        if band_sheet(src, bp, r5.get("stroke_frames") or r5.get("hot_frames") or []):
            res["band_sheet"] = bp.name
            print(f"  ⇢ 文字带举证图 {bp.name}（确认是乱码再擦，勿误擦道具纹样）")

    GATES = ("L1_spec", "L2_integrity", "L3_identity", "L4_lipsync", "L5_text")

    def _st(k):
        return res[k].get("status")

    fails = [k for k in GATES if _st(k) == "FAIL"]
    unver = [k for k in GATES if _st(k) == "UNVERIFIED"]
    warns = [k for k in GATES if _st(k) == "WARN"]
    # 优先级：FAIL > UNVERIFIED > WARN > PASS
    # 「没检查」既不等于「通过」，也不等于「警告」→ 必须自成一档，否则盲区在报告里隐形。
    res["verdict"] = ("FAIL" if fails else
                      "UNVERIFIED" if unver else
                      "WARN" if warns else "PASS")
    res["failed_gates"] = fails
    res["unverified_gates"] = unver
    res["warn_gates"] = warns
    res["elapsed_s"] = round(time.time() - t0, 1)
    if unver:
        print(f"  ⚠ 未验证关   {','.join(unver)}"
              f" ← {[x for g in unver for x in res[g].get('reasons', [])][:1]}")

    if do_erase and r5.get("hot_count"):
        res["erase"] = do_erase_exec(src, r5)
    (outdir / f"{shot}_qc.json").write_text(
        json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"  → {res['verdict']}  ({res['elapsed_s']}s)  "
          f"{','.join(fails) if fails else '无 FAIL'}")
    return res


def do_erase_exec(src, r5):
    """命中乱码 → 调 VSR 擦字（全 CPU，不重出）。输出 *_擦字.mp4，不覆盖原片。"""
    if not os.path.exists(VSR_PY):
        return {"status": "SKIP", "note": f"无 VSR 环境 {VSR_PY}"}
    hot = r5.get("hot_frames") or []
    if not hot:
        return {"status": "SKIP"}
    f0, f1 = max(0, hot[0] - 2), hot[-1] + 2
    out = src.with_name(src.stem + "_擦字.mp4")
    cmd = [VSR_PY, str(_proj_mod().plugin_file("erase_text.py")), "--video", str(src),
           "--out", str(out), "--frames", f"{f0}-{f1}", "--fast-det"]
    print(f"  ⇢ 调擦字：{os.path.basename(VSR_PY)} erase_text.py --frames {f0}-{f1}")
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    ok = p.returncode == 0 and out.exists()
    return {"status": "PASS" if ok else "FAIL", "out": out.name,
            "frames": f"{f0}-{f1}",
            "tail": (p.stdout or p.stderr or "")[-400:]}


def _rp(p) -> Path:
    """相对路径解析：**先 cwd，再项目根**。

    2026-09-29 修：从 `产线/` 跑 `--json-dir ../成片/E1/_qc` 时，旧写法
    `PROJ / p` 会拼成 `<项目根>/../成片/...` → 实际落到 `<上级目录>/成片/E1/`
    （**跑出项目外**），产物找不着还以为没生成。与 gate_prompt / gate_delivery 同类坑。
    """
    p = Path(p)
    if p.is_absolute():
        return p
    cc = Path.cwd() / p
    if cc.parent.exists():
        return cc.resolve()
    return (PROJ / p).resolve()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--shot")
    ap.add_argument("--shots")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--manifest", default=str(MANIFEST))
    ap.add_argument("--dir", default=str(E1))
    ap.add_argument("--suffix", default="_红果规格.mp4")
    ap.add_argument("--json-dir", default=None)
    ap.add_argument("--erase", action="store_true", help="命中乱码时直接调 erase_text.py 擦除")
    ap.add_argument("--strict-unverified", action="store_true",
                    help="存在 UNVERIFIED（未验证）项时用退出码 3 表示盲区。"
                         "**默认关闭**：退出码契约保持 0/2 不变，以免在跑的旧调用方"
                         "（把非 0 一律当 FAIL）把「未验证」误判成「不合格」而白白重出。"
                         "新调用方（run_queue）会显式带上本参数并从 JSON verdict 读结论。")
    a = ap.parse_args()

    man = {}
    mp = Path(a.manifest)
    if not mp.is_absolute():
        mp = HERE / mp
    if mp.exists():
        try:
            obj = json.loads(mp.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            obj = {}
            print(f"⚠ manifest {mp} 读不了/解析失败（{type(exc).__name__}: {exc}）"
                  f" → 将不做身份关，按空镜处理")
        # ⚠ 缺 `items` 键就 `["items"]` 会直接 KeyError 崩掉整个质检入口（守护进程
        #   的一次崩溃 = 该批次**全部**段落失去质检）⇒ 缺键/非列表都要**说清楚**后按空处理。
        items = obj.get("items", []) if isinstance(obj, dict) else obj
        if not isinstance(items, list):
            print(f"⚠ manifest {mp} 的 `items` 不是列表（{type(items).__name__}）"
                  f" → 按空处理，将不做身份关")
            items = []
        if isinstance(obj, dict) and "items" not in obj:
            # V3 复核（DeepSeek）：缺 `items` 键是 **manifest 格式错误**，不是"清单为空"——
            # 两者后续走的是完全不同的分支（配置错误 vs 无段可检），
            # 混在一起会把配置错误掩盖成"空跑退出 3"。
            print(f"✗ manifest {mp} **没有 `items` 键** —— manifest 格式错误（不是清单为空）",
                  file=sys.stderr)
            sys.exit(2)
        for x in items:
            if isinstance(x, dict) and x.get("shot"):
                man[x["shot"]] = x
    else:
        print(f"⚠ 缺 manifest {mp}（将不做身份关，按空镜处理）")

    names = []
    if a.shot:
        names.append(a.shot)
    if a.shots:
        names += [s.strip() for s in a.shots.split(",") if s.strip()]
    if a.all:
        names = [x["shot"] for x in man.values()] or names
    # ⭐ **空跑假绿**守卫：`--all` 且 manifest 缺失/为空时，旧实现跑 0 段然后 rc=0 ——
    #   "共 0 段 / 0 FAIL" 与"全部通过"**逐字同形**，下游会把它当绿。
    #   「一段都没检」是**没检成**，不是通过 ⇒ 按 UNVERIFIED 语义 rc=3。
    if not names:
        print(f"✗ 无段可检（--all={a.all} / manifest {mp} 命中 {len(man)} 段）"
              f" ⇒ 0 段 ⇒ 「没检」≠「通过」，退出码 3（UNVERIFIED）", file=sys.stderr)
        sys.exit(3)

    outdir = _rp(a.json_dir) if a.json_dir else _rp(Path(a.dir) / "_qc")
    outdir.mkdir(parents=True, exist_ok=True)

    results = []
    print(f"■ qc_gate：{len(names)} 段 | 输出 {outdir}")
    print(f"■ 判据：L1 ffprobe / L2 帧差 / L3 "
          f"{'ArcFace+DINOv2' if man else '跳过'} / L4 SyncNet offset / L5 高频带")
    shot_dir = _rp(a.dir)
    for s in names:
        src = shot_dir / f"{s}{a.suffix}"
        if not src.exists():
            alt = shot_dir / f"{s}_raw.mp4"
            src = alt if alt.exists() else src
        if not src.exists():
            print(f"\n⚠ {s} 文件不存在 → **未验证**（缺件，不是「检过不合规」）")
            results.append({"shot": s, "verdict": "UNVERIFIED",
                            "unverified_gates": ["FILE"],
                            "reasons": ["成片段缺失：未生成 / 未入队 / 路径不符"]})
            continue
        results.append(run_shot(s, src, man.get(s), outdir, do_erase=a.erase))

    nf = sum(1 for r in results if r.get("verdict") == "FAIL")
    nu = sum(1 for r in results if r.get("verdict") == "UNVERIFIED")
    nw = sum(1 for r in results if r.get("verdict") == "WARN")
    nok = len(results) - nf - nu - nw
    print(f"\n══ 汇总：{nok} PASS / {nw} WARN / {nu} **UNVERIFIED** / {nf} FAIL"
          f"（共 {len(results)} 段）")
    if nu:
        print(f"   ⚠ 有 {nu} 段存在**未验证**项 —— 「没检查」≠「通过」，"
              f"上线前必须补检或补件（见待检清单）")
    summary = outdir / "_qc_summary.json"
    summary.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"→ {summary}")

    # ── 待检清单：把 UNVERIFIED 项落成可执行的清单，而不是躺在 JSON 里 ──
    todo = outdir / "_qc_todo.md"
    lines = ["# 待检 / 待补件清单（QC_UNVERIFIED）", "",
             "> 「没检查」≠「通过」。以下项**必须补检或补件**后重跑 `qc_gate.py`，",
             "> 否则这一段是**未经质检的盲区**，不得计入\"已通过\"。", ""]
    if nu:
        lines += ["| 段 | 未验证关 | 原因 |", "|---|---|---|"]
        for r in results:
            if r.get("verdict") == "UNVERIFIED":
                g = r.get("unverified_gates") or [k for k in ("L1_spec", "L2_integrity",
                                                              "L3_identity", "L4_lipsync",
                                                              "L5_text")
                                                  if (r.get(k) or {}).get("status") == "UNVERIFIED"]
                why = ([x for k in g for x in (r.get(k) or {}).get("reasons", [])]
                       or r.get("reasons") or [])
                lines.append(f"| {r.get('shot')} | {'、'.join(g) or '—'} | {'；'.join(str(x) for x in why)[:120]} |")
    else:
        lines.append("（无 —— 本批次全部检查项均已实际执行）")
    todo.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"→ {todo}")

    for r in results:
        if r.get("verdict") == "FAIL":
            print(f"   ✗ {r['shot']}: {','.join(r.get('failed_gates', []))}"
                  f" ← {[x for g in r.get('failed_gates', []) for x in r[g].get('reasons', [])][:2]}")
    # 退出码：2 = 有 FAIL；3 = 有 UNVERIFIED 且开了 --strict-unverified；否则 0。
    # ⚠️ 默认不返回 3 —— 见 --strict-unverified 说明（在跑的旧调用方兼容）。
    sys.exit(2 if nf else (3 if (nu and a.strict_unverified) else 0))


if __name__ == "__main__":
    main()
