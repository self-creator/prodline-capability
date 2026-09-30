# 串行队列守护

串行跑队列、GPU 不留空档：出片 → 后处理 → 质检 → 不合格换 seed 重出（≤2 轮）→ 下一段。

## 元数据

- 插件名：`queue-runner`
- 产线阶段：20
- 依赖插件：shot-h3, stage-gates, qc-gate
- 依赖服务：paths, logging, cli
- 状态：active

## 命令

- `capability.py run queue -- <参数>` — 跑一个队列 JSON（例：run queue -- --queue <队列>.json）（`run_queue.py`）
- `capability.py run queue-when-idle -- <参数>` — 等 GPU 空闲后再投队列（`_start_queue_when_idle.py`）

## 文件

- `run_queue.py`
- `_start_queue_when_idle.py`

> **一次性哨兵不在本仓库**（"等某个镜号重出落地 → 自动跑某某门禁"那类）。
> 它们绑死具体镜号与扫描带，属项目内容 ⇒ 已归位到项目侧 `<项目根>/产线/_project_scripts/`。
> 通用化的部分（队列本身、GPU 空闲后再投）留在这里。

## 要点与坑

**改本插件的脚本必须重启队列进程才生效**（队列是长驻进程，不会自读脚本）。

三种"检查"必须分清，混用会导致白烧 GPU：
- **前置门禁**（`gate_prompt`）治"输入错误" → 必须**拒绝出片**退回上游改输入，换 seed 无用。
- **质检钩子**（`qc_gate`）治"生成随机性" → 换 seed 重出，**上限 2 轮**后记录待办继续下一段。
- **假活判据**用「进度停滞」（native 30min / segmented 10min 无推进），**不用绝对耗时**。
