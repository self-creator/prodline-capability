# -*- coding: utf-8 -*-
"""drama_ext 的公共配置读取 ——「内容外置」范式的落点。

═══ 唯一真源 ═══
配置在**项目侧**：`<项目根>/产线/_project_data/drama_ext.json`。
本模块只负责读；**文件不存在 ⇒ 返回空配置**，各模块按空配置走**缺省行为**。

这条「缺省值守恒」是本插件不打扰既有项目的全部依据：
不给配置 = 拿到和今天一模一样的行为。

═══ 为什么配置不能进能力仓库 ═══
"3D 国漫"的画风串、哪些角色没有脸、哪些镜头必须有字 —— 这些是**某一部剧的内容**，
不是能力。进仓库就变成"换剧要改代码"，而这正是仓库 README 明令要避免的。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

CFG_NAME = "drama_ext.json"


def _import_proj():
    """向上找 proj.py（路径真相源）。机器路径**不写死在本仓库**。"""
    for p in Path(__file__).resolve().parents:
        if (p / "proj.py").exists():
            if str(p) not in sys.path:
                sys.path.insert(0, str(p))
            import proj
            return proj
    return None


def project_root() -> Path:
    env = os.environ.get("PRODLINE_PROJECT")
    if env:
        return Path(env)
    proj = _import_proj()
    if proj is not None:
        return Path(proj.PROJ)
    raise RuntimeError("无法确定项目根：请设 PRODLINE_PROJECT 环境变量")


def workspace() -> Path:
    proj = _import_proj()
    if proj is not None:
        return Path(proj.WORKSPACE)
    return project_root() / "产线"


def project_data() -> Path:
    proj = _import_proj()
    if proj is not None:
        return Path(proj.PROJECT_DATA)
    return workspace() / "_project_data"


def cfg_path() -> Path:
    return project_data() / CFG_NAME


def cfg() -> dict:
    """读项目侧配置；不存在/损坏 ⇒ {}（缺省值守恒）。"""
    p = cfg_path()
    if not p.exists():
        return {}
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


# ---- 各模块的缺省值（改这里等于改所有没给配置的项目，务必保守）----
DEFAULTS = {
    # 画风态：与 stage-gates/gate_style.py 现有三态一致
    "style_states": ["cartoon", "legacy_realistic", "experiment"],
    # 无脸角色（例：`<角色A>` 上半脸不建模 / `<角色B>` 完全无脸）
    # ⚠ 真实名单只在项目侧配置里，能力仓库一律用占位 —— 角色名是内容。
    "faceless_chars": [],
    # 运动量：产线 assemble_e1.py 的既有口径
    "max_still_sec": 2.0,
    "window_sec": 3.0,
    "still_motion_thr": 0.004,      # 归一化帧差均值低于此 = 静止
    "cv_zoompan_thr": 0.35,         # 网格运动变异系数低于此 = 疑似单层推拉（不计入合格）
    # 显存守卫
    "gpu_busy_mib": 1024,
}


def get(key: str):
    return cfg().get(key, DEFAULTS.get(key))
