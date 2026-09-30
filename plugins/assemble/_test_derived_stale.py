# -*- coding: utf-8 -*-
"""assemble_e1 派生物溯源（`check_derived`）回归测试。

由来：1-9a 槽用的是取用版 `1-9a-trim_红果规格.mp4`（由源素材裁切而来的**派生物**）。
若源素材重出而派生物没有刷新，装配会**静默继续用旧派生物** —— 新素材被顶掉，
报告却一片绿。这与「发现 C（门禁核错文件）」是同一个坑的两面：
发现 C 是"核了没进成片的文件"，本项是"用的不是最新的文件"。

本测试锁住 `check_derived` 在四种状态下的行为，防止回归。

用法：python _test_derived_stale.py
"""
import importlib.util
import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("A", HERE / "assemble_e1.py")
A = importlib.util.module_from_spec(spec)
spec.loader.exec_module(A)

_ok = True


def ck(name, cond, extra=""):
    global _ok
    print(("  ✓ " if cond else "  ✗ ") + name + (f"   {extra}" if extra else ""))
    _ok = _ok and bool(cond)


print("═══ 派生物溯源 check_derived 回归测试 ═══")
with tempfile.TemporaryDirectory() as td:
    EP = Path(td)
    (EP / "src_红果规格.mp4").write_bytes(b"SRC-v1")
    A.EP = EP          # ⚠ 模块内变量已由 E1 更名为 EP（剧集目录是通用概念，不该写死集号）
    A.DERIVE_STATE = EP / "_derived_state.json"
    A.DERIVED = {"X": {"src": "src_红果规格.mp4", "out": "src-trim_红果规格.mp4",
                       "ss": 0.5, "why": "test"}}
    src_md5 = A.md5_of(EP / "src_红果规格.mp4")

    p = A.check_derived()
    ck("① 派生物不存在 → 报『不存在』", len(p) == 1 and "不存在" in p[0], p)

    (EP / "src-trim_红果规格.mp4").write_bytes(b"OUT")
    p = A.check_derived()
    ck("② 有派生物但无 sidecar → 报『无溯源记录』", len(p) == 1 and "无溯源记录" in p[0], p)

    A.DERIVE_STATE.write_text(json.dumps({"X": {"src_md5": src_md5}}, ensure_ascii=False),
                              encoding="utf-8")
    p = A.check_derived()
    ck("③ sidecar 与源一致 → 健康（返回空）", p == [], p)

    (EP / "src_红果规格.mp4").write_bytes("SRC-v2-源已重出".encode("utf-8"))
    p = A.check_derived()
    ck("④ 源重出而派生物未刷 → 报『源已变更』（核心用例）",
       len(p) == 1 and "源已变更" in p[0], p)

print("\n" + ("全部通过 ✅" if _ok else "有失败 ❌"))
sys.exit(0 if _ok else 1)
