# -*- coding: utf-8 -*-
"""项目根与外部运行时的**底层唯一定义处** —— 供"走不了 cordis"的独立脚本导入。

── 为什么需要它 ─────────────────────────────────────────────────
`plugins/` 下有 40+ 个脚本是**独立运行**的：由队列进程以子进程方式拉起
（`python h3_shot.py --shot ...`），拿不到 `ctx.paths` 服务。于是它们各自把
项目根写死在文件头 —— 2026-09-30 实测 **42 个文件**。

后果是**装机能力被架空**：`bootstrap` 能把外部依赖装回来，但换一台机器后
这 42 个脚本仍指向旧路径 —— **软件装回来了，队列却跑不动**。

── 零硬编码约定（2026-10-01）────────────────────────────────────
本仓库是**通用产品**：既不假设自己住在哪个项目里，也**不写死任何本机盘符**。
所有"外部根"都必须由使用方显式给定：

    环境变量（优先级最高）
      → 仓库根 `host.toml` 的 `[paths]`（使用方配置，**不进 git**）
      → `project.txt`（简化形式，只给项目根）
      → 兼容旧布局（本仓库恰在 `<项目根>/<旧目录名>/`，**带判据**）
      → **报错**

⭐ 最后一步的"报错"是**故意的**（fail-closed）。路径错了不会有人当场发现，
   而"看着合理、实则全错"的路径（例如静默返回上一级目录）会一路传到成片环节才暴露 ——
   这类**假绿**是本项目反复踩过的坑。**宁可不猜，也不返回一个可能错的路径。**

⚠ 本模块会被产线**各个 venv 的解释器** import（QC 关跑在 **Python 3.10** 上），
  故**必须零依赖**：不 import 第三方、不用 3.11+ 才有的标准库。实测踩过 ——
  一度改用 `tomllib` 读配置，两个回归测试当场失败。

── 与 services/paths.py 的分工（**避免再造一套真相源**）────────
    proj.py            = 底层：纯函数、零依赖、任何脚本都能 import 它
    services/paths.py  = 服务层：读 cordis 配置覆写，**默认值取自本模块**
    两边的配置读取都走 `hostcfg.py`（避免各写一份解析而漂移）。
"""
from __future__ import annotations

import os
from pathlib import Path

import hostcfg as _cfg

# 本文件固定位于能力仓库根 —— 这是唯一的位置假设
CAPABILITY_ROOT = Path(__file__).resolve().parent

_ENV_H3 = "PRODLINE_H3"
_ENV_COMFY = "PRODLINE_COMFY"
_ENV_LATENTSYNC = "PRODLINE_LATENTSYNC"
_ENV_VSR = "PRODLINE_VSR"

HOST_CFG = _cfg.HOST_CFG
PROJECT_TXT = _cfg.PROJECT_TXT

# 配置的**读取**在 hostcfg.py（零依赖、不 raise）；**态度**在这里（fail-closed）。
# 拆开的理由：bootstrap 需要"容错读"（换机早期项目还没到位也得能跑起来报缺什么），
# 本模块需要"缺就报错"。两者共用一种态度，必然牺牲其中一边。
host_paths = _cfg.host_paths


def _require(key: str, what: str) -> Path:
    """取一个**必需**的外部根。给定不了就报错 —— 不猜、也不用默认值兜。"""
    env, cfg_key = _cfg.KEYS[key]
    raw = _cfg.setting(env, cfg_key)
    if not raw:
        raise RuntimeError(
            f"{what}未定 —— 本仓库是通用产品，不写死任何本机盘符。\n"
            f"  任选其一：\n"
            f"    · 设环境变量 {env}=<路径>\n"
            f"    · 或写进 {HOST_CFG} 的 [paths]，键名 {cfg_key}\n"
            f"      （示例见 {HOST_CFG.name}.example）"
        )
    return Path(raw).expanduser()


def project_root() -> Path:
    """项目根 —— 显式优先于推断。

    ⚠ 末条"报错"是**故意 fail-closed**：迁移后若仍无条件
    `return CAPABILITY_ROOT.parent`，会静默返回一个**看着合理、实则完全错误**的路径，
    之后所有 `PROJ / "成片"` 全部指向空目录，而且不报任何错。
    """
    raw = _cfg.project_setting()
    if raw:
        p = Path(raw).expanduser()
        if not p.is_dir():
            raise RuntimeError(
                f"项目根不存在：{p}\n"
                f"  （来自环境变量 {_cfg.PROJECT_ENV}、{HOST_CFG.name} 或 {PROJECT_TXT.name}）")
        return p.resolve()

    legacy = _cfg.legacy_project_root()
    if legacy:
        return legacy

    raise RuntimeError(
        "项目根未定 —— 本仓库是通用产品，不知道自己服务于哪个项目。\n"
        "  任选其一：\n"
        f"    · 设环境变量 {_cfg.PROJECT_ENV}=<项目根>\n"
        f"    · 或把项目根写进 {PROJECT_TXT}（一行纯文本）\n"
        f"    · 或写进 {HOST_CFG} 的 [paths]，键名 project_root"
    )


# ---- 四个外部根（全部必需，缺失即报错）----
PROJ = project_root()
SOFT = _require("soft", "软件安装根")
CODE_ROOT = _require("code", "自研代码根")        # 自研代码/工具仓
TOOLS_ROOT = _require("tools", "外部素材根")      # 外部素材

# ---- 外部运行时（**由 SOFT 派生**，目录名是软件名、不是本项目特有）----
H3_ROOT = Path(os.environ.get(_ENV_H3, str(SOFT / "MinimaxH3-ONNX")))
COMFY_ROOT = Path(os.environ.get(_ENV_COMFY, str(SOFT / "ComfyUI")))
LATENTSYNC_ROOT = Path(os.environ.get(_ENV_LATENTSYNC, str(SOFT / "LatentSync")))
VSR_ROOT = Path(os.environ.get(_ENV_VSR, str(SOFT / "vsr")))

# ⚠ ffmpeg 本机有三份，**别按目录名推断**（详见 bootstrap/PATCHES.md）：
#   <H3_ROOT>/.h3-workbench/bin/   ← 产线在用；**全机唯一带 ffprobe 的一份**
#   <SOFT>/ffmpeg/                 ← 只有 ffmpeg.exe（实测无 ffprobe.exe）
#   （第三份在 H3 venv 内）
# 实测（2026-09-30）：4 个脚本把 `<SOFT>/ffmpeg/ffprobe.exe` 当候选 —— **该文件不存在**，
# 属候选列表里的**死项**（靠后续候选兜住才没出事）。此处如实保留该常量，不擅自"修正"。
FFMPEG_H3 = H3_ROOT / ".h3-workbench" / "bin" / "ffmpeg.exe"
FFPROBE_H3 = H3_ROOT / ".h3-workbench" / "bin" / "ffprobe.exe"
FFMPEG_SOFT = SOFT / "ffmpeg" / "ffmpeg.exe"
FFPROBE_SOFT = SOFT / "ffmpeg" / "ffprobe.exe"      # ⚠ 实测不存在

FFMPEG = FFMPEG_H3        # 产线默认：H3 自带那份（唯一带 ffprobe）
FFPROBE = FFPROBE_H3
PYTHON_QC = LATENTSYNC_ROOT / ".venv" / "Scripts" / "python.exe"   # 图像/口型关（cv2/numpy/insightface）
PYTHON_VSR = VSR_ROOT / ".venv" / "Scripts" / "python.exe"         # 擦字关

# ---- 项目内常用目录（**产品侧契约**：能力仓库按这套约定找项目内容）----
WORKSPACE = PROJ / "产线"          # 运行态工作区（队列/日志/锁/状态）
PROJECT_DATA = WORKSPACE / "_project_data"   # 内容本体（角色表/槽位表/台词…）
FILM = PROJ / "成片"
VOICE = PROJ / "配音"
CAST = PROJ / "角色库"
SCENE = PROJ / "场景库"
SCRIPT = PROJ / "编剧"
STORYBOARD = PROJ / "分镜"


# ---- 项目内容：角色表 ---------------------------------------------------------
# ⭐ 为什么要有这一段（2026-10-01）：
#   能力仓库里曾有**角色名写死在代码里**（`HUMAN = {"主角名", ...}`、`--char` 的默认值、
#   参考图路径…）。那让"通用产品"再次退化成"某部剧的私有脚本" —— 换剧就得改代码。
#   现在能力侧**只负责按名查表**，"有哪些角色"由项目侧 `_project_data/cast.json` 给定。
#
# ⚠ 读不到时返回 `{}`（**不 raise、不猜**）：它可能在换机早期尚未到位，而本模块被
#   几十个脚本 import —— 在那里抛异常会把「项目配置没准备好」伪装成「脚本坏了」。
#   需要角色的调用方自己判空并给出**可读的报错**（fail-closed 留给调用方）。
_CAST_CACHE: dict | None = None


def cast(refresh: bool = False) -> dict:
    """项目侧角色表（`<项目根>/产线/_project_data/cast.json`）；取不到 → `{}`。"""
    global _CAST_CACHE
    if _CAST_CACHE is not None and not refresh:
        return _CAST_CACHE
    p = PROJECT_DATA / "cast.json"
    try:
        import json
        _CAST_CACHE = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except Exception:                                  # noqa: BLE001
        _CAST_CACHE = {}
    return _CAST_CACHE


def cast_names(kind: str) -> list[str]:
    """`kind` ∈ {human, beast} → 该类型的角色名列表（取不到 → 空列表）。"""
    return list(cast().get("kind", {}).get(kind, []))


def cast_default(kind: str) -> str | None:
    """该类型的默认角色名（供 `--char` 的默认值用）；取不到 → None。"""
    return cast().get("defaults", {}).get(kind)


def cast_tier() -> dict[str, str]:
    """角色 → 出场级（lead / support / silhouette）。"""
    return dict(cast().get("tier", {}))


def cast_refs(name: str | None = None) -> list[Path]:
    """角色的参考图（**绝对路径**）；`name=None` 取该类型默认角色。"""
    d = cast().get("refs", {})
    if name is None:
        name = cast_default("beast")
    return [PROJ / r for r in d.get(name or "", [])]


def cast_probe(key: str, default=None):
    """一次性探针的项目侧样本（如 `watermark_samples` / `ref2va_probe`）。"""
    return cast().get("probes", {}).get(key, default)


def require_cast(*, need: tuple[str, ...] = ("kind",), why: str = "") -> dict:
    """**fail-closed** 版角色表：缺关键字段就**抛错**，不返回 `{}`。

    ⚠ 为什么必须有它（2026-10-01 三模型交叉复检**一致**指出，属真缺口）：
      判据类调用方（身份门禁 / 参考图体检 / 配音定角）拿到**空表**后如果继续往下走，
      会产出**空过（vacuous pass）** —— "没有可判的对象"被当成"判定通过"。
      这是最隐蔽的一种假绿：**报告是绿的，但它根本没判**。

      旧写法把 fail-closed 押在"几十个调用方各自记得判空"上 —— 那是**不可审计**的
      （复检原话：把 fail-closed 押在未审计的调用方上）。
      ⇒ 判据类调用方一律用本入口；**给默认值/展示**类调用方仍用 `cast()`。
    """
    d = cast()
    miss = [k for k in need if not d.get(k)]
    if miss:
        raise SystemExit(
            f"✗ 角色表缺 {'/'.join(miss)}（`{PROJECT_DATA / 'cast.json'}`）"
            f"→ 判据无法成立，**fail-closed**（空数据下的 PASS 是假绿）"
            + (f"　（{why}）" if why else ""))
    return d


_DATA_CACHE: dict[str, dict] = {}


def project_data(name: str) -> dict:
    """项目侧**内容包** `<项目根>/产线/_project_data/<name>.json`；取不到 → `{}`。

    与 `cast()` 同源同态度：读不到就返回空，由调用方给出可读报错。
    """
    if name not in _DATA_CACHE:
        import json
        p = PROJECT_DATA / f"{name}.json"
        try:
            _DATA_CACHE[name] = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
        except Exception:                                  # noqa: BLE001
            _DATA_CACHE[name] = {}
    return _DATA_CACHE[name]


def require_data(name: str, *, why: str = "") -> dict:
    """**fail-closed** 版 `project_data`：**缺就抛**。

    与 `require_cast` 同一条理由：判据类的调用方拿到空数据会**空过**。
    展示类 / 有合理默认值的调用方继续用 `project_data()`。
    """
    d = project_data(name)
    if not d:
        raise SystemExit(
            f"✗ 缺项目数据包 `{name}`（`{PROJECT_DATA / (name + '.json')}`）"
            f"→ 判据无法成立，**fail-closed**（空数据下的 PASS 是假绿）"
            + (f"　（{why}）" if why else ""))
    return d


def plugin_file(name: str) -> Path:
    """按文件名在 `plugins/*/` 下定位脚本/资源（**跨插件引用的唯一正确写法**）。

    ⚠ 为什么必须有这个（2026-09-30 实测教训）：
    脚本被拆进不同插件目录后，**「同目录假设」全部失效** —— 迁移那一刻起，
    形如 `HERE / "gate_style.py"` 的引用就断了。这类断链有三个恶劣特征：
      ① **静默**：`HERE` 是变量，grep 硬编码路径**抓不到**；
      ② **伪装成正常**：调用处多是 fail-closed / SKIP 分支，
         看起来像"条件不满足"，不像报错；
      ③ **只在真实业务路径暴露**：`--help`、`doctor`、`import` 全都发现不了。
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
        "code_root": str(CODE_ROOT),
        "tools_root": str(TOOLS_ROOT),
        "h3_root": str(H3_ROOT),
        "ffmpeg": str(FFMPEG),
        "python_qc": str(PYTHON_QC),
    }


if __name__ == "__main__":  # 供人工快速核对
    for k, v in describe().items():
        print(f"{k:16} {v}")
