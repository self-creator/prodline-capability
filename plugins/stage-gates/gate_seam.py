#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
gate_seam.py —— 阶段 8a「拆段接缝一致性」（**同镜拆段之间**）

**为什么需要它**（2026-09-29）：
  E1 有 **8 个镜被拆成 2–4 段独立生成**（1-2 / 1-4 / 1-5 / 1-6 / 1-7 / 1-8 / 1-9 / 1-10），
  段与段之间**既不接力、也不共享首帧**，连续性靠 prompt 描述维持 —— 这就是接缝风险的来源。

  现有两道门禁都看不到它：
    · `qc_gate.py` 检**单段**（L1–L5）→ 结构上看不到"两段之间"；
    · `gate_film.py` 检**成片**，只查「黑场段」（L3），且它不知道"这条接缝是 1-4A→1-4B"。
  **接缝只在两段之间存在**，必须单独有工具、且要知道段边界才能定位。

**关于"镜头接龙"（P2-⑥，2026-09-29 裁定：不采用）**
  外部实践（`IvenKooLab/comfy-agent`）建议：抽前段末帧作后段首帧续拍（`return_last_frame`），
  声称比"各段独立生成、指望它们接得上"可靠。**本产线不采用**，理由是可验证的
  **接口互斥**，不是偏好：

    · 角色镜必须走 **Ref2VA**（`references`）锁角 —— 这是锁角色形态的**唯一正解**
      （1-5a 纯 prompt 锁角已**实测证伪**）；
    · Ref2VA 要求 `conditioning_mode="text"` 且**禁止** `start_image_path`（否则 HTTP 422）；
    · 接龙（首帧条件接力）要求 `conditioning_mode="first"`；
    · 二者**接口级互斥** —— `h3_shot.py` 已实现「Ref2VA 时忽略 `--start-image`」；
    · 弃 Ref2VA 换接龙 → 回到"文字描述压不住形态漂移"的坑。

  空镜 / 过场（`segmented`，无锁角需求）理论上可接龙，但首帧条件模式**同样会漂移**，
  所以**接不接龙都要过本门禁** —— 本脚本就是"接龙"的**替代方案**：
  **不改变生成方式，只把"接缝到底接得上吗"从"指望"变成"可验证"。**

**接缝有两种，判据必须分流（2026-09-29 实测推翻了初版一刀切判据）**：
  E1 抽帧人眼核实后发现：8 个"拆段"里**绝大多数不是"同一连续镜头分段"，而是"同一镜号内的多个镜头"**——
  例如 1-4A(主角) / 1-4B(小兽主角) 是分镜明写的「**节奏快切 2 个角度**」；
  1-9a(小兽主角) / 1-9b(主角) 是按口型纪律「**切到说话人**」拆的两个镜头。
  它们的色调本来就该**跳**（硬切），初版拿"色调必须连续"去判 → **3 条全是误报**。
  → 与「剧本可静帧 vs 逐场【静】」同源：**同一个"拆段"符号承载两种语义**。故按声明分流：

    CONT（连续拆段）—— 同一连续画面被切成 a/b/c。接缝**必须无感**。
        判据：色调连续（主）/ 亮度连续 / 任一侧不近黑场
    CUT （多角度硬切）—— 同一镜号内不同镜头。接缝**本就该跳**。
        判据：任一侧不近黑场 / **帧差不能极小**（声明了硬切却近乎同帧 → 漏拍或重复）

  类型是**声明**（`产线/seam_types.json`，须注明依据），门禁只做对照 —— 不自己猜。

判据（遵守铁律：判不定的事不报 FAIL）：
  FAIL —— 客观缺陷
      CONT 接缝色调**严重突变**（同一条被拆的连续镜头，色调不该差这么多 → 大概率不是同一画面）
  WARN —— 需人看一眼
      CONT 色调可见跳变 / 亮度跳变（闪白·闪黑）    CUT 声明硬切却近乎同帧
      两类：接缝任一侧近黑场
  INFO —— 指标记录
      CUT 的色调/亮度跳变（**期望之内**，仅记录）    CONT 帧差极小（连续镜头里静止，正常）
      SKIP 段对因素材缺失无法检查（**显式记录，不静默跳过**）

用法：
    P=_proj_mod().LATENTSYNC_ROOT.as_posix() + r"/.venv/Scripts/python.exe"
    "$P" gate_seam.py --ep 1
    "$P" gate_seam.py --ep 1 --types 产线/seam_types.json --strict

退出码：0 = 无 FAIL ｜ 1 = 用法/文件错误 ｜ 2 = 存在 FAIL（或 --strict 下有 WARN）
        **3 = 有盲区**（拆段缺素材，接缝没能检查 —— 「没检查」≠「通过」，不短路但须显式）
产物：<_seam>/E<ep>_seam.json + 控制台报告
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
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
import cv2

HERE = Path(__file__).resolve().parent
PROJ = Path(_proj_mod().PROJ.as_posix())

FFMPEG_CAND = [
    _proj_mod().H3_ROOT.as_posix() + r"/.h3-workbench/bin/ffmpeg.exe",
    _proj_mod().SOFT.as_posix() + r"/ffmpeg/ffmpeg.exe",
]
SPEED = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0

# 段名：<集>-<镜>[<后缀字母>]  例 1-4A / 1-5a / 1-2b / 1-10a / 1-2(无后缀=base)
SEG_RE = re.compile(r"^(\d+)-(\d+)([A-Za-z]?)$")
# 成片文件名：<段名>_<变体>.mp4
VID_RE = re.compile(r"^(.+?)_(红果规格|raw|无原声)\.mp4$")
# 静帧槽（`*_静帧.png`）。这类槽在装配时按"静帧保持 N 秒"变成画面，
# **不能**用视频帧比对判其接缝；但必须**显式列出**，否则它在接缝检查里完全隐形。
STILL_RE = re.compile(r"^(?P<seg>\d+-\d+[A-Za-z]?)_静帧\.png$")
# 非正式段（试验/参考/探针/废弃版本）——不参与接缝配对
NOISE = ("cond", "ref", "probe", "superseded")

TH = {
    "tone_fail": 0.62,    # 色调余弦 < 此 → 同一镜头色调不该差这么多 → FAIL
    "tone_warn": 0.87,    # < 此 → 可见跳变 → WARN
    "lum_warn": 0.40,     # 亮度差（0–1）> 此 → 闪白/闪黑 → WARN
    "still_diff": 0.008,  # 帧差（0–1）< 此 → 接缝处近乎静止 → INFO
    "dark": 0.055,        # 末/首帧亮度 < 此 → 近黑场 → WARN
}


def _find(cands, name):
    for c in cands:
        if Path(c).is_file():
            return c
    raise SystemExit(f"[ERR] 找不到 {name}：{cands}")


def _rp(p: str) -> Path:
    """**输入**路径解析：先按 cwd，再按项目根 —— 修掉从 产线/ 跑相对路径落到项目外的老坑。"""
    q = Path(p)
    if q.is_absolute():
        return q
    if q.exists():
        return q
    return PROJ / p


def _rp_out(p: str) -> Path:
    """**输出**路径解析：相对路径一律挂 cwd（输出目录常尚不存在，不能用 exists 探测，
    否则会误落到项目根 —— 2026-09-29 实测踩到）。"""
    q = Path(p)
    return q if q.is_absolute() else (Path.cwd() / q)


# ── 通道：色调签名（与 gate_scene.tone_sig 同一实现，保证判据口径一致） ──
def tone_sig(img):
    """归一化直方图拼接（H 12 / S 6 / V 8）。用直方图而非均值：均值对"人物占比"敏感，
    直方图对构图变化鲁棒。"""
    small = cv2.resize(img, (128, 128), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    h = cv2.calcHist([hsv], [0], None, [12], [0, 180]).flatten()
    s = cv2.calcHist([hsv], [1], None, [6], [0, 256]).flatten()
    v = cv2.calcHist([hsv], [2], None, [8], [0, 256]).flatten()
    v = v / (v.sum() + 1e-9)
    h = h / (h.sum() + 1e-9)
    s = s / (s.sum() + 1e-9)
    return np.concatenate([h, s, v]).astype(np.float32)


def tone_sim(a, b):
    """归一化直方图余弦相似度（∈[0,1]）"""
    return float(np.dot(a, b))


def lum(img):
    """画面亮度（0–1）"""
    return float(cv2.cvtColor(img, cv2.COLOR_BGR2HSV)[:, :, 2].mean() / 255.0)


def _grab(ffmpeg, video: Path, out_png: Path, at_end: bool) -> bool:
    """抽首帧 / 末帧。末帧用 -sseof 从结尾回退 0.12s 抽一帧。"""
    if at_end:
        args = [ffmpeg, "-y", "-sseof", "-0.12", "-i", str(video),
                "-vf", "scale=256:256", "-vframes", "1", str(out_png)]
    else:
        args = [ffmpeg, "-y", "-i", str(video),
                "-vf", "scale=256:256", "-vframes", "1", str(out_png)]
    r = subprocess.run(args, capture_output=True, creationflags=SPEED)
    return r.returncode == 0 and out_png.is_file() and out_png.stat().st_size > 0


# ── 段名解析与配对 ──
def parse_seg(name: str):
    """'1-4A' → (1, 4, 1, '1-4A')；'1-2' → (1, 2, 0, ...)。返回 None 表示非正式段。"""
    low = name.lower()
    if any(n in low for n in NOISE):
        return None
    m = SEG_RE.match(name)
    if not m:
        return None
    ep, no, suf = int(m.group(1)), int(m.group(2)), m.group(3)
    order = 0 if not suf else (ord(suf.upper()) - ord("A") + 1)
    return ep, no, order, name


def scan_segments(shots_dir: Path, ep: int):
    """扫描成片目录（含 clean/ 子目录），返回 {段名: 视频路径}。
    同段多版本时优先级：红果规格 > raw > 无原声。"""
    pri = {"红果规格": 0, "raw": 1, "无原声": 2}
    best: dict[str, tuple[int, Path]] = {}
    files = list(shots_dir.glob("*.mp4"))
    sub = shots_dir / "clean"
    if sub.is_dir():
        files += list(sub.glob("*.mp4"))
    for f in files:
        m = VID_RE.match(f.name)
        if not m:
            continue
        seg, variant = m.group(1), m.group(2)
        p = parse_seg(seg)
        if not p or p[0] != ep:
            continue
        r = pri[variant]
        if seg not in best or r < best[seg][0]:
            best[seg] = (r, f)
    return {k: v[1] for k, v in best.items()}


def scan_declared(shots_dir: Path, ep: int):
    """**已排产段**：存在 prompt 文件即视为已声明（用于把"声明了却没出片"显式化）。
    段名从 `prompt_<seg>[_备注].txt` 里取 —— prompt 文件是排产的直接证据。
    注意：段名要**先剥扩展名再剥备注**（`prompt_1-10a.txt` → `1-10a`，不是 `1-10a.txt`）。"""
    out = set()
    for f in shots_dir.glob("prompt_*"):
        if not f.is_file():
            continue
        rest = f.name[len("prompt_"):]
        seg = rest.split("_")[0].split(".")[0].strip()
        p = parse_seg(seg)
        if p and p[0] == ep:
            out.add(seg)
    return out


def scan_stills(shots_dir: Path, ep: int) -> dict:
    """扫描静帧槽 `*_静帧.png`（排除 `.orig.` 备份）。

    **为什么必须显式列出**：静帧槽既不进 `scan_segments`（它不是 mp4），也不进
    `scan_declared`（不是 prompt），于是此前在接缝检查里**彻底隐形** ——
    违反项目「盲区显式化」原则。列出后至少能：① 让人知道哪些槽不适用视频接缝判据；
    ② 检测"同镜号既有静帧又有视频"（可能是重复/分工不明）。
    """
    out = {}
    for f in shots_dir.glob("*_静帧.png"):
        m = STILL_RE.match(f.name)
        if not m:
            continue
        p = parse_seg(m.group("seg"))
        if p and p[0] == ep:
            out[m.group("seg")] = f
    return out


def queue_segments(qpath: Path) -> set:
    """从队列 JSON 读**权威段清单**（`shots[].shot`）。

    为什么需要它：`scan_declared` 靠 `prompt_*.txt` 推断已排产段，
    一旦 prompt 文件被清理/归档，声明对账就失效。队列 JSON 是排产的**原始记录**，更权威。
    """
    try:
        raw = json.loads(qpath.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return set()
    arr = raw if isinstance(raw, list) else (raw.get("shots") or raw.get("queue") or [])
    out = set()
    for s in arr:
        if isinstance(s, dict) and s.get("shot"):
            out.add(str(s["shot"]))
    return out


def build_pairs(segs: dict, declared: set):
    """同镜号分组 → 按后缀序排 → 相邻成对。
    分组用 **素材段 ∪ 已声明段** —— 这样"声明了却没出片"的段也会进组并被显式报为盲区。
    返回 (pairs, isolated, groups)：
      pairs    = [(镜号, 段A, 段B), ...]  只有 ≥2 段且相邻两段都有素材
      isolated = [(镜号, [段...], 原因)]  拆了段但无法配对（缺素材）
      groups   = {镜号: [段名...]}        全部拆段分组
    """
    groups: dict[tuple[int, int], list] = {}
    for name in set(segs) | set(declared):
        p = parse_seg(name)
        if p:
            groups.setdefault((p[0], p[1]), []).append((p[2], name))
    pairs, isolated, allgroups = [], [], {}
    for k, lst in sorted(groups.items()):
        lst.sort()
        names = [n for _, n in lst]
        shot = f"{k[0]}-{k[1]}"
        allgroups[shot] = names
        if len(names) < 2:
            continue
        got = [n for n in names if n in segs]
        if len(got) < 2:
            miss = [n for n in names if n not in segs]
            isolated.append((shot, names, f"缺素材：{'、'.join(miss)}"))
            continue
        for a, b in zip(got, got[1:]):
            pairs.append((shot, a, b))
    return pairs, isolated, allgroups


def main():
    ap = argparse.ArgumentParser(description="拆段接缝一致性校验（同镜拆段之间）")
    ap.add_argument("--ep", type=int, required=True, help="集号，如 1")
    ap.add_argument("--shots-dir", default=None, help="成片段目录，默认 成片/E<ep>")
    ap.add_argument("--json-dir", default=None, help="报告落盘目录，默认 产线/_seam")
    ap.add_argument("--strict", action="store_true",
                    help="有 WARN 也返回 rc=2（默认只有 FAIL 才 rc=2）")
    ap.add_argument("--types", default=None,
                    help="接缝类型声明 json（CONT/CUT），默认 产线/seam_types.json")
    ap.add_argument("--queue", default=None,
                    help="队列 JSON（**权威段清单**；prompt_*.txt 被清理后声明对账仍可用）")
    a = ap.parse_args()

    tpath = _rp(a.types) if a.types else (PROJ / "产线" / "seam_types.json")
    typ = {}
    if tpath.is_file():
        raw = json.loads(tpath.read_text(encoding="utf-8"))
        typ = {k: (v.get("type") if isinstance(v, dict) else v)
               for k, v in raw.items() if not k.startswith("_")}

    ffmpeg = _find(FFMPEG_CAND, "ffmpeg")
    shots_dir = _rp(a.shots_dir) if a.shots_dir else (PROJ / "成片" / f"E{a.ep}")
    if not shots_dir.is_dir():
        print(f"[ERR] 成片段目录不存在：{shots_dir}", file=sys.stderr)
        return 1
    out_dir = _rp_out(a.json_dir) if a.json_dir else (_proj_mod().WORKSPACE / "_seam")
    out_dir.mkdir(parents=True, exist_ok=True)

    segs = scan_segments(shots_dir, a.ep)
    stills = scan_stills(shots_dir, a.ep)
    declared = scan_declared(shots_dir, a.ep)
    qsrc = ""
    if a.queue:
        qp = _rp(a.queue)
        qs = queue_segments(qp)
        if qs:
            declared |= qs
            qsrc = f"＋队列 {qp.name}（{len(qs)} 段）"
    pairs, isolated, groups = build_pairs(segs, declared)
    multi = {k: v for k, v in groups.items() if len(v) >= 2}

    print(f"═══ 阶段 8a 拆段接缝一致性 · E{a.ep} ═══")
    print(f"素材目录：{shots_dir}")
    if typ:
        print(f"类型声明：{tpath}（{len(typ)} 组）")
    else:
        print(f"⚠ 未找到类型声明 {tpath} —— **本批接缝一律记 UNVERIFIED（未判定）**，rc≥3。")
        print("   （旧版只警告、不改 rc，会让「该跳的没跳」被读成「连续正常」＝ 假绿）")
    print(f"扫到正式段 {len(segs)} 个；已排产声明段 {len(declared)} 个{qsrc}")
    print(f"拆段镜 {len(multi)} 个（{sorted(multi)}）")
    print(f"可检查接缝 {len(pairs)} 条；因缺素材无法配对 {len(isolated)} 组")

    # ---------- 静帧槽（盲区显式化）----------
    if stills:
        print(f"\n静帧槽 {len(stills)} 个：{sorted(stills)}")
        print("  ⚠ 静帧槽**不适用**视频帧接缝判据（静帧不是 mp4）—— 此处只显式列出，不代表已检")
        clash = []
        for s in sorted(stills):
            ps = parse_seg(s)
            if not ps:
                continue
            same = [n for n in segs if (lambda q: q and q[0] == ps[0] and q[1] == ps[1])(parse_seg(n))]
            if same:
                clash.append(f"静帧[{s}] 与视频段{sorted(same)}")
        if clash:
            print(f"  ⚠ 同镜号同时存在静帧与视频段 {len(clash)} 处 → "
                  f"{clash}（装配时注意勿重复占用同一槽）")
    print()

    tmp = Path(tempfile.mkdtemp(prefix="seam_"))
    rows, nf, nw, ni, nunv = [], 0, 0, 0, 0
    checked_shots = {s for s, _, _ in pairs}

    for shot, na, nb in pairs:
        va, vb = segs[na], segs[nb]
        pa, pb = tmp / f"{na}_last.png", tmp / f"{nb}_first.png"
        if not _grab(ffmpeg, va, pa, at_end=True) or not _grab(ffmpeg, vb, pb, at_end=False):
            rows.append((shot, na, nb, "SKIP", "抽帧失败（素材不可读）", None))
            ni += 1
            continue
        A = cv2.imread(str(pa))
        B = cv2.imread(str(pb))
        if A is None or B is None:
            rows.append((shot, na, nb, "SKIP", "抽帧产物不可读", None))
            ni += 1
            continue
        ts = tone_sim(tone_sig(A), tone_sig(B))
        la, lb = lum(A), lum(B)
        dv = abs(la - lb)
        ga = cv2.cvtColor(A, cv2.COLOR_BGR2GRAY).astype(np.float32)
        gb = cv2.cvtColor(B, cv2.COLOR_BGR2GRAY).astype(np.float32)
        dd = float(np.abs(ga - gb).mean() / 255.0)

        stype = typ.get(shot, "CONT")
        unk = shot not in typ
        msgs, st = [], "PASS"

        def bump(lv):
            nonlocal st
            # UNVERIFIED 排在 WARN 之上、FAIL 之下："没判定"比"可疑"更该被看见，
            # 但真正的 FAIL 仍然最重（判据铁律：FAIL 只留给客观缺陷）。
            rank = {"PASS": 0, "INFO": 1, "WARN": 2, "UNVERIFIED": 3, "FAIL": 4}
            if rank[lv] > rank[st]:
                st = lv

        dark_a, dark_b = la < TH["dark"], lb < TH["dark"]
        still = dd < TH["still_diff"]

        if stype == "CUT":
            # 声明为多角度硬切 → 色调/亮度跳变是期望之内
            if ts < TH["tone_warn"] or dv > TH["lum_warn"]:
                bump("INFO")
                msgs.append(f"[CUT] 色调 {ts:.3f} / 亮度差 {dv:.3f}（硬切本就该跳，仅记录）")
            if still:
                bump("WARN")
                msgs.append(f"[CUT] 声明为硬切却两段近乎同帧（帧差 {dd:.4f}）→ 疑漏拍或重复，须核对")
            if dark_a or dark_b:
                bump("WARN")
                msgs.append(f"[CUT] 接缝一侧近黑场（{la:.3f} / {lb:.3f}）")
        else:  # CONT —— 连续拆段，接缝必须无感
            if ts < TH["tone_fail"]:
                bump("FAIL")
                msgs.append(f"[CONT] 色调严重突变（余弦 {ts:.3f} < {TH['tone_fail']}）"
                            f"→ 连续镜头不该差这么多，须人工比对")
            elif ts < TH["tone_warn"]:
                bump("WARN")
                msgs.append(f"[CONT] 色调可见跳变（余弦 {ts:.3f} < {TH['tone_warn']}）")
            if dv > TH["lum_warn"]:
                bump("WARN")
                msgs.append(f"[CONT] 亮度跳变 {dv:.3f}（{la:.3f} → {lb:.3f}）")
            if dark_a or dark_b:
                bump("WARN")
                msgs.append(f"[CONT] 接缝一侧近黑场（{la:.3f} / {lb:.3f}）")
            if not msgs and still:
                bump("INFO")
                msgs.append(f"[CONT] 接缝帧差极小 {dd:.4f}（连续镜头内静止，正常）")

        if not msgs:
            msgs.append(f"接缝正常（色调 {ts:.3f} / 亮度差 {dv:.3f} / 帧差 {dd:.4f}）")
        if unk:
            # ⭐ **缺声明 = 判据无根据**（2026-10-01 三模型交叉复检一致指出，属真缺陷）。
            #    旧版只 print 一句警告、**不影响 rc** —— 于是"按 CONT 判过了"被当成
            #    "验证通过"。而声明表缺失时，本应 CUT 的接缝按 CONT 判会**假绿**：
            #    "该跳的没跳"（疑漏拍/重复）被读成"连续镜头正常"。
            #    ⇒ 缺声明一律记 UNVERIFIED，与"配对失败 / 整组缺素材"**同权** → rc≥3。
            bump("UNVERIFIED")
            msgs.append("（⚠ 无类型声明 → **本接缝未判定**，请补 产线/seam_types.json）")
        if st == "FAIL":
            nf += 1
        elif st == "UNVERIFIED":
            nunv += 1
        elif st == "WARN":
            nw += 1
        rows.append((shot, na, nb, st, f"{stype}｜" + "；".join(msgs),
                     {"tone": round(ts, 4), "lum": round(dv, 4), "diff": round(dd, 4)}))

    # ── 报告 ──
    print(f"{'接缝':<14}{'状态':<7}说明")
    print("─" * 96)
    for shot, na, nb, st, msg, _ in rows:
        print(f"{na} → {nb:<8} {st:<7}{msg}")

    # 拆段镜里「一条接缝都没检查到」的 → 显式列出盲区
    blind = [(s, groups[s]) for s in sorted(multi) if s not in checked_shots]
    seen = {s for s, _, _ in isolated}
    n_blind = len(isolated) + len([s for s, _ in blind if s not in seen])
    if isolated or blind:
        print("\n⚠ 未能检查的拆段（**盲区，非通过**）：")
        for shot, names, why in isolated:
            print(f"  · {shot}  段 {names} —— {why}")
        for s, names in blind:
            if s not in seen:
                print(f"  · {s}  段 {names} —— 段素材不全，无法配对")

    res = {
        "ep": a.ep, "shots_dir": str(shots_dir),
        "types_file": str(tpath), "types": typ,
        "n_segments": len(segs), "n_declared": len(declared),
        "n_split_shots": len(multi),
        "n_pairs": len(pairs), "FAIL": nf, "WARN": nw, "UNVERIFIED": nunv,
        "unchecked_pairs": ni, "blind_groups": n_blind,
        "unchecked": ni + n_blind,
        "stills": sorted(stills),
        "stills_note": "静帧槽不适用视频帧接缝判据，仅显式列出（不代表已检）",
        "groups": groups,
        "blind": [{"shot": s, "segments": names, "reason": why} for s, names, why in isolated],
        "seams": [
            {"shot": s, "type": typ.get(s) or "(未声明)", "a": na, "b": nb,
             "status": st, "msg": msg, "metrics": m}
            for s, na, nb, st, msg, m in rows
        ],
    }
    outp = out_dir / f"E{a.ep}_seam.json"
    outp.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"\n汇总：FAIL {nf} ／ WARN {nw} ／ **未判定 {nunv}**（缺接缝类型声明）"
          f" ／ 未检查 {ni + n_blind}（配对抽帧失败 {ni} + 整组缺素材 {n_blind}）")
    print(f"报告：{outp}")
    # 缺声明（nunv）与"未检查"同权：都是"内容未经判定"，不能算过。
    rc = 2 if nf else (2 if (a.strict and (nw or nunv)) else (3 if (ni + n_blind + nunv) else 0))
    return rc


if __name__ == "__main__":
    sys.exit(main())
