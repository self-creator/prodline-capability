#!/usr/bin/env bash
# VSR（video-subtitle-remover）独立环境：擦除 AI 幻觉乱码文字
# 设计要点：
#   1) 独立 venv，绝不装进 ComfyUI 环境（paddle 会与它的 torch/numpy 冲突）
#   2) **全 CPU 栈**（paddlepaddle CPU + torch CPU）——LAMA 是小模型，CPU 可接受，
#      换来的是「不占 GPU」→ 可与 H3 出片队列并行运行
#   3) 跳过 GUI 依赖（pyside6 / je-showinfilemanager），只用后端
set -u
UV="${PRODLINE_UV:-uv}"                       # 本机托管 uv；装到别处时用 which uv
PY311="${PRODLINE_SOFT:-/d/soft}/python311/python.exe"
VENV="${PRODLINE_SOFT:-/d/soft}/vsr/.venv"
IDX="https://pypi.tuna.tsinghua.edu.cn/simple"
ts(){ date +"%H:%M:%S"; }

echo "[$(ts)] ==== VSR 独立环境 ===="
"$UV" venv "$VENV" --python "$PY311" 2>&1 | tail -3
VPY="$VENV/Scripts/python.exe"
"$VPY" -V 2>&1

echo "[$(ts)] [1/3] torch / torchvision（CPU 版，走 tuna）"
"$UV" pip install --python "$VPY" torch torchvision --index-url "$IDX" 2>&1 | tail -4

echo "[$(ts)] [2/3] 后端依赖（跳过 GUI）"
"$UV" pip install --python "$VPY" \
  filesplit "opencv-python==4.11.0.86" scikit-image tqdm "numpy==2.2.5" "av==17.0.0" \
  einops matplotlib Pillow scipy requests darkdetect \
  --index-url "$IDX" 2>&1 | tail -4

echo "[$(ts)] [3/3] paddlepaddle(CPU) + paddleocr"
"$UV" pip install --python "$VPY" paddlepaddle "paddleocr==3.4.0" --index-url "$IDX" 2>&1 | tail -4

echo "[$(ts)] ==== 校验 ===="
"$VPY" -c "
import importlib
for m in ['torch','cv2','paddle','paddleocr','av','skimage','einops','scipy']:
    try:
        x=importlib.import_module(m); print(f'  OK  {m:12s}', getattr(x,'__version__',''))
    except Exception as e: print(f'  --  {m:12s} {type(e).__name__}')
" 2>&1 | tail -10
echo "[$(ts)] ==== 结束 ===="
