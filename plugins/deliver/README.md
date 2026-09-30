# 交付与合规标识

把一条成片变成可发布的交付包：封面候选、发布物料模板、交付清单，以及 AI 生成内容标识。

## 元数据

- 插件名：`deliver`
- 产线阶段：70
- 依赖插件：无
- 依赖服务：paths, logging, cli
- 状态：active

## 命令

- `capability.py run deliver -- <参数>` — 生成交付包（例：run deliver -- --film 成片/E1/E1_字幕预览.mp4 --ep 1）（`deliver.py`）
- `capability.py run ai-label -- <参数>` — 生成/校验 AI 生成内容标识（`ai_label.py`）

## 文件

- `deliver.py`
- `ai_label.py`

## 文档

- `docs/AI生成内容标识方案.md`

## 要点与坑

**刻意不做**的事（守红线）：不自动"定稿"标题（标题是点击率的命门，脚本只给骨架，
最终由人拍板）；不碰剧集备案/资质申报（属人工办理项，只列进清单打勾，不做任何自动判定）。

AI 内容标识是**强制项**，不是可选项。
