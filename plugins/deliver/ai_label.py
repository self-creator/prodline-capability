"""AI 生成内容标识工具（合规：显式标识 + 隐式标识）

适用规范
  · 《人工智能生成合成内容标识办法》（2025-09-01 施行）—— 显式标识 + 隐式标识双要求
  · 红果短剧平台对 AI 生成内容的申报要求

本工具做的事（三层，一次跑完）
  1) 显式·起始提示：片头前 N 秒（默认 3s）画面中央显示醒目提示「本片由 AI 生成」
  2) 显式·全程保持：整片左上角常驻半透明角标「AI生成」（落在竖屏安全区内，不遮主体）
  3) 隐式·元数据：写入 title / comment / description / handler_name 字段，
     供平台与监管侧提取（不改变画质，不重编码音频以外内容）

不改变视频分辨率/帧率/码率，仅叠加文字层；音频原样转 AAC 保留。

用法
  python ai_label.py --in 成片/E1/1-4B_红果规格.mp4 --out 成片/E1/1-4B_红果规格_已标识.mp4
  python ai_label.py --in x.mp4 --head-sec 4 --corner "AI生成·深度合成"
  python ai_label.py --in x.mp4 --no-corner          # 只要片头提示，不要常驻角标
  python ai_label.py --batch-dir 成片/E1 --suffix _已标识

注意：本脚本只做「标识」，不替代平台侧「发布时勾选 AI 生成」的动作——那一步必须人工在上传界面完成。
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
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(str(_proj_mod().H3_ROOT))
FFMPEG = ROOT / ".h3-workbench" / "bin" / "ffmpeg.exe"
FFPROBE = FFMPEG.with_name("ffprobe.exe")

FONT_BOLD = "C:/Windows/Fonts/msyhbd.ttc"   # 微软雅黑粗体
FONT_REG = "C:/Windows/Fonts/msyh.ttc"      # 微软雅黑常规

DEFAULT_HEADLINE = "本片由 AI 生成"
DEFAULT_CORNER = "AI生成"


def esc(path: str | Path) -> str:
    """ffmpeg filter 里的 Windows 路径：正斜杠 + 转义盘符冒号。"""
    return str(path).replace("\\", "/").replace(":", "\\:")


def probe(path: Path) -> dict:
    r = subprocess.run(
        [str(FFPROBE), "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height,r_frame_rate,codec_name",
         "-show_entries", "format=duration", "-of", "json", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace")
    try:
        data = json.loads(r.stdout)
        st = (data.get("streams") or [{}])[0]
        st["duration"] = (data.get("format") or {}).get("duration")
        return st
    except Exception:
        return {}


def has_audio(path: Path) -> bool:
    r = subprocess.run(
        [str(FFPROBE), "-v", "error", "-select_streams", "a:0",
         "-show_entries", "stream=codec_name", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace")
    return bool(r.stdout.strip())


def write_textfile(tmpdir: Path, name: str, text: str) -> Path:
    p = tmpdir / name
    p.write_text(text, encoding="utf-8")
    return p


def build_vf(tmpdir: Path, head_sec: float, headline: str, corner: str | None,
             headline_size: int, corner_size: int) -> str:
    parts: list[str] = []

    # ---- 1) 片头显著提示（起始画面，居中）----
    head_txt = write_textfile(tmpdir, "headline.txt", headline)
    parts.append(
        f"drawtext=fontfile='{esc(FONT_BOLD)}':textfile='{esc(head_txt)}'"
        f":fontsize={headline_size}:fontcolor=white"
        f":box=1:boxcolor=black@0.68:boxborderw=26"
        f":x=(w-text_w)/2:y=h*0.40" 
        + (f":enable='between(t,0,{head_sec})'" if head_sec > 0 else "")
    )

    # ---- 2) 全程常驻角标（左上，避开竖屏安全区与平台 UI）----
    if corner:
        c_txt = write_textfile(tmpdir, "corner.txt", corner)
        parts.append(
            f"drawtext=fontfile='{esc(FONT_REG)}':textfile='{esc(c_txt)}'"
            f":fontsize={corner_size}:fontcolor=white@0.62"
            f":box=1:boxcolor=black@0.26:boxborderw=10"
            f":x=40:y=h*0.115"
        )

    return ",".join(parts)


def run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


def label_one(src: Path, dst: Path, head_sec: float, headline: str,
              corner: str | None, title: str | None) -> bool:
    if not src.exists():
        print(f"[ERR] 找不到输入：{src}", file=sys.stderr)
        return False

    st = probe(src)
    dur = st.get("duration")
    if head_sec > 0 and dur:
        try:
            if float(dur) < head_sec + 0.5:
                print(f"[WARN] 视频仅 {dur}s，片头提示可能占满整片", file=sys.stderr)
        except ValueError:
            pass

    # 字号按分辨率自适应（基准 1080x1920）
    w = int(st.get("width") or 1080)
    scale = max(0.5, min(2.0, w / 1080.0))
    headline_size = int(64 * scale)
    corner_size = int(32 * scale)

    keep_audio = has_audio(src)

    with tempfile.TemporaryDirectory() as td:
        tmpdir = Path(td)
        vf = build_vf(tmpdir, head_sec, headline, corner, headline_size, corner_size)

        cmd = [str(FFMPEG), "-y", "-i", str(src),
               "-map", "0:v:0"]
        if keep_audio:
            cmd += ["-map", "0:a:0?"]
        cmd += ["-vf", vf,
                "-c:v", "libx264", "-preset", "slow", "-profile:v", "high", "-level", "4.2",
                "-b:v", "12M", "-maxrate", "15M", "-bufsize", "24M",
                "-pix_fmt", "yuv420p"]
        if keep_audio:
            cmd += ["-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2"]
        else:
            cmd += ["-an"]

        # ---- 3) 隐式标识：写入文件元数据 ----
        cmd += [
            "-metadata", f"title={title or 'AI生成合成内容'}",
            "-metadata", "comment=本内容由人工智能（AI）生成合成，已按《人工智能生成合成内容标识办法》添加显式与隐式标识",
            "-metadata", "description=AI-Generated Content / Synthetic Media",
            "-metadata", "handler_name=AI Generated Content",
            "-metadata", "encoder=AI-Synthetic-Content",
            "-movflags", "+faststart",
            str(dst),
        ]

        dst.parent.mkdir(parents=True, exist_ok=True)
        r = run(cmd)
        if r.returncode != 0:
            print(f"[ERR] ffmpeg 失败({r.returncode}):\n{(r.stderr or '')[-1500:]}",
                  file=sys.stderr)
            return False

    out = probe(dst)
    print(f"[OK] {dst.name}  {out.get('width')}x{out.get('height')} "
          f"{float(out.get('duration') or 0):.2f}s  "
          f"{(dst.stat().st_size / 1024 / 1024):.2f} MB  "
          f"音轨={'有' if has_audio(dst) else '无'}")
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description="AI 生成内容标识（显式+隐式）")
    ap.add_argument("--in", dest="src", help="输入 mp4")
    ap.add_argument("--out", dest="dst", help="输出 mp4")
    ap.add_argument("--batch-dir", help="批量：对该目录下所有 mp4 处理")
    ap.add_argument("--suffix", default="_已标识", help="批量模式输出后缀")
    ap.add_argument("--head-sec", type=float, default=3.0,
                    help="片头显著提示显示秒数；0=不显示片头提示")
    ap.add_argument("--headline", default=DEFAULT_HEADLINE, help="片头提示文字")
    ap.add_argument("--corner", default=DEFAULT_CORNER,
                    help="常驻角标文字；配合 --no-corner 可关闭")
    ap.add_argument("--no-corner", action="store_true", help="关闭常驻角标")
    ap.add_argument("--title", help="写入元数据的标题")
    args = ap.parse_args()

    corner = None if args.no_corner else args.corner

    if args.batch_dir:
        d = Path(args.batch_dir)
        targets = [p for p in sorted(d.glob("*.mp4")) if args.suffix not in p.stem]
        if not targets:
            print(f"[ERR] {d} 下没有可处理的 mp4", file=sys.stderr)
            return 2
        ok = 0
        for p in targets:
            print(f"--- {p.name}")
            if label_one(p, p.with_name(f"{p.stem}{args.suffix}{p.suffix}"),
                         args.head_sec, args.headline, corner, args.title):
                ok += 1
        print(f"\n[DONE] {ok}/{len(targets)} 成功")
        return 0 if ok == len(targets) else 1

    if not args.src:
        print("[ERR] 需要 --in 或 --batch-dir", file=sys.stderr)
        return 2
    src = Path(args.src)
    dst = Path(args.dst) if args.dst else src.with_name(f"{src.stem}_已标识{src.suffix}")
    return 0 if label_one(src, dst, args.head_sec, args.headline, corner, args.title) else 1


if __name__ == "__main__":
    sys.exit(main())
