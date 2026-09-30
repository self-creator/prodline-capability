# -*- coding: utf-8 -*-
"""托管运维（launcher / 自愈 / 体检） —— 插件入口（Cordis `apply`）。

让长跑 GPU 生产进程真正活得下来的那一层：计划任务托管的 launcher、幂等自愈 keeper、锁与进程身份校验、只读体检。

本插件把「可执行命令」登记进 `cli` 服务；实现代码在本目录的成熟脚本里**原样保留**
（搬迁时只改了会失效的路径常量）。这里只做**声明 + 转发**，不重写已验证的逻辑 ——
把可用代码顺手重写一遍，是这类重构里最常见的自伤。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

PLUGIN_NAME = "infra-ops"
PLUGIN_DIR = Path(__file__).resolve().parent

COMMANDS = [
    ("infra-status", "_restart_service.py", ['--status'], "出片托管只读体检（WebUI / 三类锁 / 队列 / launcher 一致性）"),
    ("infra-ensure", "_restart_service.py", ['--ensure'], "幂等自愈：队列活着就什么都不做，死了才恢复"),
    ("infra-dry-run", "_restart_service.py", ['--dry-run'], "把恢复流程的判据跑一遍但不动任何文件"),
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
