# -*- coding: utf-8 -*-
"""
短剧单集**粗剪装配器**（通用能力，与具体剧集解耦）
------------------------------------------------------------
做两件事：
  1) 按分镜时间轴把现有素材铺进槽位，缺的槽位用「待补卡」明确标注；
     已出视频按原速播放、不足槽位的部分冻结补长；静帧用 Ken Burns 推拉。
  2) 铺台词轨（逐句对齐）+ BGM 低电平垫底。

⭐ **本脚本只有「怎么装配」，没有「装配什么」**：
   槽位时间轴 / 台词 / 派生物 / 素材候选 / 输出文件名全是**内容本体**，
   一律外置到 `产线/_project_data/<集>_assemble.json`（见 SCOPE.md §6.4 B 类内容搬迁）。
   换剧 = 换数据包（`PRODLINE_EP_DATA=<json>`），**不用改这个脚本**。

产出（文件名取自数据包 `outputs`）：
  · 评审版 —— 带镜号标签 + 台词硬字幕（**仅内部看节奏，不可交付**）
  · 交付版 —— 无镜号标注 + 常驻 AI 标识 + 码率对齐红果底线（`--delivery`）
  · 纯净版 —— 无标签无字幕，看画面用
  · 槽位表 —— 每槽素材/状态/时长
可重跑：某段出片后直接再跑一次即可自动并入。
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
import subprocess, sys, os, json, shutil, shlex, re, hashlib
from pathlib import Path

FF = str(_proj_mod().H3_ROOT) + r"\.h3-workbench\bin\ffmpeg.exe"
FFP = str(_proj_mod().H3_ROOT) + r"\.h3-workbench\bin\ffprobe.exe"
ROOT = Path(str(_proj_mod().PROJ))
HERE = Path(__file__).resolve().parent
CV_PY = Path(str(_proj_mod().LATENTSYNC_ROOT) + r"\.venv\Scripts\python.exe")   # 图像关（cv2/numpy/insightface）走这个 venv
FONTSRC = Path(r"C:\Windows\Fonts\simhei.ttf")

W, H, FPS = 1080, 1920, 30
THREADS = 8          # 给正在跑的 H3 留 CPU

# 交付规格后缀（命名约定的一部分，属"能力"而非"某一集内容"）：
# 平台规格版文件名统一为 `<base>_红果规格.mp4`（`base` 即镜号，如 `1-2b`）。
# ⚠ `_口型` / `_sr` 等后处理标记**一律插在本后缀之前**，见 `sr_variant()`。
SPEC_SUFFIX = "_红果规格"

# ============================ 内容包（项目侧） ============================
# ⭐ 本文件里**不应再出现剧情 / 角色名 / 镜号 / 台词** —— 那些是"内容本体"，
#    一律外置到 `产线/_project_data/<集>_assemble.json`，能力仓库只留通用装配逻辑。
#    缘由见 `SCOPE.md` §6.4：内容耦合会让"能力仓库"退化成"某部剧的私有脚本"，
#    换剧、换机、给别人复用都要改代码。用 `PRODLINE_EP_DATA=<json>` 可指向别的数据包。
def _data_pack_path() -> Path:
    """装配数据包位置 —— **一律在项目侧**（`产线/_project_data/`）。

    优先级：环境变量 `PRODLINE_EP_DATA`
            → 项目侧 `pipeline.json` 的 `active_assemble_data`
            → `_project_data/` 下**唯一**的 `*_assemble.json`
            → 报错

    ⚠ 不在这里写死某一集的包名 —— 那是**内容**（换剧 / 换集都要改代码）。
    """
    env = os.environ.get("PRODLINE_EP_DATA")
    if env:
        return Path(env)
    d = _proj_mod().PROJECT_DATA
    named = _proj_mod().project_data("pipeline").get("active_assemble_data")
    if named:
        return d / named
    cands = sorted(d.glob("*_assemble.json")) if d.is_dir() else []
    if len(cands) == 1:
        return cands[0]
    raise SystemExit(
        f"✗ 无法确定装配数据包：{d} 下有 {len(cands)} 个 `*_assemble.json`\n"
        f"  （0 个 = 还没准备；≥2 个 = 歧义）\n"
        f"  任选其一：设 PRODLINE_EP_DATA=<json>，"
        f"或在 {d / 'pipeline.json'} 里配 active_assemble_data")


EP_DATA = _data_pack_path()
if not EP_DATA.exists():
    raise SystemExit(
        f"缺装配数据包：{EP_DATA}\n"
        f"  装配器本身不知道『要装配什么』—— 那是项目内容，不在能力仓库里。\n"
        f"  用 PRODLINE_EP_DATA=<json> 指定，或把数据包放到 产线/_project_data/。")
_D = json.loads(EP_DATA.read_text(encoding="utf-8"))

EP = ROOT / _D["ep_dir"]              # 本集工作目录（成片/<集>）
OUT = EP / _D["cut_dir"]
SLOTS = OUT / "slots"
BGM = ROOT / _D["bgm"]
DIALOGUE = ROOT / _D["dialogue_wav"]
OUT_NAMES = _D["outputs"]


def _out_path(key: str) -> Path:
    """输出文件名**一律来自数据包** `outputs`；缺键即报错。

    ⚠ 不写"看着合理"的默认名（如 `E1_交付版.mp4`）—— 那正是**内容回流进代码**的入口，
      本插件的解耦守卫正是抓到 4 处这种兜底默认值才补的这一条。
    """
    name = OUT_NAMES.get(key)
    if not name:
        raise SystemExit(f"✗ 装配数据包缺 `outputs.{key}`：{EP_DATA}")
    return OUT / name

LABEL = _D.get("label", "")                       # 集标签，仅用于文档标题
DESIGN_DUR = _D.get("design_duration_s")          # 分镜原设计时长（s），可缺省

# ---- 时间轴（内容，取自数据包）----
# 每项 = (槽名, 类型, 时长s, 素材 str|list[str], 镜号标签, 说明)
T = [tuple(x) for x in _D["slots"]]

# ---- 优先使用的新版素材（内容，取自数据包）----
# ⚠ 命名纪律（留在能力侧，因为它约束的是**解析规则**而非某一集内容）：
#   派生物后缀必须是 **ASCII 且置于 `_红果规格` 之前**，否则 gate_style 的段名正则
#   认不出 → 真源比对记 UNCOVERED → 拒绝装配（fail-closed）。
#   旧名 `1-9a_红果规格_裁尾.mp4`（中文后缀 + 在规格之后）正是因此长期 UNCOVERED。
PREFER = {k: list(v) for k, v in _D.get("prefer", {}).items()}

# ---- 派生物（内容，取自数据包）----
# 通用部分（**不是内容**）：派生物必须登记在此表；`--derive` 生成时把**源的 md5** 写进 sidecar；
#   装配前门禁比对"当前源 md5 == sidecar 记录"，不一致或缺 sidecar → **拒收**（fail-closed）。
#   由来：源素材重出后若忘了刷新派生物，装配会**静默继续用旧派生物** —— 新素材被顶掉且无人察觉
#   （与"发现 C"同型的坑）。
# 生成参数的三条硬约束（2026-09-30 两次实踩，逐条踩出来的），同样属能力侧：
#   ① **必须带音轨** —— 首版用 `-an` 裁 → qc_gate L1 判 FAIL「无音轨」；
#   ② **码率必须 ≥ 红果 5500 底线** —— 次版用 `-crf 16` → 仅 5179kbps，同样会 FAIL；
#   ③ **不能用 `-c copy` 偷懒** —— H3 输出关键帧极稀疏，copy 的 `-ss` 会退回到片头（实测起点
#      YAVG 18.0 == 原片 t=0，根本没裁掉）→ 必须重编码。
DERIVED = _D.get("derived", {})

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
        src, out = EP / d["src"], EP / d["out"]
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
        src, out = EP / d["src"], EP / d["out"]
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

    ⚠ 2026-09-30 起：**优先取 `_sr/` 下的超分版**。背景 —— H3 自带的"生成式超分 x3"
    实测与纯 lanczos 放大**肉眼无差**（没补出细节），故改用 SeedVR2 重做超分，
    产物统一落 `成片/E1/_sr/<同名>`；原 `_红果规格.mp4` 保留作对照与回退。
    `_sr/` 下没有该文件时自动回退原路径 ⇒ 未超分的段行为不变。
    """
    for cand in PREFER.get(name, [src]):
        if isinstance(cand, (list, tuple)):
            parts = [EP / _sr_name(c) for c in cand]
            if all(p.exists() for p in parts):
                # "有后处理版"= `_sr_name` 真的切到了 `_sr/`（而不是回退原名）。
                # ⚠ 别自己拼 `_sr/<原名>` —— 那与 sr_variant 的命名分叉，会误报。
                have = [_sr_name(c) != c for c in cand]
                if any(have) and not all(have):
                    # 混用会造出"一段锐一段软"的拼接段，且不会被其他门禁发现 → 显式告警
                    print(f"  ⚠ {name}：多段拼接中只有部分段有超分版 {have} —— 画质会不齐")
                SLOTS.mkdir(parents=True, exist_ok=True)
                return concat_files(parts, SLOTS / f"_merge_{name}.mp4")
            continue
        p = EP / _sr_name(cand)
        if p.exists():
            return p
    return None


# ---- 台词硬字幕（内容，取自数据包）----
# 每项 = (起s, 止s, 文本)。时间轴按**台词音频里真正发声的起止点**（RMS 门限）定，
# 不是名义 wav 时长。
DIALOGUE_SUBS = [tuple(x) for x in _D.get("subs", [])]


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
def build_ass(delivery: bool = False):
    """delivery=True → **交付版**：不烧镜号标注、右下角常驻 AI 标识（平台强制）。

    为什么必须分两版：`--粗剪_节奏预览` 烧的是**评审用标注**（镜号 + 说明），
    它只能给人看剪辑节奏，**不能交付** —— 曾有一次「镜号 ｜ <内部镜次描述>」的
    内部备注**漏进了成片**。交付版同时补齐此前缺失的 AI 生成内容标识。
    """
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
Style: AI,SimHei,28,&H78FFFFFF,&H000000FF,&H00101010,&HA0000000,0,0,0,0,100,100,0,0,1,2,1,3,36,36,36,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines, t0 = [], 0.0
    for name, kind, d, src, label, note in T:
        real = kind != "pend" and resolve_src(name, src) is not None
        if not delivery:          # 交付版不烧镜号 / 说明（那是内部评审标注）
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
    if delivery:
        # AI 生成内容标识：**常驻全片**（2026-09-01 起强制）。
        # 此前只做在预览版上，交付版整条缺失 —— 属合规硬缺口，不是装饰。
        lines.append("Dialogue: 9,0:00:00.00,9:59:59.99,AI,,0,0,0,,"
                     "{\\pos(1036,1876)\\an3}AI 辅助制作 · 画面与配音均为人工智能生成")
    (OUT / "subs.ass").write_text(head + "\n".join(lines) + "\n", encoding="utf-8")
    tags = "" if delivery else "16 槽标签 + "
    print(f"  字幕文件生成：{len(lines)} 条事件（{tags}10 台词"
          f"{' + AI 标识' if delivery else ''}）")


# ============================ 5. 出最终两版 ============================
def finalize(vp, ap, total, delivery: bool = False):
    fonts = OUT / "font.ttf"
    if not fonts.exists():
        shutil.copy(FONTSRC, fonts)

    # 交付版必须**重编码**：① 要烧硬字幕（红果要求硬字幕）② 要抬码率。
    # 旧版 `-crf 18` 实测只有 4915kbps < 红果 5500 底线 —— 这是**不合规**，
    # 不是"画质偏好"，所以交付版直接改成码率模式，不再用 crf。
    if delivery:
        a_out = _out_path("delivery")
        venc = ["-b:v", "8000k", "-maxrate", "12000k", "-bufsize", "16000k",
                "-preset", "medium"]
    else:
        a_out = _out_path("preview")
        venc = ["-crf", "18", "-preset", "veryfast"]
    run([FF, "-y", "-hide_banner", "-loglevel", "error", "-i", str(vp), "-i", str(ap),
         "-filter_complex", "[0:v]subtitles=subs.ass:fontsdir=.,format=yuv420p[v]",
         "-map", "[v]", "-map", "1:a",
         "-t", str(total), "-c:v", "libx264", *venc,
         "-threads", str(THREADS), "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
         "-movflags", "+faststart", str(a_out)], cwd=str(OUT))

    b_out = _out_path("clean")
    run([FF, "-y", "-hide_banner", "-loglevel", "error", "-i", str(vp), "-i", str(ap),
         "-map", "0:v", "-map", "1:a", "-c:v", "copy",
         "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
         "-t", str(total), "-movflags", "+faststart", str(b_out)])
    print(f"  成品 A（{'交付版·无镜号+AI标识' if delivery else '评审版·带镜号标注'}）："
          f"{dur_of(a_out):.3f}s  {a_out.name}")
    print(f"  成品 B（纯净）  ：{dur_of(b_out):.3f}s  {b_out.name}")


# ============================ 6. 槽位表 ============================
def write_table(manifest):
    tot = sum(m["dur"] for m in manifest)
    # 诚实口径：真实运动画面只算「视频槽的实际播放段」，冻结补长不算
    motion = sum(min(m.get("src_dur") or 0, m["dur"]) for m in manifest if m["kind"] == "video")
    freeze = sum(m.get("fill") or 0 for m in manifest if m["kind"] == "video")
    still = sum(m["dur"] for m in manifest if m["kind"] == "still")
    pend = sum(m["dur"] for m in manifest if m["kind"] == "pend")
    L = [f"# {LABEL} 粗剪 · 槽位表".strip(), ""]
    if DESIGN_DUR:
        L += [f"> 时间轴 **{tot:.1f}s** ｜ 分镜 {LABEL} 原设计 {DESIGN_DUR:g}s", ""]
    else:
        L += [f"> 时间轴 **{tot:.1f}s**", ""]
    L += ["## 画面构成（诚实口径）", "",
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
    _out_path("table").write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"  槽位表写入：真实运动 {motion:.2f}s ｜ 冻结 {freeze:.1f}s ｜ 静帧 {still:.1f}s ｜ 待补 {pend:.1f}s")


def _sr_name(c: str) -> str:
    """后处理版优先。优先级：口型版 > 超分版 > 原名。

    ⚠ 两道后处理都必须走此入口，且 `resolve_src`（取路径）、`resolve_slot_names`
    （给门禁列清单）、`precheck_lipsync`（核口型齐备）**必须共用同一套规则** ——
    否则门禁核的与你实际用的会分叉。
    （历史发现 C 就是这么来的：门禁核 `1-5a_红果规格.mp4`，成片用的却是
     `1-5a-ref_红果规格.mp4`。）

    命名约定（`成片/E1/_sr/`）：
      · 非说话镜 —— `<base>_红果规格.mp4`        （SeedVR2 超分）
      · 说话镜   —— `<base>_口型_红果规格.mp4`    （超分 → 再上 LatentSync 口型）

    ⭐ **`_口型` 必须插在规格后缀之前，不是追加到末尾**（2026-09-30 修）。
       旧实现写成 `f"_sr/{stem}_口型.mp4"` → 产出 `_sr/1-2b_红果规格_口型.mp4`，
       而门禁核的是 `_sr/1-2b_口型_红果规格.mp4` —— **两套名，互相看不见**。
       后果是 **fail-open**：口型版真做出来了，门禁放行，但 resolve_src 找不到它，
       装配照样用了没口型的画（= 本次"口型对不上"事故的翻版）。
       凡"生成方"与"核验方"各写各的名字，就会重演这个坑。

    **顺序不可颠倒**：LatentSync 必须吃超分后的画面 —— 它在 1080p 上人脸更大、
    对齐更准；反过来（先口型再超分）会让超分把已经固化的嘴形当"真细节"再放大一遍。
    """
    name = Path(c).name
    stem = name[:-4] if name.lower().endswith(".mp4") else name
    if stem.endswith(SPEC_SUFFIX):
        base = stem[: -len(SPEC_SUFFIX)]
        lip, plain = f"_sr/{base}_口型{SPEC_SUFFIX}.mp4", f"_sr/{stem}.mp4"
    else:
        lip, plain = f"_sr/{stem}_口型.mp4", f"_sr/{stem}.mp4"
    for cand in (lip, plain):
        if (EP / cand).exists():
            return cand
    return c


def sr_variant(c: str, kind: str) -> str:
    """**纯函数**：返回某个素材在 `_sr/` 下的约定文件名（不查存在、无副作用）。

    `kind` ∈ {"lip", "plain"}。`_sr_name` 的"查存在"版与 `precheck_lipsync` 的
    "核齐备"版都从这里取名字，**杜绝两处各写各的**。
    """
    name = Path(c).name
    stem = name[:-4] if name.lower().endswith(".mp4") else name
    if stem.endswith(SPEC_SUFFIX):
        base = stem[: -len(SPEC_SUFFIX)]
        return f"_sr/{base}_口型{SPEC_SUFFIX}.mp4" if kind == "lip" else f"_sr/{stem}.mp4"
    return f"_sr/{stem}_口型.mp4" if kind == "lip" else f"_sr/{stem}.mp4"


def audit_sr_dir(sr_dir: Path | None = None) -> tuple[list, list]:
    """`_sr/` 目录的**命名契约体检** —— 防「做了，但装配看不见」。

    背景（2026-10-01 实修的**真缺陷**，非假想）：超分批处理脚本产出的是
    `_sr/<镜>_seedvr1080.mp4`，而取用侧（`sr_variant` / `_sr_name`）认的是
    `_sr/<镜>_红果规格.mp4` —— 全库**没有任何改名环节**
    ⇒ 超分确实做了，装配却**静默回退原片**（`resolve_src` 找不到就返回原路径），
    一道告警都没有。它与口型链那两处断链（`_stageB_lipsync_regen.py` 指向已搬走的脚本、
    `_口型` 插错位置）**同型**：**产出方与消费方各写各的名字**。

    ⭐ 判据（方向刻意偏"硬"）：
      · `_sr/` 不存在 → 正常（本集没做后处理），返回空。
      · `_sr/` 存在且有 mp4、**却一个都不合契约** ⇒ **硬失败**
        （"扫到 0 个"正是"做了但看不见"的指纹 —— 空洞守卫）。
      · 有合规的 → 通过，但把**无主文件**逐条列出（不阻断，必须看得见）。

    返回 (确凿问题, 提示)。
    """
    d = Path(sr_dir) if sr_dir is not None else (EP / "_sr")
    if not d.exists():
        return [], []
    files = sorted(p for p in d.rglob("*.mp4") if p.is_file())
    if not files:
        return [], []
    contract = set()
    for row in T:
        src = row[3]
        for one in (src if isinstance(src, (list, tuple)) else [src]):
            contract.add(Path(sr_variant(one, "plain")).name)
            contract.add(Path(sr_variant(one, "lip")).name)
    ok = [p for p in files if p.name in contract]
    orphan = [p.relative_to(d).as_posix() for p in files if p.name not in contract]
    if not ok:                          # ⭐ 空洞守卫：有文件、认得出 0 个 ⇒ 硬失败
        return ([f"`{d.name}/` 下有 {len(files)} 个 mp4，但**按契约一个都认不出** "
                 f"⇒ 后处理白做（装配会静默用原片）。合规名形如 "
                 f"`{sorted(contract)[0]}`。无主文件：" + "、".join(orphan[:6])], [])
    return [], ([] if not orphan else
                [f"`{d.name}/` 相符 {len(ok)} / 共 {len(files)} —— 有 {len(orphan)} 个"
                 f"**无主文件**（取名不合契约，装配不会用）：" + "、".join(orphan[:6])])


def resolve_slot_names(name, src):
    """**纯解析**：返回该槽实际会用到的文件名列表（**不写任何文件**，无副作用）。

    与 resolve_src 保持同一套 PREFER 优先级，但只回答"会用到哪些文件"，
    给 gate_style 的 `--slots` 真源清单用（resolve_src 会为多段槽生成 _merge_*.mp4，
    门禁侧不该触发写副作用）。
    """
    for cand in PREFER.get(name, [src]):
        if isinstance(cand, (list, tuple)):
            if all((EP / _sr_name(c)).exists() for c in cand):
                return [_sr_name(c) for c in cand]
            continue                      # 多段槽要求"全部存在"，否则换下一个候选
        c = _sr_name(cand)
        if (EP / c).exists():
            return [c]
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
    out = EP / "_qc" / f"slots_E{ep}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"ep": ep, "slots": items}, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    return out


def precheck_style(ep: int = 1) -> tuple[bool, str]:
    """装配前**画风门禁**（2026-09-29 新增；2026-09-30 改为 fail-closed + 真源比对）。

    由来：E1 的 `1-9b` 是旧**写实版** —— 主角旧参考图是写实渲染，而 H3 的 Ref2VA 下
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


def precheck_lipsync() -> tuple[list, list]:
    """**说话镜必须已上口型** —— 本项目实踩（2026-09-30）。

    背景：素材因胸前幻觉伪字换 seed 重出后，口型链 `plugins/lipsync/_stageB_lipsync_regen.py`
    因引用的 `产线/lipsync_shot.py` **早已不存在**（脚本搬去了 `plugins/lipsync/`）而
    **从未真正运行** —— 不报错、无日志、静默跳过；装配于是直接用了 H3 原片，
    而 H3 原片是"泛化张嘴"，嘴动与台词相关 **−0.36**（等于各动各的）。

    ⭐ 关键教训：旧的四道门禁（空槽 / 素材过短 / 派生物新鲜度 / 画风）**没有一道会碰这件事**。
    "素材齐备"和"画风一致"都**不等于**"口型对得上" —— 这是**独立的判据**，
    必须单独设卡，否则整类缺陷会静默穿透。

    ⭐ 第二课（同日自查发现）：本门禁最初**自己写死**了文件名 `_sr/<shot>_口型_红果规格.mp4`，
    而取用侧 `_sr_name()` 生成的是 `_sr/<shot>_红果规格_口型.mp4` ——
    两套名互相看不见 = **fail-open**（口型版做了、门禁放行、装配却用不上）。
    ⇒ 现在**两边都从 `sr_variant()` 取名**，且受检对象直接取自**装配表 T**
    （不另立一份"我以为会装配什么"的清单）。

    判据：T 里每个槽的素材，若其镜号在 `产线/shots_manifest.json` 中 `speak=true`，
         则必须存在该素材的**口型版**（`sr_variant(src, "lip")`）。

    返回 (确凿缺失, 无法核验的提示)。**"核不了"不报 FAIL**（判不定不报 FAIL 铁律），
    只作提示带回给调用方打印。
    """
    mf = ROOT / "产线" / "shots_manifest.json"
    if not mf.exists():
        return [], ["缺 `产线/shots_manifest.json` → 口型**无法核验**（视为未验证，请人工确认）"]
    try:
        items = json.loads(mf.read_text(encoding="utf-8"))["items"]
    except Exception as e:  # noqa: BLE001
        return [], [f"shots_manifest 解析失败（{type(e).__name__}: {e}）→ 口型**无法核验**"]
    speaks = {it["shot"] for it in items if it.get("speak")}

    probs, seen = [], set()
    for (name, kind, d, src, label, note) in T:
        if kind != "video":
            continue
        cands = list(src) if isinstance(src, (list, tuple)) else [src]
        for c in cands:
            base = Path(c).name
            if base.lower().endswith(".mp4"):
                base = base[:-4]
            if base.endswith(SPEC_SUFFIX):
                base = base[: -len(SPEC_SUFFIX)]
            if base not in speaks:
                continue
            seen.add(base)
            want = sr_variant(c, "lip")
            if not (EP / want).exists():
                probs.append(f"{base}（槽 {name}）：缺 `{want}`")

    warns = [f"镜 {s} 声明为说话镜，但装配表 T 里没有对应槽 → 该镜口型**未被核验**"
             for s in sorted(speaks - seen)]
    return probs, warns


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


# ============================ 运动量门禁（第六道） ============================
def _motion_cfg() -> dict:
    """读项目侧 `产线/_project_data/drama_ext.json` → `motion_gate`。

    ⭐ **缺省值守恒**：没有该配置的项目拿到 `strict=False`（**只告警不拦**），
    与本次改造之前的行为**逐字一致** —— 本门禁不会打断任何既有项目的生产。

    为什么新门禁要能关：既有项目（如年兽）走的是全 H3 视频路线，且已交付；
    一道新硬门禁若在它们身上直接 fail-closed，等于**追溯性地把历史产物判死**。
    判据对了，但落地方式错了。要 strict 就到项目侧显式开。
    """
    d: dict = {"max_still_sec": 2.0, "window_sec": 3.0, "strict": False}
    try:
        pd = Path(str(_proj_mod().PROJECT_DATA))
        p = pd / "drama_ext.json"
        if p.exists():
            g = (json.loads(p.read_text(encoding="utf-8")) or {}).get("motion_gate") or {}
            if isinstance(g, dict):
                for k in list(d):
                    if k in g:
                        d[k] = g[k]
    except Exception:      # noqa: BLE001 —— 配置读不出 = 没配，走缺省；不得因此炸掉装配
        pass
    return d


def precheck_motion(cfg: dict | None = None) -> tuple[list, list]:
    """装配前门禁（第六道）：**结构性静止**。

    为什么必须有这一道：槽位表里早就写着三行判据 ——
        「红果禁 >2s 静态」「连续 3 秒内必须有真实运动」「Ken Burns 只是预览替身，不计入合格」
    但那三行**只是打印给人看的**。前五道 fail-closed 门禁（空槽 / 素材过短 /
    派生物 / 画风 / 口型）**没有一道会碰运动量**。年兽的教训就是"前四道全绿照样
    把片子交出去了"—— 口型门禁是这么补上的，这道同理。

    判据（按时间轴顺序推进）：
      ① 静帧槽（kind="still"）：整槽算静止（Ken Burns **不计入合格**）→ 超过阈值即问题
      ② 视频槽：真实运动只算 `min(源时长, 槽时长)`；**冻结补长部分算静止**
      ③ 连续静止累计超过 `window_sec` ⇒ 问题（不论分散在几个槽）

    ⚠ 本道只看**时间轴结构**（槽声明 + 素材时长），不做画面识别 ——
      画面级实测由 `drama-ext` 的 `motion-scan` 在**装配之后**对成片做（帧差 + 网格方差）。
      两道互补：结构挡"明显超长静止"，画面挡"看起来在动其实只是单层推拉"。

    返回 (problems, warns)。
    """
    c = cfg or _motion_cfg()
    max_still = float(c.get("max_still_sec", 2.0))
    win = float(c.get("window_sec", 3.0))
    probs: list = []
    warns: list = []

    run = 0.0            # 连续静止累计
    run_from = None      # 这段连续静止从哪个槽开始
    for (name, kind, d, src, label, note) in T:
        d = float(d)
        if kind == "video":
            sp = resolve_src(name, src)
            sd = 0.0
            if sp is None:
                # 空槽：由空槽门禁负责报错；这里只把它算作静止（占位色确实不动）
                run += d
                if run_from is None:
                    run_from = name
            else:
                try:
                    sd = dur_of(sp)
                except Exception:      # noqa: BLE001
                    warns.append(f"{name}：素材时长读不出 → 该槽运动量**未被核验**")
                    continue
                motion = max(0.0, min(sd, d))
                freeze = max(0.0, d - motion)
                if motion > 0.0:       # 有真实运动 ⇒ 打断连续静止
                    run = 0.0
                    run_from = None
                if freeze > max_still + 1e-6:
                    probs.append(
                        f"{name}：冻结补长 {freeze:.2f}s（槽 {d:g}s，源仅 {sd:.2f}s）"
                        f" —— 该段**画面完全静止**，超过 {max_still:g}s")
                run += freeze
                if run_from is None:
                    run_from = name
        elif kind == "still":
            if d > max_still + 1e-6:
                probs.append(f"{name}：静帧槽 {d:g}s > {max_still:g}s"
                             f"（**Ken Burns 不计入合格**）")
            run += d
            if run_from is None:
                run_from = name
        else:                          # pend：待补空槽，占位也是静止的
            run += d
            if run_from is None:
                run_from = name

        if run > win + 1e-6 and run_from:
            probs.append(f"自 {run_from} 起**连续静止 {run:.2f}s** > {win:g}s"
                         f"（角色动作 / 环境运动 / 镜头运动三者全无 = 图片轮播，直接否决）")
            run = 0.0
            run_from = None
    return probs, warns


if __name__ == "__main__":
    args = sys.argv[1:]
    only = next((a for a in args if not a.startswith("--")), None)
    allow_ph = "--allow-placeholder" in args
    allow_style_skip = "--allow-style-mismatch" in args
    delivery = "--delivery" in args     # 交付版：无镜号标注 + 常驻 AI 标识 + 码率对齐红果底线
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

    # ---- `_sr/` 命名契约体检（独立判据；**必须排在口型门禁之前**）----
    # 与其它几道不同：它不针对某一类**缺陷**，而是核"后处理产物**名字对不对得上**"。
    # 2026-10-01 实修：超分脚本产出 `_sr/<镜>_seedvr1080.mp4`，取用侧认的是
    # `_sr/<镜>_红果规格.mp4` ⇒ 超分**做了、装配看不见**（静默回退原片，零告警）。
    # ⚠ 顺序理由：口型门禁会 `SystemExit(3)` 早退。若本道排在它之后，一旦缺口型版，
    #   "名字全都不合契约"这种**更根本**的诊断就**永远显示不出来** —— 与闸门"不短路"同源。
    # ⚠ 本道**不设 bypass**：它不是剪辑/画风那种"可以取舍"的事，只能说明
    #   产出方与消费方的名字分叉了 —— 改名是唯一正解。
    srprobs, srwarns = audit_sr_dir()
    if srprobs:
        print("  ✗ `_sr/` 命名契约体检 FAIL：")
        for x in srprobs:
            print(f"      · {x}")
        print("\n  拒收：后处理产物**认不出来** = 与没做等价，却会让人以为做了。"
              "\n  修法：按 `sr_variant()` 的契约改名（生成方与消费方必须同名）。")
        raise SystemExit(3)
    print("  ✓ `_sr/` 命名契约体检通过（无后处理目录，或产物全部合契约）")
    for w in srwarns:
        print(f"  ⚠ {w}")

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

    # ---- 口型门禁（第四个独立判据）----
    # 空槽 / 素材过短 / 派生物 / 画风 **全过 ≠ 口型对得上**。本条是 2026-09-30
    # "口型对不上"事故后补的：那一版四道门禁全绿，照样把片子交出去了。
    lprobs, lwarns = precheck_lipsync()
    if lprobs:
        print(f"  ✗ {len(lprobs)} 个说话镜**没有口型版**（成片会『嘴动与台词无关』）：")
        for x in lprobs:
            print(f"      · {x}")
        if "--allow-no-lipsync" not in args:
            print("\n  拒收：说话镜未上口型 = 红果**直接否决项**。先跑口型链"
                  "（`plugins/lipsync/_stageB_lipsync_regen.py`），"
                  "\n  或用 `--allow-no-lipsync` 显式接受（仅预览，**不得交付**）。")
            raise SystemExit(3)
        print("  ⚠ 已按 `--allow-no-lipsync` 继续 —— 该产物**口型未对齐，不得交付**。")
    else:
        print("  ✓ 说话镜口型齐备")
    for w in lwarns:                    # "核不了"只提示，不拦（判不定不报 FAIL）
        print(f"  ⚠ {w}")

    # ---- 运动量门禁（第六个独立判据）----
    # 与前五道都不重叠：素材齐、派生物新、画风对、口型齐 —— **全过 ≠ 画面在动**。
    # 判据原文一直在槽位表里（禁 >2s 静态 / 连续 3s 须有真实运动 / Ken Burns 不计入），
    # 但从来只是"打印给人看"，没有任何一道会拦 —— 2026-10-01 补为 fail-closed。
    mcfg = _motion_cfg()
    mprobs, mwarns = precheck_motion(mcfg)
    if mprobs:
        tag = "拒收（strict）" if (mcfg.get("strict") and "--allow-static" not in args) else "告警"
        print(f"  ✗ {len(mprobs)} 处**结构性静止**（{tag}；红果按图片轮播直接否决）：")
        for x in mprobs:
            print(f"      · {x}")
        if mcfg.get("strict") and "--allow-static" not in args:
            print("\n  拒收：**静止超过阈值的段不得交付**。")
            print("  修法：补真实运动（多层视差 / 角色动效 / 镜头轨迹），"
                  "或重出更长的段以消除冻结补长。")
            print("  仅看剪辑节奏可加 `--allow-static` 显式接受 —— 该产物**不得交付**。")
            raise SystemExit(3)
        print("  ⚠ 本门禁当前为**告警模式**（项目侧 `drama_ext.json` → `motion_gate.strict`"
              " 未开启，缺省守恒不打断既有项目）—— 该产物**仍不得交付**。")
    else:
        print(f"  ✓ 运动量门禁通过（无 >{mcfg.get('max_still_sec', 2):g}s 静止，"
              f"无 >{mcfg.get('window_sec', 3):g}s 连续无运动）")
    for w in mwarns:
        print(f"  ⚠ {w}")
    print()

    if "--precheck-only" in args:      # 只跑门禁、不渲染（省时；也用于"现在到底卡在哪一道"
        print("已按 `--precheck-only` 结束：门禁全过，未渲染任何画面。")
        raise SystemExit(0)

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
    build_ass(delivery)

    print("=" * 70)
    print("STEP 5  出片")
    print("=" * 70)
    finalize(vp, ap, total, delivery)

    print("=" * 70)
    print("STEP 6  槽位表")
    print("=" * 70)
    write_table(man)
    print("\n完成。")

    # ---- 完成即验证（2026-10-01）----
    # ⭐ 这是「复检落到实处」的落点：装配**一完成**就通知工作流引擎，
    #    立即跑阶段 7（整片质检 + 发布物料门禁）。缺陷不再等到"交给人确认"才被发现。
    # ⚠ 通知失败**绝不影响装配结果**（flowhook 内部兜住一切异常，退出码不变）。
    try:
        import sys as _sys
        _root = next((q for q in Path(__file__).resolve().parents if (q / "proj.py").exists()), None)
        if _root is not None and str(_root) not in _sys.path:
            _sys.path.insert(0, str(_root))
        from services import flowhook
        flowhook.notify("7", int(_D.get("episode") or 1),
                        target=EP.name,
                        note=f"装配完成（{'交付版' if delivery else '评审版'}）")
    except Exception as _e:                    # noqa: BLE001
        print(f"  ⚠ 工作流通知不可用（不影响装配）：{type(_e).__name__}: {_e}")
