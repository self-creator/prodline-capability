#!/bin/bash
# V4.1 模型下载（modelscope CLI，断点续传）
cd /d/soft/ComfyUI
MS=./venv/Scripts/modelscope.exe
M=models
TMP=/tmp/ms_dl

dl() { # $1=repo $2=include-path
  $MS download --model "$1" --include "$2" --local_dir $TMP 2>&1 | tail -1
  echo "-- done: $2"
}

echo "== [1/8] Qwen-Image 主模型 20.4GB"
dl "Comfy-Org/Qwen-Image_ComfyUI" "split_files/diffusion_models/qwen_image_fp8_e4m3fn.safetensors"
echo "== [2/8] Qwen2.5-VL 文本编码器 9.4GB"
dl "Comfy-Org/Qwen-Image_ComfyUI" "split_files/text_encoders/qwen_2.5_vl_7b_fp8_scaled.safetensors"
echo "== [3/8] Qwen VAE 0.3GB"
dl "Comfy-Org/Qwen-Image_ComfyUI" "split_files/vae/qwen_image_vae.safetensors"
echo "== [4/8] Lightning LoRA 0.85GB"
dl "lightx2v/Qwen-Image-Lightning" "Qwen-Image-Lightning-8steps-V1.1-bf16.safetensors"
echo "== [5/8] Wan2.2 I2V high 14.3GB"
dl "Comfy-Org/Wan_2.2_ComfyUI_Repackaged" "split_files/diffusion_models/wan2.2_i2v_high_noise_14B_fp8_scaled.safetensors"
echo "== [6/8] Wan2.2 I2V low 14.3GB"
dl "Comfy-Org/Wan_2.2_ComfyUI_Repackaged" "split_files/diffusion_models/wan2.2_i2v_low_noise_14B_fp8_scaled.safetensors"
echo "== [7/8] umt5 文本编码器 6.7GB"
dl "Comfy-Org/Wan_2.1_ComfyUI_repackaged" "split_files/text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors"
echo "== [8/8] wan VAE 0.3GB"
dl "Comfy-Org/Wan_2.1_ComfyUI_repackaged" "split_files/vae/wan_2.1_vae.safetensors"

# 归位到 ComfyUI models 目录（folder-file 结构：tmp/<路径>/<文件名>/<文件>）
find $TMP -name "*.safetensors" -size +10M | while read f; do
  n=$(basename "$f")
  case "$n" in
    qwen_image_fp8*|wan2.2_i2v*) d=$M/diffusion_models ;;
    qwen_2.5_vl*|umt5*) d=$M/text_encoders ;;
    qwen_image_vae*|wan_2.1_vae*) d=$M/vae ;;
    *Lightning*|*lightx2v*) d=$M/loras ;;
    *) d="" ;;
  esac
  if [ -n "$d" ]; then cp -n "$f" "$d/$n" && echo "PLACED $n -> $d"; fi
done
echo "ALL DONE"
