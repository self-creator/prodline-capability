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

    # ---- 工作流验证：**"没验证"必须看得见**（2026-10-01 V2/V3 三模型复检）----
    # V2：旧设计里"找不到工作流插件就静默跳过" = 闸门可被静默关掉（fail-open）
    #     ⇒ 约定"跳过就留痕"，并且**这里必须报出来**（留了痕没人看 = 没留）。
    # V3（三家一致）：留痕这件事本身还有三处没闭合，本段就是它们的封口：
    #     ① **读不到 ≠ 没坏消息**：日志不存在/读不动时若返回"零条"，
    #        这段就会打印"无「未执行的验证」" —— 正是"空数据下的假绿"。
    #     ② **证据黑洞**：写入方与读取方各算各的路径 ⇒ 留了痕却永远查不到。
    #     ③ **有意图无结果**：只留"未执行"记录还不够，那条记录也在产出方控制流里；
    #        故改成"意图先落、结果后补"，这里判配对。
    print("== 工作流验证 ==")
    flow_mod = None
    try:
        ev = ctx.get("events")
        if ev is None:
            raise RuntimeError("events 服务未挂载")
        rows, diag = ev.read_report()
        state = diag.get("state")

        # ⭐ 交叉断言：**插件侧**算出的日志路径必须与服务侧是同一个文件
        try:
            import importlib.util as _ilu
            fp = paths.capability_root / "plugins" / "pipeline-flow" / "flow.py"
            spec = _ilu.spec_from_file_location("_flow_doctor", fp)
            flow_mod = _ilu.module_from_spec(spec)
            spec.loader.exec_module(flow_mod)
            p_path = flow_mod.event_log_path()
            if str(p_path) != str(ev.path):
                problems.append(
                    f"事件日志路径**不一致**（插件侧 {p_path} ≠ 服务侧 {ev.path}）"
                    f"→ **证据黑洞**：留了痕也永远查不到")
            else:
                print(f"  日志路径一致 : {ev.path}")
        except Exception as exc:                              # noqa: BLE001
            problems.append(f"无法加载工作流引擎以核对事件日志路径：{type(exc).__name__}: {exc}")

        # ① 读的状态先判 —— **不能把"读不到"读成"没问题"**
        if state == "UNREADABLE":
            problems.append(f"事件日志**读不动**（{diag.get('error')}）→ "
                            f"无法确认「完成即验证」是否真的执行过（fail-closed）")
        elif state == "ABSENT":
            notes.append("事件日志尚不存在 → 本项**无法佐证**任何验证发生过"
                         "（不得读作没有未执行的验证）")
        if diag.get("bad_lines"):
            problems.append(f"事件日志有 {diag['bad_lines']} 行**无法解析**"
                            f"（被截断或被改过？）→ 证据链不完整")
        print(f"  日志状态   : {state}（{diag.get('lines', 0)} 行，"
              f"坏行 {diag.get('bad_lines', 0)}）")

        missing = [r for r in rows if r.get("event") == "flow.verify_missing"]
        bad = [r for r in rows if r.get("event") == "verify.error"]
        if missing:
            # 按原因归类 —— 混成一团时排障得靠猜（V3 混元/DeepSeek/GLM 均提到）。
            kinds: dict[str, int] = {}
            for r in missing:
                why = str(r.get("reason") or "")
                key = ("缺插件" if "缺工作流插件" in why else
                       "缺能力仓库根" if "能力仓库根" in why else
                       "加载/调用异常" if "异常" in why else "其他")
                kinds[key] = kinds.get(key, 0) + 1
            detail = "、".join(f"{k}×{v}" for k, v in sorted(kinds.items()))
            last = missing[-1]
            print(f"  ⚠ {len(missing)} 次「完成即验证」**未执行**（{detail}）")
            print(f"      最近：{last.get('ts')}　阶段 {last.get('stage')}　{last.get('reason')}")
            problems.append(f"工作流验证有 {len(missing)} 次未执行（{detail}）"
                            f"—— 那几批产物**没验证过**就流向了人前")
        if bad:
            print(f"  ⚠ {len(bad)} 次订阅者异常（详见事件日志）")
            problems.append(f"工作流订阅者异常 {len(bad)} 次")

        # ② **意图 ↔ 结果配对**：三类异常全报，不只"有开始无结果"
        #    ⭐ V3 只覆盖了"有意图无结果"；**V4 复检（DeepSeek / GLM）**补出另两类：
        #      "有结果无意图"（意图写失败/日志被截断 ⇒ 配对链断了，会**静默消失**）
        #      与"编号碰撞"（同一编号挂多个结果 ⇒ "配对成功"是**假绿**）。
        if flow_mod is not None:
            anomalies = flow_mod.event_anomalies()
            # ⭐ 第五轮复检（DeepSeek）：`duplicate_*` 已由"警告"升为**硬失败** ——
            #   编号碰撞时配对结论不可信，"报而不阻断 = 有噪音的放行"。
            #   ⇒ 这里改按**判据自己的 severity 字段**分流，而不是在调用方再抄一份名单
            #     （名单抄两份，早晚会有一次只改了其中一份）。
            hard = [a for a in anomalies if a.get("severity") == "hard"]
            soft = [a for a in anomalies if a.get("severity") != "hard"]
            for a in hard:
                last = f"（最近 {a.get('ts')} 阶段 {a.get('stage')}"
                if a["kind"] == "unfinished":
                    last += f"，{a.get('age_hours')} 小时前）"
                else:
                    last += "）"
                print(f"  ⚠ 证据链异常 [{a['kind']}] ×{1}{last}：{a.get('why')}")
                # ⚠ 只有 unfinished 是"产物状态未知"；orphan_result 是"过程记录残缺"。
                problems.append(f"证据链异常 {a['kind']}：{a.get('why')}")
            for a in soft:
                print(f"  ⚠ 证据链可疑 [{a['kind']}]：{a.get('why')}")
                problems.append(f"证据链可疑 {a['kind']}：{a.get('why')}")
            if not hard and not soft:
                print("  · 证据链无异常（无未执行的验证 / 无孤儿结果 / 无编号碰撞）")

            # ②b **宽限期内、尚未有结果**的意图：信息级列出 + **卡住时长可见**。
            #    ⭐ V4 复检（DeepSeek/GLM）：固定宽限期两头都会错 ——
            #      跑很久的阶段被假红，被杀时又晚发现。⇒ 让它**可见**，
            #      而不是靠把阈值调大来掩盖。
            #    ⭐ 第五轮复检（DeepSeek）：只"列出"不够，要报出**到底等了多久**。
            #    ⚠ 刻意**不**把"超过宽限期一半"计入 problems（那会改 rc）：
            #      "在宽限期内"按定义就是"我们已约定这属正常"，再据此报红
            #      等于把上一轮刚消掉的**假红灯**重新装回来。
            #      故这里的定位是**可观测**（每次体检都打印具体时长），
            #      而"真的卡住"由 `unfinished`（超过宽限期）硬失败承接。
            pend = flow_mod.pending_intents()
            if pend:
                g = flow_mod.intent_grace_hours()
                longest = flow_mod.longest_pending_hours()
                print(f"  · 宽限期内、尚无结果的验证 {len(pend)} 次"
                      f"（{g:g}h 内，视为正在跑）：")
                for p in pend[:3]:
                    print(f"      阶段 {p.get('stage')}　{p.get('ts')}　"
                          f"{p.get('age_hours')} 小时前")
                if longest is not None:
                    mark = "⚠ 已超过宽限期一半，接近硬失败" if longest > g / 2 else "正常"
                    print(f"      最长等待 {longest:.2f}h / 宽限 {g:g}h —— {mark}")
                    if longest > g / 2:
                        notes.append(f"有验证意图已等待 {longest:.2f}h（宽限 {g:g}h）："
                                     f"接近卡住，但仍在约定宽限内（不判失败）")

        # ②c **兜底留痕**：证据彻底写不进事件日志时，flowhook 会落一份到临时目录。
        #    ⭐ V4 复检（GLM）：只打 stdout 标记，采集没覆盖那个终端时等效无人看见。
        try:
            import tempfile as _tf
            fb = Path(_tf.gettempdir()) / "prodline-flowhook-failopen.log"
            if fb.exists() and fb.stat().st_size > 0:
                n_fb = sum(1 for _ in fb.open(encoding="utf-8", errors="replace"))
                print(f"  ⚠ 兜底留痕文件有 {n_fb} 条（{fb}）"
                      f"→ 曾发生「事件日志写不进去」")
                problems.append(
                    f"存在 {n_fb} 条**兜底留痕**（{fb.name}）：曾有验证"
                    f"事件写不进事件日志 ⇒ 那部分证据**不在主链上**")
        except Exception as exc:                              # noqa: BLE001
            notes.append(f"兜底留痕文件检查失败（{type(exc).__name__}: {exc}）")

        # ③ 交叉证据：台账有记录、事件日志却空 → 说明留痕链路本身断了
        if flow_mod is not None and state != "OK":
            try:
                n_ent = len(flow_mod.all_entries())
            except Exception:                                 # noqa: BLE001
                n_ent = 0
            if n_ent:
                problems.append(f"验证台账有 {n_ent} 条记录，事件日志却不可读/不存在 "
                                f"→ **留痕链路断开**（结论在、过程没了）")

        # ③b **条目结构完整性**（独立复核，不是"被查者自证"）
        #    ⭐ V4 复检（DeepSeek）指出：写后读回校验发生在**被验证方**一侧，
        #      逻辑上是"自证"，不能替代独立复核。⇒ 体检端**另外**读一遍台账，
        #      并校验每条**结构是否完整** —— 缺字段的结论**不许被当成有效结论**。
        #    ⭐ 第六轮复检（DeepSeek#5）：这份清单**不能是体检端自己的一份副本** ——
        #      第一版两面各写一份，放行闸那份只查 self_digest，于是"体检红、闸门绿"。
        #      ⇒ 现在统一调 `flow.entry_defects()`（同一函数），
        #        并由回归测试**静态断言**本文件里不再出现那份副本。
        if flow_mod is not None:
            try:
                ent = flow_mod.all_entries()
                broken = []
                for k, e in ent.items():
                    miss = flow_mod.entry_defects(e)
                    if miss:
                        broken.append(f"{k}（{'；'.join(miss)}）")
                if broken:
                    print(f"  ⚠ 台账有 {len(broken)} 条**结构不完整/被改过**："
                          f"{'；'.join(broken[:3])}")
                    print("      → 修法：`flow.py --rebuild`（批量重验，按风险排序；"
                          "**不动判据**）。典型成因是升级后旧台账缺新字段。")
                    problems.append(
                        f"验证台账 {len(broken)} 条结构不完整或自摘要不符"
                        f"（缺 status/stage/ts/指纹/自摘要 等）→ 这些结论**不得当作有效**："
                        f"{'、'.join(broken[:5])}（修法：flow.py --rebuild）")
                else:
                    print(f"  · 台账 {len(ent)} 条结构完整，自摘要独立复核一致")

                # ③c **未闭合的判据覆盖缺口 = 不放行**（第六轮复检纠正）
                #    ⚠ 上一轮把它做成信息级 → 成了"**已知缺口下的绿灯**"：
                #      存在缺口的阶段旧结论照样过放行闸。现在它与放行闸一致：**阻断**。
                gapped = []
                for k, e in ent.items():
                    if e.get("status") != "PASS":
                        continue
                    gaps = flow_mod.coverage_gaps(e)
                    ack = e.get("gaps_acked") or {}
                    if gaps and ack.get("gap_digest") != flow_mod._gap_digest(gaps):
                        gapped.append(f"{k}（{len(gaps)} 项）")
                if gapped:
                    print(f"  ⚠ 台账 {len(gapped)} 条的判据覆盖缺口**未闭合**："
                          f"{'、'.join(gapped[:4])}")
                    print("      → 这**阻断放行**（不是提示）。修法二选一且都留痕："
                          "`flow.py --rebuild`（差分重验）/ `--ack-gaps`（显式确认，绑定本次缺口集合）")
                    problems.append(
                        f"判据覆盖缺口未闭合 {len(gapped)} 条（{'、'.join(gapped[:4])}）"
                        f"→ 放行总闸会判 GAPPED、**不放行**（修法：--rebuild 或 --ack-gaps）")

                # ③d **动态构造的路径读取**：属已知的判据覆盖边界 —— 必须**说出来**，
                #    不能因为"静态定不到目标"就当它不存在。
                try:
                    dyn = flow_mod.dyn_path_reads()
                    if dyn:
                        print(f"  · 判据里有 {len(dyn)} 处**动态构造**的路径读取"
                              f"（模板已进指纹；但**解析目标未被静态确定**）：")
                        for d in dyn[:3]:
                            print(f"      {d[:110]}")
                        notes.append(
                            f"判据含 {len(dyn)} 处动态路径读取：模板变化会触发失效，"
                            f"但**目标文件本身不在此指纹内**（已知覆盖边界）")
                except Exception as exc:                      # noqa: BLE001
                    notes.append(f"动态路径模板检查失败（{type(exc).__name__}: {exc}）")

                # ③e **体检面 ⇄ 放行闸 一致性**（第六轮复检 · DeepSeek#5）
                #    "体检红 ⇒ 禁止交付"必须是一条**可执行断言**，不能只是文档里的约定
                #    （否则就是"把判据写进注释"——注释不会被强制执行，也不会失败）。
                #    做法：对台账里出现过的每一集，**真的调一次放行总闸**，
                #    再核对：体检判"该条目不可用"的，闸门必须**不是 PASS**。
                #    ⚠ 只断言这一个方向。反向**不应该**成立：闸门还看"当前产物指纹"
                #      （产物变了 ⇒ STALE），那是体检面看不到的输入 ——
                #      硬要求对称会把"闸门更严"错判成不一致，制造假红。
                try:
                    blocked = {(e.get("ep"), e.get("stage"))
                               for e in ent.values() if flow_mod.entry_defects(e)}
                    eps = sorted({e.get("ep") for e in ent.values() if e.get("ep")})
                    mism = []
                    for _ep in eps:
                        try:
                            _ok, _rows = flow_mod.ready(_ep)
                        except Exception as exc:              # noqa: BLE001
                            notes.append(f"放行闸一致性核对：ep{_ep} 取闸门结论失败"
                                         f"（{type(exc).__name__}: {exc}）")
                            continue
                        for r in _rows:
                            if (_ep, r.get("id")) in blocked and r.get("status") == "PASS":
                                mism.append(f"ep{_ep} 阶段{r.get('id')}")
                    if mism:
                        problems.append(
                            f"**体检面与放行闸不一致**：{len(mism)} 处体检判「不可用」"
                            f"却被闸门放行（{'、'.join(mism[:5])}）⇒ "
                            f"这就是「体检红却仍可交付」，两个面已经漂移")
                    else:
                        print(f"  · 体检面 ⇄ 放行闸一致：体检判不可用的条目，闸门均未放行"
                              f"（核对 {len(eps)} 集 / {len(blocked)} 条阻断项）")
                except Exception as exc:                      # noqa: BLE001
                    notes.append(f"体检面⇄放行闸一致性检查失败（{type(exc).__name__}: {exc}）")
            except Exception as exc:                          # noqa: BLE001
                notes.append(f"台账结构复核失败（{type(exc).__name__}: {exc}）")

        # ③f **台账锁残留**（第五轮复检 · DeepSeek）：`_EntryLock` 在"身份判不出"时
        #    要等到 timeout×10 才夺锁 —— 这是**刻意**用可用性换"不误夺活锁"。
        #    但那个代价必须**可观测**，否则夜里一个残缺锁文件就能让写入按设计卡住，
        #    而没有任何地方看得出来。
        if flow_mod is not None:
            try:
                residue = flow_mod.lock_residue()
                suspicious = [r for r in residue if r.get("suspicious")]
                if residue:
                    print(f"  · 发现 {len(residue)} 个台账锁文件"
                          f"（可疑 {len(suspicious)}）：")
                    for r in residue[:4]:
                        print(f"      {r['name']}　龄期 {r['age_s']}s　"
                              f"持有者 {r['holder_state']}（{r['why']}）")
                if suspicious:
                    problems.append(
                        f"有 {len(suspicious)} 个**疑似残留**的台账锁（持有者已死/编号被复用）"
                        f"→ 会阻塞后续验证写入：{'、'.join(r['name'] for r in suspicious[:3])}"
                        f"（修法：确认无在跑的验证后删掉这些 .lock）")
            except Exception as exc:                          # noqa: BLE001
                notes.append(f"台账锁残留检查失败（{type(exc).__name__}: {exc}）")

        if not problems and state == "OK" and not missing:
            print("  · 无「未执行的验证」、无证据链异常")
    except Exception as exc:                                  # noqa: BLE001
        print(f"  ⚠ 事件服务不可用（{type(exc).__name__}）—— 无法查「未执行的验证」")
        problems.append("事件服务不可用 → 无法确认「完成即验证」是否真的执行过（fail-closed）")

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
