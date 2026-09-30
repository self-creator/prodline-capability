# UAT 验收复检

交付物的三方矩阵复检：受众 / 创作者 / 平台合规 × 混元·DeepSeek·GLM 三家交叉。

## 元数据

- 插件名：`uat-review`
- 产线阶段：80
- 依赖插件：无
- 依赖服务：paths, logging, cli
- 状态：active

## 命令

- `capability.py run uat -- <参数>` — 跑 UAT 复检（须先过 SIT，未过不得放行）（`uat_review.py`）

## 文件

- `uat_review.py`

## 要点与坑

**硬门槛：SIT 未过不进 UAT**（成片类 UAT 必须带 `--sit-gate`，未过 exit 3）。

只有**三家交叉**才算数：一致 → 过；2:1 → 多数派；家数不足或不完整 → **不得放行并披露**。
"没跑的那家"必须写明原因。**禁止静默跳过、禁止伪造交叉结论。**
