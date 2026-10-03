# -*- coding: utf-8 -*-
"""upscale —— 画质链路插件入口（Cordis `apply`）。

三件事，都围绕同一个事实：**出片分辨率低 + 纯插值放大 = 交付片看着糊**。

  1. `sr-check`  空放大检测（**核心**）：交付片缩回原始分辨率与原始比 PSNR，
                 PSNR 越高 = 越没补出细节。把"看着糊但说不清为什么"变成可判的数字。
  2. `flicker`   逐帧超分引入的闪烁检测（需与超分前的片对照才有绝对意义）。
  3. `upscale`   生成式超分 provider（Real-ESRGAN / ncnn-vulkan）。
                 **provider 没配 ⇒ 退出码 3 + 安装指引，绝不静默退回 lanczos。**

═══ 为什么单独开插件 ═══
这三件事**不碰既有出片/口型代码**，全是新增命令 + 新增目录（只增不改）：
`sr-check` / `flicker` 只读素材、不改产物，装了就能用、不装也不影响任何现有流程。
`upscale` 默认 provider=none，等于**默认关闭** —— 对既有项目零影响。

═══ ⚠ 内容边界 ═══
本插件不得出现剧名 / 角色名 / 镜号 / 台词 / 真实盘符 —— 那些是**内容本体**。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

PLUGIN_NAME = "upscale"
PLUGIN_DIR = Path(__file__).resolve().parent

# (命令名, 脚本, 预设参数, 是否需要 cv2/numpy 的解释器, 摘要)
COMMANDS = [
    ("sr-check", "sr_check.py", [], True,
     "空放大检测：交付片缩回原始分辨率比 PSNR（**越高越没补出细节**）"),
    ("flicker", "flicker.py", [], True,
     "超分闪烁检测：与超分前的片对照，看抖动增幅（阈值未标定，默认只报告）"),
    ("upscale", "upscale.py", [], False,
     "生成式超分（provider 未配置即 fail-closed，不静默退回 lanczos）"),
    ("postprocess", "postprocess.py", [], False,
     "标准后处理工作流：超分→sr-check验收→擦字→规整（一条命令串全链）"),
]


def _python_qc() -> str:
    """图像关的解释器（cv2/numpy 在那边）。机器路径不写死。"""
    try:
        sys.path.insert(0, str(PLUGIN_DIR.parent.parent))
        import proj  # noqa
        p = Path(proj.PYTHON_QC)
        return str(p) if p.exists() else sys.executable
    except Exception:
        return sys.executable


def _runner(paths, script: str, preset: list[str], need_cv: bool):
    def run(argv: list[str]) -> int:
        # ⚠ 强制 UTF-8：计划任务重定向下 stdout 退化为 cp936，⚠/✓/✗ 会让子进程
        #   UnicodeEncodeError 崩掉（2026-09-30 实锤）。宁可字形难看，绝不能崩。
        env = {**os.environ,
               "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1",
               "PRODLINE_PROJECT": str(paths.project_root)}
        py = _python_qc() if need_cv else sys.executable
        cmd = [py, str(PLUGIN_DIR / script), *preset, *argv]
        return subprocess.run(cmd, cwd=str(PLUGIN_DIR), env=env).returncode
    return run


def apply(ctx, config):
    cli = ctx.get("cli")
    paths = ctx.get("paths")
    for name, script, preset, need_cv, summary in COMMANDS:
        cli.command(name, summary, _runner(paths, script, preset, need_cv),
                    plugin=PLUGIN_NAME,
                    example=f"capability.py run {name} -- <参数>")
    ctx.set("plugin.scripts", [s for _, s, _, _, _ in COMMANDS])
