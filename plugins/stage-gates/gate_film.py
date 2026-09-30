#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
gate_film.py —— 阶段 8「成片级质检」（**观众唯一看到的东西**）

**为什么要有它**：`qc_gate.py` 检的是**单段**（L1–L5）。但观众看到的是**拼起来的成片**——
接缝黑场、总长丢帧、字幕错位、AI 标识漏掉、开头 3 秒是静止画面……**这些只在整片层面存在，
单段检查结构上覆盖不到**。这一层此前**完全没有检查**。

只用 ffmpeg 内建滤镜 + ffprobe，**不依赖任何 venv / cv2**，纯 CPU、零 API、不占 GPU，数十秒级。

判据（遵守铁律：判不定的事不报 FAIL）：

  FAIL —— 客观缺陷 / 合规硬项
      L1 规格不达红果线（1080×1920 / fps≥25 / 码率≥5500kbps / 必须有音轨）
      L2 成片实际时长与剧本/装配声明差 > 1s（**说明装配掉帧**，不是"差不多"）
      L3 检测到黑场段（红果把"伪动态/黑场凑时长"列为红线）
      L4 静态冻结片段 > 1.5s
      L6 **AI 标识缺失或覆盖不足**（2026-09-01 起强制，摘掉=合规事故）
      L7 片头 3 秒内出现冻结/黑场（开场钩子位置不能是静止画面）
  WARN —— 需人看一眼
      L4 冻结 0.6–1.5s     L5 对白过轻 / 有削波风险
      L6 字幕条数与配音清单不一致、首尾时间轴越界
  INFO —— 指标记录

用法：
    P="<HOME>/.workbuddy/binaries/python/versions/3.13.12/python.exe"
    "$P" gate_film.py --film 成片/E1/E1_粗剪.mp4 \\
        --subs 成片/E1/_subs/E1_dialogue.ass \\
        --dialogue 配音/E1_gptsovits/dialogue_manifest.json --expect-dur 86 --ep 1

退出码：0 = 无 FAIL | 1 = 用法/文件错误 | 2 = 存在 FAIL
产物：<_film_gate>/<影片名>_film.json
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
from pathlib import Path

HERE = Path(__file__).resolve().parent
FFPROBE_CAND = [
    _proj_mod().H3_ROOT.as_posix() + r"/.h3-workbench/bin/ffprobe.exe",
    _proj_mod().SOFT.as_posix() + r"/ffmpeg/ffprobe.exe",
]
FFMPEG_CAND = [
    _proj_mod().H3_ROOT.as_posix() + r"/.h3-workbench/bin/ffmpeg.exe",
    _proj_mod().SOFT.as_posix() + r"/ffmpeg/ffmpeg.exe",
]
SPEC = {"w": 1080, "h": 1920, "fps": 25.0, "kbps": 5500.0}
AI_LABEL_PAT = re.compile(r"(AI|人工智能|AIGC).{0,12}(辅助|生成|制作|标识|合成)")
SPEED = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0


def _find(cands: list[str], name: str) -> str:
    for c in cands:
        if Path(c).is_file():
            return c
    raise RuntimeError(f"未找到可用 {name}")


def run(cmd: list[str]) -> str:
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", creationflags=SPEED)
    return (p.stdout or "") + (p.stderr or "")


def probe(path: Path) -> dict:
    out = run([_find(FFPROBE_CAND, "ffprobe"), "-v", "quiet", "-print_format", "json",
               "-show_format", "-show_streams", str(path)])
    return json.loads(out)


def hms_to_s(t: str) -> float:
    h, m, s = t.split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)


# ── 字幕解析 ─────────────────────────────────────────────────────────────
def parse_subs(p: Path) -> list[dict]:
    """返回 [{start,end,text}]，支持 .ass/.srt。"""
    raw = p.read_text(encoding="utf-8", errors="replace")
    out = []
    if p.suffix.lower() == ".ass":
        for ln in raw.splitlines():
            if ln.startswith("Dialogue:"):
                parts = ln[len("Dialogue:"):].split(",", 9)
                if len(parts) < 10:
                    continue
                try:
                    st, en = hms_to_s(parts[1].strip()), hms_to_s(parts[2].strip())
                except Exception:
                    continue
                out.append({"start": st, "end": en, "text": parts[9].strip()})
    else:  # srt
        for blk in re.split(r"\n\s*\n", raw.strip()):
            ls = [x for x in blk.splitlines() if x.strip()]
            if len(ls) < 2 or "-->" not in ls[1]:
                continue
            a, b = ls[1].split("-->")

            def s(t):
                t = t.strip().replace(",", ".")
                h, m, sec = t.split(":")
                return int(h) * 3600 + int(m) * 60 + float(sec)
            out.append({"start": s(a), "end": s(b), "text": " ".join(ls[2:])})
    return out


def parse_stills(spec: str | None) -> list[tuple[float, float]]:
    """--declared-stills "15-17.2,26-29,34-39" → [(15,17.2),(26,29),(34,39)]"""
    out = []
    for part in (spec or "").split(","):
        part = part.strip()
        if not part:
            continue
        m = re.match(r"^([\d.]+)\s*[-~到]\s*([\d.]+)$", part)
        if m:
            out.append((float(m.group(1)), float(m.group(2))))
    return out


BLANK_STD = 8.0
"""灰度 std 低于此 = 画面信息量近似为零。判据同 gate_beast 的 MIN_INFO_STD。"""


def scan_blank(film: Path, fps: float = 2.0) -> list[tuple[float, float]]:
    """扫全片找「空槽 / 占位 / 纯色卡」段。

    **为什么必须单独做一项**（2026-09-29 实测踩出来的）：
      · 占位空槽**不是纯黑** —— 本项目是深灰蓝底 + 字幕，`blackdetect` 完全抓不到（L3 会误报 PASS）；
      · `freezedetect` 只能说明「画面不动」，**分不清「刻意的静帧设计」和「这段还没生成」**。
    实测 E1 字幕预览版：7 段「冻结」全部落在未生成段上，抽帧一看全是深色空屏 + 字幕。

    判据：缩成 64×36 灰度图后算 std，连续 ≥1s 低于 BLANK_STD 即判该段是空槽。
    """
    raw = subprocess.run(
        [_find(FFMPEG_CAND, "ffmpeg"), "-hide_banner", "-v", "error", "-i", str(film),
         "-vf", f"fps={fps},scale=64:36,format=gray", "-f", "rawvideo", "-"],
        capture_output=True).stdout
    fsz = 64 * 36
    n = len(raw) // fsz
    if n == 0:
        return []
    lows = []
    for i in range(n):
        b = raw[i * fsz:(i + 1) * fsz]
        m = sum(b) / fsz
        var = sum((x - m) ** 2 for x in b) / fsz
        if var ** 0.5 < BLANK_STD:
            lows.append(i)
    segs, run_len = [], 0
    for i in range(n + 1):
        if i < n and i in set(lows):
            run_len += 1
        else:
            if run_len >= int(fps):          # ≥1s 才算一段
                segs.append(((i - run_len) / fps, i / fps))
            run_len = 0
    return segs


def stills_from_script(sp: Path) -> tuple[list[tuple[float, float]], list[str], list[str]]:
    """从剧本**自动推算**「事前声明的静帧区间」。

    剧本每场写有：`**时长**：7s ｜ **景别**：中景 ｜ **槽 2 ｜【静帧+后】**`
    标记含「静」= 该场是刻意的静帧/静后处理。按场序累加时长即得时间轴
    （校验：剧本累加总长 = 成片总长；E1 两边都是 86s）。

    ⚠️ **声明必须来自剧本（事前意图）**，绝不能拿实测冻结区间回填 ——
    那是「检测到什么就声明什么」，等于把真问题洗白成「设计如此」。

    ── 两级声明语义（2026-09-29 裁定：原「两处声明打架」判定是误报）──────────
    剧本里同一个人写了两份东西，**它们不是同一层语义**：

      · 文字清单「**可静帧 + 后期补运动**：场 1、2、3、7、11、14」= **允许清单（上限）**
        —— 「可」= 允许，允许**不等于采用**。
      · 逐场标记 `**槽 N ｜【静帧+后】**`                            = **确定清单（制作指令）**
        —— 这份才是本门禁的声明来源（更细、更靠近镜头）。

    正确关系是 **确定 ⊆ 允许**。于是：
      · `确定 - 允许 ≠ ∅` → **真矛盾**（某场要静帧却没被允许）→ WARN，需人工核对
      · `允许 - 确定 ≠ ∅` → **正常**（允许静帧，但该场选了运动方案 —— 成本更高、观感更好）
        → INFO，仅记录，不是缺陷

    E1 实测：场 1、7 属后者（大远景 3s / 灯亮特写 3s，都做了实际运动），
    原判「打架」是**把「允许」误读成了「确定」**。
    """
    txt = sp.read_text(encoding="utf-8", errors="replace")
    stills, marks = [], []
    t, cur_no, cur_dur = 0.0, "", None
    for ln in txt.splitlines():
        m = re.match(r"^###\s*场\s*(\d+)", ln)
        if m:
            cur_no, cur_dur = m.group(1), None
            continue
        md = re.search(r"\*\*时长\*\*：\s*([\d.]+)\s*s", ln)
        if md and cur_dur is None:
            cur_dur = float(md.group(1))
            # ⚠️ 必须取**所有**【】再筛含「静」的：场 11 写作
            #    `**景别**：中景【不给脸】｜ **槽 13（1-8）｜【静+后】` ——
            #    只取第一个【】会拿到「不给脸」，静帧标记就被漏掉（实测踩过）。
            marks_in = re.findall(r"【([^】]*)】", ln)
            mark = next((x for x in marks_in if "静" in x), "")
            if mark:
                stills.append((round(t, 2), round(t + cur_dur, 2)))
                marks.append(f"场{cur_no} {t:.1f}–{t + cur_dur:.1f}s 【{mark}】")
            t += cur_dur

    notes = []
    # ⚠️ `(?<!不)` 不能省：剧本有「**必须出视频（不可静帧化）**：场 5…」一句，
    #    它含「可静帧」子串，不排开会把「不可静帧」的场次当成「可静帧」（实测踩过）。
    mm = re.search(r"(?<!不)可静帧[^\n]*?场\s*([\d、,，\s]+)", txt)
    if mm:
        listed = {x for x in re.findall(r"\d+", mm.group(1))}
        by_mark = {m2.group(1) for m2 in (re.match(r"场(\d+)", x) for x in marks) if m2}
        only_list = sorted(listed - by_mark, key=int)      # 允许但未采用 → 正常
        only_mark = sorted(by_mark - listed, key=int)      # 采用但未允许 → 真矛盾
        if only_mark:
            notes.append(("WARN",
                          f"逐场标记称场 {'、'.join(only_mark)} 做静帧，但「可静帧」清单未列入 —— "
                          f"**确定清单超出允许清单**，属真矛盾，须人工核对"))
        if only_list:
            notes.append(("INFO",
                          f"场 {'、'.join(only_list)} 在「可静帧」清单内但逐场未标【静】："
                          f"**允许静帧 ≠ 采用静帧** —— 该场选了运动方案（成本更高、观感更好），"
                          f"非缺陷，仅记录"))
    return stills, marks, notes


def check(film: Path, subs: Path | None, dialogue: list | None, expect_dur: float | None,
          stills: list[tuple[float, float]] | None = None,
          decl_notes: list | None = None) -> list[dict]:
    stills = stills or []
    R: list[dict] = []

    def add(level, rid, msg, ev=""):
        R.append({"level": level, "rule": rid, "msg": msg, "evidence": ev})

    # L0 静帧两级声明对账（剧本「可静帧」允许清单 vs 逐场【静】确定清单）
    for lv, msg in (decl_notes or []):
        add(lv, "L0", msg, "静帧两级声明对账：允许清单（上限） vs 确定清单（制作指令）")

    info = probe(film)
    v = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), None)
    a = next((s for s in info.get("streams", []) if s.get("codec_type") == "audio"), None)
    fmt = info.get("format", {})
    dur = float(fmt.get("duration") or (v or {}).get("duration") or 0)
    w, h = int((v or {}).get("width") or 0), int((v or {}).get("height") or 0)
    fr = (v or {}).get("r_frame_rate") or "0/1"
    num, den = (fr.split("/") + ["1"])[:2]
    fps = float(num) / float(den) if float(den or 1) else 0.0
    kbps = float(fmt.get("bit_rate") or 0) / 1000.0

    # ── L1 规格 ───────────────────────────────────────────────────────────
    bad = []
    if (w, h) != (SPEC["w"], SPEC["h"]):
        bad.append(f"分辨率 {w}×{h} ≠ {SPEC['w']}×{SPEC['h']}")
    if fps < SPEC["fps"] - 0.01:
        bad.append(f"帧率 {fps:g} < {SPEC['fps']:g}")
    if kbps and kbps < SPEC["kbps"]:
        bad.append(f"码率 {kbps:.0f}kbps < {SPEC['kbps']:.0f}kbps")
    if a is None:
        bad.append("**没有音轨**")
    if bad:
        add("FAIL", "L1", "规格不达红果线", "；".join(bad))
    else:
        add("PASS", "L1", f"规格达标：{w}×{h} / {fps:g}fps / {kbps:.0f}kbps / "
                          f"音轨 {a.get('codec_name')}")

    # ── L2 时长 ───────────────────────────────────────────────────────────
    if expect_dur:
        d = abs(dur - expect_dur)
        (add("FAIL", "L2", f"成片实际 {dur:.2f}s 与声明 {expect_dur:g}s 差 {d:.2f}s（>1s）",
             "装配掉帧或时间轴错位，不是「差不多」")
         if d > 1.0 else
         add("PASS", "L2", f"总时长 {dur:.2f}s，与声明 {expect_dur:g}s 一致（差 {d:.2f}s）"))
    else:
        add("INFO", "L2", f"成片总时长 {dur:.2f}s（未给 --expect-dur，跳过对账）")

    # ── L2b 空槽 / 占位检测（blackdetect 抓不到、freezedetect 分不清的那一层）──
    blanks = scan_blank(film)
    if blanks:
        tot = sum(e - s for s, e in blanks)
        add("FAIL", "L2b", f"{len(blanks)} 段「空槽/占位」画面（合计 {tot:.1f}s）",
            "；".join(f"{s:.2f}–{e:.2f}s（{e - s:.2f}s）" for s, e in blanks[:8])
            + "　→ 画面信息量近零（纯色底 + 字幕占位）= **这段还没生成**，不是成片内容。"
              "注意：占位色通常不是纯黑，`blackdetect` 抓不到，必须看本项")
    else:
        add("PASS", "L2b", "无空槽/占位画面")

    # ── L3 黑场 / L4 冻结 ────────────────────────────────────────────────
    out = run([_find(FFMPEG_CAND, "ffmpeg"), "-hide_banner", "-i", str(film),
               "-vf", "blackdetect=pix_th=0.10:pic_th=0.98:d=0.1", "-an", "-f", "null", "-"])
    blacks = re.findall(r"black_start:([\d.]+)\s+black_end:([\d.]+)", out)
    if blacks:
        det = "；".join(f"{float(s):.2f}–{float(e):.2f}s" for s, e in blacks[:6])
        add("FAIL", "L3", f"{len(blacks)} 段黑场（红果把黑场凑时长列为红线）", det)
    else:
        add("PASS", "L3", "全片无黑场")

    fr_out = run([_find(FFMPEG_CAND, "ffmpeg"), "-hide_banner", "-i", str(film),
                  "-vf", "freezedetect=n=-60dB:d=0.6", "-an", "-f", "null", "-"])
    fz = [(float(s), float(e)) for s, e in re.findall(
        r"freeze_start:\s*([\d.]+).*?freeze_end:\s*([\d.]+)", fr_out, re.S)]
    long_fz = [(s, e) for s, e in fz if e - s > 1.5]

    # 与空槽重叠的「冻结」不是静帧设计，是**这段还没生成** → 归 L2b 报，这里剔除，避免重复告警
    def in_blank(s: float, e: float) -> bool:
        return any(s <= be and e >= bs for bs, be in blanks)

    n_overlap = sum(1 for s, e in long_fz if in_blank(s, e))
    long_fz = [(s, e) for s, e in long_fz if not in_blank(s, e)]

    # 静帧意图声明：把"刻意的停顿"与"卡帧/掉帧"分开。
    # 外部 QC 库把「冻结尾帧补时长」列为失败项，但静帧在本项目是**有意设计** ——
    # 因此必须由上游显式声明（**声明先行**：来自剧本的【静帧】标记，而非事后填实测区间），
    # 未声明时本门禁**不判 FAIL**（判不定的事不报 FAIL）。
    def declared(s: float, e: float) -> bool:
        return any(ds - 0.3 <= s and e <= de + 0.3 for ds, de in stills)

    tail = f"（另有 {n_overlap} 段冻结与空槽重叠，已归 L2b 处理）" if n_overlap else ""
    if long_fz and stills:
        und = [(s, e) for s, e in long_fz if not declared(s, e)]
        if und:
            add("FAIL", "L4", f"{len(und)} 段静态冻结 >1.5s **且未在声明的静帧范围内**",
                "；".join(f"{s:.2f}–{e:.2f}s（{e - s:.2f}s）" for s, e in und[:6])
                + "　→ 未声明 = 卡帧或掉帧，必须修" + tail)
        else:
            add("PASS", "L4", f"{len(long_fz)} 段静帧全部落在已声明范围内",
                "；".join(f"{s:.2f}–{e:.2f}s" for s, e in long_fz[:6]) + "（刻意的停顿设计）" + tail)
    elif long_fz:
        add("WARN", "L4", f"{len(long_fz)} 段静态冻结 >1.5s，**但未提供静帧意图声明**，无法判定",
            "；".join(f"{s:.2f}–{e:.2f}s（{e - s:.2f}s）" for s, e in long_fz[:6])
            + "　→ 用 `--script <剧本>`（推荐，声明来自剧本的【静帧】标记）"
              "或 `--declared-stills` 声明后才有确定结论" + tail)
    elif fz:
        rest = [(s, e) for s, e in fz if not in_blank(s, e) and e - s <= 1.5]
        if rest:
            add("WARN", "L4", f"{len(rest)} 段短冻结 0.6–1.5s（静帧设计可接受，确认非卡帧）",
                "；".join(f"{s:.2f}–{e:.2f}s" for s, e in rest[:6]) + tail)
        else:
            add("PASS", "L4", "无非空槽的静态冻结" + tail)
    else:
        add("PASS", "L4", "无静态冻结片段" + tail)

    # ── L7 片头 3 秒 ─────────────────────────────────────────────────────
    early = [(s, e) for s, e in fz if s < 3.0]
    eb = [x for x in blacks if float(x[0]) < 3.0]
    if early or eb:
        add("FAIL", "L7", "片头 3 秒内出现静止/黑场 —— 开场钩子位置不能是死画面",
            "；".join([f"冻结 {s:.2f}s 起" for s, _ in early] + [f"黑场 {s}s 起" for s, _ in eb]))
    else:
        add("PASS", "L7", "片头 3 秒无冻结/黑场（有运动）")

    # ── L5 音量 ───────────────────────────────────────────────────────────
    if a is not None:
        vol = run([_find(FFMPEG_CAND, "ffmpeg"), "-hide_banner", "-i", str(film),
                   "-af", "volumedetect", "-vn", "-f", "null", "-"])
        mean = re.search(r"mean_volume:\s*(-?[\d.]+)", vol)
        peak = re.search(r"max_volume:\s*(-?[\d.]+)", vol)
        if mean and peak:
            mv, pv = float(mean.group(1)), float(peak.group(1))
            if mv < -30:
                add("WARN", "L5", f"平均音量 {mv:.1f}dB 偏轻（对白听不清）", "建议 -24 ~ -16dB 区间")
            elif pv > -0.3:
                add("WARN", "L5", f"峰值 {pv:.1f}dB 接近满刻度（削波风险）", f"平均 {mv:.1f}dB")
            else:
                add("PASS", "L5", f"音量正常：平均 {mv:.1f}dB / 峰值 {pv:.1f}dB")

    # ── L6 字幕与 AI 标识（合规硬项）──────────────────────────────────────
    if subs and subs.exists():
        subs_list = parse_subs(subs)
        labels = [s for s in subs_list if AI_LABEL_PAT.search(s["text"])]
        if not labels:
            add("FAIL", "L6", "**未在字幕里找到 AI 标识**（2026-09-01 起强制，摘掉=合规事故）",
                f"需一条常驻事件覆盖整片；当前 {len(subs_list)} 条字幕均未匹配 AI 标识样式")
        else:
            # 覆盖率必须按「与 [0, dur] 的区间并集」算 —— 常驻标识事件常写成 0:00→9:59:59，
            # 直接累加会得出 41860% 这种荒谬值。
            iv = sorted((max(0.0, s["start"]), min(dur, s["end"])) for s in labels)
            merged: list[list[float]] = []
            for s0, e0 in iv:
                if merged and s0 <= merged[-1][1] + 0.05:
                    merged[-1][1] = max(merged[-1][1], e0)
                else:
                    merged.append([s0, e0])
            cover = sum(e - s for s, e in merged if e > s)
            ratio = (cover / dur) if dur else 0
            if ratio < 0.95:
                add("FAIL", "L6", f"AI 标识覆盖 {ratio:.0%} < 95%（中间会有空档）",
                    f"{len(labels)} 条标识事件，去重后实际覆盖 {cover:.1f}s / 片长 {dur:.1f}s；"
                    f"区间 {'、'.join(f'{s:.1f}–{e:.1f}s' for s, e in merged[:4])}")
            else:
                add("PASS", "L6", f"AI 标识在位且覆盖 {ratio:.0%}（{len(labels)} 条事件）",
                    f"文本样例：「{labels[0]['text'][:40]}」")
        # 非标识的字幕 = 台词字幕，与配音清单对账
        dial_subs = [s for s in subs_list if s not in labels]
        if dialogue:
            if len(dial_subs) == len(dialogue):
                add("PASS", "L6b", f"字幕条数与配音清单一致（{len(dial_subs)} 条）")
            else:
                add("WARN", "L6b", f"字幕 {len(dial_subs)} 条 ≠ 配音清单 {len(dialogue)} 条",
                    "字幕必须来自 dialogue_manifest 实测时间轴，不许按字数估算")
        # L6d 字幕覆盖 ⊇ 配音区间（＝「字幕时间轴必须来自实测，不许按字数估算」的**可执行判据**）
        # 外部 QC 库把「按字数估算字幕时间」列为阻断项：估算出来的时间轴要么提前消失
        # （后面还在说、字幕没了），要么拖尾挡住下一句。可算的检验只有一条 ——
        # **每条字幕的展示区间必须盖住该句实际配音的区间**。
        if dialogue and len(dialogue) == len(dial_subs):
            bad = []
            for i, (s, d) in enumerate(zip(dial_subs, dialogue), 1):
                ds = float(d.get("start") or 0)
                de = float(d.get("end") or (ds + float(d.get("dur") or 0)))
                if s["start"] > ds + 0.25 or s["end"] < de - 0.25:
                    bad.append(f"#{i} 字幕 {s['start']:.2f}–{s['end']:.2f} vs 配音 {ds:.2f}–{de:.2f}")
            if bad:
                add("WARN", "L6d", f"{len(bad)} 条字幕**没有完整覆盖**对应配音时长（观众可能读不完）",
                    "；".join(bad[:6]) + "　→ 字幕时间轴必须取自 dialogue_manifest 实测，"
                    "**不许按字数估算**（外部阻断项）")
            else:
                add("PASS", "L6d", "字幕覆盖 ⊇ 配音区间（时间轴来自实测，非字数估算）",
                    f"{len(dial_subs)} 条逐条核对，容差 ±0.25s")
        if dial_subs:
            first, last = min(s["start"] for s in dial_subs), max(s["end"] for s in dial_subs)
            if last > dur + 0.5:
                add("WARN", "L6c", f"末条字幕止于 {last:.2f}s > 片长 {dur:.2f}s（会看不到）")
            else:
                add("PASS", "L6c", f"字幕时间轴在片内：{first:.2f}–{last:.2f}s / 片长 {dur:.2f}s")
    else:
        add("WARN", "L6", "未提供字幕文件，AI 标识与字幕对账跳过",
            "AI 标识是强制项 —— 交付前必须单独确认")

    add("INFO", "I1", f"成片 {film.name}：{dur:.2f}s / {w}×{h} / {fps:g}fps / {kbps:.0f}kbps",
        f"音轨 {a.get('codec_name') if a else '无'}；黑场 {len(blacks)} 段、冻结 {len(fz)} 段")
    return R


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--film", required=True)
    ap.add_argument("--subs", help="烧录/交付用的字幕（.ass 或 .srt）—— 用于查 AI 标识与字幕对账")
    ap.add_argument("--dialogue", help="dialogue_manifest.json（配音实测）")
    ap.add_argument("--expect-dur", type=float, help="剧本/装配声明的片长（秒）")
    ap.add_argument("--ep", type=int, default=1, help="集号（仅用于报告标注）")
    ap.add_argument("--declared-stills",
                    help="已声明的「刻意停顿」静帧区间，如 \"15-17.2,26-29,34-39\"；"
                         "声明后静帧不再报 FAIL（本项目静帧是有意设计，但必须能自证）")
    ap.add_argument("--stills-file",
                    help="静帧意图声明 JSON（可追溯、可版本管理；适合剧本里没有【静帧】标记的情况）。"
                         "格式：{\"stills\":[{\"start\":15,\"end\":17.2,\"slot\":\"1-2\",\"why\":\"...\"}]}")
    ap.add_argument("--script",
                    help="剧本 .md —— **推荐**：从剧本的【静帧】标记自动推算事前声明的静帧区间"
                         "（声明先行；并对账剧本内两处声明是否自相矛盾）")
    ap.add_argument("--outdir")
    a = ap.parse_args()

    fp = Path(a.film)
    if not fp.exists():
        print(f"成片不存在：{fp}", file=sys.stderr)
        return 1
    subs = Path(a.subs) if a.subs else None
    dialogue = None
    if a.dialogue and Path(a.dialogue).exists():
        dialogue = json.loads(Path(a.dialogue).read_text(encoding="utf-8"))

    stills = parse_stills(a.declared_stills)
    decl_notes = []          # 剧本两级声明的对账结论（WARN=真矛盾 / INFO=允许未采用）

    if a.script:
        sc = Path(a.script)
        if not sc.is_absolute():
            for c in (HERE / a.script, Path(_proj_mod().PROJ.as_posix()) / a.script, Path.cwd() / a.script):
                if c.is_file():
                    sc = c
                    break
        if sc.is_file():
            try:
                s2, marks, notes = stills_from_script(sc)
                stills += s2
                decl_notes = notes
                print(f"■ 静帧意图声明（来自剧本 {sc.name}）：{len(s2)} 段【静】标记")
                for x in marks:
                    print(f"    · {x}")
                for lv, x in notes:
                    print(f"    {'⚠' if lv == 'WARN' else '·'} [{lv}] {x}")
            except Exception as ex:
                print(f"[WARN] 剧本静帧解析失败（已忽略）：{ex}", file=sys.stderr)
        else:
            print(f"[WARN] 剧本文件不存在：{a.script}", file=sys.stderr)

    if a.stills_file:
        sf = Path(a.stills_file)
        if not sf.is_absolute():
            for c in (HERE / a.stills_file, Path(_proj_mod().PROJ.as_posix()) / a.stills_file, Path.cwd() / a.stills_file):
                if c.is_file():
                    sf = c
                    break
        if sf.is_file():
            try:
                d = json.loads(sf.read_text(encoding="utf-8"))
                extra = [(float(x["start"]), float(x["end"]))
                         for x in d.get("stills", []) if "start" in x and "end" in x]
                stills += extra
                print(f"■ 静帧意图声明：{sf.name} → 载入 {len(extra)} 段")
            except Exception as ex:
                print(f"[WARN] 声明文件解析失败（已忽略）：{ex}", file=sys.stderr)
        else:
            print(f"[WARN] 静帧声明文件不存在：{a.stills_file}", file=sys.stderr)

    try:
        res = check(fp, subs, dialogue, a.expect_dur, stills, decl_notes)
    except Exception as ex:
        print(f"质检执行失败：{ex}", file=sys.stderr)
        return 1

    icon = {"FAIL": "✗", "WARN": "⚠", "PASS": "✓", "INFO": "·"}
    print("═" * 68)
    print(f"第 8 关·成片级质检 ｜ {fp.name}")
    print("═" * 68)
    for r in res:
        print(f"  {icon[r['level']]}  [{r['rule']}] {r['msg']}")
        if r["evidence"]:
            print(f"           ↳ {r['evidence']}")

    fails = [r for r in res if r["level"] == "FAIL"]
    warns = [r for r in res if r["level"] == "WARN"]
    print("─" * 68)
    print(f"FAIL {len(fails)} ｜ WARN {len(warns)} ｜ PASS {len([r for r in res if r['level'] == 'PASS'])}")
    if fails:
        print("→ 拒收：成片级问题改装配/字幕/标识，**不要**回去重出镜头。")

    out = Path(a.outdir) if a.outdir else (HERE / "_film_gate")
    out.mkdir(parents=True, exist_ok=True)
    jf = out / f"{fp.stem}_film.json"
    jf.write_text(json.dumps({"film": str(fp), "subs": str(subs) if subs else None,
                              "expect_dur": a.expect_dur, "results": res,
                              "summary": {"FAIL": len(fails), "WARN": len(warns)}},
                             ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"结构化结论：{jf}")
    return 2 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
