# -*- coding: utf-8 -*-
"""LatentSync 环境自检：依赖可导入 + 权重齐全 + CUDA 可用。

在 D:\\soft\\LatentSync 目录下运行：
  .venv/Scripts/python.exe _check_env.py
"""
import importlib
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
os.chdir(ROOT)

MODS = [
    ("torch", "torch"), ("torchvision", "torchvision"), ("diffusers", "diffusers"),
    ("transformers", "transformers"), ("decord", "decord"), ("accelerate", "accelerate"),
    ("einops", "einops"), ("omegaconf", "omegaconf"), ("cv2", "opencv-python"),
    ("mediapipe", "mediapipe"), ("librosa", "librosa"), ("scenedetect", "scenedetect"),
    ("ffmpeg", "ffmpeg-python"), ("imageio", "imageio"), ("lpips", "lpips"),
    ("face_alignment", "face-alignment"), ("gradio", "gradio"),
    ("huggingface_hub", "huggingface-hub"), ("numpy", "numpy"),
    ("kornia", "kornia"), ("insightface", "insightface"),
    ("onnxruntime", "onnxruntime-gpu"), ("DeepCache", "DeepCache"),
]

FILES = [
    "checkpoints/latentsync_unet.pt",
    "checkpoints/whisper/tiny.pt",
    "checkpoints/sd-vae-ft-mse/config.json",
    "checkpoints/sd-vae-ft-mse/diffusion_pytorch_model.safetensors",
    "checkpoints/auxiliary/models/buffalo_l/det_10g.onnx",
    "checkpoints/auxiliary/models/buffalo_l/2d106det.onnx",
    "configs/scheduler_config.json",
    "latentsync/utils/mask.png",
]

bad_m, bad_f = [], []
print("== 依赖 ==")
for mod, pkg in MODS:
    try:
        m = importlib.import_module(mod)
        v = getattr(m, "__version__", "")
        print(f"  OK   {pkg:20s} {v}")
    except Exception as e:
        bad_m.append((pkg, repr(e)[:110]))
        print(f"  FAIL {pkg:20s} {repr(e)[:110]}")

print("== 权重/配置 ==")
for f in FILES:
    p = ROOT / f
    if p.exists():
        sz = p.stat().st_size
        print(f"  OK   {f}  ({sz/1048576:.1f} MB)")
    else:
        bad_f.append(f)
        print(f"  MISS {f}")

print("== CUDA ==")
# 注意：torch.cuda.is_available() 会初始化 CUDA 上下文（约 200-400MB 显存）。
# H3 等任务正在跑、显存吃紧时不要执行——加 --cuda 才检测。
if "--cuda" in sys.argv:
    try:
        import torch
        print(f"  cuda available = {torch.cuda.is_available()}")
        if torch.cuda.is_available():
            print(f"  device = {torch.cuda.get_device_name(0)}")
            free, total = torch.cuda.mem_get_info()
            print(f"  vram free = {free/1048576:.0f} MiB / {total/1048576:.0f} MiB")
    except Exception as e:
        print(f"  FAIL {e!r}")
else:
    print("  (已跳过：加 --cuda 才检测，避免在有任务占用显存时初始化 CUDA 上下文)")

print("== ffmpeg ==")
import shutil
print("  ffmpeg =", shutil.which("ffmpeg") or "(不在 PATH，需注入 PATH)")

print("\n结论：", "全部就绪 ✅" if not bad_m and not bad_f
      else f"缺 {len(bad_m)} 个依赖 / {len(bad_f)} 个文件 ❌")
if bad_m:
    print("  缺依赖：", ", ".join(p for p, _ in bad_m))
if bad_f:
    print("  缺文件：", ", ".join(bad_f))
sys.exit(0 if not bad_m and not bad_f else 1)
