#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
gate_editing.py —— 第 5 阶段「编辑实现」门禁（剧本 ↔ 分镜/prompt 一致性 + 结构体检）

定位（七阶段工作流的第 5 关，见 `七阶段工作流门禁.md`）：
    剧本 = **权威真值源**；分镜稿 / 制作参数 = 下游。下游只允许「引用 + 补充」，
    不允许「改写」。本门禁检的就是「下游有没有忠实于上游」+「上游自己有没有自相矛盾」。

**为什么把门禁放在这一关**：这一关的改动成本是「秒」，而它下游的每一关都是分钟→小时级。
实测锚点：改一条 prompt = 秒；重出 1 段视频 = 1.8–2.5 小时 GPU（1-6a 6610s / 1-9a 8930s）。
在这一关抓住一个结构性错误，等于省下后面一串 GPU 时间。

纯规则、纯 CPU、零模型、不占 GPU，可与出片队列并行。

用法：
    P="<HOME>/.workbuddy/binaries/python/versions/3.13.12/python.exe"
    "$P" gate_editing.py --script 编剧/分集剧本/第01集_xxx.md --boards 分镜/黄金三集分镜脚本.md --ep 1
    "$P" gate_editing.py --script <剧本> --board-only      # 只体检剧本，不比分镜

退出码：0 = 无 FAIL（WARN 不算失败）| 1 = 用法错误 | 2 = 存在 FAIL
产物：<outdir>/<剧本名>_editing.json（结构化结论，供下游/复检读取）
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

# ── 词表 ────────────────────────────────────────────────────────────────────
PUNCT = "，。？！、；：\u201c\u201d\u2018\u2019（）《》〈〉…—～·「」『』\"'()[]{}!?,.;:　 \t\r\n"

# 大肢体 / 手部位移类「过程动作」：静帧槽里出现 = 自相矛盾（静帧承载不了过程）
BIG_ACTIONS = [
    "走", "跑", "拉下", "拉起", "推开", "扑", "墩", "扔", "甩", "转身", "起身", "站起",
    "坐下", "抬头", "抬起", "伸手", "伸出", "拿起", "放下", "掏出", "握", "搭", "勾",
    "缠", "捻", "剥", "撕", "踩", "跳", "后退", "走向", "端起", "捧",
]
# 面部微动作不进上表：静帧 + Ken Burns 里「眨/张嘴/转头」属 L2 完整性判据的活（有效变化像素占比）

RISKY_ACTIONS = {
    "搭": "手/爪精细接触，同框双接触点 = Ref2VA 高危",
    "勾": "缠绕类动作，AI 易崩",
    "缠": "缠绕类动作，AI 易崩",
    "捻": "精细手部动作，静帧方案覆盖不了",
    "握": "持握动作，AI 手部高危",
    "墩": "带重量感的持握+放置，AI 持握高危",
    "骑": "人+物同框，易出空车/无人驾驶",
    "拉下": "卷闸门栅格 = 摩尔纹",
    "拾": "精细手部",
    "拂": "精细手部",
}

STATIC_MARKS = ("静",)          # 场次标记里含「静」即视为静帧槽（【静+后】【静帧+后】）

# 非角色画面运动元素（A3b 用）：静帧槽必须至少声明一种，否则平台判「图片轮播」违规。
MOTION_WORDS = ("雪", "粒子", "灯焰", "火焰", "火苗", "蒸汽", "热气", "烟", "掠影", "影子",
                "晃", "摆动", "飘", "飞舞", "Ken Burns", "推", "拉", "流光", "反光",
                "雨", "风", "波纹", "涟漪", "呼吸感", "微动", "闪")


def strip_punct(s: str) -> str:
    return "".join(ch for ch in s if ch not in PUNCT)


def load(p: Path) -> str:
    return p.read_text(encoding="utf-8")


# ── 剧本解析 ────────────────────────────────────────────────────────────────
def parse_script(text: str) -> dict:
    out = {"declared_len": None, "timeline": [], "scenes": [], "lines": []}

    m = re.search(r"片长\s*(\d+(?:\.\d+)?)\s*秒", text)
    if m:
        out["declared_len"] = float(m.group(1))

    # 时间轴总览：| 1 | 1-1 | 0.0-3.0 | 3s | ... |
    for ln in text.splitlines():
        m = re.match(r"^\|\s*\d+\s*\|\s*([\dA-Za-z\-]+)\s*\|\s*([\d.]+)-([\d.]+)\s*\|\s*(\d+(?:\.\d+)?)\s*s\s*\|", ln)
        if m:
            out["timeline"].append({"slot": m.group(1), "start": float(m.group(2)),
                                    "end": float(m.group(3)), "dur": float(m.group(4))})

    # 场次块
    blocks = re.split(r"^###\s*", text, flags=re.M)[1:]
    for b in blocks:
        head = b.splitlines()[0] if b.splitlines() else ""
        mh = re.match(r"场\s*(\d+)\s*｜(.+)", head)
        if not mh:
            continue
        scene = {"no": int(mh.group(1)), "head": head.strip(), "slot": None, "mark": None,
                 "dur": None, "visual": "", "note": ""}
        m = re.search(r"\*\*时长\*\*：\s*(\d+(?:\.\d+)?)\s*s", b)
        if m:
            scene["dur"] = float(m.group(1))
        m = re.search(r"槽\s*([\d\-]+)\s*(?:（([\dA-Za-z\-/]+)）)?", b)
        if m:
            s_no, s_name = m.group(1), m.group(2)
            if s_name:
                scene["slot"] = s_name                       # 形如 槽 4（1-4A）｜【拆】
            else:
                try:                                         # 形如 槽 2 ｜【静帧+后】（无槽名，按序号回填）
                    scene["slot"] = out["timeline"][int(s_no) - 1]["slot"]
                except Exception:  # noqa: BLE001
                    scene["slot"] = None
        # 静/视标记只认「槽」那一行里的【】：标题行也常带【】（如「内景 · 夜【集尾钩子】」），
        # 用「块内第一个【】」会抓错（实测把场 11 的【不给脸】当场次标记 → 整场漏检）。
        mline = next((ln for ln in b.splitlines() if "槽" in ln and "【" in ln), "")
        m = re.search(r"槽[^【]*【([^】]+)】", mline)
        if m:
            scene["mark"] = m.group(1)
        mv = re.search(r"\*\*画面\*\*\s*\n(.*?)(?=\n\*\*|\Z)", b, re.S)
        if mv:
            scene["visual"] = mv.group(1)
        mn = re.search(r"\*\*导演备注\*\*\s*\n(.*?)(?=\n---\s*$|\n###|\Z)", b, re.S)
        if mn:
            scene["note"] = mn.group(1)
        out["scenes"].append(scene)

    # 台词与音轨核对表
    idx = text.find("台词与音轨核对表")
    if idx >= 0:
        for ln in text[idx:].splitlines():
            m = re.match(r"^\|\s*(\d+)\s*\|\s*([^|]+?)\s*\|\s*([^|]+?)\s*\|\s*([^|]+?)\s*\|\s*([^|]+?)\s*\|\s*([^|]*?)\s*\|\s*$", ln)
            if not m:
                continue
            out["lines"].append({"n": int(m.group(1)), "t": m.group(2).strip(),
                                 "who": m.group(3).strip(), "text": m.group(4).strip(),
                                 "scene": m.group(5).strip(), "how": m.group(6).strip()})
    return out


# ── 分镜稿解析 ──────────────────────────────────────────────────────────────
def parse_boards(text: str, ep: int) -> dict:
    seg = None
    m = re.search(rf"^##\s*第\s*{ep}\s*集.*?$(.*?)(?=^##\s|\Z)", text, re.S | re.M)
    if m:
        seg = m.group(1)
    shots = []
    if seg:
        for ln in seg.splitlines():
            m2 = re.match(r"^\|\s*(\d+)-(\d+)\s*\|\s*([^|]+?)\s*\|\s*([^|]+?)\s*\|\s*([^|]*?)\s*\|\s*([^|]*?)\s*\|\s*([^|]*?)\s*\|", ln)
            if m2:
                shots.append({"id": f"{m2.group(1)}-{m2.group(2)}", "num": int(m2.group(2)),
                              "dur": m2.group(3).strip(), "visual": m2.group(5).strip(),
                              "audio": m2.group(6).strip(), "note": m2.group(7).strip(),
                              "raw": ln})
    declared = None
    if seg:
        m3 = re.search(r"每集\s*(\d+)\s*秒", text)
        if m3:
            declared = float(m3.group(1))
    return {"shots": shots, "declared_len": declared}


# ── 检查 ────────────────────────────────────────────────────────────────────
def check(script: dict, boards: dict | None, ep: int) -> list[dict]:
    R: list[dict] = []

    def add(level, rid, msg, ev=""):
        R.append({"level": level, "rule": rid, "msg": msg, "evidence": ev})

    slots = script["timeline"]
    total = sum(s["dur"] for s in slots)

    # A1 剧本：槽位时长加总 vs 声明片长
    if script["declared_len"] is not None and slots:
        d = abs(total - script["declared_len"])
        if d > 2:
            add("FAIL", "A1", f"剧本槽位时长加总 {total:g}s ≠ 声明片长 {script['declared_len']:g}s（差 {d:g}s）",
                f"{len(slots)} 个槽")
        else:
            add("PASS", "A1", f"剧本时长自洽：{total:g}s ≈ 声明 {script['declared_len']:g}s（{len(slots)} 槽）")

    # A2 台词字数 > 10
    over = [(l["n"], l["text"], len(strip_punct(l["text"]))) for l in script["lines"]
            if len(strip_punct(l["text"])) > 10]
    if over:
        for n, t, c in over:
            add("WARN", "A2", f"台词 #{n} 超过 10 字（{c} 字）", f"「{t}」")
    elif script["lines"]:
        add("PASS", "A2", f"台词字数全部 ≤10 字（{len(script['lines'])} 句）")

    # A3 静帧槽 vs 过程动作（含「有声明 / 无声明」分流）
    #
    # 分流依据（L0 两级语义，2026-09-29 确立）：逐场【静】= **确定清单**（制作指令）；
    # 文字清单「可静帧」= **允许上限**。本关只对**有【静】声明**的槽做"能否承载"判定；
    # **无声明的槽一律按视频处理**，并在报告里显式分开——这就是"区分有声明/无声明"的落点。
    #
    # ⚠ 不采用"词表猜无声明静帧"的写法：实测本剧本 3/3 误报 ——
    #   『静止一拍』是**节奏**、『一动不动』是**角色状态**、『静态接触』是**接触方式**，
    #   都不是静帧声明。用词表判"无声明静帧"会把正常文学描写当成违规。
    dcl = [sc for sc in script["scenes"]
           if sc["mark"] and any(k in sc["mark"] for k in STATIC_MARKS)]
    n_und = len(script["scenes"]) - len(dcl)
    dcl_lbl = "、".join(f"场{sc['no']}({sc.get('slot') or '—'})" for sc in dcl) or "无"
    hit3 = []
    for sc in dcl:
        for w in BIG_ACTIONS:
            i = sc["visual"].find(w)
            if i < 0:
                continue
            # 「别人扔**的**冷馒头」= 过去分词作定语，不是本镜动作
            if sc["visual"][i + len(w):i + len(w) + 1] == "的":
                continue
            # 持续态不算「过程动作」：「手**还**握着门绳」是状态镜该有的写法
            if re.search(r"[还正已仍]|一直", sc["visual"][max(0, i - 6):i]):
                continue
            hit3.append((sc, w, sc["visual"][max(0, i - 12):i + 14].replace("\n", " ")))
    for sc, w, ctx in hit3:
        add("FAIL", "A3", f"场 {sc['no']} 标记【{sc['mark']}】= 静帧，但画面里出现过程动作「{w}」", f"…{ctx}…")
    if not hit3:
        add("PASS", "A3", "有【静】声明的槽未出现大肢体/手部过程动作")
    # A3a 声明分流：**独立成条**，无论 A3 是否 FAIL 都报 —— 让人随时看得到
    # "哪些槽有静帧指令、哪些按视频处理"，这是"区分有声明/无声明"的可查留痕。
    add("PASS", "A3a",
        f"静帧声明分流：**有声明 {len(dcl)} 个槽**（{dcl_lbl}）；"
        f"其余 {n_und} 个槽**无静帧声明 → 按视频处理**")

    # ── A3b 静帧槽必须声明「非角色画面运动」──────────────────────────────
    # 依据：① 剧本自己的制作规范（第 310 行）：「可静帧 + 后期补运动……但每处**必须有
    #        非角色的画面运动**（雪粒子 / 灯焰 / 蒸汽 / 掠影），否则判『图片轮播』违规」；
    #       ② 平台低质红线同样把「静态图轮播」列为违规。
    # 结论：**【静】是上游声明**（声明先行），但声明了还不够 —— 必须同时给出"画面里
    #       什么在动"。缺了这条，静帧就从"省钱的设计"退化成"违规的偷懒"。
    # 判据：静帧槽的（导演备注 + 画面）里必须出现非角色的运动元素词。
    silent = []
    for sc in script["scenes"]:
        if not sc["mark"] or not any(k in sc["mark"] for k in STATIC_MARKS):
            continue
        blob = (sc.get("note") or "") + (sc.get("visual") or "")
        if not any(w in blob for w in MOTION_WORDS):
            silent.append(f"场{sc['no']}（{sc.get('slot') or '—'}）")
    if silent:
        add("WARN", "A3b", f"{len(silent)} 个**静帧槽未声明「非角色画面运动」**", "；".join(silent)
            + "　→ 平台把「静态图 + 无运动」判为**图片轮播**违规；剧本规范本身也要求写明"
              "（雪粒子/灯焰/蒸汽/掠影/Ken Burns 轻推）")
    else:
        add("PASS", "A3b", "静帧槽均已声明非角色画面运动",
            "检的词表：" + "/".join(MOTION_WORDS[:10]) + " …")

    # A4 人数跳变
    popre = [re.compile(r"从\s*([一两二三四五六七八九十\d]+)\s*个?人.{0,8}?变成?了?\s*([一两二三四五六七八九十\d]+)\s*个?人"),
             re.compile(r"([一两二三四五六七八九十\d]+)\s*人\s*(?:→|->|变成?)\s*([一两二三四五六七八九十\d]+)\s*人")]
    hit4 = []
    for sc in script["scenes"]:
        for pr in popre:
            m = pr.search(sc["visual"])
            if m:
                hit4.append((sc, m.group(0)))
    for sc, ev in hit4:
        add("WARN", "A4", f"场 {sc['no']} 出现人数变化「{ev}」→ 必须写成独立镜头硬切，禁止 AI 单镜生成人数增长", ev)
    if not hit4:
        add("PASS", "A4", "未发现单镜人数跳变表述")

    # A5 高危动作
    hit5 = []
    for sc in script["scenes"]:
        for w, why in RISKY_ACTIONS.items():
            i = sc["visual"].find(w)
            if i < 0:
                continue
            if sc["visual"][i + len(w):i + len(w) + 1] == "的":        # 「握勺的手」= 定语
                continue
            if re.search(r"[还正已仍]", sc["visual"][max(0, i - 6):i]):  # 「手还握着门绳」= 状态
                continue
            hit5.append((sc, w, why))
    for sc, w, why in hit5:
        add("WARN", "A5", f"场 {sc['no']} 命中高危动作「{w}」：{why}", sc["visual"][:60].replace("\n", " "))
    if not hit5:
        add("PASS", "A5", "未命中高危动作词表")

    # ── 跨文档 ──
    if boards:
        snums = sorted({int(s["slot"].split("-")[1][0:2].rstrip("aAbBcC")) if "-" in s["slot"] else -1
                        for s in script["timeline"] if "-" in s["slot"]})
        bnums = sorted({s["num"] for s in boards["shots"]})
        missing = [n for n in snums if n not in bnums]
        if missing:
            add("FAIL", "B1", f"分镜稿未覆盖剧本槽号：{missing}", f"剧本槽 {snums} / 分镜镜号 {bnums}")
        elif snums:
            add("PASS", "B1", f"分镜稿覆盖全部剧本槽号（剧本 {len(snums)} 组 / 分镜 {len(bnums)} 镜）")

        # B2 分镜时长 vs 声明
        bd = 0.0
        for s in boards["shots"]:
            m = re.match(r"([\d.]+)", s["dur"])
            if m:
                bd += float(m.group(1))
        if boards["declared_len"] and abs(bd - boards["declared_len"]) > 2:
            add("WARN", "B2", f"分镜稿实际镜长加总 {bd:g}s ≠ 声明「每集 {boards['declared_len']:g} 秒」（差 {abs(bd-boards['declared_len']):g}s）",
                f"{len(boards['shots'])} 镜")

        # 「剧本说不 X / 删 X / 禁 X，分镜却还写 X」——只在同镜号内、且分镜那句没有否定上下文时报 FAIL
        # 引号可带可不带：`不黑场` / `不做拉门动作` / `删掉"墩碗"的重量动作` / `删"车走"`
        nega = re.compile(r"(?:不(?:做|要|得|再)?|删(?:掉)?|禁(?:止)?)[「\u201c\u201d\"']?([\u4e00-\u9fa5]{2,4})")
        conflicts = []
        for sc in script["scenes"]:
            if not sc["slot"] or "-" not in sc["slot"]:
                continue
            num = int(re.split(r"[A-Za-z]", sc["slot"].split("-")[1])[0])
            b = next((x for x in boards["shots"] if x["num"] == num), None)
            if not b:
                continue
            for mm in nega.finditer(sc["note"] + sc["visual"]):
                word = mm.group(1)
                if word in b["raw"]:
                    i = b["raw"].find(word)
                    pre = b["raw"][max(0, i - 8):i]
                    if not re.search(r"[不禁止删勿]", pre):
                        conflicts.append((sc["slot"], word, b["id"], b["raw"][max(0, i - 20):i + 20]))
        for slot, word, bid, ev in conflicts:
            add("FAIL", "B3", f"剧本槽 {slot} 已否定「{word}」，分镜镜 {bid} 仍写出该处理", f"…{ev}…")
        if not conflicts:
            add("PASS", "B3", "未发现「上游否定 / 下游照做」对撞")

        # B4 镜号粒度差异（信息性）
        if len(snums) != len(bnums):
            add("WARN", "B4", f"两套镜号粒度不同：剧本 {len(snums)} 组槽 / 分镜 {len(bnums)} 镜 → 必须维护映射表，否则执行时对不上号",
                f"剧本 {script['timeline'][0]['slot']}… / 分镜 {boards['shots'][0]['id']}…")
    return R


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        pass

    ap = argparse.ArgumentParser(description="第 5 阶段编辑实现门禁：剧本 ↔ 分镜一致性 + 结构体检")
    ap.add_argument("--script", required=True, help="剧本 md（权威真值源）")
    ap.add_argument("--boards", default=None, help="分镜稿 md（可比对时传）")
    ap.add_argument("--ep", type=int, default=1, help="集号，用于从分镜稿取对应段落")
    ap.add_argument("--outdir", default=None, help="结论 json 输出目录（默认 = 剧本同目录）")
    ap.add_argument("--board-only", action="store_true", help="只体检剧本，不比分镜")
    a = ap.parse_args()

    sp = Path(a.script)
    if not sp.exists():
        print(f"剧本不存在：{sp}", file=sys.stderr)
        return 1
    script = parse_script(load(sp))

    boards = None
    if a.boards and not a.board_only:
        bp = Path(a.boards)
        if not bp.exists():
            print(f"分镜稿不存在：{bp}", file=sys.stderr)
            return 1
        boards = parse_boards(load(bp), a.ep)
        if not boards["shots"]:
            print(f"分镜稿里没解析到第 {a.ep} 集的镜头行（检查表头格式）", file=sys.stderr)
            boards = None

    res = check(script, boards, a.ep)

    print("═" * 68)
    print(f"第 5 阶段·编辑实现门禁 ｜ {sp.name}" + (f"  ↔  {Path(a.boards).name} 第{a.ep}集" if boards else "  （仅剧本自检）"))
    print("═" * 68)
    icon = {"FAIL": "✗ FAIL", "WARN": "⚠ WARN", "PASS": "✓ PASS"}
    for r in res:
        print(f"  {icon[r['level']]}  [{r['rule']}] {r['msg']}")
        if r["evidence"]:
            print(f"           ↳ {r['evidence']}")

    fails = [r for r in res if r["level"] == "FAIL"]
    warns = [r for r in res if r["level"] == "WARN"]
    print("─" * 68)
    print(f"FAIL {len(fails)} ｜ WARN {len(warns)} ｜ PASS {len([r for r in res if r['level']=='PASS'])}")
    if fails:
        print("→ 拒收：先改上游（剧本/分镜/prompt），**不要用「换 seed 重出」去修输入错误** ——")
        print("  重出只对「生成随机性」有效；输入错误重出 2 轮同样是浪费（见 run_queue.py 的 QC_MAX_ROUNDS 注释）。")

    outdir = Path(a.outdir) if a.outdir else sp.parent
    outdir.mkdir(parents=True, exist_ok=True)
    jf = outdir / f"{sp.stem}_editing.json"
    jf.write_text(json.dumps({"script": str(sp), "boards": str(a.boards) if boards else None,
                              "ep": a.ep, "results": res,
                              "summary": {"FAIL": len(fails), "WARN": len(warns)}},
                             ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"结构化结论：{jf}")
    return 2 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
