#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
deliver.py —— 阶段 8·交付（**生成器**）：把「一条成片」变成「一个可发布的交付包」

**为什么要有它**：`gate_film.py` 解决的是"这条片子技术上合不合格"。
但**合格 ≠ 能发**。红果发布要的是：封面图 + 标题 + 简介 + 话题标签 + AI 标识申报。
E1 成片早就有（`E1_字幕预览.mp4`），**发布物料一份都没有** —— 这就是"两端薄"的后端。

本脚本做三件**自动化**的事（其余交给 `gate_delivery.py` 校验）：

  1. **抽封面候选** —— 从成片按「钩子时刻」抽 3 帧，各出 9:16 与 1:1 两种规格
     红果要求：封面 ≥800×800 或 9:16；本脚本直接给 1080×1920 与 1080×1080
  2. **生成发布物料模板** —— `发布物料.json`（标题候选 / 简介 / 标签 / 标识申报），
     标题骨架从**真实台词**里抽（事件+悬念式，不剧透），供人工定稿
  3. **出交付清单** —— `交付清单.md` 一页核对表：平台规格 + 物料清单 + **人工办理项**

**刻意不做的事**（守红线）：
  · 不自动"定稿"标题 —— 脚本给骨架，最终由人拍板（标题是点击率的命门，不能模板化）
  · 不碰剧集备案 / 资质申报 —— 那是**人工办理项**，只列进清单打勾，不做任何自动判定

用法：
    P="<HOME>/.workbuddy/binaries/python/versions/3.13.12/python.exe"
    "$P" deliver.py --film 成片/E1/E1_字幕预览.mp4 \\
        --dialogue 配音/E1_gptsovits/dialogue_manifest.json --ep 1
    "$P" deliver.py --film ... --ep 1 --force-material   # 覆盖已存在的发布物料

退出码：0 = 正常 | 1 = 用法/文件错误
产物：<out>/（默认 成片/E<ep>/交付包/）
    ├─ 封面候选/*.jpg
    ├─ 发布物料.json          （已存在则保留，除非 --force-material）
    ├─ 标题与简介.md          （模板就绪后渲染）
    └─ 交付清单.md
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
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(_proj_mod().PROJ.as_posix())          # 项目根
FFMPEG_CAND = [
    _proj_mod().H3_ROOT.as_posix() + r"/.h3-workbench/bin/ffmpeg.exe",
    _proj_mod().SOFT.as_posix() + r"/ffmpeg/ffmpeg.exe",
]
FFPROBE_CAND = [
    _proj_mod().H3_ROOT.as_posix() + r"/.h3-workbench/bin/ffprobe.exe",
    _proj_mod().SOFT.as_posix() + r"/ffmpeg/ffprobe.exe",
]
SPEED = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0

COVER_SIZES = {
    "9x16": "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920",
    "1x1": "scale=1080:1080:force_original_aspect_ratio=increase,crop=1080:1080",
}

# 红果/平台口径：视频标题 >=10 字；简介正文 >=30 字；标签重相关性（3-6 个）
TITLE_MIN = 10
DESC_MIN = 30


def _find(cands: list[str], name: str) -> str:
    for c in cands:
        if Path(c).is_file():
            return c
    raise RuntimeError(f"未找到可用 {name}（找过：{', '.join(cands)}）")


def run(cmd: list[str]) -> str:
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", creationflags=SPEED)
    return (p.stdout or "") + (p.stderr or "")


def probe_dur(ffprobe: str, film: Path) -> float:
    out = run([ffprobe, "-v", "quiet", "-print_format", "json",
               "-show_format", str(film)])
    try:
        return float(json.loads(out)["format"]["duration"])
    except Exception:
        return 0.0


def resolve(p: str | Path) -> Path:
    """路径基准兼容：**cwd 优先，项目根兜底**。
    本脚本既可能从项目根跑（`成片/E1/E1_字幕预览.mp4`），也可能从 产线/ 跑
    （`../成片/E1/E1_字幕预览.mp4`）—— 不兼容就会拼出 `douyin/成片/...`（实测踩过）。"""
    q = Path(p)
    if q.is_absolute():
        return q
    if q.exists():
        return q.resolve()
    alt = ROOT / q
    return alt.resolve() if alt.exists() else q.resolve()


def load_dialogue(p: Path | None) -> list[dict]:
    if not p or not p.is_file():
        return []
    try:
        d = json.loads(p.read_text(encoding="utf-8", errors="replace"))
        return d if isinstance(d, list) else d.get("lines", [])
    except Exception:
        return []


def _clamp(t: float, dur: float) -> float:
    return max(0.0, min(t, max(0.0, dur - 0.15)))


def pick_hook_times(lines: list[dict], dur: float) -> list[tuple[str, float]]:
    """挑三个「钩子时刻」抽封面 —— 与 gate_film 的 L7（开场钩子非静止）同源。"""
    picks: list[tuple[str, float]] = [("c1_开场", _clamp(1.0, dur))]
    if lines:
        last = lines[-1]
        t3 = _clamp(float(last.get("start", 0) or 0), dur)
        longest = max(lines, key=lambda x: float(x.get("dur", 0) or 0))
        t2 = float(longest.get("start", 0) or 0) + float(longest.get("dur", 0) or 0) * 0.5
        t2 = _clamp(t2, dur)
        # 三个候选必须分散 —— 若「情绪高点」与「结尾钩子」挤在一起，
        # 说明最长台词就在片尾，此时改用中段，否则三个候选等于一个。
        if abs(t2 - t3) < 5.0:
            t2 = _clamp(dur * 0.55, dur)
        picks.append(("c2_情绪高点", t2))
        picks.append(("c3_结尾钩子", t3))
    return picks


def extract_cover(ffmpeg: str, film: Path, t: float, out: Path, vf: str) -> bool:
    out.parent.mkdir(parents=True, exist_ok=True)
    log = run([ffmpeg, "-hide_banner", "-y", "-ss", f"{t:.3f}", "-i", str(film),
               "-frames:v", "1", "-q:v", "2", "-vf", vf, str(out)])
    return out.is_file() and out.stat().st_size > 0


# ── 标题骨架：从真实台词里抽「事件+悬念」候选（不剧透） ────────────────────
def title_skeletons(lines: list[dict], ep: int) -> list[str]:
    cands: list[str] = []
    if lines:
        first = str(lines[0].get("text", "")).strip().strip("…。！？\"「」")
        if first:
            cands.append(f"{first}，他到底是谁？")           # 引用开场台词 + 悬念
        longest = max(lines, key=lambda x: len(str(x.get("text", ""))))
        lt = str(longest.get("text", "")).strip().strip("…。！？\"「」")
        if lt and lt != first:
            cands.append(lt)
    # 兜底骨架（人工必须替换）
    cands.append("这一碗吃下去，他惦记了三十年")
    cands.append("雪夜里捡回来的娃，开口就说要旺一整年")
    seen, out = set(), []
    for c in cands:
        c = re.sub(r"\s+", "", c)
        if len(c) >= TITLE_MIN and c not in seen:
            seen.add(c)
            out.append(c)
    return out[:3] or ["（待定稿：请填一个 10 字以上的悬念式标题）"]


def make_material(ep: int, lines: list[dict], film: Path) -> dict:
    return {
        "_说明": "标题/简介/标签由人工定稿；本文件由 deliver.py 生成骨架，gate_delivery.py 负责校验。",
        "_平台口径": f"标题≥{TITLE_MIN}字、简介≥{DESC_MIN}字、标签 3-6 个（重相关性，别蹭大热标签）",
        "ep": ep,
        "title_candidates": title_skeletons(lines, ep),
        "title_final": "",
        "desc": "",
        "tags": [],
        "cover_final": "",
        "ai_disclosure": {
            "video_label": True,          # ai_label.py 已烧进画面的角标+片头提示
            "platform_declare": False     # 上传界面勾选「AI 生成」—— 人工，必须做
        },
        "manual_items": {
            "备案与资质": "平台若要求剧集备案/资质证明 → 人工办理，不在产线自动化范围内",
            "演员话题": "红果部分活动要求正文/标题带演员名；本项目为 AI 生成、无演员 → 按平台当期规则确认",
        },
    }


def render_title_desc(mat: dict) -> str:
    t = mat.get("title_final") or "（未定稿）"
    cands = mat.get("title_candidates") or []
    tags = mat.get("tags") or []
    return f"""# 第 {mat.get('ep')} 集 · 发布物料（标题 / 简介 / 标签）

> 由 `deliver.py` 渲染 ｜ **定稿写在 `发布物料.json` 里**，本文件只是可读版本。

## 标题
- **定稿**：{t}　（字符数 {len(re.sub(r"\\s+", "", t)) if t != "（未定稿）" else 0}，红线 ≥{TITLE_MIN}）

候选（脚本从真实台词抽的骨架，仅作参考，**请人工改写**）：
""" + "\n".join(f"{i}. {c}" for i, c in enumerate(cands, 1)) + f"""

> 红果标题口径：**「事件 + 悬念」**，不剧透、留悬念、带情绪词。
> 反例：`第1集` / `<PROJECT>第1集`（= "标题敷衍"，平台明确列为低质特征）。

## 简介
```
{mat.get('desc') or '（未定稿：请写 ≥' + str(DESC_MIN) + ' 字，不剧透，结尾留钩子）'}
```

## 话题标签
{("　".join('#' + t for t in tags)) if tags else "（未定稿：3-6 个）"}

> 选**能准确描述题材**的标签（如 亲情 / 春节 / 奇幻）。蹭不相关的大热标签 → 平台识别后反而限流。

## 封面
- 定稿：`{mat.get('cover_final') or '（未定稿：从 封面候选/ 里挑一张，或自己设计）'}`

## AI 标识（合规，不可省）
- 画面内标识：{"已烧入（ai_label.py）" if (mat.get('ai_disclosure') or {}).get("video_label") else "**缺失**"}
- 平台申报勾选：{"已确认" if (mat.get('ai_disclosure') or {}).get("platform_declare") else "**未确认 —— 上传时必须勾选「AI 生成」**"}
"""


def make_checklist(ep: int, mat: dict, covers: list[Path], film: Path, dur: float) -> str:
    cover_rows = "\n".join(
        f"| `{c.relative_to(c.parent.parent)}` | {c.stat().st_size // 1024} KB |" for c in covers
    ) or "| （未生成） | |"
    return f"""# 第 {ep} 集 · 交付清单（发布前一页核对）

> 生成于 `deliver.py` ｜ 配合 `gate_delivery.py` 使用：**清单是人看的，门禁是机器判的**。

## 一、平台规格（红果）

| 项 | 要求 | 本次 |
|---|---|---|
| 画面 | 1080×1920 竖屏 9:16 | 见 `gate_film.py` L1 |
| 帧率 | ≥25 fps | 见 L1 |
| 码率 | ≥5500 kbps | 见 L1 |
| 音轨 | 必须有 | 见 L1 |
| 单集大小 | ≤2 GB | 本片 {film.stat().st_size / 1048576:.1f} MB |
| 时长 | 记实 | 本片 {dur:.1f}s |

> 视频技术项不在此重复判定 —— **以 `gate_film.py` 的结论为准**（单一真值源，避免两处判据打架）。

## 二、发布物料

| 物料 | 状态 | 文件 |
|---|---|---|
| 标题（≥{TITLE_MIN} 字） | {"已定稿" if mat.get("title_final") else "**未定稿**"} | 发布物料.json |
| 简介（≥{DESC_MIN} 字） | {"已定稿" if mat.get("desc") else "**未定稿**"} | 发布物料.json |
| 话题标签（3-6） | {len(mat.get("tags") or []) or "**未定稿**"} | 发布物料.json |
| 封面（≥800×800） | {"已选定" if mat.get("cover_final") else "**未选定**（候选见下）"} | 封面候选/ |
| AI 标识·画面内 | {"已烧入" if (mat.get("ai_disclosure") or {}).get("video_label") else "缺失"} | ai_label.py |
| AI 标识·平台申报 | {"已确认" if (mat.get("ai_disclosure") or {}).get("platform_declare") else "**未确认**"} | 上传界面 |

### 封面候选（9:16 与 1:1 各一套）

| 文件 | 大小 |
|---|---|
{cover_rows}

## 三、人工办理项（**产线不做、也做不了，必须人去办**）

- [ ] 平台侧勾选「AI 生成」申报（`ai_label.py` 只烧画面角标，**不替代**这一步）
- [ ] {mat.get("manual_items", {}).get("备案与资质", "剧集备案 / 资质证明")}
- [ ] {mat.get("manual_items", {}).get("演员话题", "演员话题规则核对")}
- [ ] 发布后 24h 数据复盘：播放低 → 看封面/标题；完播低 → 看开头 3 秒节奏

> 这一节的存在本身就是结论：**这些事代码解决不了**，列出来是为了不假装产线已经全自动。
"""


def main() -> int:
    ap = argparse.ArgumentParser(description="成片 → 交付包（封面候选 + 发布物料 + 交付清单）")
    ap.add_argument("--film", required=True, help="已装配成片 mp4")
    ap.add_argument("--dialogue", help="配音清单 dialogue_manifest.json（用于挑钩子时刻）")
    ap.add_argument("--ep", type=int, required=True, help="集号")
    ap.add_argument("--out", help="输出目录（默认 成片/E<ep>/交付包）")
    ap.add_argument("--force-material", action="store_true", help="覆盖已存在的 发布物料.json")
    a = ap.parse_args()

    film = resolve(a.film)
    if not film.is_file():
        print(f"[ERR] 成片不存在：{film}", file=sys.stderr)
        return 1

    dlg = resolve(a.dialogue) if a.dialogue else None

    out = resolve(a.out) if a.out else (ROOT / "成片" / f"E{a.ep}" / "交付包")
    out.mkdir(parents=True, exist_ok=True)

    ffmpeg = _find(FFMPEG_CAND, "ffmpeg")
    ffprobe = _find(FFPROBE_CAND, "ffprobe")
    dur = probe_dur(ffprobe, film)
    lines = load_dialogue(dlg)

    print(f"[i] 成片 {film.name}　时长 {dur:.2f}s　台词 {len(lines)} 条")

    # ① 封面候选
    cover_dir = out / "封面候选"
    covers: list[Path] = []
    for tag, t in pick_hook_times(lines, dur):
        for size, vf in COVER_SIZES.items():
            f = cover_dir / f"{tag}_{size}.jpg"
            if extract_cover(ffmpeg, film, t, f, vf):
                covers.append(f)
                print(f"[OK] 封面 {f.name}　(t={t:.2f}s)")
            else:
                print(f"[!!] 封面抽帧失败：{f.name} (t={t:.2f}s)")

    # ② 发布物料
    mpath = out / "发布物料.json"
    if mpath.is_file() and not a.force_material:
        mat = json.loads(mpath.read_text(encoding="utf-8", errors="replace"))
        print(f"[i] 发布物料已存在，保留人工定稿：{mpath.name}")
    else:
        mat = make_material(a.ep, lines, film)
        mpath.write_text(json.dumps(mat, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[OK] 生成发布物料模板：{mpath.name}")

    # ③ 渲染 + 清单
    (out / "标题与简介.md").write_text(render_title_desc(mat), encoding="utf-8")
    (out / "交付清单.md").write_text(make_checklist(a.ep, mat, covers, film, dur),
                                     encoding="utf-8")
    print(f"[OK] 交付包 → {out}")
    print(f"     封面 {len(covers)} 张 ｜ 标题与简介.md ｜ 交付清单.md")
    print("     下一步：填 发布物料.json 的 title_final / desc / tags / cover_final，"
          "再跑 gate_delivery.py 校验")
    return 0


if __name__ == "__main__":
    sys.exit(main())
