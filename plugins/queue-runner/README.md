# 串行队列守护

串行跑队列、GPU 不留空档：出片 → 后处理 → 质检 → 不合格换 seed 重出（≤2 轮）→ 下一段。

## 元数据

- 插件名：`queue-runner`
- 产线阶段：20
- 依赖插件：shot-h3, stage-gates, qc-gate
- 依赖服务：paths, logging, cli
- 状态：active

## 命令

- `capability.py run queue -- <参数>` — 跑一个队列 JSON（例：run queue -- --queue e1_queue8_全量卡通重做.json）（`run_queue.py`）
- `capability.py run queue-when-idle -- <参数>` — 等 GPU 空闲后再投队列（`_start_queue_when_idle.py`）

## 文件

- `run_queue.py`
- `_start_queue_when_idle.py`
- `_watch_pilot.py`
- `_watch_1-4A_appearance.py`

## 要点与坑

**改本插件的脚本必须重启队列进程才生效**（队列是长驻进程，不会自读脚本）。

三种"检查"必须分清，混用会导致白烧 GPU：
- **前置门禁**（`gate_prompt`）治"输入错误" → 必须**拒绝出片**退回上游改输入，换 seed 无用。
- **质检钩子**（`qc_gate`）治"生成随机性" → 换 seed 重出，**上限 2 轮**后记录待办继续下一段。
- **假活判据**用「进度停滞」（native 30min / segmented 10min 无推进），**不用绝对耗时**。
