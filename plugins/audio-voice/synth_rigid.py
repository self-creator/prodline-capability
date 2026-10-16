# -*- coding: utf-8 -*-
"""
刚性时间轴合成（通用能力，与具体剧集解耦）
================================================

把「逐句配音」按**镜窗约束**压进分镜时间轴——这是成片「声音 ↔ 视频」对齐的硬锚点。

⭐ 本脚本只有「怎么压窗」，没有「压什么」：台词 / 角色 / 镜号 / 窗长全是内容，
   一律外置到参数（--lines / --shots / --voice-map），换剧换集只换数据包，**不写代码**。

来源：EP01《第四十一个》的 synth_ep1.py v3（2026-10-05 实证版本）。
      那版踩过的坑，全部沉淀为本脚本的硬约束，不再靠脚本手调：
        · speed_factor < 1 是变慢变长、> 1 才提速压缩（方向填反会让长句更长）；
        · 镜级压缩倍率必须是 total/avail（不是 avail/total，越压越慢）；
        · 长句必须迭代提速压进镜窗，不能溢出污染下一镜（跨镜零重叠是硬伤）。

与 voice.synth 的区别：
  voice.synth 用全局 speed_factor 顺序合成、**无窗口约束**；本脚本以「镜」为调度单位，
  每镜有固定时间窗（来自**视频实测** shots 时间轴），镜内台词必须压进窗口，跨镜零重叠。
  产出 timeline.json 与 voice.synth **同 schema**（voice.mix / subtitle.build / lipsync.plan
  直接消费，零改造）。

用法：
  python synth_rigid.py --lines 台词.json --shots 镜窗.json --voice-map 音色表.json \
      --out-dir <逐句wav目录> --timeline-out <timeline.json> \
      [--api-url http://127.0.0.1:9880/tts] [--ffmpeg <ffmpeg>] \
      [--lead-in 0.30] [--intra-gap 0.20] [--shot-gap 0.12] \
      [--max-line-sec 4.85] [--speed-cap 3.0] [--speed-hard 3.5] \
      [--sample-steps 48] [--prefix line_]

输入 JSON 形态：
  --lines  : [{"who":角色, "text":台词, "shot":镜号}, ...]   （按数组顺序即全局台词顺序）
  --shots  : [{"shot_id":镜号, "start":起, "end":止}, ...]   （视频实测渲染窗口，单一真相源）
  --voice-map : {"角色": {"ref_audio":参考音路径, "prompt_text":参考音文本, "speed_factor"?:基准语速}, ...}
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
    return None  # 纯 CLI 模式（所有路径都从参数来）允许没有 proj.py
# --- 注入结束 ---

import argparse
import json
import os
import re
import subprocess
import sys
import time
from collections import OrderedDict
from pathlib import Path


# ============================ 纯函数：镜窗压缩 + 时间轴锚定（零网络，可单测） ============================
def wav_dur_ffmpeg(ffmpeg: str, path: str) -> float:
    """用 ffprobe 量实测音频时长（秒）；读不到返回 0.0。"""
    try:
        r = subprocess.run([ffmpeg, "-v", "error", "-show_entries", "format=duration",
                            "-of", "default=nw=1:nk=1", path],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=120)
        return float((r.stdout or "").strip() or 0)
    except Exception:
        return 0.0


def resolve_windows(shots: list) -> "OrderedDict[str, tuple]":
    """镜号 -> (start, end, dur)。镜号可以是 int 或 str，统一转 str 作 key。"""
    win = OrderedDict()
    for s in shots:
        sid = str(s.get("shot_id"))
        start = float(s.get("start", 0.0))
        end = float(s.get("end", start))
        win[sid] = (start, end, max(0.0, end - start))
    return win


def compress_shot(idxs: list, plan: list, win: "OrderedDict[str, tuple]",
                  lead_in: float, intra_gap: float, max_line_sec: float,
                  speed_cap: float, speed_hard: float) -> int:
    """对一个镜内的若干句做「镜级压缩 + 逐句迭代兜底」。

    返回本镜重合成条数。plan[k] 必须已带 measured `duration`（实测）。
    ⭐ 硬约束（来自 EP01 实踩）：
      · 镜级倍率 mult = total / avail 且封顶 speed_cap（>1 提速变短，压进镜窗）；
      · 仍超 max_line_sec 的句，迭代提速到 fit（封顶 speed_hard），最多 6 轮；
      · 触封顶仍压不进 → 不静默放过，由调用方在终验里计为 overrun 告警。
    ⭐ 本函数只算「该用多大 speed」与「是否要重合成」，真正重合成由调用方按返回的新 speed 做。
      返回的是 (需重合成的索引列表)；为保持与 EP01 一致的结构，这里直接就地改 plan[k]['speed']
      并把要重合成的索引 append 到外部传入的 re_synth 列表。为可单测，改为返回重合成索引列表。
    """
    if not idxs:
        return 0
    sid0 = plan[idxs[0]]["shot"]
    total = sum(plan[k]["duration"] for k in idxs) + (len(idxs) - 1) * intra_gap
    avail = win[sid0][2] - lead_in - 0.05   # 镜窗 - 提前量 - 安全边
    re_synth = []
    if total > avail and avail > 0:
        mult = min(speed_cap, total / avail)     # ⭐ total/avail（不是 avail/total）
        for k in idxs:
            new_speed = plan[k]["base_speed"] * mult
            if new_speed > plan[k]["speed"] + 0.02:
                plan[k]["speed"] = new_speed
                re_synth.append(k)
    # 逐句兜底：仍超 max_line_sec（SoVITS 提速非线性，一次不够）→ 迭代提速
    for k in idxs:
        if plan[k]["duration"] > max_line_sec and plan[k]["speed"] < speed_hard:
            guard = 0
            while plan[k]["duration"] > max_line_sec and plan[k]["speed"] < speed_hard and guard < 6:
                guard += 1
                plan[k]["speed"] = min(speed_hard, plan[k]["speed"] * (plan[k]["duration"] / max_line_sec) * 1.10)
                re_synth.append(("iter", k))
    return re_synth


def build_timeline(plan: list, win: "OrderedDict[str, tuple]",
                  lead_in: float, intra_gap: float, shot_gap: float) -> list:
    """逐镜锚定 + 防跨镜重叠，原地给 plan[k] 写 start/end，返回更新后的 plan。

    每镜首句锚到 shot_start + lead_in；镜边界若上一镜末句尚未播完，
    下一镜首句推后到 prev_end + shot_gap（绝不重叠）。
    """
    prev_end = 0.0
    last_shot = None
    for item in plan:
        sid = item["shot"]
        shot_start = win.get(sid, (0.0, 0.0, 0.0))[0]
        if sid != last_shot:
            anchor = shot_start + lead_in
            item["start"] = round(max(prev_end + shot_gap, anchor), 3)
            last_shot = sid
        else:
            item["start"] = round(prev_end + intra_gap, 3)
        item["end"] = round(item["start"] + item["duration"], 3)
        prev_end = item["end"]
    return plan


def verify(plan: list, win: "OrderedDict[str, tuple]",
          lead_tol: float, over_tol: float) -> dict:
    """终验：跨句重叠（硬伤）、镜内溢出（软告警）、最大漂移。返回统计 dict。"""
    bad, overlaps, max_drift = [], 0, 0.0
    prev = None
    for t in plan:
        if not t.get("file"):
            bad.append(t["index"]); continue
        sid = t["shot"]
        ws, we, _ = win.get(sid, (0.0, 0.0, 0.0))
        drift = t["start"] - ws
        over = t["end"] - we
        if prev is not None and t["start"] < prev["end"] - 0.001:
            overlaps += 1
        prev = t
        if over > over_tol:
            bad.append(t["index"])
        if drift > max_drift:
            max_drift = drift
    return {"bad": bad, "overlaps": overlaps, "max_drift": round(max_drift, 3),
            "failed": sum(1 for t in plan if not t.get("file"))}


# ============================ 网络层：调 GPT-SoVITS api_v2 /tts ============================
def _post_wav(api_url: str, payload: dict) -> bytes:
    """POST 到 GSV /tts，返回 wav 字节。优先 requests，缺失则 urllib 兜底（零硬依赖）。"""
    try:
        import requests
        r = requests.post(api_url, json=payload,
                          proxies={"http": None, "https": None}, timeout=180)
        if r.status_code == 200 and len(r.content) > 1000:
            return r.content
        raise RuntimeError("HTTP %s: %s" % (r.status_code, r.text[:200]))
    except ImportError:
        import urllib.request
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(api_url, data=data,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=180) as resp:
            body = resp.read()
        if len(body) > 1000:
            return body
        raise RuntimeError("GSV 返回过短（%d 字节）" % len(body))


def synth_one(api_url: str, text: str, ref_audio: str, prompt_text: str,
              speed: float, sample_steps: int, ffmpeg: str, out_dir: str, idx: int,
              engine: str = "gpt-sovits", profile_id: str = None) -> "tuple[str|None, str|None]":
    """合成一句，写 line_NN.wav，返回 (路径, 错误)。失败重试 3 次。

    engine='gpt-sovits'   —— 现状：ref_audio 零样本克隆（api_v2 /tts）。
    engine='voicestudio'  —— CosyVoice 3：profile_id 零样本克隆（OpenAI 兼容 /v1/audio/speech）。
    """
    if engine == "voicestudio":
        if not profile_id:
            return None, "voicestudio 引擎缺 profile_id（voiceMap 角色条目需带 profile_id 字段）"
        payload = {
            "model": "cosyvoice",
            "input": text,
            "voice": profile_id,
            "response_format": "wav",
            "speed": speed,
        }
    else:
        payload = {
            "text": text, "text_lang": "zh", "ref_audio_path": ref_audio,
            "prompt_text": prompt_text, "prompt_lang": "zh", "text_split_method": "cut5",
            "media_type": "wav", "streaming_mode": True,
            "speed_factor": speed, "sample_steps": sample_steps,
            "super_sampling": True, "fragment_interval": 0.2,
        }
    out = os.path.join(out_dir, "line_%02d.wav" % idx)
    last_err = None
    for attempt in range(3):
        try:
            content = _post_wav(api_url, payload)
            with open(out, "wb") as f:
                f.write(content)
            return out, None
        except Exception as e:
            last_err = "EXC %s" % e
            print("   !! line_%02d attempt %d failed: %s" % (idx, attempt, last_err))
            time.sleep(3)
    return None, last_err


# ============================ 主流程 ============================
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lines", required=True, help="台词 JSON（[{who,text,shot}, ...]，顺序=全局顺序）")
    ap.add_argument("--shots", required=True, help="镜窗 JSON（[{shot_id,start,end}, ...]，视频实测）")
    ap.add_argument("--voice-map", required=True, dest="voice_map", help="音色表 JSON")
    ap.add_argument("--api-url", default=None, dest="api_url",
                    help="TTS 后端端点；缺省按 --engine 取默认（gpt-sovits→9880/tts，voicestudio→3900/v1/audio/speech）")
    ap.add_argument("--engine", default="gpt-sovits", dest="engine",
                    choices=["gpt-sovits", "voicestudio"],
                    help="TTS 引擎：gpt-sovits（ref_audio 克隆）/ voicestudio（CosyVoice profile_id 克隆）")
    ap.add_argument("--ffmpeg", default="ffmpeg")
    ap.add_argument("--out-dir", required=True, dest="out_dir")
    ap.add_argument("--timeline-out", required=True, dest="timeline_out")
    ap.add_argument("--lead-in", type=float, default=0.30)
    ap.add_argument("--intra-gap", type=float, default=0.20)
    ap.add_argument("--shot-gap", type=float, default=0.12)
    ap.add_argument("--max-line-sec", type=float, default=4.85)
    ap.add_argument("--speed-cap", type=float, default=3.0)
    ap.add_argument("--speed-hard", type=float, default=3.5)
    ap.add_argument("--sample-steps", type=int, default=48)
    ap.add_argument("--prefix", default="line_")
    ap.add_argument("--lead-tol", type=float, default=0.35, help="start 落窗允许的提前量")
    ap.add_argument("--over-tol", type=float, default=1.30, help="end 超出窗允许的最大溢出")
    args = ap.parse_args()

    # api_url 缺省按引擎取默认
    if args.api_url is None:
        args.api_url = ("http://127.0.0.1:3900/v1/audio/speech"
                        if args.engine == "voicestudio"
                        else "http://127.0.0.1:9880/tts")

    # ---- 读输入（内容本体，外置）----
    lines = json.loads(Path(args.lines).read_text(encoding="utf-8"))
    shots = json.loads(Path(args.shots).read_text(encoding="utf-8"))
    vmap = json.loads(Path(args.voice_map).read_text(encoding="utf-8"))
    # 音色表兼容扁平 / engines.<engine>.cast 两形态（与 voice.synth 一致）
    if isinstance(vmap, dict) and "engines" in vmap:
        eng = args.engine.replace("-", "_")
        vmap = vmap["engines"].get(args.engine) or vmap["engines"].get(eng)
        if isinstance(vmap, dict) and "cast" in vmap:
            vmap = vmap["cast"]

    win = resolve_windows(shots)
    os.makedirs(args.out_dir, exist_ok=True)

    # ---- 按 lines 顺序抽计划，逐句绑定 shot 窗 ----
    plan = []
    for i, d in enumerate(lines):
        who = d["who"]; sid = str(d["shot"])
        if who not in vmap:
            print("   !! 角色 %s 不在 voice_map，跳过" % who); continue
        plan.append({
            "index": i, "who": who, "text": d["text"], "shot": sid,
            "textEn": d.get("textEn", "") or d.get("text_en", "") or "",
            "shot_start": win[sid][0] if sid in win else 0.0,
            "shot_end": win[sid][1] if sid in win else 0.0,
            "base_speed": float(vmap[who].get("speed_factor", 1.0)),
            "speed": 0.0, "start": 0.0, "end": 0.0, "duration": 0.0,
            "file": "", "compressed": False,
        })
    if not plan:
        print("   ✗ 台词为空或无角色配音色，无法合成"); return 2

    # ---- 第一轮：基准语速合成 + 实测时长 ----
    print("=== 第一轮：基准语速合成（%d 句）===" % len(plan))
    for item in plan:
        item["speed"] = item["base_speed"]
        vm = vmap[item["who"]]
        out, err = synth_one(args.api_url, item["text"], vm.get("ref_audio", ""), vm.get("prompt_text", ""),
                             item["speed"], args.sample_steps, args.ffmpeg, args.out_dir, item["index"],
                             engine=args.engine, profile_id=vm.get("profile_id"))
        if out is None:
            print("   XXX 合成失败: %s" % err); continue
        item["file"] = out
        item["duration"] = round(wav_dur_ffmpeg(args.ffmpeg, out), 3)

    # ---- 第二轮：镜级压缩 + 逐句迭代兜底 ----
    print("=== 第二轮：镜级压缩 + 逐句兜底 ===")
    groups = OrderedDict()
    for item in plan:
        groups.setdefault(item["shot"], []).append(item["index"])
    re_compressed = 0
    for sid, idxs in groups.items():
        re_synth = compress_shot(idxs, plan, win, args.lead_in, args.intra_gap,
                                 args.max_line_sec, args.speed_cap, args.speed_hard)
        for entry in re_synth:
            if isinstance(entry, tuple) and entry[0] == "iter":
                k = entry[1]
            else:
                k = entry
            it = plan[k]
            vm = vmap[it["who"]]
            out, err = synth_one(args.api_url, it["text"], vm.get("ref_audio", ""), vm.get("prompt_text", ""),
                                 it["speed"], args.sample_steps, args.ffmpeg, args.out_dir, k,
                                 engine=args.engine, profile_id=vm.get("profile_id"))
            if out is None:
                print("   !! 重合成失败，保留原速: %s" % err); continue
            it["file"] = out
            it["duration"] = round(wav_dur_ffmpeg(args.ffmpeg, out), 3)
            it["compressed"] = True
            re_compressed += 1
    print("   压缩重合成条数: %d" % re_compressed)

    # ---- 时间轴锚定 + 防跨镜重叠 ----
    print("=== 时间轴锚定 ===")
    build_timeline(plan, win, args.lead_in, args.intra_gap, args.shot_gap)

    # ---- 终验 ----
    stat = verify(plan, win, args.lead_tol, args.over_tol)
    total_dur = max([t["end"] for t in plan] + [0])

    result = {
        "_note": "音轨/字幕时间轴单一真相源（视频实测锚定 + 长线压缩 + 防跨镜重叠）。voice.mix / subtitle.build / lipsync.plan 只消费它。",
        "mode": "rigid_window_compressed",
        "totalSec": round(total_dur, 3),
        "maxDrift": stat["max_drift"],
        "overlaps": stat["overlaps"],
        "failed": stat["failed"],
        "lines": [
            {"index": t["index"], "who": t["who"], "text": t["text"], "file": t["file"],
             "shot": t["shot"], "start": t["start"], "end": t["end"],
             "duration": t["duration"], "speed": round(t["speed"], 3),
             "compressed": t["compressed"],
             "textEn": t.get("textEn", "") or ""}
            for t in plan
        ],
    }
    Path(args.timeline_out).write_text(json.dumps(result, ensure_ascii=False, indent=2),
                                      encoding="utf-8")

    print("=== 同步报告 ===")
    for t in plan:
        if not t["file"]:
            print("  [FAIL] %s %s 合成失败" % (t["shot"], t["who"]))
    roles = sorted(set(t["who"] for t in plan if t["file"]))
    print("角色覆盖: %s" % ", ".join(roles))
    print("总条数: %d, 失败: %d, 跨镜重叠: %d, 最大漂移: %.2fs, 片长: %.2fs"
          % (len(plan), stat["failed"], stat["overlaps"], stat["max_drift"], total_dur))
    print("timeline.json 已写: %s" % args.timeline_out)

    # 机读摘要：Java 侧读它记账（合成失败 / 跨镜重叠 = 硬伤，必须由 action FAIL）
    print("[synth_rigid] SUMMARY " + json.dumps(
        {"total": len(plan), "produced": sum(1 for t in plan if t["file"]),
         "failed": stat["failed"], "overlaps": stat["overlaps"],
         "maxDrift": stat["max_drift"], "totalSec": round(total_dur, 3)},
        ensure_ascii=False), flush=True)
    return 0 if (stat["failed"] == 0 and stat["overlaps"] == 0) else 2


if __name__ == "__main__":
    sys.exit(main())
