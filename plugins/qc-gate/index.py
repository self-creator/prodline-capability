# -*- coding: utf-8 -*-
"""质检门禁（SIT：造对了吗） —— 插件入口（Cordis `apply`）。

成片量化质检 L1–L5：规格 / 完整性 / 空槽占位 / 身份 / 口型 / 文字，全 CPU、20–40s 一段，可与出片并行。

本插件把「可执行命令」登记进 `cli` 服务；实现代码在本目录的成熟脚本里**原样保留**
（搬迁时只改了会失效的路径常量）。这里只做**声明 + 转发**，不重写已验证的逻辑 ——
把可用代码顺手重写一遍，是这类重构里最常见的自伤。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

PLUGIN_NAME = "qc-gate"
PLUGIN_DIR = Path(__file__).resolve().parent

COMMANDS = [
    ("qc", "qc_gate.py", [], "跑成片质检（例：run qc -- --all --manifest 产线/shots_manifest.json）"),
    ("qc-identity", "gate_identity.py", [], "只跑 L3 身份门（ArcFace 人脸通道）"),
    ("qc-beast", "gate_beast.py", [], "只跑拟人小兽的身份门（DINOv2，只报 WARN）"),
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
