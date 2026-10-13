#!/usr/bin/env python3
"""
音色锚定素材采集：从成片为每个角色抽一段「定音参考音频」，供 H3 ref_audios 用。

背景（2026-10-13）：MiniMaxH3ReferenceToVideo 原生支持 ref_audios（独立参考音频，
锚定说话人音色），我们已把 audioRefMap 接进出片链，但缺「每角色一段定音音频」素材。
H3 声音是生成时自带的，最准的定音参考就是「它自己生成的该角色独白」——本脚本从
成片里找每个角色的独白镜，用 ffmpeg 抽音轨存到 ComfyUI input 目录下。

用法：
    python collect_voice_ref.py \
        --storyboard <分镜表.json> \
        --clipsDir <镜产物目录（含 -audio.mp4）> \
        --clipPrefix <产物前缀（不含镜号）> \
        --outDir <ComfyUI input 下的音频目录，如 D:/soft/ComfyUI/input/ND16_audio> \
        --ffmpeg <ffmpeg.exe 绝对路径> \
        [--audioSuffix _00001-audio.mp4] [--maxSec 8] [--chars 颜良,周满仓]

逻辑：
    1. 读 storyboard.json 的 shots[]（id/characters/lines），找「独白镜」——characters
       恰好一个角色且 lines 非空（该镜只有该角色开口，台词就是他的）。
    2. 每个角色取第一个独白镜，用 ffmpeg 抽音轨（截取前 maxSec 秒）存 <outDir>/<角色>.wav。
    3. 打印每个角色的候选镜号与台词，供人眼确认音色质量。

输出：
    <outDir>/<角色>.wav —— 供 profile 的 flow.args.gen.audioRefMap 引用（值=相对
    ComfyUI input 的路径，如 ND16_audio/颜良.wav）。
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--storyboard", required=True)
    ap.add_argument("--clipsDir", required=True)
    ap.add_argument("--clipPrefix", required=True)
    ap.add_argument("--outDir", required=True)
    ap.add_argument("--ffmpeg", required=True)
    ap.add_argument("--audioSuffix", default="_00001-audio.mp4")
    ap.add_argument("--maxSec", type=int, default=8)
    ap.add_argument("--chars", default="", help="逗号分隔；留空=自动从 storyboard 的 chars 取")
    args = ap.parse_args()

    sb = json.load(open(args.storyboard, encoding="utf-8"))
    shots = sb.get("shots", [])
    chars_all = sb.get("chars", {})
    # 角色键：优先显式 --chars，否则取 storyboard 顶层 chars 的键
    if args.chars:
        wanted = [c.strip() for c in args.chars.split(",") if c.strip()]
    elif isinstance(chars_all, dict):
        wanted = list(chars_all.keys())
    else:
        wanted = []

    clips = Path(args.clipsDir)
    out_dir = Path(args.outDir)
    out_dir.mkdir(parents=True, exist_ok=True)

    # 找每个角色的独白镜
    picked = {}  # char -> (shot_id, lines)
    for s in shots:
        chars = s.get("characters") or []
        lines = s.get("lines") or []
        if len(chars) != 1 or not lines:
            continue
        c = chars[0]
        if c in wanted and c not in picked:
            picked[c] = (s.get("id"), lines)

    if not picked:
        print("✗ 没找到任何独白镜（characters 恰好一个角色且 lines 非空）。")
        print("  提示：确认 storyboard 的 shots[].characters/lines 是否填了。")
        sys.exit(1)

    print(f"找到 {len(picked)} 个角色的独白镜：")
    for c, (sid, lines) in picked.items():
        print(f"  {c}: 镜 {sid} 台词={lines[:2]}")

    # 逐角色抽音轨
    for c, (sid, lines) in picked.items():
        src = clips / f"{args.clipPrefix}{int(sid):02d}{args.audioSuffix}"
        dst = out_dir / f"{c}.wav"
        if not src.exists():
            print(f"  [MISS] {c}: 镜产物不存在 {src.name}，跳过")
            continue
        cmd = [
            args.ffmpeg, "-y", "-v", "error", "-i", str(src),
            "-t", str(args.maxSec), "-vn", "-ac", "1", "-ar", "16000",
            "-c:a", "pcm_s16le", str(dst),
        ]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            print(f"  [FAIL] {c}: ffmpeg 抽音轨失败 {r.stderr[:200]}")
            continue
        print(f"  [OK] {c}: {dst}")

    print("\n采集完成。profile 里配：")
    print('  flow.args.gen.audioRefMap = ' + json.dumps(
        {c: f"{out_dir.name}/{c}.wav" for c in picked}, ensure_ascii=False))


if __name__ == "__main__":
    main()
