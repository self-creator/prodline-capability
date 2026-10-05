# -*- coding: utf-8 -*-
"""配音 / 音色 / BGM —— 插件入口（Cordis `apply`）。

角色音色生产与选用：Qwen3-TTS 情绪种子 → GPT-SoVITS v2Pro 零样本克隆，参考音修剪、音轨守卫、BGM 取用。

本插件把「可执行命令」登记进 `cli` 服务；实现代码在本目录的成熟脚本里**原样保留**
（搬迁时只改了会失效的路径常量）。这里只做**声明 + 转发**，不重写已验证的逻辑 ——
把可用代码顺手重写一遍，是这类重构里最常见的自伤。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

PLUGIN_NAME = "audio-voice"
PLUGIN_DIR = Path(__file__).resolve().parent

COMMANDS = [
    ("voice-seed", "make_seed_voice.py", [], "用 Qwen3-TTS VoiceDesign 生成角色「情绪种子」参考音"),
    ("voice-cast", "cast_roles.py", [], "建立角色定角表"),
    ("trim-seeds", "trim_seeds.py", [], "把参考音修剪到 ≤9.5s（**必做**，见下）"),
    ("voice-audit", "audio_guard.py", [], "音轨守卫：抽查角色音色是否串味"),
    ("seed-guard", "seed_voice_guard.py", [], "种子音守卫"),
    ("bgm", "fetch_bgm.py", [], "取用 BGM"),
    ("tts-models", "fetch_tts_models.py", [], "拉取 TTS 模型"),
    ("voice-rigid-synth", "synth_rigid.py", [], "刚性时间轴合成：按镜窗约束压窗+防跨镜重叠（EP01 实证逻辑抽离）"),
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
