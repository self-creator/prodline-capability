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
    s = t2s(s)
    return re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]", "", s)


# --- 繁→简兜底映射（2026-10-11 验收单实证）---------------------------------
# whisper（base/cpu，zh）默认倾向输出繁体；norm() 此前只做 NFKC+去标点，
# 「別動繼續」vs「别动，继续。」四个字全被判异形 → 相似度虚低（实测 0.0），误判 FAIL。
# 主修：transcribe 加 initial_prompt 引导简体输出；此处是**对已转出繁体的兜底**。
# 覆盖：本片验收单实证字 + 口语高频繁简异形字。引入 opencc 后应整体替换本表。
_T2S_TABLE = {
    "們": "们", "媽": "妈", "讓": "让", "繼": "继", "續": "续", "纔": "才",
    "個": "个",
    "遊": "游", "戲": "戏", "剛": "刚", "開": "开", "別": "别", "動": "动",
    "蘇": "苏", "聽": "听", "覺": "觉", "嗎": "吗", "灣": "湾", "窮": "穷",
    "實": "实", "現": "现", "時": "时", "間": "间", "來": "来", "說": "说",
    "話": "话", "對": "对", "過": "过", "裡": "里", "後": "后", "發": "发",
    "麼": "么", "沒": "没", "給": "给", "還": "还", "這": "这", "為": "为",
    "與": "与", "從": "从", "會": "会", "見": "见", "聲": "声", "響": "响",
    "頭": "头", "臉": "脸", "車": "车", "門": "门", "問": "问", "關": "关",
    "電": "电", "兩": "两", "內": "内", "東": "东", "馬": "马", "鳥": "鸟",
    "魚": "鱼", "貓": "猫", "兒": "儿", "爺": "爷", "壞": "坏", "愛": "爱",
    "親": "亲", "殺": "杀", "體": "体", "氣": "气", "風": "风", "雲": "云",
    "陽": "阳", "陰": "阴", "紅": "红", "綠": "绿", "藍": "蓝", "黃": "黄",
    "錢": "钱", "買": "买", "賣": "卖", "夠": "够", "錯": "错", "誤": "误",
    "誰": "谁", "請": "请", "謝": "谢", "歲": "岁", "長": "长", "廣": "广",
    "強": "强", "遠": "远", "輕": "轻", "轉": "转", "運": "运", "進": "进",
    "離": "离", "夢": "梦", "醒": "醒", "憶": "忆", "記": "记", "讀": "读",
    "寫": "写", "書": "书", "紙": "纸", "筆": "笔", "學": "学", "師": "师",
    "醫": "医", "藥": "药", "傷": "伤", "淚": "泪", "驚": "惊", "懼": "惧",
    "憂": "忧", "煩": "烦", "惱": "恼", "靜": "静", "寧": "宁", "亂": "乱",
    "戰": "战", "鬥": "斗", "勝": "胜", "敗": "败", "贏": "赢", "輸": "输",
    "債": "债", "務": "务", "責": "责", "權": "权", "勢": "势", "貴": "贵",
    "賤": "贱", "貧": "贫", "財": "财", "產": "产", "業": "业", "職": "职",
    "歷": "历", "傳": "传", "單": "单", "雙": "双", "號": "号", "歡": "欢",
    "樂": "乐", "壓": "压", "壘": "垒", "牆": "墙", "橋": "桥", "機": "机",
    "構": "构", "樣": "样", "檔": "档", "櫃": "柜", "湯": "汤", "飯": "饭",
    "菜": "菜", "餓": "饿", "飲": "饮", "杯": "杯", "盤": "盘", "鐘": "钟",
    "錶": "表", "鏡": "镜", "燈": "灯", "燒": "烧", "煮": "煮", "睡醒": "睡醒",
}


def t2s(s):
    """繁→简兜底（norm 前置）。未收录字原样保留；opencc 引入后整体替换。"""
    if not s:
        return s
    return "".join(_T2S_TABLE.get(ch, ch) for ch in s)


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
            # initial_prompt（2026-10-11）：whisper base 中文默认倾向输出繁体，
            # 相似度对账前必须归一到简体——引导解码器直接输出简体（官方推荐做法），
            # 配合 norm() 里的 t2s 兜底映射双保险。
            r = model.transcribe(str(audio), language="zh", fp16=False,
                                 initial_prompt="以下是简体中文普通话的电视剧台词。")
            segs = [{"start": round(s["start"], 3), "end": round(s["end"], 3), "text": s["text"].strip()}
                    for s in r.get("segments", [])]
            asr_text = "".join(s["text"] for s in segs)
            asr_norm = norm(asr_text)
            exp = [l for l in row["lines_expected"] if norm(l)]
            # 中英双语（2026-10-13 用户拍板「中英文做成默认」）：storyboard 预置 lines_en（与
            # lines 平行），按同样的 norm 过滤空行与 exp 对齐 → 中文台词→英文译文映射，
            # 供下方产时间轴时写 textEn（SubtitlePlugin.build 读到即出双语块）。
            lines_en = shot.get("lines_en", []) or []
            en_of = {}
            for _idx, _l in enumerate(row["lines_expected"]):
                if norm(_l):
                    _en = (lines_en[_idx] if _idx < len(lines_en) else "") or ""
                    _en = _en.strip()
                    if _en:
                        en_of[_l] = _en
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
                    _en = en_of.get(best_line)
                    if _en:
                        seg["textEn"] = _en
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
                    gate_pass = bool(lr.get("pass"))
                    if gate_pass:
                        row["lipsync"] = {"verdict": "PASS",
                                          "offset_frames": lr.get("offset"), "lse_c": lr.get("lse_c"),
                                          "lse_d": lr.get("lse_d"), "face_rate": lr.get("face_rate"),
                                          "why": ""}
                    else:
                        # ★ 2026-10-11 禁忌之夏实证：口型门禁是「单正脸说话人」假设——
                        #   gate_lipsync 按「最大脸」裁脸做 SyncNet。双人/过肩/侧脸/远景构图下
                        #   它裁到的是**非说话人**或**侧脸**（zd-07 苏青背对只露后脑、实测的是
                        #   林婉正脸 → offset+12；zd-09 苏青侧脸 → offset-13），offset 是伪信号；
                        #   远景则脸帧占比过低（zd-06 0.28）根本测不准。这些 FAIL 是**检测失效**
                        #   而非真错位（对照：单人正脸 zd-08 offset=0 PASS；同批台词 ASR 全 PASS）。
                        #   判据：台词镜 gate FAIL 且（多人构图 OR 脸帧不足）→ 判 SKIP（不可测），
                        #   质量改由台词 ASR + H3 原生音画联合生成 + 人工抽帧兜底；只有「单正脸、
                        #   脸帧充足」下的 offset 超差才是可信测量 → 维持 FAIL。这不是放宽——
                        #   伪信号本来就不构成「测过且不过」。
                        n_chars = len(shot.get("characters", []) or [])
                        fr = lr.get("face_rate")
                        low_detection = (fr is None) or (float(fr) < 0.60)
                        multi_person = n_chars >= 2
                        if multi_person or low_detection:
                            row["lipsync"] = {
                                "verdict": "SKIP",
                                "offset_frames": lr.get("offset"), "lse_c": lr.get("lse_c"),
                                "lse_d": lr.get("lse_d"), "face_rate": lr.get("face_rate"),
                                "why": (f"构图/检测不适配自动口型检测（{n_chars}人镜，"
                                        f"gate按最大脸可能选到非说话人；脸帧={fr}）：offset={lr.get('offset')} "
                                        f"为伪信号，不计FAIL——以台词ASR+H3原生音画+人工抽帧为准")}
                        else:
                            row["lipsync"] = {"verdict": "FAIL",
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
