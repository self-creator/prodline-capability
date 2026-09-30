# 幻觉文字擦除

用 CPU 版 video-subtitle-remover（PP-OCRv5 检测 + big-lama 修复）擦掉 AI 生成画面里的幻觉乱码文字。

## 元数据

- 插件名：`erase-text`
- 产线阶段：50
- 依赖插件：无
- 依赖服务：paths, logging, cli
- 状态：active

## 命令

- `capability.py run erase -- <参数>` — 擦字（例：run erase -- --video in.mp4 --out out.mp4 --detect-only）（`erase_text.py`）

## 文件

- `erase_text.py`

## 要点与坑

**全 CPU**，不占 GPU，可与出片队列并行（57min GPU → ≈4min CPU）。

⚠ 处置顺序不能倒：**先补判据，再谈擦除**。`1-7b` 门头春联、`1-8b` 车牌都是 AI 幻觉伪字，
而 L5 报"超阈帧 0"= **漏检** —— 根因是**判据类型**对"大块软边伪字"结构性失效，
不是位置没覆盖到。**"位置覆盖到了" ≠ "这类缺陷检得到"**；没检出的东西同样擦不到。
