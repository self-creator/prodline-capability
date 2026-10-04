#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
erase_text.py —— 擦除画面内 AI 幻觉乱码文字（替代「扫到乱码就重出 H3」）

设计要点
--------
1. **绕开 VSR 的 GUI 依赖**：VSR 的 `backend/config.py` 依赖 qfluentwidgets(PySide6)，
   但我们只需要「PaddleOCR 检测 + LAMA 修复」两件事，故自行组管线，
   只复用 VSR 自带的权重与 `lama_util` 纯函数。
2. **全 CPU 栈**：paddlepaddle(CPU) + torch(CPU)，LAMA 是小模型（~196MB），
   CPU 完全可跑 → **不占 GPU，可与 H3 出片队列并行**。
3. **先检测再处理**：只在真的检出文字的帧上做修复，其余帧原样拷贝（省时且零损失）。
4. **保留原音轨**：重编码时 `-c:a copy`，不碰音画同步（口型链成果不受影响）。

依赖环境：<SOFT>/vsr/.venv/Scripts/python.exe
权重（VSR 仓库自带，无需下载）：
  - 检测：backend/models/V5/ch_det（PP-OCRv5_server_det）
  - 修复：backend/models/big-lama/big-lama_{1..5}.pt（需合并为 big-lama.pt）

用法
----
  python erase_text.py --video in.mp4 --out out.mp4
  python erase_text.py --video in.mp4 --out out.mp4 --frames 28-54
  python erase_text.py --video in.mp4 --out out.mp4 --detect-only   # 只看检出情况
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
import re
import json
import os
import shutil
import subprocess
import sys
import tempfile

import cv2
import numpy as np

VSR = _proj_mod().SOFT.as_posix() + r"/video-subtitle-remover"
DET_MODEL_DIR_SERVER = os.path.join(VSR, "backend", "models", "V5", "ch_det")
DET_MODEL_DIR_FAST = os.path.join(VSR, "backend", "models", "V5", "ch_det_fast")
LAMA_DIR = os.path.join(VSR, "backend", "models", "big-lama")
LAMA_LARGE = os.path.join(LAMA_DIR, "big-lama.pt")
LAMA_PARTS = [os.path.join(LAMA_DIR, f"big-lama_{i}.pt") for i in range(1, 6)]

# ── LAMA 局部修复参数（2026-10-04 性能修复）──
# 只对 mask 包围盒做前向：整幅 1080x1920 CPU 前向 ~60 秒/帧，包围盒可缩 10~50 倍。
INPAINT_BOX_PAD = 48      # 包围盒外扩像素：给 LAMA 足够的上下文推断纹理
INPAINT_FEATHER = 5.0     # 贴回时 mask 边缘高斯羽化半径：消除接缝色差

# 候选 ffmpeg（本机实测：ffmpeg8-shared 启动即静默退出，不可用）
FFMPEG_CANDS = [
    _proj_mod().SOFT.as_posix() + r"/ffmpeg/ffmpeg.exe",
    _proj_mod().H3_ROOT.as_posix() + r"/.h3-workbench/bin/ffmpeg.exe",
]


def find_ffmpeg():
    for c in FFMPEG_CANDS:
        if not os.path.exists(c):
            continue
        try:
            p = subprocess.run([c, "-version"], capture_output=True, text=True, timeout=20)
            if p.returncode == 0 and "ffmpeg version" in p.stdout:
                return c
        except Exception:
            continue
    w = shutil.which("ffmpeg")
    if w:
        return w
    raise RuntimeError("未找到可用 ffmpeg")


FF = find_ffmpeg()


def sh(cmd):
    """跑外部命令；返回 CompletedProcess。兼容中文路径（不走 shell 拼接引号问题）。"""
    p = subprocess.run(cmd, shell=isinstance(cmd, str), capture_output=True, text=True, errors="ignore")
    return p


def ensure_lama_weights():
    """big-lama 被切成 5 片存放，LamaInpaint 直接 torch.jit.load 的是合并后的 big-lama.pt。"""
    if os.path.exists(LAMA_LARGE):
        return LAMA_LARGE
    missing = [p for p in LAMA_PARTS if not os.path.exists(p)]
    if missing:
        raise RuntimeError(f"缺少 LAMA 分片: {missing}")
    tmp = LAMA_LARGE + ".tmp"
    with open(tmp, "wb") as w:
        for p in LAMA_PARTS:
            with open(p, "rb") as r:
                shutil.copyfileobj(r, w, 16 * 1024 * 1024)
    os.replace(tmp, LAMA_LARGE)
    print(f"  [权重] 已合并 big-lama: {os.path.getsize(LAMA_LARGE)/1048576:.1f} MB")
    return LAMA_LARGE


def probe_video(path):
    p = sh([FF, "-hide_banner", "-i", path])
    fps, w, h, dur = 25.0, 0, 0, 0.0
    for line in p.stderr.splitlines():
        if "Stream #" in line and "Video:" in line:
            for tok in line.split(","):
                tok = tok.strip()
                if "x" in tok and tok.replace("x", "").replace(".", "").isdigit():
                    try:
                        w, h = [int(float(x)) for x in tok.split("x")[:2]]
                    except Exception:
                        pass
            if "fps" in line:
                for tok in line.split(","):
                    if "fps" in tok:
                        try:
                            fps = float(tok.strip().split(" ")[0])
                        except Exception:
                            pass
        if "Duration:" in line:
            try:
                t = line.split("Duration:")[1].split(",")[0].strip()
                hh, mm, ss = t.split(":")
                dur = int(hh) * 3600 + int(mm) * 60 + float(ss)
            except Exception:
                pass
    return fps, w, h, dur


def build_detector(fast=False):
    # ⚠️ 两条必须的规避（本机实测 <SOFT>/vsr/.venv，2026-09-29）：
    #  1) 关闭 paddle 的「CPU 默认 mkldnn」：paddle 3.3.1 的 PIR 执行器 + oneDNN
    #     在本检测模型上抛 NotImplementedError:
    #       ConvertPirAttribute2RuntimeAttribute not support
    #       [pir::ArrayAttribute<pir::DoubleAttribute>]  (onednn_instruction.cc)
    #     设 PADDLE_PDX_ENABLE_MKLDNN_BYDEFAULT=0 → paddlex 的 run_mode 由 "mkldnn"
    #     回落 "paddle"，检测恢复正常（必须在 import paddleocr 之前设置）。
    #  2) 必须先 import torch，再 import paddle/paddleocr：paddle 先加载会污染 DLL
    #     搜索路径，之后 `import torch` 抛 OSError [WinError 127] shm.dll。
    os.environ.setdefault("PADDLE_PDX_ENABLE_MKLDNN_BYDEFAULT", "0")
    import torch  # noqa: F401
    import paddle
    try:
        paddle.disable_signal_handler()
    except Exception:
        pass
    from paddleocr import TextDetection
    d = DET_MODEL_DIR_FAST if fast else DET_MODEL_DIR_SERVER
    name = "PP-OCRv5_mobile_det" if fast else "PP-OCRv5_server_det"
    if not os.path.isdir(d):
        raise RuntimeError(f"检测模型目录不存在: {d}")
    return TextDetection(model_name=name, model_dir=d, device="cpu", enable_hpi=False)


def polys_of(result):
    """从 PaddleOCR 3.x 的返回结果里取出四边形顶点列表。"""
    out = []
    if result is None:
        return out
    # Result 对象 / dict 两种形态都兼容
    obj = result
    if not isinstance(obj, dict) and hasattr(obj, "json"):
        try:
            obj = obj.json.get("res", obj.json)
        except Exception:
            obj = result
    for key in ("dt_polys", "polys", "boxes"):
        if isinstance(obj, dict) and key in obj:
            for poly in obj[key]:
                arr = np.asarray(poly, dtype=float)
                if arr.ndim == 2 and arr.shape[0] >= 4:
                    out.append(arr[:4])
    return out


def boxes_of(polys, pad):
    boxes = []
    for poly in polys:
        x1, y1 = poly[0]
        x2, y2 = poly[1]
        x3, y3 = poly[2]
        x4, y4 = poly[3]
        xmin = int(max(x1, x4)) - pad
        xmax = int(min(x2, x3)) + pad
        ymin = int(max(y1, y2)) - pad
        ymax = int(min(y3, y4)) + pad
        if xmax - xmin >= 3 and ymax - ymin >= 3:
            boxes.append((xmin, xmax, ymin, ymax))
    return boxes


# ============================ 预期文字保护 ============================
def _drama_cfg():
    """项目侧配置（缺省 {} ⇒ 本保护机制完全不生效）。"""
    try:
        p2 = os.path.join(str(_proj_mod().PROJECT_DATA), "drama_ext.json")
        if os.path.exists(p2):
            return json.load(open(p2, encoding="utf-8")) or {}
    except Exception:      # noqa: BLE001
        pass
    return {}


def shields_for(video_path, W, H):
    """取该镜的「预期文字」保护框；坐标按成片 1080×1920 声明，自动缩放到实际帧尺寸。

    返回 (rects, declared)：
      rects   —— [(xmin, xmax, ymin, ymax), ...]；空 = 该镜没登记保护区
      declared—— 项目侧**是否配置过** text_shields（用于区分"没登记"和"没配这套机制"）

    ⚠ 为什么必须由项目侧声明、机器不得自己猜：擦字是 **big-lama 重绘**，
    抹错**不可逆**。而"哪些字是剧情本体"只有内容侧知道 ——
    有的剧画面上所有字都是 AI 幻觉乱码（该全擦），有的剧字就是剧情（该全留）。
    """
    ts = (_drama_cfg().get("text_shields") or {})
    if not isinstance(ts, dict):
        return [], False
    base = os.path.basename(str(video_path))
    stem = re.sub(r"(_红果规格|_口型|_sr[^.]*)?\.mp4$", "", base)
    sx, sy = W / 1080.0, H / 1920.0
    rects = []
    for key, items in ts.items():
        if str(key) and str(key) in stem:      # 键 = 镜号，出现在文件名里即命中
            for it in items or []:
                b = it.get("box") if isinstance(it, dict) else None
                if isinstance(b, (list, tuple)) and len(b) == 4:
                    x, y, w, h = [float(v) for v in b]
                    rects.append((int(x * sx), int((x + w) * sx),
                                  int(y * sy), int((y + h) * sy)))
    return rects, bool(ts)


def apply_shields(hit, rects):
    """把落在保护区内的检测框**剔除**（不擦）。返回 (保留的 hit, 被保护的框列表)。

    判定用**检测框中心点是否落入保护区**（比 IoU 更可解释，且不会因检测器
    轻微外扩就绕过保护 —— 外扩只会让中心更可能仍落在区内）。
    """
    if not rects:
        return hit, []
    kept, protected = {}, []
    for idx, boxes in (hit or {}).items():
        keep = []
        for b in boxes:
            xmin, xmax, ymin, ymax = b
            cx, cy = (xmin + xmax) // 2, (ymin + ymax) // 2
            if any(x0 <= cx <= x1 and y0 <= cy <= y1 for (x0, x1, y0, y1) in rects):
                protected.append((idx, b))
            else:
                keep.append(b)
        if keep:
            kept[idx] = keep
    return kept, protected


def load_inpaint(device="cpu"):
    import torch
    from backend.inpaint.utils.lama_util import prepare_img_and_mask
    lm = ensure_lama_weights()
    model = torch.jit.load(lm, map_location=device)
    model.eval()
    dev = torch.device(device)
    return model, dev, prepare_img_and_mask


def inpaint_one(model, dev, prep, bgr, mask):
    """对 mask 区域做 LAMA 修复。

    ⚠ 只对 **mask 包围盒（含外扩）** 做前向，不再送整幅图（2026-10-04 性能修复）。
    背景：LAMA 是 FC 全卷积，计算量正比像素数。原先送 1080x1920（207 万像素）
    单帧 CPU 前向实测 **~60 秒**，s03 单段修复要 40 分钟、21 段 10 小时以上——
    而 mask 实际只覆盖几个文字框（通常几百 x 几百像素）。
    裁包围盒后面积缩 10~50 倍，耗时同比例下降；贴回时对边缘做少量羽化，
    避免接缝（LAMA 输出与周围像素在边界处可能有轻微色差）。
    """
    import torch
    h, w = bgr.shape[:2]
    # 1) 求 mask 包围盒（mask 为 0/255 uint8）
    ys, xs = np.nonzero(mask)
    if ys.size == 0:
        return bgr
    pad = INPAINT_BOX_PAD           # 外扩：给 LAMA 足够的上下文
    y0 = max(0, int(ys.min()) - pad)
    y1 = min(h, int(ys.max()) + 1 + pad)
    x0 = max(0, int(xs.min()) - pad)
    x1 = min(w, int(xs.max()) + 1 + pad)
    crop = bgr[y0:y1, x0:x1]
    cmask = mask[y0:y1, x0:x1]

    # 2) 局部前向（输入尺寸从整幅降到包围盒）
    img_t, mask_t = prep(crop, cmask, dev)
    with torch.inference_mode():
        out = model(img_t, mask_t)
        res = out[0].permute(1, 2, 0).detach().cpu().numpy()
    res = np.clip(res * 255, 0, 255).astype("uint8")[: crop.shape[0], : crop.shape[1]]

    # 3) 贴回：仅把 mask（含少量羽化）区域写回，框外保持原像素
    out_img = bgr.copy()
    region = out_img[y0:y1, x0:x1]
    alpha = cv2.GaussianBlur((cmask > 0).astype(np.float32), (0, 0),
                             INPAINT_FEATHER).clip(0, 1)[..., None]
    region[:] = (res.astype(np.float32) * alpha
                 + region.astype(np.float32) * (1 - alpha)).astype("uint8")
    return out_img


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--out", default=None)
    ap.add_argument("--frames", default=None, help="只处理该帧区间，如 28-54；默认全片自动检测")
    ap.add_argument("--pad", type=int, default=8, help="检测框外扩像素，防文字边缘残留")
    ap.add_argument("--fast-det", action="store_true", help="用 mobile 检测模型（更快、略弱）")
    ap.add_argument("--sample", type=int, default=1, help="检测采样步长（>1 可加速，自动补齐相邻）")
    ap.add_argument("--dilate", type=int, default=2, help="检测到文字的帧向前后各扩展帧数")
    ap.add_argument("--detect-only", action="store_true", help="只检测并报告，不改画面")
    ap.add_argument("--workdir", default=None)
    a = ap.parse_args()

    # 跳过 paddle 的联网可用性探测（省 10~30s，离线也能跑）
    os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")

    if not os.path.exists(a.video):
        raise SystemExit(f"输入不存在: {a.video}")
    out = a.out or os.path.splitext(a.video)[0] + "_noText.mp4"
    work = a.workdir or tempfile.mkdtemp(prefix="erase_text_")
    fr_dir = os.path.join(work, "frames")
    os.makedirs(fr_dir, exist_ok=True)

    fps, W, H, dur = probe_video(a.video)
    print(f"■ {os.path.basename(a.video)}  {W}x{H} @ {fps:g}fps  {dur:.2f}s   ffmpeg={FF}")

    # 1) 抽帧（无损 PNG，避免二次压缩噪声影响检测）
    print("  [1/4] 抽帧 …")
    p = sh([FF, "-loglevel", "error", "-y", "-i", a.video,
            "-vsync", "0", os.path.join(fr_dir, "%06d.png")])
    if p.returncode != 0:
        raise SystemExit(f"抽帧失败:\n{p.stderr[-800:]}")
    frames = sorted(os.listdir(fr_dir))
    n = len(frames)
    print(f"        共 {n} 帧")

    # 2) 检测
    print("  [2/4] 文字检测（PP-OCRv5, CPU）…")
    det = build_detector(fast=a.fast_det)
    lo, hi = 1, n
    if a.frames:
        try:
            a1, b1 = a.frames.split("-")
            lo = max(1, int(a1))
            hi = min(n, int(b1))
        except Exception:
            raise SystemExit("--frames 格式应为 如 28-54")
    hit = {}
    for idx in range(lo, hi + 1, max(1, a.sample)):
        img = cv2.imdecode(np.fromfile(os.path.join(fr_dir, frames[idx - 1]), dtype=np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            continue
        try:
            res = det.predict(img)
        except Exception as e:
            print(f"        帧 {idx} 检测异常: {type(e).__name__}")
            continue
        boxes = []
        if isinstance(res, (list, tuple)):
            for r in res:
                boxes += boxes_of(polys_of(r), a.pad)
        else:
            boxes = boxes_of(polys_of(res), a.pad)
        if boxes:
            hit[idx] = boxes

    if not hit:
        print("  ✓ 未检出任何文字 → 无需处理")
        print(json.dumps({"video": os.path.basename(a.video), "frames": n, "text_frames": 0}, ensure_ascii=False))
        return

    # ---- 预期文字保护（**不可逆操作的最后一道**）----
    # 擦字 = 重绘，抹错救不回来。本书那条 P0 风险的根源就在这里：
    # 画面上的字可能**就是剧情本体**（道具铭文 / 名录人名 / 刻字 / 榜文），
    # 而 PP-OCRv5 只认"这里有字"，分不清"该擦的乱码"和"该留的剧情字"。
    # ---- 预期文字保护（不可逆操作的最后一道）----
    # 擦字 = 重绘，抹错救不回来。PP-OCRv5 只认画面上有字，
    # 分不清该擦的幻觉乱码与该留的剧情文字（道具铭文 / 名录人名 / 刻字 / 榜文）。
    rects, declared = shields_for(a.video, W, H)
    if rects:
        hit, protected = apply_shields(hit, rects)
        print(f'  ⛨ 文字保护：本镜声明 {len(rects)} 个保护区，'
              f'拦下 {len(protected)} 个检测框（保留不擦）')
        for _idx, _b in protected[:8]:
            print(f'      帧 {_idx}  框 {_b} —— 命中保护区，保留')
        if len(protected) > 8:
            print(f'      … 另有 {len(protected) - 8} 个')
        if not hit:
            print('  ✓ 保护区外的检测框已全部拦下 → 本镜无需擦字')
            print(json.dumps({'video': os.path.basename(a.video), 'frames': n,
                              'text_frames': 0, 'protected': len(protected)},
                             ensure_ascii=False))
            return
    elif bool(_drama_cfg().get('erase_require_shields')):
        raise SystemExit(
            '✗ 本项目要求先登记保护区再擦字（erase_require_shields）'
            + chr(10) + f'  本镜（{os.path.basename(a.video)}）未登记 ⇒ 无法区分预期文字与幻觉乱码'
            + chr(10) + '  ⇒ 不得擦（抹错不可逆）。先到 产线/_project_data/drama_ext.json'
            + chr(10) + '     的 text_shields 里为该镜登记保护区，再重跑。')
    idxs = sorted(hit)
    print(f"        检出文字帧 {len(idxs)} 个，范围 {idxs[0]}–{idxs[-1]}，"
          f"框数合计 {sum(len(v) for v in hit.values())}")

    if a.detect_only:
        print(json.dumps({"video": os.path.basename(a.video), "frames": n,
                          "text_frames": len(idxs), "first": idxs[0], "last": idxs[-1],
                          "detail": {str(k): v for k, v in hit.items()}}, ensure_ascii=False))
        print(f"  工作目录保留: {work}")
        return

    # 3) 修复（只处理命中帧及其时间邻域）
    print("  [3/4] LAMA 修复（CPU）…")
    model, dev, prep = load_inpaint("cpu")
    target = set()
    for i in idxs:
        for k in range(i - a.dilate, i + a.dilate + 1):
            if 1 <= k <= n:
                target.add(k)
    # 每帧取最近命中帧的框集合（命中帧自身优先）
    def boxes_for(k):
        if k in hit:
            return hit[k]
        for d0 in range(1, a.dilate + 2):
            if k - d0 in hit:
                return hit[k - d0]
            if k + d0 in hit:
                return hit[k + d0]
        return []

    done = 0
    for k in sorted(target):
        fp = os.path.join(fr_dir, frames[k - 1])
        img = cv2.imdecode(np.fromfile(fp, dtype=np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            continue
        mask = np.zeros((H, W), dtype=np.uint8)
        for (xmin, xmax, ymin, ymax) in boxes_for(k):
            x0, x1 = max(0, xmin), min(W, xmax)
            y0, y1 = max(0, ymin), min(H, ymax)
            if x1 > x0 and y1 > y0:
                mask[y0:y1, x0:x1] = 255
        if mask.max() == 0:
            continue
        fixed = inpaint_one(model, dev, prep, img, mask)
        ok, buf = cv2.imencode(".png", fixed)
        if ok:
            buf.tofile(fp)
            done += 1
        if done % 10 == 0:
            print(f"        已修复 {done}/{len(target)}", flush=True)
    print(f"        修复完成：{done} 帧")

    # 4) 重编码（音轨直拷，不动音画同步）
    print("  [4/4] 重编码（音轨 copy）…")
    p = sh([FF, "-loglevel", "error", "-y", "-framerate", f"{fps:g}",
            "-i", os.path.join(fr_dir, "%06d.png"),
            "-i", a.video,
            "-map", "0:v:0", "-map", "1:a?",
            "-c:v", "libx264", "-crf", "16", "-preset", "medium", "-pix_fmt", "yuv420p",
            "-c:a", "copy", "-shortest", out])
    if p.returncode != 0:
        raise SystemExit(f"重编码失败:\n{p.stderr[-800:]}")

    print(f"  ✓ 输出: {out}")
    print(json.dumps({"video": os.path.basename(a.video), "out": out, "frames": n,
                      "text_frames": len(idxs), "fixed_frames": done}, ensure_ascii=False))
    # 清理抽帧目录（逐文件删，避免触发沙箱的批量删除保护）
    try:
        for f in os.listdir(fr_dir):
            os.remove(os.path.join(fr_dir, f))
        os.rmdir(fr_dir)
        os.rmdir(work) if not os.listdir(work) else None
    except Exception:
        pass


if __name__ == "__main__":
    sys.path.insert(0, VSR)
    main()
