# -*- coding: utf-8 -*-
"""粗剪装配 —— 插件入口（Cordis `apply`）。

按分镜时间轴把素材铺进槽位（缺槽用「待补卡」显式标注）+ 铺台词轨与 BGM，产出节奏预览版与纯净版。

本插件把「可执行命令」登记进 `cli` 服务；实现代码在本目录的成熟脚本里**原样保留**
（搬迁时只改了会失效的路径常量）。这里只做**声明 + 转发**，不重写已验证的逻辑 ——
把可用代码顺手重写一遍，是这类重构里最常见的自伤。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

PLUGIN_NAME = "assemble"
PLUGIN_DIR = Path(__file__).resolve().parent

COMMANDS = [
    ("assemble", "assemble_e1.py", [], "装配第 1 集（可重跑，自动并入新出的段）"),
    ("manifest", "_mk_manifest.py", [], "从队列生成 shots_manifest.json（质检的身份/台词真值源）"),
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
