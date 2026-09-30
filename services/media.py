# -*- coding: utf-8 -*-
"""服务：media —— ffprobe/ffmpeg 探测的**唯一入口**。

红果硬规格（1080×1920 / ≥25fps / ≥5500kbps / 必须带音轨）在多个门禁里都要判，
判定口径必须只有一份 —— 否则会出现"质检说达标、装配说没音轨"这类自相矛盾。

⚠ 探测**只读**：本服务不做裁切/转码。转码属于具体插件（装配/擦字）的职责。
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

WIDTH, HEIGHT, FPS_MIN, KBPS_MIN = 1080, 1920, 25.0, 5500


def _ratio(text: str) -> float:
    try:
        if "/" in text:
            num, den = text.split("/", 1)
            return float(num) / float(den) if float(den) else 0.0
        return float(text)
    except (ValueError, ZeroDivisionError):
        return 0.0


class Media:
    def __init__(self, ffprobe: Path, ffmpeg: Path) -> None:
        self.ffprobe = Path(ffprobe)
        self.ffmpeg = Path(ffmpeg)

    def probe(self, video: Path) -> dict | None:
        """返回 {width,height,fps,duration,bit_rate,has_audio}；探测失败返回 None。

        **返回 None 表示"没探到"，不等于"探到了不达标"** —— 调用方必须分开处理
        （这正是本项目 UNVERIFIED 与 FAIL 必须分列的原因）。
        """
        cmd = [str(self.ffprobe), "-v", "error", "-print_format", "json",
               "-show_format", "-show_streams", str(video)]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=60)
        except (OSError, subprocess.SubprocessError):
            return None
        if r.returncode != 0:
            return None
        try:
            data = json.loads(r.stdout or "{}")
        except ValueError:
            return None
        streams = data.get("streams") or []
        video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
        if video_stream is None:
            return None
        fmt = data.get("format") or {}
        return {
            "width": int(video_stream.get("width") or 0),
            "height": int(video_stream.get("height") or 0),
            "fps": _ratio(video_stream.get("avg_frame_rate") or video_stream.get("r_frame_rate") or "0"),
            "duration": float(fmt.get("duration") or video_stream.get("duration") or 0.0),
            "bit_rate": int(float(fmt.get("bit_rate") or 0)),
            "has_audio": any(s.get("codec_type") == "audio" for s in streams),
            "codec": video_stream.get("codec_name"),
        }

    def spec_check(self, video: Path) -> tuple[str, list[str]]:
        """红果规格判定。返回 (状态, 说明)。状态 ∈ PASS / FAIL / UNVERIFIED。

        ⚠ 三态而不是布尔：**"没探到" 绝不能报成 "不合格"，也绝不能报成 "合格"**。
        """
        info = self.probe(video)
        if info is None:
            return "UNVERIFIED", [f"ffprobe 未能读取 {video}（缺件/损坏/工具不可用）"]
        why: list[str] = []
        if (info["width"], info["height"]) != (WIDTH, HEIGHT):
            why.append(f"分辨率 {info['width']}x{info['height']} ≠ {WIDTH}x{HEIGHT}")
        if info["fps"] < FPS_MIN:
            why.append(f"帧率 {info['fps']:.2f} < {FPS_MIN}")
        if info["bit_rate"] < KBPS_MIN * 1000:
            why.append(f"码率 {info['bit_rate']/1000:.0f}kbps < {KBPS_MIN}kbps")
        if not info["has_audio"]:
            why.append("无音轨")
        return ("FAIL" if why else "PASS"), why


def apply(ctx, config):
    paths = ctx.get("paths")
    ctx.provide("media", Media(paths.ffprobe, paths.ffmpeg))
