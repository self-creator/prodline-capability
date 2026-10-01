# -*- coding: utf-8 -*-
"""drama-ext —— 插件入口（Cordis `apply`）。

漫剧/动画形态适配扩展。

═══ 为什么先是"新插件"，后来又改回了源插件 ═══
2026-10-01 上午勘察：`assemble_e1.py`、`qc-gate/*` 等 9 个文件**正在被别的项目的优化
改动中（已暂存未提交）**。当时去改它们的源码必然撞车，且 `queue-runner` 是长驻进程、
改了也不生效还要重启——而重启会打断正在跑的生产。

⇒ 第一阶段纪律（**仍然有效，别"顺手优化"掉**）：
  1. **不修改任何正在被改动的文件**；
  2. 需要接入既有门禁的，先走**外挂 wrapper**（subprocess 调原门禁，在其输出上改判）；
  3. 确需改的，一律**缺省值守恒**：项目侧不提供配置 ⇒ 拿到与今天完全相同的行为。

⇒ 第二阶段（同日下午，对方已提交、冲突解除）：
  能**原生接入**的一律原生接入，不留外挂与源头两套判据 —— 两套并存判同一批数据
  正是本项目最恨的「门禁核的与实际用的分叉」。
  本轮已原生落地的三处：`assemble_e1.py` 运动量门禁（第六道）、
  `qc-gate/gate_identity.py` 无脸 SKIP 通道、`erase-text` 文字保护闸门。
  外挂（faceless_rule / textshield）降级为**声明生成**与**历史报告补判**用途。

═══ ⚠ 内容边界 ═══
本插件不得出现剧名 / 角色名 / 镜号 / 台词 / 真实盘符 —— 那些是**内容本体**，
一律外置到项目侧 `产线/_project_data/drama_ext.json`。仓库里只用 `<占位>`。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

PLUGIN_NAME = "drama-ext"
PLUGIN_DIR = Path(__file__).resolve().parent

# (命令名, 脚本, 预设参数, 是否需要 cv2/numpy 的解释器, 摘要)
COMMANDS = [
    ("gpu-mem", "gpumem.py", [], False,
     "全局显存守卫：只读 nvidia-smi，判「能不能投队列」"),
    ("motion-scan", "motion_scan.py", [], True,
     "运动量判据（反图片轮播）：连续静止 / 3 秒窗口 / 疑似单层推拉"),
    ("faceless", "faceless_rule.py", [], False,
     "无脸角色：生成项目侧声明 / 给历史 L3 报告补判（**新数据走 L3 原生 SKIP 通道**）"),
    ("text-shield", "textshield.py", [], False,
     "剧情文字保护：列出与核对保护区（**擦字侧已原生接入**，此处用于登记与核对）"),
    ("style-state", "stylestate.py", [], False,
     "画风态注册与台账校验"),
    ("parallax", "parallax.py", [], False,
     "静帧 → 多层视差运镜视频（漫剧主力形态；**单层=Ken Burns 一律拒收**）"),
]


def _python_qc() -> str:
    """图像/口型关的解释器（cv2/numpy/insightface 在那边）。机器路径不写死。"""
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
