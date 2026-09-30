# -*- coding: utf-8 -*-
"""eventfile —— 事件日志的**最小读写**（内核服务与插件脚本共用同一份格式 *与同一个路径*）。

⚠ 为什么它配进 `services/`（准入标准："两个以上插件需要**同一份**语义"）：
    事件日志有**多个写入方**，且**不在同一个进程里**：
      · 内核侧的 `services/events.py`（有 `ctx`，能进程内冒泡）；
      · 插件脚本侧的 `plugins/pipeline-flow/flow.py`（跑在**子进程**，没有 `ctx`）；
      · 产出方钩子侧 `services/flowhook.py`（**必须在插件缺失时也能写**）。
    如果几边各写一份 `json.dumps(row) + "\n"`，那就是**同一语义的多处实现** ——
    本项目为此栽过不止一次（口型命名 / 锁判据 / 漏扫正则）。
    ⇒ 格式只准在这里定义一次。**路径也只准在这里算一次**（见 `log_path`）。

⚠ 本模块**不是** Cordis 服务（没有 `apply`，不进 `CORE_SERVICES`），
  只是被多处 import 的**共享格式**。刻意保持无依赖、无副作用。
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

#: 事件日志相对工作区的固定位置（**只有这一处**）
LOG_REL = ("_events", "events.jsonl")


def now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def log_path(workspace, override=None) -> Path:
    """⭐ **计算事件日志路径的唯一一处**。

    2026-10-01 V3 复检（三家一致）指出一个"证据黑洞"风险：
      写入方（内核服务 / 插件脚本 / 产出方钩子）与**读取方**（体检）若各算各的路径，
      写进 A、读的是 B ⇒ **留存了证据，但永远查不到** —— 与"压根没留痕"等价。
    ⇒ 路径公式收敛到这里；`capability.py doctor` 另有一条断言，比对
      "服务侧解析出的路径"与"插件侧解析出的路径"是否**同一个**。
    """
    if override:
        return Path(override)
    return Path(workspace).joinpath(*LOG_REL)


def append(path, row: dict) -> None:
    """原子追加一行。

    用 `O_APPEND` 单次 `write` —— 多进程并发时**不会互相截断**
    （POSIX 保证 O_APPEND 的写是原子的；Windows 上单次小写同理）。
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    line = (json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8")
    fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_APPEND)
    try:
        os.write(fd, line)
    finally:
        os.close(fd)


def read_report(path) -> tuple[list[dict], dict]:
    """读事件 + **诊断**，返回 `(rows, diag)`。

    ⭐⭐ 2026-10-01 V3 复检（三家一致）指出：旧版 `read()` 在
      「日志不存在」「读不动」「全是坏行」三种情况下**都返回空列表**，
      于是调用方（体检）把"空"读成"**没有坏消息**" —— 这是**空数据下的假绿**
      （vacuous pass），与本次要修的那个 fail-open 是同一种病。

    ⇒ 所以"读到 0 条"和"读不到"**必须分开**，且**坏行要计数**：

    | `diag["state"]` | 含义 | 调用方该怎么办 |
    |---|---|---|
    | `ABSENT` | 日志还不存在（从未有事件） | **不能**读作"没问题"；应显式声明"本项无法佐证" |
    | `OK` | 读成功 | 看 `lines` / `bad_lines` 再下结论 |
    | `UNREADABLE` | 存在但读不动（权限/被占） | **硬失败**（fail-closed） |
    """
    p = Path(path)
    diag = {"path": str(p), "state": "ABSENT", "lines": 0, "bad_lines": 0, "error": ""}
    try:
        if not p.exists():
            return [], diag
        text = p.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        diag["state"] = "UNREADABLE"
        diag["error"] = f"{type(exc).__name__}: {exc}"
        return [], diag
    rows: list[dict] = []
    for ln in text.splitlines():
        ln = ln.strip()
        if not ln:
            continue
        diag["lines"] += 1
        try:
            rows.append(json.loads(ln))
        except ValueError:
            # 坏行**照样跳过**（一行被断电截断不该让"读日志"整体失败），
            # 但**必须计数**：否则"日志被篡改/截断"会静默变成"一切正常"。
            diag["bad_lines"] += 1
    diag["state"] = "OK"
    return rows, diag


def read(path) -> list[dict]:
    """读全部事件（兼容旧调用方；新代码请用 `read_report` 拿诊断）。"""
    return read_report(path)[0]
