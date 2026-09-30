# -*- coding: utf-8 -*-
"""使用方配置的**读取**（零依赖、不 raise、不猜）。

── 为什么单独一个模块 ────────────────────────────────────────────
有两类使用方，对"配置缺失"的态度**必须不同**：

  · `proj.py`   → **fail-closed**：缺配置就报错。
                  一个错路径会一路传到成片环节才暴露，比报错危险得多。
  · `bootstrap` → **容错**：换机早期项目内容可能还没到位，
                  它必须能跑起来把"缺什么"报出来，而不是自己先崩掉
                  （先崩 = 失去诊断能力，而那正是最需要它的时候）。

若把这个判断塞进 proj.py，两类使用方就得共用一种态度 —— 于是要么 proj 变得爱猜
（危险），要么 bootstrap 在换机时先挂（没诊断）。
**所以这里只放"读"，"态度"留给各自的调用方。**

── 配置文件 ────────────────────────────────────────────────────
    host.toml     `[paths]` 段：project_root / soft_root / code_root / tools_root
    project.txt   简化形式：一行纯文本，只给**项目根**
    两者都**不进 git**（属使用方配置，每台机器可能不同）
    环境变量优先级最高：PRODLINE_PROJECT / PRODLINE_SOFT / PRODLINE_CODE / PRODLINE_TOOLS
"""
from __future__ import annotations

import os
from pathlib import Path

CAPABILITY_ROOT = Path(__file__).resolve().parent
HOST_CFG = CAPABILITY_ROOT / "host.toml"
PROJECT_TXT = CAPABILITY_ROOT / "project.txt"

_CACHE: dict | None = None

# 语义键 → (环境变量, host.toml 键)
KEYS: dict[str, tuple[str, str]] = {
    "soft": ("PRODLINE_SOFT", "soft_root"),
    "code": ("PRODLINE_CODE", "code_root"),
    "tools": ("PRODLINE_TOOLS", "tools_root"),
}
PROJECT_ENV, PROJECT_KEY = "PRODLINE_PROJECT", "project_root"


def parse(text: str) -> dict:
    """极简 TOML 子集：只认 `[section]` 与 `key = "value"`（`#` 起注释）。

    ⚠ **不用标准库 `tomllib`**：本模块会被产线**各个 venv 的解释器** import
      （QC 关跑在 LatentSync 的 **Python 3.10** 上），而 `tomllib` 是 3.11+ 才有的。
      零依赖是硬要求 —— 2026-10-01 实测踩过：改用 tomllib 后两个回归测试直接失败。
      已知限制：值里含 `#` 会被当注释截断（路径配置里不会出现，够用）。
    """
    data: dict = {}
    cur: dict | None = None
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            cur = data.setdefault(line[1:-1].strip(), {})
            continue
        if "=" not in line:
            continue
        k, _, v = line.partition("=")
        k, v = k.strip(), v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        (cur if cur is not None else data.setdefault("", {}))[k] = v
    return data


def host_paths() -> dict:
    """`host.toml` 的 `[paths]`。文件不存在 / 读不了 → 空 dict（**不报错**）。"""
    global _CACHE
    if _CACHE is None:
        _CACHE = {}
        if HOST_CFG.is_file():
            try:
                _CACHE = dict(parse(HOST_CFG.read_text(encoding="utf-8")).get("paths") or {})
            except OSError:
                _CACHE = {}
    return _CACHE


def setting(env: str, key: str) -> str | None:
    """显式来源：环境变量 → host.toml。都没有 → None。"""
    v = os.environ.get(env)
    if v:
        return v
    v = host_paths().get(key)
    return str(v) if v else None


def project_setting() -> str | None:
    """项目根：环境变量 → host.toml → `project.txt`（简化形式）。都没有 → None。"""
    v = setting(PROJECT_ENV, PROJECT_KEY)
    if v:
        return v
    if PROJECT_TXT.is_file():
        try:
            text = PROJECT_TXT.read_text(encoding="utf-8").strip()
        except OSError:
            return None
        if text and not text.startswith("#"):
            return text
    return None


def legacy_project_root() -> Path | None:
    """兼容旧布局：本仓库恰是 `<项目根>/` 下的一个子目录。**带判据** —— 上一级真有 `产线/` 才算。

    ⚠ 不无条件取上一级：那样迁到 `code/` 后会静默返回 `code/`（看着合理、实际全错）。

    ⚠⭐ **2026-10-01 从"静默回退"改成"显式警告"**（三模型交叉复检指出）：
      旧布局探测本质是**猜**。磁盘上残留一份旧的「项目内子目录」副本时，
      从那份副本运行会**静默**认定"项目根 = 它的上一级"—— 于是改动写进旧库，
      而新库看起来一切正常（**假绿**）。
      猜错的路径比报错危险 ⇒ 命中旧布局就**打印醒目警告**，并提示改用显式配置。
      （判据仍是"上一级真有 `产线/`"，不改分支，只把"沉默"变成"说出来"。）
    """
    guess = CAPABILITY_ROOT.parent
    if not (guess / "产线").is_dir():
        return None
    import sys
    print(
        "⚠⚠ 项目根是**按旧布局推断**的（本仓库位于 `<项目根>/` 的子目录下）：\n"
        f"     {guess}\n"
        "     磁盘上若还存在同名的旧副本，可能绑到了**过期的那一份**。\n"
        f"     请显式指定：环境变量 {PROJECT_ENV}=<项目根>，或写进 project.txt。",
        file=sys.stderr)
    return guess


def resolve(key: str) -> Path | None:
    """按语义键取路径 —— 供 **bootstrap 这类容错使用方**。

    key ∈ {"project", "soft", "code", "tools"}；取不到 → **None**（不猜一个路径兜底）。
    ⚠ 这里只判"拿没拿到"，不判"目录存不存在" —— soft/code 在换机早期本来就还没装。
       项目根是唯一例外：它必须是已存在的目录才算数。
    """
    if key == "project":
        raw = project_setting()
        if raw:
            p = Path(raw).expanduser()
            return p if p.is_dir() else None
        return legacy_project_root()
    if key not in KEYS:
        raise KeyError(f"未知语义键: {key!r}（可选 {'/'.join(KEYS)} / project）")
    env, cfg = KEYS[key]
    raw = setting(env, cfg)
    return Path(raw).expanduser() if raw else None
