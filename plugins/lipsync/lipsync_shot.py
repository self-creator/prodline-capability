# -*- coding: utf-8 -*-
"""
用本地 LatentSync 给单镜头「上口型」。

背景：H3 文生视频出的镜头，嘴型不受控（且原本没在说话）。LatentSync 是
audio-conditioned latent diffusion 的 lip-sync，把「人脸区域」按台词音频重画，
再无损贴回原视频（其余像素不动）——所以不会破坏背景/服装/构图。

用法：
  python lipsync_shot.py --video <镜号>_红果规格.mp4 --audio <角色>_<台词片段>.wav \
      --out <成片目录>/_lipsync/<镜号>_lip.mp4

要点（踩坑记录）：
  * **输出的时长 = 音频时长，不是视频时长**（latentsync/pipelines/lipsync_pipeline.py
    → loop_video()，截断点就在 `video_frames = video_frames[: len(whisper_chunks)]`
    这一行；音频更长时才走回环分支把视频奇偶倒放补齐）。
    台词只有 1.1s 而镜头 3s 时，输出就只剩 1.16s（尾部被砍，速度不变）。
    2026-09-29 实测踩到：四段口型片累计被砍掉约 6s 画面。
    → 因此默认开启 `--pad-audio`：把台词尾部补静音到「视频时长 − 2 帧」，
      并默认 `--trim-to-video` 兜底裁齐。**给短台词镜头做口型，别关这两个开关。**
    → 前置静音用 `--lead-sec`（台词不在镜头第 0 秒时，填对偏移量就"落槽即用"）。
  * LatentSync 会把输入**自动重采样到 25fps**（read_video change_fps=True），
    输出也是 25fps。红果要求 >=25fps，达标；若要与 30fps 成片统一，用 --fps-out 30。
  * `--guidance-scale` <=1.0 时**不启用 CFG，显存约减半但口型幅度显著变小**
    （本项目实测：口径极差 gs=1.0 → 7px，gs=1.5 → 45px，即约 4 倍）。
    12GB 卡（RTX 3060）**默认用 1.5**（峰值同为 ≈11.9GB，只慢 45%）；显存吃紧才退 1.0。
  * 需要 `ffmpeg` 在 PATH（LatentSync 内部直接 shell 调 ffmpeg）。
  * 人脸检测走 insightface（真人脸训练）：仿真人角色可检测；毛绒卡通兽可能
    直接 "Face not detected"，脚本会把这种情况报清楚，便于改用别的方案。
  * 只处理画面中**最大的一张脸**（多人镜头只驱动一个人）。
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
import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

LS = Path(str(_proj_mod().LATENTSYNC_ROOT))
PY = LS / ".venv" / "Scripts" / "python.exe"
FFMPEG_DIR = Path(str(_proj_mod().SOFT) + r"\ffmpeg")
FFPROBE = Path(str(_proj_mod().H3_ROOT) + r"\.h3-workbench\bin\ffprobe.exe")

UNET_CFG_16 = "configs/unet/stage2_512.yaml"   # LatentSync 1.6（512，质量更好）
UNET_CFG_15 = "configs/unet/stage2.yaml"       # LatentSync 1.5（256，显存更省）


def probe(path: Path):
    """返回 (时长秒, 帧率, 宽, 高)；失败返回 None。"""
    exe = str(FFPROBE) if FFPROBE.exists() else "ffprobe"
    cmd = [exe, "-v", "error", "-select_streams", "v:0",
           "-show_entries", "stream=avg_frame_rate,width,height",
           "-show_entries", "format=duration", "-of", "default=nw=1", str(path)]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                             errors="replace").stdout
    except Exception:
        return None
    d = {}
    for line in out.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            d[k.strip()] = v.strip()
    try:
        num, den = (d.get("avg_frame_rate", "0/1").split("/") + ["1"])[:2]
        fps = float(num) / float(den) if float(den) else 0.0
        return (float(d.get("duration", 0) or 0), fps,
                int(d.get("width", 0) or 0), int(d.get("height", 0) or 0))
    except Exception:
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True, help="输入视频（H3 出的镜头）")
    ap.add_argument("--audio", required=True, help="该镜头的台词音频（wav）")
    ap.add_argument("--out", required=True, help="输出视频路径")
    ap.add_argument("--steps", type=int, default=20, help="扩散步数 20-50（越高越清晰越慢）")
    ap.add_argument("--guidance-scale", type=float, default=1.5,
                    help="<=1.0 不启用 CFG（显存约减半，但口型幅度显著变小）；"
                         "默认 1.5（幅度约 4 倍，峰值显存同为 11.9GB）")
    ap.add_argument("--no-deepcache", action="store_true", help="关闭 DeepCache 加速")
    ap.add_argument("--model", choices=["1.6", "1.5"], default="1.6",
                    help="1.6=512 更清晰(约18G)；1.5=256 更省显存(约8G)")
    ap.add_argument("--fps-out", type=float, default=0.0,
                    help=">0 时把输出重采样为该帧率（如 30），默认保持 25")
    ap.add_argument("--lead-sec", type=float, default=0.0,
                    help="台词前沿补多少秒静音（= 该台词在槽位里的起点偏移）。"
                         "填对了，产出就是「落槽即用」：槽位一放，嘴在该说的时候才说")
    ap.add_argument("--pad-audio", dest="pad_audio", action="store_true", default=True,
                    help="默认开：台词尾部补静音到视频时长，避免输出被截断")
    ap.add_argument("--no-pad-audio", dest="pad_audio", action="store_false",
                    help="关掉音频补齐（输出会等于音频时长，通常会短于镜头）")
    ap.add_argument("--trim-to-video", dest="trim_to_video", action="store_true", default=True,
                    help="默认开：把输出裁到视频时长，兜底防多出回环镜像帧")
    ap.add_argument("--no-trim-to-video", dest="trim_to_video", action="store_false")
    ap.add_argument("--seed", type=int, default=1247)
    args = ap.parse_args()

    video = Path(args.video).resolve()
    audio = Path(args.audio).resolve()
    out = Path(args.out).resolve()
    if not video.exists():
        sys.exit(f"[ERR] 找不到视频：{video}")
    if not audio.exists():
        sys.exit(f"[ERR] 找不到音频：{audio}")
    if not PY.exists():
        sys.exit(f"[ERR] LatentSync venv 不存在：{PY}")

    out.parent.mkdir(parents=True, exist_ok=True)

    env = os.environ.copy()
    env["PATH"] = str(FFMPEG_DIR) + os.pathsep + env.get("PATH", "")
    env["HF_ENDPOINT"] = "https://hf-mirror.com"
    env["HF_HOME"] = str(LS / ".hf_home")
    env["PYTHONIOENCODING"] = "utf-8"

    vi = probe(video)
    if vi:
        print(f"[in ] {video.name}  {vi[0]:.2f}s  {vi[1]:.1f}fps  {vi[2]}x{vi[3]}")
    if not shutil.which("ffmpeg", path=env["PATH"]):
        sys.exit("[ERR] PATH 里找不到 ffmpeg")
    ff = str(FFMPEG_DIR / "ffmpeg.exe")

    # --- 音频补齐（2026-09-29 关键修正）-----------------------------------
    # LatentSync 的输出长度跟着**音频**走。截断点就在源码这一行（无 else 兜底）：
    #   latentsync/pipelines/lipsync_pipeline.py  loop_video() 里
    #     video_frames = video_frames[: len(whisper_chunks)]      # ← 音频短就砍视频
    #   音频更长时才走回环分支（奇偶交替倒放）。
    # 把台词补静音到「视频时长 − 2 帧」，既保住画面，又避免 whisper 分块比视频帧数
    # 多 1~2 而触发回环（回环会在尾部追加镜像帧）。
    # ★ 安全不变式：回环产生的镜像帧只会出现在**第 len(video_frames) 帧之后**，
    #   所以"裁到视频时长"永远只丢掉镜像尾巴，不会切到真实画面。
    vdur = vi[0] if vi else 0.0
    adur = probe(audio)
    lead = max(0.0, args.lead_sec)
    if args.pad_audio and vdur > 0 and adur:
        target = max(adur[0] + lead, vdur - 0.08)
        if adur[0] + lead > vdur + 0.05:
            # 台词（含前置）已长于镜头：T 只能是台词长度，必然触发回环分支，
            # 靠上面的不变式 + --trim-to-video 裁回镜头长（= 台词尾巴会被砍掉）
            target = adur[0] + lead
            print(f"[warn] 前置 {lead:.2f}s + 台词 {adur[0]:.2f}s = {adur[0]+lead:.2f}s "
                  f"已超过镜头 {vdur:.2f}s → 台词尾巴会被砍掉；"
                  f"若这句必须说完，请把该镜头加长后重上口型")
        need = lead > 0.005 or target > adur[0] + 0.02
        if need:
            pad = out.parent / (out.stem + "__pad.wav")
            pad.parent.mkdir(parents=True, exist_ok=True)
            af = (f"adelay={int(round(lead * 1000))}:all=1,"
                  f"apad=whole_dur={target:.3f}") if lead > 0.005 else f"apad=whole_dur={target:.3f}"
            subprocess.run([ff, "-y", "-hide_banner", "-loglevel", "error",
                            "-i", str(audio), "-af", af,
                            "-t", f"{target:.3f}", "-ac", "1", "-ar", "16000",
                            "-c:a", "pcm_s16le", str(pad)], check=True)
            print(f"[pad ] 台词 {adur[0]:.2f}s（前留 {lead:.2f}s）-> 音频长 {target:.2f}s，"
                  f"镜头 {vdur:.2f}s；不补的话输出只会剩 {adur[0]:.2f}s")
            audio = pad

    cfg = UNET_CFG_16 if args.model == "1.6" else UNET_CFG_15
    cmd = [str(PY), "-m", "scripts.inference",
           "--unet_config_path", cfg,
           "--inference_ckpt_path", "checkpoints/latentsync_unet.pt",
           "--inference_steps", str(args.steps),
           "--guidance_scale", str(args.guidance_scale),
           "--video_path", str(video),
           "--audio_path", str(audio),
           "--video_out_path", str(out),
           "--seed", str(args.seed)]
    if not args.no_deepcache:
        cmd.append("--enable_deepcache")

    print(f"[run] model={args.model} cfg={cfg} steps={args.steps} "
          f"gs={args.guidance_scale} deepcache={not args.no_deepcache}")
    r = subprocess.run(cmd, cwd=str(LS), env=env)
    if r.returncode != 0:
        sys.exit(f"[ERR] LatentSync 退出码 {r.returncode}（若报 'Face not detected'，"
                 f"说明该角色的人脸检测器认不出：卡通兽请改用别的口型方案）")

    if not out.exists():
        sys.exit("[ERR] 没有产出文件")

    # 兜底：把输出裁到视频时长（音频补齐后一般已经是等长，这里防回环多帧）
    if args.trim_to_video and vdur > 0:
        oi0 = probe(out)
        if oi0 and oi0[0] > vdur + 0.03:
            tmp = out.with_name(out.stem + "_trim.mp4")
            subprocess.run([ff, "-y", "-hide_banner", "-loglevel", "error",
                            "-i", str(out), "-t", f"{vdur:.3f}",
                            "-c:v", "libx264", "-crf", "16", "-preset", "veryfast",
                            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
                            str(tmp)], check=True)
            tmp.replace(out)
            print(f"[trim] 输出 {oi0[0]:.2f}s -> 裁到镜头时长 {vdur:.2f}s")

    if args.fps_out and args.fps_out > 0:
        tmp = out.with_name(out.stem + "_fps.mp4")
        subprocess.run([ff, "-y", "-hide_banner", "-loglevel", "error",
                        "-i", str(out), "-r", str(args.fps_out),
                        "-c:v", "libx264", "-crf", "16", "-preset", "veryfast",
                        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
                        str(tmp)], check=True)
        tmp.replace(out)
        print(f"[fps ] 已重采样为 {args.fps_out}fps（音轨保留）")

    oi = probe(out)
    if oi:
        print(f"[out] {out.name}  {oi[0]:.2f}s  {oi[1]:.1f}fps  {oi[2]}x{oi[3]}")
    print(f"[ok ] {out}")


if __name__ == "__main__":
    main()
