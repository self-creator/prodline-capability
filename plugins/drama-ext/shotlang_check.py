#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""shotlang_check.py —— 分镜语言门禁（分镜级，gen 之前拦截，零烧卡）

═══ 为什么需要它 ═══
2026-10-11 取证（禁忌之夏 19 镜）：分镜 visual 只有景别（全景/中景/特写），
**没有任何显式运镜指令**，H3 模板运镜词频为 0 ⇒ 生成期运镜全凭模型随机。
同日四层 GitHub 调研（人物/动作/场景/blocking，见 docs/分镜提示词四层优化GitHub调研.md）
补齐其余四维：每层都有「提示词写法（sbSystem 约束）+ 可机判检验（本门禁）」两半。
（来源：Rylaispirit MIT、jordangaston 四段式、SamurAIGPT MIT、nigo-studio/ai-film-skills MIT、
Emily2040/seedance-motion MIT、livingghost blocking 概念、Higgsfield Hell Grind 定场法；
查证日期 2026-10-11，明细见 engine knowledge/directing/gen-*.md。）

本门禁管**分镜语言本身**（写在分镜里的对不对）：
  · motion_scan.py 管"成片动没动"（反 PPT 轮播，成片级）
  · 本脚本管"分镜里写的镜头语言对不对"（分镜级，gen 前拦，省 GPU）

═══ 判什么（全部可机判，不烧卡） ═══
运镜层（A~F，2026-10-11 上午版）：
  A. 一镜一主运镜：cam.move 矛盾对 → FAIL（A2 visual 与 cam 矛盾 / A3 首句转场词 → WARN）
  B. 速度-时长匹配：短镜复杂/快速运动、复杂运动时长不足 → FAIL
  C. framing 完整性：move≠static 时 framing 必填 → FAIL
  D. 景别单调 / 钩子缺景别 → WARN
  E. 对话切镜：连续同角色同景别 → WARN（跳切感）
  F. cam 字段缺失（旧版分镜）→ WARN 迁移提示
人物层（G）：
  G1. 负面词 no-X（"没有胡子"会把胡子画进画面）→ WARN（visual 与 chars 锚点都查）
  G2. 裸代词作主语开头 → FAIL；从句代词主语 → WARN（模型认错人/换脸的隐性诱因）
动作层（I）：
  I1. 弱情绪词（"很紧张"这类不可拍形容）→ WARN（改可拍动作）
  I2. 台词镜未锁机位（lines 非空且 move≠static）→ WARN（口型门同源问题，预防优于检验）
  I3. beats 终点秒与 frames 不吻合（>1.5s）→ FAIL
  I4. 超短台词（净台词 ≤2 字）→ FAIL（2026-10-11 禁忌之夏实证：H3 音画联合
      生成对 ≤2 字台词/语气词发不出声，zd-02「妈……」whisper sim 0.00、zd-05「吻我。」
      sim 0.167——生成后验收必挂还白烧整轮 GPU，生成前拦，改台词比事后重烧便宜几个数量级）
场景层（H）：
  H1. sceneSpec 缺失（新版四层分镜无场景对象表）→ WARN 迁移提示
  H2. shot.scene 引用不存在于 sceneSpec → FAIL
  H3. 有 sceneSpec 但 shot.scene 字段缺失 → WARN
blocking 层（K）：
  K1. blocking 缺失（新版四层分镜无调度字段）→ WARN 迁移提示
  K2. blocking.who 为空 → FAIL
  K3. 同场景相邻镜同角色朝向翻转且无"转身"提示 → WARN（轴线/反向跳变）
  K4. 出画方向与下镜入画方向矛盾 → WARN
  K5. 场景首镜无定场提示（大全景/空镜/定场）→ WARN（1 秒认片场法）

═══ 五态 ═══
  PASS  全部合格
  FAIL  存在 A/B/C/G2/H2/I3/I4/K2 类硬伤（与 sbSystem 硬约束口径一致）
  WARN  仅软伤（不阻断，报出来人工过目 / 进 digest）
  UNVERIFIED 读不到/解析不了 storyboard
退出码：0 PASS/WARN ｜ 2 FAIL ｜ 3 UNVERIFIED

用法：
    python shotlang_check.py --storyboard 分镜.json
    python shotlang_check.py --storyboard 分镜.json --json      # 机器可读
    python shotlang_check.py --storyboard 分镜.json --digest    # 生成经验库进料（gen-*.md 候选条目）

═══ 自我进化闭环 ═══
  sbSystem 约束 → storyboard schema → 本门禁 FAIL/WARN → --digest 按层聚合
  → 人工过目后粘贴进 knowledge/directing/gen-*.md（[单例]起）→ 规律级经验回注
  sbSystem 常量 → 下一部片生效。分层归属：A~F=gen-cam / G=gen-char / H=gen-scene /
  I=gen-motion / K=gen-block。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date
from pathlib import Path

# ── 运镜词表（识别用；与 sbSystem 硬约束同一口径） ──────────────
_CONTRADICT = [
    ("推近", "拉远"), ("dolly in", "dolly out"), ("推进", "后退"),
    ("pan left", "pan right"), ("左摇", "右摇"), ("左移", "右移"),
    ("升起", "下降"), ("crane up", "crane down"), ("推", "拉"),
]
_COMPLEX = ("crane", "orbit", "环绕", "whip", "甩镜", "bullet time", "子弹时间",
            "dolly zoom", "希区柯克变焦", "fpv", "穿越机")
_SPEED_FAST = ("fast", "急", "猛", "快")
SHOT_SIZES = ("大全景", "大特写", "远景", "全景", "中景", "近景", "特写",
              "过肩", "ots", "俯拍", "仰拍", "平拍")

# ── visual 首句转场词（"镜头切至…"是剪辑指令而非画面描述，sbSystem 8c 已禁） ──
_TRANSITION_START = re.compile(r"^镜头(切至|切到|推向|推近|拉远|拉至|摇向|摇至|移向|移至|转向|停在|扫过|缓慢|慢慢|缓缓|缓推|缓拉)")

# ── 人物层词表 ────────────────
_NEG_PAT = re.compile(r"(没有|不是|不带|不戴|不穿|不再|毫无|没有一丝)[^，。；,;]{0,6}")
_PRONOUN_START = re.compile(r"^(他|她|它|他们|她们|它们)[^，。]")
_PRONOUN_CLAUSE = re.compile(r"[，。；,;](他|她|它)(?=[^们])")

# ── 动作层词表 ────────────────
_WEAK_EMO = ("很紧张", "非常紧张", "很伤心", "很生气", "很愤怒", "很害怕", "很恐惧",
             "很开心", "很高兴", "很绝望", "很痛苦", "愤怒地", "悲伤地", "紧张地",
             "开心地", "绝望地", "痛苦地", "伤心地", "害怕地", "震惊地")
_BEATS_END = re.compile(r"(\d+(?:\.\d+)?)\s*[-~～]\s*(\d+(?:\.\d+)?)\s*s(?:econd)?\s*[:：]")

# ── blocking 层词表 ───────────
_FACE_L = ("朝画左", "面向画左", "面朝画左", "朝左", "面向左", "面朝左", "视线朝左")
_FACE_R = ("朝画右", "面向画右", "面朝画右", "朝右", "面向右", "面朝右", "视线朝右")
_EXIT_PAT = re.compile(r"出画(左|右)")
_ENTER_PAT = re.compile(r"(?:从|自)(左|右)(?:侧)?(?:入画|走进|走入)")
_ESTABLISH = ("大全景", "空镜", "定场", "全景", "远景")


def _cam_of(shot):
    """取 (move, speed, framing)；cam 缺失时从 visual 兜底正则。"""
    cam = shot.get("cam") or {}
    move = (cam.get("move") or "").strip().lower()
    speed = (cam.get("speed") or "").strip().lower()
    framing = (cam.get("framing") or "").strip()
    visual = (shot.get("visual") or "").strip()
    if not move:
        m = re.search(r"运镜[:：]\s*([^，。;；]+)", visual)
        if m:
            move = m.group(1).strip().lower()
    if not move:
        for kw in ("推近", "拉远", "dolly in", "dolly out", "左摇", "右摇",
                   "左移", "右移", "升起", "下降", "跟拍", "环绕", "静止",
                   "缓慢推进", "轻微推进"):
            if kw in visual.lower():
                move = kw
                break
    return move, speed, framing, bool(cam)


def _size_of(visual):
    v = (visual or "").strip().lower()
    for s in SHOT_SIZES:
        if v.startswith(s):
            return s
    for s in SHOT_SIZES:
        if s in v[:12]:
            return s
    return None


def _facing_of(text):
    """从 blocking who 条目/visual 提取朝向：L / R / None。"""
    if any(k in text for k in _FACE_L):
        return "L"
    if any(k in text for k in _FACE_R):
        return "R"
    return None


def check(storyboard):
    shots = storyboard.get("shots") if isinstance(storyboard, dict) else storyboard
    if not isinstance(shots, list) or not shots:
        return "UNVERIFIED", [], "shots 缺失或为空，判不了"

    chars = storyboard.get("chars") if isinstance(storyboard, dict) else None
    scene_spec = storyboard.get("sceneSpec") if isinstance(storyboard, dict) else None
    has_spec = isinstance(scene_spec, dict) and bool(scene_spec)

    rows, fails, warns = [], [], []
    has_cam, has_scene_ref, has_blocking = 0, 0, 0

    # ── G1: chars 锚点负面词（全局一次） ──
    if isinstance(chars, dict):
        for name, anchor in chars.items():
            m = _NEG_PAT.search(str(anchor))
            if m:
                warns.append((f"chars:{name}", "G1-锚点负面词",
                              f"锚点含 no-X「{m.group(0)}…」——会把被否定物画进画面（nigo-studio 实战教训）"))

    last_face = {}   # (scene, char) -> L/R
    prev_exit = None # (shot_id, 方向)
    prev_scene = None

    for s in shots:
        sid = s.get("shot_id") or f"#{s.get('id', '?')}"
        visual = (s.get("visual") or "").strip()
        frames = s.get("frames") or 0
        lines = s.get("lines") or []
        move, speed, framing, cam_given = _cam_of(s)
        if cam_given:
            has_cam += 1
        scene_ref = (s.get("scene") or "").strip()
        if scene_ref:
            has_scene_ref += 1
        blocking = s.get("blocking")
        has_blocking += 1 if isinstance(blocking, dict) else 0

        # ── 运镜层 A/B/C ──
        for a, b in _CONTRADICT:
            if a in move and b in move:
                fails.append((sid, "A-矛盾运镜", f"move 同时含「{a}」「{b}」"))
                break
        dur = frames / 24.0 if frames else 0.0
        is_complex = any(k in move for k in _COMPLEX)
        is_fast = any(k in speed for k in _SPEED_FAST) or any(k in move for k in _SPEED_FAST)
        if move and move != "static":
            if frames and frames <= 72 and (is_complex or is_fast):
                fails.append((sid, "B-速度时长失配",
                              f"{frames}帧({dur:.1f}s)短镜配了复杂/快速运镜「{move}」——摇不完"))
            if frames and frames <= 96 and is_complex:
                fails.append((sid, "B-复杂运动时长不足",
                              f"复杂运动「{move}」需 frames≥120，当前 {frames}"))
        if move and move != "static" and cam_given and not framing:
            fails.append((sid, "C-framing缺失",
                          f"运镜「{move}」未写移动中保持谁/什么可读（cam.framing 空）"))

        # A2. visual 运镜段与 cam 矛盾：static 却写运动动词（实证：首轮四层分镜 9/10 镜犯此病）
        if move in ("static", "静止", "") and cam_given:
            mv = re.search(r"(推向|推近|拉远|摇向|移向|推进|拉至|摇至|转向)", visual)
            if mv:
                warns.append((sid, "A2-visual与cam矛盾",
                              f"cam=static 但 visual 写「{mv.group(1)}」——gen 期模型随机二选一，视点切换应直接写新画面主体"))

        # A3. visual 首句转场词：画面描述被写成剪辑指令（sbSystem 8c 已禁，防回归）
        if _TRANSITION_START.match(visual):
            warns.append((sid, "A3-visual转场词开头",
                          "visual 以「镜头切至/推向」这类转场词作主语开头——画面描述不应是剪辑指令，首句须落在画面主体"))

        # ── 人物层 G ──
        m = _NEG_PAT.search(visual)
        if m:
            warns.append((sid, "G1-负面词no-X", f"visual 含「{m.group(0)}…」——否定词会把被否定物画进画面"))
        if _PRONOUN_START.match(visual):
            fails.append((sid, "G2-代词主语", "visual 以裸代词（他/她）开头——模型会认错人/换脸，必须指名"))
        elif _PRONOUN_CLAUSE.search(visual):
            warns.append((sid, "G2-从句代词", "visual 从句用裸代词作主语，建议指名道姓"))

        # ── 动作层 I ──
        for w in _WEAK_EMO:
            if w in visual:
                warns.append((sid, "I1-弱情绪词", f"「{w}」不可拍——改成可见的身体动作（吸气/攥紧/移开视线）"))
                break
        if lines and move and move != "static":
            warns.append((sid, "I2-台词镜未锁机位",
                          f"台词镜 cam.move={move}——口型镜多动作必漂脸，应 static + 表演（sbSystem 第17条）"))
        beats = s.get("beats")
        if isinstance(beats, list) and beats:
            mlast = None
            for b in beats:
                mm = _BEATS_END.search(str(b))
                if mm:
                    mlast = mm
            if mlast and frames:
                end_sec = float(mlast.group(2))
                if abs(end_sec - dur) > 1.5:
                    fails.append((sid, "I3-beats时长不吻合",
                                  f"beats 终点 {end_sec}s vs frames/24={dur:.1f}s，偏差>1.5s"))

        # I4. 超短台词：H3 音画联合生成对 ≤2 字台词/语气词发声不可靠（2026-10-11 禁忌之夏实证：
        #     zd-02「妈……」whisper sim 0.00、zd-05「吻我。」sim 0.167——台词注入 prompt 无 bug，
        #     是模型层限制；放行 = 烧完整轮 GPU 后验收必挂）。计数只算中/英/数字，标点与
        #     beats 时间前缀（"0~2s:台词"这类）不计入字数。
        for li, line in enumerate(lines):
            raw = str(line)
            mpre = _BEATS_END.search(raw)
            core = re.sub(r"[^0-9A-Za-z一-鿿]", "", raw[mpre.end():] if mpre else raw)
            if 0 < len(core) <= 2:
                fails.append((sid, "I4-超短台词",
                              f"第{li+1}句「{raw}」净台词仅 {len(core)} 字——H3 对 ≤2 字台词发不出声，"
                              f"生成后验收必挂（zd-02/zd-05 实证）。处置：并入前后句或拉长到 ≥3 字"))

        # ── blocking 层 K ──
        if isinstance(blocking, dict):
            who = blocking.get("who")
            if not isinstance(who, list) or not who:
                fails.append((sid, "K2-who为空", "blocking 存在但 who 为空——调度表没写"))
            else:
                cur_face = {}
                for w in who:
                    ws = str(w)
                    name = ws.split("[:：]")[0].split(":")[0].split("：")[0].strip()
                    f = _facing_of(ws)
                    if f:
                        cur_face[name] = f
                # K3: 同场景相邻镜同角色朝向翻转且无转身
                key_scene = scene_ref or prev_scene or "?"
                if prev_scene == key_scene:
                    for name, f in cur_face.items():
                        pf = last_face.get((key_scene, name))
                        if pf and pf != f and "转身" not in visual:
                            warns.append((sid, "K3-朝向跳变",
                                          f"{name} 从朝画{'左' if pf=='L' else '右'}突变为朝画{'左' if f=='L' else '右'}且无转身镜（轴线疑翻）"))
                for name, f in cur_face.items():
                    last_face[(key_scene, name)] = f
            # K4: 出入画连续
            me = _EXIT_PAT.search(visual)
            if me:
                prev_exit = (sid, me.group(1))
            else:
                mi = _ENTER_PAT.search(visual)
                if mi and prev_exit and prev_exit[1] != mi.group(1):
                    warns.append((sid, "K4-出入画反向",
                                  f"上一镜 {prev_exit[0]} 出画{prev_exit[1]}，本镜从{mi.group(1)}入画——读作反向"))
                    prev_exit = None

        rows.append({"shot_id": sid, "size": _size_of(visual),
                     "move": move or None, "frames": frames,
                     "scene": scene_ref or None, "has_blocking": isinstance(blocking, dict)})

    # ── 运镜层 D/E/F ──
    sizes = [r["size"] for r in rows]
    run, run_val = 1, None
    for i, sz in enumerate(sizes):
        if sz and sz == run_val:
            run += 1
            if run >= 3:
                warns.append((rows[i]["shot_id"], "D-景别单调",
                              f"连续 {run} 镜同景别「{sz}」（自 #{rows[i-2]['shot_id']}）"))
        else:
            run, run_val = 1, sz
    hook_sizes = [sz for sz in sizes[:3] if sz in ("大全景", "大特写", "特写", "远景")]
    if not hook_sizes:
        warns.append((rows[0]["shot_id"], "D-钩子缺景别",
                      "开场 3 镜内无特写/大全景/远景——钩子立不住（sbSystem 第12条）"))
    for i in range(1, len(rows)):
        prev, cur = rows[i - 1], rows[i]
        if prev["size"] and prev["size"] == cur["size"]:
            pc = shots[i - 1].get("characters") or []
            cc = shots[i].get("characters") or []
            if pc and cc and set(pc) & set(cc) and (shots[i].get("lines") or shots[i - 1].get("lines")):
                warns.append((cur["shot_id"], "E-疑似跳切",
                              f"与 {prev['shot_id']} 同景别同角色连续拍，确认朝向交替（轴线）"))
    if has_cam < len(shots):
        warns.append((rows[0]["shot_id"], "F-cam字段不全",
                      f"{has_cam}/{len(shots)} 镜带 cam 字段——旧版分镜，建议重新拆分或手工补"))

    # ── 场景层 H（跨镜） ──
    if not has_spec:
        warns.append((rows[0]["shot_id"], "H1-sceneSpec缺失",
                      "无 sceneSpec 场景对象表——空间无状态，同场景跨镜光线/锚点会漂（sbSystem 第18条）"))
    else:
        # H4. 示例污染哨兵：sbSystem 示例措辞逐字混入产出（v2 抄"雪镇街口"，v3 抄"某市某街东段"）
        for _SENT in ("雪镇街口", "青石街", "拴马桩", "幌子/雪堆", "某市某街"):
            if _SENT in json.dumps(scene_spec, ensure_ascii=False):
                warns.append((rows[0]["shot_id"], "H4-疑似示例污染",
                              f"sceneSpec 含示例措辞「{_SENT}」——sbSystem 示例被逐字复制，换中性示例后复查"))
                break
        # H5. 场景碎片化：同一物理空间被拆成多个场景 ID（v3 实证：一间卧室拆成 z01~z08）
        locs = [str((v or {}).get("location", "")).strip() for v in scene_spec.values()]
        dup = {x for x in locs if x and locs.count(x) >= 2}
        if dup:
            warns.append((rows[0]["shot_id"], "H5-场景碎片化",
                          f"{len(scene_spec)} 个场景 ID 中有重复 location（如「{sorted(dup)[0]}」）"
                          f"——同一物理空间应只用一个场景 ID（sbSystem 第18条）"))
        for r in rows:
            if not r["scene"]:
                warns.append((r["shot_id"], "H3-scene引用缺失", "有 sceneSpec 但本镜未填 scene 字段"))
            elif r["scene"] not in scene_spec:
                fails.append((r["shot_id"], "H2-scene引用不存在",
                              f"scene「{r['scene']}」不在 sceneSpec 中（sbSystem 第18条）"))
        # K5: 场景首镜定场
        prev_scene2 = None
        for s, r in zip(shots, rows):
            sc = r["scene"] or prev_scene2
            if sc and sc != prev_scene2 and r["has_blocking"]:
                v = (s.get("visual") or "")
                if not any(k in v for k in _ESTABLISH):
                    warns.append((r["shot_id"], "K5-场景首镜未定场",
                                  f"场景「{sc}」首镜无大全景/空镜定场——先花 1 秒让模型认片场"))
            prev_scene2 = sc or prev_scene2

    if has_blocking < len(shots):
        warns.append((rows[0]["shot_id"], "K1-blocking缺失",
                      f"{has_blocking}/{len(shots)} 镜带 blocking 字段——空间调度层未启用（sbSystem 第20条）"))

    overall = "FAIL" if fails else ("PASS" if not warns else "WARN")
    return overall, {"fails": [list(f) for f in fails], "warns": [list(w) for w in warns],
                     "rows": rows}, None


_LAYER_OF = {"A": "gen-cam", "B": "gen-cam", "C": "gen-cam", "D": "gen-cam",
             "E": "gen-cam", "F": "gen-cam",
             "G": "gen-char", "H": "gen-scene", "I": "gen-motion", "K": "gen-block"}


def digest(detail, source_name):
    """把 FAIL/WARN 按层聚合，输出可粘贴进 knowledge/directing/gen-*.md 的候选条目。"""
    by_layer = {}
    for kind_tag, items in (("FAIL", detail.get("fails", [])), ("WARN", detail.get("warns", []))):
        for sid, kind, msg in items:
            layer = _LAYER_OF.get(kind[:1], "gen-cam")
            by_layer.setdefault(layer, []).append(f"- [{kind_tag}·单例] {kind} · {sid}：{msg}")
    if not by_layer:
        return f"### digest（{source_name}）：本轮零 FAIL 零 WARN，无可沉淀条目。\n"
    out = [f"### digest（{source_name}，{date.today().isoformat()}）——过目后删掉已修复/误报项，粘进对应 gen-*.md\n"]
    for layer in ("gen-cam", "gen-char", "gen-motion", "gen-scene", "gen-block"):
        if layer in by_layer:
            out.append(f"**→ {layer}.md**（{len(by_layer[layer])} 条）")
            out.extend(by_layer[layer])
            out.append("")
    return "\n".join(out)


# ── W2-1 digest 自动进料：条目落盘 _inbox/ + 签名计数（W2-2 升级判据） ──
#
# 设计纪律：
# ① 机器只写 _inbox/ 草稿区，永不直接改 gen-*.md（回注永远留人工闸，防单部片过拟合）；
# ② 去重三层——同轮自检（kind+msg 精确）、跨轮（inbox 已有同 kind+msg）、已回注
#    （gen-*.md 方法论/条目段已含同 kind 文本）；
# ③ 签名 = 判据编号+名称（如 "H4-疑似示例污染"），同签名跨源（不同分镜文件）累计 ≥2
#    即 W2-2 的升 [规律] 候选——单部片内同判据连发只算一次（防一次坏产出刷爆计数）。

def _dedupe_keys(*texts: str) -> set[str]:
    keys: set[str] = set()
    # msg 收到行尾（容忍尾部 <!-- src:... --> 注释）；键必须含完整 msg，否则跨轮去重失效
    pat = re.compile(r"- \[(?:FAIL|WARN)·单例\] (\S+?) · ([^：]+)：(.+?)(?:\s+<!--|$)", re.M)
    for t in texts:
        for m in pat.finditer(t):
            keys.add(f"{m.group(1)}|{m.group(2).strip()}：{m.group(3).strip()}")
    return keys


def _norm_sig(kind: str) -> str:
    return re.sub(r"^([A-K]\d+)-", r"\1·", kind)  # "H4-疑似示例污染" → 稳定签名


def store_digest(detail: dict, source_name: str, knowledge_dir: Path) -> dict:
    """digest 条目写入 knowledge/_inbox/<layer>.md 草稿区，签名计数写 _inbox/stats.json。"""
    inbox = knowledge_dir / "_inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    stats_p = inbox / "stats.json"
    stats: dict = json.loads(stats_p.read_text(encoding="utf-8")) if stats_p.exists() else {}

    items: list[tuple[str, str, str, str]] = []  # (layer, kind_tag, kind, msg)
    for kind_tag, key in (("FAIL", "fails"), ("WARN", "warns")):
        for sid, kind, msg in detail.get(key, []):
            items.append((_LAYER_OF.get(kind[:1], "gen-cam"), kind_tag, kind, f"{sid}：{msg}"))

    seen: set[str] = set()
    added: dict[str, list[str]] = {}
    skipped = {"self": 0, "inbox": 0, "absorbed": 0}
    for layer, kind_tag, kind, msg in items:
        dk = f"{kind}|{msg}"
        if dk in seen:
            skipped["self"] += 1
            continue
        seen.add(dk)
        target_md = knowledge_dir / f"{layer}.md"
        inbox_md = inbox / f"{layer}.md"
        inbox_keys = _dedupe_keys(inbox_md.read_text(encoding="utf-8")) if inbox_md.exists() else set()
        target_keys = _dedupe_keys(target_md.read_text(encoding="utf-8")) if target_md.exists() else set()
        if dk in inbox_keys:
            skipped["inbox"] += 1
        elif dk in target_keys:
            skipped["absorbed"] += 1  # 已回注进 gen-*.md：不再进草稿区
        else:
            added.setdefault(layer, []).append(f"- [{kind_tag}·单例] {kind} · {msg}")
            with inbox_md.open("a", encoding="utf-8") as f:
                f.write(f"- [{kind_tag}·单例] {kind} · {msg}  <!-- src:{source_name} {date.today().isoformat()} -->\n")

    for layer, kind, msg in ((l, k, m) for l, _, k, m in items):
        sig = _norm_sig(kind)
        e = stats.setdefault(sig, {"count": 0, "sources": [], "layers": [], "last": ""})
        if source_name not in e["sources"]:
            e["count"] += 1                       # 跨源才计数（单源连发不刷数）
            e["sources"].append(source_name)
        if layer not in e["layers"]:
            e["layers"].append(layer)
        e["last"] = f"{kind} · {msg[:120]}"
    stats_p.write_text(json.dumps(stats, ensure_ascii=False, indent=1), encoding="utf-8")

    return {"stored": sum(len(v) for v in added.values()), "by_layer": {k: len(v) for k, v in added.items()},
            "skipped": skipped, "stats_file": str(stats_p)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--storyboard", required=True)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--digest", action="store_true", help="输出经验库进料条目（gen-*.md 候选）")
    ap.add_argument("--store", metavar="KNOWLEDGE_DIR",
                    help="W2-1 自动进料：digest 条目落盘 KNOWLEDGE_DIR/_inbox/（去重+签名计数），机器不改 gen-*.md")
    a = ap.parse_args()

    p = Path(a.storyboard)
    if not p.exists():
        print(json.dumps({"overall": "UNVERIFIED", "why": f"文件不存在: {p}"}, ensure_ascii=False))
        sys.exit(3)
    try:
        sb = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:
        print(json.dumps({"overall": "UNVERIFIED", "why": f"JSON 解析失败: {e}"}, ensure_ascii=False))
        sys.exit(3)

    overall, detail, why = check(sb)
    out = {"overall": overall}
    if why:
        out["why"] = why
    else:
        out.update(detail)
        out["summary"] = (f"FAIL {len(detail['fails'])} 条 / WARN {len(detail['warns'])} 条 / "
                          f"共 {len(detail['rows'])} 镜，cam 覆盖 "
                          f"{sum(1 for r in detail['rows'] if r['move'])}/{len(detail['rows'])}，"
                          f"blocking 覆盖 {sum(1 for r in detail['rows'] if r['has_blocking'])}/{len(detail['rows'])}")
    if a.store:
        store_info = store_digest(detail if not why else {"fails": [], "warns": []}, p.stem, Path(a.store))
        if a.json:
            out["digest_store"] = store_info
            print(json.dumps(out, ensure_ascii=False, indent=1))
        else:
            print(f"digest 进料：新增 {store_info['stored']} 条（{store_info['by_layer']}），"
                  f"去重跳过 {store_info['skipped']}，签名计数 {store_info['stats_file']}")
        sys.exit(0)
    if a.digest:
        print(digest(detail if not why else {"fails": [], "warns": []}, p.stem))
    elif a.json:
        print(json.dumps(out, ensure_ascii=False, indent=1))
    else:
        print(f"shotlang 总判: {overall}  {out.get('summary', out.get('why', ''))}")
        for sid, kind, msg in detail.get("fails", []):
            print(f"  FAIL [{kind}] {sid}: {msg}")
        for sid, kind, msg in detail.get("warns", []):
            print(f"  WARN [{kind}] {sid}: {msg}")
    sys.exit(0 if overall in ("PASS", "WARN") else (2 if overall == "FAIL" else 3))


if __name__ == "__main__":
    main()
