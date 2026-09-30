# -*- coding: utf-8 -*-
"""唇音同步硬指标：MAR（唇部纵横比，insightface 2d106 关键点）vs 音频包络。

关键对照组
  ★ 原片 vs 原片自带音频 —— H3 是音视频联合生成，其唇形本就同步于自带语音，
    故这是"已知同步正确"的参照，可测出本指标的固有偏置（唇动领先声波的生理量）。
  在此偏置之下，v2 的滞后若与之一致 -> 属正常；若显著更大 -> 才算真错位。

用法: _lip_metric.py            # 跑全部用例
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
import subprocess, sys
from pathlib import Path
import numpy as np
import cv2

sys.path.insert(0, _proj_mod().LATENTSYNC_ROOT.as_posix())
from insightface.app import FaceAnalysis  # noqa: E402

E1 = Path(_proj_mod().PROJ.as_posix() + r"/成片/E1")
PROBE = E1 / "_lipsync_probe"
AUD = Path(_proj_mod().PROJ.as_posix() + r"/配音/E1_gptsovits")
DIAG = PROBE / "_diag"
FF = _proj_mod().SOFT.as_posix() + r"/ffmpeg/ffmpeg"
MOUTH = list(range(52, 72))          # insightface 2d106 唇部点

# (标签, 视频, 音频: "emb"=自带 / Path)
CASES = [
    ("T1 官方demo",        PROBE / "T1_官方demo1(真人正面).mp4", "emb"),
    ("1-2b 原片(自带音)",  E1 / "1-2b_红果规格.mp4",            "emb"),
    ("1-4A 原片(自带音)",  E1 / "1-4A_红果规格.mp4",            "emb"),
    ("1-6b 原片(自带音)",  E1 / "1-6b_红果规格.mp4",            "emb"),
    ("1-9b 原片(自带音)",  E1 / "1-9b_红果规格.mp4",            "emb"),
    ("1-2b v2(自带音)",    PROBE / "1-2b_口型_gs1.5_v2.mp4",    "emb"),
    ("1-4A v2(自带音)",    PROBE / "1-4A_口型_gs1.5_v2.mp4",    "emb"),
    ("1-6b v2(自带音)",    PROBE / "1-6b_口型_gs1.5_v2.mp4",    "emb"),
    ("1-9b v2(自带音)",    PROBE / "1-9b_口型_gs1.5_v2.mp4",    "emb"),
    ("1-2b v2(vs台词)",    PROBE / "1-2b_口型_gs1.5_v2.mp4",    AUD / "seg_02.wav"),
    ("1-4A v2(vs台词)",    PROBE / "1-4A_口型_gs1.5_v2.mp4",    AUD / "seg_03.wav"),
    ("1-6b v2(vs台词)",    PROBE / "1-6b_口型_gs1.5_v2.mp4",    AUD / "seg_05.wav"),
    ("1-9b v2(vs台词)",    PROBE / "1-9b_口型_gs1.5_v2.mp4",    AUD / "seg_08.wav"),
]

app = FaceAnalysis(allowed_modules=["detection", "landmark_2d_106"],
                   root=_proj_mod().LATENTSYNC_ROOT.as_posix() + r"/checkpoints/auxiliary",
                   providers=["CPUExecutionProvider"])
app.prepare(ctx_id=-1, det_size=(512, 512))


def wav_from(video, out):
    if out.exists():
        out.unlink()
    subprocess.run([FF, "-y", "-hide_banner", "-loglevel", "error", "-i", str(video),
                    "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(out)], check=True)
    import wave
    with wave.open(str(out), "rb") as w:
        sr = w.getframerate(); n = w.getnframes()
        raw = w.readframes(n)
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0, sr


def read_audio(path, out):
    import wave
    with wave.open(str(path), "rb") as w:
        sr, ch, sw = w.getframerate(), w.getnchannels(), w.getsampwidth()
        raw = w.readframes(w.getnframes())
    a = np.frombuffer(raw, dtype={1: np.uint8, 2: np.int16, 4: np.int32}[sw]).astype(np.float32)
    if sw == 1:
        a = (a - 128.0) / 128.0
    else:
        a = a / (2 ** (8 * sw - 1))
    if ch > 1:
        a = a.reshape(-1, ch).mean(axis=1)
    return a, sr


def rms_env(a, sr, fps):
    hop = max(1, int(round(sr / fps)))
    n = len(a) // hop
    return np.array([float(np.sqrt((a[i * hop:(i + 1) * hop] ** 2).mean())) for i in range(n)])


def mar_series(frames):
    out, boxes, scores = [], [], []
    for f in frames:
        faces = app.get(f)
        if not faces:
            out.append(np.nan); boxes.append(0); scores.append(0.0); continue
        face = max(faces, key=lambda x: (x.bbox[2] - x.bbox[0]) * (x.bbox[3] - x.bbox[1]))
        lmk = face.landmark_2d_106
        m = lmk[MOUTH]
        w = float(m[:, 0].max() - m[:, 0].min())
        h = float(m[:, 1].max() - m[:, 1].min())
        out.append(h / max(w, 1e-6))
        boxes.append(int(face.bbox[2] - face.bbox[0]))
        scores.append(float(face.det_score))
    return np.array(out), np.array(boxes), np.array(scores)


def fill_nan(x):
    n = len(x); i = 0
    while i < n:
        if np.isnan(x[i]):
            j = i
            while j < n and np.isnan(x[j]):
                j += 1
            lo = x[i - 1] if i > 0 else (x[j] if j < n else 0.0)
            hi = x[j] if j < n else lo
            x[i:j] = np.linspace(lo, hi, j - i)
            i = j
        else:
            i += 1
    return x


def medfilt3(x):
    y = x.copy()
    for i in range(1, len(x) - 1):
        y[i] = np.median(x[i - 1:i + 2])
    return y


def zs(x):
    return (x - x.mean()) / (x.std() + 1e-9)


def cc(op, env, w=12):
    n = min(len(op), len(env))
    a, b = zs(op[:n]), zs(env[:n])
    r = {}
    for k in range(-w, w + 1):
        x, y = (a[k:n], b[:n - k]) if k >= 0 else (a[:n + k], b[-k:n])
        if len(x) > 10:
            r[k] = float((x * y).mean())
    return r


TMP = DIAG / "_aud"
TMP.mkdir(parents=True, exist_ok=True)
print(f"{'用例':<20} {'帧':>4} {'fps':>4} {'漏检':>4} {'MAR均':>6} {'MAR极差':>7} "
      f"{'r0':>7} {'最佳lag':>7} {'峰r':>7}  top2")
results = {}
for name, video, aud in CASES:
    if not video.exists():
        print(f"{name:<20} 缺文件"); continue
    if aud == "emb":
        a, sr = wav_from(video, TMP / f"{video.stem}.wav")
    else:
        a, sr = read_audio(aud, None)
    cap = cv2.VideoCapture(str(video))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    frames = []
    while True:
        ok, f = cap.read()
        if not ok:
            break
        frames.append(f)
    cap.release()
    mar, boxes, sc = mar_series(frames)
    miss = int(np.isnan(mar).sum())
    mar = medfilt3(fill_nan(mar))
    env = rms_env(a, sr, fps)
    n = min(len(mar), len(env))
    mar2, env2 = mar[:n], env[:n]
    r = cc(mar2, env2)
    top = sorted(r.items(), key=lambda x: -x[1])[:2]
    k, v = top[0]
    r0 = float((zs(mar2) * zs(env2)).mean())
    results[name] = (k, v, r0)
    print(f"{name:<20} {len(frames):>4} {fps:>4.0f} {miss:>4} {mar2.mean():>6.3f} "
          f"{mar2.max()-mar2.min():>7.3f} {r0:>+7.3f} {k:>+7d} {v:>+7.3f}  "
          + "  ".join(f"{kk:+d}:{vv:+.3f}" for kk, vv in top))
