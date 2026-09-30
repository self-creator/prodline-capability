#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
gate_text.py —— 第 2.5 关「文本层结构门禁」（剧本 ↔ 分镜稿 ↔ 配音实测）

**它是什么**：把 shuohao-skills 的**结构门**装成本项目版，**时限判据全部换成实测值**。

  · 结构门（吸收）：槽↔镜覆盖对账 / 镜号连续 / 逐镜时长对账 / 台词字数 / speaker 在场 / 同框人数
  · 时限门（替换）：**不用**「字数 ÷ 4.5 + 拍数 × 2.5」的估算公式，改用三方交叉对账
                   ① 剧本槽表声明  ② 分镜表声明  ③ 配音轨实测（dialogue_manifest）

**为什么必须换掉它的时限公式**（实测，见 `E1对照体检_shuohao录用验证.md` §3.1）：
同一份 E1 剧本、同一批台词画面，拆 41 拍判「超 23.3 秒」FAIL，拆 26 拍判「通过」——
两版都自圆其说。该公式把估时误差**转嫁成对拆拍粒度的判决**，不是客观判据。
本项目的时限判据一律**拿实测标定**（L2/L3/L4 同理），不可主观调。

纯规则、纯 CPU、零 API、不占 GPU，<1 秒，可与出片队列并行。

用法：
    P="<HOME>/.workbuddy/binaries/python/versions/3.13.12/python.exe"
    "$P" gate_text.py --script 编剧/分集剧本/第01集_xxx.md \\
        --boards 分镜/黄金三集分镜脚本.md \\
        --dialogue 配音/E1_gptsovits/dialogue_manifest.json --ep 1

退出码：0 = 无 FAIL（WARN 不算失败）| 1 = 用法错误 | 2 = 存在 FAIL
产物：<_text_gate>/<剧本名>_text.json（结构化结论）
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
from gate_editing import load, parse_boards, parse_script  # noqa: E402

MAX_LINE_CHARS = 35   # 单句台词上限（沿 shuohao 默认；一口气说不完的台词也生成不了）
MAX_ONSCREEN = 3      # 单镜同框人数上限（超了必须有拆解说明 —— 与 UAT 抓到的「2 人变 8 人」同源）
CN_NUM = {"一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5,
          "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def key_of(s: str):
    """'1-4A' / '1-2b' / '1-10' -> (1, 4) / (1, 2) / (1, 10)；槽与镜共用同一 key。"""
    m = re.match(r"^(\d+)-(\d+)[A-Za-z]?$", (s or "").strip())
    return (int(m.group(1)), int(m.group(2))) if m else None


def kname(k) -> str:
    return "%d-%d" % k


def parse_dur(s):
    m = re.search(r"(\d+(?:\.\d+)?)", s or "")
    return float(m.group(1)) if m else None


LEDGER_DEFAULT = Path(_proj_mod().PROJ.as_posix()) / "prop_ledger.json"


def load_ledger() -> dict | None:
    """道具台账（项目根 prop_ledger.json）。找不到 → 返回 None（T10 报 INFO「未检查」）。"""
    p = LEDGER_DEFAULT
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def nz(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


def check(script: dict, boards: dict | None, dialogue: list | None, ep: int,
          max_chars: int, max_onscreen: int) -> list[dict]:
    R: list[dict] = []

    def add(level, rid, msg, ev=""):
        R.append({"level": level, "rule": rid, "msg": msg, "evidence": ev})

    slots = script["timeline"]
    shots = (boards or {}).get("shots") or []

    total_slot = sum(s["dur"] for s in slots)
    total_shot = sum(parse_dur(sh["dur"]) or 0 for sh in shots) if shots else None

    # ── T1 槽 ↔ 镜 覆盖（治「16 槽 vs 10 镜」的两份真值源）────────────────
    if not shots:
        add("WARN", "T1", "未提供分镜稿，槽↔镜对账跳过")
        sk, mk = {}, {}
    else:
        sk, mk, bad = {}, {}, []
        for s in slots:
            k = key_of(s["slot"])
            (sk.setdefault(k, []).append(s) if k else bad.append(s["slot"]))
        for sh in shots:
            k = key_of(sh["id"])
            if k:
                mk.setdefault(k, []).append(sh)
        if bad:
            add("WARN", "T1", f"槽名无法解析成「集-镜」：{'、'.join(bad)}")
        miss_s = [k for k in sorted(sk) if k not in mk]
        miss_k = [k for k in sorted(mk) if k not in sk]
        if miss_s:
            add("FAIL", "T1", f"{len(miss_s)} 个槽组没有分镜覆盖",
                "；".join(f"{kname(k)}←" + "、".join(x["slot"] for x in sk[k]) for k in miss_s))
        if miss_k:
            add("FAIL", "T1", f"{len(miss_k)} 个分镜在剧本槽表里没有来源（下游凭空多出来的镜）",
                "、".join(kname(k) for k in miss_k))
        if not miss_s and not miss_k:
            add("PASS", "T1", f"槽↔镜覆盖完整：{len(slots)} 个槽 → {len(sk)} 个槽组 ↔ {len(mk)} 个分镜，双向无遗漏")

    # ── T2 镜号连续性 ──────────────────────────────────────────────────────
    if shots:
        nums = sorted(k[1] for k in mk if k[0] == ep)
        if nums:
            exp = list(range(1, len(nums) + 1))
            if nums == exp:
                add("PASS", "T2", f"第 {ep} 集镜号连续：1–{len(nums)}，无重无跳")
            else:
                add("FAIL", "T2", f"第 {ep} 集镜号不连续", f"实际 {nums}，应为 1–{len(nums)}")

    # ── T3 逐镜时长对账（槽合计 = 镜声明）────────────────────────────────
    if shots:
        diff = []
        for k in sorted(set(sk) & set(mk)):
            s_sum = sum(x["dur"] for x in sk[k])
            shd = parse_dur(mk[k][0]["dur"])
            if shd is not None and abs(s_sum - shd) > 0.01:
                parts = "+".join(f"{x['dur']:g}" for x in sk[k])
                diff.append(f"{kname(k)}：槽 {parts}={s_sum:g}s ≠ 镜 {shd:g}s")
        if diff:
            add("FAIL", "T3", f"{len(diff)} 个镜的时长与剧本槽合计不符", "；".join(diff))
        else:
            add("PASS", "T3", f"逐镜时长对账通过（{len(set(sk) & set(mk))} 个镜）")

    # ── T4 总时长三方对账（槽表 / 分镜表 / 剧本声明）─────────────────────
    t4 = []
    if total_shot is not None and abs(total_slot - total_shot) > 0.01:
        t4.append(f"槽表合计 {total_slot:g}s ≠ 分镜表合计 {total_shot:g}s")
    dec = script.get("declared_len")
    if dec is not None and abs(dec - total_slot) > 0.01:
        t4.append(f"剧本声明片长 {dec:g}s ≠ 槽表合计 {total_slot:g}s")
    if t4:
        add("FAIL", "T4", "总时长三方对账不符", "；".join(t4))
    else:
        add("PASS", "T4", f"总时长自洽：槽表 = 分镜表 = {total_slot:g}s"
                          + (f"（剧本声明 {dec:g}s）" if dec is not None else ""))
    bd = (boards or {}).get("declared_len")
    if bd is not None and total_shot is not None and abs(bd - total_shot) > 0.01:
        add("WARN", "T4", f"分镜稿表头声明「每集 {bd:g}s」≠ 本集实际 {total_shot:g}s",
            "该表头是黄金三集共用模板；下游若照它排期就会错")

    # ── T5 配音实测落位（时限判据 = 实测，不是公式）──────────────────────
    if dialogue:
        over = [d for d in dialogue if d["end"] > total_slot + 0.01 or d["start"] < -0.01]
        if over:
            add("FAIL", "T5", f"{len(over)} 句台词落在片长之外（0–{total_slot:g}s）",
                "；".join(f'#{d["index"]}「{d["text"][:10]}」{d["start"]}–{d["end"]}s' for d in over))
        else:
            d_end = max(d["end"] for d in dialogue)
            d_net = sum(d["dur"] for d in dialogue)
            add("PASS", "T5", f"配音实测落位合法：{len(dialogue)} 句，末句止于 {d_end:g}s / 片长 {total_slot:g}s",
                f"台词净占 {d_net:.2f}s，留白 {total_slot - d_net:.2f}s")
        # 台词装得进所在镜：镜内台词净时长 ≤ 该镜容量（画外音跨镜，豁免）
        hows = {nz(ln["text"]): (ln["how"] or "") for ln in (script.get("lines") or [])}
        tight = []
        for k in sorted(set(sk) & set(mk)):
            span = sk[k]
            cap = sum(x["dur"] for x in span)
            net = sum(x["dur"] for x in dialogue
                      if "画外" not in hows.get(nz(x["text"]), "")
                      and any(s["start"] <= x["start"] < s["end"] for s in span))
            if net > cap + 0.01:
                tight.append(f"{kname(k)}：台词净占 {net:.2f}s > 镜容量 {cap:g}s")
        if tight:
            add("FAIL", "T5b", f"{len(tight)} 个镜装不下其中的台词", "；".join(tight))

    # ── T6 单句台词字数（一口气说不完的台词生成不了）────────────────────
    if dialogue:
        over = [d for d in dialogue if len(nz(d["text"])) > max_chars]
        if over:
            add("FAIL", "T6", f"{len(over)} 句台词超 {max_chars} 字",
                "；".join(f'#{d["index"]}「{d["text"][:12]}」{len(nz(d["text"]))} 字' for d in over))
        else:
            mx = max(len(nz(d["text"])) for d in dialogue)
            add("PASS", "T6", f"单句台词均在 {max_chars} 字内（最长 {mx} 字）")

    # ── T7 speaker 在场（画外音豁免）──────────────────────────────────────
    lines = script.get("lines") or []
    if lines:
        scenes_by_no = {s["no"]: s for s in script["scenes"]}
        bad = []
        for ln in lines:
            m = re.search(r"(\d+)", ln["scene"] or "")
            no = int(m.group(1)) if m else None
            sc = scenes_by_no.get(no)
            if sc is None:
                bad.append(f'#{ln["n"]} 引用了不存在的场次「{ln["scene"]}」')
                continue
            if "画外" in (ln["how"] or "") or "VO" in (ln["how"] or ""):
                continue                                    # 画外音/心声：本就不在画面里
            blob = sc["visual"] + sc["note"]
            if ln["who"] not in blob:
                bad.append(f'#{ln["n"]}「{ln["who"]}」不在场 {no} 的画面或备注里')
        if bad:
            add("FAIL", "T7", f"{len(bad)} 条台词的角色不在该场", "；".join(bad))
        else:
            add("PASS", "T7", f"speaker 在场对账通过（{len(lines)} 条，画外音已豁免）")

    # ── T8 同框人数（>上限须带拆解说明）──────────────────────────────────
    hits = []
    pat_d = re.compile(r"(\d+)\s*个?人")
    pat_c = re.compile(r"([两二三四五六七八九十])\s*个?人")
    for sc in script["scenes"]:
        for m in pat_d.finditer(sc["visual"]):
            if int(m.group(1)) > max_onscreen:
                hits.append((f"场 {sc['no']}", m.group(0)))
        for m in pat_c.finditer(sc["visual"]):
            v = CN_NUM.get(m.group(1), 0)
            if v > max_onscreen:
                hits.append((f"场 {sc['no']}", m.group(0)))
    if hits:
        add("WARN", "T8", f"{len(hits)} 处提到超过 {max_onscreen} 人同框，须确认有拆解说明",
            "；".join(f"{a}「{b}」" for a, b in hits))
    else:
        add("PASS", "T8", f"未发现超过 {max_onscreen} 人同框的描述")

    # ── T9 时间密度（时长 vs 拍数）────────────────────────────────────────
    # 外部硬规则：短槽塞太多拍 = 观感赶、生成端也吃不下（一镜里动作越多越糊）。
    # ⚠️ 诚实说明：剧本**没有人工标注的「拍」**，本关用**画面描述的分句数**作近似。
    #    它是**上限检测**（分句多 ≠ 拍数多，但分句少必然拍数少），因此只用来报 WARN。
    dense, calc = [], 0
    for sc in script["scenes"]:
        d = sc.get("dur") or 0
        vis = nz(sc.get("visual") or "")
        if not d or not vis:
            continue
        beats = len([x for x in re.split(r"[。！？；\n]+", vis) if x.strip()])
        calc += 1
        if d <= 5 and beats > 3:
            dense.append(f"场{sc['no']}（{sc.get('slot') or '—'}）：{d:g}s 画面 {beats} 句（{d / beats:.2f}s/句）")
        elif 8 <= d <= 10 and beats > 6:
            dense.append(f"场{sc['no']}（{sc.get('slot') or '—'}）：{d:g}s 画面 {beats} 句（{d / beats:.2f}s/句）")
    if dense:
        add("WARN", "T9", f"{len(dense)} 个槽的时间密度偏高（拍数用**画面分句数近似**）",
            "；".join(dense) + "　→ 短槽塞多拍会糊、长槽塞少拍会拖；建议拆槽或删拍")
    else:
        add("PASS", "T9", f"时间密度正常（{calc} 个场次；≤5s 未超 3 句 / 8–10s 未超 6 句）",
            "拍数 = 画面描述分句数（近似；剧本无人工拍数标注）")

    # ── T10 道具台账（跨槽状态连续性）─────────────────────────────────────
    # 由 UAT 创作者视角独立抓到的「饺子量连续变化」反推而来 ——
    # **没有台账，就没有任何环节在检查「同一件东西在两个镜头里对不对得上」**。
    led = load_ledger()
    if led is None:
        add("INFO", "T10", "未找到道具台账 prop_ledger.json → 跨槽道具连续性**未检查**",
            "这是盲区（不是通过）：道具数量/状态跳变目前无人对账")
    else:
        props = led.get("props") or []
        # ⚠️ 槽名必须**归一化后比较**：剧本槽表用粗名（`1-2`），出片/台账用细分名（`1-2b`）
        #    —— 这是「同一内容两种粒度」，不是账实不符（实测第一版把 8 条全误报）。
        slot_keys = {key_of(s["slot"]): s["slot"] for s in slots if key_of(s["slot"])}
        bad_ref, jumps = [], []
        for p in props:
            nm = p.get("name") or p.get("id")
            states = p.get("states") or []
            refs = set(p.get("slots") or []) | {st.get("slot") for st in states if st.get("slot")}
            refs |= set(p.get("closeup_required") or [])
            for r in sorted(x for x in refs if x):
                k = key_of(r)
                if not k or k[0] != ep:
                    continue      # 非本集的槽 → 留给对应集的质检，不在本集报「账实不符」
                if k not in slot_keys:
                    bad_ref.append(f"{nm}→{r}")
            ordered = sorted([st for st in states if key_of(st.get("slot")) in slot_keys],
                             key=lambda x: key_of(x["slot"]))
            for i in range(len(ordered) - 1):
                a, b = ordered[i], ordered[i + 1]
                # 状态比较优先用 `phase`（机器可比的阶段标识，如 on/off/满/空）；
                # 没写 phase 才退化为比 state 文本 —— 文本常带修饰语（「亮（余光照在店内）」），
                # 直接比会造出假跳变（实测吊灯 1-5b↔1-6a 被误报）。
                pa = a.get("phase") or a.get("state")
                pb = b.get("phase") or b.get("state")
                if pa == pb:
                    continue
                ka, kb = key_of(a["slot"]) or (0, 0), key_of(b["slot"]) or (0, 0)
                via = [v for v in (b.get("transition_via") or [])
                       if key_of(v) in slot_keys and ka <= (key_of(v) or (0, 0)) <= kb]
                if not via:
                    jumps.append(f"{nm}：{a['slot']}「{a.get('state')}」→ {b['slot']}"
                                 f"「{b.get('state')}」之间**没有承载这个变化的镜头**")
        if bad_ref:
            add("WARN", "T10", f"{len(bad_ref)} 处台账引用了不存在的槽（账实不符）",
                "；".join(bad_ref[:8]) + "　→ 要么台账过时，要么槽被改名/删除")
        if jumps:
            add("WARN", "T10", f"{len(jumps)} 处**道具状态跳变无过程承载**"
                              f"（＝观众看到的「这东西怎么突然变了」）",
                "；".join(jumps) + "　→ 补一个承载变化的镜头，或在 transition_via 里指明")
        if not bad_ref and not jumps:
            add("PASS", "T10", f"道具台账对账通过：{len(props)} 件道具、状态链与槽位一致",
                "；".join(p.get("name") or p.get("id") for p in props))

    return R


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--script", required=True)
    ap.add_argument("--boards")
    ap.add_argument("--dialogue", help="dialogue_manifest.json（配音实测，时限判据的来源）")
    ap.add_argument("--ep", type=int, default=1)
    ap.add_argument("--max-chars", type=int, default=MAX_LINE_CHARS)
    ap.add_argument("--max-onscreen", type=int, default=MAX_ONSCREEN)
    ap.add_argument("--outdir")
    a = ap.parse_args()

    sp = Path(a.script)
    if not sp.exists():
        print(f"剧本不存在：{sp}", file=sys.stderr)
        return 1
    script = parse_script(load(sp))

    boards = None
    if a.boards:
        bp = Path(a.boards)
        if not bp.exists():
            print(f"分镜稿不存在：{bp}", file=sys.stderr)
            return 1
        boards = parse_boards(load(bp), a.ep)

    dialogue = None
    if a.dialogue:
        dp = Path(a.dialogue)
        if dp.exists():
            dialogue = json.loads(dp.read_text(encoding="utf-8"))
        else:
            print(f"配音清单不存在（跳过实测对账）：{dp}", file=sys.stderr)

    res = check(script, boards, dialogue, a.ep, a.max_chars, a.max_onscreen)

    icon = {"FAIL": "✗", "WARN": "⚠", "PASS": "✓"}
    print("═" * 68)
    print(f"第 2.5 关·文本层结构门禁 ｜ {sp.name}"
          + (f"  ↔  {Path(a.boards).name} 第{a.ep}集" if boards else "  （仅剧本自检）")
          + (f"  ↔  配音实测 {len(dialogue)} 句" if dialogue else ""))
    print("═" * 68)
    for r in res:
        print(f"  {icon[r['level']]}  [{r['rule']}] {r['msg']}")
        if r["evidence"]:
            print(f"           ↳ {r['evidence']}")

    fails = [r for r in res if r["level"] == "FAIL"]
    warns = [r for r in res if r["level"] == "WARN"]
    print("─" * 68)
    print(f"FAIL {len(fails)} ｜ WARN {len(warns)} ｜ PASS {len([r for r in res if r['level'] == 'PASS'])}")
    if fails:
        print("→ 拒收：先改上游文本，**不要用「换 seed 重出」去修输入错误**（重出只治生成随机性）。")

    out = Path(a.outdir) if a.outdir else (HERE / "_text_gate")
    out.mkdir(parents=True, exist_ok=True)
    jf = out / f"{sp.stem}_text.json"
    jf.write_text(json.dumps(
        {"script": str(sp), "boards": a.boards, "ep": a.ep,
         "dialogue": a.dialogue, "results": res,
         "summary": {"FAIL": len(fails), "WARN": len(warns)}},
        ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"结构化结论：{jf}")
    return 2 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
