# -*- coding: utf-8 -*-
"""装配清单（profile）—— 对齐 dsh 的 "profile / bundle / patch" 分层。

dsh 里，一个运行中的实例是**按顺序叠加出来的插件树**：

    profile  →  bundle  →  cordis.patch.yml  →  --patch 覆盖层

本文件是等价的 Python 版，用 TOML（标准库 `tomllib`，**零第三方依赖**）：

    cordis.toml          基线装配清单（进 git，团队共享）
    cordis.local.toml    本机覆盖层（不进 git，只影响这台机器）—— 等同 dsh 的 cordis.patch.yml

覆盖规则是**深合并**：`[plugins.qc-gate] enabled = false` 只关掉这一个插件，
其余插件与它们的 config 原样保留。任何一项都能在配置层被换掉，而不用改插件源码
—— 这就是"可插拔"的实际含义。
"""
from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

BASE_NAME = "cordis.toml"
LOCAL_NAME = "cordis.local.toml"


def _deep_merge(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    """递归合并：同名字典继续下钻，其余类型由 overlay 覆盖。"""
    out = dict(base)
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def load_toml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("rb") as fh:
        return tomllib.load(fh)


def load_profile(root: Path, *, extra_patches: list[Path] | None = None) -> tuple[dict[str, Any], list[str]]:
    """按分层顺序叠加出**这台机器实际会启动的装配清单**，并返回用到的层列表。

    返回的层列表会打进 `capability.py dump-config`，让"我到底跑的是哪套配置"可查 ——
    配置分层最大的风险是"以为读的是 A 层，实际生效的是 B 层"。
    """
    layers: list[str] = []
    profile = load_toml(root / BASE_NAME)
    if profile:
        layers.append(BASE_NAME)
    local = root / LOCAL_NAME
    if local.exists():
        profile = _deep_merge(profile, load_toml(local))
        layers.append(LOCAL_NAME)
    for patch in extra_patches or []:
        if patch.exists():
            profile = _deep_merge(profile, load_toml(patch))
            layers.append(patch.name)
    return profile, layers


def plugin_settings(profile: dict[str, Any], name: str) -> tuple[bool, dict[str, Any]]:
    """取某个插件的 (是否启用, config)。缺省视为启用且无 config。"""
    entry = (profile.get("plugins") or {}).get(name)
    if entry is None:
        return True, {}
    if not isinstance(entry, dict):
        return bool(entry), {}
    enabled = bool(entry.get("enabled", True))
    config = {k: v for k, v in entry.items() if k != "enabled"}
    return enabled, config
