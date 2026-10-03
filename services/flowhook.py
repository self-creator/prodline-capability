# -*- coding: utf-8 -*-
"""flowhook —— 产出方脚本「做完了 → 立即验证」的统一入口。

⚠ **准入理由**（`services/` 的标准是："两个以上插件需要**同一份**语义"）：
    至少两个**不同插件**要在收尾处通知工作流引擎 ——
      · `assemble`（装配完成 → 阶段 7：整片与交付物料）
      · `queue-runner`（队列跑完 → 阶段 6：出片与画面一致性）
    若各写一份"定位 flow.py + 动态加载 + 调用"，就是同一语义的两处实现。

⚠ **弱耦合是刻意的**：产出方**不 import** 工作流插件的任何东西，只在运行时按路径找到它。
    ⇒ 关掉 `pipeline-flow` 插件，产出方照常工作。
    ⚠⚠ 但**"弱耦合"不等于"可以静默消失"**（2026-10-01 V2 三模型复检一致指出）：
      旧版"找不到插件就打印一行、静默跳过"其实是**闸门可被静默关掉** ——
      插件一旦缺失，钩子与总闸**同时消失**，而无验证的产物**照样直达人前**。

⚠ **绝不改变调用方的退出码**：产出方可能是刚烧了几十分钟 GPU 的装配 / 长跑队列，
    不能被一个验证钩子的异常搞成"失败"。故这里兜住一切异常 —— **但兜住必须留痕**。

────────────────────────────────────────────────────────────────────────
⭐⭐ 证据链的形态（2026-10-01 V3 复检后定型）：**意图先落，再执行**
────────────────────────────────────────────────────────────────────────
V3 三家一致指出旧版仍有一个未闭合的 fail-open：
    "跳过时写一条事件" 这件事**本身也在产出方的控制流里** ——
    若产出方在调用钩子**之前**就异常 / 被杀 / 提前 return，
    那么连"未执行"这条记录都不会有，而**"什么都没有"与"一切正常"不可区分**。

⇒ 修法（DeepSeek / GLM 共同给出的方向）：
    ① 动手之前**先写"待验证"意图**（`flow.verify_intent`，带 `run_id`）；
    ② 执行完再写**结果**（`stage.done` + 结论 / 或 `flow.verify_missing` + 原因）；
    ③ 体检判 **"有意图、无结果"** = 产出方或验证中途死了 → **硬失败**（留宽限期，
       因为验证本身可能要跑很久）。

⚠ 剩余缺口（**已知、如实披露**，不假装闭合）：
    产出方若在**调用本钩子之前**就被杀，则连意图都没有 ——
    这是"同步触发、无常驻 watcher"这个取舍的固有代价（见 `services/events.py` 的取舍说明）。
    可查的证据只有它自己的日志（队列日志 / 装配输出）。
"""
from __future__ import annotations

import importlib.util
import os
import socket
import tempfile
from pathlib import Path

#: 事件名（体检按它配对，别散落字符串）
EV_INTENT = "flow.verify_intent"
EV_MISSING = "flow.verify_missing"

#: 留痕彻底失败时打到 stderr 的**可 grep 标记**（终端/日志采集都能看见）
FAILOPEN_MARK = "[FLOWHOOK-FAILOPEN]"

#: 留痕彻底失败时的**兜底落点**（临时目录）。
#: ⭐ 2026-10-01 V4 复检（GLM）："证据彻底失败仍只打 stdout 标记 ——
#    采集没覆盖那个终端时等效无人看见"。⇒ 除打印外**再落一份**，
#    供 `doctor` 交叉检查（见 `doctor` 的 `failopen_fallback` 项）。
#    ⚠ 不落进能力仓库：那是 git 仓库，运行态写进去会被一次全量暂存带走（本项目踩过）。
FALLBACK_LOG = Path(tempfile.gettempdir()) / "prodline-flowhook-failopen.log"


def _fallback(reason: str, row: dict) -> None:
    """兜底留痕：临时目录里追加一行（**尽力而为**，但不许静默）。

    ⚠ 这里的处理体**不能是 `pass`**：它是证据链的最后一层，静默放弃 =
      又一处"什么都没有，而'什么都没有'与'一切正常'不可区分"。
      （2026-10-01：本仓库的"证据链文件禁止空吞"守卫**当场抓到了这一版的 `pass`**——
        守卫是有效的，这条注释就是它逼出来的。）
    """
    try:
        import json as _json
        import time as _t
        FALLBACK_LOG.parent.mkdir(parents=True, exist_ok=True)
        with FALLBACK_LOG.open("a", encoding="utf-8", errors="replace") as fh:
            fh.write(_t.strftime("%Y-%m-%d %H:%M:%S") + "\t" + reason + "\t"
                     + _json.dumps(row, ensure_ascii=False) + "\n")
    except Exception as exc:            # noqa: BLE001 —— 兜底必须不抛，但要**吵**
        print(f"  ⚠⚠⚠ {FAILOPEN_MARK} **兜底留痕也失败**（{type(exc).__name__}: {exc}）"
              f"→ 本次证据**彻底丢失**；上面 stderr 的那条标记是唯一残留："
              f"{row.get('stage')}/{reason}")


def _capability_root() -> Path | None:
    for p in Path(__file__).resolve().parents:
        if (p / "proj.py").exists():
            return p
    return None


def _workspace() -> Path | None:
    """工作区（项目侧运行态根）。

    优先 `PRODLINE_PROJECT` 环境变量（**不依赖** import `proj`，多一条活路），
    再退回 `proj.WORKSPACE`。
    """
    env = os.environ.get("PRODLINE_PROJECT")
    if env:
        p = Path(env)
        return (p / "产线") if (p / "产线").is_dir() else p
    root = _capability_root()
    if root is None:
        return None
    import sys
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    try:
        import proj as _p
        return Path(_p.WORKSPACE)
    except Exception:                                  # noqa: BLE001
        return None


def write_event(row: dict) -> bool:
    """把一行事件写进事件日志。成功返回 True；失败**打印可 grep 的标记**并返回 False。

    ⚠ 只用 `eventfile`（纯标准库），**不依赖工作流插件** ——
      于是"插件整个不在"时，证据依然写得进去。
    ⚠ 路径也只从 `eventfile.log_path` 取（**不许在这里另算一遍**：
      写入方与读取方各算各的路径 = 证据黑洞）。
    """
    ws = _workspace()
    if ws is None:
        print(f"  ⚠⚠ {FAILOPEN_MARK} 无法确定工作区 → 「完成即验证」**未执行且未留痕**："
              f"{row.get('stage')}/{row.get('reason', '')}")
        _fallback("no-workspace", row)
        return False
    try:
        import sys
        root = _capability_root()
        if root is not None and str(root) not in sys.path:
            sys.path.insert(0, str(root))
        from services import eventfile
        eventfile.append(eventfile.log_path(ws), row)
        return True
    except Exception as exc:                           # noqa: BLE001
        print(f"  ⚠⚠ {FAILOPEN_MARK} 事件留痕写入失败（{type(exc).__name__}: {exc}）→ "
              f"本条「未执行/未完成」**在日志里查不到**：{row.get('stage')}")
        _fallback(f"write-failed:{type(exc).__name__}", row)
        return False


def new_run_id(stage: str, ep: int) -> str:
    """本次验证的唯一标识（用于把"意图"与"结果"配成对）。

    ⚠ 2026-10-01 **V4 复检（DeepSeek）**：编号若碰撞，"配对成功"就是**假绿**。
      旧版是"阶段+集数+秒级时间+pid+主机名" —— 同一进程同一秒内重复触发
      会撞号。⇒ 再叠一段随机串，并把**发起进程身份**写全。
      （另有一对一校验兜底：同一编号挂多个结果会被 `event_anomalies` 报出来。）
    """
    import time
    import uuid
    return (f"{stage}-{ep}-{time.strftime('%Y%m%d%H%M%S')}-{os.getpid()}-"
            f"{socket.gethostname()[:8]}-{uuid.uuid4().hex[:8]}")


def _record_missing(reason: str, stage: str, ep: int, target: str, run_id: str = "") -> None:
    """留一条"**这次验证没能执行**"的证据（带 `run_id`，与意图配对）。"""
    # （2026-10-03：删掉此处**未使用的** `import time` —— 时间戳走 `eventfile.now()`。
    #   留着会让人以为本函数自己取时间，排查"时间戳口径"时白白走错方向。）
    from services import eventfile          # 纯标准库依赖，插件不在也照样能 import
    write_event({"ts": eventfile.now(), "event": EV_MISSING, "run_id": run_id,
                 "stage": str(stage), "ep": int(ep), "target": target, "reason": reason})


def notify(stage: str, ep: int = 1, *, target: str = "", note: str = "") -> dict | None:
    """通知工作流引擎：「阶段 `stage` 的产物已完成」，并**立即跑本阶段验证**。

    返回验证结论 dict（含 status）；未挂载工作流引擎或出错时返回 None
    —— 但**一定**会留下"意图"，且失败路径还会补一条带原因的"未执行"记录。
    """
    from services import eventfile
    rid = new_run_id(str(stage), int(ep))
    # ① 先落"意图"：从此以后，"有开始无结果"就是**可判定的异常**。
    write_event({"ts": eventfile.now(), "event": EV_INTENT, "run_id": rid,
                 "stage": str(stage), "ep": int(ep), "target": target, "note": note})

    root = _capability_root()
    if root is None:
        _record_missing("找不到能力仓库根（无 proj.py）", stage, ep, target, rid)
        print("  ⚠⚠ 找不到能力仓库根 → 「完成即验证」未执行（已留痕）")
        return None
    flow_py = root / "plugins" / "pipeline-flow" / "flow.py"
    if not flow_py.exists():
        _record_missing("缺工作流插件 plugins/pipeline-flow/flow.py", stage, ep, target, rid)
        print(f"  ⚠⚠ 工作流引擎不在（缺 {flow_py.name}）→ 「完成即验证」**未执行**（已留痕，"
              f"doctor 会报）。阶段 {stage} 的产物**尚未验证**。")
        return None
    try:
        spec = importlib.util.spec_from_file_location("_flow_hook", flow_py)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)                    # 模块级只有 def/常量，无副作用
        return mod.on_product(stage, int(ep), target=target, note=note, run_id=rid)
    except Exception as exc:                            # noqa: BLE001 —— 故意兜住一切
        # 通知失败同样留痕：否则"验证没跑"与"验证跑了但挂了"在日志里长得一样。
        _record_missing(f"调用工作流引擎异常 {type(exc).__name__}: {exc}", stage, ep, target, rid)
        print(f"  ⚠⚠ 工作流通知失败（**不影响本步结果**，但该阶段**未验证**）："
              f"{type(exc).__name__}: {exc}")
        return None
