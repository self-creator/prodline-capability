# -*- coding: utf-8 -*-
"""串行队列守护 —— 插件入口（Cordis `apply`）。

串行跑队列、GPU 不留空档：出片 → 后处理 → 质检 → 不合格换 seed 重出（≤2 轮）→ 下一段。

本插件把「可执行命令」登记进 `cli` 服务；实现代码在本目录的成熟脚本里**原样保留**
（搬迁时只改了会失效的路径常量）。这里只做**声明 + 转发**，不重写已验证的逻辑 ——
把可用代码顺手重写一遍，是这类重构里最常见的自伤。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

PLUGIN_NAME = "queue-runner"
PLUGIN_DIR = Path(__file__).resolve().parent

COMMANDS = [
    ("queue", "run_queue.py", [], "跑一个队列 JSON（例：run queue -- --queue e1_queue8_全量卡通重做.json）"),
    ("queue-when-idle", "_start_queue_when_idle.py", [], "等 GPU 空闲后再投队列"),
]


def _runner(paths, script: str, preset: list[str]):
    def run(argv: list[str]) -> int:
        # ⚠ 强制 UTF-8：计划任务重定向下 stdout 退化为 cp936，脚本里的 ⚠/✓/✗ 会让
        #   整个子进程 UnicodeEncodeError 崩掉（2026-09-30 实锤）。宁可字形难看，绝不能崩。
        env = {**os.environ,
               "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1",
               "PRODLINE_PROJECT": str(paths.project_root)}
        cmd = [sys.executable, str(PLUGIN_DIR / script), *preset, *argv]
        return subprocess.run(cmd, cwd=str(PLUGIN_DIR), env=env).returncode
    return run


def apply(ctx, config):
    cli = ctx.get("cli")
    paths = ctx.get("paths")
    for name, script, preset, summary in COMMANDS:
        cli.command(name, summary, _runner(paths, script, preset),
                    plugin=PLUGIN_NAME,
                    example=f"capability.py run {name} -- <参数>")
    ctx.set("plugin.scripts", [s for _, s, _, _ in COMMANDS])
