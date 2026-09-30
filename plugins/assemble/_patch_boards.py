# -*- coding: utf-8 -*-
"""一次性：给分镜表的「画面」列补**显式场景编号**，让 S1 台账对账不再靠关键词猜。

依据（不是猜，是查出来的事实）：
  · 成片/E1/prompt_v3/prompt_*.txt 的「场景：」字段 —— 出片时实际用的环境描述；
  · 剧本逐场的地点/内景外景标注。
  ⚠️ 特意不靠"画面文字里的关键词"推断（那正是 S1 现在被迫做的事，30 段里 16 段推不出）。

两级标注：
  · `（场景NN）`      —— 场景库已有基准图
  · `（场景NN待补）`  —— 分镜需要、但场景库**没有**基准图 → S1 会 FAIL，这是**真缺口**
     （第 2 集「队长家」、第 3 集「诊室」：新地点，出片前必须补基准图，否则无参考基准）
"""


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
import pathlib
import re

P = pathlib.Path(_proj_mod().PROJ.as_posix() + r"/分镜/黄金三集分镜脚本.md")

MAP = {
    # 第 1 集
    "1-1": "02",        # 已有「场景02基准图」字样，脚本会跳过
    "1-2": "01",        # 饺子馆内（prompt_1-2b：室内虚化木质柜台）
    "1-3": "01",        # 饺子馆玻璃窗外
    "1-4": "01",        # 店门口台阶（1-4A 雪夜青石板台阶属老街外景延伸，共用 01 基准）
    "1-5": "01",        # 饺子馆内（灯亮）
    "1-6": "01",        # 饺子馆内
    "1-7": "05",        # 老街·雪后放晴（次日清晨）
    "1-8": "05",        # prompt_1-8：「次日清晨的老街街口，雪后放晴，路面积雪」
    "1-9": "01",        # 饺子馆内门口（prompt_1-9b：室内暖黄灯）
    "1-10": "01",       # 饺子馆内（八仙桌/全家福墙）
    # 第 2 集
    "2-1": "01", "2-2": "01", "2-3": "01", "2-4": "01",
    "2-5": "06待补",    # 「队长家」—— 新地点，场景库无基准图（真缺口）
    "2-6": "02",        # 深夜饺子馆门口（雪夜外景）
    "2-7": "01", "2-8": "01",
    "2-9": "02",        # 窗外·雪夜老街（暖灯小店 + 黑暗墙角）
    # 2-10 字幕卡（黑场）—— 无场景，跳过
    # 第 3 集
    "3-1": "01", "3-2": "01",
    "3-3": "02",        # 整条老街红灯笼褪色（雪夜老街）
    "3-4": "01",
    "3-5": "07待补",    # 「诊室门口」—— 新地点，场景库无基准图（真缺口）
    "3-6": "01", "3-7": "01", "3-8": "01", "3-9": "01",
    # 3-10 字幕卡 —— 无场景，跳过
}

txt = P.read_text(encoding="utf-8")
out, done, skipped = [], [], []
for ln in txt.splitlines():
    m = re.match(r"^\|\s*(\d+-\d+)\s*\|", ln)
    if m and m.group(1) in MAP:
        sid = m.group(1)
        cells = ln.split("|")
        if len(cells) >= 5:
            pic = cells[4]
            if "场景" in pic:
                skipped.append(sid)
            else:
                cells[4] = f"（场景{MAP[sid]}）{pic}"
                ln = "|".join(cells)
                done.append(f"{sid}→场景{MAP[sid]}")
    out.append(ln)

P.write_text("\n".join(out) + "\n", encoding="utf-8")
print(f"已补 {len(done)} 段：{'、'.join(done)}")
if skipped:
    print(f"跳过（已有场景标注）：{'、'.join(skipped)}")
