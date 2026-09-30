# -*- coding: utf-8 -*-
"""E1 台词字幕生成器（成片用）

为什么不用 assemble_e1.py 里写死的那份：
  那份是「评审判用」的，槽标签/待补卡/台词混在一起；且台词区间直接用
  **整段 wav 时长**，前后静音期字幕在空挂 → 违反红果「与画面同步」。

本脚本的口径：
  字幕起止 = 台词 wav 里**真正发声**的起止点（RMS 门限检测），不是名义时长。
  这样字幕不会在静音里空挂，也不会比声音先出/后收。

产出：
  成片/E1/_subs/E1_dialogue.srt   干净台词 SRT（校对 / 平台外挂）
  成片/E1/_subs/E1_dialogue.ass   硬字幕样式（烧录用）
  成片/E1/_subs/E1_dialogue_带角色名.srt  评审用（带「角色：」前缀）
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
import json
import wave
from pathlib import Path
import numpy as np

ROOT = Path(_proj_mod().PROJ.as_posix())
AUD = ROOT / "配音" / "E1_gptsovits"
OUT = ROOT / "成片" / "E1" / "_subs"
OUT.mkdir(parents=True, exist_ok=True)

PAD_HEAD = 0.06      # 字幕比发声早 60ms 出现（人眼容差内，观感更"贴"）
PAD_TAIL = 0.12      # 收尾多留 120ms
MIN_DUR = 0.70       # 最短显示时长
GAP_FUSE = 0.10      # 检测到的断续间隔小于此值则视为同一句

# 红果竖屏硬字幕样式
FONT = "SimHei"
SIZE = 66
OUTLINE = 4
MARGIN_V = 300       # 距底 300px（1080x1920 下方安全区）
AI_BADGE = True      # 2026-09-01 起 AI 内容强制标识：右下角常驻角标


def read_wav(p):
    with wave.open(str(p), "rb") as w:
        sr, ch, sw = w.getframerate(), w.getnchannels(), w.getsampwidth()
        raw = w.readframes(w.getnframes())
    a = np.frombuffer(raw, dtype={1: np.uint8, 2: np.int16, 4: np.int32}[sw]).astype(np.float32)
    if sw == 1:
        a = (a - 128.0) / 128.0
    if ch > 1:
        a = a.reshape(-1, ch).mean(axis=1)
    return a, sr


def speech_span(a, sr, hop_ms=10):
    """返回 (onset_s, offset_s)：RMS 门限检测的实际发声段。"""
    hop = max(1, int(sr * hop_ms / 1000))
    n = len(a) // hop
    if n < 3:
        return 0.0, len(a) / sr
    e = np.array([np.sqrt((a[i * hop:(i + 1) * hop] ** 2).mean()) for i in range(n)])
    db = 20 * np.log10(e + 1e-9)
    floor = float(np.percentile(db, 20))
    peak = float(db.max())
    thr = max(floor + 10.0, peak - 32.0)          # 噪声底 +10dB 且不低于峰值-32dB
    act = db > thr
    # 融合短空隙
    g = int(GAP_FUSE * 1000 / hop_ms)
    i = 0
    while i < len(act):
        if not act[i]:
            j = i
            while j < len(act) and not act[j]:
                j += 1
            if 0 < i and j < len(act) and (j - i) <= g:
                act[i:j] = True
            i = j
        else:
            i += 1
    idx = np.where(act)[0]
    if len(idx) == 0:
        return 0.0, len(a) / sr
    # 去掉开头的孤立爆点：要求连续 3 帧才算起
    onset = int(idx[0])
    k = 0
    while k < len(act) - 3 and not (act[k] and act[k + 1] and act[k + 2]):
        k += 1
    if k < len(act) - 3:
        onset = k
    return onset * hop / sr, (int(idx[-1]) + 1) * hop / sr


def ts_srt(t):
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def ts_ass(t):
    h = int(t // 3600); m = int((t % 3600) // 60); s = t % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def main():
    man = json.loads((AUD / "dialogue_manifest.json").read_text(encoding="utf-8"))
    rows = []
    print(f"{'#':>2} {'角色':<5} {'名义':>13} {'实际发声':>13} {'字幕':>13} {'尾差':>7}  台词")
    for it in man:
        i = it["index"]
        seg = AUD / f"seg_{i:02d}.wav"
        a, sr = read_wav(seg)
        wdur = len(a) / sr
        on, off = speech_span(a, sr)
        st = it["start"]
        s0 = st + max(0.0, on - PAD_HEAD)
        s1 = st + min(wdur, off + PAD_TAIL)
        if s1 - s0 < MIN_DUR:
            s1 = s0 + MIN_DUR
        rows.append(dict(i=i, who=it["who"], text=it["text"],
                         start=s0, end=s1, nstart=st, nend=it["end"],
                         onset=st + on, offset=st + off, wdur=wdur))
        print(f"{i:>2} {it['who']:<5} {st:6.2f}->{it['end']:<6.2f} "
              f"{st+on:6.2f}->{st+off:<6.2f} {s0:6.2f}->{s1:<6.2f} "
              f"{(it['end']-s1):+6.2f}s  {it['text']}")

    # ---- SRT（无角色名，成片用）----
    def write_srt(path, with_who):
        L = []
        for k, r in enumerate(rows, 1):
            body = f"{r['who']}：{r['text']}" if with_who else r["text"]
            L += [str(k), f"{ts_srt(r['start'])} --> {ts_srt(r['end'])}", body, ""]
        path.write_text("\n".join(L), encoding="utf-8")
        print(f"  -> {path}")

    write_srt(OUT / "E1_dialogue.srt", False)
    write_srt(OUT / "E1_dialogue_带角色名.srt", True)

    # ---- ASS（硬字幕）----
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Sub,{FONT},{SIZE},&H00FFFFFF,&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,1,0,1,{OUTLINE},1,2,90,90,{MARGIN_V},1
Style: AI,{FONT},28,&H00C8C8C8,&H000000FF,&H00000000,&H80000000,0,0,0,0,100,100,0,0,1,2,1,3,0,40,36,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    ev = []
    for r in rows:
        ev.append(f"Dialogue: 0,{ts_ass(r['start'])},{ts_ass(r['end'])},Sub,,0,0,0,,{r['text']}")
    if AI_BADGE:
        ev.append("Dialogue: 0,0:00:00.00,9:59:59.99,AI,,0,0,0,,"
                  "AI 辅助制作 · 画面与配音均为人工智能生成")
    (OUT / "E1_dialogue.ass").write_text(head + "\n".join(ev) + "\n", encoding="utf-8")
    print(f"  -> {OUT / 'E1_dialogue.ass'}  （{len(ev)} 条事件）")

    # ---- 自检：字幕是否完整覆盖发声段 ----
    bad = [r for r in rows if r["start"] > r["onset"] - 1e-6 or r["end"] < r["offset"] - 1e-6]
    print(f"\n自检：{len(rows)} 条台词，覆盖发声段的异常 {len(bad)} 条"
          + ("" if not bad else " -> " + ",".join(str(b['i']) for b in bad)))
    tail = [r for r in rows if r["end"] < r["nend"] - 0.05]
    print(f"      较名义时长收紧（不再空挂静音）的 {len(tail)} 条，"
          f"平均收紧 {np.mean([r['nend']-r['end'] for r in tail]):.2f}s" if tail else "")


if __name__ == "__main__":
    main()
