# -*- coding: utf-8 -*-
"""eventfile —— 事件日志的**最小读写**（内核服务与插件脚本共用同一份格式）。

⚠ 为什么它配进 `services/`（准入标准："两个以上插件需要**同一份**语义"）：
    事件日志有**两个写入方**，且**不在同一个进程里**：
      · 内核侧的 `services/events.py`（有 `ctx`，能进程内冒泡）；
      · 插件脚本侧的 `plugins/pipeline-flow/flow.py`（跑在**子进程**，没有 `ctx`）。
    如果两边各写一份 `json.dumps(row) + "\n"`，那就是**同一语义的两处实现** ——
    本项目为此栽过不止一次（口型命名 / 锁判据 / 漏扫正则）。
    ⇒ 格式只准在这里定义一次。

⚠ 本模块**不是** Cordis 服务（没有 `apply`，不进 `CORE_SERVICES`），
  只是被两处 import 的**共享格式**。刻意保持无依赖、无副作用。
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path


def now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def append(path: Path, row: dict) -> None:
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


def read(path: Path) -> list[dict]:
    """读全部事件。**坏行直接跳过** —— 日志是留痕用的，一行被断电截断
    不该让"读日志"这个动作整个失败。"""
    path = Path(path)
    if not path.exists():
        return []
    out = []
    for ln in path.read_text(encoding="utf-8", errors="replace").splitlines():
        ln = ln.strip()
        if not ln:
            continue
        try:
            out.append(json.loads(ln))
        except ValueError:
            continue
    return out
