# 七阶段工作流门禁

第 0–8 关的规则型门禁：题材体检 / 剧本 / 文本结构 / 提示词 / 接缝 / 场景 / 风格台账 / 原创性 / 成片 / 交付校验。

## 元数据

- 插件名：`stage-gates`
- 产线阶段：30
- 依赖插件：无
- 依赖服务：paths, logging, cli
- 状态：active

## 命令

- `capability.py run gate -- <参数>` — 跑七阶段门禁编排（例：run gate -- --ep 1 --from 8a --with-film）（`pipeline_gate.py`）
- `capability.py run gate-style-sheet -- <参数>` — 重算画风基线台账（`_style_sheet.py`）

## 文件

- `pipeline_gate.py`
- `gate_editing.py`
- `gate_prompt.py`
- `gate_text.py`
- `gate_ai_flavor.py`
- `gate_film.py`
- `gate_seam.py`
- `gate_scene.py`
- `gate_refset.py`
- `gate_originality.py`
- `gate_delivery.py`
- `gate_style.py`
- `_style_sheet.py`

> ⚠ `seam_types.json`（接缝类型表）与 `_style_baseline.json`（逐段画风基线台账）
> **已移出本仓库**：前者是项目侧配置（`<项目根>/产线/seam_types.json`），
> 后者是**逐段运行记录**（随项目增长），都在项目侧。
> 门禁按项目根定位并读；**换剧要换 seam_types，不是改代码**。

## 文档

- `docs/七阶段工作流门禁.md`
- `docs/七阶段专家编制.md`
- `docs/七阶段候选录用表.md`
- `docs/创意与来源台账模板.md`
- `docs/创意孵化_候选表模板.md`
- `docs/阶段1_题材体检模板.md`
- `docs/钩子库.md`

## 要点与坑

`gate_editing.py` 是**被最多引用的公共模块**（剧本/分镜解析），改它要连带跑
`gate_text` / `gate_prompt` / `gate_ai_flavor` 的回归。

**声明先行**铁律：`gate_film --script <剧本>` 的静帧声明必须从剧本【静帧】标记**事前推算**，
不能拿实测冻结区间回填 —— 后者是"检测到什么就声明什么"的伪声明，会把真问题洗白。
