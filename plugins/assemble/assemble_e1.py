# -*- coding: utf-8 -*-
"""
《<PROJECT>》E1 粗剪装配器
------------------------------------------------------------
做两件事：
  1) 按分镜时间轴（86s）把现有素材铺进槽位，缺的槽位用「待补卡」明确标注；
     已出视频按原速播放、不足槽位的部分冻结补长；静帧用 Ken Burns 推拉。
  2) 铺 E1 台词轨（dialogue_full.wav，85.32s，逐句对齐）+ BGM 低电平垫底。
产出：
  成片/E1/_粗剪/E1_粗剪_节奏预览.mp4   （带镜号标签 + 台词硬字幕，评审用）
  成片/E1/_粗剪/E1_粗剪_纯净版.mp4     （无标签无字幕，看画面用）
  成片/E1/_粗剪/槽位表.md              （每槽素材/状态/时长）
可重跑：1-9a 出片后直接再跑一次即可自动并入。
"""


# --- 路径真相源（由 tools/decouple_paths.py 注入；单一真相源 = 产线能力/proj.py）---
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
    raise RuntimeError("找不到 产线能力/proj.py（路径真相源缺失）")
# --- 注入结束 ---
import subprocess, sys, os, json, shutil, shlex, re, hashlib
from pathlib import Path

FF = str(_proj_mod().H3_ROOT) + r"\.h3-workbench\bin\ffmpeg.exe"
FFP = str(_proj_mod().H3_ROOT) + r"\.h3-workbench\bin\ffprobe.exe"
ROOT = Path(str(_proj_mod().PROJ))
HERE = Path(__file__).resolve().parent
CV_PY = Path(str(_proj_mod().LATENTSYNC_ROOT) + r"\.venv\Scripts\python.exe")   # 图像关（cv2/numpy/insightface）走这个 venv
E1 = ROOT / "成片" / "E1"
OUT = E1 / "_粗剪"
SLOTS = OUT / "slots"
FONTSRC = Path(r"C:\Windows\Fonts\simhei.ttf")

W, H, FPS = 1080, 1920, 30
THREADS = 8          # 给正在跑的 H3 留 CPU
BGM = ROOT / "配音" / "BGM" / "候选" / "温情-InfinitePeace.mp3"
DIALOGUE = ROOT / "配音" / "E1_gptsovits" / "dialogue_full.wav"

# ---- 时间轴：分镜 10 镜共 86s，按导演复核报告的【拆】单元细分为槽 ----
# (槽名, 类型, 时长, 素材（str 或 list[str]，list 会先拼成一段）, 镜号标签, 说明)
# 2026-09-29 第1集收尾：全部槽位改为视频素材（红果禁 >2s 静态）。
T = [
    ("1-1",  "video", 3.0,  "1-1_红果规格.mp4",            "1-1",  "雪夜老街 · 角影钩子"),
    ("1-2",  "video", 7.0,  "1-2b_红果规格.mp4",           "1-2",  "卷闸门半开 · 顾长守说话"),
    ("1-3",  "video", 5.0,  "1-3_红果规格.mp4",            "1-3",  "脸贴玻璃 · 萌点①"),
    ("1-4A", "video", 3.0,  "1-4A_红果规格.mp4",           "1-4A", "台阶上的碗·顾转身"),
    ("1-4B", "video", 5.0,  "1-4B_红果规格.mp4",           "1-4B", "年糕埋头干饭【招牌】"),
    ("1-5a", "video", 3.0,  "1-5a-ref_红果规格.mp4",       "1-5a", "抬头特写·锁角版"),
    ("1-5b", "video", 3.0,  "1-5b_红果规格.mp4",           "1-5b", "灯亮+顾回头"),
    ("1-6a", "video", 5.0,  "1-6a_红果规格.mp4",           "1-6a", "拍肚皮·金句首秀"),
    ("1-6b", "video", 5.0,  "1-6b_红果规格.mp4",           "1-6b", "抬头认真脸+顾反应"),
    ("1-7a", "video", 5.0,  "1-7a_红果规格.mp4",           "1-7a", "大爷三轮车打火"),
    ("1-7b", "video", 5.0,  "1-7b_红果规格.mp4",           "1-7b", "饺子馆门口排队"),
    ("1-7c", "video", 5.0,  "1-7c_红果规格.mp4",           "1-7c", "对面小店开张第一单"),
    ("1-8",  "video", 8.0,  ["1-8_红果规格.mp4", "1-8b_红果规格.mp4"], "1-8", "钱总车·反派立住"),
    ("1-9a", "video", 2.0,  "1-9a-trim_红果规格.mp4",      "1-9a", "探头【锁角】"),
    ("1-9b", "video", 6.0,  "1-9b_红果规格.mp4",           "1-9b", "小爪搭手背+尾巴勾围裙"),
    ("1-10", "video", 16.0, ["1-10a_红果规格.mp4", "1-10b_红果规格.mp4", "1-10c_红果规格.mp4"],
             "1-10", "干饭→抬头 · 超自然线+钩子"),
]

# ---- 优先使用的新版素材（键=槽名，值=按优先级排列的候选；候选可为 list=多段拼接）----
PREFER = {
    # 1-9a：槽位只有 2.0s，而原片开头有一段「暗空门框」（无主体）——
    # 旧版 0–1.03s 全黑、3s 前都偏暗（YAVG 27.5→45.8）；2026-09-30 卡通重出版
    # 已大幅改善，仅前 0.4s 偏暗（YAVG 18→28），但仍是"看不到主体"的空镜。
    # → 用取用版 `1-9a-trim`（自 0.5s 起裁，前 2s 全是有主体的探头动作）。
    # ⚠ 命名纪律：派生物后缀必须是 **ASCII 且置于 `_红果规格` 之前**，否则
    #   gate_style 的段名正则认不出 → 真源比对记 UNCOVERED → 拒绝装配（fail-closed）。
    #   旧名 `1-9a_红果规格_裁尾.mp4`（中文后缀 + 在规格之后）正是因为认不出而长期 UNCOVERED。
    "1-9a": ["1-9a-trim_红果规格.mp4", "1-9a_红果规格.mp4"],
}

# ---- 派生物（装配实际使用、由源素材裁切/转码而来）----
# ⚠ 由来（2026-09-30）：1-9a 槽位仅 2.0s，而原片开头约 0.5s 是"无主体的暗空门镜"，
#    故装配用的是取用版 `1-9a-trim_红果规格.mp4`。这带来一个**与发现 C 同型的坑**：
#    源素材重出后若忘了刷新派生物，装配会**静默继续用旧派生物** —— 新素材被顶掉且无人察觉。
#    ⇒ 故：派生物必须登记在此表；`--derive` 生成时把**源的 md5** 写进 sidecar；
#      装配前门禁比对"当前源 md5 == sidecar 记录"，不一致或缺 sidecar → **拒收**（fail-closed）。
#
# ⚠ 生成参数的三条硬约束（2026-09-30 两次实踩，逐条踩出来的）：
#    ① **必须带音轨** —— 首版用 `-an` 裁 → qc_gate L1 判 FAIL「无音轨」；
#    ② **码率必须 ≥ 红果 5500 底线** —— 次版用 `-crf 16` → 仅 5179kbps，同样会 FAIL；
#    ③ **不能用 `-c copy` 偷懒** —— H3 输出关键帧极稀疏，copy 的 `-ss` 会退回到片头（实测起点
#       YAVG 18.0 == 原片 t=0，根本没裁掉）→ 必须重编码。
DERIVED = {
    "1-9a": {
        "src": "1-9a_红果规格.mp4",
        "out": "1-9a-trim_红果规格.mp4",
        "ss": 0.5,      # 自源的该秒数起取（裁掉无主体的暗空门镜）
        "why": "槽位仅 2.0s；原片开头约 0.5s 是暗空门镜（YAVG 18→28），"
               "裁掉后前 2s 全是有主体的探头动作（副产物：L3 身份 段内 0.264 → 0.91）",
    },
}

DERIVE_STATE = ROOT / "产线" / "_derived_state.json"   # 派生物登记属运行数据，留工作区


def md5_of(p: Path) -> str:
    h = hashlib.md5()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def derive_all(force: bool = False) -> list:
    """按 DERIVED 表生成/刷新派生物，并写 sidecar（源 md5 + 参数）。"""
    state = json.loads(DERIVE_STATE.read_text(encoding="utf-8")) if DERIVE_STATE.exists() else {}
    done = []
    for seg, d in DERIVED.items():
        src, out = E1 / d["src"], E1 / d["out"]
        if not src.exists():
            print(f"  ✗ {seg}: 源不存在（{d['src']}）→ 跳过")
            continue
        if not force and out.exists() and state.get(seg, {}).get("src_md5") == md5_of(src):
            print(f"  · {seg}: 派生物已与源同步（src md5 未变）")
            continue
        run([FF, "-y", "-hide_banner", "-loglevel", "error",
             "-ss", str(d["ss"]), "-i", str(src),
             "-c:v", "libx264", "-b:v", "11000k", "-maxrate", "14000k", "-bufsize", "20000k",
             "-preset", "veryfast", "-pix_fmt", "yuv420p", "-r", str(FPS),
             "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
             "-movflags", "+faststart", str(out)])
        import datetime as _dt
        state[seg] = {"src": d["src"], "src_md5": md5_of(src),
                      "out": d["out"], "out_md5": md5_of(out), "ss": d["ss"],
                      "generated_at": _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
        done.append(seg)
        print(f"  ✓ {seg}: {d['out']} 已刷新（源 {state[seg]['src_md5'][:8]}…）")
    DERIVE_STATE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    return done


def check_derived() -> list:
    """装配前门禁：派生物是否与源同步。返回问题清单（空 = 健康）。"""
    probs = []
    state = json.loads(DERIVE_STATE.read_text(encoding="utf-8")) if DERIVE_STATE.exists() else {}
    for seg, d in DERIVED.items():
        src, out = E1 / d["src"], E1 / d["out"]
        if not out.exists():
            probs.append(f"{seg}：派生物 `{d['out']}` **不存在** → 跑 `python assemble_e1.py --derive`")
            continue
        rec = state.get(seg)
        if not rec:
            probs.append(f"{seg}：派生物**无溯源记录**（无法证明它来自当前源）→ 跑 `--derive` 重建")
            continue
        if not src.exists():
            probs.append(f"{seg}：源 `{d['src']}` 缺失，派生物来源不可核")
            continue
        cur = md5_of(src)
        if rec.get("src_md5") != cur:
            probs.append(f"{seg}：**源已变更**（{str(rec.get('src_md5'))[:8]}… → {cur[:8]}…）"
                         f"而派生物仍是旧的 → 新素材会被旧派生品顶掉 → 跑 `--derive` 刷新")
    return probs


def concat_files(parts, out):
    """把多段同规格素材拼成一段（用于 1-8 / 1-10 这类超长槽）。"""
    lst = out.with_suffix(".txt")
    lst.write_text("\n".join(
        f"file '{str(p).replace(chr(92), '/')}'" for p in parts) + "\n", encoding="utf-8")
    run([FF, "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0",
         "-i", str(lst), "-c:v", "libx264", "-crf", "16", "-preset", "veryfast",
         "-threads", str(THREADS), "-pix_fmt", "yuv420p", str(out)])
    return out


def resolve_src(name, src):
    """按 PREFER 优先级解析素材实际路径。

    候选可以是 str（单文件）或 list[str]（多段，自动拼成一段临时文件）。
    返回 Path 或 None。
    """
    for cand in PREFER.get(name, [src]):
        if isinstance(cand, (list, tuple)):
            parts = [E1 / c for c in cand]
            if all(p.exists() for p in parts):
                SLOTS.mkdir(parents=True, exist_ok=True)
                return concat_files(parts, SLOTS / f"_merge_{name}.mp4")
            continue
        p = E1 / cand
        if p.exists():
            return p
    return None


# ---- 台词（用于硬字幕），来自 配音/E1_gptsovits/dialogue_manifest.json ----
DIALOGUE_SUBS = [
    (0.8,  4.5,  "大爷：大过年的，谁家孩子扔这儿了？"),
    (6.5,  10.0, "顾长守：关你三天，就没人来了。"),
    (17.0, 18.6, "顾长守：吃完就走！"),
    (31.0, 34.26, "年糕：再吃一碗，就旺了。"),
    (35.8, 36.9, "顾长守：……啥？"),
    (56.5, 59.4, "钱总：月底前，搬空。"),
    (63.5, 66.62, "年糕：爷爷，今天吃饺子吗？"),
    (67.2, 69.74, "顾长守：……进来，别冻着。"),
    (74.0, 76.58, "年糕：唔……真好吃。"),
    (81.5, 85.32, "年糕：……咦？屋里，还有别人吗？"),
]


def run(cmd, **kw):
    r = subprocess.run(cmd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", **kw)
    if r.returncode != 0:
        print("!! FFMPEG 失败:", " ".join(shlex.quote(c) for c in cmd[:8]), file=sys.stderr)
        print((r.stderr or "")[-2500:], file=sys.stderr)
        raise SystemExit(1)
    return r


def dur_of(p):
    r = subprocess.run([FFP, "-v", "error", "-show_entries", "format=duration",
                        "-of", "csv=p=0", str(p)], capture_output=True, text=True)
    try:
        return float((r.stdout or "0").strip())
    except ValueError:
        return 0.0


def ts(t):
    """秒 -> ASS 时间戳 H:MM:SS.CC"""
    h = int(t // 3600); m = int((t % 3600) // 60); s = t % 60
    return f"{h}:{m:02d}:{s:05.2f}"


# ============================ 1. 逐槽渲染 ============================
def render_slots():
    SLOTS.mkdir(parents=True, exist_ok=True)
    manifest = []
    for i, (name, kind, d, src, label, note) in enumerate(T, 1):
        outp = SLOTS / f"{i:02d}_{name}.mp4"
        real = True

        if kind == "video":
            sp = resolve_src(name, src)
            if sp is None:                            # 素材没出（如 1-9a 还在跑）
                kind, real = "pend", False
            else:
                sd = dur_of(sp)
                pad = max(0.0, d - sd)
                zr = round(0.06 / (d * FPS), 6)      # 全槽轻推 ~6%（冻结段因此不"死"）
                vf = (f"fps={FPS},scale={W}:{H}:force_original_aspect_ratio=increase,"
                      f"crop={W}:{H},setsar=1")
                if pad > 0.02:
                    vf += f",tpad=stop_mode=clone:stop_duration={pad:.3f}"
                vf += (f",trim=0:{d},setpts=PTS-STARTPTS,"
                       f"zoompan=z='min(1+{zr}*on,1.06)':"
                       f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:"
                       f"s={W}x{H}:fps={FPS},format=yuv420p")
                run([FF, "-y", "-hide_banner", "-loglevel", "error", "-an", "-i", str(sp),
                     "-filter_complex", f"[0:v]{vf}[v]", "-map", "[v]",
                     "-r", str(FPS), "-t", str(d), "-c:v", "libx264", "-crf", "16",
                     "-preset", "veryfast", "-threads", str(THREADS),
                     "-pix_fmt", "yuv420p", str(outp)])
                manifest.append(dict(i=i, name=name, kind=kind, dur=d, src=sp.name,
                                     label=label, note=note, src_dur=round(sd, 3),
                                     fill=round(pad, 3), real=real))
                print(f"  [{i:02d}] {name:6s} video  源{sd:6.2f}s → {d}s  冻结补长 {pad:.2f}s  ({sp.name})")
                continue

        if kind == "still":
            sp = resolve_src(name, src)
            if sp is None:
                kind, real = "pend", False
            else:
                rate = round(0.10 / (d * FPS), 6)     # 全槽缓慢推近 ~10%
                vf = (f"[0:v]split=2[a][b];"
                      f"[a]scale={W}:{H}:force_original_aspect_ratio=increase,"
                      f"crop={W}:{H},boxblur=28:1[bg];"
                      f"[b]scale={W}:-2[fg];"
                      f"[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1,"
                      f"zoompan=z='min(1+{rate}*on,1.10)':"
                      f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:"
                      f"s={W}x{H}:fps={FPS},format=yuv420p[v]")
                run([FF, "-y", "-hide_banner", "-loglevel", "error",
                     "-loop", "1", "-framerate", str(FPS), "-t", str(d), "-i", str(sp),
                     "-filter_complex", vf, "-map", "[v]",
                     "-r", str(FPS), "-t", str(d), "-c:v", "libx264", "-crf", "16",
                     "-preset", "veryfast", "-threads", str(THREADS),
                     "-pix_fmt", "yuv420p", str(outp)])
                manifest.append(dict(i=i, name=name, kind=kind, dur=d, src=sp.name,
                                     label=label, note=note, real=real))
                print(f"  [{i:02d}] {name:6s} still  KenBurns {d}s  「{note}」  ({sp.name})")
                continue

        # pend：石板蓝"素材未出"卡（不用近黑，避免被误认成画面黑屏）
        run([FF, "-y", "-hide_banner", "-loglevel", "error",
             "-f", "lavfi", "-i", f"color=c=0x2E3A46:s={W}x{H}:r={FPS}:d={d}",
             "-t", str(d), "-c:v", "libx264", "-crf", "16", "-preset", "veryfast",
             "-threads", str(THREADS), "-pix_fmt", "yuv420p", str(outp)])
        manifest.append(dict(i=i, name=name, kind="pend", dur=d, src=None,
                             label=label, note=note, real=False))
        print(f"  [{i:02d}] {name:6s} PEND   {d}s  「{note}」")

    (OUT / "_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


# ============================ 2. 视频轨拼接 ============================
def concat_video():
    lst = OUT / "_concat.txt"
    lst.write_text("\n".join(
        f"file '{str(SLOTS / f'{i:02d}_{n}.mp4').replace(chr(92), '/')}'"
        for i, (n, *_rest) in enumerate(T, 1)) + "\n", encoding="utf-8")
    vp = OUT / "_video.mp4"
    run([FF, "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0",
         "-i", str(lst), "-c:v", "libx264", "-crf", "16", "-preset", "veryfast",
         "-threads", str(THREADS), "-pix_fmt", "yuv420p", "-r", str(FPS), str(vp)])
    print(f"  视频轨拼接完成：{dur_of(vp):.3f}s -> {vp.name}")
    return vp


# ============================ 3. 混音 ============================
def build_audio(total):
    ap = OUT / "_audio.wav"
    cmd = [FF, "-y", "-hide_banner", "-loglevel", "error", "-i", str(DIALOGUE)]
    if BGM.exists():
        cmd += ["-stream_loop", "-1", "-i", str(BGM)]
    if BGM.exists():
        fc = (f"[0:a]aformat=sample_rates=48000:channel_layouts=stereo,"
              f"volume=4dB,apad[d];"
              f"[1:a]aformat=sample_rates=48000:channel_layouts=stereo,"
              f"volume=0.12,atrim=0:{total},asetpts=N/SR/TB,"
              f"afade=t=in:st=0:d=1.5,afade=t=out:st={total-4:.2f}:d=4[b];"
              f"[d][b]amix=inputs=2:duration=longest:normalize=0,"
              f"atrim=0:{total},asetpts=N/SR/TB[out]")
    else:
        fc = (f"[0:a]aformat=sample_rates=48000:channel_layouts=stereo,"
              f"volume=4dB,apad,atrim=0:{total},asetpts=N/SR/TB[out]")
    cmd += ["-filter_complex", fc, "-map", "[out]",
            "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2", str(ap)]
    run(cmd)
    print(f"  混音完成：台词 +4dB ＋ BGM 0.12 ＝ {dur_of(ap):.3f}s")
    return ap


# ============================ 4. 字幕（ASS，一次生成两种用途） ============================
def build_ass():
    head = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Shot,SimHei,36,&H00FFFFFF,&H000000FF,&H00202020,&HA0000000,-1,0,0,0,100,100,1,0,1,2,1,7,0,0,0,1
Style: Tag,SimHei,30,&H0000C0FF,&H000000FF,&H00202020,&HA0000000,-1,0,0,0,100,100,0,0,1,2,1,9,0,0,0,1
Style: Sub,SimHei,56,&H00FFFFFF,&H000000FF,&H00101010,&HA0000000,-1,0,0,0,100,100,0,0,1,3,2,2,80,80,300,1
Style: Big,SimHei,76,&H0000C8FF,&H000000FF,&H00101010,&HA0000000,-1,0,0,0,100,100,2,0,1,3,2,5,0,0,0,1
Style: Mid,SimHei,42,&H00D0D0D0,&H000000FF,&H00101010,&HA0000000,0,0,0,0,100,100,1,0,1,2,1,5,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines, t0 = [], 0.0
    for name, kind, d, src, label, note in T:
        real = kind != "pend" and resolve_src(name, src) is not None
        lines.append(f"Dialogue: 0,{ts(t0)},{ts(t0 + d)},Shot,,0,0,0,,"
                     f"{{\\pos(56,58)\\an7}}{name}  ｜  {note}")
        if not real:
            lines.append(f"Dialogue: 0,{ts(t0)},{ts(t0 + d)},Tag,,0,0,0,,"
                         f"{{\\pos(56,108)\\an7}}⚠ 槽位空 · 非成片画面")
            lines.append(f"Dialogue: 0,{ts(t0)},{ts(t0 + d)},Big,,0,0,0,,"
                         f"{{\\pos(540,900)\\an5}}此镜素材未出")
            lines.append(f"Dialogue: 0,{ts(t0)},{ts(t0 + d)},Mid,,0,0,0,,"
                         f"{{\\pos(540,1010)\\an5}}{note}")
        t0 += d
    for a, b, txt in DIALOGUE_SUBS:
        lines.append(f"Dialogue: 1,{ts(a)},{ts(b)},Sub,,0,0,0,,"
                     f"{{\\pos(540,1610)\\an2}}{txt}")
    (OUT / "subs.ass").write_text(head + "\n".join(lines) + "\n", encoding="utf-8")
    print(f"  字幕文件生成：{len(lines)} 条事件（16 槽标签 + 10 台词）")


# ============================ 5. 出最终两版 ============================
def finalize(vp, ap, total):
    fonts = OUT / "font.ttf"
    if not fonts.exists():
        shutil.copy(FONTSRC, fonts)

    a_out = OUT / "E1_粗剪_节奏预览.mp4"
    run([FF, "-y", "-hide_banner", "-loglevel", "error", "-i", str(vp), "-i", str(ap),
         "-filter_complex", "[0:v]subtitles=subs.ass:fontsdir=.,format=yuv420p[v]",
         "-map", "[v]", "-map", "1:a",
         "-t", str(total), "-c:v", "libx264", "-crf", "18", "-preset", "veryfast",
         "-threads", str(THREADS), "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
         "-movflags", "+faststart", str(a_out)], cwd=str(OUT))

    b_out = OUT / "E1_粗剪_纯净版.mp4"
    run([FF, "-y", "-hide_banner", "-loglevel", "error", "-i", str(vp), "-i", str(ap),
         "-map", "0:v", "-map", "1:a", "-c:v", "copy",
         "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
         "-t", str(total), "-movflags", "+faststart", str(b_out)])
    print(f"  成品 A（带标注）：{dur_of(a_out):.3f}s  {a_out.name}")
    print(f"  成品 B（纯净）  ：{dur_of(b_out):.3f}s  {b_out.name}")


# ============================ 6. 槽位表 ============================
def write_table(manifest):
    tot = sum(m["dur"] for m in manifest)
    # 诚实口径：真实运动画面只算「视频槽的实际播放段」，冻结补长不算
    motion = sum(min(m.get("src_dur") or 0, m["dur"]) for m in manifest if m["kind"] == "video")
    freeze = sum(m.get("fill") or 0 for m in manifest if m["kind"] == "video")
    still = sum(m["dur"] for m in manifest if m["kind"] == "still")
    pend = sum(m["dur"] for m in manifest if m["kind"] == "pend")
    L = ["# E1 粗剪 · 槽位表", "",
         f"> 时间轴 **{tot:.1f}s** ｜ 分镜 E1 原设计 86s", "",
         "## 画面构成（诚实口径）", "",
         "| 类别 | 时长 | 占比 | 说明 |",
         "|---|---|---|---|",
         f"| ✅ **真实运动画面** | **{motion:.2f}s** | **{motion/tot*100:.0f}%** | H3 出片里真正在动的部分 |",
         f"| ⏸ 冻结补长（画面静止·仅轻推） | {freeze:.1f}s | {freeze/tot*100:.0f}% | 素材时长不足槽位，末帧冻结 |",
         f"| ⚠️ 静帧 + Ken Burns | {still:.1f}s | {still/tot*100:.0f}% | **红果禁 >2s 静态，成片前必须补真实运动** |",
         f"| ❌ 待补空槽 | {pend:.1f}s | {pend/tot*100:.0f}% | 素材尚未产出 |",
         "",
         "> 判据（红果自检）：连续 3 秒内是否有**真实运动**（角色动作/环境运动/镜头运动）？三者全无＝图片轮播，直接否决。",
         "> 当前 Ken Burns 只是预览替身，不计入合格。",
         "",
         "## 逐槽明细", "",
         "| # | 槽 | 时长 | 类型 | 素材 | 源时长 | 冻结补长 | 内容 |",
         "|---|---|---|---|---|---|---|---|"]
    for m in manifest:
        kind = {"video": "视频", "still": "静帧+KB", "pend": "**待补**"}[m["kind"]]
        src = m.get("src") or "—"
        sd = f'{m["src_dur"]:.2f}s' if m.get("src_dur") else "—"
        fill = f'{m["fill"]:.2f}s' if m.get("fill") else "—"
        L.append(f'| {m["i"]} | {m["name"]} | {m["dur"]}s | {kind} | {src} | {sd} | {fill} | {m["note"]} |')
    L += ["", "## 缺口清单（待出片 / 待补运动）", ""]
    gaps = [f'- **{m["name"]}**（{m["dur"]}s，槽位空）：{m["note"]}'
            for m in manifest if m["kind"] == "pend"]
    L += gaps or ["（无空槽）"]
    if freeze > 0:
        L += ["", "**素材时长不足、靠冻结撑住的槽**（需重出更长的段）：", ""]
        L += [f'- {m["name"]}：槽 {m["dur"]}s，源仅 {m.get("src_dur", 0):.2f}s，冻结 {m.get("fill", 0):.2f}s'
              for m in manifest if (m.get("fill") or 0) > 0.02]
    (OUT / "槽位表.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"  槽位表写入：真实运动 {motion:.2f}s ｜ 冻结 {freeze:.1f}s ｜ 静帧 {still:.1f}s ｜ 待补 {pend:.1f}s")


def resolve_slot_names(name, src):
    """**纯解析**：返回该槽实际会用到的文件名列表（**不写任何文件**，无副作用）。

    与 resolve_src 保持同一套 PREFER 优先级，但只回答"会用到哪些文件"，
    给 gate_style 的 `--slots` 真源清单用（resolve_src 会为多段槽生成 _merge_*.mp4，
    门禁侧不该触发写副作用）。
    """
    for cand in PREFER.get(name, [src]):
        if isinstance(cand, (list, tuple)):
            if all((E1 / c).exists() for c in cand):
                return [str(c) for c in cand]
            continue                      # 多段槽要求"全部存在"，否则换下一个候选
        if (E1 / cand).exists():
            return [str(cand)]
    # 一个候选都不成立 → 返回**声明名**，让门禁把该槽报成"未被扫描覆盖"（缺素材由 precheck_slots 拦）
    if isinstance(src, (list, tuple)):
        return [str(c) for c in src]
    return [str(src)]


def export_slots(ep: int = 1) -> Path:
    """把装配表 T 的解析结果导出为真源清单，供 gate_style --slots 比对。

    目的：让"受检对象"由**装配真源**决定，而不是让门禁靠命名规则去猜 ——
    发现 C 就是猜错的后果（门禁核 `1-5a_红果规格.mp4`，成片用的是 `1-5a-ref_红果规格.mp4`；
    1-9a 同理，成片用的是取用版 `1-9a-trim_红果规格.mp4`）。
    """
    items = [{"seg": name, "files": resolve_slot_names(name, src)}
             for (name, _kind, _dur, src, _tag, _note) in T]
    out = E1 / "_qc" / f"slots_E{ep}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"ep": ep, "slots": items}, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    return out


def precheck_style(ep: int = 1) -> tuple[bool, str]:
    """装配前**画风门禁**（2026-09-29 新增；2026-09-30 改为 fail-closed + 真源比对）。

    由来：E1 的 `1-9b` 是旧**写实版** —— 顾长守旧参考图是写实渲染，而 H3 的 Ref2VA 下
    「**参考图画风权重 > prompt 文字描述**」，所以出片必然半写实；其余段是 3D 卡通。
    两者混进同一支成片 → 画风断裂，比单点缺陷更刺眼。
    而 `gate_film`（成片质检）与 `qc_gate`（出片质检）**都检不出「画风不符」** ——
    必须在**装配前**由 `gate_style.py` 拦一道（画风台账核验，阈值/口径见该脚本文件头）。

    2026-09-30 两处加严（三模型复检第 1 轮的一致意见）：
      ① **真源比对**：把 T 解析出的文件清单导出成 slots JSON 传给门禁（--slots），
         使其校验"清单内每个文件都被扫描覆盖"——堵住"核错文件"（发现 C / 1-9a）。
      ② **fail-closed**：一律带 `--strict` 跑门禁，**rc != 0 即不放行**；门禁跑不成、
         清单导不出、依赖缺失，都**不放行**（不再"未验证就放行"——那是假绿通道）。
         顺带消除了旧版"读 JSON 的 missed、路径写死 E1"的缺陷：现在只看退出码。

    返回 (是否放行, 说明)。
    """
    # ⚠ **跨插件引用**：gate_style.py 属 stage-gates 插件，与本文件不同目录 ——
    #   迁移后 `HERE / "gate_style.py"` 是断链（2026-09-30 实测：装配被 fail-closed 拒收）。
    gp = _proj_mod().plugin_file("gate_style.py")
    if not gp.exists():
        return False, "缺 gate_style.py → 画风**无法验证**（fail-closed：不予放行）"
    if not CV_PY.exists():
        return False, f"缺 {CV_PY.name} → 画风**无法验证**（fail-closed：不予放行）"
    try:
        sj = export_slots(ep)
    except Exception as e:  # noqa: BLE001
        return False, f"真源清单导出失败（{type(e).__name__}: {e}）→ 无法证明受检对象 = 装配对象，不予放行"
    try:
        p = subprocess.run([str(CV_PY), str(gp), "--ep", str(ep), "--strict", "--slots", str(sj)],
                           cwd=str(HERE), capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=1800)
    except Exception as e:  # noqa: BLE001
        return False, f"画风门禁未跑成（{type(e).__name__}）→ **未验证**（fail-closed：不予放行）"
    out = (p.stdout or "") + (p.stderr or "")
    if p.returncode == 0:
        return True, ""
    # 只抓**结果行**（格式：`<段名><空格>FAIL<空格><说明>`）—— 早期版本用 `"FAIL" in l`
    # 会连"『FAIL 0』是假绿"这类提示行一起抓进来，摘要变成一锅粥。
    bad = []
    for l in out.splitlines():
        m = re.match(r"^\s*(\S+)\s+(FAIL|UNVERIFIED)\s+(.*)$", l.strip())
        if m:
            bad.append(f"{m.group(1)} {m.group(2)}: {m.group(3)[:100]}")
    # 盲区行（漏扫 / 未覆盖）也带进摘要，否则"为什么拒"看不出来
    for l in out.splitlines():
        ls = l.strip()
        if ls.startswith("✗ 漏扫自检") or ls.startswith("✗ 真源比对") or ls.startswith("✗ --slots"):
            bad.append(ls[:160])
    return False, "；".join(bad[:6]) if bad else f"画风门禁 rc={p.returncode}（非 0，一律不放行）；见 gate_style.py 报告"


def precheck_slots() -> tuple[list, list]:
    """装配前门禁：**有空槽就拒绝出片**（2026-09-29 新增）。

    为什么必须放在装配侧（而不是只靠成片质检）：装配脚本原本在素材缺失时
    **静默降级为占位色**（`kind="pend"`）并照常出片 —— 结果 E1 预览版里混进
    **24.0s 空槽（占全片 28%）**，而 `blackdetect` 抓不到（占位色是深灰蓝不是纯黑），
    一直报「全片无黑场 PASS」。装配侧知道"哪一槽没素材"，本应比事后质检**更早**发现。

    返回 (缺素材的槽, 素材过短的槽)。
    """
    missing, short = [], []
    for (name, kind, d, src, label, note) in T:
        if kind != "video":
            continue
        sp = resolve_src(name, src)
        if sp is None:
            missing.append(f"{name}（应为 {d:g}s）← {src}")
            continue
        try:
            sd = dur_of(sp)
        except Exception:  # noqa: BLE001
            continue
        if sd < d - 0.05:
            short.append(f"{name}：素材 {sd:.2f}s < 该槽 {d:g}s（差 {d - sd:.2f}s 靠克隆末帧补）")
    return missing, short


if __name__ == "__main__":
    args = sys.argv[1:]
    only = next((a for a in args if not a.startswith("--")), None)
    allow_ph = "--allow-placeholder" in args
    allow_style_skip = "--allow-style-mismatch" in args
    OUT.mkdir(parents=True, exist_ok=True)
    if "--table-only" in args:          # 只重算槽位表（不重渲染）
        man = json.loads((OUT / "_manifest.json").read_text(encoding="utf-8"))
        write_table(man)
        raise SystemExit(0)
    if "--derive" in args:              # 只刷新派生物（= 取用版），不装配
        print("=" * 70)
        print("派生：按 DERIVED 表刷新取用版（源素材重出后必跑）")
        print("=" * 70)
        derive_all(force="--force" in args)
        raise SystemExit(0)

    print("=" * 70)
    print("STEP 0  装配前门禁（空槽 / 素材过短 / 画风）")
    print("=" * 70)
    miss, short = precheck_slots()
    if short:
        print(f"  ⚠ {len(short)} 个槽素材短于声明时长（末帧克隆补足 → 会产出静态段）：")
        for x in short:
            print(f"      · {x}")
    if miss:
        print(f"  ✗ {len(miss)} 个槽**没有素材**，装配会降级为占位色（= 空槽混进成片）：")
        for x in miss:
            print(f"      · {x}")
        if not allow_ph:
            print("\n  拒收：**有空槽就不出片**。先把缺的段补齐，或用 `--allow-placeholder`"
                  "\n  显式接受占位（仅用于看剪辑节奏的粗剪预览，**不可交付**）。")
            raise SystemExit(3)
        print("  ⚠ 已按 `--allow-placeholder` 继续 —— 该产物**含占位空槽，不得交付**。")
    else:
        print(f"  ✓ 全部 {len([1 for x in T if x[1] == 'video'])} 个 video 槽素材齐备")

    # ---- 派生物新鲜度（与"空槽""画风"并列的第三个独立判据）----
    # 素材齐备 ≠ 用的就是最新素材：派生物（如 1-9a 的取用版）可能滞后于源。
    dprobs = check_derived()
    if dprobs:
        print(f"  ✗ {len(dprobs)} 项派生物与源**不同步**（新素材会被旧派生品顶掉）：")
        for x in dprobs:
            print(f"      · {x}")
        if "--allow-stale-derived" not in args:
            print("\n  拒收：派生物滞后 = 装配核的不是最新素材（同发现 C 的坑）。"
                  "\n  先跑 `python assemble_e1.py --derive` 刷新；确要看旧版才用 `--allow-stale-derived`。")
            raise SystemExit(3)
        print("  ⚠ 已按 `--allow-stale-derived` 继续 —— 该产物**用的是旧派生物，不得交付**。")
    else:
        print("  ✓ 派生物与源同步（取用版溯源已核）")

    # ---- 画风门禁（与"空槽"是**两个独立判据**：素材齐备 ≠ 画风一致）----
    ok_style, why_style = precheck_style()
    if not ok_style:
        print(f"  ✗ 画风门禁 FAIL：{why_style}")
        if not allow_style_skip:
            print("\n  拒收：**画风不符的段不得混进成片**（旧写实版须先重出为卡通版，"
                  "再回填 产线/_style_baseline.json）。")
            print("  若只是看剪辑节奏，可加 `--allow-style-mismatch` 显式接受 —— "
                  "该产物**画风不统一，不得交付**。")
            raise SystemExit(3)
        print("  ⚠ 已按 `--allow-style-mismatch` 继续 —— 该产物**画风不统一，不得交付**。")
    elif why_style:
        print(f"  ⚠ 画风门禁：{why_style}")
    else:
        print("  ✓ 画风门禁通过（台账核验：全部段已确认卡通版）")
    print()

    print("=" * 70)
    print("STEP 1  逐槽渲染")
    print("=" * 70)
    man = render_slots()
    total = round(sum(m["dur"] for m in man), 3)
    print(f"  时间轴合计 {total}s")
    if only == "--slots":
        write_table(man); raise SystemExit(0)

    print("=" * 70)
    print("STEP 2  视频轨拼接")
    print("=" * 70)
    vp = concat_video()

    print("=" * 70)
    print("STEP 3  混音")
    print("=" * 70)
    ap = build_audio(total)

    print("=" * 70)
    print("STEP 4  字幕生成")
    print("=" * 70)
    build_ass()

    print("=" * 70)
    print("STEP 5  出片")
    print("=" * 70)
    finalize(vp, ap, total)

    print("=" * 70)
    print("STEP 6  槽位表")
    print("=" * 70)
    write_table(man)
    print("\n完成。")
