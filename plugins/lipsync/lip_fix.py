# -*- coding: utf-8 -*-
# not-a-test: 修复工具，不产生"通过/不通过"结论 —— 它的正确性由「改完再用 gate_lipsync
#             复测 offset」来判（`gate_lipsync.py` 才是判据）。本文件只负责把改动做出来。
"""口型残留滞后 · 修复工具（两种机制，按镜头选）

⭐ 判据源 = `plugins/qc-gate/gate_lipsync.py`（SyncNet，判 `|offset| ≤ 1 帧`）。
   **`--frames` 就填它报出的 `offset`** —— 该判据与 `shift` 同向
   （offset 正 = 音频领先/画面落后 → 画面需前移；`shift` 正是丢头 n 帧 = 前移 n 帧）。
   ⚠ 不要再手搓「MAR ↔ 音频包络」口径：那套实现已于 2026-10-01 全部删除
     （三份互不一致、且比 SyncNet 弱）。要复算历史数字请从 git 历史取。

背景：LatentSync **部分保留源视频的嘴部时序先验**，没能把 H3 原片的滞后完全掰正。
      实测（2026-09-29 §14）：短促台词能掰正，带停顿的长句掰不动，
      残留 **+7 帧（0.233s）= 肉眼可见**。

两种修法（**都不能动最终剪辑的音频时间轴** —— 台词在成片里的位置是钉死的）：

  `shift`   **画面平移 L 帧**（B，通用）：输出帧 i = 输入帧 (i+L)，尾部克隆末帧补齐长度，
            音轨原样。原理：把嘴的整体时序提前 L 帧，音频不动。
            ⭐ 实测唯一对"源画面驱动"有效的办法（1-4A 上 A 失败、B 成功：lag +7 → 0）。

  `advance` **音频提前 L 帧**（A，音频条件占主导的镜头）：喂 adv(t)=orig(t+L) 给模型，
            输出再 `-map 0:v -map 1:a` **换回未提前的原音轨**。画面内容完全不动。

  选取顺序：**先试 B**（不依赖模型、一次 ffmpeg 就完事、画面构图不受影响）；
  B 压不下去再试 A（A 要重跑一次 LatentSync，约 6 min/段）。

⚠ 使用前提：滞后必须是 **gate_lipsync 实测出的真实 offset**，且 `face_rate ≥ 0.60`
  （人脸都没检出几帧时，那个 offset 不可信）。只听数字就平移，会把**对的口型弄错**。

用法：
  lip_fix.py shift   --video IN --frames 7 [--fps 30] [--out OUT]
  lip_fix.py advance --video IN --audio SEG.wav --frames 7 [--pad-to 5.0] [--out OUT]
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path


# ----------------------------- 路径真相源（注入） -----------------------------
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
# ----------------------------- 注入结束 -----------------------------


def ff() -> str:
    return str(_proj_mod().SOFT / "ffmpeg" / "ffmpeg.exe")


def dur(p: Path) -> float:
    """用 ffmpeg -i 解析时长。

    ⚠ **别依赖 ffprobe**：本机 `D:\\soft\\ffmpeg` 下只有 ffmpeg.exe，
      全机唯一有 ffprobe.exe 的是 H3 自带那份（`.h3-workbench/bin/`）。
      旧脚本 `_archive/probes/_fix_lag.py` 正是写死 `D:/soft/ffmpeg/ffprobe.exe`
      而**从未真正跑通**。这里改为解析 stderr，零外部依赖。
    """
    r = subprocess.run([ff(), "-hide_banner", "-i", str(p)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    for ln in (r.stderr or "").splitlines():
        if "Duration:" in ln:
            h, m, s = ln.split("Duration:")[1].split(",")[0].strip().split(":")
            return int(h) * 3600 + int(m) * 60 + float(s)
    return 0.0


def probe_fps(p: Path) -> float:
    r = subprocess.run([ff(), "-hide_banner", "-i", str(p)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    for ln in (r.stderr or "").splitlines():
        if " fps" in ln:
            for tok in ln.split():
                if "/" in tok and tok.replace("/", "").isdigit():
                    a, b = tok.split("/")
                    if float(b):
                        return float(a) / float(b)
            break
    return 30.0


def run(cmd: list) -> None:
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise SystemExit("ffmpeg 失败：" + (r.stderr or "")[-1200:])


def shift(video: Path, n: int, out: Path, fps: float | None = None) -> Path:
    """B：画面平移 n 帧（丢头 n 帧 + 尾克隆末帧补回）。（输出帧数不变、音轨原样）"""
    fps = fps or probe_fps(video)
    d0 = dur(video)
    stop = n / fps
    vf = (f"trim=start_frame={n},setpts=PTS-STARTPTS,"
          f"tpad=stop_mode=clone:stop_duration={stop:.5f}")
    run([ff(), "-y", "-hide_banner", "-loglevel", "error", "-i", str(video),
         "-vf", vf, "-map", "0:v", "-map", "0:a?",
         "-c:v", "libx264", "-crf", "16", "-preset", "veryfast", "-pix_fmt", "yuv420p",
         "-c:a", "copy", "-movflags", "+faststart", str(out)])
    d1 = dur(out)
    print(f"[shift] {video.name} 提前 {n} 帧（{stop * 1000:.0f}ms）→ {out.name}")
    print(f"        时长 {d0:.3f}s → {d1:.3f}s（尾部克隆补齐，长度必须守恒）")
    if abs(d1 - d0) > 0.05:
        print(f"  ⚠ 长度差 {d1 - d0:+.3f}s 偏大 —— 摆槽位前先核（装配按槽长裁，但别指望它兜底）")
    return out


def advance(video: Path, seg: Path, n: int, out: Path, fps: float = 30.0,
            pad_to: float | None = None) -> Path:
    """A：喂"提前 n 帧"的音频给模型，输出配回**未提前**的原音轨。"""
    import tempfile as _tf
    root = _proj_mod()
    t = pad_to or dur(video)
    ls_shot = Path(__file__).resolve().parent / "lipsync_shot.py"
    if not ls_shot.exists():
        raise SystemExit(f"缺 lipsync_shot.py（应在同目录）：{ls_shot}")
    py = str(root.LATENTSYNC_ROOT / ".venv" / "Scripts" / "python.exe")
    off = n / fps
    with _tf.TemporaryDirectory(prefix="lipfix_") as td:
        adv = Path(td) / "_adv.wav"
        cor = Path(td) / "_corr.wav"
        raw = Path(td) / "_raw.mp4"
        # 提前版：跳过开头 off 秒 → 音轨整体前移 n 帧
        run([ff(), "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{off:.5f}",
             "-i", str(seg), "-af", f"apad=whole_dur={t}", "-t", f"{t}",
             "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(adv)])
        # 正确版：铺在最终时间轴上的原音轨（用来配回输出）
        run([ff(), "-y", "-hide_banner", "-loglevel", "error", "-i", str(seg),
             "-af", f"apad=whole_dur={t}", "-t", f"{t}",
             "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(cor)])
        r = subprocess.run([py, "-u", str(ls_shot), "--video", str(video), "--audio", str(adv),
                            "--out", str(raw), "--model", "1.6", "--guidance-scale", "1.5",
                            "--steps", "20", "--fps-out", "30"])
        if r.returncode != 0 or not raw.exists():
            raise SystemExit(f"LatentSync 失败 rc={r.returncode}")
        run([ff(), "-y", "-hide_banner", "-loglevel", "error", "-i", str(raw), "-i", str(cor),
             "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
             "-shortest", "-movflags", "+faststart", str(out)])
    print(f"[advance] {video.name} 音频提前 {n} 帧 → {out.name}（音轨已换回原音轨）")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="口型残留滞后修复（shift=B 画面平移 / advance=A 音频提前）")
    sub = ap.add_subparsers(dest="mode", required=True)
    s = sub.add_parser("shift", help="画面平移（通用，先试这个）")
    s.add_argument("--video", required=True)
    s.add_argument("--frames", type=int, required=True)
    s.add_argument("--fps", type=float)
    s.add_argument("--out")
    a = sub.add_parser("advance", help="音频提前（需重跑 LatentSync）")
    a.add_argument("--video", required=True)
    a.add_argument("--audio", required=True)
    a.add_argument("--frames", type=int, required=True)
    a.add_argument("--pad-to", type=float, help="补静音到该时长（默认=镜头时长）")
    a.add_argument("--out")
    args = ap.parse_args()

    v = Path(args.video)
    if not v.exists():
        print(f"读不到视频：{v}", file=sys.stderr)
        return 3
    if args.mode == "shift":
        out = Path(args.out) if args.out else v.with_name(v.stem + f"_shift{args.frames}.mp4")
        shift(v, args.frames, out, args.fps)
        print(f"\n下一步：用 gate_lipsync 复测 `{out.name}`"
              f"（判据 |offset| ≤ 1 帧 —— 必须下降；压不下去就改用 advance 分支）")
    else:
        seg = Path(args.audio)
        if not seg.exists():
            print(f"读不到台词音频：{seg}", file=sys.stderr)
            return 3
        out = Path(args.out) if args.out else v.with_name(v.stem + f"_adv{args.frames}.mp4")
        advance(v, seg, args.frames, out, pad_to=args.pad_to)
    return 0


if __name__ == "__main__":
    sys.exit(main())
