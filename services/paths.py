# -*- coding: utf-8 -*-
"""服务：paths —— **全仓库唯一的路径定义处**。

为什么它值一个服务：本仓库的老代码把**项目根**硬编码在 60+ 个脚本里。
硬编码路径本身不算错（它至少是明确的），错在**同一件事有 60 份拷贝**：
换机、换盘、改目录名时你永远不知道漏了哪一个。路径定义收拢成一份之后，
"搬迁敏感点"从 60 处降到 1 处。

解析顺序（**显式优先于推断**）：
   1) cordis config 显式传入的 `project_root`（服务层特有：装配时指定）
   2) 环境变量 `PRODLINE_PROJECT`
   3) 本仓库根 `host.toml` 的 `[paths] project_root`（使用方配置，**不进 git**）
   4) 本仓库根 `project.txt`（简化形式：一行纯文本，同样不进 git）
   5) 兼容旧布局：本仓库恰在 `<项目根>/<旧目录名>/` —— **带判据**（上一级真有 `产线/` 才算）

第 5 条只是**兼容旧布局的默认值**。本仓库已迁到与项目解耦的位置后，
正常走第 1–4 条。

⚠ 与 `proj.py` 的分工（**避免再造一套真相源**）：
   proj.py = 底层（纯函数、零依赖、任何脚本都能 import）；
   本服务 = 服务层，比 proj.py 多一个"config 显式传入"的最高优先级。
   两者对 env / host.toml / project.txt / 旧布局 四层的判定必须**逐条一致**，
   且**外部运行时的默认值直接取自 proj.py**，不在这里另写一份。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

CAPABILITY_ROOT = Path(__file__).resolve().parent.parent
if str(CAPABILITY_ROOT) not in sys.path:          # 让下面的 `import proj` 找得到库根
    sys.path.insert(0, str(CAPABILITY_ROOT))

import proj as _proj                              # noqa: E402

_ENV_PROJECT = "PRODLINE_PROJECT"


def _detect_project_root(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    env = os.environ.get(_ENV_PROJECT)
    if env:
        return Path(env).expanduser().resolve()
    host = _proj.host_paths().get("project_root")
    if host:
        p = Path(str(host)).expanduser()
        if p.is_dir():
            return p.resolve()
    cfg = CAPABILITY_ROOT / "project.txt"
    if cfg.is_file():
        raw = cfg.read_text(encoding="utf-8").strip()
        if raw and not raw.startswith("#"):
            p = Path(raw).expanduser()
            if p.is_dir():
                return p.resolve()
    guess = CAPABILITY_ROOT.parent
    # 旧布局判据：上一级里真有 `产线/` 才算项目根（否则那是 code/ 之类的目录）
    if (guess / "产线").is_dir():
        return guess
    # 判不出来 **也不返回一个"看着对"的错路径去骗上层**：
    # 这里返回 guess 是为了让 doctor 能跑起来把它报出来（doctor 本身要能诊断这件事，
    # 所以不能在这里 raise）；真正的"报清楚"由 probe() 与 proj.py 各自完成。
    return guess


class Paths:
    """项目路径与外部运行时（解释器 / 二进制）的唯一定义处。"""

    def __init__(self, project_root: Path, config: dict | None = None) -> None:
        config = config or {}
        self.capability_root = CAPABILITY_ROOT
        self.project_root = project_root
        # "推断值"= 没人显式告诉过我们项目根在哪（config / env / host.toml / project.txt 四者皆无）
        self.assumed = not (
            config.get("project_root")
            or os.environ.get(_ENV_PROJECT)
            or _proj.host_paths().get("project_root")
            or (CAPABILITY_ROOT / "project.txt").is_file()
        )

        # ---- 项目目录（**产品侧契约**：能力仓库按这套约定找项目内容）----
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

        # ---- 外部运行时：默认值**取自 proj.py**（单一真相源）----
        # config.runtime 里显式写了就用它（本机覆盖层 cordis.local.toml）。
        ext = config.get("runtime", {})
        self.h3_root = Path(ext.get("h3_root") or _proj.H3_ROOT)
        self.ffmpeg = Path(ext.get("ffmpeg") or _proj.FFMPEG_H3)
        self.ffprobe = Path(ext.get("ffprobe") or _proj.FFPROBE_H3)
        self.python_main = Path(ext.get("python_main") or sys.executable)
        self.python_qc = Path(ext.get("python_qc") or _proj.PYTHON_QC)
        self.python_vsr = Path(ext.get("python_vsr") or _proj.PYTHON_VSR)
        self.vsr_root = Path(ext.get("vsr_root") or _proj.VSR_ROOT)
        self.latentsync_root = Path(ext.get("latentsync_root") or _proj.LATENTSYNC_ROOT)

    # -------- 解析 --------
    def resolve(self, p: str | Path) -> Path:
        """把"可能是相对项目根的路径"解析成绝对路径（老代码大量使用该约定）。"""
        path = Path(p)
        return path if path.is_absolute() else (self.project_root / path)

    def probe(self) -> list[str]:
        """自检：缺什么照实说，**不猜也不静默**。"""
        issues: list[str] = []
        if self.assumed:
            issues.append(f"project_root 是**推断值**（{self.project_root}）。"
                          f"换位置请设 {_ENV_PROJECT}，或写进 host.toml / project.txt")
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
