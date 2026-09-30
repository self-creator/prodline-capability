# -*- coding: utf-8 -*-
"""服务：paths —— **全仓库唯一的路径定义处**。

为什么它值一个服务：本项目的老代码把 `<PROJECTS>\\<PROJECT>` 硬编码在
60+ 个脚本里。硬编码路径本身不算错（它至少是明确的），错在**同一件事有 60 份拷贝**：
换机、换盘、改目录名时你永远不知道漏了哪一个。路径定义收拢成一份之后，
"搬迁敏感点"从 60 处降到 1 处。

解析顺序（**显式优先于推断**）：
   1) 环境变量 `PRODLINE_PROJECT`
   2) `cordis.toml` 的 `[paths] project_root`
   3) 推断：本仓库是 `<项目根>/产线能力/` → 项目根 = 仓库根的上一级

第 3 条只是**默认值**。若把 `产线能力/` 单独拎到别处，前两条任一即可，无需改代码。
"""
from __future__ import annotations

import os
from pathlib import Path

CAPABILITY_ROOT = Path(__file__).resolve().parent.parent


def _detect_project_root(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    env = os.environ.get("PRODLINE_PROJECT")
    if env:
        return Path(env).expanduser().resolve()
    guess = CAPABILITY_ROOT.parent
    # 只做"看起来像不像"的弱校验：是就报，不是也不拦（照实说出来即可）
    return guess


class Paths:
    """项目路径与外部运行时（解释器 / 二进制）的唯一定义处。"""

    def __init__(self, project_root: Path, config: dict | None = None) -> None:
        config = config or {}
        self.capability_root = CAPABILITY_ROOT
        self.project_root = project_root
        self.assumed = not (config.get("project_root") or os.environ.get("PRODLINE_PROJECT"))

        # ---- 项目目录 ----
        self.workspace = self.project_root / "产线"        # 运行态工作区（队列/日志/锁/状态）
        self.film = self.project_root / "成片"
        self.voice = self.project_root / "配音"
        self.cast = self.project_root / "角色库"
        self.scene = self.project_root / "场景库"
        self.script_dir = self.project_root / "编剧"
        self.storyboard = self.project_root / "分镜"
        self.docs = self.capability_root / "docs"

        # ---- 插件目录（按能力查）----
        self.plugins = self.capability_root / "plugins"

        # ---- 外部运行时（本机实测可用路径，集中一处便于换代）----
        ext = config.get("runtime", {})
        self.h3_root = Path(ext.get("h3_root", r"D:\soft\MinimaxH3-ONNX"))
        self.ffmpeg = Path(ext.get("ffmpeg", str(self.h3_root / ".h3-workbench" / "bin" / "ffmpeg.exe")))
        self.ffprobe = Path(ext.get("ffprobe", str(self.h3_root / ".h3-workbench" / "bin" / "ffprobe.exe")))
        self.python_main = Path(ext.get("python_main", os.sys.executable))
        self.python_qc = Path(ext.get("python_qc", r"D:\soft\LatentSync\.venv\Scripts\python.exe"))
        self.python_vsr = Path(ext.get("python_vsr", r"D:\soft\vsr\.venv\Scripts\python.exe"))
        self.vsr_root = Path(ext.get("vsr_root", r"D:\soft\vsr"))
        self.latentsync_root = Path(ext.get("latentsync_root", r"D:\soft\LatentSync"))

    # -------- 解析 --------
    def resolve(self, p: str | Path) -> Path:
        """把"可能是相对项目根的路径"解析成绝对路径（老代码大量使用该约定）。"""
        path = Path(p)
        return path if path.is_absolute() else (self.project_root / path)

    def probe(self) -> list[str]:
        """自检：缺什么照实说，**不猜也不静默**。"""
        issues: list[str] = []
        if self.assumed:
            issues.append(f"project_root 是**推断值**（{self.project_root}）。换位置请设 PRODLINE_PROJECT")
        for label, path in (("ffmpeg", self.ffmpeg), ("ffprobe", self.ffprobe)):
            if not path.exists():
                issues.append(f"{label} 不存在: {path}")
        if not self.workspace.is_dir():
            issues.append(f"运行态工作区不存在: {self.workspace}")
        return issues

    def describe(self) -> dict[str, str]:
        return {
            "capability_root": str(self.capability_root),
            "project_root": str(self.project_root),
            "workspace": str(self.workspace),
            "film": str(self.film),
            "python_qc": str(self.python_qc),
            "ffmpeg": str(self.ffmpeg),
        }


def apply(ctx, config):
    """内核插件入口：提供 `paths` 服务。"""
    service = Paths(_detect_project_root(config.get("project_root")), config)
    ctx.provide("paths", service)
