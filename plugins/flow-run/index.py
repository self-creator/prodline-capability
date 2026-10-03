# -*- coding: utf-8 -*-
"""flow-run —— 全流程通用编排器插件入口（Cordis `apply`，对齐 upscale/index.py 契约）。

一件事：把既有能力命令按项目侧工作流清单串成端到端链路。
- 创意内容包存在性检查 fail-closed（剧本/分镜/角色表没就绪 → 报缺什么，不启动后续）
- 阶段台账（状态/耗时/断点续跑）
- 能力仓库零内容：『跑哪一份』全部在项目侧 workflow.json（_schema: prodline-flow-run/v1）

⚠ 内容边界：本插件不得出现剧名 / 角色名 / 镜号 / 台词 / 真实盘符。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

PLUGIN_NAME = "flow-run"
PLUGIN_DIR = Path(__file__).resolve().parent

COMMANDS = [
    ("flow-run", "flow_run.py", [],
     "全流程编排：按项目侧 workflow.json 顺序驱动能力命令（--from/--only 断点续跑，--dry-run 演练）"),
]


def _runner(paths, script: str, preset: list[str]):
    def run(argv: list[str]) -> int:
        # 强制 UTF-8：计划任务重定向下 stdout 退化 cp936 会让子进程崩（2026-09-30 实锤）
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
                    example=f"capability.py run {name} -- --manifest <项目根>/产线/_project_data/workflow.json")
    ctx.set("plugin.scripts", [s for _, s, _, _ in COMMANDS])
