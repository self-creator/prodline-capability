# -*- coding: utf-8 -*-
"""单镜唇音同步检查器（insightface MAR 口径）。
用法: _lip_check.py <视频> [参考wav|emb] [输出png名]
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
import subprocess, sys, wave
from pathlib import Path
import numpy as np
import cv2

sys.path.insert(0, _proj_mod().LATENTSYNC_ROOT.as_posix())
from insightface.app import FaceAnalysis  # noqa: E402

PROBE = Path(_proj_mod().PROJ.as_posix() + r"/成片/E1/_lipsync_probe")
DIAG = PROBE / "_diag"
FF = _proj_mod().SOFT.as_posix() + r"/ffmpeg/ffmpeg"
MOUTH = list(range(52, 72))
W, HGT = 1340, 130

_app = None


def app():
    global _app
    if _app is None:
        _app = FaceAnalysis(allowed_modules=["detection", "landmark_2d_106"],
                            root=_proj_mod().LATENTSYNC_ROOT.as_posix() + r"/checkpoints/auxiliary",
                            providers=["CPUExecutionProvider"])
        _app.prepare(ctx_id=-1, det_size=(512, 512))
    return _app


def wav_of(video, aud, out):
    if aud == "emb":
        subprocess.run([FF, "-y", "-hide_banner", "-loglevel", "error", "-i", str(video),
                        "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(out)], check=True)
        with wave.open(str(out), "rb") as w:
            sr = w.getframerate(); raw = w.readframes(w.getnframes())
        return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0, sr
    with wave.open(str(aud), "rb") as w:
        sr, ch, sw = w.getframerate(), w.getnchannels(), w.getsampwidth()
        raw = w.readframes(w.getnframes())
    a = np.frombuffer(raw, dtype={1: np.uint8, 2: np.int16, 4: np.int32}[sw]).astype(np.float32)
    a = (a - 128.0) / 128.0 if sw == 1 else a / (2 ** (8 * sw - 1))
    if ch > 1:
        a = a.reshape(-1, ch).mean(axis=1)
    return a, sr


def rms_env(a, sr, fps):
    hop = max(1, int(round(sr / fps)))
    n = len(a) // hop
    return np.array([float(np.sqrt((a[i * hop:(i + 1) * hop] ** 2).mean())) for i in range(n)])


def zs(x):
    return (x - x.mean()) / (x.std() + 1e-9)


def analyze(video, aud="emb"):
    DIAG.mkdir(parents=True, exist_ok=True)
    a, sr = wav_of(video, aud, DIAG / f"_lc_{Path(video).stem}.wav")
    cap = cv2.VideoCapture(str(video))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    mar, miss = [], 0
    while True:
        ok, f = cap.read()
        if not ok:
            break
        fs = app().get(f)
        if fs:
            fc = max(fs, key=lambda z: (z.bbox[2] - z.bbox[0]) * (z.bbox[3] - z.bbox[1]))
            m = fc.landmark_2d_106[MOUTH]
            mar.append(float((m[:, 1].max() - m[:, 1].min()) /
                             max(m[:, 0].max() - m[:, 0].min(), 1e-6)))
        else:
            mar.append(np.nan); miss += 1
    cap.release()
    mar = np.array(mar)
    okm = ~np.isnan(mar)
    if okm.sum() < 5:
        return None
    mar = np.interp(np.arange(len(mar)), np.where(okm)[0], mar[okm])
    env = rms_env(a, sr, fps)
    n = min(len(mar), len(env))
    mar, env = mar[:n], env[:n]
    r0 = float((zs(mar) * zs(env)).mean())
    cc = {}
    for k in range(-15, 16):
        x, y = (mar[k:n], env[:n - k]) if k >= 0 else (mar[:n + k], env[-k:n])
        if len(x) > 10:
            cc[k] = float((zs(x) * zs(y)).mean())
    ks = max(cc, key=cc.get)
    return dict(n=n, fps=fps, miss=miss, r0=r0, lag=ks, peak=cc[ks],
                cc=cc, mar=mar, env=env, marmin=float(mar.min()), marmax=float(mar.max()))


def curve_body(res):
    mar, env = res["mar"], res["env"]
    marz = zs(mar); marz = (marz - marz.min()) / (marz.max() - marz.min() + 1e-9)
    envz = zs(env); envz = (envz - envz.min()) / (envz.max() - envz.min() + 1e-9)
    img = np.full((HGT * 2 + 50, W, 3), 255, np.uint8)
    cv2.putText(img, f"r0={res['r0']:+.2f}  bestlag={res['lag']:+d}f({res['lag']/res['fps']:+.2f}s)  "
                     f"peak={res['peak']:+.2f}  MAR {res['marmin']:.3f}~{res['marmax']:.3f}",
                (6, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0), 2)
    cv2.putText(img, "红=台词声波  蓝=唇部开口MAR", (6, 44),
                cv2.FONT_HERSHEY_SIMPLEX, 0.5, (90, 90, 90), 1)
    for i in range(W):
        s = int(i * len(envz) / W); e = max(s + 1, int((i + 1) * len(envz) / W))
        hh = int(envz[s:e].max() * HGT)
        cv2.line(img, (i, 50 + HGT), (i, 50 + HGT - hh), (0, 0, 220), 1)
    pts = [(int(i * W / len(marz)), int(50 + HGT + 20 + HGT - marz[i] * HGT)) for i in range(len(marz))]
    cv2.polylines(img, [np.array(pts, np.int32)], False, (200, 60, 0), 2)
    return img


if __name__ == "__main__":
    vp = Path(sys.argv[1])
    au = sys.argv[2] if len(sys.argv) > 2 else "emb"
    if au != "emb" and not Path(au).is_absolute():
        au = Path(_proj_mod().PROJ.as_posix() + r"/配音/E1_gptsovits") / au
    tag = sys.argv[3] if len(sys.argv) > 3 else vp.stem
    r = analyze(vp, str(au))
    if r is None:
        print(f"{tag}: 人脸不足，无法评估")
        sys.exit(1)
    print(f"{tag}: n={r['n']} fps={r['fps']:.0f} 漏检={r['miss']} "
          f"r0={r['r0']:+.3f} bestlag={r['lag']:+d}f({r['lag']/r['fps']:+.2f}s) "
          f"peak={r['peak']:+.3f} MAR {r['marmin']:.3f}~{r['marmax']:.3f}")
    top = sorted(r["cc"].items(), key=lambda x: -x[1])[:4]
    print("   top: " + "  ".join(f"{k:+d}:{v:+.3f}" for k, v in top))
    out = DIAG / f"CHK_{tag}.png"
    cv2.imencode(".png", curve_body(r))[1].tofile(str(out))
    print(f"   -> {out}")
