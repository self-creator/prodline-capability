# -*- coding: utf-8 -*-
"""gate_scene.py —— 阶段 6：场景一致性（补上七阶段最后一个空白）

为什么需要
──────────
同一场景在不同镜头里色温/光照/时代元素一变，观众立刻出戏 —— 这是 AI 视频**最明显的破绽**。
此前阶段 6 完全靠肉眼：分镜写了「场景02基准图」，但没人核对
① 基准图到底在不在 ② 五张基准图之间会不会撞 ③ 出片画面像不像那个场景。

判据（遵守本项目铁律：**判不定的事不报 FAIL**）
────────────────────────────────────────────
  S1 场景台账对账 分镜引用的「场景NN」↔ 场景库 `NN-*.png`，缺基准图 = FAIL
  S2 基准图规格与卫生  分辨率/比例、.orig 冗余副本、废弃文件混排
  S3 场景间可分化 两场景基准图太像 → 观众以为同一地点
                 （**同地点不同状态自动豁免**：文件名共享 ≥2 连字，如「雪夜老街」↔「雪后放晴老街」）
  S4 出片↔场景   分段成片抽帧 vs 声明场景，不像 = WARN（需 --shots-dir）
                 ⚠ **判据边界**：基准图是空场景概念图，人物/特写主导的镜头里语义嵌入会被
                 人物带偏（实测相似度掉到 0.15–0.25）→ 本判据**只对外景/大远景有效**，
                 室内近景判不定（报 INFO，不误报）。判据用**相对排序**而非绝对阈值。
  S5 跨段色调漂移 同一场景的不同段之间 BGR 均值差过大 = WARN（需 --shots-dir）

环境：<SOFT>/LatentSync/.venv/Scripts/python.exe（cv2 + onnxruntime，全 CPU）
用法：
  python gate_scene.py --boards ../分镜/黄金三集分镜脚本.md
  python gate_scene.py --boards <分镜.md> --shots-dir ../成片/E1        # 加 S4/S5
  python gate_scene.py --boards <分镜.md> --json _scene.json
退出码：0 = 无 FAIL ｜ 1 = 用法错 ｜ 2 = 存在 FAIL
"""
from __future__ import annotations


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

import argparse
import glob
import json
import os
import re
import sys

import cv2
import numpy as np
from pathlib import Path

ROOT = _proj_mod().PROJ.as_posix()
SCENE_DIR = os.path.join(ROOT, "场景库")
MODEL = _proj_mod().LATENTSYNC_ROOT.as_posix() + r"/checkpoints/dinov2/dinov2-small.onnx"

TH = {
    "min_side": 512,          # 基准图短边
    "scene_warn": 0.75,       # 两场景基准图相似度高于此 → 可能撞（非同源时）
    # S4 判据分两级（2026-09-29 人眼核实后定稿）：
    #   ① **绝对地板**：画面里**根本看不到场景**时（人物特写 / 极暗 / 场景占比极小），
    #      与任何场景基准图的相似度都极低 → 判不定（INFO）。
    #      实测锚点：主角特写（1-2b）语义最高仅 ~0.24、小兽主角扒门缝特写（1-9a）同样低；
    #      而外景大远景可达 0.425 —— 0.30 正好把「特写」与「能看到景」分开。
    #      ⚠️ 没有这一级，特写段会被下面的相对判据误判成「场景不符」（实踩）。
    #   ② **双通道相对判据**：语义 + 色调各自问「最像的是不是声明场景」，
    #      两通道都不指向才报 WARN。
    "shot_floor": 0.30,       # 全场景最高相似度低于此 → 画面里看不到场景，判不定（INFO）
    "shot_margin": 0.05,      # （保留）相对余量，当前判据用通道投票，不靠它
    "drift_warn": 42.0,       # 同场景跨段 BGR 均值欧氏距离
}

IMG_EXT = (".png", ".jpg", ".jpeg", ".webp")
EXCLUDE_MARK = (".orig.", "_废弃_", "_thumb_", "_原始_", "_t.")
MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32) * 255.0
STD = np.array([0.229, 0.224, 0.225], dtype=np.float32) * 255.0
SZ = 224
_SESS = None


# ────────────────────────── 基础工具 ──────────────────────────
def sess():
    global _SESS
    if _SESS is None:
        import onnxruntime as ort
        _SESS = ort.InferenceSession(MODEL, providers=["CPUExecutionProvider"])
    return _SESS


def imread_u(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


def norm(v):
    n = float(np.linalg.norm(v))
    return v / n if n > 0 else v


def cos(a, b):
    return float(np.dot(a, b))


def dino_emb(img):
    x = cv2.resize(img, (SZ, SZ), interpolation=cv2.INTER_CUBIC)
    x = cv2.cvtColor(x, cv2.COLOR_BGR2RGB).astype(np.float32)
    x = (x - MEAN) / STD
    out = sess().run(None, {sess().get_inputs()[0].name: x.transpose(2, 0, 1)[None]})[0]
    return norm(np.asarray(out, dtype=np.float32).reshape(-1))


def bgr_mean(img):
    s = cv2.resize(img, (64, 64), interpolation=cv2.INTER_AREA)
    return s.reshape(-1, 3).mean(axis=0).astype(np.float32)


def hue_round(img):
    small = cv2.resize(img, (128, 128), interpolation=cv2.INTER_AREA)
    h = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)[:, :, 0].astype(np.float32) * (2 * np.pi / 180)
    ang = float(np.arctan2(np.sin(h).mean(), np.cos(h).mean()))
    return ang * 180 / np.pi % 180


def hue_d(a, b):
    d = abs(a - b) % 180
    return min(d, 180 - d)


def tone_sig(img):
    """**色调/光照签名** —— S4 的第二通道（专治室内近景）。

    为什么需要它（2026-09-29 实测边界）：
      DINOv2 是**语义**嵌入。画面被人物/特写主导时，它与"空场景概念图"的相似度
      掉到 0.15–0.25 —— 无论是不是同一个地方。语义通道在室内近景上**结构性失效**。
      但"这一段的**色调与光照**"仍应贴近声明场景：饺子馆暖黄吊灯 vs 雪夜老街冷蓝。

    签名 = 归一化直方图拼接（H 色相 12 桶 / S 饱和 6 桶 / V 亮度 8 桶），
    **用直方图而不是像素均值** —— 均值对"人物占画面多大比例"极敏感，
    直方图只关心"用了哪些颜色、各占多少"，对构图变化鲁棒。
    """
    small = cv2.resize(img, (128, 128), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    h = cv2.calcHist([hsv], [0], None, [12], [0, 180]).flatten()
    s = cv2.calcHist([hsv], [1], None, [6], [0, 256]).flatten()
    v = cv2.calcHist([hsv], [2], None, [8], [0, 256]).flatten()
    return norm(np.concatenate([h, s, v]).astype(np.float32))


def tone_sim(a, b):
    """归一化直方图的余弦相似度（∈[0,1]）"""
    return float(np.dot(a, b))


# ────────────────────────── 场景库枚举 ──────────────────────────
def load_scenes():
    """返回 {编号: {name, path, w, h, vec, bgr, hue}} 与 被排除列表"""
    scenes, skipped = {}, []
    for p in sorted(glob.glob(os.path.join(SCENE_DIR, "*"))):
        if not p.lower().endswith(IMG_EXT):
            continue
        base = os.path.basename(p).lower()
        if any(m in base for m in EXCLUDE_MARK):
            skipped.append(os.path.basename(p))
            continue
        m = re.match(r"^(\d{1,2})[-_]", os.path.basename(p))
        if not m:
            skipped.append(os.path.basename(p))
            continue
        im = imread_u(p)
        if im is None:
            continue
        h, w = im.shape[:2]
        scenes[m.group(1)] = {
            "name": os.path.basename(p), "path": p, "w": w, "h": h,
            "vec": dino_emb(im), "bgr": bgr_mean(im), "hue": hue_round(im),
            "tone": tone_sig(im),
        }
    return scenes, skipped


def shared_run(a, b, k=2):
    """两文件名是否含共同连续 k 汉字子串（判「同地点/同形态」用）。

    ⚠️ **必须先剔除通用词**：实测踩过 —— `01-饺子馆内景_基准图_竖版` 与
    `02-雪夜老街外景_基准图_竖版` 会因共享「基准图」被误判成同一地点（两场景其实毫不相干）。
    """
    generic = ("基准图", "竖版", "概念图", "内景", "外景", "高清", "版本")

    def subs(s):
        s = re.sub(r"\.\w+$", "", s)
        s = re.sub(r"^\d{1,2}[-_]", "", s)
        for g in generic:
            s = s.replace(g, "_")
        out = set()
        for w in re.findall(r"[\u4e00-\u9fff]+", s):
            out |= {w[i:i + k] for i in range(len(w) - k + 1)}
        return out

    return subs(a) & subs(b)


# ────────────────────────── 分镜解析 ──────────────────────────
def seg_key(name):
    """段号归一化到**分镜粒度**：文件名 `1-4A` / `1-5a` / `1-6a` → `1-4` / `1-5` / `1-6`。

    本项目两套粒度：分镜表用粗段号（1-4），出片队列用细分段号（1-4A/1-4B）。
    分镜是场景归属的**唯一权威**，所以一律归一到分镜粒度再对账。
    """
    m = re.match(r"^(\d+)-(\d+)", name)
    return f"{m.group(1)}-{m.group(2)}" if m else None


def scene_alias(scenes):
    """为每个场景生成「≥2 字连续汉字子串」集合，用于**动态**关键词匹配。

    不硬编码「饺子馆→01」这种映射：场景库里改名/加场景时自动生效。
    通用词（基准图/竖版/概念图/内景/外景）不参与匹配，避免互相误命中。
    """
    generic = {"基准图", "竖版", "概念图", "内景", "外景", "高清", "版本"}
    out = {}
    for i, s in scenes.items():
        stem = re.sub(r"\.\w+$", "", s["name"])
        stem = re.sub(r"^\d{1,2}[-_]", "", stem)
        subs = set()
        for w in re.findall(r"[\u4e00-\u9fff]+", stem):
            for k in range(2, min(len(w), 6) + 1):
                for j in range(len(w) - k + 1):
                    sub = w[j:j + k]
                    if sub not in generic:
                        subs.add(sub)
        out[i] = subs
    return out


def parse_scene_refs(boards, scenes, ep_filter=None):
    """从分镜表提取 {段号: [场景编号...]}。

    识别两类写法，**长匹配优先**：
      ① 显式「场景02」/「场景 02」 —— 最可靠
      ② 隐式关键词（用场景库文件名动态生成候选，取命中最长的）
    若不同场景以**同样长度**命中（如「老街」同时像 02 和 05）→ 判为歧义，不采纳并记 INFO。
    """
    txt = boards.read_text(encoding="utf-8", errors="replace")
    alias = scene_alias(scenes)
    refs, ambiguous, unmarked = {}, {}, []

    for line in txt.splitlines():
        if not line.strip().startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 3:
            continue
        seg = cells[0].strip()
        if not re.match(r"^\d+-\d+[A-Za-z]?$", seg):
            continue
        if re.search(r"字幕卡|黑场大字|无场景", line):
            # 字幕卡/黑场大字：画面是纯黑 + 文字，**本就不承载场景** → 不要求标注，
            # 也不参与关键词推断（否则会像 3-10 那样被「饺子」二字误推成场景01）。
            continue
        if ep_filter and not seg.startswith(f"{ep_filter}-"):
            continue

        found = set(re.findall(r"场景\s*(\d{1,2})", line))
        src = "显式"
        if not found:
            hits = []
            for i, subs in alias.items():
                for sub in subs:
                    if sub in line:
                        hits.append((len(sub), sub, i))
            if hits:
                top = max(h[0] for h in hits)
                best = {(i, sub) for L, sub, i in hits if L == top}
                ids = {i for i, _ in best}
                if len(ids) == 1:
                    found = ids
                    src = f"隐式「{sorted(sub for _, sub in best)[0]}」"
                else:
                    ambiguous[seg] = (top, sorted(ids), sorted({sub for _, sub in best}))
        refs.setdefault(seg, {"ids": sorted(found), "src": src if found else ""})
        if not found and seg not in ambiguous:
            unmarked.append(seg)

    if ambiguous:
        for seg, (L, ids, subs) in sorted(ambiguous.items()):
            unmarked.append(seg)
    return refs, sorted(unmarked), ambiguous


# ────────────────────────── 逐关 ──────────────────────────
def check(boards, shots_dir, seg_list, ep=None):
    R = []

    def add(level, rule, msg, ev=""):
        R.append({"level": level, "rule": rule, "msg": msg, "evidence": ev})

    scenes, skipped = load_scenes()

    # ── S1 台账对账 ──
    refs, unmarked, ambiguous = parse_scene_refs(boards, scenes, ep_filter=ep)
    used = set()
    missing = {}
    for seg, info in refs.items():
        ids = info["ids"]
        if not ids:
            R.append({"level": "INFO", "rule": "S1",
                      "msg": f"{seg}：未能判定场景归属",
                      "evidence": "建议分镜该镜头显式写「场景NN」——下游抽帧对账（S4）依赖它"})
            continue
        if info["src"] and info["src"] != "显式":
            R.append({"level": "INFO", "rule": "S1",
                      "msg": f"{seg}：场景 {','.join(ids)} 由{info['src']}推断",
                      "evidence": "推断可用但脆弱；建议分镜显式写「场景NN」"})
        for i in ids:
            used.add(i)
            if i not in scenes:
                missing.setdefault(i, []).append(seg)
    if missing:
        for i, segs in sorted(missing.items()):
            add("FAIL", "S1", f"分镜引用「场景{i}」但场景库无 `{i}-*.png` 基准图",
                f"涉及段：{'、'.join(segs[:8])} —— 这些段出片无参考基准")
    else:
        n_seg = sum(1 for v in refs.values() if v["ids"])
        add("PASS", "S1", f"场景台账对账通过：{n_seg}/{len(refs)} 段判定出场景，"
                          f"引用到 {len(used)} 个场景，基准图齐备",
            f"场景库 {len(scenes)} 个：{', '.join(sorted(scenes))}")
    if unmarked:
        add("INFO", "S1", f"{len(unmarked)} 段无法判定场景归属（分镜只写了文字描述）",
            "、".join(unmarked[:10]))
    for seg, (L, ids, subs) in sorted(ambiguous.items()):
        add("INFO", "S1", f"{seg}：场景引用歧义 —— 「{'/'.join(subs)}」同时像场景 {'/'.join(ids)}",
            "长度相同的候选无法取舍；建议分镜显式写「场景NN」")
    unused = sorted(set(scenes) - used)
    if unused and not ep:
        # 只在"全量对账"时提示；按集过滤时，未引用属正常（如第 1 集本就不用「祟」的场景）
        add("INFO", "S1", f"场景库有基准图但分镜未引用：场景 {'、'.join(unused)}",
            "可能是后续集备用，或分镜漏标")
    if skipped:
        add("INFO", "S2", f"场景库跳过 {len(skipped)} 个非基准文件", "、".join(skipped[:8]))

    # ── S2 基准图规格 ──
    bad = []
    for i, s in sorted(scenes.items()):
        short = min(s["w"], s["h"])
        if short < TH["min_side"]:
            bad.append(f"场景{i} {s['w']}×{s['h']}")
    if bad:
        add("WARN", "S2", f"{len(bad)} 个场景基准图短边 < {TH['min_side']}px（放大后易糊）",
            "；".join(bad))
    else:
        ex = next(iter(scenes.values())) if scenes else {"w": 0, "h": 0}
        add("PASS", "S2", f"{len(scenes)} 个场景基准图规格达标（示例 {ex['w']}×{ex['h']}）",
            "短边 ≥ " + str(TH["min_side"]))

    # ── S3 场景间可分化 ──
    ids = sorted(scenes)
    pairs = []
    for i in range(len(ids)):
        for j in range(i + 1, len(ids)):
            a, b = ids[i], ids[j]
            pairs.append((cos(scenes[a]["vec"], scenes[b]["vec"]), a, b,
                          shared_run(scenes[a]["name"], scenes[b]["name"])))
    pairs.sort(reverse=True)
    # 只有**超过阈值**才需要判定是否豁免；未超阈值的就是正常可分化
    flagged = [p for p in pairs if p[0] > TH["scene_warn"]]
    if not flagged:
        w = pairs[0]
        add("PASS", "S3", f"场景间可分化：最高相似度 {w[0]:.3f}（场景{w[1]}↔{w[2]}）"
                          f"＜阈值 {TH['scene_warn']}",
            f"{len(pairs)} 对场景基准图两两比对（DINOv2 整体通道）")
    else:
        for sim, a, b, shared in flagged:
            if shared:
                add("PASS", "S3", f"场景{a}↔{b} 相似度 {sim:.3f}（**豁免**：同地点/同形态不同状态）",
                    f"{scenes[a]['name']} ↔ {scenes[b]['name']}；共享「{'/'.join(sorted(shared))}」")
            else:
                add("WARN", "S3", f"场景{a}↔{b} 基准图相似度 {sim:.3f} > {TH['scene_warn']}"
                                  f" → 观众可能以为是同一地点",
                    f"{scenes[a]['name']} ↔ {scenes[b]['name']}；若确为不同地点，建议拉开布景/光照差异")

    # ── S4/S5 出片层（可选） ──
    if shots_dir and os.path.isdir(shots_dir):
        # 实验/衍生成片不参与场景对账（cond = 条件模式试验、-ref = 参考图试验、_裁尾 = 衍生物）
        EXPERIMENT = ("cond", "-ref", "_裁尾", "_raw", "_lipsync")
        shot_frames = {}
        for p in sorted(glob.glob(os.path.join(shots_dir, "*.mp4"))):
            base = os.path.basename(p)
            if any(k in base for k in EXPERIMENT):
                continue
            seg = seg_key(base)          # 归一化到分镜粒度：1-4A / 1-4B → 1-4
            if not seg or (seg_list and seg not in seg_list) or (ep and not seg.startswith(f"{ep}-")):
                continue
            cap = cv2.VideoCapture(p)
            total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
            picks = []
            for frac in (0.25, 0.5, 0.75):
                cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, int(total * frac) - 1))
                ok, f = cap.read()
                if ok:
                    g = cv2.cvtColor(f, cv2.COLOR_BGR2GRAY)
                    if float(g.std()) >= 8.0:      # 过滤黑场/纯色（判据同 gate_beast）
                        picks.append(f)
            cap.release()
            if picks:
                shot_frames.setdefault(seg, []).extend(picks)   # 同段多文件（1-4A+1-4B）合并

        if not shot_frames:
            add("WARN", "S4", f"{shots_dir} 下未找到可分析的分段成片", "跳过 S4/S5")
        else:
            # ── S4 每段 vs 声明场景（**双通道相对判据**，2026-09-29 升级）──────────
            # 通道 A 语义嵌入（DINOv2）：对"场景占比大"的镜头（外景/大远景）强；
            #   但在**人物/特写主导**的室内近景上会失效 —— 实测相似度掉到 0.15–0.25，
            #   无论是不是同一个地方。只靠它 → 室内近景永远"判不定"（上一版的边界）。
            # 通道 B 色调/光照统计：对构图/人物占比不敏感，专治室内近景 ——
            #   饺子馆是暖黄吊灯、雪夜老街是冷蓝，**明暗基调与冷暖**是场景的硬特征。
            # 判法：各通道各自问"最像的是不是声明场景"，**两通道都说不是**才报问题。
            checked, low, unclear = 0, [], []
            for seg, frames in sorted(shot_frames.items()):
                sids = [i for i in (refs.get(seg) or {}).get("ids", []) if i in scenes]
                if not sids:
                    continue
                checked += 1
                sem = {i: max(cos(dino_emb(f), scenes[i]["vec"]) for f in frames)
                       for i in scenes}
                ton = {i: max(tone_sim(tone_sig(f), scenes[i]["tone"]) for f in frames)
                       for i in scenes}
                sem_top = max(sem, key=sem.get)
                ton_top = max(ton, key=ton.get)
                ok_sem, ok_ton = sem_top in sids, ton_top in sids
                s_sem, s_ton = max(sem[i] for i in sids), max(ton[i] for i in sids)
                sem_txt = "、".join(f"场景{i} {v:.3f}"
                                    for i, v in sorted(sem.items(), key=lambda x: -x[1])[:3])
                ton_txt = "、".join(f"场景{i} {v:.3f}"
                                    for i, v in sorted(ton.items(), key=lambda x: -x[1])[:3])
                # ① 绝对地板：画面里看不到任何场景（特写/极暗/场景占比极小）→ 判不定
                if max(sem.values()) < TH["shot_floor"]:
                    unclear.append((seg, sids, "地板", "—", s_sem, s_ton, sem_top, ton_top,
                                    f"全场景语义最高仅 {max(sem.values()):.3f}"
                                    f"（< {TH['shot_floor']}）→ 画面里看不到场景，"
                                    f"多半是**人物特写/近景/极暗**，该镜头本就不承载场景信息"))
                    continue
                if ok_sem and ok_ton:
                    continue                                    # 两通道一致指向声明场景
                if ok_sem or ok_ton:
                    which = "语义" if ok_sem else "色调"
                    other = "色调" if ok_sem else "语义"
                    unclear.append((seg, sids, which, other, s_sem, s_ton, sem_top, ton_top,
                                    sem_txt if ok_sem else ton_txt))
                    continue                                    # 只有一通道成立 → 判不定
                low.append((seg, sids, sem_top, ton_top, s_sem, s_ton, sem_txt, ton_txt))
            if unclear:
                for (seg, sids, which, other, s_sem, s_ton, st, tt, txt) in unclear:
                    if which == "地板":
                        add("INFO", "S4", f"{seg}：画面里看不到场景 → **判不定**（{txt}）",
                            "该镜头以**人物/特写**为主（实测：主角特写、小兽主角扒门缝特写都在此列），"
                            "本就不承载场景信息 —— **不是缺陷**，场景一致性对此类镜头不适用")
                    else:
                        add("INFO", "S4", f"{seg}：**{which}通道**指向声明场景 "
                                          f"{'/'.join(sids)}（语义 {s_sem:.3f} / 色调 {s_ton:.3f}），"
                                          f"但{other}通道更偏向场景{tt if which == '语义' else st}",
                            f"双通道不一致 → **判不定，不判 WARN**。{txt}")
            if low:
                for (seg, sids, st, tt, s_sem, s_ton, sem_txt, ton_txt) in low:
                    add("WARN", "S4", f"{seg}：**两通道都不指向**声明场景 {'/'.join(sids)}"
                                      f"（语义最高是场景{st}、色调最高是场景{tt}）→ 疑似场景不符",
                        f"语义排序：{sem_txt}　｜　色调排序：{ton_txt}")
            if not low and not unclear:
                add("PASS", "S4", f"{checked} 段画面与各自声明场景一致"
                                  f"（**语义与色调两通道均指向声明场景**）",
                    f"共分析 {sum(len(v) for v in shot_frames.values())} 帧；"
                    f"判据为**双通道相对排序**，不用绝对阈值")
            if unclear and len(unclear) >= max(1, checked // 2):
                add("INFO", "S4", f"⚠ 判据边界：{len(unclear)}/{checked} 段「判不定」",
                    "语义通道（DINOv2）在**人物/特写主导**的镜头上结构性失效"
                    "（与空场景基准图相似度掉到 0.15–0.25，实测）；"
                    "色调通道在**极暗/低饱和**画面上噪声大。"
                    "**结论：S4 只在「能看到景」的镜头（外景/中远景）上给出确定结论**；"
                    "人物特写类镜头本就不承载场景信息 → 报 INFO 而非 WARN（判不定不判死），"
                    "由人工抽检 + S5 色调漂移佐证补齐")

            # S5 同场景跨段色调漂移
            by_scene = {}
            for seg, frames in shot_frames.items():
                for i in (refs.get(seg) or {}).get("ids", []):
                    if i in scenes:
                        by_scene.setdefault(i, []).append(
                            (seg, np.mean([bgr_mean(f) for f in frames], axis=0)))
            for i, items in sorted(by_scene.items()):
                if len(items) < 2:
                    continue
                arr = np.stack([v for _, v in items])
                med = np.median(arr, axis=0)
                dists = [(float(np.linalg.norm(v - med)), seg) for seg, v in items]
                worst = max(dists)
                if worst[0] > TH["drift_warn"]:
                    add("WARN", "S5", f"场景{i}：{worst[1]} 与其余段色调整体偏离 {worst[0]:.0f}"
                                      f"（阈值 {TH['drift_warn']:.0f}）",
                        f"参与段：{'、'.join(s for s, _ in items)} —— 同场景应保持光照一致")
                else:
                    add("PASS", "S5", f"场景{i}：{len(items)} 段色调一致（最大偏离 {worst[0]:.0f}）",
                        f"段：{'、'.join(s for s, _ in items)}")
    return R


# ────────────────────────── 主流程 ──────────────────────────
def main():
    ap = argparse.ArgumentParser(description="阶段 6：场景一致性")
    ap.add_argument("--boards", required=True, help="分镜脚本 .md")
    ap.add_argument("--shots-dir", help="分段成片目录（启用 S4/S5）")
    ap.add_argument("--seg-list", help="逗号分隔，只检这些段（如 1-1,1-2,2-9）")
    ap.add_argument("--ep", type=int,
                    help="只对账**本集**（如 --ep 1）。"
                         "⚠️ 不传时会横跨全部集对账：第 2/3 集尚未补基准图的新场景"
                         "（如「队长家」「诊室」）会让本关 FAIL —— 那是**真缺口**，"
                         "不是误报，但会掩盖「第 1 集本身是否合格」，故按集质检时请显式传。")
    ap.add_argument("--json")
    a = ap.parse_args()

    bp = a.boards if os.path.isabs(a.boards) else os.path.join(ROOT, a.boards)
    boards = None
    for c in (bp, os.path.join(os.getcwd(), a.boards)):
        if os.path.isfile(c):
            boards = Path(c)
            break
    if not boards:
        print(f"[ERR] 分镜脚本不存在：{a.boards}", file=sys.stderr)
        return 1

    segs = set(x.strip() for x in a.seg_list.split(",")) if a.seg_list else None
    shots = a.shots_dir
    if shots and not os.path.isabs(shots):
        for c in (os.path.join(ROOT, shots), os.path.join(os.getcwd(), shots)):
            if os.path.isdir(c):
                shots = c
                break
    try:
        R = check(boards, shots, segs, ep=a.ep)
    except Exception as ex:
        print(f"[ERR] 执行失败：{ex}", file=sys.stderr)
        return 1

    icon = {"FAIL": "✗", "WARN": "⚠", "PASS": "✓", "INFO": "·"}
    print("═" * 72)
    print(f"阶段 6 场景一致性 ｜ {os.path.basename(boards)}")
    print("  ※ 同场景跨镜跳变是 AI 视频最明显的破绽；本关补此前『完全靠肉眼』的空白")
    print("═" * 72)
    for r in R:
        print(f"  {icon[r['level']]}  [{r['rule']}] {r['msg']}")
        if r["evidence"]:
            print(f"           ↳ {r['evidence']}")
    n = {k: sum(1 for r in R if r["level"] == k) for k in ("FAIL", "WARN", "PASS", "INFO")}
    print("─" * 72)
    print(f"FAIL {n['FAIL']} ｜ WARN {n['WARN']} ｜ PASS {n['PASS']} ｜ INFO {n['INFO']}")
    if n["FAIL"]:
        print("→ 拒收：场景基准图缺失会让下游出片无参考。先补基准图。")

    if a.json:
        with open(a.json, "w", encoding="utf-8") as w:
            json.dump({"stage": 6, "boards": boards, "thresholds": TH,
                       "summary": n, "results": R}, w, ensure_ascii=False, indent=2)
        print(f"结构化结论：{a.json}")
    return 2 if n["FAIL"] else 0


if __name__ == "__main__":
    sys.exit(main())
