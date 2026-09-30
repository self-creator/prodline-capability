# 水印检查与去除

画面水印/平台 logo 的自查与去除（红果硬规范：无水印、无黑边、无平台 logo）。

## 元数据

- 插件名：`watermark`
- 产线阶段：35
- 依赖插件：无
- 依赖服务：paths, logging, cli
- 状态：active

## 命令

- `capability.py run wm-check -- <参数>` — 水印自查（`wm_check.py`）
- `capability.py run dewatermark -- <参数>` — 去除水印（`dewatermark.py`）

## 文件

- `wm_check.py`
- `dewatermark.py`

## 要点与坑

红线判定项：成片带平台 logo 直接不合规，属必须拦的一类。
