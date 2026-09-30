#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""内核契约自测 —— 内核的七条不可退让的语义，逐条断言。

    python tools/selftest_kernel.py

为什么要写成可执行的断言而不是文档：**内核的语义一旦漂移，整棵插件树的可靠性就没了**，
而语义漂移不会报错，只会让行为"变得不太一样"。把契约写成断言，漂移当场变红。

⚠ 这不是"覆盖率测试"。它只钉住七条*契约*，不测实现细节。
   写内核第一版时，正是第 1 条（`Context("root")` 把字符串当父级）当场被抓出来的。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kernel.context import Context, Plugin, ServiceExistsError, mount_all  # noqa: E402

FAILED: list[str] = []


def check(label: str, fn) -> None:
    try:
        fn()
        print(f"✓ {label}")
    except AssertionError as exc:
        FAILED.append(label)
        print(f"✗ {label}\n    {exc}")
    except Exception as exc:  # noqa: BLE001
        FAILED.append(label)
        print(f"✗ {label}\n    异常：{type(exc).__name__}: {exc}")


def t1_service_visibility_and_isolate() -> None:
    """服务**默认全局可见**（插件协作的前提）；`isolate=True` 才是本作用域遮蔽。"""
    root = Context(name="root")
    root.provide("paths", {"who": "root"})

    plugin = Context(root, "plugin")
    plugin.provide("cli", {"who": "plugin"})
    assert root.get("cli")["who"] == "plugin", (
        "插件注册的服务父级看不到 —— 插件之间将无法协作（架构不成立）")

    scoped = Context(root, "scoped")
    scoped.provide("paths", {"who": "scoped"}, replace=True, isolate=True)
    assert scoped.get("paths")["who"] == "scoped", "isolate 未就近遮蔽"
    assert root.get("paths")["who"] == "root", "isolate 的服务泄漏到了全局"

    plugin.dispose()
    assert not root.has("cli"), "卸载插件后其全局注册未撤销"


def t1b_unload_does_not_harm_parent() -> None:
    root = Context(name="root")
    root.provide("paths", {"who": "root"})
    child = Context(root, "child")
    child.provide("vsr", {"who": "child"})
    child.dispose()
    assert root.get("paths")["who"] == "root", "卸载子级误伤了父级的服务"
    assert not root.has("vsr"), "卸载子级后它自己的服务仍在"
    assert child.parent is None or child.parent is root  # 父子关系可留待 restart() 复用


def t2_duplicate_provide_raises() -> None:
    root = Context(name="root")
    root.provide("paths", 1)
    try:
        root.provide("paths", 2)
    except ServiceExistsError:
        return
    raise AssertionError("重复提供同名服务没有报错（会退化成'谁后挂载谁生效'）")


def t3_inject_waits_for_all_deps() -> None:
    root = Context(name="root")
    trace: list[str] = []
    ctx = Context(root, "p")
    ctx.inject(["a", "b"], lambda c: trace.append("ran"))
    assert trace == [], "依赖不全却执行了"
    ctx.provide("a", 1)
    assert trace == [], "只齐了一个依赖就执行了"
    ctx.provide("b", 2)
    assert trace == ["ran"], trace


def t4_events_bubble_short_circuit_waterfall() -> None:
    root = Context(name="root")
    child = Context(root, "child")
    seen: list[tuple[str, tuple]] = []
    root.on("e", lambda *a: seen.append(("root", a)))
    child.on("e", lambda *a: seen.append(("child", a)))
    child.emit("e", 9)
    assert seen == [("child", (9,)), ("root", (9,))], f"冒泡顺序不对（应近→远）：{seen}"
    root.on("bail", lambda: None)
    root.on("bail", lambda: "handled")
    assert child.bail("bail") == "handled", "短路未生效"
    root.on("wf", lambda v: v + 1)
    assert child.waterfall("wf", 1) == 2, "串接未生效"


def t5_effects_are_reversible() -> None:
    root = Context(name="root")
    state = {"open": False}

    def opener():
        state["open"] = True
        return lambda: state.__setitem__("open", False)

    root.effect(opener)
    assert state["open"] is True
    root.dispose()
    assert state["open"] is False, "卸载时副作用未被撤销"


def t6_failure_isolation() -> None:
    root = Context(name="root")

    def ok(ctx, cfg):
        ctx.provide("ok", True)

    def boom(ctx, cfg):
        raise RuntimeError("故意炸")

    fibers = mount_all(root, [(Plugin("ok", ok), {}), (Plugin("boom", boom), {})])
    errors = root.get("loader.errors")
    assert len(fibers) == 1, f"应只挂上 1 个，实际 {len(fibers)}"
    assert len(errors) == 1, f"应记 1 条失败，实际 {len(errors)}"
    assert root.has("ok"), "坏插件拖垮了旁边的好插件"


def t7_unload_removes_own_registrations() -> None:
    root = Context(name="root")

    def svc(ctx, cfg):
        ctx.provide("mine", 1)
        ctx.on("ping", lambda: None)

    fiber = root.plugin(Plugin("svc", svc))
    assert root.has("mine")
    fiber.dispose()
    assert not root.has("mine"), "卸载后服务仍在（注册不可逆 = 卸载是假的）"
    fiber.dispose()  # 幂等
    assert root._bus.listeners("ping") == [], "卸载后事件监听仍挂着"


def t8_parent_must_be_context() -> None:
    try:
        Context("root")  # type: ignore[arg-type]
    except TypeError:
        return
    raise AssertionError("把字符串当 parent 没有报错（会在深处炸出看不懂的错）")


def t9_inject_reentrant_no_duplicate() -> None:
    """注入回调里再 `provide` → 已就绪项**不得被重复执行**（副作用双跑）。

    复检指出（三家独立命中）：原实现在遍历 pending 期间被回调内部触发的
    `_flush_tree` 重入，同一个 callback 会被执行两次。
    """
    root = Context(name="root")
    runs: list[str] = []
    ctx = Context(root, "p")

    def cb_a(c):
        runs.append("a")
        c.provide("derived", 1)          # 回调内 provide → 触发 _flush_tree 重入

    ctx.inject(["a"], cb_a)
    ctx.inject(["derived"], lambda c: runs.append("b"))
    ctx.provide("a", 1)
    assert runs.count("a") == 1, f"已就绪项被重复执行：{runs}"
    assert runs.count("b") == 1, f"新就绪项被重复执行：{runs}"


def t10_inject_reentrant_no_loss() -> None:
    """注入回调执行期间新声明的注入项，最终**必须被结算**（不丢），且不重复执行。

    ⚠ 断言与实测对齐（2026-09-30）：本场景在旧内核下实际抓到的是"已就绪项重复执行"
    （`runs` 为 `['a','a','late']`），"丢项"需要在更深的重入嵌套下才出现。
    故此处两条都断言，避免断言名承诺了它没测到的东西。
    """
    root = Context(name="root")
    runs: list[str] = []
    ctx = Context(root, "p")

    def cb_a(c):
        runs.append("a")
        c.provide("x", 1)
        c.inject(["x"], lambda _c: runs.append("late"))   # 执行期间新声明，依赖已就绪

    ctx.inject(["a"], cb_a)
    ctx.provide("a", 1)
    assert "late" in runs, f"执行期间新注册的注入项被丢失：{runs}"
    assert runs.count("a") == 1, f"已就绪项被重复执行：{runs}"


def t11_inject_failure_is_recorded() -> None:
    """注入回调抛异常**不得静默** —— 必须进 `loader.errors`（否则故障无法定位）。"""
    root = Context(name="root")
    ctx = Context(root, "p")

    def boom(c):
        raise RuntimeError("注入故意炸")

    ctx.inject(["a"], boom)
    ctx.provide("a", 1)
    errors = root.try_get("loader.errors", [])
    assert any(e.get("kind") == "inject" for e in errors), (
        f"注入失败未记入 loader.errors：{errors}")


def t12_lock_classify_four_states() -> None:
    """锁持有者**四态**：判不出身份 ≠ 可以清理（保守不动，防自愈停摆/抢跑）。

    背景：`services/process.py` 早已写明"只判编号存活会让自愈永久静默停摆"，
    但那层防护原先**没有在 `locks.py` 落地**（复检指出）。此断言把判据钉住。
    """
    import tempfile
    from services.locks import LockFile, Locks

    class Fake:
        """可控的进程服务替身。"""
        def __init__(self, alive=True, token="12345"):
            self._alive, self._token = alive, token

        def alive(self, pid):
            return bool(pid) and self._alive

        def token(self, pid):
            return self._token

        def classify(self, pid, token):
            # 判据本体在 services/process（单一真相源）；此处只注入替身的 alive/token
            from services.process import classify_lock
            return classify_lock(pid, token, alive=self.alive, start=self.token)

    with tempfile.TemporaryDirectory() as td:
        ws = Path(td)
        cases = {
            # 状态:    (锁文件内容,            进程替身)
            "dead":    ("99999999\n111\n", Fake(alive=False)),
            "same":    ("4321\n777\n",     Fake(alive=True, token="777")),
            "stale":   ("4321\n777\n",     Fake(alive=True, token="888")),
            "unknown": ("4321\n-\n",       Fake(alive=True, token="888")),
        }
        for want, (body, proc) in cases.items():
            lk = LockFile(ws / f".{want}_lock", proc)
            lk.path.write_text(body, encoding="utf-8")
            got, why = Locks(ws, proc).classify(lk)
            assert got == want, f"{want} 被判成 {got}（{why}）"

        # 关键一：判不出身份**不得**清理
        proc = cases["unknown"][1]
        lk = LockFile(ws / ".unknown_lock", proc)
        assert Locks(ws, proc).clear_if_dead(lk, log=lambda *_: None) is False, \
            "判不出身份时把锁清了 —— 可能抹掉别的作业的生产锁"

        # 关键一之二：**实测格式** —— 生产中的锁第二行是人可读本地时间（不是 FILETIME）。
        # 这种锁必须判 unknown（保守），绝不能因为"与 FILETIME 比对不符"就误判成残留
        # ——那会报出"没有生产在跑"，而队列其实正在跑。
        proc_t = Fake(alive=True, token="888")
        lk_t = LockFile(ws / ".prose_lock", proc_t)
        lk_t.path.write_text("4321\n2026-09-30 09:10:00\n", encoding="utf-8")
        got_t, why_t = Locks(ws, proc_t).classify(lk_t)
        assert got_t == "unknown", (
            f"人可读时间格式的锁被判成 {got_t}（{why_t}）—— 会误报「没有生产在跑」")

        # 关键一之三：**锁文件存在但读不出内容 → 不得判 dead**（fail-closed）。
        # "读不到" ≠ "没有持有者"（可能是写入被打断、或瞬时 IO 失败）——
        # 判 dead 会去清理，极端情况下误清一把活锁 → 自愈抢跑生产。
        for label, body in (("空文件", ""), ("不可解析", "这不是锁内容\n")):
            proc_e = Fake(alive=True, token="888")
            lk_e = LockFile(ws / ".empty_lock", proc_e)
            lk_e.path.write_text(body, encoding="utf-8")
            got_e, why_e = Locks(ws, proc_e).classify(lk_e)
            assert got_e == "unknown", (
                f"{label}的锁被判成 {got_e}（{why_e}）—— 应 fail-closed 判 unknown 保守不动")
            assert Locks(ws, proc_e).clear_if_dead(lk_e, log=lambda *_: None) is False, \
                f"{label}的锁被清理了 —— 读不到不等于没有持有者"

        # 关键二：确认是残留时才清（编号被复用）
        proc_s = cases["stale"][1]
        lk_s = LockFile(ws / ".stale_lock", proc_s)
        assert Locks(ws, proc_s).clear_if_dead(lk_s, log=lambda *_: None) is True, \
            "确认是残留（编号被复用）却不敢清 —— 自愈会永久静默停摆"

        # 关键三：身份一致时绝不动
        proc_o = cases["same"][1]
        lk_o = LockFile(ws / ".same_lock", proc_o)
        assert Locks(ws, proc_o).clear_if_dead(lk_o, log=lambda *_: None) is False, \
            "持有者身份一致却清理了锁 —— 会抢跑生产"


def t13_mount_failure_rolls_back() -> None:
    """挂载**中途失败**的插件必须撤销已注册的服务 —— 不留半装配态。

    复检两次（GLM）提到这条；核稿判"实测会回滚"（失败路径走 `dispose()`），
    但此前**没有断言钉住**。没有被断言钉住的正确行为，下次重构可以悄悄改掉而无人察觉。
    """
    root = Context(name="root")

    def half(ctx, cfg):
        ctx.provide("leaked", 1)              # 先注册一个服务
        ctx.on("half_ping", lambda: None)     # 再挂一个事件
        raise RuntimeError("注册到一半炸了")   # 然后失败

    mount_all(root, [(Plugin("half", half), {})])
    assert not root.has("leaked"), (
        "挂载失败的插件把服务留在了根作用域 → 半装配态：后续插件会误以为它可用")


def t14_lock_verdict_single_source() -> None:
    """锁身份判据**只有一处**（`services/process.classify_lock`），且四态分明。

    2026-09-30 复检发现：`services/locks.py` 与自愈 keeper 各写一份判据，
    且**实际生效的那份只判「编号存活」** → 安全边界取决于"哪个先跑"。
    本断言钉住四态语义，尤其"人可读时间指纹必须判 unknown" —— 正是它让旧判据
    悄悄退化成"只判编号存活"（于是 pid 被复用时会以为生产还在跑）。
    """
    import os as _os

    from services.process import classify_lock, start_token

    me = _os.getpid()
    assert classify_lock(0, None)[0] == "unknown", "空锁 → 应 unknown（fail-closed）"
    assert classify_lock(me, "2026-09-30 09:10:00")[0] == "unknown", \
        "人可读时间指纹 → 应 unknown（否则退化成「只判编号存活」）"
    assert classify_lock(me, "")[0] == "unknown", "无指纹 → 应 unknown"
    assert classify_lock(me, str(start_token(me)))[0] == "same", "自身进程 → 应 same"
    assert classify_lock(me, "12345")[0] == "stale", "指纹不符 → 应 stale（可清）"
    assert classify_lock(99999999, None)[0] == "dead", "不存在的 pid → 应 dead"


def t15_dispatch_is_main_thread_only() -> None:
    """事件分发**只在主线程**：非主线程分发必须**显式报错**，而不是静默失效。

    ⭐ 2026-10-01 第五轮复检（GLM）。本内核分发全为同步循环 ⇒ 子线程分发会让
      `KeyboardInterrupt` / `SystemExit` 停在子线程、主线程收不到（**停不下来**），
      且 `events.emit` 的"留痕后重抛"在子线程里**没人接**（等于白留）。
      与其留一个静默失效的口子，不如把"只在主线程分发"写成显式契约。

    ⚠ 同时断言**主线程分发照常工作** —— 否则这条守卫可能"用力过猛把正常路径也拦了"
      （一个恒真的守卫和一个恒假的守卫一样没用）。两条一起才是反向自检。
    """
    import threading

    from kernel.context import DispatchThreadError

    root = Context(name="root")
    seen: list[str] = []
    root.on("e", lambda *a: seen.append("hit"))

    # ① 反向自检：主线程分发必须正常
    root.emit("e")
    assert seen == ["hit"], f"主线程分发被误拦：{seen}"

    # ② 正向：子线程分发必须报错（四种分发入口都要拦）
    errs: list[str] = []

    def worker():
        for api in ("emit", "parallel", "bail", "waterfall", "broadcast"):
            try:
                getattr(root, api)("e")
                errs.append(f"{api}:未拦")
            except DispatchThreadError:
                errs.append(f"{api}:OK")
            except Exception as exc:                   # noqa: BLE001
                errs.append(f"{api}:错类型 {type(exc).__name__}")

    th = threading.Thread(target=worker, name="rogue-dispatcher")
    th.start()
    th.join(timeout=5)
    bad = [e for e in errs if not e.endswith(":OK")]
    assert not bad, f"非主线程分发未被拦下（或拦成了别的异常）：{bad}"


def main() -> int:
    print("内核契约自测\n" + "=" * 60)
    check("1 服务默认全局可见 / isolate 才就近遮蔽", t1_service_visibility_and_isolate)
    check("1b 卸载子级不误伤父级、撤销自身注册", t1b_unload_does_not_harm_parent)
    check("2 重复提供同名服务必须报错（不静默覆盖）", t2_duplicate_provide_raises)
    check("3 依赖注入：依赖不全不执行", t3_inject_waits_for_all_deps)
    check("4 事件：冒泡(近→远) / 短路 / 串接", t4_events_bubble_short_circuit_waterfall)
    check("5 副作用可逆：卸载时撤销", t5_effects_are_reversible)
    check("6 插件树：单插件失败被隔离", t6_failure_isolation)
    check("7 卸载即撤销自身注册（且幂等）", t7_unload_removes_own_registrations)
    check("8 parent 类型守卫（防 Context('root') 这类语义错）", t8_parent_must_be_context)
    check("9 注入重入：不重复执行（回调内 provide）", t9_inject_reentrant_no_duplicate)
    check("10 注入重入：不丢项（执行期间新声明）", t10_inject_reentrant_no_loss)
    check("11 注入失败不静默（进 loader.errors）", t11_inject_failure_is_recorded)
    check("12 锁四态分类（判不出 ≠ 可清理）", t12_lock_classify_four_states)
    check("13 挂载中途失败即回滚（不留半装配态）", t13_mount_failure_rolls_back)
    check("14 锁判据单源 + 四态分明（人可读时间指纹→unknown）", t14_lock_verdict_single_source)
    check("15 事件分发仅限主线程（+ 主线程照常）", t15_dispatch_is_main_thread_only)
    print("=" * 60)
    if FAILED:
        print(f"✗ {len(FAILED)} 条契约被打破：{FAILED}")
        return 1
    print("✓ 全部契约成立")
    return 0


if __name__ == "__main__":
    sys.exit(main())
