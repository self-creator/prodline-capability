# -*- coding: utf-8 -*-
"""重出后 · 口型链（第二段）

前置：run_queue.py --queue <队列>.json 已把四镜重出为
      《皮克斯风 3D 卡通渲染 + Ref2VA 定妆照锁脸》版本。

本脚本逐镜上 LatentSync：
  * --guidance-scale 1.5（项目定档）
  * --lead-sec = 该台词在「槽位」里的起点偏移 → 产出即「落槽即用」
  * --fps-out 30 与成片统一
  * --pad-audio / --trim-to-video 默认开（防截断）

槽位与台词落点（来自 assemble_e1.py 的 T 表 + dialogue_manifest.json）：
  1-2b  槽起  3.00s 台词起 6.50s → lead 3.50s  槽 7.0s
  1-4A  槽起 15.00s 台词起 17.00s → lead 2.00s  槽 3.0s（片 5.17s，装配按槽长裁）
  1-6b  槽起 34.00s 台词起 35.80s → lead 1.80s  槽 5.0s
  1-9b  槽起 64.00s 台词起 67.20s → lead 3.20s  槽 6.0s

⚠ 2026-10-01 更正：本表原写 **1-2b 槽起 4.98s / lead 1.52s** —— 那是**旧槽位表**的值。
  现行装配真源里槽 1-1 = 3.0s（全部槽位加总恰为 86.00s = 成片时长），故槽 1-2 起于 **3.00s**，
  lead 应为 **3.50s**。
  ⭐ 教训：**lead 是"相对槽起"的量，槽位表一变它就必须重算**；本表是硬编码快照，
  天然会过期。判据 = 每次重跑前用 `_project_data/<集>_assemble.json` 重推一遍，
  不能直接沿用（沿用 = 口型整体错位 N 秒，且不会报任何错）。

输入：`_sr/<镜>_红果规格.mp4`（超分版）优先，没有才回退 `成片/E1/<镜>_红果规格.mp4`。
      ⭐ 顺序契约：**超分 → 再上口型**（与 `assemble_e1.py::_sr_name` 的命名约定同源）。
产出：成片/E1/_lipsync_probe/<镜>_口型_重出.mp4（中间产物；滞后修正后再落 `_sr/` 供装配）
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
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(_proj_mod().PROJ.as_posix())
PROD = ROOT / "产线"
HERE = Path(__file__).resolve().parent     # 本脚本与 lipsync_shot.py 同目录（plugins/lipsync/）
E1 = ROOT / "成片/E1"
PROBE = E1 / "_lipsync_probe"
AUD = ROOT / "配音/E1_gptsovits"
PY = Path(_proj_mod().LATENTSYNC_ROOT.as_posix() + r"/.venv/Scripts/python.exe")
FF = _proj_mod().SOFT.as_posix() + r"/ffmpeg/ffmpeg.exe"
LOG = PROD / "_stageB_lipsync_regen.log"

JOBS = [
    ("1-6b", "seg_05.wav", 1.80, 5.0, "「……啥？」"),
    ("1-4A", "seg_03.wav", 2.00, 3.0, "「吃完就走！」"),
    ("1-2b", "seg_02.wav", 3.50, 7.0, "「关你三天，就没人来了。」"),
    ("1-9b", "seg_08.wav", 3.20, 6.0, "「……进来，别冻着。」"),
]


def log(s):
    print(s, flush=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(s + "\n")


def dur(p):
    r = subprocess.run([FF, "-hide_banner", "-i", str(p)], capture_output=True,
                       text=True, encoding="utf-8", errors="replace")
    for line in (r.stderr or "").splitlines():
        if "Duration:" in line:
            t = line.split("Duration:")[1].split(",")[0].strip()
            h, m, s = t.split(":")
            return int(h) * 3600 + int(m) * 60 + float(s)
    return 0.0


def main():
    log("\n########## 重出后口型链 %s ##########" % time.strftime("%Y-%m-%d %H:%M:%S"))
    # 前置自检：本链曾因依赖路径写错而**静默从未运行**（不报错、无日志、装配还以为口型已做）。
    # 静态扫描（tools/check_refs.py）查不出这类"常量目录 / 'x.py'"的断链，故在此显式验证。
    need = [HERE / "lipsync_shot.py", E1, AUD]
    for p in need:
        if not p.exists():
            log(f"❌ 缺依赖：{p}")
            return 3
    ok, bad = [], []
    for shot, wav, lead, slot, line in JOBS:
        # ⭐ 超分版优先（契约：超分 → 再上口型）；没有才回退原片。
        v_sr = E1 / "_sr" / f"{shot}_红果规格.mp4"
        v = v_sr if v_sr.exists() else E1 / f"{shot}_红果规格.mp4"
        src_kind = "超分版" if v is v_sr else "原片"
        out = PROBE / f"{shot}_口型_重出.mp4"
        if not v.exists():
            log(f"[{shot}] 缺素材 {v.name}，跳过")
            bad.append(shot)
            continue
        vd = dur(v)
        log(f"\n=== [{shot}] {line} {src_kind} {vd:.2f}s | 槽 {slot}s | lead {lead}s ===")
        # ⚠ 曾指向 `产线/lipsync_shot.py`；脚本搬进 plugins/lipsync/ 后该路径**已断** ——
        #   本链因此从未真正跑起来（日志为空），这就是"素材重出后成片口型仍对不上"的直接原因。
        cmd = [str(PY), "-u", str(HERE / "lipsync_shot.py"),
               "--video", str(v), "--audio", str(AUD / wav), "--out", str(out),
               "--model", "1.6", "--guidance-scale", "1.5", "--steps", "20",
               "--lead-sec", str(lead), "--fps-out", "30"]
        r = subprocess.run(cmd, cwd=str(PROD))
        if r.returncode != 0 or not out.exists():
            log(f"[{shot}] ❌ 失败 rc={r.returncode}")
            bad.append(shot)
            continue
        od = dur(out)
        flag = "✅" if abs(od - vd) < 0.15 else "⚠ 长度不符"
        log(f"[{shot}] {flag} 口型 {od:.2f}s（新片 {vd:.2f}s）→ {out.name}")
        ok.append(shot)
    log(f"\n########## 结束：成功 {ok} | 失败 {bad} ##########")
    return 0 if not bad else 2


if __name__ == "__main__":
    sys.exit(main())
