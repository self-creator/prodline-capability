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
    print("=" * 60)
    if FAILED:
        print(f"✗ {len(FAILED)} 条契约被打破：{FAILED}")
        return 1
    print("✓ 全部契约成立")
    return 0


if __name__ == "__main__":
    sys.exit(main())
