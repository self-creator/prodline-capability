# -*- coding: utf-8 -*-
"""项目根与外部运行时的**底层唯一定义处** —— 供"走不了 cordis"的独立脚本导入。

── 为什么需要它 ─────────────────────────────────────────────────
`plugins/` 下有 40+ 个脚本是**独立运行**的：由队列进程以子进程方式拉起
（`python h3_shot.py --shot ...`），拿不到 `ctx.paths` 服务。于是它们各自把
`<PROJECTS>\\<PROJECT>` 写死在文件头 —— 2026-09-30 实测 **42 个文件**。

后果是**装机能力被架空**：`bootstrap` 能把 22 项外部依赖装回来，但换一台机器后
这 42 个脚本仍指向旧路径 —— **软件装回来了，队列却跑不动**。
（实测方式：把 `产线能力/` 整个拷到 `C:/tmp/prodline-fakehost/` 跑 `bootstrap-probe`
 全绿，但 `run_queue.py` 的 `PROJ` 依旧指向 `<PROJECTS>\\...`。）

── 解析顺序（显式优先于推断）────────────────────────────────────
  1) 环境变量 `PRODLINE_PROJECT`（项目根）/ `PRODLINE_SOFT`（软件根）
  2) 本仓库根的 `project.txt` —— 一行项目根路径，**使用方配置，不进 git**
  3) 兼容旧布局：本文件恰好在 `<项目根>/产线能力/proj.py`（判据见下）
  4) 都不成立 → **报错**

⭐ 2026-10-01：本仓库从 `<项目根>/产线能力/` 迁到 `<CODE>/prodline-capability/`。
   从此它**是通用产品，不假设自己住在项目里** —— 项目根必须由使用方显式给定
   （环境变量或 `project.txt`）。第 3 条只为兼容旧布局保留，且**带判据**：
   上一级里真的存在 `产线/` 才算数。**不无条件取上一级** —— 那样迁移后会静默返回
   `<CODE>`（看着合理、实际全错），这类"假绿"正是本项目反复踩的坑。

── 与 services/paths.py 的分工（**避免再造一套真相源**）────────
    proj.py            = 底层：纯函数、零依赖、任何脚本都能 import 它
    services/paths.py  = 服务层：读 cordis 配置覆写，**默认值取自本模块**

    ⚠ 两者若各写一份默认值必然漂移 —— 所以 `services/paths.py` 从这里导入，
      并由 `tools/selftest_kernel.py` 的 t14 断言钉住"两侧解析一致"。
"""
from __future__ import annotations

import os
from pathlib import Path

# 本文件固定位于 <项目根>/产线能力/ 下 —— 这是唯一的位置假设
CAPABILITY_ROOT = Path(__file__).resolve().parent

_ENV_PROJECT = "PRODLINE_PROJECT"
_ENV_SOFT = "PRODLINE_SOFT"


def project_root() -> Path:
    """项目根 —— 本仓库是**通用产品**，不假设自己住在项目里。

    解析顺序（显式优先于推断）：
      1) 环境变量 `PRODLINE_PROJECT`
      2) 本仓库根 `project.txt`（一行纯文本；使用方配置，不进 git）
      3) 兼容旧布局：`<项目根>/产线能力/proj.py`
         —— **带判据**：上一级里真的有 `产线/` 才算
      4) 都不成立 → **报错**，不返回错路径

    ⚠ 第 4 条是**故意 fail-closed** 的。迁移后若仍无条件 `return CAPABILITY_ROOT.parent`，
    会静默返回 `<CODE>` —— 一个看着合理、实则完全错误的路径，
    之后所有 `PROJ / "成片"` 全部指向空目录，而且**不报任何错**。
    """
    env = os.environ.get(_ENV_PROJECT)
    if env:
        return Path(env).expanduser().resolve()

    cfg = CAPABILITY_ROOT / "project.txt"
    if cfg.is_file():
        raw = cfg.read_text(encoding="utf-8").strip()
        if raw and not raw.startswith("#"):
            p = Path(raw).expanduser()
            if not p.is_dir():
                raise RuntimeError(f"{cfg} 指向的目录不存在：{p}")
            return p.resolve()

    guess = CAPABILITY_ROOT.parent
    if (guess / "产线").is_dir():          # 旧布局判据（`产线/` 是项目特有目录）
        return guess

    raise RuntimeError(
        "项目根未定 —— 本仓库是通用产品，不知道自己服务于哪个项目。\n"
        "  任选其一：\n"
        "    · 设环境变量 PRODLINE_PROJECT=<项目根>\n"
        f"    · 或把项目根路径写进 {cfg}（一行，纯文本）"
    )


def soft_root() -> Path:
    """外部软件安装根（本机 `D:\\soft`）。换机换盘只需改这一个环境变量。"""
    return Path(os.environ.get(_ENV_SOFT, r"D:\soft")).expanduser()


PROJ = project_root()
SOFT = soft_root()

# ---- 外部运行时（本机实测可用路径，集中一处便于换代）----
H3_ROOT = Path(os.environ.get("PRODLINE_H3", str(SOFT / "MinimaxH3-ONNX")))
COMFY_ROOT = Path(os.environ.get("PRODLINE_COMFY", str(SOFT / "ComfyUI")))
LATENTSYNC_ROOT = Path(os.environ.get("PRODLINE_LATENTSYNC", str(SOFT / "LatentSync")))
VSR_ROOT = Path(os.environ.get("PRODLINE_VSR", str(SOFT / "vsr")))
CODE_ROOT = Path(os.environ.get("PRODLINE_CODE", r"<CODE>"))     # 自研代码/工具仓
TOOLS_ROOT = Path(os.environ.get("PRODLINE_TOOLS", r"<TOOLS>"))  # 外部素材

# ⚠ ffmpeg 本机有三份，**别按目录名推断**（详见 bootstrap/PATCHES.md）：
#   D:\soft\MinimaxH3-ONNX\.h3-workbench\bin\  ← 产线在用；**全机唯一带 ffprobe 的一份**
#   D:\soft\ffmpeg\                             ← 只有 ffmpeg.exe（实测无 ffprobe.exe）
#   （第三份在 H3 venv 内）
# 实测（2026-09-30）：4 个脚本把 `D:/soft/ffmpeg/ffprobe.exe` 当候选 —— **该文件不存在**，
# 属候选列表里的**死项**（靠后续候选兜住才没出事）。此处如实保留该常量，不擅自"修正"。
FFMPEG_H3 = H3_ROOT / ".h3-workbench" / "bin" / "ffmpeg.exe"
FFPROBE_H3 = H3_ROOT / ".h3-workbench" / "bin" / "ffprobe.exe"
FFMPEG_SOFT = SOFT / "ffmpeg" / "ffmpeg.exe"
FFPROBE_SOFT = SOFT / "ffmpeg" / "ffprobe.exe"      # ⚠ 实测不存在

FFMPEG = FFMPEG_H3        # 产线默认：H3 自带那份（唯一带 ffprobe）
FFPROBE = FFPROBE_H3
PYTHON_QC = LATENTSYNC_ROOT / ".venv" / "Scripts" / "python.exe"   # 图像/口型关（cv2/numpy/insightface）
PYTHON_VSR = VSR_ROOT / ".venv" / "Scripts" / "python.exe"         # 擦字关

# ---- 项目内常用目录 ----
WORKSPACE = PROJ / "产线"          # 运行态工作区（队列/日志/锁/状态）
FILM = PROJ / "成片"
VOICE = PROJ / "配音"
CAST = PROJ / "角色库"
SCENE = PROJ / "场景库"
SCRIPT = PROJ / "编剧"
STORYBOARD = PROJ / "分镜"


def plugin_file(name: str) -> Path:
    """按文件名在 `plugins/*/` 下定位脚本/资源（**跨插件引用的唯一正确写法**）。

    ⚠ 为什么必须有这个（2026-09-30 实测教训）：
    脚本被拆进不同插件目录后，**「同目录假设」全部失效** —— 迁移那一刻起，
    形如 `HERE / "gate_style.py"` 的引用就断了。这类断链有三个恶劣特征：
      ① **静默**：`HERE` 是变量，grep 硬编码路径**抓不到**；
      ② **伪装成正常**：调用处多是 fail-closed / SKIP 分支，
         看起来像"条件不满足"，不像报错；
      ③ **只在真实业务路径暴露**：`--help`、`doctor`、`import` 全都发现不了
         （本项目 `assemble_e1.py` 的装配就是这么被拒的 —— 一次性抓出 5 处）。
    ⇒ **凡跨插件引用，一律走这里；不要写同目录拼接。**

    同名文件多于一个时取路径排序第一个，并跳过 `__pycache__`。
    """
    hits = sorted(p for p in (CAPABILITY_ROOT / "plugins").rglob(name)
                  if "__pycache__" not in p.parts)
    if not hits:
        raise FileNotFoundError(
            f"plugins/ 下找不到 {name!r} —— 跨插件引用失效"
            f"（勿用同目录拼接，改用 proj.plugin_file()）")
    return hits[0]


def describe() -> dict[str, str]:
    return {
        "capability_root": str(CAPABILITY_ROOT),
        "project_root": str(PROJ),
        "soft_root": str(SOFT),
        "h3_root": str(H3_ROOT),
        "ffmpeg": str(FFMPEG),
        "python_qc": str(PYTHON_QC),
    }


if __name__ == "__main__":  # 供人工快速核对
    for k, v in describe().items():
        print(f"{k:16} {v}")
