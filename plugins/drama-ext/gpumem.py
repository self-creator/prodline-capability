#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""gpumem.py —— 全局显存守卫（判「能不能投队列」）

═══ 为什么要有这道 ═══
2026-10-01 13:10 实测：`nvidia-smi` = **12041/12288 MiB、利用率 100%**，
而**两个项目根的 `.gpu_lock` 都不存在** ⇒ `capability.py doctor` 报「队列在跑：False」。

根因：能力仓库与项目解耦后，锁落在**各项目自己的** `<项目根>/产线/` 下。
切一个项目根去看，**永远看不到别的项目正在跑的队列**。而锁缺失时，
保守判定的失效方向恰好是"报没有生产在跑"——最危险的那个方向。

⇒ **投队列前的唯一可信判据是真实显存占用，不是任何锁。**

═══ 五态（沿用本仓库铁律：判不定的事不报 FAIL，但必须报出来）═══
  rc=0  IDLE        可以投队列
  rc=2  BUSY        **有生产在跑，不得投**
  rc=3  UNKNOWN     **无从判定**（nvidia-smi 不可达/解析失败）⇒ 按 fail-closed 处置：不得投

  为什么 UNKNOWN 与 BUSY 分开：两者处置相同，但**排障方向完全不同** ——
  混在一起会让人去杀进程，而真正要做的是去查为什么探不到显卡。

用法：
    python gpumem.py                      # 人读
    python gpumem.py --json               # 机读
    python gpumem.py --threshold-mib 2048
退出码：见上。
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys

import drama_cfg

QUERY_GPU = ["--query-gpu=name,memory.used,memory.total,utilization.gpu",
             "--format=csv,noheader,nounits"]
QUERY_APP = ["--query-compute-apps=pid,process_name,used_memory",
             "--format=csv,noheader,nounits"]


def _run(args: list[str]):
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None, "nvidia-smi 不在 PATH"
    try:
        r = subprocess.run([exe, *args], capture_output=True, text=True, timeout=30)
    except Exception as e:
        return None, f"nvidia-smi 执行失败：{type(e).__name__}"
    if r.returncode != 0:
        return None, f"nvidia-smi rc={r.returncode}"
    return r.stdout.strip(), None


def probe(threshold_mib: int):
    out, err = _run(QUERY_GPU)
    if out is None:
        return {"verdict": "UNKNOWN", "reason": err, "rc": 3}

    parts = [p.strip() for p in out.split(",")]
    if len(parts) < 4:
        return {"verdict": "UNKNOWN", "reason": f"显存信息解析失败：{out!r}", "rc": 3}
    try:
        used, total, util = float(parts[1]), float(parts[2]), float(parts[3])
    except ValueError:
        return {"verdict": "UNKNOWN", "reason": f"字段非数值：{out!r}", "rc": 3}

    app_out, _ = _run(QUERY_APP)
    apps = []
    if app_out:
        for line in app_out.splitlines():
            f = [x.strip() for x in line.split(",")]
            if len(f) >= 3:
                apps.append({"pid": f[0], "name": f[1], "mem_mib": f[2]})

    # ⚠ Windows 桌面合成器（dwm/explorer/SearchApp…）常年在 compute-apps 列表里，
    #   直接 `bool(apps)` 会**永远判 BUSY**（实测：空跑时也有 18 个桌面进程）。
    #   ⇒ 只把"占得住显存"的算数；桌面进程通常报 [N/A] 或几百 MiB，自然被滤掉。
    app_floor = max(256.0, float(threshold_mib) / 4.0)
    heavy = []
    for p in apps:
        try:
            if float(p["mem_mib"]) >= app_floor:
                heavy.append(p)
        except (TypeError, ValueError):
            continue    # [N/A] 无法判定 ⇒ 不计入，但仍在下面打印出来供人看

    # 判据：**显存占用过阈** 或 **有"占得住显存"的计算进程** ⇒ BUSY。
    busy = (used >= float(threshold_mib)) or bool(heavy)
    return {
        "verdict": "BUSY" if busy else "IDLE",
        "rc": 2 if busy else 0,
        "gpu": parts[0], "used_mib": used, "total_mib": total, "util_pct": util,
        "threshold_mib": threshold_mib,
        "compute_apps": apps,
        "heavy_apps": heavy,
        "app_floor_mib": app_floor,
        "reason": (f"{len(heavy)} 个进程占用 ≥ {app_floor:.0f} MiB" if heavy else "") +
                  (f"显存 {used:.0f}/{total:.0f} MiB ≥ {threshold_mib}" if used >= threshold_mib else ""),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="全局显存守卫（判「能不能投队列」）")
    ap.add_argument("--threshold-mib", type=int, default=None,
                    help="显存占用过阈即判 BUSY（缺省取项目侧配置，再缺省 1024）")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    thr = a.threshold_mib if a.threshold_mib is not None else int(drama_cfg.get("gpu_busy_mib"))
    r = probe(thr)

    if a.json:
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return r["rc"]

    print("== 全局显存守卫 ==")
    print("  判据来源：nvidia-smi 实测（**不读任何锁**）")
    if r["verdict"] == "UNKNOWN":
        print(f"  ⚠ UNKNOWN：{r['reason']}")
        print("  ⇒ fail-closed：**不得投队列**，请先查为什么探不到显卡")
        return 3
    print(f"  GPU        : {r['gpu']}")
    print(f"  显存       : {r['used_mib']:.0f} / {r['total_mib']:.0f} MiB（阈值 {thr}）")
    print(f"  利用率     : {r['util_pct']:.0f}%")
    if r["compute_apps"]:
        print(f"  计算进程   : {len(r['compute_apps'])} 个"
              f"（其中 ≥{r['app_floor_mib']:.0f} MiB 的 **{len(r['heavy_apps'])}** 个；"
              f"桌面合成器常年在列，不单凭它判 BUSY）")
        for p in (r["heavy_apps"] or r["compute_apps"])[:6]:
            print(f"      pid={p['pid']} {p['name']} {p['mem_mib']} MiB")
    else:
        print("  计算进程   : 无")
    if r["verdict"] == "BUSY":
        print(f"  ✗ BUSY：{r['reason']} ⇒ **不得投队列**")
        return 2
    print("  ✓ IDLE：可以投队列（仍建议再看一眼队列日志）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
