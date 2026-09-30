"""从 GitHub 的 CC0 音乐库（SoundSafari/CC0-1.0-Music）取候选 BGM。

背景（2026-09-28 实测）：
  · raw.githubusercontent.com / archive.org / pixabay.com 在本机网络下不可达；
  · 但 api.github.com 可达，可用 git/blobs 接口（base64）取单文件；
  · FreePD 官网已关站，其内容散落在 GitHub / HF 镜像里。

用法：
  python fetch_bgm.py            # 按 TARGETS 列表下载到 配音/BGM/候选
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

import base64
import json
import os
import ssl
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

PROJ = Path(_proj_mod().PROJ.as_posix())
TREE = PROJ / "产线" / "gh_tree.json"
OUT = PROJ / "配音" / "BGM" / "候选"
REPO = "SoundSafari/CC0-1.0-Music"

# 目标文件（仓库内相对路径）→ 本地短名
TARGETS: dict[str, str] = {
    # —— 中国风 / 民乐 ——
    "freesound.org/587437__clameria__chinese-loop2.mp3": "国风-chinese-loop2.mp3",
    "freesound.org/587438__clameria__chinese-loop.mp3": "国风-chinese-loop.mp3",
    "freesound.org/565196__loopmaiden__erhu-melodic-loop.wav": "国风-erhu-loop.wav",
    "freesound.org/423496__lenguaverde__chinese-violin-the-enchanted-sound-of-the-erhu.wav": "国风-erhu.wav",
    "freesound.org/180239__iluppai__chinese-flute-hulusi.wav": "国风-hulusi.wav",
    "freesound.org/347013__rasfrecci_w_donna__gu_zhong_gong_yuan_3.wav": "国风-guzheng.wav",
    "freesound.org/569572__selfdestructbutton__lil-pipa-riff.m4a": "国风-pipa.m4a",
    "freesound.org/553216__t-man95__oriental-mandolin.wav": "国风-mandolin.wav",
    "freesound.org/553217__t-man95__oriental-flute.wav": "国风-flute.wav",
    "freesound.org/435511__1980793749__chinese-hubei-folk-songs.mp3": "国风-hubei-folk.mp3",
    "pixbay.com/chinese-flute-on-london-bridge-121729.mp3": "国风-chinese-flute-london.mp3",
    "freemusicarchive.org/John Bartmann - modern-asia-master.mp3": "国风-modern-asia.mp3",
    "freemusicarchive.org/John Bartmann - innocent-jade-master.mp3": "国风-innocent-jade.mp3",
    # —— CC0 情绪曲（FreePD，最干净）——
    "freepd.com/Celebration.mp3": "喜庆-Celebration.mp3",
    "freepd.com/Fancy Family.mp3": "温情-FancyFamily.mp3",
    "freepd.com/Spring Chicken.mp3": "轻快-SpringChicken.mp3",
    "freepd.com/Infinite Peace.mp3": "温情-InfinitePeace.mp3",
}


def ctx() -> ssl.SSLContext:
    c = ssl.create_default_context()
    c.check_hostname = False
    c.verify_mode = ssl.CERT_NONE  # 本机 schannel 吊销检查会失败，直连放宽
    return c


def opener() -> urllib.request.OpenerDirector:
    px = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    handlers = [urllib.request.ProxyHandler({"http": px, "https": px} if px else {})]
    handlers.append(urllib.request.HTTPSHandler(context=ctx()))
    return urllib.request.build_opener(*handlers)


def fetch_blob(op: urllib.request.OpenerDirector, sha: str) -> bytes:
    url = f"https://api.github.com/repos/{REPO}/git/blobs/{sha}"
    req = urllib.request.Request(url, headers={"User-Agent": "bgm-fetch", "Accept": "application/vnd.github+json"})
    d = json.loads(op.open(req, timeout=120).read())
    if d.get("encoding") != "base64":
        raise RuntimeError(f"unexpected encoding {d.get('encoding')}")
    return base64.b64decode(d["content"])


def main() -> int:
    tree = json.loads(TREE.read_text(encoding="utf-8"))
    sha_of = {x["path"]: x["sha"] for x in tree["tree"] if x["type"] == "blob"}
    OUT.mkdir(parents=True, exist_ok=True)
    op = opener()
    ok = miss = 0
    manifest = []
    for path, local in TARGETS.items():
        sha = sha_of.get(path)
        if not sha:
            print(f"✗ 仓库内找不到：{path}")
            miss += 1
            continue
        dest = OUT / local
        if dest.exists() and dest.stat().st_size > 1000:
            print(f"· 已存在，跳过 {local} ({dest.stat().st_size // 1024}KB)")
            manifest.append({"file": local, "src": path, "bytes": dest.stat().st_size})
            ok += 1
            continue
        try:
            data = fetch_blob(op, sha)
            dest.write_bytes(data)
            print(f"✓ {local}  ({len(data) // 1024}KB)  ← {path}")
            manifest.append({"file": local, "src": path, "bytes": len(data)})
            ok += 1
        except Exception as exc:  # noqa: BLE001
            print(f"✗ 下载失败 {path}: {exc}")
            miss += 1
        time.sleep(0.6)
    (OUT / "_manifest.json").write_text(
        json.dumps({"repo": REPO, "items": manifest}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n完成：成功 {ok}/{len(TARGETS)}，缺失/失败 {miss}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
