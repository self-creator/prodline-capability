# -*- coding: utf-8 -*-
"""生成式超分（把插值放大换成"会补细节"的超分）。

═══ 为什么不能直接顺手改成 lanczos ═══
本机当前链路是 `scale=1080:1920:flags=lanczos + unsharp`——**插值，按定义不创造细节**。
实测回缩 PSNR 45.67 dB，等于"1080x1920 的容器里装了 360x640 的信息"。
所以要么换 GAN 超分，要么提高出片分辨率；**两者都做效果最好**。

═══ fail-closed 原则 ═══
超分器**没装 / 没配 / 模型缺失 ⇒ 直接退出码 3 并给安装指引**，
**绝不静默退回 lanczos**——静默降级正是"以为超分了、其实还是糊"的成因。

═══ provider ═══
由环境变量选（不写死本机路径）：
    UPSCALE_PROVIDER = realesrgan | ncnn | comfy | none（缺省 none）
    UPSCALE_PYTHON   = 跑 realesrgan 的解释器（缺省 <QC 解释器>）
    UPSCALE_BIN      = ncnn-vulkan 可执行文件路径
    UPSCALE_MODEL    = 模型名（RealESRGAN_x4plus / realesrgan-x4plus-anime …）

═══ 用法 ═══
    python upscale.py --in 1-2b_raw.mp4 --out 1-2b_sr.mp4 --scale 4 --tile 512
    python upscale.py --in x.mp4 --out y.mp4 --temporal-blend 3   # 轻度时域混合压闪烁

退出码：0 完成｜2 用法/文件错｜3 provider 未配置（含安装指引）
"""
from __future__ import annotations


# --- 路径真相源（由 tools/decouple_paths.py 注入；单一真相源 = <能力仓库根>/proj.py）---
def _proj_mod():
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
import tempfile
from pathlib import Path

INSTALL_HINT = """\
未配置可用的超分 provider —— 按 fail-closed 原则**不退回 lanczos**（退回=继续糊）。

装法（任选其一，Apache-2.0）：
  1) Python 版（推荐，与现有 torch 环境同卡）：
       <QC解释器> -m pip install realesrgan
     模型 RealESRGAN_x4plus.pth 放到 <ComfyUI>/models/upscale_models/
     然后： set UPSCALE_PROVIDER=realesrgan
            set UPSCALE_MODEL=RealESRGAN_x4plus
  2) ncnn-vulkan 版（不占 torch 显存，CPU/GPU 皆可）：
     下载 realesrgan-ncnn-vulkan 后： set UPSCALE_PROVIDER=ncnn
                                      set UPSCALE_BIN=<该 exe 全路径>

⚠ 无论哪条：装完必须先跑 `sr-check` 验收（回缩 PSNR 降下来才说明真补了细节），
   再跑 `flicker` 看有没有引入逐帧闪烁。**没验收不许进成片。**"""


def _duration(path: Path, ffprobe: Path) -> float:
    r = subprocess.run([str(ffprobe), "-v", "error", "-show_entries", "format=duration",
                        "-of", "default=nw=1:nk=1", str(path)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    try:
        return float((r.stdout or "0").strip())
    except ValueError:
        return 0.0


def _ffmpeg() -> Path:
    p = Path(str(_proj_mod().FFMPEG))
    if p.exists():
        return p
    w = shutil.which("ffmpeg")
    return Path(w) if w else p


def _provider() -> str:
    return (os.environ.get("UPSCALE_PROVIDER") or "none").strip().lower()


def _frames(src: Path, ffm: Path, tmp: Path) -> int:
    cmd = [str(ffm), "-v", "error", "-i", str(src),
           "-vsync", "0", str(tmp / "f_%06d.png")]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise RuntimeError(f"抽帧失败：{r.stderr.strip()[:300]}")
    return len(list(tmp.glob("f_*.png")))


def _run_realesrgan(indir: Path, outdir: Path, py: str, model: str, scale: int,
                    tile: int, denoise: float) -> None:
    outdir.mkdir(parents=True, exist_ok=True)
    cmd = [py, "-m", "realesrgan.inference_realesrgan",
           "-i", str(indir), "-o", str(outdir), "-n", model,
           "-s", str(scale), "-t", str(tile)]
    if denoise > 0:
        cmd += ["-d", str(denoise)]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise RuntimeError(f"realesrgan 失败：{(r.stderr or r.stdout).strip()[:400]}")


def _run_ncnn(indir: Path, outdir: Path, binp: str, model: str, scale: int) -> None:
    outdir.mkdir(parents=True, exist_ok=True)
    for f in sorted(indir.glob("f_*.png")):
        cmd = [binp, "-i", str(f), "-o", str(outdir / f.name),
               "-n", model, "-s", str(scale)]
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if r.returncode != 0:
            raise RuntimeError(f"ncnn 超分失败（{f.name}）：{(r.stderr or '').strip()[:300]}")


def main() -> int:
    ap = argparse.ArgumentParser(description="生成式超分（provider 未配置即 fail-closed）")
    ap.add_argument("--in", dest="inp", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--scale", type=int, default=4, help="超分倍数（默认 4，取决于模型）")
    ap.add_argument("--tile", type=int, default=512, help="分块尺寸，显存不够就调小")
    ap.add_argument("--denoise", type=float, default=0.0, help="降噪强度 0-1（0=不降噪）")
    ap.add_argument("--fps", type=float, default=0.0, help="合帧帧率（0=沿用源）")
    ap.add_argument("--temporal-blend", type=int, default=0,
                    help="时域混合帧数（3=相邻 3 帧轻度混合压闪烁）；**未标定，默认关**")
    args = ap.parse_args()

    src = Path(args.inp)
    if not src.exists():
        print(f"[ERR] 源不存在：{src}", file=sys.stderr)
        return 2
    ffm = _ffmpeg()
    if not ffm.exists():
        print(f"[ERR] 找不到 ffmpeg：{ffm}", file=sys.stderr)
        return 2

    prov = _provider()
    if prov == "none":
        print("[ERR] " + INSTALL_HINT, file=sys.stderr)
        return 3
    if prov not in ("realesrgan", "ncnn", "comfy"):
        print(f"[ERR] 未知的 UPSCALE_PROVIDER={prov}（可选 realesrgan/ncnn/comfy/none）",
              file=sys.stderr)
        return 3
    if prov == "comfy":
        print("[ERR] comfy provider 尚未接线（本机 ComfyUI upscale_models 为空占位，"
              "需先放模型并登记工作流）——按 fail-closed 原则到此为止。", file=sys.stderr)
        return 3

    model = os.environ.get("UPSCALE_MODEL") or ""
    if not model:
        print("[ERR] 未给 UPSCALE_MODEL（如 RealESRGAN_x4plus）", file=sys.stderr)
        return 3
    py = os.environ.get("UPSCALE_PYTHON") or str(_proj_mod().PYTHON_QC)
    binp = os.environ.get("UPSCALE_BIN") or ""
    if prov == "ncnn" and not (binp and Path(binp).exists()):
        print(f"[ERR] UPSCALE_BIN 未指向可执行文件：{binp or '(空)'}", file=sys.stderr)
        return 3
    if prov == "realesrgan" and not Path(py).exists():
        print(f"[ERR] UPSCALE_PYTHON 未指向解释器：{py}", file=sys.stderr)
        return 3

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="upscale_") as td:
        tmp = Path(td)
        fi, fo = tmp / "in", tmp / "out"
        fi.mkdir()
        n = _frames(src, ffm, fi)
        print(f"[1/3] 抽帧 {n} 张", flush=True)
        if prov == "realesrgan":
            _run_realesrgan(fi, fo, py, model, args.scale, args.tile, args.denoise)
        else:
            _run_ncnn(fi, fo, binp, model, args.scale)
        got = len(list(fo.glob("f_*.png")))
        print(f"[2/3] 超分完成：{got}/{n}", flush=True)
        # ⚠ 帧数必须校验（三家复核一致命中）：超分若丢帧 ⇒ f_%06d.png 序列断裂，
        #   ffmpeg 按序读图会在缺口处**静默**截断/错位 ⇒ 出一段时长与音画都错的片子。
        if got != n:
            print(f"[ERR] 超分输出 {got} 帧 != 抽帧 {n} 帧：编号不连续会让合帧静默短帧/错位，"
                  f"按 fail-closed 不产出", file=sys.stderr)
            return 3

        chain = []
        if args.temporal_blend and args.temporal_blend > 1:
            k = args.temporal_blend
            chain.append(f"tmix=frames={k}:weights=" + " ".join(["1"] * k))
        cmd = [str(ffm), "-v", "error", "-y"]
        if args.fps > 0:
            cmd += ["-framerate", f"{args.fps:g}"]
        cmd += ["-i", str(fo / "f_%06d.png")]
        if args.fps > 0:
            cmd += ["-r", f"{args.fps:g}"]
        cmd += ["-i", str(src), "-map", "0:v:0", "-map", "1:a:0?"]
        if chain:
            cmd += ["-vf", ",".join(chain)]
        cmd += ["-c:v", "libx264", "-preset", "slow", "-crf", "16",
                "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", str(out)]
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if r.returncode != 0:
            print(f"[ERR] 合帧失败：{r.stderr.strip()[:300]}", file=sys.stderr)
            return 2
    print(f"[3/3] 输出 {out}（{out.stat().st_size / 1024 / 1024:.2f} MB）", flush=True)
    # 帧数校验只覆盖"抽帧→超分"是**半条链**（复核意见）：合帧后仍要核对时长，
    # 否则丢帧会一路静默到成片才暴露为音画错位。
    ffp = Path(str(_proj_mod().FFPROBE))
    if ffp.exists():
        ds, do = _duration(src, ffp), _duration(out, ffp)
        if ds > 0 and do > 0:
            if abs(ds - do) > 0.2:
                print(f"[WARN] 合帧后时长 {do:.2f}s 与源 {ds:.2f}s 相差 "
                      f"{abs(ds - do):.2f}s（>0.2s）⇒ 可能丢帧/音画错位，请核对",
                      file=sys.stderr)
            else:
                print(f"      时长核对：源 {ds:.2f}s → 输出 {do:.2f}s ✓", flush=True)
        else:
            print("[WARN] 读不到时长，跳过合帧后核对", file=sys.stderr)
    print("\n⚠ 下一步**必须**验收：")
    print(f"   sr-check --raw {src.name} --delivered {out.name}   （回缩 PSNR 要 < 35 dB）")
    print(f"   flicker  --video {out.name} --ref {src.name}        （看抖动增幅）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
