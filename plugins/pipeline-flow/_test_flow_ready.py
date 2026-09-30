# -*- coding: utf-8 -*-
"""回归测试：七阶段工作流的**放行判据**与**"不静默"**约定。

锁死的是 2026-10-01 V2 三模型交叉复检提出、且**确认为真**的几条：

  T1 **非产物输入变更 → 必须 STALE**。「产物没变」≠「结论仍成立」：
     把接缝类型从 CONT 改成 CUT，产物一字未动而结论已变 —— 旧 PASS 不得沿用。
  T2 台账**损坏** ≠ 台账**不存在**：损坏必须报 CORRUPT（按未验证处理），
     而不是静默当成"没有台账"（那等于把结论悄悄扔掉）。
  T3 台账**分文件**：不同阶段互不覆盖（旧版单文件读-改-写会并发互相覆盖）。
  T4 `_diff` 的三个方向都真的会报（反向自检）：新增 / 改动 / 消失。
  T5 fail-closed 入口抛 `SystemExit`（BaseException 系），才不会被 `except Exception` 吞成"跳过"。

  ── 以下为 2026-10-01 **V3** 三模型交叉复检（三家一致不通过）后补的守门断言 ──

  T6 **异常不得静默吞错**（GLM）：全仓零裸 `except:`；**证据链文件**里的 handler
     不许是"空吞"（那里的异常都意味着"证据没留下"，静默 = 又造一个 fail-open）。
  T7 **证据链五条**：① 日志路径**单一来源**（写完读不到 = 证据黑洞）
     ② `read_report` 三态 `ABSENT/OK/UNREADABLE` + 坏行计数（"读到 0 条"≠"读不到"）
     ③ **意图-结果配对**（有开始无结果 = 可判定的异常，含宽限期免假红灯）
     ④ **判据实现指纹**参与 STALE（门禁代码修了、台账还绿 = 假绿）
     ⑤ 台账写后读回 + 跨进程锁（并发"末写胜"不得静默丢结论）。
  T8 **发布方保护要分层**（GLM）：订阅者的 bug → 留痕后继续；而
     `KeyboardInterrupt` / `SystemExit`（取消/退出信号）→ **先留痕、再重抛**
     —— 旧版一个 `BaseException` 全兜，"兜"没保护到任何真实产出方
     （产出方根本不走事件总线），却让内核进程**停不下来**。

运行：python _test_flow_ready.py      （纯 CPU、秒级、不碰生产）
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
# `flow` 是同目录兄弟模块；`proj` 在**能力仓库根**（向上找含 proj.py 的父目录）。
# ⚠ 两者都要入 sys.path：只加插件目录会让 T5 的 `import proj` 找不到模块
#   （能力仓库根不进 sys.path 时，import 只能靠"恰好 cwd 在根"这种偶然条件）。
_ROOT = next((p for p in Path(__file__).resolve().parents if (p / "proj.py").exists()), None)
if _ROOT is not None and str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import flow  # noqa: E402

_ok = _bad = 0


def ck(name: str, cond: bool, extra: str = "") -> None:
    global _ok, _bad
    if cond:
        _ok += 1
        print(f"  ✓ {name}")
    else:
        _bad += 1
        print(f"  ✗ {name}　{extra}")


def main() -> int:
    print("=" * 72)
    print("七阶段工作流 · 放行判据回归")
    print("=" * 72)

    # ---------- T1 / T4：_stale 必须对"产物"与"判据输入"双向敏感 ----------
    # ⚠ 台账必须带上**判据实现指纹**（V3 新增）：`_stale` 现在把"台账里没有 gate_code"
    #   也判为 STALE（旧 PASS 未经新判据校验）。下面的假台账若不写它，
    #   断言会恒红 —— 这正是"改了判据要回头修测试期望值"那条铁律。
    print("\nT1/T4 指纹比对：产物与判据输入任一变化都要作废结论")
    _gc = flow.gate_code_fingerprint()
    entry = {
        "products": {"成片/E9/9-9z_红果规格.mp4": {"mtime": 100.0, "size": 1000}},
        "inputs": {"产线/seam_types.json": {"mtime": 200.0, "size": 500}},
        "gate_code": _gc,
    }
    same = {"成片/E9/9-9z_红果规格.mp4": {"mtime": 100.0, "size": 1000}}
    same_in = {"产线/seam_types.json": {"mtime": 200.0, "size": 500}}
    ck("都未变 → 不报 STALE", flow._stale(entry, same, same_in) == [],
       str(flow._stale(entry, same, same_in)))

    # ⭐ 本测试的核心用例：**产物没变，只有声明表变了**
    changed_in = {"产线/seam_types.json": {"mtime": 999.0, "size": 501}}
    bad = flow._stale(entry, same, changed_in)
    ck("**判据输入变了 → 报 STALE**（产物未变也算）",
       len(bad) == 1 and "判据输入" in bad[0], str(bad))

    # 产物的三个方向
    ck("产物被改动 → 报 STALE",
       bool(flow._stale(entry, {"成片/E9/9-9z_红果规格.mp4": {"mtime": 101.0, "size": 1000}}, same_in)))
    ck("产物新增（验证后才出现）→ 报 STALE",
       bool(flow._stale(entry, {**same, "成片/E9/9-8_红果规格.mp4": {"mtime": 1.0, "size": 1}}, same_in)))
    ck("产物消失 → 报 STALE", bool(flow._stale(entry, {}, same_in)))

    # ---------- T4 反向自检：指纹机制不能是"永远通过" ----------
    print("\nT4 反向自检：确认上面的断言不是因为判据恒真")
    empty = {"products": {}, "inputs": {}}
    ck("空台账 + 有产物 → **必须**报 STALE（否则陈旧的空结论会被当成有效）",
       bool(flow._stale(empty, same, same_in)))

    # ---------- T2：台账损坏 = CORRUPT，不得静默当作"无台账" ----------
    print("\nT2 台账损坏不得静默")
    with tempfile.TemporaryDirectory() as td:
        real_dir = flow.state_dir
        flow.state_dir = lambda: Path(td)          # 只在本用例内重定向
        try:
            p = flow.entry_path(1, "9")
            p.write_text("{ 这不是合法 JSON", encoding="utf-8")
            e = flow.load_entry(1, "9")
            ck("损坏台账 → 返回 status=CORRUPT（不是 None）",
               isinstance(e, dict) and e.get("status") == "CORRUPT", repr(e))
            ck("不存在的台账 → 返回 None（与损坏区分开）", flow.load_entry(1, "8") is None)

            # ---------- T3：分文件 → 不同阶段互不覆盖 ----------
            print("\nT3 台账分文件：不同阶段互不覆盖")
            flow.save_entry(1, "1", {"status": "PASS", "stage": "1"})
            flow.save_entry(1, "2", {"status": "FAIL", "stage": "2"})
            ck("阶段 1 仍是 PASS（没被阶段 2 覆盖）",
               flow.load_entry(1, "1").get("status") == "PASS")
            ck("阶段 2 是 FAIL",
               flow.load_entry(1, "2").get("status") == "FAIL")
            # ⚠ 临时目录里还有上面那个**故意写坏的** E1_9.json ⇒ 断言"包含这两条"，
            #    而不是"恰好两条"（否则断言依赖测试的执行顺序，是脆弱的）。
            ent = flow.all_entries()
            ck("all_entries 含两条新写的阶段",
               {"E1_1", "E1_2"} <= set(ent), str(sorted(ent)))
        finally:
            flow.state_dir = real_dir

    # ---------- 阶段契约自检 ----------
    print("\n阶段契约自检")
    ck("七个阶段", len(flow.STAGES) == 7, str(len(flow.STAGES)))
    ck("每个阶段都有门禁区间",
       all(s.get("gate_from") and s.get("gate_to") for s in flow.STAGES))
    ids = [s["id"] for s in flow.STAGES]
    ck("阶段 id 不重复", len(ids) == len(set(ids)), str(ids))
    got = {s["id"] for s in flow.STAGES if s.get("inputs")}
    ck("**至少接缝阶段声明了判据输入**（否则输入变更不会触发重验）",
       "6" in got, str(got))

    # ---------- T5：fail-closed 入口必须"抛到能变成退出码"，不能被静默升级 ----------
    # 2026-10-01 V2 复检（DeepSeek #1 / GLM 建议 3）：「抛错若无外层兜底映射为
    # UNVERIFIED，会退化为静默崩溃或静默跳过」—— 那条意见成立的前提是
    # **异常类型选错了**：若抛 `Exception`，任何 `except Exception` 都会把它吞成
    # "跳过"；必须抛 `SystemExit`（BaseException 系），才不会被常规兜底吃掉。
    print("\nT5 fail-closed 入口：缺数据要抛，且不能被 except Exception 吞掉")
    import proj as _p
    raised: str = ""
    try:
        _p.require_data("__绝不存在的数据包__")
    except SystemExit:
        raised = "SystemExit"
    except Exception as e:                                    # noqa: BLE001
        raised = type(e).__name__
    ck("缺数据包 → 抛 SystemExit（才能传导成非 0 退出码）", raised == "SystemExit", raised)

    swallowed = False
    try:
        try:
            _p.require_data("__绝不存在的数据包__")
        except Exception:                                     # noqa: BLE001
            swallowed = True                                   # 模拟"上层想兜底"的写法
    except SystemExit:
        pass
    ck("SystemExit **不会**被 `except Exception` 吞掉（否则退化成静默跳过）", not swallowed)

    # ---------- T6：异常不得静默吞错（V3 复检 · GLM）----------
    # GLM 原文：「任何裸 `except:` 仍吞错；根因（调用方宽捕获 → 记一笔 → 继续）未除。
    #            应改为调用方收窄捕获、记录后终止，断言补『裸 except 不吞』。」
    # ⚠ 用 **AST** 而不是正则扫源码：正则会把注释里的 `except Exception: pass` 示例
    #    当成真实代码（本项目已在这上面栽过一次）。
    print("\nT6 异常处理：全仓零裸 except；证据链文件不得空吞")
    import ast

    def _py_files(*dirs: str) -> list[Path]:
        out: list[Path] = []
        for d in dirs:
            dd = _ROOT / d
            if dd.is_dir():
                out += [p for p in dd.rglob("*.py")
                        if "__pycache__" not in p.parts and ".venv" not in p.parts]
        return sorted(set(out))

    def _handlers(path: Path):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ExceptHandler):
                yield node

    def _caught(h) -> list[str]:
        if h.type is None:
            return ["<bare>"]
        elts = h.type.elts if isinstance(h.type, ast.Tuple) else [h.type]
        return [getattr(e, "id", getattr(e, "attr", "?")) for e in elts]

    scanned = _py_files("kernel", "services", "plugins", "tools")
    ck("扫到了源码（守卫本身不是空跑）", len(scanned) >= 20, f"{len(scanned)} 个 .py")

    bare_hits, swallow_hits = [], []
    for f in scanned:
        rel = f.relative_to(_ROOT).as_posix()
        for h in _handlers(f):
            if h.type is None:
                bare_hits.append(f"{rel}:{h.lineno}")
            # "空吞" = handler 体只有 pass / continue（不重抛、不记录、不返回）
            if len(h.body) == 1 and isinstance(h.body[0], (ast.Pass, ast.Continue)):
                swallow_hits.append((rel, h.lineno, _caught(h)))
    ck("**全仓零裸 `except:`**（裸捕获连断点都无从留痕）", not bare_hits, str(bare_hits[:5]))

    # ⚠ 例外：**尽力而为的清理/探测**（撤销回调、日志轮转、端口探测、
    #   抢夺陈旧锁、清理临时文件）里的 `pass` 是合理的 —— 这类**精确只捕 `OSError`**，
    #   失败只意味着"锦上添花没做成"，既不影响已有结论、也不产生假绿
    #   （如 `_EntryLock` 释放失败 → 残留锁由"超龄夺锁"自愈）。
    #   真正致命的是**证据链**里把更宽的异常吞掉：那里的异常都意味着"证据没留下"。
    EVIDENCE_CHAIN = ("services/flowhook.py", "services/eventfile.py",
                      "services/events.py", "plugins/pipeline-flow/flow.py")

    def _only_oserror(h) -> bool:
        return _caught(h) == ["OSError"]

    bad_evd = [f"{r}:{n} 捕 {c}" for r, n, c in swallow_hits
               if r in EVIDENCE_CHAIN and c != ["OSError"]]
    ck("**证据链四文件不得空吞异常**（只许捕 `OSError`——那类不产生假绿）",
       not bad_evd, str(bad_evd))
    ck("反向自检：证据链里确实有 `OSError` 型的尽力而为捕获（说明豁免不是空设）",
       any(c == ["OSError"] for r, _n, c in swallow_hits if r in EVIDENCE_CHAIN),
       f"证据链内 pass-only 共 {sum(1 for r, _n, _c in swallow_hits if r in EVIDENCE_CHAIN)} 处")
    # 反向自检：确认上面那条不是因为 swallow_hits 恒空（否则断言是"永远通过"）
    ck("反向自检：其它目录里确实存在 `pass`（说明扫描真的在扫）",
       len(swallow_hits) > 0, f"全仓 pass-only 共 {len(swallow_hits)} 处")

    # ---------- T7：证据链（V3 三家一致意见的落地形态）----------
    print("\nT7-① 日志路径单一来源：写入方与读取方必须是**同一个文件**")
    from services import eventfile
    import proj as _p2
    expect = _p2.WORKSPACE / "_events" / "events.jsonl"
    ck("flow.event_log_path() == eventfile.log_path(WORKSPACE)",
       flow.event_log_path() == eventfile.log_path(_p2.WORKSPACE), str(flow.event_log_path()))
    ck("路径落点就是 `<工作区>/_events/events.jsonl`",
       flow.event_log_path() == expect, f"{flow.event_log_path()} ≠ {expect}")

    print("\nT7-② read_report 三态：『读到 0 条』≠『读不到』")
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        rows, diag = eventfile.read_report(tdp / "从未存在.jsonl")
        ck("日志不存在 → state=ABSENT 且 0 行（**不能**读作“没事”）",
           diag["state"] == "ABSENT" and rows == [], str(diag))

        ok = tdp / "正常.jsonl"
        eventfile.append(ok, {"event": "a", "n": 1})
        eventfile.append(ok, {"event": "b", "n": 2})
        rows, diag = eventfile.read_report(ok)
        ck("正常日志 → state=OK、lines=2、bad_lines=0",
           diag["state"] == "OK" and diag["lines"] == 2 and diag["bad_lines"] == 0
           and len(rows) == 2, str(diag))

        with ok.open("a", encoding="utf-8") as fh:
            fh.write("{ 被断电截断的半行\n")          # 坏行
        rows, diag = eventfile.read_report(ok)
        ck("坏行被**计数**（坏行静默跳过 = 篡改看不出来）",
           diag["bad_lines"] == 1 and diag["lines"] == 3 and len(rows) == 2, str(diag))

        adir = tdp / "这是个目录"
        adir.mkdir()
        rows, diag = eventfile.read_report(adir)
        ck("存在但读不动 → state=UNREADABLE（调用方须硬失败）",
           diag["state"] == "UNREADABLE" and bool(diag["error"]), str(diag))

    print("\nT7-③ 意图-结果配对：『有开始、无结果』= 可判定的异常")
    with tempfile.TemporaryDirectory() as td:
        lp = Path(td) / "events.jsonl"
        real_log = flow.event_log_path
        flow.event_log_path = lambda: lp                    # 只在本用例内重定向
        try:
            OLD = "2000-01-01 00:00:00"                     # 远超宽限期
            eventfile.append(lp, {"ts": OLD, "event": flow.EV_INTENT, "run_id": "R1", "stage": "7"})
            pend = flow.unfinished_intents(grace_hours=3.0)
            ck("有意图、无结果 → 报出来（旧版这里什么都看不见）",
               [r["run_id"] for r in pend] == ["R1"], str(pend))

            eventfile.append(lp, {"ts": eventfile.now(), "event": flow.EV_RESULT,
                                  "run_id": "R1", "status": "PASS"})
            ck("补上结果 → 配对完成，不再报", flow.unfinished_intents() == [])

            eventfile.append(lp, {"ts": OLD, "event": flow.EV_INTENT, "run_id": "R2", "stage": "6"})
            eventfile.append(lp, {"ts": eventfile.now(), "event": flow.EV_MISSING, "run_id": "R2"})
            ck("『未执行』记录同样算配对完成（不算悬空）",
               "R2" not in [r["run_id"] for r in flow.unfinished_intents()])

            eventfile.append(lp, {"ts": eventfile.now(), "event": flow.EV_INTENT,
                                  "run_id": "R3", "stage": "6"})
            ck("**刚落的意图在宽限期内 → 不报**（验证可能要跑几十分钟，报了就是假红灯）",
               flow.unfinished_intents(grace_hours=3.0) == [],
               str(flow.unfinished_intents(grace_hours=3.0)))
            ck("但**宽限期内**的意图要被 `pending_intents` 列出来（让它可见，而不是靠调大阈值掩盖）",
               [p["run_id"] for p in flow.pending_intents(grace_hours=3.0)] == ["R3"],
               str(flow.pending_intents(grace_hours=3.0)))

            # ⭐ V4 复检（DeepSeek / GLM）：另两类配对异常旧版**没定义**
            eventfile.append(lp, {"ts": OLD, "event": flow.EV_RESULT,
                                  "run_id": "R9", "status": "PASS"})
            kinds = {a["kind"] for a in flow.event_anomalies()}
            ck("**孤儿结果**（有结果、无意图）被报出来（意图写失败/日志被截断 ⇒ 配对链断了）",
               "orphan_result" in kinds, str(sorted(kinds)))
            eventfile.append(lp, {"ts": eventfile.now(), "event": flow.EV_RESULT,
                                  "run_id": "R1", "status": "FAIL"})
            kinds = {a["kind"] for a in flow.event_anomalies()}
            ck("**编号碰撞**（同一编号挂多个结果）被报出来 ⇒ 配对不再一对一，是假绿的来源",
               "duplicate_result" in kinds, str(sorted(kinds)))
            # ⭐ 第五轮复检（DeepSeek）：碰撞必须**硬失败** ——
            #   "报而不阻断" = 把 fail-open 从静默降级成"有噪音的放行"。
            dups = [a for a in flow.event_anomalies() if a["kind"] == "duplicate_result"]
            ck("碰撞被定为**硬失败**（不是'有噪音的放行'）",
               bool(dups) and all(a.get("severity") == "hard" for a in dups), str(dups))
            ck("`hard_anomalies()` 把碰撞计入（体检 rc 真的会因它变红）",
               any(a["kind"] == "duplicate_result" for a in flow.hard_anomalies()),
               str(flow.hard_anomalies()))
        finally:
            flow.event_log_path = real_log

    print("\nT7-③b 宽限期可配（固定阈值两头都会错：跑很久 → 假红；被杀 → 晚发现）")
    import os as _os2
    _old_env = _os2.environ.get("PRODLINE_INTENT_GRACE_HOURS")
    try:
        _os2.environ["PRODLINE_INTENT_GRACE_HOURS"] = "12"
        ck("环境变量能改宽限期（默认 3h 可覆盖）", flow.intent_grace_hours() == 12.0,
           str(flow.intent_grace_hours()))
        _os2.environ["PRODLINE_INTENT_GRACE_HOURS"] = "不是数字"
        ck("环境变量是垃圾值 → 回落到默认 3h（不因配置错就把判据搞崩）",
           flow.intent_grace_hours() == 3.0, str(flow.intent_grace_hours()))
    finally:
        if _old_env is None:
            _os2.environ.pop("PRODLINE_INTENT_GRACE_HOURS", None)
        else:
            _os2.environ["PRODLINE_INTENT_GRACE_HOURS"] = _old_env

    print("\nT7-④ 判据实现指纹：门禁代码修了、旧台账不能还绿")
    cur = flow.gate_code_fingerprint()
    ck("能扫到判据脚本并算出指纹（守卫不空跑）", len(cur) >= 2, f"{len(cur)} 个门禁脚本")
    ck("判据实现未变 → 不因此报 STALE",
       flow._stale({"products": {}, "inputs": {}, "gate_code": cur}, {}, {}) == [])
    ck("台账里**没有**判据实现指纹 → 报 STALE（旧 PASS 未经新判据校验）",
       any("判据实现" in x for x in
           flow._stale({"products": {}, "inputs": {}, "gate_code": {}}, {}, {})))
    _k = sorted(cur)[0]
    ck("判据实现**被改动** → 报 STALE（'验证后被改动'）",
       any("验证后被改动" in x for x in flow._stale(
           {"products": {}, "inputs": {}, "gate_code": {**cur, _k: "deadbeef"}}, {}, {})))
    ck("判据实现**消失** → 报 STALE（'验证后已消失'）",
       any("已消失" in x for x in flow._stale(
           {"products": {}, "inputs": {}, "gate_code": {**cur, "plugins/幽灵.py": "x"}}, {}, {})))

    # ⭐⭐ V4 复检（GLM）：指纹只算门禁脚本**不够** —— 判据依赖的**共享模块**
    #    （日志路径公式 / 读日志契约 / 指纹函数本身）改了却不触发失效，
    #    "代码已修、台账还绿"可以**原样复现**，恰是这条判据要堵的洞。
    #    （复核属实：本会话确实改了共享层，而当时台账不会因此失效。）
    _rels = {p.relative_to(_p2.CAPABILITY_ROOT).as_posix() for p in flow.gate_code()}
    ck("**闭包覆盖共享层**（只算门禁脚本 ⇒ 改共享模块不触发 STALE）",
       any(r.startswith("services/") for r in _rels), str(sorted(_rels))[:160])
    ck("闭包含 `flow.py` 自己（它才是「结论是否仍然有效」的判定实现）",
       any(r.endswith("pipeline-flow/flow.py") for r in _rels))
    ck("闭包只含仓库内文件（标准库/第三方不计，否则 Python 升级即全表 STALE）",
       all(r and not r.startswith("../") for r in _rels), str(len(_rels)))

    # ⭐⭐ **注入必红**（元测试，三家复检共同要求）：
    #    真去改一个"判据依赖"的文件内容，断言指纹**确实变了** ——
    #    否则"指纹参与作废"这条判据可能是个恒真的摆设。
    #    ⚠ 只追加一行注释（即使中途异常，文件仍是合法 Python），且 finally 里严格复原。
    _victim = _p2.CAPABILITY_ROOT / "services" / "__init__.py"
    _before_bytes = _victim.read_bytes()
    _f_before = flow.gate_code_fingerprint()
    try:
        _victim.write_bytes(_before_bytes + b"\n# fingerprint mutation probe\n")
        flow._GATE_CODE_CACHE = None                       # 清缓存，强制重算
        _f_after = flow.gate_code_fingerprint()
    finally:
        _victim.write_bytes(_before_bytes)
        flow._GATE_CODE_CACHE = None
    ck("**注入必红**：改了共享层文件内容 → 指纹真的变了（判据不是恒真）",
       _f_before != _f_after, f"{len(_f_before)} 项 vs {len(_f_after)} 项")
    ck("复原后指纹回到原值（这条测试**无残留副作用**）",
       flow.gate_code_fingerprint() == _f_before)

    print("\nT7-⑤ 台账写后读回 + 跨进程锁：并发下不得静默丢结论")
    with tempfile.TemporaryDirectory() as td:
        real_dir = flow.state_dir
        flow.state_dir = lambda: Path(td)
        try:
            flow.save_entry(3, "4", {"status": "PASS", "stage": "4"})
            ck("写后读回一致 → 正常落盘", flow.load_entry(3, "4").get("status") == "PASS")
            ck("盘上内容确为本次这份（读回校验真的在跑，不是装饰）",
               json.loads((Path(td) / "E3_4.json").read_text(encoding="utf-8"))["status"] == "PASS")
            ck("锁在退出时被释放（不残留 → 不会永久卡死后续验证）",
               not flow.lock_path(3, "4").exists())

            import os as _os
            lp2 = flow.lock_path(3, "4")
            fd = _os.open(lp2, _os.O_CREAT | _os.O_EXCL | _os.O_WRONLY)
            got = ""
            try:
                try:
                    with flow._EntryLock(lp2, timeout=0.3):
                        got = "拿到了"                    # 不该走到这里
                except TimeoutError:
                    got = "TimeoutError"
            finally:
                _os.close(fd)
                lp2.unlink(missing_ok=True)
            ck("已被持锁时再取锁 → 超时抛错（**不是**无声并行改写后末写胜）",
               got == "TimeoutError", got)
        finally:
            flow.state_dir = real_dir

    print("\nT7-⑤b 夺锁只夺**确定是残留**的：持有者还活着就不夺（V4 复检 · GLM）")
    import os as _os
    with tempfile.TemporaryDirectory() as td:
        real_dir = flow.state_dir
        flow.state_dir = lambda: Path(td)
        try:
            lp3 = flow.lock_path(4, "6")
            # 持有者编号**不存在** → 确定为残留 → 应当夺锁成功
            lp3.write_text("999999\n12345\n", encoding="utf-8")
            acquired = ""
            try:
                with flow._EntryLock(lp3, timeout=2.0):
                    acquired = "拿到了"
            except TimeoutError:
                acquired = "TimeoutError"
            ck("持有者**已死**（dead）→ 夺锁成功，不会永久卡死",
               acquired == "拿到了", acquired)

            # 持有者是**本进程**（确定还活着）→ 绝不夺，等到超时明确报错
            lp4 = flow.lock_path(4, "7")
            from services import process as _proc
            lp4.write_text(f"{_os.getpid()}\n{_proc.start_token(_os.getpid()) or ''}\n",
                           encoding="utf-8")
            got2 = ""
            try:
                with flow._EntryLock(lp4, timeout=0.4):
                    got2 = "拿到了"          # ← 不该走到这里
            except TimeoutError:
                got2 = "TimeoutError"
            ck("持有者**确实还活着**（same）→ **不夺**，报错而不是把慢写者的锁抢走",
               got2 == "TimeoutError", got2)
        finally:
            flow.state_dir = real_dir

    # ---------- T8：发布方保护要分层（V3 复检 · GLM）----------
    print("\nT8 事件总线：订阅者的 bug 留痕后继续；取消/退出信号**重抛**")
    from services import events as _ev

    class _BoomCtx:
        def __init__(self, exc): self.exc = exc
        def emit(self, event, row): raise self.exc

    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "bug.jsonl"
        _ev.EventLog(p, ctx=_BoomCtx(ValueError("订阅者自己崩了"))).emit("stage.done", stage="7")
        rows = eventfile.read(p)
        ck("订阅者抛普通异常 → **不拖垮发布方**，且留下 `verify.error`",
           any(r.get("event") == "verify.error" for r in rows), str(rows))

        p2 = Path(td) / "ctrlc.jsonl"
        got = ""
        try:
            _ev.EventLog(p2, ctx=_BoomCtx(KeyboardInterrupt())).emit("stage.done", stage="7")
        except KeyboardInterrupt:
            got = "KeyboardInterrupt"
        ck("Ctrl-C → **重抛**（旧版被吞 ⇒ 内核进程停不下来，而人以为停了）",
           got == "KeyboardInterrupt", got)
        rows2 = eventfile.read(p2)
        ck("重抛之前**已留痕**（证据不丢 + 信号不被扭曲）",
           any(r.get("kind") == "cancelled" for r in rows2), str(rows2))

        p3 = Path(td) / "sysexit.jsonl"
        got3, code3 = "", None
        try:
            _ev.EventLog(p3, ctx=_BoomCtx(SystemExit(3))).emit("stage.done", stage="7")
        except SystemExit as e:
            got3, code3 = "SystemExit", (e.code if e.code is not None else 0)
        ck("SystemExit 同样重抛（fail-closed 的退出码不得被订阅链吃掉）",
           got3 == "SystemExit", got3)
        ck("**重抛时退出码原样保留**（V4 复检 · GLM：要能区分到底是哪一类中止）",
           code3 == 3, repr(code3))

    # ---------- T9：判据「读取面」+ 语义版本 + 条目自摘要 + 锁残留 ----------
    print("\nT9-① 判据实现指纹必须覆盖**运行期读取面**（不只是 import 图）")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "svc").mkdir()
        (root / "svc" / "helper.py").write_text("VALUE = 1\n", encoding="utf-8")
        (root / "anchor.json").write_text("{}", encoding="utf-8")
        (root / "doc_only.json").write_text("{}", encoding="utf-8")   # 只出现在 docstring 里
        probe = root / "readsurface_probe.py"
        # ⚠ 文件名刻意取得与仓库内任何真实脚本都不同：`check_refs.py` 会把
        #   `X / "某个已存在的脚本名"` 判为跨插件引用断链（`probe.py` 就撞过），
        #   那是**它该报的**，只是与本用例无关 ⇒ 换个不会撞名的名字，别去放宽那条检查。
        probe.write_text(
            '"""示例：读 doc_only.json 与 import_module("svc.helper") 都只是**文档**。"""\n'
            "import importlib\n"
            'DYN = importlib.import_module("svc.helper")\n'
            'ANCHOR = "anchor.json"\n'
            'ENV = os.environ.get("PRODLINE_FAKE_TEST")\n'
            'ENV2 = os.environ["PRODLINE_FAKE_TEST2"]\n',
            encoding="utf-8")

        class _FakeProj:
            CAPABILITY_ROOT = root

        real_pm = flow._proj_mod
        flow._proj_mod = lambda: _FakeProj                       # 只在本用例内重定向
        try:
            surf, envs = flow._read_surface(probe)
            names = sorted(p.name for p in surf)
            ck("**动态导入**（import_module 字符串）被纳入（旧闭包看不见它）",
               "helper.py" in names, str(names))
            ck("**路径字面量**（判据按名去读的锚点/阈值文件）被纳入",
               "anchor.json" in names, str(names))
            ck("**docstring 里的路径**被排除（用 AST 不用 grep：示例不该变依赖）",
               "doc_only.json" not in names, str(names))
            ck("**环境变量名**被采集（两种写法：environ.get / environ[]）",
               envs == ["PRODLINE_FAKE_TEST", "PRODLINE_FAKE_TEST2"], str(envs))
        finally:
            flow._proj_mod = real_pm

    print("\nT9-② 真实仓库上的读取面：环境变量名进指纹，且改动会真的改变指纹")
    _fp = flow.gate_code_fingerprint()
    ck("指纹里含『判据读取的环境变量名』这一项（不是只有文件哈希）",
       flow.ENV_READS_KEY in _fp, str(sorted(_fp)[:3]))
    ck("真实判据确实读了 PRODLINE_INTENT_GRACE_HOURS（说明这项不是空占位）",
       "PRODLINE_INTENT_GRACE_HOURS" in flow.read_surface_envs(),
       str(flow.read_surface_envs()))
    ck("指纹的键只含**仓库内文件** + 伪条目（不含无后缀目录名/日志文案）",
       all((k.startswith("__") and k.endswith("__"))
           or k.endswith((".py", ".toml", ".json", ".jsonl"))
           for k in _fp),
       str([k for k in _fp if not (k.startswith("__") or
                                   k.endswith((".py", ".toml", ".json", ".jsonl")))]))
    ck("读取面确实抓到了**非 .py 的判据输入**（如 host.toml：只靠 import 闭包永远拿不到）",
       any(k.endswith(".toml") for k in _fp), str(sorted(_fp)[:6]))

    print("\nT9-③ 判据覆盖缺口 = **不放行**（第六轮复检纠正的「已知缺口下的绿灯」）")
    _gc3 = flow.gate_code_fingerprint()
    _keep = (flow.load_entry, flow.stage_products, flow.stage_inputs)

    def _mk_entry(extra=None, drop=None):
        e = {"stage": flow.STAGES[0]["id"], "stage_name": "x", "ep": 9,
             "status": flow.STATUS_PASS, "rc": 0, "note": "", "ts": "2026-01-01 00:00:00",
             "products": {}, "inputs": {}, "gate_code": dict(_gc3)}
        if extra:
            e.update(extra)
        for k in (drop or []):
            e.pop(k, None)
        if "self_digest" not in (drop or []):
            e["self_digest"] = flow._self_digest(e)      # ⚠ 必须最后算
        return e

    cur = {"e": _mk_entry()}
    flow.load_entry = lambda ep, sid: cur["e"]
    flow.stage_products = lambda st, ep: []
    flow.stage_inputs = lambda st, ep: []
    try:
        ok, rows = flow.ready(9, [flow.STAGES[0]])
        ck("条目齐全（指纹 + 自摘要、无缺口）→ 放行",
           ok and rows[0]["status"] == flow.STATUS_PASS, str(rows[0]))

        cur["e"] = _mk_entry(drop=["self_digest"])
        ok, rows = flow.ready(9, [flow.STAGES[0]])
        ck("条目**缺**自摘要 → CORRUPT、**不放行**（'缺字段'不许当成'通过'）",
           (not ok) and rows[0]["status"] == "CORRUPT", str(rows[0]))

        _older = dict(_gc3)
        for k in sorted(_gc3)[:2]:
            _older.pop(k, None)                          # 模拟"当时少看了 2 个文件"
        cur["e"] = _mk_entry(extra={"gate_code": _older})
        ok, rows = flow.ready(9, [flow.STAGES[0]])
        ck("**覆盖缺口未闭合 ⇒ GAPPED 不放行**（这是「已知缺口下的绿灯」的封堵）",
           (not ok) and rows[0]["status"] == "GAPPED", str(rows[0]))

        _gaps = flow.coverage_gaps(cur["e"])
        cur["e"] = dict(cur["e"], gaps_acked={"gap_digest": flow._gap_digest(_gaps),
                                              "gaps": _gaps, "reason": "自测",
                                              "by": "selftest",
                                              "ts": "2026-01-01 00:00:00"})
        cur["e"]["self_digest"] = flow._self_digest(cur["e"])
        ok, rows = flow.ready(9, [flow.STAGES[0]])
        ck("出口②：**显式确认**（留痕）后放行",
           ok and "已显式确认" in rows[0]["why"], str(rows[0]))

        _older2 = dict(_older)
        _older2.pop(sorted(_older)[0], None)             # 缺口集合又变了
        cur["e"] = _mk_entry(extra={"gate_code": _older2})
        ok, rows = flow.ready(9, [flow.STAGES[0]])
        ck("**缺口集合一变，旧确认立即失效**（拒绝'一次确认永久豁免'的后门）",
           (not ok) and rows[0]["status"] == "GAPPED", str(rows[0]))

        # ⭐ 反向自检：确认**不能**绕过"已覆盖文件被改动"那类**硬**失效
        _bad_code = dict(_gc3)
        _k = sorted(_bad_code)[0]
        _bad_code[_k] = "0" * 32
        cur["e"] = _mk_entry(extra={"gate_code": _bad_code,
                                    "gaps_acked": {"gap_digest": "x", "gaps": [],
                                                   "reason": "想蒙混", "by": "t", "ts": "x"}})
        ok, rows = flow.ready(9, [flow.STAGES[0]])
        ck("已确认过缺口，也**不能**让'已覆盖文件被改动'放行（确认不是万能豁免）",
           (not ok) and rows[0]["status"] == "STALE", str(rows[0]))
    finally:
        flow.load_entry, flow.stage_products, flow.stage_inputs = _keep

    print("\nT9-⑥ **动态构造**的路径读取模板也要进指纹（静态定不到目标 ≠ 可以不记）")
    with tempfile.TemporaryDirectory() as td:
        droot = Path(td)
        probe2 = droot / "readsurface_dyn_probe.py"
        probe2.write_text(
            'ROOT = "/tmp"\n'
            'NAME = "x"\n'
            'A = f"{ROOT}/anchors/{NAME}.json"\n'
            'B = ROOT + "/plain.md"\n'
            'C = "no_placeholder.txt"\n'
            'D = 3 / 4\n',
            encoding="utf-8")

        class _FakeProj2:
            CAPABILITY_ROOT = droot

        real_pm2 = flow._proj_mod
        flow._proj_mod = lambda: _FakeProj2
        try:
            dyn = flow._dyn_path_templates(probe2)
            ck("f-string 拼出的路径被采为**模板**（占位符归一化）",
               any("{…}" in t and t.endswith(".json") for t in dyn), str(dyn))
            ck("字符串拼接（BinOp）里的路径也被采",
               any("/plain.md" in t for t in dyn), str(dyn))
            ck("**纯字面量**（没有占位符）不算动态模板（避免把普通字符串当依赖）",
               all("no_placeholder.txt" not in t for t in dyn), str(dyn))
            ck("**纯数字除法**不算路径模板（同一运算符，不做语义臆测）",
               all("3 / 4" not in t for t in dyn), str(dyn))
        finally:
            flow._proj_mod = real_pm2

    ck("真实仓库的动态路径模板已进指纹（`__dyn_paths__`）——静态定不到目标也**不静默**",
       flow.DYN_PATHS_KEY in flow.gate_code_fingerprint(),
       str(sorted(flow.gate_code_fingerprint())[:3]))
    ck("且可被体检列出（供显式告警'解析目标未静态确定'）",
       isinstance(flow.dyn_path_reads(), list), str(type(flow.dyn_path_reads())))
    _nofp = {"products": {}, "inputs": {}}
    ck("台账**根本没有**判据实现指纹 → 仍判 STALE（那不是'少看几个'，是当时没有这条判据）",
       any("根本没有" in b for b in flow._stale(_nofp, {}, {})),
       str(flow._stale(_nofp, {}, {})))

    print("\nT9-⑧ **体检红 ⇒ 禁止交付**：这条规则必须可执行，不能只是文档里的约定")
    # ⭐ 第六轮复检（DeepSeek#5，中）："放行总闸 fail-closed"在体检这边表现为
    #   "体检退出码 1 仍可放行" —— 因为两面**各写了一份**条目完整性清单，
    #   而放行闸那份只查 self_digest（`ts`/`products`/`gate_code` 缺失照样 PASS）。
    #   ⇒ 现在统一到 `flow.entry_defects()`，并在这里逐项证伪"能漏过"。
    _keep2 = (flow.load_entry, flow.stage_products, flow.stage_inputs)
    _gc8 = flow.gate_code_fingerprint()

    def _mk8(extra=None, drop=None):
        e = {"stage": flow.STAGES[0]["id"], "stage_name": "x", "ep": 9,
             "status": flow.STATUS_PASS, "rc": 0, "note": "", "ts": "2026-01-01 00:00:00",
             "products": {}, "inputs": {}, "gate_code": dict(_gc8)}
        if extra:
            e.update(extra)
        for k in (drop or []):
            e.pop(k, None)
        if "self_digest" not in (drop or []):
            e["self_digest"] = flow._self_digest(e)
        return e

    _slot8 = {"e": _mk8()}
    flow.load_entry = lambda ep, sid: _slot8["e"]
    flow.stage_products = lambda st, ep: []
    flow.stage_inputs = lambda st, ep: []
    try:
        # ① 正向：完好的条目，两面都必须"放行 / 无缺陷"（证明不是恒红）
        ok8, rows8 = flow.ready(9, [flow.STAGES[0]])
        ck("完好条目：`entry_defects()` 为空 **且** 闸门放行（判据不是恒红）",
           flow.entry_defects(_slot8["e"]) == [] and ok8, str(rows8[0]))

        # ② 逐项注入每个结构缺陷：体检会报 ⇒ 闸门**必须**同时不放行
        for _drop in ("ts", "products", "inputs", "gate_code", "self_digest"):
            _slot8["e"] = _mk8(drop=[_drop])
            _d = flow.entry_defects(_slot8["e"])
            _ok8, _rows8 = flow.ready(9, [flow.STAGES[0]])
            ck(f"缺 `{_drop}`：体检判缺陷 **且** 闸门不放行（体检红 ⇔ 闸门红）",
               bool(_d) and not _ok8, f"defects={_d} row={_rows8[0]}")

        # ③ 自摘要被事后改动（字段在、值不对）：同样两面一致
        #    ⚠ 必须**先造好条目再篡改** —— 直接走 `_mk8(extra=...)` 会被它结尾的
        #      "重算自摘要"覆盖掉，于是注入根本没发生、断言变成**空洞通过**。
        #      （第一版就是这么写的，被本条断言自己抓了出来。）
        _tampered = _mk8()
        _tampered["self_digest"] = "0" * 32
        _slot8["e"] = _tampered
        _d = flow.entry_defects(_slot8["e"])
        _ok8, _rows8 = flow.ready(9, [flow.STAGES[0]])
        ck("自摘要**不符**：体检判缺陷 **且** 闸门不放行",
           bool(_d) and not _ok8 and _rows8[0]["status"] == "CORRUPT",
           f"defects={_d} row={_rows8[0]}")
    finally:
        flow.load_entry, flow.stage_products, flow.stage_inputs = _keep2

    # ④ **静态**断言：两个面不许各写一份清单（那正是漂移的源头）。
    #    用 AST 找"同时含 status/stage/ep/ts/products/inputs 的集合字面量" ——
    #    它只应存在于 `flow.entry_defects` 那一处。
    import ast as _ast8
    _want8 = {"status", "stage", "ep", "ts", "products", "inputs"}

    def _has_dup_required(path: Path) -> bool:
        try:
            _t = _ast8.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError):
            return False
        for n in _ast8.walk(_t):
            if isinstance(n, (_ast8.Tuple, _ast8.List, _ast8.Set)):
                vals = {e.value for e in n.elts
                        if isinstance(e, _ast8.Constant) and isinstance(e.value, str)}
                if _want8 <= vals:
                    return True
        return False

    _cap = _ROOT / "capability.py"
    _cap_src = _cap.read_text(encoding="utf-8")
    ck("体检面**调用了** flow 的 `entry_defects()`（一处定义、两面引用）",
       "entry_defects" in _cap_src)
    ck("体检面**不再自带**一份必填字段清单（清单副本 = 漂移的源头）",
       not _has_dup_required(_cap), "capability.py 里仍有重复的必填字段集合")

    print("\nT9-④ 台账条目自摘要：事后被改动 ⇒ 条文不可信（须重验）")
    _e = {"stage": "4", "ep": 1, "status": "PASS"}
    _e["self_digest"] = flow._self_digest(_e)
    ck("自摘要对原样条目成立（不是恒不等）", flow._self_digest(_e) == _e["self_digest"])
    _e2 = dict(_e, status="FAIL")                       # 事后被改
    ck("条目被事后改动 → 自摘要不符（⇒ 体检判 CORRUPT，不静默沿用）",
       flow._self_digest(_e2) != _e2["self_digest"])

    print("\nT9-⑤ 台账锁残留可见（否则残缺锁会让写入按设计卡住十倍超时而无从察觉）")
    with tempfile.TemporaryDirectory() as td:
        real_dir = flow.state_dir
        flow.state_dir = lambda: Path(td)
        try:
            flow.lock_path(9, "5").write_text("999999\n12345\n", encoding="utf-8")
            res = flow.lock_residue()
            ck("残留锁被列出且**标为可疑**（持有者已死）",
               len(res) == 1 and res[0]["suspicious"] and res[0]["holder_state"] == "dead",
               str(res))
            ck("残留锁**只报不删**（清理必须走夺锁路径，且基于『确定是残留』）",
               flow.lock_path(9, "5").exists())
        finally:
            flow.state_dir = real_dir

    # ---------- T10：并发与失败注入（**受控**，不靠时序）----------
    # GLM 在第六轮提出：还缺「失败注入后的状态一致性」与「并发注入（双写/读写竞争）」
    # 两类断言。真并发时序断言在回归里会**时好时坏**，而"时好时坏的门禁"会被学会
    # 无视 —— 与假红同族。⇒ 改成**确定性注入**：不给调度器留发挥空间，
    # 直接构造"另一个写者在本写后读回之前末写胜"与"落盘失败"两个状态。
    print("\nT10 注入末写胜 / 落盘失败：必须报错、且不留残留（T7-⑤ 那条 RuntimeError 分支此前无人验证）")
    import os as _os10
    with tempfile.TemporaryDirectory() as td:
        real_dir = flow.state_dir
        flow.state_dir = lambda: Path(td)
        # ⚠ 只替换 **flow 模块看到的那个 `os`**，不去改全局 `os.replace`
        #   （改全局会在用例期间影响进程内其它一切 os.replace 调用）。
        _real_os = flow.os

        class _StealOs:
            """`replace` 成功**之后**再让目标变成别人的内容 —— 精确复现末写胜。"""
            def __getattr__(self, name):
                return getattr(_real_os, name)

            @staticmethod
            def replace(src, dst, **kw):
                _real_os.replace(src, dst, **kw)
                Path(dst).write_text('{"status": "STOLEN"}', encoding="utf-8")

        class _FailOs:
            """落盘直接失败。"""
            def __getattr__(self, name):
                return getattr(_real_os, name)

            @staticmethod
            def replace(src, dst, **kw):
                raise OSError("模拟落盘失败")

        # ① 反向自检先行：**正常路径必须不报错**，否则下面那条断言是恒真的
        ok_normal = ""
        try:
            flow.save_entry(5, "1", {"status": "PASS", "stage": "1"})
            ok_normal = "正常"
        except Exception as exc:                              # noqa: BLE001
            ok_normal = f"{type(exc).__name__}: {exc}"
        ck("反向自检：**正常**落盘不抛错（否则下一条断言恒真、等于没有）",
           ok_normal == "正常", ok_normal)

        # ② 并发末写胜 → 必须抛错（旧行为是静默把本次结论丢掉）
        flow.os = _StealOs()
        err10 = ""
        try:
            flow.save_entry(5, "2", {"status": "PASS", "stage": "2"})
        except RuntimeError as exc:
            err10 = str(exc)
        except Exception as exc:                              # noqa: BLE001
            err10 = f"（抛了但类型不对）{type(exc).__name__}: {exc}"
        finally:
            flow.os = _real_os
        ck("并发末写胜（读回内容非本次这份）→ 抛 RuntimeError，**不静默丢结论**",
           "不一致" in err10, err10 or "（没有抛错）")

        # ③ 失败注入后的**状态一致性**：锁不得残留、不得留 .tmp 半成品
        flow.os = _FailOs()
        err11 = ""
        try:
            flow.save_entry(5, "3", {"status": "PASS", "stage": "3"})
        except OSError as exc:
            err11 = str(exc)
        except Exception as exc:                              # noqa: BLE001
            err11 = f"（抛了但类型不对）{type(exc).__name__}: {exc}"
        finally:
            flow.os = _real_os
        ck("反向自检：落盘失败**确实**让 save_entry 失败（不是被谁吞成成功）",
           bool(err11), err11 or "（没有抛错 ⇒ 这条注入没生效）")
        ck("落盘失败后**锁已释放**（否则后续验证永久卡死在同一把锁上）",
           not flow.lock_path(5, "3").exists())
        ck("落盘失败后**不留 .tmp 半成品**（半截文件留着，下次读到的可能是它）",
           not (Path(td) / "E5_3.json.tmp").exists(),
           str(sorted(p.name for p in Path(td).iterdir())))
        ck("失败注入也没把**上一次成功的结论**弄坏（写失败不得回滚已落盘的旧结论）",
           flow.load_entry(5, "1").get("status") == "PASS")
        flow.state_dir = real_dir

    print("\n" + "─" * 72)
    print(f"通过 {_ok} ／ 失败 {_bad}")
    return 1 if _bad else 0


if __name__ == "__main__":
    sys.exit(main())
