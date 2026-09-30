#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
gate_prompt.py —— 第 5.5 关「出片输入门禁」（队列 → prompt 文件 → 剧本槽表）

**为什么要有这一关**：`gate_text.py`（第 2.5 关）对到分镜稿为止，`gate_editing.py`（第 5 关）
对到分镜/制作参数为止 —— 但**真正喂给生成端的是 `prompt_*.txt`**，还有队列 JSON 里的
`duration` / `seed` / `ref`。上游改了、队列没跟上，这一层以前没有任何东西能发现。

它挡在**花钱那一步的最后一毫米**：拦下一个错的段 = 省 1.8–2.5 小时 GPU。
（实测锚点：1-6a 6610s / 1-9a 8930s）

**判据来源**（全部可核验，无估算公式）：
  · 槽时长 ← 剧本槽表（权威真值源，经 `gate_editing.parse_script`）
  · 生成时长 ← 队列项 `duration`（或 shots_manifest）
  · prompt 文本 ← `prompt_*.txt` 实文件

规则分级：
  ✗ FAIL（客观，必拦）           ⚠ WARN（需人判断，不拦）
  F1 文件缺失 / 空白             W1 字数偏离常规（<30 或 >900）
  F2 单段字数为 0 或明显塞错     W2 画风前缀缺失（与全剧不统一）
  F3 槽时长覆盖不足（按归属聚合） W3 高危动作词命中（AI 易崩）
  F4 队列内重复段                W4 槽位归属为「推断」（去尾字母才匹配上）
  F5 队列项无 prompt 字段        W6 槽未被本队列覆盖（分段队列正常）
  F8 ref order 重号（顺序歧义）   W7 槽内有段未写 duration → 覆盖**无法判定**
  F9 参考图文件不存在            W8 ref 裸路径 / 混用 / 跨角色（双人同框可能合法）

**退役约定**（产线迭代必备）：
  队列 JSON 顶层加 `"superseded_by": "<后继队列名>"` 或 `"retired": true`
  （配 `superseded_reason` / `retired_reason`）→ 本关**直接判过、不检**，
  `run_queue.py` **拒绝启动**（rc=3）。用来把「已被取代」与「已执行完毕」的旧队列
  从日常检查里摘出去，免得长期以 FAIL 形式刷屏、把真问题淹掉。

**关键判据 F3 为什么必须「按归属槽聚合」**：
  槽 1-8 = 8s，队列里却拆成 `1-8`(5s) + `1-8b`(4s) 两段 —— 单看 `1-8`(5s<8s) 会误报 FAIL，
  聚合后 5+4=9 ≥ 8 才是正确结论。**粒度不同不是错误，覆盖不足才是。**

纯规则、纯 CPU、零 API、不占 GPU，<0.1 秒。

用法：
    P="<HOME>/.workbuddy/binaries/python/versions/3.13.12/python.exe"
    "$P" gate_prompt.py --queue 产线/e1_queue8_全量卡通重做.json \
        --script 编剧/分集剧本/第01集_再吃一碗就旺了_完整剧本.md --ep 1 \
        --style-hint "3D卡通" --json

退出码：0 = 无 FAIL | 1 = 用法错误 | 2 = 存在 FAIL
产物：--json 时打印结构化结论（供 run_queue.py / 复检读取）
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

# --- 路径真相源（由 tools/decouple_paths.py 注入；单一真相源 = <能力仓库根>/proj.py）---
def _proj_mod():
    """返回路径真相源模块。换机只需设 PRODLINE_PROJECT / PRODLINE_SOFT。"""
    import sys as _s
    from pathlib import Path as _P
    for _p in _P(__file__).resolve().parents:
        if (_p / "proj.py").exists():
            if str(_p) not in _s.path:
                _s.path.insert(0, str(_p))
            import proj
            return proj
    raise RuntimeError("找不到 proj.py（能力仓库根 — 路径真相源缺失）")
# --- 注入结束 ---

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from gate_editing import RISKY_ACTIONS, load, parse_script  # noqa: E402

PROJ = Path(_proj_mod().PROJ.as_posix())

MIN_CHARS = 20        # 低于此 = 空文件级（FAIL）
WARN_MIN_CHARS = 30   # 常规下限（WARN）
# 上限按实测定：散文版 prompt 400–500 字，结构化模板版（[角色:..][发型:..]）600–750 字。
# 实测 queue8 最大 748 字 → 900 才不会天天误报；2000 以上必是塞错了东西。
WARN_MAX_CHARS = 900   # 常规上限（WARN）
FAIL_MAX_CHARS = 2000  # 超过此 = 明显塞错东西（FAIL）


def nz(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


def key_of(s: str):
    """'1-4A' / '1-2b' / '1-10' -> (1, 4) / (1, 2) / (1, 10)"""
    m = re.match(r"^(\d+)-(\d+)[A-Za-z]?$", (s or "").strip())
    return (int(m.group(1)), int(m.group(2))) if m else None


def base_of(s: str) -> str:
    """'1-8b' -> '1-8'（去尾字母，用于把拆分出的子段归属到槽）"""
    return re.sub(r"([0-9])[A-Za-z]$", r"\1", (s or "").strip())


def resolve(p) -> Path:
    """相对路径两种基准都试：项目根（`编剧/xx.md`）与 产线/（`e1_queue8.json`）。

    与 `run_queue.py` 的 `PROJ/'产线'/qpath` 对齐 —— 否则同一份队列，
    跑 run_queue 能找到、单跑 gate_prompt 却报「文件不存在」（2026-09-29 踩到）。
    """
    p = Path(p)
    if p.is_absolute():
        return p
    for base in (PROJ, HERE):
        c = base / p
        if c.exists():
            return c
    return PROJ / p   # 都不存在 → 保持原基准，让报错路径可读


# ── 单段检查（出片前逐段调用；不依赖队列其它项）──────────────────────────
def check_item(shot: str, prompt_path: Path, duration: float | None,
               style_hint: str | None = None) -> list[dict]:
    """段级自洽检查：文件 / 字数 / 画风 / 高危词。返回结论列表。"""
    R: list[dict] = []

    def add(level, rid, msg, ev=""):
        R.append({"level": level, "rule": rid, "msg": msg, "evidence": ev})

    if not prompt_path.exists():
        add("FAIL", "F1", f"{shot} prompt 文件不存在：{prompt_path}", str(prompt_path))
        return R
    try:
        txt = prompt_path.read_text(encoding="utf-8", errors="replace")
    except Exception as exc:  # noqa: BLE001
        add("FAIL", "F1", f"{shot} prompt 读取失败：{exc}", str(prompt_path))
        return R
    body = nz(txt)
    n = len(body)

    if n == 0:
        add("FAIL", "F2", f"{shot} prompt 是空白文件", str(prompt_path))
        return R
    if n < MIN_CHARS:
        add("FAIL", "F2", f"{shot} prompt 仅 {n} 字（<{MIN_CHARS}），描述不足以出片", body[:60])
    elif n < WARN_MIN_CHARS or n > WARN_MAX_CHARS:
        add("WARN", "W1", f"{shot} prompt {n} 字，偏离常规区间 [{WARN_MIN_CHARS},{WARN_MAX_CHARS}]", body[:60])
    if n > FAIL_MAX_CHARS:
        add("FAIL", "F2", f"{shot} prompt {n} 字（>{FAIL_MAX_CHARS}），疑似塞入非 prompt 内容", body[:60])

    # 画风前缀：必须**归一化后**匹配 —— 实测同一批 prompt 里「3D卡通」与「3D 卡通」混用
    # （结构化模板版带空格），拿裸串比会 100% 误报（2026-09-29 踩到）
    if style_hint and nz(style_hint) not in body:
        add("WARN", "W2", f"{shot} prompt 缺画风前缀「{style_hint}」→ 与全剧画风可能不统一",
            body[:60])

    hits = [w for w in RISKY_ACTIONS if w in body]
    if hits:
        detail = "；".join(f"{w}={RISKY_ACTIONS[w]}" for w in hits[:3])
        add("WARN", "W3", f"{shot} prompt 命中高危动作词 {hits} → {detail}", body[:80])

    return R


# ── 参考图检查（F8 标注 / F9 存在性）────────────────────────────────────
def check_refs(shot: str, refs, bare_collector: list | None = None) -> list[dict]:
    """校验队列项的 `ref` 参考图列表。

    为什么值得单列一条闸：**H3 的 Ref2VA 是按传入顺序吃参考图的**。
    我们此前的写法是裸路径数组（`["角色库/年糕/参考图/00-定妆照.png", ...]`），
    顺序与角色**没有任何机制可校验** —— 有人调整数组顺序、或换进别的角色的图，
    生成结果会「串味」，而**没有任何东西会报错**（2026-09-29 从外部 QC 库对照发现）。

    分级原则与 F7 一致：**判不定的不报 FAIL**。
      WARN 裸路径 / 混用 / 跨角色（双人同框可能是合法设计）
      FAIL 仅用在客观歧义：`order` 重号（顺序无法确定）、ref 文件不存在

    `bare_collector`：批量队列里几乎所有段都是裸路径，逐条报会刷屏掩盖真问题
    （同 W4 的教训）→ 传入列表则把「裸路径」段名收集起来，由调用方汇总成一条。
    """
    R: list[dict] = []

    def add(level, rid, msg, ev=""):
        R.append({"level": level, "rule": rid, "msg": msg, "evidence": ev})

    if not refs:
        return R
    if not isinstance(refs, list):
        add("FAIL", "F8", f"{shot} 的 ref 不是列表（{type(refs).__name__}）")
        return R

    bare = [r for r in refs if isinstance(r, str)]
    obj = [r for r in refs if isinstance(r, dict)]

    if bare and not obj:
        if bare_collector is not None:
            bare_collector.append(shot)
        else:
            add("WARN", "F8",
                f"{shot} 的 {len(refs)} 张参考图是裸路径、无角色/顺序标注 → Ref2VA 按传入顺序"
                f"读取，顺序或角色错位不会被发现；建议改写成 "
                f'{{"path":…, "role":"character", "name":…, "order":N}}')
    elif bare:
        add("WARN", "F8",
            f"{shot} 的 ref 混用裸路径({len(bare)})与带标注对象({len(obj)}) → 标注体系不统一")

    names = [str(r.get("name")).strip() for r in obj if r.get("name")]
    if len(set(names)) > 1:
        add("WARN", "F8",
            f"{shot} 同段参考图跨 {len(set(names))} 个角色 {sorted(set(names))} → "
            f"确认是有意双人同框（双接触点属 Ref2VA 高危），否则应只锁一个角色")

    orders = [r.get("order") for r in obj if r.get("order") is not None]
    if orders:
        if len(set(orders)) != len(orders):
            add("FAIL", "F8", f"{shot} ref 的 order 有重号：{orders} → 参考图顺序无法确定")
        elif sorted(orders) != list(range(1, len(obj) + 1)):
            add("WARN", "F8", f"{shot} ref 的 order 不是 1..{len(obj)} 连续：{orders}")

    for r in refs:
        p = r if isinstance(r, str) else r.get("path")
        if not p:
            add("FAIL", "F9", f"{shot} ref 项缺 path：{r}")
            continue
        if not resolve(p).exists():
            add("FAIL", "F9", f"{shot} 参考图不存在：{p} → 出片会退化成文生视频（身份无约束）")

    return R


# ── 队列级检查（启动时一次；需要跨段信息）──────────────────────────────
def check_queue(queue: list[dict], script_path: Path | None = None,
                style_hint: str | None = None) -> list[dict]:
    """队列整体检查：逐段自洽 + 槽归属 + **按归属聚合的时长覆盖** + 重复段 + 参考图。"""
    R: list[dict] = []

    def add(level, rid, msg, ev=""):
        R.append({"level": level, "rule": rid, "msg": msg, "evidence": ev})

    # 逐段
    bare_ref_shots: list[str] = []
    for it in queue:
        shot = it.get("shot") or "?"
        if not it.get("prompt"):
            add("FAIL", "F5", f"{shot} 队列项缺 prompt 字段")
            continue
        pf = resolve(it["prompt"])
        R += check_item(shot, pf, it.get("duration"), style_hint)
        R += check_refs(shot, it.get("ref"), bare_collector=bare_ref_shots)

    if bare_ref_shots:
        add("WARN", "F8",
            f"{len(bare_ref_shots)} 个段的参考图是裸路径、无角色/顺序标注（{bare_ref_shots}）"
            f"→ Ref2VA 按传入顺序读取，顺序或角色错位不会被发现；"
            f'建议改写成 {{"path":…, "role":"character", "name":…, "order":N}}')

    # 重复段
    seen: dict[str, int] = {}
    for it in queue:
        seen[it.get("shot") or "?"] = seen.get(it.get("shot") or "?", 0) + 1
    for shot, c in seen.items():
        if c > 1:
            add("FAIL", "F4", f"队列内 {shot} 重复 {c} 次 → 会白烧 {c - 1} 段 GPU 时间")

    # 槽归属 + 时长覆盖
    if script_path and Path(script_path).exists():
        sc = parse_script(load(Path(script_path)))
        slots: dict[str, float] = {}
        for t in sc.get("timeline") or []:
            sl = (t.get("slot") or "").strip()
            if sl and t.get("dur") is not None:
                slots[sl] = float(t["dur"])
        exact = {k for k in slots}
        lower = {k.lower() for k in slots}

        group: dict[str, float] = {}   # 槽 -> 队列该槽下所有段的 duration 之和
        unknown: set[str] = set()      # 槽 -> 该槽下有段没写 duration（覆盖无法判定）
        unresolved: list[str] = []
        inferred: list[str] = []
        for it in queue:
            shot = (it.get("shot") or "").strip()
            d = it.get("duration")
            try:
                d = float(d) if d is not None else None
            except (TypeError, ValueError):
                d = None
            owner = None
            if shot in exact or shot.lower() in lower:
                owner = next((k for k in slots if k.lower() == shot.lower()), shot)
            else:
                b = base_of(shot)
                if b in exact or b.lower() in lower:
                    owner = next((k for k in slots if k.lower() == b.lower()), b)
                    inferred.append(shot)
            if owner is None:
                unresolved.append(shot)
                continue
            if d is None:
                unknown.add(owner)
            group[owner] = group.get(owner, 0.0) + (d or 0.0)

        for shot in unresolved:
            add("WARN", "W4", f"{shot} 在剧本槽表里找不到归属（既非精确匹配、去尾字母也不匹配）"
                             f"→ 确认是新增段还是段名笔误")
        if inferred:
            # 汇总成一条：拆分出的子段属正常形态，逐条报会刷屏掩盖真问题
            add("WARN", "W4",
                f"{len(inferred)} 个段靠「去尾字母」归属到槽（{inferred}）"
                f"→ 长槽拆分为多段生成的正常形态，确认为有意拆分即可忽略")

        for slot, need in slots.items():
            have = group.get(slot)
            if have is None:
                continue   # 本队列没覆盖这个槽（分段队列正常，见 F 覆盖统计）
            if slot in unknown:
                # 队列项没写 duration → 生成端会用默认时长，覆盖**无法判定**。
                # 实测踩到：09-28 的单段重出队列不写 duration，被判成「0s < 槽位」FAIL，
                # 全是误报（2026-09-29）。判不定的事不能报 FAIL。
                add("WARN", "F7",
                    f"槽 {slot} 有段未写 duration → 覆盖无法判定（生成端将用默认时长，"
                    f"已知部分合计 {have:g}s / 槽位 {need:g}s）")
                continue
            if have + 0.01 < need:
                add("FAIL", "F3",
                    f"槽 {slot} 生成时长 {have:g}s < 槽位 {need:g}s → 成片缺料（按归属聚合后仍不足）")
        covered = {k for k in slots if k in group}
        missing = [k for k in slots if k not in group]
        if missing:
            add("WARN", "F6", f"剧本 {len(slots)} 槽中 {len(missing)} 槽未被本队列覆盖：{missing}"
                             f"（若本队列只跑部分段可忽略）",
                f"covered={len(covered)}/{len(slots)}")
    else:
        add("WARN", "F3", "未提供 --script，跳过「槽时长覆盖」与「槽归属」检查"
                          "（这两条是本关最有价值的判据，建议始终提供）")

    return R


def summarize(R: list[dict]) -> dict:
    fails = [r for r in R if r["level"] == "FAIL"]
    warns = [r for r in R if r["level"] == "WARN"]
    return {"fail": len(fails), "warn": len(warns), "pass": 0,
            "failed_rules": sorted({r["rule"] for r in fails}),
            "warn_rules": sorted({r["rule"] for r in warns}),
            "results": R}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--queue", required=True, help="队列 JSON（list 或 {shots:[...]}）")
    ap.add_argument("--script", default=None, help="剧本 md（槽时长真值源）")
    ap.add_argument("--style-hint", default=None,
                    help="画风前缀关键词（如「3D卡通」），缺失则记为 WARN")
    ap.add_argument("--json", action="store_true", help="打印结构化结论")
    args = ap.parse_args()

    qp = resolve(args.queue)
    if not qp.exists():
        print(f"✗ 队列文件不存在：{qp}", file=sys.stderr)
        return 1
    raw = json.loads(qp.read_text(encoding="utf-8"))

    # ── 退役队列（retired / superseded）：不检、不跑 ──────────────────────
    # 产线迭代中队列会不断被后继取代（「建产线阶段可以不断重跑」）或执行完毕。
    # 旧队列若继续参与检查，会长期以 FAIL 形式刷屏，把真问题淹掉。
    # 两种退役语义共用一套标记：`superseded_by`（有后继）/ `retired`（已执行完毕）。
    if isinstance(raw, dict) and (raw.get("superseded_by") or raw.get("retired")):
        succ = raw.get("superseded_by")
        why = raw.get("retired_reason") or raw.get("superseded_reason") or "已退役"
        summ = {"fail": 0, "warn": 0, "superseded_by": succ, "retired_reason": why,
                "queue": qp.name, "shots": len(raw.get("shots") or []), "results": []}
        if args.json:
            print(json.dumps(summ, ensure_ascii=False, indent=2))
        else:
            print(f"═══ gate_prompt.py ｜ {qp.name} ═══")
            print(f"  · 已退役（{'superseded' if succ else 'retired'}）"
                  + (f" → 后继：{succ}" if succ else ""))
            print(f"    原因：{why}")
            print("    → 不执行任何检查；退役队列不再投产，保留仅供追溯")
        return 0

    if isinstance(raw, dict):
        queue = raw.get("shots") or raw.get("queue") or []
        args.script = args.script or raw.get("script")
        args.style_hint = args.style_hint or raw.get("style_hint")
    else:
        queue = raw
    if not isinstance(queue, list) or not queue:
        print("✗ 队列为空或格式不对", file=sys.stderr)
        return 1

    script_path = resolve(args.script) if args.script else None
    R = check_queue(queue, script_path, args.style_hint)
    summ = summarize(R)
    summ["queue"] = qp.name
    summ["shots"] = len(queue)

    if args.json:
        print(json.dumps(summ, ensure_ascii=False, indent=2))
    else:
        print(f"═══ gate_prompt.py ｜ {qp.name} ｜ {len(queue)} 段 ═══")
        for r in R:
            mark = "✗" if r["level"] == "FAIL" else "⚠"
            print(f"  {mark} [{r['rule']}] {r['msg']}")
            if r.get("evidence"):
                print(f"        ⟨{r['evidence'][:100]}⟩")
        print(f"\n结论：FAIL {summ['fail']} / WARN {summ['warn']}")
        if summ["fail"]:
            print("→ 存在 FAIL：**不要在修复前启动队列**（每段白烧 1.8–2.5h GPU）")
        else:
            print("→ 无 FAIL，可启动队列")

    outdir = HERE / "_prompt_gate"
    outdir.mkdir(exist_ok=True)
    (outdir / f"{qp.stem}_promptgate.json").write_text(
        json.dumps(summ, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8", newline="")
    return 2 if summ["fail"] else 0


if __name__ == "__main__":
    sys.exit(main())
