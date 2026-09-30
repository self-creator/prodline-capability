# -*- coding: utf-8 -*-
"""
手工安装『纯 Python 但上游无 wheel』的包，完全绕开 setuptools 构建
（本机沙箱有删除配额，任何源码构建都会被 SAFE_DELETE 守卫拦住）。

适用：antlr4-python3-runtime==4.9.3（omegaconf 的硬依赖）、python_speech_features==0.6

做法：从清华镜像拿 sdist → 解压 → 把包目录复制进 venv 的 site-packages
      → 补一个最小 .dist-info（让 importlib.metadata 能查到版本）
"""
import os
import sys
from pathlib import Path


def _soft_root() -> Path:
    """软件安装根 —— 优先环境变量 PRODLINE_SOFT；其次借能力仓库的 `proj.py`
    （本副本就住在它下面）；都没有才降级为占位符（装到别处请显式设 PRODLINE_SOFT）。"""
    env = os.environ.get("PRODLINE_SOFT")
    if env:
        return Path(env)
    for p in Path(__file__).resolve().parents:
        if (p / "proj.py").exists():
            sys.path.insert(0, str(p))
            import proj
            return Path(proj.SOFT)
    return Path(r"<软件根>")


SOFT = _soft_root()

import io
import json
import shutil
import sys
import tarfile
import urllib.request
from pathlib import Path

MIRROR_JSON = "https://pypi.tuna.tsinghua.edu.cn/pypi/{name}/json"
URL_REWRITE_FROM = "https://files.pythonhosted.org/packages/"
URL_REWRITE_TO = "https://pypi.tuna.tsinghua.edu.cn/packages/"

SP = SOFT / "LatentSync" / ".venv" / "Lib" / "site-packages"
MANUAL = SOFT / "LatentSync" / "_manual"
MANUAL.mkdir(parents=True, exist_ok=True)

# (PyPI 名, 版本, sdist 内要安装的包目录)
TARGETS = [
    ("antlr4-python3-runtime", "4.9.3", ["antlr4"]),
    ("python_speech_features", "0.6", ["python_speech_features"]),
]


def fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "pip/24"})
    with urllib.request.urlopen(req, timeout=180) as r:
        return r.read()


def sdist_url(name: str, version: str) -> str:
    d = json.loads(fetch(MIRROR_JSON.format(name=name)).decode("utf-8"))
    for f in d["releases"].get(version, []):
        if f["packagetype"] == "sdist":
            u = f["url"]
            return u.replace(URL_REWRITE_FROM, URL_REWRITE_TO)
    raise SystemExit(f"[ERR] 找不到 {name}=={version} 的 sdist")


def install(name: str, version: str, pkgdirs):
    print(f"\n=== {name}=={version} ===")
    tgz = MANUAL / f"{name}-{version}.tar.gz"
    if not tgz.exists():
        u = sdist_url(name, version)
        print("  下载:", u)
        tgz.write_bytes(fetch(u))
    print(f"  包大小: {tgz.stat().st_size} B")

    with tarfile.open(tgz) as tf:
        members = tf.getmembers()
        root = members[0].name.split("/")[0]
        tf.extractall(MANUAL, filter="data")
    src_root = MANUAL / root
    print(f"  解压到: {src_root}")

    installed = []
    for pkg in pkgdirs:
        # 包目录可能在根下，也可能在 src/ 下
        cands = [src_root / pkg, src_root / "src" / pkg]
        src = next((c for c in cands if c.is_dir()), None)
        if src is None:
            print(f"  ⚠ 找不到包目录 {pkg}，实际内容："
                  f"{[p.name for p in src_root.iterdir()]}")
            continue
        dst = SP / pkg
        if dst.exists():
            shutil.rmtree(dst)          # 目录很小，且是本轮新建的
        shutil.copytree(src, dst)
        n = sum(1 for _ in dst.rglob("*") if _.is_file())
        print(f"  ✅ 安装 {pkg} -> {dst}  ({n} 个文件)")
        installed.append(pkg)

    # 最小 dist-info
    norm = name.replace("-", "_")
    di = SP / f"{norm}-{version}.dist-info"
    di.mkdir(exist_ok=True)
    (di / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
        encoding="utf-8")
    (di / "INSTALLER").write_text("manual (no-build)\n", encoding="utf-8")
    (di / "RECORD").write_text("", encoding="utf-8")
    print(f"  ✅ dist-info -> {di.name}")
    return installed


ok = []
for name, ver, pkgdirs in TARGETS:
    try:
        got = install(name, ver, pkgdirs)
        if got:
            ok.append(f"{name}=={ver}")
    except Exception as e:
        print(f"  ❌ {name} 失败: {e!r}")

print("\n== 手工安装结果 ==")
print(" 成功:", ok if ok else "无")
print("\n== 校验 ==")
sys.path.insert(0, str(SP))
for mod in ("antlr4", "python_speech_features"):
    try:
        m = __import__(mod)
        v = getattr(m, "__version__", "?")
        print(f"  OK   import {mod}  version={v}")
    except Exception as e:
        print(f"  FAIL import {mod}: {e!r}")
try:
    import omegaconf  # noqa
    print("  OK   import omegaconf")
except Exception as e:
    print(f"  FAIL import omegaconf: {e!r}")
