# -*- coding: utf-8 -*-
"""服务：logging —— 日志与 **stdio 编码加固**。

为什么要单列一个服务（而不是各插件各自 print）：本项目的日志里带 ⚠/✓/✗/▶ 等
非 GBK 字形，而 Windows 计划任务重定向 stdout 时默认退化成 cp936 →
`UnicodeEncodeError` **直接崩掉整个队列**（2026-09-30 实锤两次，每次 <20s 秒退，
且因为输出曾被接到 DEVNULL，错误文本全进了黑洞，只剩一句"已退出"）。

⇒ 加固只写一次、在最靠内的位置：
     · `harden_stdio()` 把 stdout/stderr 切成 UTF-8 + errors="replace"
     · 落盘日志一律 `encoding="utf-8"` 且**每行 flush**（崩溃时也要留得下尾部）
"""
from __future__ import annotations

import sys
import time
from pathlib import Path


def harden_stdio() -> None:
    """把本进程的 stdio 切成 UTF-8。**宁可字形难看，绝不能崩。**

    这是承重代码，不是防御性编程的客套：不调它，队列会在打印 ⚠ 的瞬间死掉。
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except Exception:  # noqa: BLE001 - 重定向到不支持 reconfigure 的对象时忽略
            pass


class Logger:
    """一个文件对应一个 Logger：追加写、UTF-8、行内带时间戳、**每行 flush**。"""

    def __init__(self, path: Path, tag: str = "", stamp: bool = True) -> None:
        self.path = Path(path)
        self.tag = tag
        self.stamp = stamp

    def __call__(self, msg: str) -> None:
        self.write(msg)

    def write(self, msg: str, *, console: bool = True) -> None:
        head = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] " if self.stamp else ""
        tag = f"[{self.tag}] " if self.tag else ""
        line = f"{head}{tag}{msg}"
        if console:
            print(line, flush=True)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
                fh.flush()
        except OSError:
            pass  # 落盘失败不能反过来把调用方弄崩

    def tail(self, n: int = 20) -> list[str]:
        try:
            return self.path.read_text(encoding="utf-8", errors="replace").splitlines()[-n:]
        except OSError:
            return []

    def mtime_age_minutes(self) -> float | None:
        """距今多少分钟没被写过。判"假活"用得到（**注意**：判据文件必须只有真进度会写它，
        否则任何旁观者写一行就把这个指标洗白了 —— 本项目踩过）。"""
        try:
            return (time.time() - self.path.stat().st_mtime) / 60.0
        except OSError:
            return None


class Logging:
    """日志服务门面：按需要在工作区里取具名日志。"""

    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace

    def soft(self, msg: str) -> None:
        print(msg, flush=True)

    def file(self, name: str, tag: str = "") -> Logger:
        return Logger(self.workspace / name, tag=tag)

    def keeper(self) -> Logger:
        """自愈守护日志。**必须与 queue.log 分开** —— 混在一起会让"队列是否在推进"
        这个判据被守护进程自己的心跳洗白。"""
        return Logger(self.workspace / "_keeper.log", tag="keeper")


def apply(ctx, config):
    paths = ctx.get("paths")
    harden_stdio()
    service = Logging(paths.workspace)
    ctx.provide("logging", service)
    # ⚠ 刻意**不**在这里打横幅：这是每条命令都会跑的装配路径，往 stdout 写东西会污染
    #   `capability.py list` 这类要给人看的输出。"正常路径不留痕"说的是**日志文件**要留痕，
    #   不是往交互输出里塞噪音 —— 这两件事经常被搞混。
    service.file("_capability.log").write(
        f"装配 logging 服务（workspace={paths.workspace}）", console=False)
