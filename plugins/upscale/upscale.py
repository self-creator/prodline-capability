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

comfy provider（走本机 ComfyUI /prompt API，2026-10-01 实测通过）：
    UPSCALE_COMFY_URL    = 缺省 http://127.0.0.1:8188
    UPSCALE_COMFY_MODEL  = 缺省 RealESRGAN_x4plus.pth（放 <ComfyUI>/models/upscale_models/）
    UPSCALE_COMFY_W / UPSCALE_COMFY_H = 目标分辨率（缺省 1080 / 1920）
    UPSCALE_COMFY_CRF    = 输出 crf（缺省 16；crf 越小码率越高）
    ⚠ 实测（24帧 360x640→1080x1920）：2.26s/帧、峰值 3.6GB、sharp 3.3x、无闪烁；
      默认编码 crf 下码率 ~4.8Mbps，**低于红果 5500 门槛 ⇒ 需 crf=16 或走压码率环节**。
    ⚠ SeedVR2（3B fp8）实测 4.0x 增益但峰值 12.1GB（98% 打满）⇒ 不作产线默认，
      仅"精修档"手动走 ComfyUI 界面。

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
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

# 红果交付码率底线（kbps）。低于此值＝不合规，不是画质偏好 ⇒ 默认开启保障、fail-closed。
MIN_KBPS = float(os.environ.get("UPSCALE_MIN_KBPS") or "5500")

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
  3) comfy 版（走本机 ComfyUI API —— 2026-10-01 已实测通过）：
     set UPSCALE_PROVIDER=comfy
     （要求：ComfyUI 在线 + upscale_models/RealESRGAN_x4plus.pth + 源视频已在 <ComfyUI>/input/）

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


def _src_fps(path: Path, ffprobe: Path) -> float:
    """探测源视频帧率（r_frame_rate）；失败/异常返回 0（调用方兜底）。

    ★ 2026-10-10 修复：--fps 帮助文本一直写着「0=沿用源」，实现却只是不传
    -framerate ⇒ ffmpeg image2 序列默认 25fps。源 24fps 的 2047 帧被按 25fps
    合帧 ⇒ 视频轨 81.9s vs 音频轨 85.3s，**音画错位 3.4s**（EP01 实跑踩中）。
    """
    r = subprocess.run([str(ffprobe), "-v", "error", "-select_streams", "v:0",
                        "-show_entries", "stream=r_frame_rate",
                        "-of", "default=nw=1:nk=1", str(path)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    try:
        num, den = r.stdout.strip().split("/")
        den_f = float(den)
        f = float(num) / den_f if den_f else 0.0
        return f if 1.0 <= f <= 240.0 else 0.0
    except Exception:
        return 0.0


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
    # ★ 2026-10-10 逐帧调 exe → 目录批量：原逐帧模式每次调用含进程启动开销，实测 ~4.9s/帧；
    #   批量目录模式实测 ~3.0s/帧（576x1024 → x4，Vulkan）。输出文件名与输入一致（f_*.png），
    #   下游帧数校验逻辑不变。失败 fail-closed。
    cmd = [binp, "-i", str(indir), "-o", str(outdir),
           "-n", model, "-s", str(scale)]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise RuntimeError(f"ncnn 超分失败：{(r.stderr or '').strip()[:300]}")


# ─── comfy provider（2026-10-01 实测接线；链路与 Temp/sr_gan.py 逐字段一致）───

def _comfy_input_dir(url: str) -> Path | None:
    """定位 <ComfyUI>/input：直接问 ComfyUI，问不到就在同盘常见位置找。"""
    try:
        d = _comfy_api(url, "/input_directory")
        p = Path(d.get("data", {}).get("value") or d.get("value") or "")
        if p.exists():
            return p
    except Exception:
        pass
    # 兜底：从 object_info 找不到路径时按已知安装位置探测（不写死在调用处）
    for cand in (Path(r"D:\soft\ComfyUI\input"),):
        if cand.exists():
            return cand
    return None


def _comfy_api(url: str, path: str, obj=None, timeout=60):
    if obj is None:
        return json.load(urllib.request.urlopen(url + path, timeout=timeout))
    req = urllib.request.Request(
        url + path, data=json.dumps(obj).encode("utf-8"),
        headers={"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=timeout))


def _combo_options(spec):
    """兼容两种 object_info COMBO 结构：
    旧（custom node）：[options_list, {...}]；新（0.37 内置）：["COMBO", {"options": [...]}]"""
    if len(spec) > 1 and isinstance(spec[0], str) and isinstance(spec[1], dict):
        return spec[1].get("options", [])
    return spec[0]


def _comfy_pick_video(url: str, name_hint: str, src: Path) -> str:
    """确保源视频在 ComfyUI input 白名单里：没有就按内容哈希自动拷入（防同名异质冲突）。"""
    info = _comfy_api(url, "/object_info")
    enum = _combo_options(info["VHS_LoadVideo"]["input"]["required"]["video"])
    if name_hint in enum:
        return name_hint
    # 自动拷入：名字带内容 md5 前 10 位，保证"同名=同内容"
    import hashlib
    h = hashlib.md5(src.read_bytes()).hexdigest()[:10]
    target_name = f"_upl_{h}_{src.name}"
    if target_name not in enum:
        input_dir = _comfy_input_dir(url)
        if input_dir is None:
            raise RuntimeError(
                f"ComfyUI input 里没有 {name_hint}，且无法定位 <ComfyUI>/input 目录来自动拷入。"
                f"请手动把源视频拷到 input/ 再跑。")
        (input_dir / target_name).write_bytes(src.read_bytes())
        print(f"      已自动拷入 input：{target_name}", flush=True)
    return target_name


def _probe_fps(ffprobe: Path, src: Path) -> float:
    """读源帧率。⚠ 口型片是 25fps（LatentSync 标准），合帧必须跟随源帧率，
    否则 25→24 会造成 4% 慢放、音画漂移（2026-10-01 A/B 实测踩中）。"""
    if not ffprobe.exists():
        return 0.0
    r = subprocess.run(
        [str(ffprobe), "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=r_frame_rate", "-of", "default=nw=1:nk=1", str(src)],
        capture_output=True, text=True, encoding="utf-8", errors="replace")
    try:
        num, den = (r.stdout or "").strip().split("/")
        f = float(num) / float(den)
        return f if f > 0 else 0.0
    except (ValueError, ZeroDivisionError):
        return 0.0


def _measure_kbps(ffprobe: Path, p: Path):
    """读视频码率（kbps）。读不到返回 None（不假装达标）。"""
    if not ffprobe.exists():
        return None
    r = subprocess.run(
        [str(ffprobe), "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=bit_rate", "-of", "default=nw=1:nk=1", str(p)],
        capture_output=True, text=True, encoding="utf-8", errors="replace")
    try:
        return float((r.stdout or "").strip()) / 1000.0
    except ValueError:
        return None


def _raise_bitrate(p: Path, ffm: Path, ffprobe: Path) -> None:
    """交付版 ABR 重编码（与 assemble_e1.py finalize(delivery=True) 同参数）。
    ⚠ 为什么用 ABR 不用 crf：crf 18→4915kbps、crf 16→5179kbps **都不够 5500**
       （2026-09-30 两次实踩），只有码率模式能稳定抬上去。"""
    tmp = p.with_suffix(".reenc.mp4")
    cmd = [str(ffm), "-y", "-hide_banner", "-loglevel", "error", "-i", str(p),
           "-map", "0:v:0", "-map", "0:a:0?",           # 音轨可选：超分产物本就常无音轨
           "-c:v", "libx264", "-b:v", "8000k", "-maxrate", "12000k", "-bufsize", "16000k",
           "-preset", "medium", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
           "-movflags", "+faststart", str(tmp)]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0 or not tmp.exists():
        raise RuntimeError(f"抬码率重编码失败：{(r.stderr or '').strip()[:300]}")
    tmp.replace(p)


# ★ 2026-10-08 根因修复：ImageUpscaleWithModel 的 output 张量是**整个 batch 一次性在 CPU 上分配**
#   （comfy/utils.py tiled_scale_multidim: output = empty([N, 3, H*4, W*4], device="cpu")），
#   源 576x1024 x4 ⇒ 每帧约 113 MB(fp32)。EP01 合片 2047 帧 ⇒ 231 GB ⇒
#   DefaultCPUAllocator 直接抛 "not enough memory: you tried to allocate 231814987776 bytes"。
#   **这不是显存问题，是批帧数问题**（torch tile 只切 W/H，不切 N）。
#   故：超过 COMFY_CHUNK 帧就必须按帧分段 —— 段内仍是同一条链路，段间无损 concat。
DEFAULT_COMFY_CHUNK = 96    # 96 帧 ⇒ output 峰值约 11 GB + 余量（本机可用内存实测 ~41 GB）
_SEG_TIMEOUT_BASE = 600     # 单段轮询上限（秒）


def _comfy_count_frames(ffp: Path, src: Path) -> int:
    """源视频帧数；读不到返回 0（由调用方决定 fail 还是跳过，不静默猜）。"""
    if not ffp.exists():
        return 0
    r = subprocess.run([str(ffp), "-v", "error", "-select_streams", "v:0",
                        "-count_frames", "-show_entries", "stream=nb_read_frames",
                        "-of", "default=nw=1:nk=1", str(src)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    try:
        return int((r.stdout or "").strip())
    except ValueError:
        return 0


def _comfy_submit_and_wait(url: str, wf: dict, timeout_sec: int) -> dict:
    """提交**一段**超分工作流并轮询到完成。返回该 prompt 的 outputs。"""
    try:
        resp = _comfy_api(url, "/prompt", {"prompt": wf, "client_id": str(uuid.uuid4())})
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"工作流提交被拒 HTTP {e.code}：{e.read().decode('utf-8','ignore')[:400]}")
    if resp.get("node_errors"):
        raise RuntimeError(f"工作流校验失败：{json.dumps(resp['node_errors'])[:400]}")
    pid = resp["prompt_id"]
    print(f"      comfy prompt_id={pid}", flush=True)
    t0 = time.time()
    while True:
        time.sleep(3)
        try:
            h = _comfy_api(url, f"/history/{pid}")
        except Exception:
            h = {}
        if pid in h:
            st = h[pid].get("status", {})
            if not (st.get("completed") or st.get("status_str") == "success"):
                raise RuntimeError(f"ComfyUI 执行失败：{st.get('status_str')}")
            return h[pid].get("outputs", {})
        if time.time() - t0 > timeout_sec:
            raise RuntimeError(f"ComfyUI 执行超 {timeout_sec}s，按失败处理")
        print(f"      …{time.time() - t0:.0f}s", flush=True)


def _concat_videos(ffm: Path, segs, out: Path) -> None:
    """按序拼接分段产物：先无损 concat（-c copy），失败再退回滤镜 concat（重编码）。"""
    out.parent.mkdir(parents=True, exist_ok=True)
    lst = out.with_suffix(".concat.txt")
    lst.write_text("".join(f"file '{p.as_posix()}'\n" for p in segs), encoding="utf-8")
    try:
        r = subprocess.run([str(ffm), "-y", "-hide_banner", "-loglevel", "error",
                            "-f", "concat", "-safe", "0", "-i", str(lst),
                            "-c", "copy", str(out)],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        if r.returncode == 0 and out.exists() and out.stat().st_size > 0:
            lst.unlink(missing_ok=True)
            return
    except Exception:
        pass
    # 退回重编码拼接（各段封装/时间基不一致时才会走到这）
    cmd = [str(ffm), "-y", "-hide_banner", "-loglevel", "error"]
    for p in segs:
        cmd += ["-i", str(p)]
    cmd += ["-filter_complex",
            "".join(f"[{i}:v:0]" for i in range(len(segs)))
            + f"concat=n={len(segs)}:v=1:a=0[v]",
            "-map", "[v]", "-c:v", "libx264", "-preset", "medium",
            "-pix_fmt", "yuv420p", str(out)]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0 or not out.exists():
        raise RuntimeError(f"分段拼接失败：{(r.stderr or '').strip()[:300]}")
    lst.unlink(missing_ok=True)


def _run_comfy(src: Path, out: Path, ffm: Path, ffp: Path,
               no_bitrate_guard: bool = False) -> None:
    url = (os.environ.get("UPSCALE_COMFY_URL") or "http://127.0.0.1:8188").rstrip("/")
    model = os.environ.get("UPSCALE_COMFY_MODEL") or "RealESRGAN_x4plus.pth"
    tw = int(os.environ.get("UPSCALE_COMFY_W") or "1080")
    th = int(os.environ.get("UPSCALE_COMFY_H") or "1920")

    # 0) 前置校验（fail-closed：服务不在/模型不在都不许继续）
    try:
        _comfy_api(url, "/system_stats")
    except Exception as e:
        raise RuntimeError(f"ComfyUI 不可达（{url}）：{e}")
    info = _comfy_api(url, "/object_info")
    if "UpscaleModelLoader" not in info:
        raise RuntimeError("ComfyUI 缺 UpscaleModelLoader 节点")
    avail = _combo_options(info["UpscaleModelLoader"]["input"]["required"]["model_name"])
    if model not in avail:
        raise RuntimeError(
            f"模型 {model} 不在 ComfyUI upscale_models（现有：{avail[:6]}…）。"
            f"先放权重再跑。")
    video = _comfy_pick_video(url, src.name, src)

    # 1) 提交工作流（GAN x4 → lanczos 缩到目标）。
    #    ★ 批帧数必须受控：ImageUpscaleWithModel 在 CPU 上按整个 batch 分配 output，
    #      576x1024 x4 ⇒ 每帧 ~113 MB，2047 帧 = 231 GB（实踩 OOM）。故长片必须分段。
    fps = _probe_fps(ffp, src) or 24.0   # 读不到时退 24（H3 raw 标准帧率）
    n_total = _comfy_count_frames(ffp, src)
    try:
        chunk = int(os.environ.get("UPSCALE_COMFY_CHUNK") or DEFAULT_COMFY_CHUNK)
    except ValueError:
        chunk = DEFAULT_COMFY_CHUNK
    if chunk <= 0:
        chunk = DEFAULT_COMFY_CHUNK

    def _wf_for(skip: int, cap: int, prefix: str) -> dict:
        """一段的工作流（cap=0 = 不限帧数，即整片一次）。"""
        return {
            "1": {"class_type": "VHS_LoadVideo", "inputs": {
                "video": video, "force_rate": 0, "custom_width": 0, "custom_height": 0,
                "frame_load_cap": cap, "skip_first_frames": skip, "select_every_nth": 1,
                "format": "AnimateDiff"}},
            "2": {"class_type": "UpscaleModelLoader", "inputs": {"model_name": model}},
            "3": {"class_type": "ImageUpscaleWithModel", "inputs": {
                "upscale_model": ["2", 0], "image": ["1", 0]}},
            "4": {"class_type": "ImageScale", "inputs": {
                "image": ["3", 0], "upscale_method": "lanczos",
                "width": tw, "height": th, "crop": "disabled"}},
            "5": {"class_type": "VHS_VideoCombine", "inputs": {
                "images": ["4", 0], "frame_rate": fps, "loop_count": 0,
                "filename_prefix": prefix,
                "format": "video/h264-mp4", "pingpong": False, "save_output": True}},
        }

    def _grab(outs: dict, tag: str) -> Path:
        gifs = outs.get("5", {}).get("gifs", [])
        if not gifs:
            raise RuntimeError(f"{tag}：ComfyUI 没有返回视频输出")
        return Path(gifs[0]["fullpath"])

    out.parent.mkdir(parents=True, exist_ok=True)
    if n_total <= 0:
        print("[WARN] 读不到源帧数 ⇒ 按整片一次提交（长片有 OOM 风险，请查 ffprobe）",
              file=sys.stderr)
        shutil.copyfile(_grab(_comfy_submit_and_wait(
            url, _wf_for(0, 0, "upscale_plugin/tmp_sr"),
            _SEG_TIMEOUT_BASE * 4), "整片"), out)
    elif n_total <= chunk:
        print(f"      源 {n_total} 帧 ≤ 单批上限 {chunk} ⇒ 整片一次超分", flush=True)
        shutil.copyfile(_grab(_comfy_submit_and_wait(
            url, _wf_for(0, 0, "upscale_plugin/tmp_sr"),
            max(_SEG_TIMEOUT_BASE, n_total * 6)), "整片"), out)
    else:
        n_seg = (n_total + chunk - 1) // chunk
        print(f"      源 {n_total} 帧 > 单批上限 {chunk} ⇒ 分 {n_seg} 段超分", flush=True)
        segs: list = []
        i = 0
        idx = 0
        while i < n_total:
            cap = min(chunk, n_total - i)
            print(f"      [{idx + 1}/{n_seg}] 帧 {i}..{i + cap - 1}", flush=True)
            segs.append(_grab(_comfy_submit_and_wait(
                url, _wf_for(i, cap, f"upscale_plugin/tmp_sr_seg{idx:04d}"),
                max(_SEG_TIMEOUT_BASE, cap * 12)), f"第 {idx + 1} 段"))
            i += cap
            idx += 1
        print(f"      拼接 {len(segs)} 段 → {out.name}", flush=True)
        _concat_videos(ffm, segs, out)

    # 3.5) 码率保障（红果 5500 底线是**硬门槛**，不是画质偏好 ⇒ 默认开、fail-closed）
    # 由来：VHS_VideoCombine 默认 crf 下 360x640→1080x1920 只有 4.0~4.8Mbps，
    #   实测目标 8000k 的 ABR 重编码 ⇒ 6.95Mbps 达标，且清晰度仅掉 0.07%（107.80→107.72）。
    if not no_bitrate_guard:
        kbps = _measure_kbps(ffp, out)
        if kbps is not None and kbps < MIN_KBPS:
            print(f"      码率 {kbps:.0f}kbps < {MIN_KBPS} ⇒ 走交付版 ABR 重编码", flush=True)
            _raise_bitrate(out, ffm, ffp)
            kbps2 = _measure_kbps(ffp, out)
            if kbps2 is not None and kbps2 < MIN_KBPS:
                raise RuntimeError(
                    f"重编码后码率仍只有 {kbps2:.0f}kbps < 红果 {MIN_KBPS} 底线，"
                    f"按 fail-closed 不产出（查源素材是否过于静止/短）")

    # 4) 帧数校验（与 realesrgan 臂同一纪律：丢帧=音画错位，绝不静默）
    if ffp.exists():
        dn = subprocess.run([str(ffp), "-v", "error", "-select_streams", "v:0",
                             "-count_frames", "-show_entries", "stream=nb_read_frames",
                             "-of", "default=nw=1:nk=1", str(src)],
                            capture_output=True, text=True, encoding="utf-8", errors="replace")
        on = subprocess.run([str(ffp), "-v", "error", "-select_streams", "v:0",
                             "-count_frames", "-show_entries", "stream=nb_read_frames",
                             "-of", "default=nw=1:nk=1", str(out)],
                            capture_output=True, text=True, encoding="utf-8", errors="replace")
        try:
            n_in = int(dn.stdout.strip())
            n_prod = int(on.stdout.strip())
        except ValueError:
            print("[WARN] 读不到帧数，跳过 comfy 帧数核对", file=sys.stderr)
            return
        if n_in != n_prod:
            raise RuntimeError(
                f"comfy 输出 {n_prod} 帧 != 源 {n_in} 帧（分段可能漏帧），"
                f"按 fail-closed 不产出")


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
    ap.add_argument("--keep-raw-bitrate", action="store_true",
                    help=f"跳过码率保障（默认开启：输出 <{MIN_KBPS:.0f}kbps 会走交付版 ABR 重编码，"
                         f"仍不达标即 fail-closed）。仅在你明确要中间产物时用它")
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

    # comfy 臂：视频进视频出，不走"抽帧→超分→合帧"临时目录链路
    out = Path(args.out)
    if prov == "comfy":
        ffp0 = Path(str(_proj_mod().FFPROBE))
        try:
            _run_comfy(src, out, ffm, ffp0, args.keep_raw_bitrate)
        except RuntimeError as e:
            print(f"[ERR] {e}", file=sys.stderr)
            return 3
        print(f"[done] comfy 超分输出 {out}（{out.stat().st_size / 1024 / 1024:.2f} MB）",
              flush=True)
        k = _measure_kbps(ffp0, out)
        if k is None:
            print("[WARN] 读不到码率，无法核红果底线", file=sys.stderr)
        elif k < MIN_KBPS:
            print(f"[WARN] 码率 {k:.0f}kbps < 红果 {MIN_KBPS:.0f} 底线（已用 --keep-raw-bitrate 跳过保障）",
                  file=sys.stderr)
        else:
            print(f"      码率核对：{k:.0f} kbps ≥ {MIN_KBPS:.0f} ✓", flush=True)
        print("   码率已由本环节自动保障（<底线的会走交付版 ABR 重编码）。" if not args.keep_raw_bitrate else "")
        print("\n⚠ 下一步**必须**验收：")
        print(f"   sr-check --raw {src.name} --delivered {out.name}   （回缩 PSNR 要 < 35 dB）")
        print(f"   flicker  --video {out.name} --ref {src.name}        （看抖动增幅）")
        if args.keep_raw_bitrate:
            print("⚠ 你用了 --keep-raw-bitrate：产物码率未保障，交片前**必须**走压码率环节。")
        return 0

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

    out.parent.mkdir(parents=True, exist_ok=True)   # out 已在 comfy 分支前定义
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
        ffp = Path(str(_proj_mod().FFPROBE))
        out_fps = args.fps
        if out_fps <= 0:
            out_fps = _src_fps(src, ffp) if ffp.exists() else 0.0
            if out_fps > 0:
                print(f"      合帧帧率：沿用源 {out_fps:g} fps", flush=True)
            else:
                out_fps = 25.0
                print("[WARN] 源帧率探测失败，回退 25fps（音画时长可能错位，请核对）", file=sys.stderr)
        cmd = [str(ffm), "-v", "error", "-y"]
        cmd += ["-framerate", f"{out_fps:g}"]
        cmd += ["-i", str(fo / "f_%06d.png")]
        cmd += ["-r", f"{out_fps:g}"]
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
