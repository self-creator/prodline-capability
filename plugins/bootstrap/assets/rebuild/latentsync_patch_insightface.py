# -*- coding: utf-8 -*-
"""insightface 兼容补丁：LatentSync 只需要 FaceAnalysis（人脸检测），
不需要 mask_renderer（人脸遮罩渲染，依赖 albumentations）。

albumentations 2.x 会把 numpy 顶到 2.x 并装冲突的 opencv-python-headless，
连累 torch/decord/mediapipe。故把非必需子模块的导入改为可选。

本脚本幂等，可重复运行。
"""
from pathlib import Path

SP = Path(r"D:\soft\LatentSync\.venv\Lib\site-packages\insightface")

# --- 1) insightface/app/__init__.py：mask_renderer 改可选 ---
p1 = SP / "app" / "__init__.py"
src = p1.read_text(encoding="utf-8")
if "try:" not in src:
    p1.write_text(
        "from .face_analysis import *\n"
        "# 补丁：mask_renderer 依赖 albumentations（会把 numpy 顶到 2.x），\n"
        "# LatentSync 仅需人脸检测，故设为可选导入。\n"
        "try:\n"
        "    from .mask_renderer import *\n"
        "except Exception:\n"
        "    pass\n",
        encoding="utf-8")
    print("已补丁:", p1)
else:
    print("已是最新:", p1)

# --- 2) insightface/__init__.py：data / thirdparty 改可选 ---
p2 = SP / "__init__.py"
src = p2.read_text(encoding="utf-8")
if "可选" not in src:
    src = src.replace(
        "from . import model_zoo\nfrom . import utils\nfrom . import app\nfrom . import data\nfrom . import thirdparty\n",
        "from . import model_zoo\n"
        "from . import utils\n"
        "from . import app\n"
        "# 补丁：data / thirdparty 非人脸检测必需（data 依赖 skimage/albumentations，\n"
        "# thirdparty 含 3D 网格 Cython 扩展），设为可选以免拖垮环境。\n"
        "try:\n"
        "    from . import data\n"
        "except Exception:\n"
        "    pass\n"
        "try:\n"
        "    from . import thirdparty\n"
        "except Exception:\n"
        "    pass\n")
    p2.write_text(src, encoding="utf-8")
    print("已补丁:", p2)
else:
    print("已是最新:", p2)

print("\n--- 校验 ---")
import subprocess
r = subprocess.run([r"D:\soft\LatentSync\.venv\Scripts\python.exe", "-c",
                    "from insightface.app import FaceAnalysis; print('OK  FaceAnalysis 可导入')"],
                   capture_output=True, text=True, encoding="utf-8", errors="replace")
print(r.stdout.strip() or r.stderr.strip()[-600:])
