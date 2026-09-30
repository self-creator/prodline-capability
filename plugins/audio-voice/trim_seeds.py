"""种子音频修剪：去尾部静音 + 兜底压到 SoVITS 安全区（3.0–9.5s）。

为什么必须做：SoVITS api_v2 的参考音**硬上限 10 秒**，超了直接 400 拒绝
（本轮 10.09s / 10.40s 两条拼接参考音全被拒，实测确认）。
Qwen3-TTS 生成的种子常带 0.5–1.1s 尾部静音，导致名义 9s 的种子实际 10.16s 而超限。

做法：ffmpeg silencedetect 找**最后一段语音的结束点**，从该点后 0.12s 截断；
若截断后仍 >9.5s（说明尾部不是静音、真超长），硬裁到 9.5s 并告警。
静音裁除**不改变语音内容**，故 prompt_text 无需改动（保持与音频逐字一致）。

跑法：python trim_seeds.py [--dry-run]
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
import re
import shutil
import subprocess
from pathlib import Path

PROJ = Path(_proj_mod().PROJ.as_posix())
SEED = PROJ / "配音" / "种子音频"
BIN = Path(_proj_mod().H3_ROOT.as_posix() + r"/.h3-workbench/bin")
FFMPEG, FFPROBE = BIN / "ffmpeg.exe", BIN / "ffprobe.exe"

SAFE_MAX = 9.5      # SoVITS 安全上限（硬上限 10.0）
TAIL_KEEP = 0.12    # 语音结束后保留的尾音
NOISE_DB = -40      # 静音判定门限


def dur(path: Path) -> float:
    r = subprocess.run(
        [str(FFPROBE), "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        capture_output=True, text=True,
    )
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def last_speech_end(path: Path, total: float) -> float:
    """返回最后一段语音的结束时刻；找不到静音则返回 total。"""
    r = subprocess.run(
        [str(FFMPEG), "-hide_banner", "-i", str(path),
         "-af", f"silencedetect=noise={NOISE_DB}dB:d=0.30", "-f", "null", "-"],
        capture_output=True, text=True, errors="ignore",
    )
    log = (r.stderr or "") + (r.stdout or "")
    starts = [float(m) for m in re.findall(r"silence_start:\s*([\d.]+)", log)]
    ends = [float(m) for m in re.findall(r"silence_end:\s*([\d.]+)", log)]
    # 只有「开始于结尾、且没有配对结束」的静音才是尾部静音
    if starts and len(starts) > len(ends):
        return starts[-1]
    if ends and starts and starts[-1] < ends[-1] and abs(ends[-1] - total) < 0.5:
        return starts[-1] if starts[-1] > ends[-1] - 1.0 else ends[-1]
    # 无静音匹配：看最后静音对是否贴尾
    if starts and ends and starts[-1] > ends[-1]:
        return starts[-1]
    return total


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    wavs = sorted(SEED.glob("*.wav"))
    if not wavs:
        print(f"[ERR] {SEED} 下没有 wav")
        return 1

    print(f"种子修剪 | {SEED} | {len(wavs)} 个\n")
    for w in wavs:
        d0 = dur(w)
        cut = last_speech_end(w, d0)
        target = min(cut + TAIL_KEEP, SAFE_MAX)
        need = d0 > target + 0.05
        tag = ""
        if not need:
            print(f"  {w.stem:<8} {d0:6.2f}s  无需处理")
            continue
        if cut + TAIL_KEEP > SAFE_MAX:
            tag = f"  ⚠ 尾部非静音，硬裁至 {SAFE_MAX}s"
        print(f"  {w.stem:<8} {d0:6.2f}s → {target:5.2f}s{tag}")
        if args.dry_run:
            continue
        bak = w.with_suffix(".wav.orig")
        if not bak.exists():
            shutil.copy2(w, bak)
        tmp = w.with_suffix(".trim.wav")
        r = subprocess.run(
            [str(FFMPEG), "-y", "-v", "error", "-i", str(w),
             "-t", f"{target:.3f}", "-ar", "32000", "-ac", "1",
             "-c:a", "pcm_s16le", str(tmp)],
            capture_output=True, text=True,
        )
        if r.returncode != 0 or not tmp.exists():
            print(f"       [ERR] {r.stderr[:160]}")
            continue
        tmp.replace(w)
        print(f"       写入 {dur(w):.2f}s（原文件备份 {bak.name}）")
    if not args.dry_run:
        print("\n完成。prompt_text 未改动（裁静音不影响语音内容，仍与音频逐字一致）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
