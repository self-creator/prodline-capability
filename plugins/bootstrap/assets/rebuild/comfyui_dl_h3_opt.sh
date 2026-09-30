#!/bin/bash
# H3 内存优化 + 快编引擎：一次拉齐三个文件（ModelScope CLI，断点续传）
#   1) nvfp4 AWQ 文本编码器 14.61GiB  → models/text_encoders/
#   2) Wan2.2-TI2V-5B 主模型 9.31GiB  → models/diffusion_models/
#   3) Wan2.2 VAE  1.31GiB            → models/vae/
set -u
cd /d/soft/ComfyUI || exit 1
MS=./venv/Scripts/modelscope.exe
TMP=/d/soft/ComfyUI/_ms_dl
mkdir -p "$TMP"
echo "==== $(date '+%Y-%m-%d %H:%M:%S') 开始下载 ===="

dl() { # $1=repo  $2=include路径  $3=目标目录  $4=目标文件名
  echo "---- [$(date '+%H:%M:%S')] 下载 $4 ----"
  "$MS" download --model "$1" --include "$2" --local_dir "$TMP"
  SRC="$TMP/$2"
  if [ -f "$SRC" ]; then
    mv -f "$SRC" "$3/$4"
    printf 'OK  %s  ' "$4"; ls -la "$3/$4" | awk '{printf "%.2f GiB\n", $5/1073741824}'
  else
    echo "!! 未找到产物: $SRC"
  fi
  echo "[$(date '+%H:%M:%S')] 完成 $4"
}

dl "Comfy-Org/MiniMax-H3" \
   "text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors" \
   "/d/soft/ComfyUI/models/text_encoders" \
   "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors"

dl "Comfy-Org/Wan_2.2_ComfyUI_Repackaged" \
   "split_files/diffusion_models/wan2.2_ti2v_5B_fp16.safetensors" \
   "/d/soft/ComfyUI/models/diffusion_models" \
   "wan2.2_ti2v_5B_fp16.safetensors"

dl "Comfy-Org/Wan_2.2_ComfyUI_Repackaged" \
   "split_files/vae/wan2.2_vae.safetensors" \
   "/d/soft/ComfyUI/models/vae" \
   "wan2.2_vae.safetensors"

echo "==== $(date '+%Y-%m-%d %H:%M:%S') 全部完成 ===="
df -h /d | tail -1
