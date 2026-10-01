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

# ---- 0) 期望集**现推自项目侧数据**，本文件不写任何真实镜号 ----
# ⚠ 纪律（同 `_test_content_decoupled.py`）：守卫/测试文件自己也不得出现内容串。
#   旧版把本集 4 个说话镜号写死在断言里 ⇒ 换个集就得改测试，而且把内容带进了能力仓库。
#   ⇒ 改成：说话镜集合从**项目侧** `产线/shots_manifest.json` 现推，
#     装配侧镜号从**数据包**现推，两者的交集就是期望集（两个独立来源 ⇒ 非自证）。
import json as _json                                        # noqa: E402

_MAN = A.ROOT / "产线" / "shots_manifest.json"
SPEAKS = {it["shot"] for it in _json.loads(_MAN.read_text(encoding="utf-8"))["items"]
          if it.get("speak")}


def _slot_base(c: str) -> str:
    """装配侧候选素材 → 镜号（与 `precheck_lipsync` 的取法**同规则、独立实现**）。"""
    b = Path(c).name
    if b.lower().endswith(".mp4"):
        b = b[:-4]
    if b.endswith(A.SPEC_SUFFIX):
        b = b[: -len(A.SPEC_SUFFIX)]
    return b


EXPECT = sorted({_slot_base(c)
                 for (name, kind, d, src, label, note) in A.T if kind == "video"
                 for c in (list(src) if isinstance(src, (list, tuple)) else [src])
                 if _slot_base(c) in SPEAKS})
print(f"\nT0 期望集现推自项目侧数据：说话镜 ∩ 装配表 T = {len(EXPECT)} 个")
ck("期望集非空（空集 ⇒ 下面的断言恒真）", len(EXPECT) > 0, str(EXPECT))

# ---- 1) sr_variant 纯函数：`_口型` 必须插在规格后缀**之前** ----
# ⭐ 这一段用**合成镜号**（`7-3z`）：它测的是**字符串规则**，与具体哪个镜号无关，
#    而合成号还额外证明了"命名规则不依赖真实素材"。
print("\nT1 sr_variant 命名规则（合成镜号）")
ck("lip 版 = <base>_口型_红果规格.mp4",
   A.sr_variant("7-3z_红果规格.mp4", "lip") == "_sr/7-3z_口型_红果规格.mp4",
   A.sr_variant("7-3z_红果规格.mp4", "lip"))
ck("plain 版 = <base>_红果规格.mp4",
   A.sr_variant("7-3z_红果规格.mp4", "plain") == "_sr/7-3z_红果规格.mp4",
   A.sr_variant("7-3z_红果规格.mp4", "plain"))
ck("`-ref` 变体保号（7-3z-ref → _sr/7-3z-ref_口型_红果规格.mp4）",
   A.sr_variant("7-3z-ref_红果规格.mp4", "lip") == "_sr/7-3z-ref_口型_红果规格.mp4",
   A.sr_variant("7-3z-ref_红果规格.mp4", "lip"))
ck("不带规格后缀时退化为 <stem>_口型.mp4",
   A.sr_variant("foo.mp4", "lip") == "_sr/foo_口型.mp4",
   A.sr_variant("foo.mp4", "lip"))

# ---- 2) 现状（无 _sr/）：门禁应精确报出全部说话镜 ----
# 说话镜真源 = 产线/shots_manifest.json 的 speak=true；受检对象 = 装配表 T。
print("\nT2 门禁受检对象 = 装配表 T（不是另立清单）")
probs, warns = A.precheck_lipsync()
got = sorted(base_of(p) for p in probs)
ck(f"报出全部说话镜（{len(EXPECT)} 个，现推自项目数据）", got == EXPECT, got)
ck("**且不含**非说话镜（受检面没有外溢）", set(got) <= SPEAKS, got)
ck("无『核不了』提示（说话镜都在 T 里）", warns == [], warns)

# ---- 3) 临时 EP 模拟 _sr/ 存在：三方必须指向同一文件 ----
print("\nT3 生成方 / 取用方 / 门禁方 同名（核心不变量）")
ONE = next((e for e in EXPECT if e.count("-") == 1), EXPECT[0])
# 槽号 = 镜号去掉字母变体后缀（`1-2b` → `1-2`）；优先挑**无 `-ref` 后缀**的那个，
# 免得把"变体保号"这条规则的边界耦合进本用例。
SLOT = "-".join(ONE.split("-")[:2])
tmp = Path(tempfile.mkdtemp(prefix="sr_test_"))
try:
    (tmp / "_sr").mkdir()
    lip = tmp / "_sr" / f"{ONE}_口型_红果规格.mp4"
    lip.write_bytes(b"x")
    saved = A.EP
    A.EP = tmp
    try:
        got_src = A.resolve_src(SLOT, f"{ONE}_红果规格.mp4")
        ck("resolve_src 取到口型版", got_src == lip, str(got_src))

        names = A.resolve_slot_names(SLOT, f"{ONE}_红果规格.mp4")
        ck("resolve_slot_names 与之一致", names == [f"_sr/{ONE}_口型_红果规格.mp4"], names)

        probs2, _ = A.precheck_lipsync()
        got2 = sorted(base_of(p) for p in probs2)
        ck("门禁随 _sr/ 正确消警（该镜不再报）",
           got2 == [g for g in EXPECT if g != ONE], got2)

        # 决定性判据：门禁**期待的文件名** == 取用方**实际取到的文件名**
        ck("门禁期待名 == 取用实得名（fail-open 回归防线）",
           Path(A.sr_variant(f"{ONE}_红果规格.mp4", "lip")).name == got_src.name,
           f"{A.sr_variant(f'{ONE}_红果规格.mp4','lip')} vs {got_src.name}")
    finally:
        A.EP = saved
finally:
    try:
        shutil.rmtree(tmp, ignore_errors=True)
    except BaseException:
        # ⚠ 运行环境的删除钩子抛 `SystemExit`（`ignore_errors` 只接 OSError）——
        #   清理失败不许把判据带走。详见 tools/preflight.py 的 `_scratch`。
        pass

# ---- 4) `_sr/` 命名契约体检：防「做了，但装配看不见」 ----
# 2026-10-01 实修的真缺陷：超分脚本产出 `_sr/<镜>_seedvr1080.mp4`，
# 取用侧认 `_sr/<镜>_红果规格.mp4` ⇒ **超分做了、装配静默回退原片**。
# 本段把"扫到 0 个合规名 ⇒ 硬失败"这条空洞守卫钉住，并配**反例配对**。
print("\nT4 `_sr/` 命名契约体检（防『做了但装配看不见』）")
tmp2 = Path(tempfile.mkdtemp(prefix="sraudit_test_"))
try:
    d = tmp2 / "_sr"
    d.mkdir()
    wrong = d / f"{ONE}_seedvr1080.mp4"        # 旧脚本的**实际**产出名（真实存在过）
    wrong.write_bytes(b"x")
    p3, _ = A.audit_sr_dir(d)
    ck("反例：只有不合契约的名字 → **硬失败**（合规 0 个 = 空洞守卫）",
       len(p3) == 1, p3)
    ck("且判词**点名到文件**（不能只说『有问题』）",
       f"{ONE}_seedvr1080.mp4" in p3[0], (p3[0][:70] if p3 else ""))

    # 正例配对：补上契约名 → 必须不再硬失败（证明上一条不是"什么都拒"的恒真守卫）
    right = d / f"{ONE}_红果规格.mp4"
    right.write_bytes(b"x")
    p4, w4 = A.audit_sr_dir(d)
    ck("正例配对：补上契约名后**不再硬失败**", p4 == [], p4)
    ck("但仍要**看得见**那个无主文件（不静默吞掉）",
       len(w4) == 1 and "相符 1" in w4[0] and "共 2" in w4[0], w4)
    # 元断言：确认这一路真的走的是**磁盘扫描**（若哪天改成读缓存/替身，这里会先响）
    ck("元断言：报告的『共 N』== 磁盘实际文件数（证明真扫了盘）",
       "共 2" in (w4[0] if w4 else ""),
       f"磁盘 {len(list(d.rglob('*.mp4')))} 个")

    empty = tmp2 / "_empty"
    empty.mkdir()
    ck("对照：空目录返回空 ——『没做后处理』与『做了但认不出』必须分开",
       A.audit_sr_dir(empty) == ([], []), A.audit_sr_dir(empty))
finally:
    try:
        shutil.rmtree(tmp2, ignore_errors=True)
    except BaseException:            # 同 T3：删除钩子抛 SystemExit，不许把判据带走
        pass

print("\n" + ("全部通过 ✅" if _ok else "有失败 ❌"))
sys.exit(0 if _ok else 1)
