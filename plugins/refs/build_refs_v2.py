"""重建配音参考音（v2）：多句拼接成长参考音，提升零样本克隆保真度。

背景（2026-09-28）：
  用户反馈"队长声音有点 AI 味"。根因三条叠加——
    ① 现用参考音是单句 3.6s 的**机构名播报腔**（"中国移动临汝镇营业厅"），
       零样本克隆学到的是"念稿方式"，合成必然机械化；
    ② speed=1.1 全表最高，加速使共振峰变形、音色发飘；
    ③ 单句 <5s，低于音色建模的理想长度（5-10s）。
  AISHELL-3 是朗读语料，句子质量差异极大：有自然口语（"我的房子就是你的房子"），
  也有纯数字/人名/机构名（"三万七千五百八十点四三"）——必须挑句。

做法：每个参考音 = 同一说话人 3-4 句自然口语，句间 0.25s 静音，整条 loudnorm
      到 -16 LUFS，统一 32kHz 单声道（与现有参考音规格一致）。
      同步输出 prompt_text（= 拼接文本，逐字对应音频，零样本克隆的硬要求）。

用法：python build_refs_v2.py            # 生成全部
      python build_refs_v2.py --only 队长  # 只做名字含"队长"的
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
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PROJ = Path(_proj_mod().PROJ.as_posix())
AISHELL = Path(_proj_mod().TOOLS_ROOT.as_posix() + r"/aishell3-refs")
MANIFEST = AISHELL / "wav_and_manifest" / "manifest.json"
OUTDIR = PROJ / "配音" / "参考音_v2"
FFMPEG = Path(_proj_mod().H3_ROOT.as_posix() + r"/.h3-workbench/bin/ffmpeg.exe")
FFPROBE = FFMPEG.with_name("ffprobe.exe")

GAP = 0.25          # 句间静音（秒）
TARGET_LUFS = -16.0
# ⚠ SoVITS 的 ref_audio 硬上限 10 秒（2026-09-28 实测：10.09s / 10.40s 的参考音
#   一律被 API 判 400 Bad Request，而 3.6-7.72s 全部通过）。守 9.5s 留安全边际。
MAX_TOTAL = 9.5
MIN_TOTAL = 5.0

# 参考音单元：name → (说话人, [句子...])
# 挑句原则：优先自然口语/完整句；排除纯数字、纯人名、机构名播报句。
# 句子按"越自然越靠前"排序 —— 超 MAX_TOTAL 时从尾部截断，保证留下的是好料。
UNITS: dict[str, tuple[str, list[str]]] = {
    # ---- 已定角 4 人：改用多句拼接，去掉播报腔单句 ----
    "顾小满": ("SSB0534", [
        "我告诉过他杰利改头换面了",
        "我要听王俊凯的歌",
        "你是胖子的人",
        "需要细化相关措施的部分",
    ]),
    "顾北": ("SSB0273", [
        "这让林子聪跟老婆都相当期待",
        "蔡斌之后王宝泉走马上任",
        "相对于上市保险公司和大型保险公司",
    ]),
    "医生": ("SSB1863", [
        "京霾一直是大家吐糟的对象",
        "溢油风险点仍未彻底查清",
        "陈奕迅微博最新广东大碟准备中昨天全面发行",
    ]),
    "旁白": ("SSB0993", [
        "搜狐娱乐讯据台湾媒体报道",
        "你真是个举世无双的艺术家",
        "山野的歌曲有什么",
    ]),
    # ---- 队长：现说话人 SSB1365 六句全是播报/数字，故并列多个候选说话人 ----
    "队长_c1_SSB1216": ("SSB1216", [
        "我们刚找到这些很棒的生姜",
        "难道他没机会可以对自己说",
        "我的房子就是你的房子",
    ]),
    "队长_c2_SSB0578": ("SSB0578", [
        "在书店也不是正式的工作",
        "新世纪量板长江东路",
        "南阳苑运集团有限公司汽车南站",
    ]),
    "队长_c3_SSB1837": ("SSB1837", [
        "在对比度亮度和色彩上均有所提升",
        "但现在会关了",
        "当前各地房贷分化加剧",
    ]),
    "队长_c4_SSB1365": ("SSB1365", [
        "店面一层突出展示了李宁专业品类的运动科技产品",
        "中国移动临汝镇营业厅",
    ]),
}


def dur_of(p: Path) -> float:
    r = subprocess.run([str(FFPROBE), "-v", "error", "-show_entries",
                        "format=duration", "-of", "default=noprint_wrappers=1:nokey=1",
                        str(p)], capture_output=True, text=True)
    try:
        return float((r.stdout or "0").strip())
    except ValueError:
        return 0.0


def to_norm_wav(src: Path, dst: Path) -> None:
    """转 32kHz 单声道 16bit wav（不做响度处理，整条再统一 norm）。"""
    r = subprocess.run([str(FFMPEG), "-y", "-v", "error", "-i", str(src),
                        "-ar", "32000", "-ac", "1", "-c:a", "pcm_s16le", str(dst)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit(f"[ERR] 转码失败 {src.name}: {r.stderr[-300:]}")


def make_silence(dst: Path, seconds: float) -> None:
    r = subprocess.run([str(FFMPEG), "-y", "-v", "error", "-f", "lavfi",
                        "-i", "anullsrc=r=32000:cl=mono", "-t", f"{seconds:.3f}",
                        "-c:a", "pcm_s16le", str(dst)], capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit(f"[ERR] 静音生成失败: {r.stderr[-300:]}")


def build_one(name: str, spk: str, texts: list[str], manifest_by_text: dict,
              tmpdir: Path) -> dict | None:
    """拼一条参考音。返回记录 dict；素材缺失返回 None。"""
    pieces: list[Path] = []
    used_texts: list[str] = []
    acc = 0.0
    for i, t in enumerate(texts):
        hit = manifest_by_text.get((spk, t))
        if not hit:
            print(f"    [WARN] {name}: 说话人 {spk} 里找不到句子「{t}」——跳过")
            continue
        src = Path(hit["file"])
        if not src.exists():
            print(f"    [WARN] {name}: 音频缺失 {src.name}——跳过")
            continue
        add = dur_of(src) + (GAP if pieces else 0.0)
        if pieces and acc + add > MAX_TOTAL:
            print(f"    [信息] 已累计 {acc:.2f}s，加下一句会超 {MAX_TOTAL}s 上限，"
                  f"截断（SoVITS 参考音 >10s 会被 API 判 400）")
            break
        seg = tmpdir / f"{name}_{i:02d}.wav"
        to_norm_wav(src, seg)
        if pieces:
            sil = tmpdir / f"{name}_sil_{i:02d}.wav"
            make_silence(sil, GAP)
            pieces.append(sil)
        pieces.append(seg)
        used_texts.append(t)
        acc += add

    if not pieces:
        return None

    listing = tmpdir / f"{name}_concat.txt"
    listing.write_text("".join(f"file '{p.as_posix()}'\n" for p in pieces), encoding="utf-8")
    raw = tmpdir / f"{name}_raw.wav"
    r = subprocess.run([str(FFMPEG), "-y", "-v", "error", "-f", "concat", "-safe", "0",
                        "-i", str(listing), "-c", "copy", str(raw)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit(f"[ERR] 拼接失败 {name}: {r.stderr[-300:]}")

    out = OUTDIR / f"{name}.wav"
    r = subprocess.run([str(FFMPEG), "-y", "-v", "error", "-i", str(raw),
                        "-af", f"loudnorm=I={TARGET_LUFS}:TP=-1.5:LRA=11",
                        "-ar", "32000", "-ac", "1", "-c:a", "pcm_s16le", str(out)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit(f"[ERR] loudnorm 失败 {name}: {r.stderr[-300:]}")

    prompt_text = "，".join(used_texts)
    (OUTDIR / f"{name}.txt").write_text(prompt_text, encoding="utf-8")
    return {"name": name, "spk": spk, "ref_audio": str(out).replace("\\", "/"),
            "prompt_text": prompt_text, "dur": round(dur_of(out), 2),
            "n_sent": len(used_texts)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default=None, help="只生成名字含该串的单元")
    args = ap.parse_args()

    if not FFMPEG.exists():
        raise SystemExit(f"[ERR] 找不到 ffmpeg: {FFMPEG}")
    if not MANIFEST.exists():
        raise SystemExit(f"[ERR] 找不到 manifest: {MANIFEST}")

    data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    manifest_by_text = {(x["spk"], x["text"]): x for x in data}

    OUTDIR.mkdir(parents=True, exist_ok=True)
    tmpdir = OUTDIR / "_tmp"
    tmpdir.mkdir(exist_ok=True)

    print(f"参考音重建 → {OUTDIR}")
    recs: list[dict] = []
    for name, (spk, texts) in UNITS.items():
        if args.only and args.only not in name:
            continue
        print(f"  ▸ {name}  (说话人 {spk}, {len(texts)} 句)")
        rec = build_one(name, spk, texts, manifest_by_text, tmpdir)
        if rec:
            recs.append(rec)
            print(f"      ✓ {rec['dur']:5.2f}s  {rec['n_sent']} 句  → {Path(rec['ref_audio']).name}")
        else:
            print(f"      ✗ 无可用素材")

    (OUTDIR / "参考音_v2清单.json").write_text(
        json.dumps(recs, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n[DONE] {len(recs)} 条参考音，清单：参考音_v2清单.json")
    for r in recs:
        if r["dur"] < 5.0:
            print(f"  [WARN] {r['name']} 仅 {r['dur']:.2f}s（短于理想 5s）")


if __name__ == "__main__":
    main()
