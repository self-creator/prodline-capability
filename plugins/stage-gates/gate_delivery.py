#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
gate_delivery.py —— 阶段 8·交付门禁（**校验器**）：交付包能不能发？

`deliver.py` 负责**生成**，本脚本负责**判定**。两者分工，避免生成器自己给自己打分。

判据（遵守铁律：**判不定的事不报 FAIL；人工该做的事不算 FAIL**）：

  FAIL —— 客观缺陷 / 合规硬项
      D1 交付包结构缺失（发布物料.json 不存在或不可解析）
      D2 标题：未定稿 / 字符数 <10（红果视频类口径）/ 命中绝对化用语 / 含外链或联系方式
      D3 简介：未定稿 / 正文 <30 字 / 命中内容红线词
      D5 封面：未选定 / 文件不存在 / 短边 <800 px
      D6 **画面内 AI 标识缺失**（2026-09-01 起强制，摘掉=合规事故）
  WARN —— 需人看一眼
      D2 标题未使用「事件+悬念」手法（软判据，不拦）
      D4 标签数量不在 3–6 / 命中"蹭热度"通用大标签（平台识破反而限流）
      D5 未定稿但 封面候选/ 里有可用帧（提示可挑）
      D6 **平台侧「AI 生成」申报未确认** —— 这是**人工动作**，产线替不了，只提示
      D7 未找到 `gate_film.py` 的技术质检结论（视频规格未验证）
  INFO —— 记录

用法：
    P="<HOME>/.workbuddy/binaries/python/versions/3.13.12/python.exe"
    "$P" gate_delivery.py --pack 成片/E1/交付包 --ep 1 [--json]

退出码：0 = 无 FAIL（可发）| 1 = 用法错误 | 2 = 存在 FAIL（不可发）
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

ROOT = Path(_proj_mod().PROJ.as_posix())
FFPROBE_CAND = [
    _proj_mod().H3_ROOT.as_posix() + r"/.h3-workbench/bin/ffprobe.exe",
    _proj_mod().SOFT.as_posix() + r"/ffmpeg/ffprobe.exe",
]
SPEED = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0

TITLE_MIN = 10
DESC_MIN = 30

# 广告法 + 平台口径的绝对化用语（标题/简介都不能有）
ABSOLUTE = ["最好", "最佳", "最优", "最强", "最便宜", "最低价", "最先进", "最高级",
            "第一", "no.1", "top1", "唯一", "独家", "首创", "100%", "全网", "顶级",
            "极致", "国家级", "世界级", "史上", "绝无仅有", "万能", "永久", "史无前例",
            "空前绝后", "首选", "冠军"]
# 内容红线（只收明确词，避免误伤剧情里的"杀/死"等常用字）
REDLINE = ["色情", "裸聊", "招嫖", "赌博", "博彩", "毒品", "冰毒", "枪支", "代开发票"]
# 外链 / 联系方式（平台一律判低质或违规）
OUTLINK = [r"https?://", r"www\.", r"加\s*[vV微]", r"[vV][xX]\s*\d", r"微信", r"QQ\s*\d",
           r"1[3-9]\d{9}"]
# "蹭热度"通用大标签：与内容无关的大词，平台识别后限流
HOTMOJI = ["热门", "上热门", "推荐", "必看", "涨粉", "流量", "fyp", "我要上热门",
           "热门推荐", "爆款"]
# 「事件+悬念」手法软判据
SUSPENSE = ["吗", "？", "?", "竟", "居然", "没想到", "到底", "原来", "却", "突然",
            "秘密", "最后", "真相", "竟然", "谁知"]


def _find(cands, name):
    for c in cands:
        if Path(c).is_file():
            return c
    raise RuntimeError(f"未找到可用 {name}")


def run(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", creationflags=SPEED)
    return (p.stdout or "") + (p.stderr or "")


def probe_wh(ffprobe, img: Path) -> tuple[int, int]:
    out = run([ffprobe, "-v", "quiet", "-print_format", "json",
               "-show_streams", str(img)])
    try:
        st = json.loads(out)["streams"][0]
        return int(st.get("width", 0)), int(st.get("height", 0))
    except Exception:
        return 0, 0


def cjk_len(s: str) -> int:
    return len(re.sub(r"\s+", "", s or ""))


def resolve(p: str | Path) -> Path:
    """路径基准兼容：**cwd 优先，项目根兜底**。
    因为本脚本既可能从项目根跑（`成片/E1/交付包`），也可能从 产线/ 跑（`../成片/E1/交付包`）
    —— 不兼容就会出现 `douyin/成片/...` 这种拼错（实测踩过）。"""
    q = Path(p)
    if q.is_absolute():
        return q
    if q.exists():
        return q.resolve()
    alt = ROOT / q
    return alt.resolve() if alt.exists() else q.resolve()


def check(pack: Path, ep: int, film_gate: Path | None) -> list[dict]:
    R: list[dict] = []

    def add(level, code, msg, detail=""):
        R.append({"level": level, "code": code, "msg": msg, "detail": detail})

    # ── D1 结构 ──────────────────────────────────────────────────────────
    mpath = pack / "发布物料.json"
    if not mpath.is_file():
        add("FAIL", "D1", "交付包缺少 发布物料.json（未生成发布物料）",
            f"先跑：python deliver.py --film <成片> --ep {ep}")
        return R
    try:
        mat = json.loads(mpath.read_text(encoding="utf-8", errors="replace"))
    except Exception as ex:
        add("FAIL", "D1", "发布物料.json 无法解析", str(ex))
        return R
    add("PASS", "D1", "交付包结构完整（发布物料.json 可解析）")

    # ── D2 标题 ──────────────────────────────────────────────────────────
    title = (mat.get("title_final") or "").strip()
    if not title:
        add("FAIL", "D2", "标题未定稿（title_final 为空）",
            "候选：" + " / ".join(mat.get("title_candidates") or []) or "无候选")
    else:
        n = cjk_len(title)
        if n < TITLE_MIN:
            add("FAIL", "D2", f"标题仅 {n} 字 < 红果要求 {TITLE_MIN} 字", f"「{title}」")
        low = title.lower()
        hit = [w for w in ABSOLUTE if w in low]
        if hit:
            add("FAIL", "D2", "标题命中绝对化用语（广告法/平台不许）",
                "；".join(f"「{w}」" for w in hit))
        for pat in OUTLINK:
            if re.search(pat, title, re.I):
                add("FAIL", "D2", "标题含外链/联系方式（平台一律限流）", f"命中 /{pat}/：{title}")
                break
        if not any(s in title for s in SUSPENSE):
            add("WARN", "D2", "标题未见「事件+悬念」手法（软判据，不拦）",
                f"「{title}」→ 红果口径：不剧透、留悬念、带情绪词")
        if not hit and n >= TITLE_MIN and not any(re.search(p, title, re.I) for p in OUTLINK):
            add("PASS", "D2", f"标题合规（{n} 字）", f"「{title}」")

    # ── D3 简介 ──────────────────────────────────────────────────────────
    desc = (mat.get("desc") or "").strip()
    if not desc:
        add("FAIL", "D3", "简介未定稿（desc 为空）", f"需 ≥{DESC_MIN} 字、不剧透、结尾留钩子")
    else:
        n = cjk_len(desc)
        if n < DESC_MIN:
            add("FAIL", "D3", f"简介仅 {n} 字 < {DESC_MIN} 字", desc[:40])
        rl = [w for w in REDLINE if w in desc]
        if rl:
            add("FAIL", "D3", "简介命中内容红线词", "；".join(f"「{w}」" for w in rl))
        if n >= DESC_MIN and not rl:
            add("PASS", "D3", f"简介合规（{n} 字）")

    # ── D4 标签 ──────────────────────────────────────────────────────────
    tags = mat.get("tags") or []
    if not (3 <= len(tags) <= 6):
        add("WARN", "D4", f"标签 {len(tags)} 个，红果口径建议 3–6 个", "；".join(tags))
    else:
        add("PASS", "D4", f"标签 {len(tags)} 个")
    hot = [t for t in tags if any(h in t for h in HOTMOJI)]
    if hot:
        add("WARN", "D4", "标签疑似「蹭热度」通用大词（平台识别后反而限流）",
            "；".join(f"「{t}」" for t in hot) + "　→ 换成能准确描述题材的标签")

    # ── D5 封面 ──────────────────────────────────────────────────────────
    cover = (mat.get("cover_final") or "").strip()
    if not cover:
        cands = sorted((pack / "封面候选").glob("*.jpg")) if (pack / "封面候选").is_dir() else []
        add("FAIL", "D5", "封面未选定（cover_final 为空）",
            f"封面候选/ 里有 {len(cands)} 张可选：{', '.join(c.name for c in cands[:4])}"
            if cands else "且未生成任何封面候选 → 跑 deliver.py")
    else:
        cp = Path(cover)
        if not cp.is_absolute():
            cp = (pack / cover) if (pack / cover).is_file() else Path(cover)
        if not cp.is_file():
            add("FAIL", "D5", f"封面文件不存在：{cover}")
        else:
            w, h = probe_wh(_find(FFPROBE_CAND, "ffprobe"), cp)
            if min(w, h) < 800:
                add("FAIL", "D5", f"封面仅 {w}×{h}，短边 <800 px（红果口径）")
            else:
                add("PASS", "D5", f"封面合规 {w}×{h}")

    # ── D6 AI 标识（合规硬项 + 人工项）────────────────────────────────────
    dis = mat.get("ai_disclosure") or {}
    if not dis.get("video_label"):
        add("FAIL", "D6", "**画面内 AI 标识缺失**（2026-09-01 起强制，摘掉=合规事故）",
            "跑 ai_label.py 烧入角标 + 片头提示")
    else:
        add("PASS", "D6", "画面内 AI 标识已在位")
    if not dis.get("platform_declare"):
        add("WARN", "D6", "平台侧「AI 生成」申报未确认（**人工项**，产线替不了）",
            "上传界面必须勾选；ai_label.py 只烧画面角标，不替代这一步")

    # ── D7 视频规格（引用 gate_film 结论，不重复判定）────────────────────
    if film_gate and film_gate.is_file():
        try:
            g = json.loads(film_gate.read_text(encoding="utf-8", errors="replace"))
            fails = [r for r in g.get("results", g.get("R", [])) if r.get("level") == "FAIL"]
            if fails:
                add("FAIL", "D7", f"成片技术质检有 {len(fails)} 项 FAIL（见 {film_gate.name}）",
                    "；".join(r.get("code", "") + " " + r.get("msg", "")[:40] for r in fails[:4]))
            else:
                add("PASS", "D7", f"成片技术质检通过（{film_gate.name}）")
        except Exception as ex:
            add("WARN", "D7", "读到 gate_film 结论但解析失败", str(ex))
    else:
        add("WARN", "D7", "未找到成片技术质检结论（视频规格未验证）",
            "先跑 gate_film.py；交付门禁不自判视频技术项，避免两处判据打架")

    return R


def main() -> int:
    ap = argparse.ArgumentParser(description="交付包门禁（阶段 8·交付）")
    ap.add_argument("--pack", required=True, help="交付包目录（含 发布物料.json）")
    ap.add_argument("--ep", type=int, required=True)
    ap.add_argument("--film-gate", help="gate_film.py 的 json 结论（默认自动找 _film_gate/）")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    a = ap.parse_args()

    pack = resolve(a.pack)
    if not pack.is_dir():
        print(f"[ERR] 交付包目录不存在：{pack}", file=sys.stderr)
        return 1

    fg = resolve(a.film_gate) if a.film_gate else None
    if fg is None:
        # gate_film.py 默认落在 产线/_film_gate/（HERE 相对），也兼容成片目录与项目根
        cands: list[Path] = []
        for d in (ROOT / "产线" / "_film_gate",
                  ROOT / "成片" / f"E{a.ep}" / "_film_gate",
                  ROOT / "_film_gate"):
            if d.is_dir():
                cands += sorted(d.glob("*.json"))
        # 优先挑与本集相关的（文件名含 E{ep}），其次取最新
        pref = [c for c in cands if f"E{a.ep}" in c.name]
        fg = (pref or cands)[-1] if (pref or cands) else None

    try:
        res = check(pack, a.ep, fg)
    except Exception as ex:
        print(f"[ERR] 门禁执行异常：{ex}", file=sys.stderr)
        return 1

    if a.json:
        print(json.dumps({"pack": str(pack), "results": res},
                         ensure_ascii=False, indent=2))
    else:
        nf = sum(1 for r in res if r["level"] == "FAIL")
        nw = sum(1 for r in res if r["level"] == "WARN")
        np_ = sum(1 for r in res if r["level"] == "PASS")
        print(f"═════ 交付门禁  E{a.ep}  {pack.name} ═════")
        for r in res:
            if r["level"] == "PASS":
                continue
            mark = {"FAIL": "[FAIL]", "WARN": "[WARN]", "INFO": "[i] "}[r["level"]]
            print(f"{mark} {r['code']}  {r['msg']}")
            if r["detail"]:
                print(f"        {r['detail']}")
        print(f"──── FAIL {nf} ｜ WARN {nw} ｜ PASS {np_} ────")
        if nf == 0:
            print("可发布（人工项仍需人办：见 交付清单.md §三）")
        else:
            print("不可发布 —— 先修 FAIL")

        # 落一份结论，供归档
        out = pack / "_delivery_gate.json"
        out.write_text(json.dumps({"ep": a.ep, "results": res}, ensure_ascii=False, indent=2),
                       encoding="utf-8")

    return 2 if any(r["level"] == "FAIL" for r in res) else 0


if __name__ == "__main__":
    sys.exit(main())
