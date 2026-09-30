# -*- coding: utf-8 -*-
"""口型链**命名一致性**回归测试 —— 2026-09-30 自查发现（fail-open）。

背景：装配侧新增了口型门禁 `precheck_lipsync`（说话镜必须有口型版），
但它最初**自己写死**了期望文件名 `_sr/<shot>_口型_红果规格.mp4`，
而取用侧 `_sr_name()` 生成的是 `_sr/<shot>_红果规格_口型.mp4` ——
**两套名，互相看不见**。后果是 fail-open：
口型版真做出来了、门禁放行，但 `resolve_src` 找不到它，装配照样用了没口型的画
（= "口型对不上"事故的翻版，只是换了个触发路径）。

⭐ 本测试锁死的不变量：**生成方 / 取用方 / 门禁方 三者同名**。
   凡"生成"与"核验"各写各的名字，就会重演这个坑。

用法：python _test_lipsync_naming.py
退出码：0 = 通过 ｜ 1 = 失败
"""
import importlib.util
import shutil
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


def base_of(prob_line: str) -> str:
    """从门禁返回的一行里取出镜号（`1-2b（槽 1-2）：缺 ...` → `1-2b`）。"""
    return prob_line.split("：")[0].split("（")[0]


print("═══ 口型链命名一致性测试 ═══")

# ---- 1) sr_variant 纯函数：`_口型` 必须插在规格后缀**之前** ----
print("\nT1 sr_variant 命名规则")
ck("lip 版 = <base>_口型_红果规格.mp4",
   A.sr_variant("1-2b_红果规格.mp4", "lip") == "_sr/1-2b_口型_红果规格.mp4",
   A.sr_variant("1-2b_红果规格.mp4", "lip"))
ck("plain 版 = <base>_红果规格.mp4",
   A.sr_variant("1-2b_红果规格.mp4", "plain") == "_sr/1-2b_红果规格.mp4",
   A.sr_variant("1-2b_红果规格.mp4", "plain"))
ck("`-ref` 变体保号（1-5a-ref → _sr/1-5a-ref_口型_红果规格.mp4）",
   A.sr_variant("1-5a-ref_红果规格.mp4", "lip") == "_sr/1-5a-ref_口型_红果规格.mp4",
   A.sr_variant("1-5a-ref_红果规格.mp4", "lip"))
ck("不带规格后缀时退化为 <stem>_口型.mp4",
   A.sr_variant("foo.mp4", "lip") == "_sr/foo_口型.mp4",
   A.sr_variant("foo.mp4", "lip"))

# ---- 2) 现状（无 _sr/）：门禁应精确报出全部说话镜 ----
# 说话镜真源 = 产线/shots_manifest.json 的 speak=true；受检对象 = 装配表 T。
print("\nT2 门禁受检对象 = 装配表 T（不是另立清单）")
probs, warns = A.precheck_lipsync()
got = sorted(base_of(p) for p in probs)
ck("报出全部说话镜（1-2b/1-4A/1-6b/1-9b）",
   got == ["1-2b", "1-4A", "1-6b", "1-9b"], got)
ck("无『核不了』提示（本集说话镜都在 T 里）", warns == [], warns)

# ---- 3) 临时 EP 模拟 _sr/ 存在：三方必须指向同一文件 ----
print("\nT3 生成方 / 取用方 / 门禁方 同名（核心不变量）")
tmp = Path(tempfile.mkdtemp(prefix="sr_test_"))
try:
    (tmp / "_sr").mkdir()
    lip = tmp / "_sr" / "1-2b_口型_红果规格.mp4"
    lip.write_bytes(b"x")
    saved = A.EP
    A.EP = tmp
    try:
        got_src = A.resolve_src("1-2", "1-2b_红果规格.mp4")
        ck("resolve_src 取到口型版", got_src == lip, str(got_src))

        names = A.resolve_slot_names("1-2", "1-2b_红果规格.mp4")
        ck("resolve_slot_names 与之一致", names == ["_sr/1-2b_口型_红果规格.mp4"], names)

        probs2, _ = A.precheck_lipsync()
        got2 = sorted(base_of(p) for p in probs2)
        ck("门禁随 _sr/ 正确消警（1-2b 不再报）",
           got2 == ["1-4A", "1-6b", "1-9b"], got2)

        # 决定性判据：门禁**期待的文件名** == 取用方**实际取到的文件名**
        ck("门禁期待名 == 取用实得名（fail-open 回归防线）",
           Path(A.sr_variant("1-2b_红果规格.mp4", "lip")).name == got_src.name,
           f"{A.sr_variant('1-2b_红果规格.mp4','lip')} vs {got_src.name}")
    finally:
        A.EP = saved
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print("\n" + ("全部通过 ✅" if _ok else "有失败 ❌"))
sys.exit(0 if _ok else 1)
