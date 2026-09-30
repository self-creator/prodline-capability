# 出片（MiniMax H3 单镜生成）

本地 H3 竖屏出片：生成 → 生成式超分 x3 → ffmpeg 规整到红果规格（1080x1920 / 30fps / 12Mbps + AAC）。

## 元数据

- 插件名：`shot-h3`
- 产线阶段：10
- 依赖插件：无
- 依赖服务：paths, logging, cli
- 状态：active

## 命令

- `capability.py run shot -- <参数>` — 生成一段（完整链路）；配 --ref-image 走 Ref2VA native 锁角色形态（`h3_shot.py`）

## 文件

- `h3_shot.py`
- `probe_e1.py`

## 要点与坑

红果硬规格：1080x1920 / ≥25fps / ≥5500kbps / 必须带音轨。

- **角色镜必须走 Ref2VA native**（`--ref-image` 传「定妆照 + 角部形态特写」）——这是唯一能锁住
  角色形态的方式；纯 prompt 已证伪（角会漂成"奶白光滑锥角"）。纯空镜/过场走 segmented 17 帧。
- 单段 native 实测 **7000–9000s 且浮动 ±30%** ⇒ **判"假活"只能用"进度停滞"，绝不能用"绝对耗时"**
  （曾用 7200s 绝对超时杀掉正常推进到 82% 的任务，白烧 2h GPU）。
- 超分接口要求 source_path 在 H3 workspace 内，故超分统一用 workspace 内原始产物，项目目录副本仅作归档。
