# 口型（LatentSync）

给镜头补口型 / 批量补口型 / 口型可用性探查。

## 元数据

- 插件名：`lipsync`
- 产线阶段：45
- 依赖插件：无
- 依赖服务：paths, logging, cli
- 状态：active

## 命令

- `capability.py run lipsync -- <参数>` — 给单个镜头补口型（`lipsync_shot.py`）

## 文件

- `lipsync_shot.py`
- `lipsync_batch.py`
- `lipsync_probe.py`
- `_stageB_lipsync_regen.py`

## 要点与坑

跑在独立的 `D:\soft\LatentSync` venv 里，**与出片环境隔离**，避免动到 H3 的依赖。
