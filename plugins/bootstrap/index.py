# -*- coding: utf-8 -*-
"""装机（外部依赖装配与验收） —— 插件入口（Cordis `apply`）。

回答一个具体问题：**换一台电脑，能不能把这条产线装回来？**

本仓库（git）只带得走"能力代码"，带不走"软件与权重"。所以这里放的是**说明书 + 装配器**：
  · `manifest.toml` —— 外部依赖的唯一真源（来源 / 版本 / 装到哪 / 多大 / 许可 / 怎么装 / 怎么验）
  · `PATCHES.md`    —— 我们对第三方软件做过的改动（重装后必须重打的那几处）
  · `probe.py`      —— 四个动词：probe / plan / verify / collect
  · `assets/`       —— 从各软件目录收拢回来的重建脚本（原本一个都不在 git 里）

设计取舍：**不追求"一键全自动"**。真实情况是三层：
  bundled（git 自带） / scriptable（脚本可重建） / manual（凭据、超大下载、系统设置，必须人工）。
把 manual 层诚实地摆出来，比假装能全自动更有用 —— 否则第一次换机就会在"凭据从哪来"上卡住。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

PLUGIN_NAME = "bootstrap"
PLUGIN_DIR = Path(__file__).resolve().parent

COMMANDS = [
    ("--probe", "bootstrap-probe",
     "对照清单检查本机基础设施现状（逐项：就位 / 缺失 / 判不定 / 服务未起）"),
    ("--plan", "bootstrap-plan",
     "生成换机装配计划：哪些能脚本自动、哪些必须人工"),
    ("--verify", "bootstrap-verify",
     "装配验收：required 项硬判据，明确缺失即非零退出"),
    ("--collect", "bootstrap-collect",
     "反向采集本机实测版本（commit / python / 工具版本）与清单 pin 对比"),
]


def _runner(paths, preset: str):
    def run(argv: list[str]) -> int:
        # 与 infra-ops 同款加固：计划任务/重定向下 stdout 退化为 cp936，
        # 脚本里的 ✓/✗/⚠ 会 UnicodeEncodeError 直接崩 —— 宁可字形难看，绝不能崩。
        env = {**os.environ,
               "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1",
               "PRODLINE_PROJECT": str(paths.project_root)}
        cmd = [sys.executable, str(PLUGIN_DIR / "probe.py"), preset, *argv]
        return subprocess.run(cmd, cwd=str(PLUGIN_DIR), env=env).returncode
    return run


def apply(ctx, config):
    cli = ctx.get("cli")
    paths = ctx.get("paths")
    for preset, name, summary in COMMANDS:
        cli.command(name, summary, _runner(paths, preset),
                    plugin=PLUGIN_NAME,
                    example=f"capability.py run {name}")
    ctx.set("plugin.scripts", ["probe.py"])
