#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""短剧产线能力 —— 统一入口（装配器）

    python capability.py list                   # 这台机器实际会挂载哪些能力
    python capability.py info qc-gate           # 某个能力的元数据与命令
    python capability.py dump-config            # 我到底跑的是哪套配置（分层结果）
    python capability.py doctor                 # 自检：路径 / 运行时 / 插件树健康度
    python capability.py run qc-gate -- --all   # 执行某个能力登记的命令

设计参照 DeepSeek Harness 的装配模型（profile → bundle → patch 分层叠加）：

    cordis.toml         基线装配清单（进 git，团队共享）
    cordis.local.toml   本机覆盖层（不进 git）
    --patch <file.toml> 命令行追加层

    ⚠ 配置分层的最大风险是"以为读的是 A 层，实际生效的是 B 层"，
      所以 `dump-config` 会把**实际生效**的结果与**用到的层**一起打出来。
"""
from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from kernel.config import load_profile, plugin_settings          # noqa: E402
from kernel.context import Context, PluginError                  # noqa: E402
from kernel.loader import discover, mount, resolve_order         # noqa: E402
from services import CORE_SERVICES                               # noqa: E402


def _load_core_services(ctx: Context) -> list[str]:
    """挂载内核自带的核心服务。顺序即依赖顺序（见 services/__init__.py）。"""
    mounted: list[str] = []
    for module_name, _provides, _inject, _requires in CORE_SERVICES:
        path = ROOT / "services" / f"{module_name}.py"
        spec = importlib.util.spec_from_file_location(f"services.{module_name}", path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        try:
            ctx.plugin(module)
            mounted.append(module_name)
        except PluginError as exc:
            print(f"✗ 核心服务 {module_name} 挂载失败：{exc.cause!r}")
    return mounted


def build(patches: list[Path] | None = None, *, quiet: bool = False) -> tuple[Context, dict, dict]:
    """装配整棵插件树。返回 (根 Context, 装配报告, 元数据表)。"""
    profile, layers = load_profile(ROOT, extra_patches=patches)
    ctx = Context(name="root", config=profile)
    core = _load_core_services(ctx)

    paths = ctx.get("paths")
    metas = discover(ROOT)
    ordered = resolve_order(metas)

    def settings(name: str):
        return plugin_settings(profile, name)

    report = mount(ctx, ordered, settings=settings, legacy_root=paths.workspace)
    report["core_services"] = core
    report["layers"] = layers
    report["plugin_meta"] = {m.name: m.to_dict() for m in ordered}
    if not quiet:
        _print_banner(paths, report)
    return ctx, report, {m.name: m for m in ordered}


def _print_banner(paths, report: dict) -> None:
    print(f"· 能力仓库根 : {paths.capability_root}")
    print(f"· 项目根     : {paths.project_root}" + ("  ⚠ 推断值" if paths.assumed else "  （已显式指定）"))
    print(f"· 装配层     : {' → '.join(report['layers']) or '(无 cordis.toml，全部默认启用)'}")
    print(f"· 核心服务   : {len(report['core_services'])} 个 {report['core_services']}")
    print(f"· 已挂载插件 : {len(report['mounted'])} 个")
    if report["skipped"]:
        print(f"· 已跳过     : {report['skipped']}")
    if report["warnings"]:
        for w in report["warnings"]:
            print(f"  ⚠ {w}")
    if report["failed"]:
        for f in report["failed"]:
            print(f"  ✗ {f['plugin']} 挂载失败：{f['error']}")


# --------------------------------------------------------------------------- #
# 子命令
# --------------------------------------------------------------------------- #
def cmd_list(ctx: Context, report: dict, metas: dict, args) -> int:
    cli = ctx.get("cli")
    print(f"{'插件':<16}{'阶段':<6}{'状态':<10}标题")
    print("-" * 88)
    for name, meta in sorted(metas.items(), key=lambda kv: (kv[1].stage, kv[0])):
        state = "已挂载" if name in report["mounted"] else (
            "已跳过" if any(str(s).startswith(name) for s in report["skipped"]) else "未挂载")
        print(f"{name:<16}{meta.stage:<6}{state:<10}{meta.title}")
        if meta.description:
            print(f"{'':<32}{meta.description}")
    commands = cli.commands()
    print()
    print(f"可执行命令 {len(commands)} 个：")
    for name, cmd in sorted(commands.items()):
        print(f"  {name:<20}{cmd.summary}")
        if cmd.example:
            print(f"  {'':<20}例：{cmd.example}")
    return 0


def cmd_info(ctx: Context, report: dict, metas: dict, args) -> int:
    meta = metas.get(args.name)
    if meta is None:
        print(f"✗ 没有名为 {args.name} 的插件。已知：{', '.join(sorted(metas))}")
        return 2
    print(f"插件      : {meta.name}  (v{meta.version})")
    print(f"标题      : {meta.title}")
    print(f"阶段      : {meta.stage}")
    print(f"目录      : {meta.path}")
    print(f"说明      : {meta.description}")
    print(f"provides  : {meta.provides or '—'}")
    print(f"inject    : {meta.inject or '—'}")
    print(f"requires  : {meta.requires or '—'}")
    print(f"状态      : {meta.status}")
    if meta.commands:
        print("命令      :")
        for c in meta.commands:
            print(f"  - {c.get('name')}: {c.get('summary', '')}")
    readme = (meta.path or Path()) / "README.md"
    if readme.exists():
        print("-" * 70)
        print(readme.read_text(encoding="utf-8").strip())
    return 0


def cmd_dump_config(ctx: Context, report: dict, metas: dict, args) -> int:
    import json as _json
    print(f"装配层（按叠加顺序）: {' → '.join(report['layers']) or '(无)'}")
    print("-" * 70)
    print(_json.dumps(ctx.config, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def cmd_doctor(ctx: Context, report: dict, metas: dict, args) -> int:
    paths = ctx.get("paths")
    problems: list[str] = []
    notes: list[str] = []
    print("== 路径 ==")
    for key, value in paths.describe().items():
        print(f"  {key:<16}{value}")
    # 路径探测结果分两档：**真问题**（缺文件/缺工具）与**只是说明**（推断值）。
    # 把"推断值"报成问题会让 doctor 恒返非 0 —— 那是"把判不定的事报成 FAIL"的翻版。
    for issue in paths.probe():
        (notes if "推断值" in issue else problems).append(issue)

    print("== 插件树 ==")
    print(f"  已挂载 {len(report['mounted'])} / 跳过 {len(report['skipped'])} / 失败 {len(report['failed'])}")
    for f in report["failed"]:
        problems.append(f"插件 {f['plugin']} 挂载失败：{f['error']}")
    for w in report["warnings"]:
        problems.append(w)

    print("== 生产互斥 ==")
    locks = ctx.get("locks")
    running, why = locks.production_running()
    print(f"  队列在跑: {running}  （{why}）")
    print(f"  .keeper_lock: {locks.keeper.describe()}")

    # ---- 工作流验证：**"没验证"必须看得见**（2026-10-01 V2 三模型复检一致指出）----
    # 旧设计里"找不到工作流插件就静默跳过" = 闸门可被静默关掉（fail-open）。
    # 现在的约定：跳过就留痕（`flow.verify_missing`），**这里必须把它报出来** ——
    # 否则"留了痕但没人看"等于没留。
    print("== 工作流验证 ==")
    try:
        ev = ctx.get("events")
        rows = ev.read() if ev else []
        missing = [r for r in rows if r.get("event") == "flow.verify_missing"]
        bad = [r for r in rows if r.get("event") == "verify.error"]
        if missing:
            last = missing[-1]
            print(f"  ⚠ {len(missing)} 次「完成即验证」**未执行**"
                  f"（最近 {last.get('ts')}　阶段 {last.get('stage')}　{last.get('reason')}）")
            problems.append(
                f"工作流验证有 {len(missing)} 次未执行 —— 那几批产物**没验证过**就流向了人前")
        else:
            print("  · 无「未执行的验证」记录")
        if bad:
            print(f"  ⚠ {len(bad)} 次订阅者异常（详见事件日志）")
            problems.append(f"工作流订阅者异常 {len(bad)} 次")
    except Exception as exc:                                  # noqa: BLE001
        print(f"  · 事件服务不可用（{type(exc).__name__}）—— 无法查「未执行的验证」")
        problems.append("事件服务不可用 → 无法确认「完成即验证」是否真的执行过")

    print("== 结论 ==")
    for n in notes:
        print(f"  · {n}")
    if problems:
        for p in problems:
            print(f"  ⚠ {p}")
        return 1
    print("  ✓ 未发现问题")
    return 0


def cmd_run(ctx: Context, report: dict, metas: dict, args) -> int:
    return ctx.get("cli").run(args.command, list(args.rest))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="capability.py", description="短剧产线能力装配器")
    parser.add_argument("--patch", action="append", default=[], metavar="TOML",
                        help="追加配置覆盖层（可多次；等同 dsh 的 --patch）")
    parser.add_argument("--quiet", action="store_true", help="不打装配横幅")
    sub = parser.add_subparsers(dest="action", required=True)

    sub.add_parser("list", help="列出能力与命令")
    p_info = sub.add_parser("info", help="看某个能力的详情")
    p_info.add_argument("name")
    sub.add_parser("dump-config", help="打印实际生效的配置与用到的层")
    sub.add_parser("doctor", help="自检路径/运行时/插件树")
    p_run = sub.add_parser("run", help="执行某个能力登记的命令")
    p_run.add_argument("command")
    p_run.add_argument("rest", nargs=argparse.REMAINDER)

    args = parser.parse_args(argv)
    patches = [Path(p) for p in args.patch]
    ctx, report, metas = build(patches, quiet=args.quiet)

    handlers = {"list": cmd_list, "info": cmd_info, "dump-config": cmd_dump_config,
                "doctor": cmd_doctor, "run": cmd_run}
    try:
        return handlers[args.action](ctx, report, metas, args)
    finally:
        ctx.emit("capability.shutdown")
        ctx.dispose()


if __name__ == "__main__":
    sys.exit(main())
