#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
gate_lipsync.py —— 口型同步自动门禁（行业标准 LSE-C / LSE-D）

替代手搓的「MAR ↔ 音频包络互相关」，用 Wav2Lip 系 SyncNet 给出**绝对分数**并直接判定，
使「口型必须对得上」这条硬要求从人工看图变成机器把关。

指标（25fps / 16kHz）
  LSE-D  min_dist   越低越好 —— 音视频特征最小距离
  LSE-C  conf       越高越好 —— 同步置信度（低分 = 片中某段完全脱同步）
  offset            帧偏移（正 = 画面落后于音频）

流程
  抽帧(fps=25, 强制) → insightface 检脸 → 裁整脸(含 30% margin) resize 224
  → 自实现 SyncNet 评估（不调用 SyncNetEval.evaluate，避免其内部 rmtree 触发沙箱批量删除保护）

用法
  python gate_lipsync.py --video <成片目录>/<镜号>_红果规格.mp4
  python gate_lipsync.py --shots <镜号,镜号,...> --dir <成片目录> --json out.json
退出码：0 = 全部 PASS；2 = 存在 FAIL（可直接接重出队列）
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
import glob
import json
import math
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import cv2

LATENTSYNC = _proj_mod().LATENTSYNC_ROOT.as_posix()
sys.path.insert(0, LATENTSYNC)

# ---------- 门禁阈值（2026-09-29 实测校准） ----------
# 主判据 = |offset|（最优对齐帧偏移）。实测依据：
#   · LatentSync 官方真人 demo1（音画本身同步良好）→ offset = 0.0  ← 说明"对好的"就是 0，无系统偏差
#   · 对同一卡通段人为偏移音频 ±10 帧 → offset 精确变动 ±10 帧（误差 0）
#   → offset 既无系统偏差、又对偏差完全敏感，且能直接给出"要修几帧 / 往哪修"。
TH_OFFSET_MAX = 1  # |offset| ≤ 1 帧（25fps → 40ms）
TH_FACE_MIN = 0.60  # 检出人脸帧占比下限
#
# ⚠ LSE-C / LSE-D 在本机这套实现（LatentSync 的 syncnet_v2.model）下**无判别力**，
#   故不参与判定、仅作趋势记录。实测反证：
#   · 官方真人 demo1：LSE-C 2.98 / LSE-D 10.26（连它都远低于 Wav2Lip 论文基准 8 / 6）
#   · 同一卡通段人为偏移音频 10 帧：LSE-C 3.999 → 3.705（几乎无反应）
#   即绝对值受权重与域的差异影响、不可跨视频比较，且对本片偏差不敏感。
SIZE = 224  # SyncNet 输入尺寸（LatentSync 版；96 会在末层 Conv3d 维度崩）


def _ffmpeg_ok(exe):
    """本机坑：<SOFT>/ffmpeg8-shared 版启动即**静默退出**（无输出、exit 0），
    必须实测 `-version` 才能确认可用。"""
    try:
        p = subprocess.run([exe, "-version"], capture_output=True, text=True, timeout=20)
        return p.returncode == 0 and "ffmpeg version" in (p.stdout + p.stderr)
    except Exception:
        return False


def find_ffmpeg():
    cands = [
        _proj_mod().SOFT.as_posix() + r"/ffmpeg/ffmpeg.exe",  # 项目主用
        _proj_mod().H3_ROOT.as_posix() + r"/.h3-workbench/bin/ffmpeg.exe",  # 已验证可用
        _proj_mod().SOFT.as_posix() + r"/ffmpeg8-shared/bin/ffmpeg.exe",  # 本机实测不可用，留作兜底
    ]
    for c in cands:
        if os.path.exists(c) and _ffmpeg_ok(c):
            return c
    w = shutil.which("ffmpeg")
    if w and _ffmpeg_ok(w):
        return w
    raise RuntimeError("未找到可用 ffmpeg（已实测 -version）")


def fx(p):
    """统一为正斜杠：避免 os.path.join 的 \\ 与 / 混用导致 ffmpeg 解析失败"""
    return str(p).replace("\\", "/")


FF = find_ffmpeg()
os.environ["PATH"] = os.path.dirname(FF) + os.pathsep + os.environ.get("PATH", "")


def sh(cmd):
    p = subprocess.run(cmd, shell=isinstance(cmd, str), capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(
            f"命令失败(exit={p.returncode}): {cmd}\n"
            f"stdout: {(p.stdout or '')[-400:]}\nstderr: {(p.stderr or '')[-600:]}"
        )
    return p.stdout


# ---------------- 人脸裁剪 ----------------
_APP = None


def face_app():
    global _APP
    if _APP is None:
        from insightface.app import FaceAnalysis

        app = FaceAnalysis(
            allowed_modules=["detection"],
            root=_proj_mod().LATENTSYNC_ROOT.as_posix() + r"/checkpoints/auxiliary",
            providers=["CPUExecutionProvider"],  # 不抢 GPU（出片队列在跑）
        )
        app.prepare(ctx_id=-1, det_size=(640, 640))
        _APP = app
    return _APP


def crop_face_frames(video, work, margin=0.30):
    """抽帧(25fps) → 逐帧检脸 → 裁整脸+margin → resize 224，返回裁剪帧目录（不做任何删除）"""
    fr_dir = fx(os.path.join(work, "frames"))
    cr_dir = fx(os.path.join(work, "crop"))
    os.makedirs(fr_dir, exist_ok=True)
    os.makedirs(cr_dir, exist_ok=True)

    sh(f'"{fx(FF)}" -loglevel error -y -i "{fx(video)}" -vf fps=25 -q:v 2 "{fr_dir}/%06d.jpg"')
    files = sorted(glob.glob(os.path.join(fr_dir, "*.jpg")))
    if not files:
        raise RuntimeError("抽帧为空")

    app = face_app()
    boxes, last, n_face = [], None, 0
    for f in files:
        img = cv2.imdecode(np.fromfile(f, dtype=np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            boxes.append(last)
            continue
        faces = app.get(img)
        if faces:
            b = max(faces, key=lambda x: (x.bbox[2] - x.bbox[0]) * (x.bbox[3] - x.bbox[1])).bbox
            last = b
            n_face += 1
        boxes.append(last)

    for f, b in zip(files, boxes):
        img = cv2.imdecode(np.fromfile(f, dtype=np.uint8), cv2.IMREAD_COLOR)
        H, W = img.shape[:2]
        if b is None:
            crop = img
        else:
            x1, y1, x2, y2 = [float(v) for v in b]
            w, h = x2 - x1, y2 - y1
            x1 = max(0, int(x1 - margin * w))
            x2 = min(W, int(x2 + margin * w))
            y1 = max(0, int(y1 - margin * h))
            y2 = min(H, int(y2 + margin * h))
            crop = img[y1:y2, x1:x2]
        if crop is None or crop.size == 0:
            crop = img
        crop = cv2.resize(crop, (SIZE, SIZE))
        # ★ 2026-10-09 晚：写盘必须 fail-closed 校验。cv2.imwrite 在 Windows 上对
        #   非 ASCII 路径（如中文项目目录）失败——UTF-8 字节被当 ANSI 解释成乱码路径，
        #   只打 WARN "permission denied" **不抛异常**，下游 np.stack 拿到空目录才炸
        #   "need at least one array to stack"（报错与真因隔两层，15s 验证片三镜全崩实锤）。
        #   改用 imencode + Python 内建 open（Unicode API）+ 写后即时校验，失败当场报真因。
        out = os.path.join(cr_dir, os.path.basename(f))
        ok, buf = cv2.imencode(".jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, 95])
        if not ok:
            raise RuntimeError(f"crop 编码失败（imencode 返回 False）：{out}")
        with open(out, "wb") as fp:
            fp.write(buf.tobytes())
        if not os.path.isfile(out) or os.path.getsize(out) == 0:
            raise RuntimeError(f"crop 写盘校验失败（文件不存在或 0 字节）：{out}")

    return cr_dir, n_face / max(1, len(files))


# ---------------- SyncNet 评估（自实现，等价 LatentSync eval/syncnet/syncnet_eval.py） ----------------
_NET = None


def _syncnet(device):
    global _NET
    if _NET is None:
        import torch
        from eval.syncnet.syncnet import S

        net = S(num_layers_in_fc_layers=1024).to(device)
        ckpt = os.path.join(LATENTSYNC, "checkpoints", "auxiliary", "syncnet_v2.model")
        if not os.path.exists(ckpt):
            raise RuntimeError(f"缺 SyncNet 权重: {ckpt}")
        state = torch.load(ckpt, map_location=device, weights_only=True)
        net.load_state_dict(state)
        net.eval()
        _NET = net
    return _NET


def _calc_pdist(feat1, feat2, vshift=15):
    import torch

    win = vshift * 2 + 1
    feat2p = torch.nn.functional.pad(feat2, (0, 0, vshift, vshift))
    dists = []
    for i in range(len(feat1)):
        dists.append(
            torch.nn.functional.pairwise_distance(
                feat1[[i], :].repeat(win, 1), feat2p[i: i + win, :]
            )
        )
    return dists


def evaluate(cr_dir, video, work, device="cpu", vshift=15, batch=20):
    """等价 SyncNetEval.evaluate，但不做 rmtree；直接复用已裁好的 224×224 帧"""
    import torch
    import python_speech_features
    from scipy.io import wavfile

    flist = sorted(glob.glob(os.path.join(cr_dir, "*.jpg")))
    images = []
    for f in flist:
        img = cv2.imdecode(np.fromfile(f, dtype=np.uint8), cv2.IMREAD_COLOR)
        # ★ 读回也校验：imdecode 拿到 None 时 cv2.resize 会以模糊报错炸掉，这里点真名
        if img is None or img.size == 0:
            raise RuntimeError(f"crop 读回失败（imdecode 为空，上游写盘可能损坏）：{f}")
        images.append(cv2.resize(img, (SIZE, SIZE)))
    # ★ 评分前空栈校验：绝不许拿空 crop 目录进 np.stack（曾炸出
    #   "need at least one array to stack"，真因是上游写盘失败，报错隔两层看不懂）
    if not images:
        raise RuntimeError(f"crop 目录为空（{cr_dir}）：抽帧/写盘/读回任一环节失败都不许静默走进评分")
    im = np.stack(images, axis=3)
    im = np.expand_dims(im, axis=0)
    im = np.transpose(im, (0, 3, 4, 1, 2))
    imtv = torch.from_numpy(im.astype(float)).float()

    wav = fx(os.path.join(work, "audio16k.wav"))
    sh(f'"{fx(FF)}" -loglevel error -y -i "{fx(video)}" -async 1 -ac 1 -vn '
       f'-acodec pcm_s16le -ar 16000 "{wav}"')
    # ★ 中间产物落盘校验：ffmpeg 静默失败（权限/磁盘/路径）时 wavfile.read 会以
    #   "file not found" 之外的模糊形态炸掉，这里当场点名
    if not os.path.isfile(wav) or os.path.getsize(wav) == 0:
        raise RuntimeError(f"音频抽出失败（audio16k.wav 不在位或 0 字节）：{wav}")
    sr, audio = wavfile.read(wav)
    mfcc = zip(*python_speech_features.mfcc(audio, sr))
    mfcc = np.stack([np.array(i) for i in mfcc])
    cc = np.expand_dims(np.expand_dims(mfcc, axis=0), axis=0)
    cct = torch.from_numpy(cc.astype(float)).float()

    min_length = min(len(images), math.floor(len(audio) / 640))
    lastframe = min_length - 5
    net = _syncnet(device)
    im_feat, cc_feat = [], []
    with torch.no_grad():
        for i in range(0, lastframe, batch):
            im_in = torch.cat([imtv[:, :, v: v + 5, :, :] for v in range(i, min(lastframe, i + batch))], 0)
            im_feat.append(net.forward_lip(im_in.to(device)).data.cpu())
            cc_in = torch.cat([cct[:, :, :, v * 4: v * 4 + 20] for v in range(i, min(lastframe, i + batch))], 0)
            cc_feat.append(net.forward_aud(cc_in.to(device)).data.cpu())
    im_feat = torch.cat(im_feat, 0)
    cc_feat = torch.cat(cc_feat, 0)

    dists = _calc_pdist(im_feat, cc_feat, vshift=vshift)
    mean_dists = torch.mean(torch.stack(dists, 1), 1)
    min_dist, minidx = torch.min(mean_dists, 0)
    av_offset = vshift - int(minidx)
    conf = torch.median(mean_dists) - min_dist
    return {
        "offset": float(av_offset),
        "lse_d": float(min_dist),
        "lse_c": float(conf),
    }


def score(video, work, device="cpu", vshift=15, batch=20):
    cr_dir, face_rate = crop_face_frames(video, work)
    r = evaluate(cr_dir, video, work, device=device, vshift=vshift, batch=batch)
    r = {k: round(v, 3) for k, v in r.items()}
    r["face_rate"] = round(face_rate, 3)
    return r


def judge(r):
    ok_face = r["face_rate"] >= TH_FACE_MIN
    ok_off = abs(r["offset"]) <= TH_OFFSET_MAX
    r["pass"] = bool(ok_face and ok_off)
    if not r["pass"]:
        why = []
        if not ok_face:
            why.append(f"检出人脸帧占比 {r['face_rate']:.2f} < {TH_FACE_MIN}")
        if not ok_off:
            d = int(round(r["offset"]))
            # offset 正 = 音频领先（画面落后）→ 画面需前移；负则反之
            why.append(
                f"offset {d:+d} 帧超 ±{TH_OFFSET_MAX}"
                f"（画面需{'前' if d > 0 else '后'}移 {abs(d)} 帧）"
            )
        r["reason"] = "；".join(why)
    return r


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", help="单个视频路径")
    ap.add_argument("--shots", help="逗号分隔镜头名，配合 --dir")
    ap.add_argument("--dir", default=_proj_mod().PROJ.as_posix() + r"/成片/E1")
    ap.add_argument("--suffix", default="_红果规格.mp4")
    ap.add_argument("--json", help="结果写入 JSON")
    ap.add_argument("--device", default="cpu", help="cpu（默认，不抢出片 GPU）或 cuda")
    ap.add_argument("--vshift", type=int, default=15)
    ap.add_argument("--batch", type=int, default=20)
    ap.add_argument("--work", default=_proj_mod().LATENTSYNC_ROOT.as_posix() + r"/_gate_tmp")
    a = ap.parse_args()

    targets = []
    if a.video:
        targets.append((Path(a.video).stem, a.video))
    if a.shots:
        for s in a.shots.split(","):
            s = s.strip()
            if s:
                targets.append((s, str(Path(a.dir) / f"{s}{a.suffix}")))
    if not targets:
        ap.error("需要 --video 或 --shots")

    os.makedirs(a.work, exist_ok=True)
    results = []
    print(f"■ ffmpeg: {FF}")
    print(f"■ 门禁判据：|offset| ≤ {TH_OFFSET_MAX} 帧，人脸帧 ≥ {TH_FACE_MIN}"
          f"（LSE-C/D 仅记录 —— 本套权重下无判别力，见文件头注释）")
    stamp = time.strftime("%H%M%S")
    for name, path in targets:
        if not os.path.exists(path):
            print(f"  ✗ {name}  文件不存在: {path}")
            results.append({"shot": name, "path": path, "pass": False, "reason": "文件不存在"})
            continue
        try:
            # 每次用唯一子目录，绝不删除（绕开沙箱批量删除保护）
            r = score(path, os.path.join(a.work, f"{name}_{stamp}"),
                      device=a.device, vshift=a.vshift, batch=a.batch)
            r["shot"] = name
            r["path"] = path
            judge(r)
            flag = "✓ PASS" if r["pass"] else "✗ FAIL"
            note = "" if r["pass"] else f"   ← {r.get('reason','')}"
            print(f"  {flag}  {name:8s}  offset={r['offset']:+5.1f}帧  "
                  f"(LSE-C={r['lse_c']:6.3f}  LSE-D={r['lse_d']:6.3f})  "
                  f"脸帧={r['face_rate']:.2f}{note}")
        except Exception as e:
            print(f"  ✗ {name}  评分失败: {type(e).__name__}: {e}")
            r = {"shot": name, "path": path, "pass": False, "reason": f"评分失败 {e}"}
        results.append(r)

    if a.json:
        Path(a.json).parent.mkdir(parents=True, exist_ok=True)
        Path(a.json).write_text(
            json.dumps({"thresholds": {"offset_max_frames": TH_OFFSET_MAX,
                                       "face_rate_min": TH_FACE_MIN},
                        "results": results}, ensure_ascii=False, indent=2),
            encoding="utf-8")
        print(f"\n报告 → {a.json}")

    fails = [r["shot"] for r in results if not r.get("pass")]
    if fails:
        print(f"\n未通过 {len(fails)} 个：{', '.join(fails)}")
        sys.exit(2)
    print("\n全部通过")


if __name__ == "__main__":
    main()
