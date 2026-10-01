"""MiniMax H3 竖屏出片工具（红果短剧规格链路）

链路：
  1) H3 生成           360x640 竖屏 9:16（原生，padded 384x640）
  2) H3 生成式超分 x3   360x640 -> 1080x1920（红果交付分辨率）
  3) ffmpeg 放大+规整   1080x1920 / 30fps / 12Mbps / yuv420p / faststart + AAC 音轨

红果硬规范（《微短剧创作生产及内容审核技术规范》）：
  分辨率 1080x1920 竖屏 9:16   ｜ 帧率 >=25fps ｜ 码率 >=5500kbps
  无水印 / 无黑边 / 无平台 logo

音频：H3 是 T2VA 模型，产物自带 AAC 环境音轨——默认**保留**（短剧环境音底噪靠它）。
      确需静音再用 --mute。

前置：WebUI 必须在跑（start_webui.bat，127.0.0.1:7860）

用法：
  python h3_shot.py --prompt-file p.txt --shot 1-3 --steps 4       # 生成+放大+规整
  python h3_shot.py --shot 1-3 --sr-only <已有mp4>                  # 只补放大（省一次生成）
  python h3_shot.py --prompt "..." --shot test --no-upscale         # 只生成不放大
  python h3_shot.py --shot t --sr-only x.mp4 --mute                 # 明确丢弃音轨

注意：超分接口要求 source_path 必须在 workspace(<SOFT>\\MinimaxH3-ONNX) 内，
      故超分统一用 workspace 内的原始产物路径，项目目录里的副本仅作归档。
"""

from __future__ import annotations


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
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE_URL = "http://127.0.0.1:7860"
ROOT = Path(str(_proj_mod().H3_ROOT))
FFMPEG = ROOT / ".h3-workbench" / "bin" / "ffmpeg.exe"
WORKSPACE_IN = ROOT / ".h3-workbench" / "superres_in"
WORKSPACE_IMG = ROOT / ".h3-workbench" / "cond_in"  # 首帧条件图的 workspace 落点

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# ---- 红果规格常量 ----
GEN_W, GEN_H = 360, 640          # H3 原生竖屏（9:16）—— **缺省值**，可被项目侧/参数覆盖
TARGET_W, TARGET_H = 1080, 1920  # 红果交付分辨率
TARGET_FPS = 30                  # >=25fps
TARGET_BITRATE = "12M"           # >=5500kbps，红果建议 8000-15000kbps
MAX_SIDE = 2048                  # 超分接口上限
MAX_MP = 4.0                     # 超分接口 4MP 上限
MAX_GEN_SIDE = 1024              # H3 直出上限（skill 实测）：单边 px 不得超过
MAX_GEN_SIDE_HARD = 4096         # 环境变量 `H3_MAX_GEN_SIDE` 的绝对硬上限（防护栏被放成摆设）
# ⚠ 生成尺寸为什么值得调：H3 直出越大 ⇒ 原始信息越多 ⇒ 交付前要放大的倍数越小。
#   360x640 → 1080x1920 是 **x3 空放大**（实测回缩 PSNR 45.67 dB，等于没补细节）；
#   用满 1024 边的 576x1024 原始像素量 x2.56，放大倍数降到 x1.875。**零额外依赖**。
#   别的项目不给配置 ⇒ 仍是 360x640（缺省值守恒）。


def api(path: str, payload: dict | None = None, timeout: int = 60) -> dict:
    url = BASE_URL + path
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET")
    if data:
        req.add_header("Content-Type", "application/json")
    try:
        with OPENER.open(req, timeout=timeout) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:800]
        raise RuntimeError(f"HTTP {e.code} {path}: {body}") from None


def wait_job(job_id: str, label: str, poll: int = 20) -> dict:
    t0 = time.time()
    last = ""
    while True:
        time.sleep(poll)
        try:
            job = api(f"/api/jobs/{job_id}")
        except Exception as exc:
            print(f"  [{label}] 轮询异常（继续）: {exc}", flush=True)
            continue
        state = str(job.get("state") or job.get("status") or "")
        prog = job.get("progress")
        msg = state
        if prog is not None:
            try:
                msg += f" {float(prog) * 100:.1f}%"
            except (TypeError, ValueError):
                msg += f" {prog}"
        if msg != last:
            print(f"  [{label}] {int(time.time() - t0):>5}s  {msg}", flush=True)
            last = msg
        if state in {"completed", "succeeded", "done", "failed", "error", "cancelled"}:
            if state not in {"completed", "succeeded", "done"}:
                raise RuntimeError(f"{label} 失败: {json.dumps(job, ensure_ascii=False)[:600]}")
            print(f"  [{label}] 完成，耗时 {int(time.time() - t0)}s", flush=True)
            return job


def find_output(job: dict) -> Path | None:
    for key in ("output_path", "output", "result_path", "artifact", "destination"):
        val = job.get(key)
        if isinstance(val, str) and val:
            p = Path(val)
            if p.exists():
                return p
    jid = job.get("id")
    if jid:
        for pat in (f"h3-{jid}.mp4", f"*{jid}*.mp4"):
            hits = list((ROOT / ".h3-workbench" / "outputs").glob(pat))
            if hits:
                return hits[0]
    return None


def newest_in(directory: Path, since: float) -> Path | None:
    if not directory.exists():
        return None
    cands = [p for p in directory.rglob("*.mp4") if p.stat().st_mtime >= since - 2]
    return max(cands, key=lambda p: p.stat().st_mtime) if cands else None


def run_ffmpeg(args: list[str]) -> None:
    r = subprocess.run([str(FFMPEG), "-y", *args], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg 失败({r.returncode}):\n{(r.stderr or '')[-1500:]}")


def probe(path: Path) -> dict:
    ffprobe = FFMPEG.with_name("ffprobe.exe")
    r = subprocess.run(
        [str(ffprobe), "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height,r_frame_rate,nb_frames,bit_rate,codec_name",
         "-of", "json", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace")
    try:
        return json.loads(r.stdout)["streams"][0]
    except Exception:
        return {}


def probe_audio(path: Path) -> dict:
    """返回第一条音频流信息；无音轨则返回 {}。"""
    ffprobe = FFMPEG.with_name("ffprobe.exe")
    r = subprocess.run(
        [str(ffprobe), "-v", "error", "-select_streams", "a:0",
         "-show_entries", "stream=codec_name,channels,sample_rate,duration,bit_rate",
         "-of", "json", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace")
    try:
        streams = json.loads(r.stdout).get("streams") or []
        return streams[0] if streams else {}
    except Exception:
        return {}


def describe(p: Path) -> str:
    st = probe(p)
    au = probe_audio(p)
    audio_part = (f" +audio({au.get('codec_name')},{au.get('channels')}ch)"
                  if au else " +无音轨")
    return (f"{st.get('width')}x{st.get('height')} @{st.get('r_frame_rate')} "
            f"{st.get('nb_frames')}帧 {st.get('bit_rate') or '-'}bps{audio_part}")


def ensure_in_workspace(src: Path) -> Path:
    """把文件放进 workspace（超分接口硬性要求）。"""
    WORKSPACE_IN.mkdir(parents=True, exist_ok=True)
    dst = WORKSPACE_IN / src.name
    shutil.copy2(src, dst)
    return dst


def ensure_image_in_workspace(src: Path) -> Path:
    """把参考图放进 workspace。

    resolve_image_path() 会校验 "Input image must be inside the workspace"，
    直接把项目目录的路径传给 --start-image 会被后端拒绝，必须先在 workspace 内落副本。
    """
    src = Path(src)
    if not src.exists():
        raise FileNotFoundError(f"找不到首帧图：{src}")
    WORKSPACE_IMG.mkdir(parents=True, exist_ok=True)
    dst = WORKSPACE_IMG / src.name
    if not dst.exists() or dst.stat().st_mtime < src.stat().st_mtime:
        shutil.copy2(src, dst)
    return dst


def _as_int(v, label: str) -> int:
    """参数/环境变量的类型校验：非数字直接 fail-closed，别让 int() 抛裸 ValueError。"""
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        print(f"[ERR] {label} 不是整数：{v!r}", file=sys.stderr)
        raise SystemExit(2)


def _project_gen_size() -> tuple[int, int] | None:
    """项目侧出片尺寸（内容外置）：`<项目根>/产线/_project_data/drama_ext.json` 的 `h3_gen`。

    例：{"h3_gen": {"w": 576, "h": 1024}}
    **缺省值守恒**：没有这个键 ⇒ None ⇒ 走 360x640，与今天一模一样。
    """
    try:
        p = Path(str(_proj_mod().PROJECT_DATA)) / "drama_ext.json"
        if not p.exists():
            return None
        obj = json.loads(p.read_text(encoding="utf-8"))
        g = (obj or {}).get("h3_gen")
        if isinstance(g, dict) and g.get("w") and g.get("h"):
            return int(g["w"]), int(g["h"])
    except Exception:
        return None
    return None


def _max_gen_side() -> int:
    """模型直出上限：缺省 1024（实测值），可用 `H3_MAX_GEN_SIDE` 覆盖。

    换模型时不必改代码（三家复核建议把这类"魔法数"外置）；**缺省值守恒**：
    不设环境变量 ⇒ 与今天完全一样是 1024。
    """
    raw = os.environ.get("H3_MAX_GEN_SIDE")
    if not raw:
        return MAX_GEN_SIDE
    v = _as_int(raw, "H3_MAX_GEN_SIDE")
    if v <= 0:
        print(f"[ERR] H3_MAX_GEN_SIDE 必须为正整数：{v}", file=sys.stderr)
        raise SystemExit(2)
    if v > MAX_GEN_SIDE_HARD:
        # 复核 r3（DeepSeek）：环境变量也是配置注入面，"超大值"会让这道护栏形同虚设
        #   ⇒ 超过绝对硬上限一律拒收（缺省 1024 不受影响）。
        print(f"[ERR] H3_MAX_GEN_SIDE={v} 超过绝对硬上限 {MAX_GEN_SIDE_HARD}px："
              f"护栏被放到这个尺寸已失去意义，如确需请改代码并留痕", file=sys.stderr)
        raise SystemExit(2)
    return v


def _resolve_gen(args) -> tuple[int, int]:
    """出片尺寸优先级：`--gen-w/h` > 环境变量 `H3_GEN_W/H` > 项目侧 `h3_gen` > 360x640。"""
    w = h = None
    if getattr(args, "gen_w", None) and getattr(args, "gen_h", None):
        w, h = _as_int(args.gen_w, "--gen-w"), _as_int(args.gen_h, "--gen-h")
    else:
        ew, eh = os.environ.get("H3_GEN_W"), os.environ.get("H3_GEN_H")
        if ew and eh:
            w, h = _as_int(ew, "H3_GEN_W"), _as_int(eh, "H3_GEN_H")
        else:
            pr = _project_gen_size()
            if pr:
                w, h = pr
    if w is None:
        return GEN_W, GEN_H
    if w <= 0 or h <= 0:
        # 下界也要守：0/负数会在下面取偶与算宽高比时除零
        print(f"[ERR] 出片尺寸非法：{w}x{h}（必须为正整数）", file=sys.stderr)
        raise SystemExit(2)
    ow, oh = w, h
    w -= w % 2                     # 编码器要求偶数边
    h -= h % 2
    if (w, h) != (ow, oh):
        print(f"[WARN] 出片尺寸取偶：{ow}x{oh} -> {w}x{h}", file=sys.stderr)
    if max(w, h) > _max_gen_side():
        # fail-closed：宁可不出片，也不拿一个必然被接口拒/必然 OOM 的尺寸去排队
        print(f"[ERR] 出片尺寸 {w}x{h} 单边超过 H3 直出上限 {_max_gen_side()}px",
              file=sys.stderr)
        raise SystemExit(2)
    if abs(w / h - GEN_W / GEN_H) > 0.01:
        print(f"[WARN] 出片尺寸 {w}x{h} 不是 9:16（交付阶段仍会强制缩放到 1080x1920）",
              file=sys.stderr)
    return w, h


def _fit_sr_scale(w: int, h: int, want: float) -> tuple[float, int, int]:
    """把超分倍数降到接口合法档（MAX_SIDE / MAX_MP）。

    ⚠ **这是修 bug**：原实现算出超限尺寸后只 `print WARN` 就照样提交 ——
    出片尺寸一旦调大（如 576x1024 x3 = 1728x3072 已超 MAX_SIDE）必然 422 或显存爆。
    现在**向下取合法整数档**，并把实际生效的倍数打印出来（可追溯）。

    ⚠ **降档必须出声**（2026-10-01 三家复核一致命中）：本文件另一处原则是
    "绝不静默降级"，若这里降到 x1（等于不超分）却一声不吭，就是自相矛盾。
    """
    try:
        want_f = float(want)
    except (TypeError, ValueError):
        print(f"[ERR] --sr-scale 不是数字：{want!r}", file=sys.stderr)
        raise SystemExit(2)
    if want_f < 1.0:
        print(f"[ERR] --sr-scale {want} < 1 没有意义（要【不放大】请用 --no-upscale）",
              file=sys.stderr)
        raise SystemExit(2)
    top = max(1, int(want_f))
    if abs(top - want_f) > 1e-6:
        print(f"[WARN] --sr-scale {want} 非整数，按 x{top} 处理", file=sys.stderr)
    for cand in range(top, 0, -1):
        tw, th = int(w * cand), int(h * cand)
        if tw <= MAX_SIDE and th <= MAX_SIDE and (tw * th) / 1e6 <= MAX_MP:
            return float(cand), tw, th
    print(f"[WARN] 任何整数倍都超接口上限（MAX_SIDE {MAX_SIDE}px / {MAX_MP}MP）⇒ 退回 x1："
          f"**这不是超分**，交付阶段仍会 lanczos 放大到 1080x1920", file=sys.stderr)
    return 1.0, w, h


def main() -> int:
    ap = argparse.ArgumentParser(description="H3 竖屏出片（红果规格）")
    ap.add_argument("--prompt")
    ap.add_argument("--prompt-file")
    ap.add_argument("--shot", required=True, help="镜号，用于命名，如 1-4B")
    ap.add_argument("--outdir", default=str(_proj_mod().PROJ) + r"\成片\E1")
    ap.add_argument("--steps", type=int, default=4)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--duration", type=float, default=17 / 24, help="秒；默认 17/24=0.708s")
    ap.add_argument("--sr-scale", type=float, default=3.0)
    ap.add_argument("--gen-w", type=int, default=None,
                    help=f"出片宽（覆盖缺省 {GEN_W}）。单边 <= {MAX_GEN_SIDE}px。"
                         f"调大 = 原始信息更多、放大倍数更小（**零成本画质改进**）")
    ap.add_argument("--gen-h", type=int, default=None, help=f"出片高（覆盖缺省 {GEN_H}）")
    ap.add_argument("--sr-only", metavar="RAW_MP4", help="跳过生成，对已有 mp4 直接走放大+规整")
    ap.add_argument("--h3-sr", action="store_true",
                    help="改用 H3 生成式超分（画质上限高，但实测约 50 分钟/段，一般不用）")
    ap.add_argument("--no-upscale", action="store_true", help="不做放大，只规整帧率与码率")
    ap.add_argument("--mute", action="store_true",
                    help="丢弃 H3 原生音轨（默认保留——H3 是 T2VA，音轨是能力不是包袱）")
    ap.add_argument("--start-image", default=None,
                    help="首帧条件图（自动复制进 workspace，后端只接受 workspace 内路径）")
    ap.add_argument("--ref-image", action="append", default=None, metavar="IMG",
                    help="参考图（Ref2VA，可重复最多 9 张）。启用后自动切 native 模式 + 5s 时长——"
                         "用于锁角色形态（定妆照/角部特写）；与 --start-image 互斥")
    args = ap.parse_args()
    gw, gh = _resolve_gen(args)   # 出片尺寸（缺省守恒；缺省即 360x640）
    if (gw, gh) != (360, 640):
        print(f"[GEN] 出片尺寸 {gw}x{gh}（非缺省 360x640，来源：参数/环境/项目侧配置）", flush=True)

    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    raw_ws: Path | None = None

    # ---------- 1) 生成 ----------
    if args.sr_only:
        src = Path(args.sr_only)
        if not src.exists():
            print(f"[ERR] 找不到 {src}", file=sys.stderr)
            return 2
        raw_ws = ensure_in_workspace(src)
        print(f"[1/3] 跳过生成，复用 {src.name}", flush=True)
    else:
        if not args.prompt and not args.prompt_file:
            print("[ERR] 需要 --prompt/--prompt-file 或 --sr-only", file=sys.stderr)
            return 2
        prompt = (Path(args.prompt_file).read_text(encoding="utf-8").strip()
                  if args.prompt_file else args.prompt.strip())
        if not prompt:
            print("[ERR] prompt 为空", file=sys.stderr)
            return 2

        sr_scale, tw, th = _fit_sr_scale(gw, gh, args.sr_scale)
        if abs(sr_scale - float(args.sr_scale)) > 1e-6:
            print(f"[WARN] --sr-scale {args.sr_scale} 超接口上限（MAX_SIDE {MAX_SIDE}px / "
                  f"{MAX_MP}MP），自动降到 x{sr_scale:g}（目标 {tw}x{th}）", file=sys.stderr)

        # ---- Ref2VA 参考图模式（锁角色形态）----
        # 接口硬约束（app.py InferenceRequest 校验）：
        #   references 存在时 → temporal_mode 必须 native、conditioning_mode 必须 text、
        #   duration 必须 5.0-15.0s、图片 ≤9 张、prompt 必填（不可用 token_ids）
        refs: list[dict] = []
        if args.ref_image:
            for rp in args.ref_image:
                refs.append({"kind": "image", "path": str(ensure_image_in_workspace(Path(rp)))})
        use_ref = bool(refs)
        duration = args.duration
        if use_ref and duration < 5.0:
            duration = 5.0
            print("      [Ref2VA] 参考图模式：时长自动提到 5.0s（接口要求 5-15s）", flush=True)

        print(f"[1/3] H3 生成 {gw}x{gh} steps={args.steps} seed={args.seed} "
              f"dur={duration:.3f}s {'(Ref2VA native)' if use_ref else ''}", flush=True)
        payload = {
            "prompt": prompt, "steps": args.steps, "seed": args.seed,
            "width": gw, "height": gh,
            "duration_seconds": duration,
            "temporal_mode": "native" if use_ref else "segmented",
            "conditioning_mode": "text",
        }
        if use_ref:
            payload["references"] = refs
            print(f"      参考图 x{len(refs)}：" +
                  "、".join(Path(r["path"]).name for r in refs), flush=True)
            if args.start_image:
                print("      [WARN] Ref2VA 与首帧条件互斥，已忽略 --start-image", flush=True)
        elif args.start_image:
            img_ws = ensure_image_in_workspace(Path(args.start_image))
            payload["start_image_path"] = str(img_ws)
            # 接口约束（app.py InferenceRequest.require_prompt_or_tokens）：
            # conditioning_mode="text" 时不允许带 start_image_path，
            # 带首帧图必须把模式改成 "first"，否则 HTTP 422。
            payload["conditioning_mode"] = "first"
            print(f"      首帧条件图: {img_ws.name}（已在 workspace 内，mode=first）", flush=True)
        t0 = time.time()
        job = api("/api/jobs/inference", payload)
        jid = job.get("id") or job.get("job_id")
        print(f"      job={jid}", flush=True)
        done = wait_job(jid, "生成")
        raw_ws = find_output(done) or newest_in(ROOT / ".h3-workbench" / "outputs", t0)
        if not raw_ws:
            print(f"[ERR] 找不到生成产物: {json.dumps(done, ensure_ascii=False)[:600]}", file=sys.stderr)
            return 3
        raw_ws = ensure_in_workspace(raw_ws)  # 确保在 workspace 内
        shutil.copy2(raw_ws, outdir / f"{args.shot}_raw.mp4")
        print(f"      原始: {describe(raw_ws)} -> {args.shot}_raw.mp4", flush=True)

    final = raw_ws

    # ---------- 2) 可选：H3 生成式超分（默认跳过——实测约 50 分钟/段，产能不可行） ----------
    if args.h3_sr:
        sr_scale, tw, th = _fit_sr_scale(gw, gh, args.sr_scale)
        print(f"[2/3] H3 生成式超分 x{sr_scale:g} -> {tw}x{th}", flush=True)
        t1 = time.time()
        sr = api("/api/jobs/super-resolution", {
            "source_path": str(raw_ws),
            "scale": sr_scale,
            "interpolation": "bicubic",
            "noise_strength": 0.35,
            "processing_mode": "segmented",
            "steps": 4,
            "seed": args.seed,
        })
        srid = sr.get("id") or sr.get("job_id")
        print(f"      job={srid}", flush=True)
        srdone = wait_job(srid, "超分")
        srfile = find_output(srdone) or newest_in(ROOT / ".h3-workbench" / "outputs", t1)
        if not srfile:
            print(f"[WARN] 未找到超分产物，保留原始: {json.dumps(srdone, ensure_ascii=False)[:500]}", file=sys.stderr)
        else:
            sr_out = outdir / f"{args.shot}_sr.mp4"
            shutil.copy2(srfile, sr_out)
            print(f"      超分: {describe(srfile)} -> {sr_out.name}", flush=True)
            final = srfile

    # ---------- 3) 放大 + 规整红果规格 ----------
    # 注意：H3 是 T2VA 模型，原生产物自带一条 AAC 音轨，但它是**不受控的模型合成声/噪声**，
    # 不是可用环境音，且各段响度差异极大（2026-09-28 实测 mean_volume −49.5 ~ −12.9 dB、
    # max_volume 最高 −0.6 dB 近削波）。此处仍保留它（让单镜文件自带音轨，便于单独试听/过规格），
    # 但**成片合成时必须丢弃**（mix_track.py 默认已丢弃）——绝不能压低了混进台词轨。
    has_audio = probe_audio(final)
    keep_audio = has_audio and not args.mute
    print(f"[3/3] {'规整' if args.no_upscale else f'放大到 {TARGET_W}x{TARGET_H}'} / "
          f"{TARGET_FPS}fps / {TARGET_BITRATE} / "
          f"音轨 {'保留(AAC)' if keep_audio else '丢弃'}", flush=True)
    if has_audio and args.mute:
        print("      [WARN] --mute 已指定，H3 原生音轨被丢弃", flush=True)
    elif not has_audio:
        print("      [WARN] 源无音轨，输出为纯画面", flush=True)

    deliver = outdir / f"{args.shot}_红果规格.mp4"
    chain = [f"fps={TARGET_FPS}"]
    if not args.no_upscale:
        chain.insert(0, f"scale={TARGET_W}:{TARGET_H}:flags=lanczos")
        chain.insert(1, "unsharp=3:3:0.35:3:3:0.0")  # 轻锐化：实测 0.6 会出光晕，0.35 干净
    cmd = [
        "-i", str(final), "-vf", ",".join(chain),
        "-c:v", "libx264", "-preset", "slow", "-profile:v", "high", "-level", "4.2",
        "-b:v", TARGET_BITRATE, "-maxrate", "15M", "-bufsize", "24M",
        "-pix_fmt", "yuv420p", "-movflags", "+faststart",
    ]
    if keep_audio:
        # 映射可选音轨（? 号保证无音轨时不报错），音频转 AAC 适配平台
        cmd = ["-i", str(final),
               "-map", "0:v:0", "-map", "0:a:0?",
               "-vf", ",".join(chain),
               "-c:v", "libx264", "-preset", "slow", "-profile:v", "high", "-level", "4.2",
               "-b:v", TARGET_BITRATE, "-maxrate", "15M", "-bufsize", "24M",
               "-pix_fmt", "yuv420p",
               "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2",
               "-movflags", "+faststart"]
    else:
        cmd += ["-an"]
    cmd.append(str(deliver))
    run_ffmpeg(cmd)
    print(f"      交付: {describe(deliver)} -> {deliver.name}", flush=True)
    final = deliver

    print(f"\n[DONE] {final}  ({final.stat().st_size / 1024 / 1024:.2f} MB)", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
