# -*- coding: utf-8 -*-
"""
批量给「说话镜头」上口型（LatentSync）。

输入一份 JSON 清单，逐条调用 lipsync_shot.py：
[
  {"shot": "1-9b", "video": "成片/E1/_lipsync_src/1-9b.mp4", "audio": "配音/E1_gptsovits/seg_08.wav"},
  ...
]

相对路径一律相对 --root（默认项目根）。
失败的条目会记录原因（例如卡通角色 "Face not detected"），不中断其余条目。

用法：
  python lipsync_batch.py --list 口型清单.json [--root <项目根>]
      [--model 1.6] [--steps 20] [--guidance-scale 1.0] [--fps-out 30]

退出码：0 = 全部镜头有产物（允许"体检通过后跳过"）｜2 = 有镜头失败。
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
import argparse
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SHOT = HERE / "lipsync_shot.py"

# 断点续跑的最低体检线：小于这个字节数的 mp4 不可能是可用产物（半截文件/0 字节）
MIN_PRODUCT_BYTES = 1024


def probe_duration(p: Path) -> float:
    """产物时长（秒）；读不到返回 0.0。

    ⚠ 为什么断点续跑不能只看"文件存在且非空"（2026-10-04）：
      上一轮被杀/失败的半截 mp4 也会存在且非空 ⇒ 直接被计入 ok，
      台账每关 PASS，成片里那条口型是坏的。存在还不够，得**验它是个能读的片子**。
    """
    try:
        r = subprocess.run([str(_proj_mod().FFPROBE), "-v", "error", "-show_entries",
                            "format=duration", "-of", "default=nw=1:nk=1", str(p)],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=120)
        return float((r.stdout or "").strip() or 0)
    except Exception:
        return 0.0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", required=True, help="口型任务清单 JSON")
    ap.add_argument("--root", default=str(_proj_mod().PROJ))
    ap.add_argument("--outdir", default=None, help="输出目录（默认 <root>/成片/_lipsync）")
    ap.add_argument("--model", choices=["1.6", "1.5"], default="1.6")
    ap.add_argument("--steps", type=int, default=20)
    ap.add_argument("--guidance-scale", type=float, default=1.0)
    ap.add_argument("--fps-out", type=float, default=0.0)
    ap.add_argument("--python", default=sys.executable, help="跑 lipsync_shot.py 的解释器")
    ap.add_argument("--skip-existing", dest="skip_existing", action="store_true", default=True,
                    help="产物已存在**且体检通过**才跳过（默认开，断点续跑）")
    ap.add_argument("--no-skip-existing", dest="skip_existing", action="store_false",
                    help="强制重跑全部镜头")
    args = ap.parse_args()

    root = Path(args.root)
    lst = json.loads(Path(args.list).read_text(encoding="utf-8"))
    outdir = Path(args.outdir) if args.outdir else (root / "成片" / "_lipsync")
    outdir.mkdir(parents=True, exist_ok=True)

    ok, fail, skipped = [], [], []
    for i, item in enumerate(lst, 1):
        shot = item["shot"]
        video = Path(item["video"])
        audio = Path(item["audio"])
        if not video.is_absolute():
            video = root / video
        if not audio.is_absolute():
            audio = root / audio
        out = outdir / f"{shot}_lip.mp4"

        # 断点续跑：产物已在**且通过体检**（非空 + 时长可读）才跳过（单镜 5~10 分钟 GPU，重跑代价高）。
        # ★ 单独计 skipped，不再混进 ok（否则"12 段全跳过"和"12 段真做了"在台账里长得一样）。
        if args.skip_existing and out.exists():
            size = out.stat().st_size
            dur = probe_duration(out)
            if size >= MIN_PRODUCT_BYTES and dur > 0.05:
                print(f"[{i}/{len(lst)}] {shot}  产物已存在且体检通过（{size / 1024:.0f}KB/{dur:.2f}s），跳过")
                skipped.append(shot)
                continue
            print(f"[{i}/{len(lst)}] {shot}  ⚠ 已有产物没通过体检（size={size}B, dur={dur:.2f}s）"
                  f"→ 视为半截/废件，重做")

        print("=" * 68)
        print(f"[{i}/{len(lst)}] {shot}  {video.name} + {audio.name}")
        cmd = [args.python, str(SHOT),
               "--video", str(video), "--audio", str(audio), "--out", str(out),
               "--model", args.model, "--steps", str(args.steps),
               "--guidance-scale", str(args.guidance_scale)]
        if args.fps_out:
            cmd += ["--fps-out", str(args.fps_out)]
        r = subprocess.run(cmd)
        if r.returncode == 0 and out.exists() and out.stat().st_size >= MIN_PRODUCT_BYTES:
            ok.append(shot)
        else:
            fail.append((shot, r.returncode))

    print("=" * 68)
    print(f"完成：产出 {len(ok)} / 跳过 {len(skipped)} / 失败 {len(fail)}（清单 {len(lst)} 条）")
    if ok:
        print("  成功：", ", ".join(map(str, ok)))
    if skipped:
        print("  跳过（已存在且体检通过）：", ", ".join(map(str, skipped)))
    if fail:
        print("  失败：", ", ".join(f"{s}(code={c})" for s, c in fail))
        print("  → 若失败原因是 'Face not detected'：该角色人脸检测器认不出"
              "（毛绒/兽类卡通常见），改用别的口型方案。")
    print(f"输出目录：{outdir}")
    # 机读摘要：Java 侧读它记账，并断言"清单长度 = 产出+跳过+失败"。
    # ★ 旧脚本**既无 return 也无 sys.exit** ⇒ 全镜失败（成功 0/9）退出码仍是 0，
    #   而 Java 侧唯一判据就是 o.code() != 0 ⇒ lipsync.batch 永远 PASS。
    print("[lipsync_batch] SUMMARY " + json.dumps(
        {"total": len(lst), "produced": len(ok), "skipped": len(skipped), "failed": len(fail)},
        ensure_ascii=False), flush=True)
    return 0 if not fail else 2


if __name__ == "__main__":
    sys.exit(main())
