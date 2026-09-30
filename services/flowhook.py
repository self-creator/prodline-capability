# -*- coding: utf-8 -*-
"""flowhook —— 产出方脚本「做完了 → 立即验证」的统一入口。

⚠ **准入理由**（`services/` 的标准是："两个以上插件需要**同一份**语义"）：
    至少两个**不同插件**要在收尾处通知工作流引擎 ——
      · `assemble`（装配完成 → 阶段 7：整片与交付物料）
      · `queue-runner`（队列跑完 → 阶段 6：出片与画面一致性）
    若各写一份"定位 flow.py + 动态加载 + 调用"，就是同一语义的两处实现。

⚠ **弱耦合是刻意的**：产出方**不 import** 工作流插件的任何东西，只在运行时按路径找到它。
    于是：① 关掉 `pipeline-flow` 插件 → 产出方照常工作（找不到就打印一行跳过）；
          ② 换一个工作流实现 → 产出方一行都不用改。

⚠ **绝不改变调用方的退出码**：产出方可能是刚烧了几十分钟 GPU 的装配 / 长跑队列，
    不能被一个验证钩子的异常搞成"失败"。故这里兜住一切异常。
"""
from __future__ import annotations

import importlib.util
from pathlib import Path


def _capability_root() -> Path | None:
    for p in Path(__file__).resolve().parents:
        if (p / "proj.py").exists():
            return p
    return None


def _record_missing(reason: str, stage: str, ep: int, target: str) -> None:
    """把"**这次验证没能执行**"写进事件日志。

    ⭐⭐ 这条修的是一个**我自己造出来的 fail-open**（2026-10-01 V2 三模型复检一致指出）：
      旧版"找不到工作流插件就打印一行、静默跳过" —— 看起来是**弱耦合**，实际是
      **闸门可被静默关掉**：插件一旦缺失/被禁用，钩子与总闸**同时消失**，
      而无验证的产物**照样直达人前**。"弱耦合"和"可静默失效"是两回事。

      修法：**跳过就必须留痕**。这里只用 `eventfile`（纯标准库，不依赖那个插件），
      于是**即使插件整个不在**，事件日志里也会留下"这里本该验证"的证据；
      `capability.py doctor` 会把它报成问题 ⇒ **静默消失变成显式可见**。
    """
    try:
        root = _capability_root()
        if root is None:
            print(f"  ⚠⚠ 找不到能力仓库根 → 「完成即验证」**未执行**：{reason}")
            return
        import sys
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
        from services import eventfile
        import proj as _p
        eventfile.append(_p.WORKSPACE / "_events" / "events.jsonl", {
            "ts": eventfile.now(), "event": "flow.verify_missing",
            "stage": str(stage), "ep": int(ep), "target": target, "reason": reason})
    except Exception as exc:                       # noqa: BLE001
        print(f"  ⚠⚠ 「完成即验证」未执行，且留痕也失败：{reason} / {exc}")


def notify(stage: str, ep: int = 1, *, target: str = "", note: str = "") -> dict | None:
    """通知工作流引擎：「阶段 `stage` 的产物已完成」，并**立即跑本阶段验证**。

    返回验证结论 dict（含 status）；未挂载工作流引擎或出错时返回 None
    —— **但一定会在事件日志里留下"未执行"的证据**（见 `_record_missing`）。
    """
    root = _capability_root()
    if root is None:
        _record_missing("找不到能力仓库根（无 proj.py）", stage, ep, target)
        print("  ⚠⚠ 找不到能力仓库根 → 「完成即验证」未执行（已留痕）")
        return None
    flow_py = root / "plugins" / "pipeline-flow" / "flow.py"
    if not flow_py.exists():
        _record_missing("缺工作流插件 plugins/pipeline-flow/flow.py", stage, ep, target)
        print(f"  ⚠⚠ 工作流引擎不在（缺 {flow_py.name}）→ 「完成即验证」**未执行**（已留痕，"
              f"doctor 会报）。阶段 {stage} 的产物**尚未验证**。")
        return None
    try:
        spec = importlib.util.spec_from_file_location("_flow_hook", flow_py)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)                    # 模块级只有 def/常量，无副作用
        return mod.on_product(stage, int(ep), target=target, note=note)
    except Exception as exc:                            # noqa: BLE001 —— 故意兜住一切
        # 通知失败同样留痕：否则"验证没跑"与"验证跑了但挂了"在日志里长得一样。
        _record_missing(f"调用工作流引擎异常 {type(exc).__name__}: {exc}", stage, ep, target)
        print(f"  ⚠⚠ 工作流通知失败（**不影响本步结果**，但该阶段**未验证**）："
              f"{type(exc).__name__}: {exc}")
        return None
