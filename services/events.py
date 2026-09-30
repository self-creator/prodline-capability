# -*- coding: utf-8 -*-
"""服务：events —— 阶段事件总线（进程内通知 + 落盘留痕）。

**要解决的问题**（2026-10-01 用户实感）：
    「出片以后在等我确认，但是我一看有明显错误。把每个阶段的复检落到实处，
      任务做完马上验证。到了我这验证必须是没有真 bug 才可以。」

    根因**不是**"没有门禁" —— 段级 `qc_gate` 一直在跑（`run_queue.run_qc`）。
    根因是：**成片级那几关（接缝 / 画风 / 外观漂移 / 整片 / 发布物料）全靠人记得手动敲**。
    产物一生成，**没有任何东西被触发去验证它**，于是它直接流到人面前。

**两条路径，各司其职**：

  ① **进程内**（即时）：转交给 kernel 的事件总线 —— 插件用 `ctx.on("stage.done", fn)`
     订阅，发布方 `events.emit(...)` 时**同步**触发（同进程、零延迟、可拿返回值）。
  ② **跨进程**（留痕）：append 到 `<workspace>/_events/events.jsonl`（append-only）。
     事件是**可审计的真源**：谁、在什么时候、产出或验证了什么。

⚠ **为什么不做"常驻 watcher 守护进程"监听事件文件**：
    本机的长跑进程会被沙箱回收（产线已有 Keeper 每 10min 兜底这套惨痛教训）。
    再加一个常驻进程 = 再加一个**会静默死掉、且死掉时没人知道**的东西。
    ⇒ 采用「**发布方同步触发 + 落盘留痕**」。这里缺的是"事后可查"，
      不是"再起一个进程"。

⚠ **定位**（同 `provenance` 服务）：本服务只做**记录与转发**，
  **不替人做决定**、不自己判断"该不该放行"—— 判据属于订阅它的插件。
"""
from __future__ import annotations

from pathlib import Path

# 事件日志的**格式**只在 `eventfile` 里定义一次 —— 内核服务与插件脚本（子进程）共用，
# 避免"同一语义两处实现"（本项目为此栽过多次）。
from services import eventfile


def _now() -> str:
    return eventfile.now()


class EventLog:
    """事件流：`emit` 一次 = 进程内冒泡一次 + 落盘一行。"""

    def __init__(self, path: Path, ctx=None) -> None:
        self.path = Path(path)
        self._ctx = ctx                      # 用于进程内冒泡（可为 None = 纯落盘）

    # ---------------- 写 ----------------
    def emit(self, event: str, **payload) -> dict:
        """发一个事件。返回落盘的那一行（dict），便于发布方直接打印/判定。

        ⚠ **订阅者抛异常绝不能拖垮发布方**：发布方是生产脚本（可能在跑队列），
          不能被一个验证钩子的 bug 搞崩。故在此捕获，并把异常本身**记成一个事件**
          （`verify.error`）—— 不静默吞掉，否则就变成"没验证也没人知道"。

        ⭐ 2026-10-01 V3 复检（GLM）修正了这里的分层 —— 旧版用一个
          `except BaseException` 兜住一切，被指为"**绕过而非修复**"。核实后成立：
          · **产出方根本不走这条总线**（队列/装配是 `flowhook.notify` → **直接调用**
            `flow.on_product`），所以"兜住一切"对真正的生产者**一点保护都没提供**；
          · 代价却是**把"要停下来"的信号也吞了** —— 内核进程里按 Ctrl-C
            抛出的 `KeyboardInterrupt`、以及 fail-closed 的 `SystemExit`，
            被吞后**进程停不下来，而人以为已经停了**。

          ⇒ 分两层：`Exception`（订阅者的 bug）→ **留痕后继续**；
            `BaseException`（取消/退出信号）→ **先留痕、再重抛**。
            证据不丢，信号也不被扭曲。
        """
        row = {"ts": _now(), "event": event, **payload}
        self.append(row)
        if self._ctx is not None:
            try:
                self._ctx.emit(event, row)
            except Exception as exc:          # noqa: BLE001 —— 订阅者的 bug 不拖垮发布方
                self.append({"ts": _now(), "event": "verify.error",
                             "for_event": event, "error": f"{type(exc).__name__}: {exc}"})
            except BaseException as exc:      # 取消 / 退出信号：留痕后**照原样重抛**
                self.append({"ts": _now(), "event": "verify.error",
                             "for_event": event, "kind": "cancelled",
                             "error": f"{type(exc).__name__}: {exc}"})
                raise
        return row

    def append(self, row: dict) -> None:
        eventfile.append(self.path, row)

    # ---------------- 读 ----------------
    def read(self) -> list[dict]:
        return eventfile.read(self.path)

    def read_report(self) -> tuple[list[dict], dict]:
        """读事件 + 诊断（`state` = `ABSENT` / `OK` / `UNREADABLE`）。

        ⭐ 调用方**必须**用这个而不是 `read()` 去下"没事"的结论 ——
          "读到 0 条"与"读不到"不是一回事（空的日志不能证明没有坏消息）。
        """
        return eventfile.read_report(self.path)

    def tail(self, n: int = 40) -> list[dict]:
        return self.read()[-n:]

    def latest(self, event: str | None = None, **match) -> dict | None:
        """最近一条满足条件的事件（`event` 精确 + 其余键精确匹配）。"""
        for row in reversed(self.read()):
            if event is not None and row.get("event") != event:
                continue
            if all(row.get(k) == v for k, v in match.items()):
                return row
        return None


def apply(ctx, config):
    paths = ctx.get("paths")
    # ⭐ 路径公式**只在 `eventfile.log_path` 里算**（2026-10-01 V3 复检：写入方与读取方
    #   各算各的路径 → 会出现"证据黑洞"：留了痕却永远查不到，等价于没留）。
    ev_path = eventfile.log_path(paths.workspace, config.get("path"))
    # 把 ctx 交给 EventLog 的唯一用途就是"进程内冒泡";服务本身仍然只负责转发。
    ctx.provide("events", EventLog(ev_path, ctx=ctx))
