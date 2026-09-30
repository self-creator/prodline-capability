# -*- coding: utf-8 -*-
"""插件加载器 —— 发现 / 依赖排序 / 挂载 / 卸载。

职责边界（与 Cordis 一致）：加载器**只管**插件的挂载、卸载与依赖关系，
不碰任何业务逻辑。业务全在 `plugins/*/`。

一个插件 = 一个目录 = 一份 `plugin.json` + 一个 `index.py`(apply 入口) + 实现代码。

    plugins/qc-gate/
      plugin.json     ← 元数据与依赖声明（人读，也是加载器读的唯一契约）
      index.py        ← apply(ctx, config)：把本能力注册成服务/命令
      README.md       ← 干什么 / 怎么用 / 边界在哪
      <实现>.py       ← 原样保留的成熟代码

⚠ 依赖解析的两条来源，分清楚：
    `requires`  = **插件级**依赖（我要 qc-gate 插件先挂上）
    `inject`    = **服务级**依赖（我要 paths 服务可用）
  为什么不全用服务级？因为本项目的多数插件是"可执行工具"而非"服务提供者"，
  它们之间没有服务契约，但确有**顺序**契约（如 stage-gates 必须早于 qc-gate 装载，
  后者运行时会 import 前者的 gate_editing）。工具类插件用 `requires` 表达顺序，
  才是诚实的 —— 硬套服务注入会造出假契约。
"""
from __future__ import annotations

import importlib.util
import json
import sys
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from kernel.context import Context, PluginError

PLUGIN_DIR = "plugins"
MANIFEST = "plugin.json"


@dataclass
class PluginMeta:
    name: str
    version: str = "0.0.0"
    title: str = ""
    description: str = ""
    stage: int = 99
    entry: str = "index.py"
    inject: list[str] = field(default_factory=list)
    provides: list[str] = field(default_factory=list)
    requires: list[str] = field(default_factory=list)
    commands: list[dict[str, Any]] = field(default_factory=list)
    status: str = "active"
    tags: list[str] = field(default_factory=list)
    path: Path | None = None

    @property
    def module_name(self) -> str:
        """插件内部模块的前缀，避免不同插件里同名文件互相覆盖。"""
        return "cap_" + self.name.replace("-", "_")

    def to_dict(self) -> dict[str, Any]:
        out = {
            "name": self.name, "version": self.version, "title": self.title,
            "description": self.description, "stage": self.stage,
            "inject": self.inject, "provides": self.provides, "requires": self.requires,
            "commands": self.commands, "status": self.status, "tags": self.tags,
        }
        if self.path:
            out["path"] = str(self.path)
        return out


def discover(root: Path) -> dict[str, PluginMeta]:
    """扫描 `plugins/*/plugin.json`。**读不懂的 manifest 直接报错**，不静默跳过。"""
    found: dict[str, PluginMeta] = {}
    base = root / PLUGIN_DIR
    if not base.is_dir():
        return found
    for child in sorted(base.iterdir()):
        if not child.is_dir():
            continue
        manifest = child / MANIFEST
        if not manifest.exists():
            raise FileNotFoundError(f"插件目录缺 {MANIFEST}: {child}")
        raw = json.loads(manifest.read_text(encoding="utf-8"))
        name = raw.get("name") or child.name
        meta = PluginMeta(
            name=name,
            version=str(raw.get("version", "0.0.0")),
            title=raw.get("title", name),
            description=raw.get("description", ""),
            stage=int(raw.get("stage", 99)),
            entry=raw.get("entry", "index.py"),
            inject=list(raw.get("inject", [])),
            provides=list(raw.get("provides", [])),
            requires=list(raw.get("requires", [])),
            commands=list(raw.get("commands", [])),
            status=raw.get("status", "active"),
            tags=list(raw.get("tags", [])),
            path=child,
        )
        if name in found:
            raise ValueError(f"插件重名: {name}（{found[name].path} 与 {child}）")
        found[name] = meta
    return found


def resolve_order(metas: dict[str, PluginMeta]) -> list[PluginMeta]:
    """按依赖做拓扑排序：`requires`（插件级）优先，同层再按 `stage` 排。

    循环依赖**必须报错**而不是取一个"看起来能跑"的顺序 ——
    隐式的环一旦被静默打断，行为就取决于字典遍历顺序，那是最难查的一类 bug。
    """
    provider_of: dict[str, str] = {}
    for meta in metas.values():
        for service in meta.provides:
            if service in provider_of and provider_of[service] != meta.name:
                raise ValueError(f"服务 {service!r} 被 {provider_of[service]} 与 {meta.name} 同时声称提供")
            provider_of[service] = meta.name

    deps: dict[str, set[str]] = {}
    for meta in metas.values():
        need = {r for r in meta.requires if r in metas}
        need |= {provider_of[s] for s in meta.inject if s in provider_of and provider_of[s] != meta.name}
        missing = [r for r in meta.requires if r not in metas]
        if missing:
            raise ValueError(f"插件 {meta.name} 依赖不存在的插件: {missing}")
        deps[meta.name] = need

    ordered: list[PluginMeta] = []
    pending = dict(metas)
    while pending:
        ready = sorted(
            (m for n, m in pending.items() if not (deps[n] - {x.name for x in ordered})),
            key=lambda m: (m.stage, m.name),
        )
        if not ready:
            cycle = ", ".join(sorted(pending))
            raise ValueError(f"插件依赖成环，无法排序: {cycle}")
        for meta in ready:
            ordered.append(meta)
            pending.pop(meta.name, None)
    return ordered


def load_entry(meta: PluginMeta, *, legacy_root: Path | None = None) -> Any:
    """把插件的 `index.py` 作为模块载入。

    以**文件路径**载入（而非包 import），这样插件目录名可以带连字符（`qc-gate`）
    ——目录名对人可读，模块名对 Python 合法，两者不必互相迁就。
    同时把插件目录与 `legacy_root`（迁移期：老 `产线/` 目录）放进 `sys.path`，
    让插件内部沿用已久的 `sys.path.insert(0, HERE)` 兄弟导入保持有效。
    """
    assert meta.path is not None
    entry = meta.path / meta.entry
    if not entry.exists():
        raise FileNotFoundError(f"插件 {meta.name} 缺入口 {entry}")
    for extra in (meta.path, legacy_root):
        if extra and str(extra) not in sys.path:
            sys.path.insert(0, str(extra))
    spec = importlib.util.spec_from_file_location(f"{meta.module_name}._entry", entry)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法载入 {entry}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def mount(root: Context, metas: Iterable[PluginMeta], *,
          settings: Any = None, legacy_root: Path | None = None) -> dict[str, Any]:
    """挂载插件树。**单个插件失败不拖垮其余的**（源码隔离），失败详情照实回报。

    `settings(name) -> (enabled, config)` 由调用方提供（来自 cordis.toml 分层配置）。
    """
    if settings is None:
        def settings(_name: str) -> tuple[bool, dict[str, Any]]:
            return True, {}

    report: dict[str, Any] = {"mounted": [], "skipped": [], "failed": [], "warnings": []}
    for meta in metas:
        enabled, config = settings(meta.name)
        if not enabled:
            report["skipped"].append(meta.name)
            continue
        if meta.status != "active":
            report["skipped"].append(f"{meta.name}({meta.status})")
            continue
        missing = [s for s in meta.inject if not root.has(s)]
        if missing:
            report["warnings"].append(f"{meta.name}: 声明的 inject 服务尚未提供 {missing}（该插件须自行降级）")
        try:
            module = load_entry(meta, legacy_root=legacy_root)
            root.plugin(module, config)
            report["mounted"].append(meta.name)
        except PluginError as exc:
            report["failed"].append({"plugin": meta.name, "error": str(exc.cause),
                                     "traceback": exc.traceback})
        except BaseException as exc:  # noqa: BLE001 - 载入期任何异常都不该掀翻整棵树
            report["failed"].append({"plugin": meta.name, "error": repr(exc),
                                     "traceback": traceback.format_exc()})
    root.set("loader.report", report)
    return report
