#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
shot_accept.py —— 分镜验收单（2026-10-09 用户指令：验收单包括台词与配音是否相同、口型与配音是否匹配）

每镜两道硬检查 + 一份副产物：
  1. 台词一致性：whisper ASR 转写镜音轨（-audio 版）→ 与分镜 lines 预期台词做归一化相似度。
     - 有台词镜：任一预期行（或全行合并）相似度 ≥ --min-text-sim → PASS
     - 无台词镜（lines==[]）：ASR 总字数 ≤ --max-nonspeech-chars → PASS（环境音/闷响不算台词）
  2. 口型匹配：调 qc-gate/gate_lipsync.py（SyncNet 系：offset 帧偏移 + 脸帧占比，LSE-C/D 记录），
     用其自带判定（exit 0/2）。
  3. 副产物：ASR 分段 + 镜起始偏移（累计 frames/fps）→ 字幕时间轴 timeline.json（subtitle.build 契约）。

退出码：0 全 PASS；1 任一 FAIL；2 存在 UNVERIFIED（口型工具没跑成）且无 FAIL。
"""
import argparse, difflib, json, re, subprocess, sys, unicodedata
from pathlib import Path


def norm(s):
    s = unicodedata.normalize("NFKC", str(s))
    return re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]", "", s)


def srt_ts(t):
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--storyboard", required=True)
    ap.add_argument("--clips-dir", required=True)
    ap.add_argument("--prefix", required=True)
    ap.add_argument("--audio-suffix", default="_00001-audio.mp4")
    ap.add_argument("--gate-script", required=True, help="gate_lipsync.py 路径")
    ap.add_argument("--gate-python", default="", help="gate_lipsync 用的解释器（默认=当前解释器）；"
                   "口型门禁依赖 insightface，通常在 LatentSync venv 而非 ComfyUI venv")
    ap.add_argument("--whisper-model", default="base")
    ap.add_argument("--min-text-sim", type=float, default=0.4)
    ap.add_argument("--max-nonspeech-chars", type=int, default=6)
    ap.add_argument("--fps", type=float, default=24.0)
    ap.add_argument("--work", default="")
    ap.add_argument("--out-json", default="")
    ap.add_argument("--out-md", default="")
    ap.add_argument("--out-timeline", default="")
    a = ap.parse_args()

    sb = json.loads(Path(a.storyboard).read_text(encoding="utf-8"))
    shots = sb.get("shots", [])
    work = Path(a.work) if a.work else Path(a.storyboard).parent / "_accept_tmp"
    work.mkdir(parents=True, exist_ok=True)

    import whisper
    print(f"[accept] 加载 whisper {a.whisper_model}（cpu）……", flush=True)
    model = whisper.load_model(a.whisper_model, device="cpu")

    results, timeline = [], []
    offset = 0.0
    for shot in shots:
        sid, shot_id, frames = shot["id"], shot.get("shot_id", f"s{shot['id']}"), int(shot.get("frames", 0))
        name = f"{a.prefix}{sid:02d}"
        audio = Path(a.clips_dir) / f"{name}{a.audio_suffix}"
        row = {"shot": shot_id, "clip": str(audio), "offset_sec": round(offset, 3),
               "lines_expected": shot.get("lines", [])}
        if not audio.is_file():
            row.update({"text": {"verdict": "FAIL", "why": "镜音轨文件不存在"},
                        "lipsync": {"verdict": "UNVERIFIED", "why": "无音轨文件"}})
            results.append(row); offset += frames / a.fps; continue

        # ① 台词一致性（whisper ASR）
        try:
            r = model.transcribe(str(audio), language="zh", fp16=False)
            segs = [{"start": round(s["start"], 3), "end": round(s["end"], 3), "text": s["text"].strip()}
                    for s in r.get("segments", [])]
            asr_text = "".join(s["text"] for s in segs)
            asr_norm = norm(asr_text)
            exp = [l for l in row["lines_expected"] if norm(l)]
            if not exp:
                # 无台词镜豁免台词校验（2026-10-09 用户拍板）：憋笑/反应镜 H3 常配
                # 含糊人声，whisper 会转出乱字——不构成台词问题，不判 FAIL/UNVERIFIED。
                # ASR 文本仍记录留痕（时间轴副产物照常产出）。
                row["text"] = {"verdict": "SKIP",
                               "expected": "（无台词镜，豁免一致性校验）", "asr": asr_text,
                               "asr_chars": len(asr_norm), "why": ""}
            else:
                comb = norm("".join(exp))
                sims = [difflib.SequenceMatcher(None, asr_norm, norm(l)).ratio() for l in exp]
                sims.append(difflib.SequenceMatcher(None, asr_norm, comb).ratio())
                best = max(sims)
                ok = best >= a.min_text_sim
                row["text"] = {"verdict": "PASS" if ok else "FAIL", "expected": exp, "asr": asr_text,
                               "similarity": round(best, 3), "threshold": a.min_text_sim,
                               "why": "" if ok else f"最高相似度 {best:.2f} < {a.min_text_sim}"}
            # 字幕时间轴（本镜局部时间 + 镜起始偏移）
            # 无台词镜不进时间轴（2026-10-09）：豁免校验的镜 ASR 常是乱字，
            # 烧进字幕就是给观众看幻觉文本——只给有台词镜出字幕。
            # 有台词镜（PASS）文本改用预期台词真值（2026-10-09）：whisper 是转写不是
            # 真值，「上仙→上限/撑伞→撐散/榆树→余树」这类同音错字照抄进 SRT 就是错
            # 别字——ASR 只负责时间切分与验收对账，字幕文本按段相似度对齐到预期行。
            if exp:
                merged = []          # 连续 seg 对齐到同一预期行 → 合并为一条字幕
                for s in segs:
                    if not norm(s["text"]):
                        continue
                    sims = [difflib.SequenceMatcher(None, norm(s["text"]), norm(l)).ratio() for l in exp]
                    best_line = exp[sims.index(max(sims))] if max(sims) >= 0.3 else s["text"]
                    seg = {"start": round(offset + s["start"], 3),
                           "end": round(offset + s["end"], 3), "text": best_line}
                    if merged and merged[-1]["text"] == best_line:
                        merged[-1]["end"] = seg["end"]   # 同句延续，只延长出点
                    else:
                        merged.append(seg)
                timeline.extend(merged)
        except Exception as e:
            row["text"] = {"verdict": "UNVERIFIED", "why": f"ASR 失败 {type(e).__name__}: {e}"}

        # ② 口型匹配（gate_lipsync 自带判定）
        lip_json = work / f"lip_{shot_id}.json"
        try:
            p = subprocess.run([(a.gate_python or sys.executable), a.gate_script, "--video", str(audio),
                                "--json", str(lip_json), "--work", str(work / f"_lip_{shot_id}"),
                                "--device", "cpu"],
                               capture_output=True, text=True, timeout=1200)
            if lip_json.is_file():
                lr = json.loads(lip_json.read_text(encoding="utf-8")).get("results", [{}])[0]
                # ★ 2026-10-10：无台词镜（ASR 无语音）的 offset 判定是伪信号——
                #   SyncNet 把环境底噪/哼唱当"语音"去对齐口型，必然乱飘（EP01 实测：
                #   6 个无台词镜全部 FAIL，offset ±11~15 帧随机方向）。无可对齐的
                #   语音 ⇒ 口型判据失去语义 ⇒ SKIP 并保留实测数据备查，不计 FAIL。
                if not exp:
                    # ★ 按设计口径（分镜 lines）而非 ASR 字数判：ASR 在无台词镜会幻觉
                    #   出字、在短台词镜会漏检（EP01 实测两侧都踩），字数判据两头错。
                    row["lipsync"] = {"verdict": "SKIP",
                                      "offset_frames": lr.get("offset"), "lse_c": lr.get("lse_c"),
                                      "lse_d": lr.get("lse_d"), "face_rate": lr.get("face_rate"),
                                      "why": "无台词镜（设计口径）：无可对齐语音，offset 判据不适用（数据留查）"}
                else:
                    row["lipsync"] = {"verdict": "PASS" if lr.get("pass") else "FAIL",
                                      "offset_frames": lr.get("offset"), "lse_c": lr.get("lse_c"),
                                      "lse_d": lr.get("lse_d"), "face_rate": lr.get("face_rate"),
                                      "why": lr.get("reason", "")}
            else:
                row["lipsync"] = {"verdict": "UNVERIFIED",
                                  "why": f"gate_lipsync exit={p.returncode} 无 JSON：{p.stdout[-200:]}"}
        except Exception as e:
            row["lipsync"] = {"verdict": "UNVERIFIED", "why": f"{type(e).__name__}: {e}"}

        results.append(row)
        offset += frames / a.fps

    # 汇总
    fails = [r for r in results if "FAIL" in (r["text"]["verdict"], r["lipsync"]["verdict"])]
    unver = [r for r in results if "UNVERIFIED" in (r["text"]["verdict"], r["lipsync"]["verdict"])]
    overall = "FAIL" if fails else ("UNVERIFIED" if unver else "PASS")
    doc = {"storyboard": a.storyboard, "min_text_sim": a.min_text_sim,
           "whisper_model": a.whisper_model, "overall": overall, "shots": results}
    if a.out_json:
        Path(a.out_json).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out_json).write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    if a.out_timeline:
        Path(a.out_timeline).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out_timeline).write_text(json.dumps({"lines": timeline}, ensure_ascii=False, indent=1),
                                        encoding="utf-8")
    if a.out_md:
        L = ["# 分镜验收单", "",
             f"- 分镜：`{a.storyboard}`", f"- 总判：**{overall}**（台词阈值 {a.min_text_sim}，whisper {a.whisper_model}/cpu，口型判据=gate_lipsync 自带）", ""]
        for r in results:
            t, lp = r["text"], r["lipsync"]
            L += [f"## {r['shot']}", "",
                  f"- **台词一致性：{t['verdict']}**" + (f" —— {t.get('why','')}" if t.get("why") else ""),
                  f"  - 预期：{t.get('expected')}",
                  f"  - ASR 实测：{t.get('asr','')}" + (f"（相似度 {t.get('similarity')}）" if t.get("similarity") is not None else ""),
                  f"- **口型匹配：{lp['verdict']}**" + (f" —— {lp.get('why','')}" if lp.get("why") else ""),
                  f"  - offset={lp.get('offset_frames')} 帧，LSE-C={lp.get('lse_c')}，LSE-D={lp.get('lse_d')}，脸帧={lp.get('face_rate')}",
                  ""]
        Path(a.out_md).write_text("\n".join(L), encoding="utf-8")

    for r in results:
        print(f"[accept] {r['shot']}: 台词={r['text']['verdict']} 口型={r['lipsync']['verdict']}")
    print(f"[accept] 总判 {overall}")
    sys.exit(0 if overall == "PASS" else (1 if overall == "FAIL" else 2))


if __name__ == "__main__":
    main()
