# -*- coding: utf-8 -*-
"""Cordis 内核（Python 版）—— 内核只做三件事

本文件是整个 `能力仓库/` 的地基，刻意保持**薄**。它对齐 DeepSeek Harness（dsh）所用的
Cordis 内核的三项职责（见 https://deepseek.com/harness/en :

    Cordis kernel
      The Cordis kernel manages plugin mounting, unmounting, and dependencies.
    Cordis services and events let the plugins work together.
    every registration is a reversible side effect, undone when its plugin unloads.

翻译成本实现的三件事：

  1) **服务（Service）** —— 插件把能力注册进共享 Context；插件之间靠 **依赖注入**（inject）
     取用，而**不是**靠 import 顺序或文件位置。于是"换掉一个实现"只需换提供者，
     消费方自动改用新实现。
  2) **事件（Event）**   —— 插件之间用类型化事件协作，而不是互相 import。
     事件沿 Context 树**向上冒泡**。
  3) **副作用（Effect）** —— 每一次注册（服务 / 事件监听 / 定时器 / 打开的文件）
     都返回一个 **disposer**；插件卸载时按 LIFO 自动撤销。

⚠ 本内核**不含任何业务逻辑**。出片、质检、装配、配音……全部是 `plugins/` 下的普通插件。
   判断一个东西该不该进内核，用这条：*"去掉它，插件树还转得动吗？"* 转不动才是内核。
"""
from __future__ import annotations

import inspect
import sys
import traceback
from typing import Any, Callable, Iterable, Sequence

__all__ = [
    "Context", "Fiber", "Plugin", "Disposable",
    "ServiceExistsError", "ServiceMissingError", "PluginError", "DispatchThreadError",
]

Disposable = Callable[[], None]


class ServiceExistsError(RuntimeError):
    """同一个 Context 作用域内重复提供同名服务且未声明 replace。"""


class DispatchThreadError(RuntimeError):
    """在**非主线程**里分发事件。

    ⭐ 2026-10-01 第五轮复检（GLM）：本内核的 `emit` / `parallel` / `bail` / `waterfall`
      全是**同线程同步循环**（无 threading / asyncio / executor —— 已核实）。
      于是"在子线程里分发"的后果是**静默**的，而且两条都是本项目最怕的那类：
        · 订阅者里抛出的 `KeyboardInterrupt` / `SystemExit` 停在子线程，
          **主线程收不到** ⇒ 进程停不下来，而人以为已经停了；
        · `events.emit` 的"留痕后重抛"在子线程里重抛 ⇒ **没人接**，等于白留痕。

      ⚠ 同理，**在子线程里注册/卸载插件**也会让"可逆副作用"的 LIFO 撤销次序错乱。
      ⇒ 与其等它以后静默失效，不如现在就把"**只在主线程分发**"变成**显式契约**。
        这是"**把隐含前提写成可执行断言**"，不是新增功能。
    """


class ServiceMissingError(KeyError):
    """请求了一个无人提供的服务。"""

    def __str__(self) -> str:  # pragma: no cover - 只为可读报错
        return f"服务未提供: {self.args[0]!r}"


class PluginError(RuntimeError):
    """插件挂载失败。**不向上冒泡** —— 单插件失败不能拖垮整棵插件树。"""

    def __init__(self, plugin: str, cause: BaseException) -> None:
        super().__init__(f"插件 {plugin} 挂载失败: {cause!r}")
        self.plugin = plugin
        self.cause = cause
        self.traceback = "".join(traceback.format_exception(type(cause), cause, cause.__traceback__))


def _assert_dispatch_thread(api: str) -> None:
    """把"事件分发只在主线程"这条**隐含前提**变成**可执行断言**。

    ⭐ 2026-10-01 第五轮复检（GLM）：内核分发全为同线程同步循环，
      一旦有人在子线程里分发，中断/退出信号会**静默失效**（见 `DispatchThreadError`）。
      ⚠ 只在**分发入口**断言：注册（`on`）不受限 —— 它不涉及时序语义，
        而"必须主线程注册"会把某些合法用法一刀切掉，属过度约束。
    """
    import threading
    cur = threading.current_thread()
    if cur is not threading.main_thread():
        raise DispatchThreadError(
            f"{api}() 被从**非主线程**调用（当前线程 {cur.name!r}）—— "
            f"本内核的事件分发是同步循环，跨线程分发会让停止/退出信号静默失效。"
            f"若确实需要异步，请在子线程里只做计算，把分发**交回主线程**执行。")


# --------------------------------------------------------------------------- #
# 事件：类型化事件的极简实现（冒泡 + 短路 + 串接）
# --------------------------------------------------------------------------- #
class _EventBus:
    __slots__ = ("_by_name",)

    def __init__(self) -> None:
        self._by_name: dict[str, list[Callable[..., Any]]] = {}

    def on(self, name: str, fn: Callable[..., Any]) -> Disposable:
        self._by_name.setdefault(name, []).append(fn)

        def off() -> None:
            handlers = self._by_name.get(name)
            if handlers and fn in handlers:
                handlers.remove(fn)
                if not handlers:
                    self._by_name.pop(name, None)

        return off

    def listeners(self, name: str) -> list[Callable[..., Any]]:
        return list(self._by_name.get(name, ()))


# --------------------------------------------------------------------------- #
# Fabric：一个插件实例（挂载态的句柄）
# --------------------------------------------------------------------------- #
class Fiber:
    """Cordis 里的 Fiber —— 插件的一次"挂载实例"。

    状态机：PENDING → LOADING → ACTIVE → DISPOSED（失败为 FAILED）。
    `.dispose()` 是**幂等**的：重复调用不会重复撤销副作用。
    """

    PENDING, LOADING, ACTIVE, FAILED, DISPOSED = "PENDING", "LOADING", "ACTIVE", "FAILED", "DISPOSED"

    def __init__(self, ctx: "Context", name: str, config: dict[str, Any] | None = None) -> None:
        self.ctx = ctx
        self.name = name
        self.config = dict(config or {})
        self.state = Fiber.PENDING
        self.error: BaseException | None = None

    @property
    def active(self) -> bool:
        return self.state == Fiber.ACTIVE

    def dispose(self) -> None:
        if self.state == Fiber.DISPOSED:
            return
        self.ctx.dispose()
        self.state = Fiber.DISPOSED

    def restart(self) -> "Fiber":
        """卸载后重新挂载（换配置/换提供者时由 loader 调用）。"""
        self.ctx.dispose()
        self.state = Fiber.PENDING
        self.ctx._mount(self.config)
        return self

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Fiber {self.name} {self.state}>"


class Plugin:
    """插件声明。`apply(ctx, config)` 是插件的唯一入口（与 Cordis 一致）。

    写法二选一，等价：
        @Plugin.declare(name="qc-gate", inject=["paths"])
        def apply(ctx, config): ...

    或直接给一个带 `apply` 属性的对象/模块（loader 两种都吃）。
    """

    def __init__(self, name: str, apply: Callable[["Context", dict], Any],
                 inject: Sequence[str] = (), provides: Sequence[str] = (),
                 config: dict[str, Any] | None = None, **meta: Any) -> None:
        self.name = name
        self.apply = apply
        self.inject = list(inject)
        self.provides = list(provides)
        self.config = dict(config or {})
        self.meta = meta

    @staticmethod
    def declare(*, name: str, inject: Sequence[str] = (), provides: Sequence[str] = (),
                **meta: Any) -> Callable[[Callable[["Context", dict], Any]], Plugin]:
        def deco(fn: Callable[["Context", dict], Any]) -> Plugin:
            return Plugin(name, fn, inject=inject, provides=provides, **meta)
        return deco


# --------------------------------------------------------------------------- #
# Context：共享上下文（服务注册 + 依赖注入 + 可逆副作用）
# --------------------------------------------------------------------------- #
class Context:
    """共享上下文 —— 整棵插件树就是 Context 组成的树。

    服务可见性遵循**就近遮蔽**：先看自己的 registry，再逐级向上找父级。
    子 Context 卸载只撤销自己在**自己作用域内**注册的东西，绝不误伤父级/兄弟。
    """

    def __init__(self, parent: "Context | None" = None, name: str = "root",
                 config: dict[str, Any] | None = None) -> None:
        # ⚠ 守卫：第一个位置参数是 **parent**，写成 `Context("root")` 会静默地把字符串当父级，
        #   然后在深处炸出 "str has no attribute root" 这种看不懂的错。
        #   这里当场报清楚 —— 报错早且指向明确，比"能跑但语义错"便宜得多。
        if parent is not None and not isinstance(parent, Context):
            raise TypeError(
                f"Context(parent=...) 必须是 Context 或 None，收到 {type(parent).__name__}: {parent!r}"
                f"（若想命名根 Context，请用 Context(name=...)）")
        self.parent = parent
        self.name = name
        self.config = dict(config or {})
        self.root: Context = parent.root if parent is not None else self
        self.children: list[Context] = []
        self.fiber: Fiber | None = None

        self._services: dict[str, Any] = {}
        self._local: dict[str, Any] = {}          # 值型绑定（非服务），如 "loader.stats"
        self._bus = _EventBus()
        self._disposers: list[Disposable] = []
        self._pending_injects: list[tuple[list[str], Callable[["Context"], Any], Fiber | None]] = []
        self._disposed = False
        # 重入保护（2026-09-30 三模型复检指出缺失）：注入回调里再 provide/inject 时，
        # `_flush_injects` / `_flush_tree` 会被重入调用 —— 没有这几个标志会造成
        # "已就绪项重复执行" + "执行期间新加的项被覆盖丢失"。
        self._flushing = False        # 本 ctx 的注入结算是否在进行中
        self._flush_dirty = False     # 结算期间又来了新注入项 → 收尾时再跑一轮
        self._flushing_tree = False   # 全树结算是否在进行中（只在 root 上有意义）
        self._tree_dirty = False      # 全树结算期间服务又有增删 → 收尾时再跑一轮

        if parent is not None:
            parent.children.append(self)

    # ---------------- 生命周期 ----------------
    @property
    def disposed(self) -> bool:
        return self._disposed

    def dispose(self) -> None:
        """卸载：子 Context 先走 → 自己的副作用按 LIFO 撤销。"""
        if self._disposed:
            return
        self._disposed = True
        for child in list(self.children):
            child.dispose()
        self.children.clear()
        for off in reversed(self._disposers):
            try:
                off()
            except Exception:  # noqa: BLE001 - 撤销失败不能阻断其余撤销
                pass
        self._disposers.clear()
        self._services.clear()
        self._local.clear()
        self._pending_injects.clear()
        if self.parent is not None and self in self.parent.children:
            self.parent.children.remove(self)

    def effect(self, fn: Callable[[], Disposable | None] | Disposable) -> Any:
        """注册一个**可逆副作用**：`fn()` 返回 disposer；Context 卸载时自动调用。

        这是 Cordis "everything is a reversible side effect" 的落点 ——
        服务注册、事件监听、临时文件、子进程，全都该走这里，
        这样"卸载插件"才真的干净。
        """
        off = fn()
        if callable(off):
            self._disposers.append(off)  # type: ignore[arg-type]
        return off

    def on_cleanup(self, fn: Disposable) -> Disposable:
        self._disposers.append(fn)
        return fn

    # ---------------- 服务 ----------------
    def provide(self, name: str, value: Any = None, *, replace: bool = False,
                isolate: bool = False) -> Any:
        """注册服务。

        **默认注册到整棵树的根（全局可见）** —— 这是 Cordis 的语义，也是本架构成立的前提：
        "Cordis services and events let the plugins work together"。若默认只在本插件作用域可见，
        插件之间就没法协作，`capability.py` 也拿不到各插件登记的命令。

        需要"只在本作用域可见"时显式 `isolate=True`（子作用域遮蔽全局，用于同能力多实例、
        A/B 两套实现并存等场景）。

        同名冲突**直接报错**，除非显式 `replace=True`：静默覆盖会让行为取决于插件装载顺序，
        而"谁依赖谁由服务注入决定，不是由顺序决定"正是内核存在的理由。
        """
        scope = self if isolate else self.root
        if name in scope._services and not replace:
            raise ServiceExistsError(
                f"{self.name}: 服务 {name!r} 已由 {scope.name} 作用域提供（需 replace=True 才覆盖）")
        scope._services[name] = value

        def off() -> None:
            # 只有"仍是我这一份"才撤销 —— 被 replace 覆盖过的注册，卸载时不该把继任者也摘掉
            if scope._services.get(name) is value:
                scope._services.pop(name, None)
            self.root._flush_tree()

        self._disposers.append(off)
        self.root._flush_tree()
        return value

    def set(self, key: str, value: Any) -> None:  # 值型绑定，不参与 inject 解析
        self._local[key] = value

    def get(self, key: str, default: Any = ...) -> Any:
        """取服务或值绑定。缺失且无默认 → ServiceMissingError（**不返回 None 装作成功**）。"""
        scope: Context | None = self
        while scope is not None:
            if key in scope._services:
                return scope._services[key]
            if key in scope._local:
                return scope._local[key]
            scope = scope.parent
        if default is not ...:
            return default
        raise ServiceMissingError(key)

    def try_get(self, key: str, default: Any = None) -> Any:
        return self.get(key, default)

    def has(self, key: str) -> bool:
        scope: Context | None = self
        while scope is not None:
            if key in scope._services or key in scope._local:
                return True
            scope = scope.parent
        return False

    def __getitem__(self, key: str) -> Any:
        return self.get(key)

    # ---------------- 依赖注入 ----------------
    def inject(self, deps: Sequence[str], callback: Callable[["Context"], Any]) -> None:
        """声明依赖：**deps 全部就绪时执行一次** callback。

        这就是"谁依赖谁由服务注入决定，而不是由文件里的顺序决定"。

        ⚠ **语义边界（照实说，不是目标）**：这是**一次性触发** —— callback 执行后即出列，
        此后依赖被 `replace` 或撤销**不会再触发**，已建立的 child 也不会被拆掉。
        "依赖变化即重新结算"是更强的语义，本内核**没有实现**；真需要时由插件用
        `effect()` / 事件自行处理。此处原先写作"任一依赖被替换/撤销则重新结算"，
        属**过度声称**（2026-09-30 三模型复检指出），已据实修正。
        """
        self._pending_injects.append((list(deps), callback, None))
        self._flush_injects()

    def _flush_injects(self) -> None:
        """结算待注入项。**可重入安全**。

        原实现（2026-09-30 复检指出，三家独立命中）有两个缺陷：
          ① 遍历 `self._pending_injects` 期间，回调内若再 `provide` → 触发 `_flush_tree`
             → 重入本函数 → **已就绪项被重复执行**（副作用双跑）；
          ② 内外两层都对 `self._pending_injects` 赋值，内层 append 的项被外层覆盖 → **丢项**。

        修法：把 pending **先摘下来**再遍历（执行期间新来的自然落进新列表），
        执行过的项**永不回到 pending**；期间若有新项（`_flush_dirty`）则循环再跑一轮。
        """
        if self._disposed:
            return
        if self._flushing:
            self._flush_dirty = True      # 交给最外层那一轮收尾，不递归
            return
        self._flushing = True
        try:
            while True:
                self._flush_dirty = False
                pend = self._pending_injects
                self._pending_injects = []   # 执行期间新 inject() 落进这里，不会被覆盖丢失
                rest: list[tuple[list[str], Callable[["Context"], Any], Fiber | None]] = []
                for deps, callback, fiber in pend:
                    if not all(self.has(d) for d in deps):
                        rest.append((deps, callback, fiber))
                        continue
                    self._run_inject(deps, callback)
                self._pending_injects = rest + self._pending_injects
                if not self._flush_dirty:
                    break
        finally:
            self._flushing = False

    def _run_inject(self, deps: Sequence[str], callback: Callable[["Context"], Any]) -> None:
        """执行一次注入回调。**失败不再静默** —— 记进 `loader.errors` 并打印到 stderr。"""
        name = f"inject({','.join(deps)})"
        child = Context(self, name=name)
        try:
            result = callback(child)
            if callable(result):
                child.on_cleanup(result)
            child.fiber = Fiber(child, name)
            child.fiber.state = Fiber.ACTIVE
        except Exception as exc:  # noqa: BLE001 - 一个注入失败不该中断其余结算
            child.dispose()
            self._record_inject_error(name, exc)

    def _record_inject_error(self, name: str, exc: BaseException) -> None:
        """注入失败必须留痕。

        原实现只 `child.dispose()` 把异常吞掉：既不进 `loader.errors`、也不打日志，
        于是"某个插件为什么没起来"在生产环境**完全无法定位**（复检指出，三家命中）。
        """
        root = self.root
        errors = list(root._local.get("loader.errors", []))
        errors.append({
            "plugin": name,
            "kind": "inject",
            "error": f"{type(exc).__name__}: {exc}",
            "traceback": "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)),
        })
        root._local["loader.errors"] = errors
        print(f"[kernel] 注入 {name} 执行失败 → 已记入 loader.errors："
              f"{type(exc).__name__}: {exc}", file=sys.stderr)

    def _record_listener_error(self, name: str, fn: Callable[..., Any],
                               exc: BaseException) -> None:
        """事件订阅者异常留痕（与注入失败同一通道，便于统一检索）。

        ⚠ 与"吞掉异常"的区别：这里**一定会**留痕（loader.errors + stderr），
          所以"某个订阅者从来没生效过"是可查的，而不是静默消失。
        """
        root = self.root
        errors = list(root._local.get("loader.errors", []))
        errors.append({
            "plugin": getattr(fn, "__qualname__", getattr(fn, "__name__", repr(fn))),
            "kind": "listener",
            "event": name,
            "error": f"{type(exc).__name__}: {exc}",
            "traceback": "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)),
        })
        root._local["loader.errors"] = errors
        print(f"[kernel] 事件 {name} 的订阅者抛异常 → 已记入 loader.errors，"
              f"**继续分发其余订阅者**：{type(exc).__name__}: {exc}", file=sys.stderr)

    def _walk(self) -> list["Context"]:
        out = [self]
        for child in list(self.children):
            out.extend(child._walk())
        return out

    def _flush_tree(self) -> None:
        """任何服务增删之后，全树重新结算一次依赖注入。

        为什么要全树：注入是**跨作用域**的（一个插件可能在另一个插件的服务就绪后才有条件启动），
        只在本地结算会漏掉那些"依赖别人"的插件。树很小（十几个插件），全树重算是可接受的代价，
        换来的是"不再需要靠装载顺序碰运气"。

        ⚠ **重入保护**：服务增删经常发生在注入回调内部（回调里 `provide`），
        此时 `_flush_tree` 会重入 —— 这里不递归，只置脏标记，由最外层那一轮收尾时再跑一遍。
        没有这层保护就是"边遍历边改集合"（复检指出，2026-09-30 修复）。
        """
        root = self.root
        if root._flushing_tree:
            root._tree_dirty = True
            return
        root._flushing_tree = True
        try:
            while True:
                root._tree_dirty = False
                for ctx in root._walk():
                    ctx._flush_injects()
                if not root._tree_dirty:
                    break
        finally:
            root._flushing_tree = False

    def broadcast(self, name: str, *args: Any, **kwargs: Any) -> None:
        """向**本作用域及其全部后代**广播事件（与 `emit` 向上冒泡相反）。

        用途：关停、统一遥测这类"我要通知所有人"的场景。Cordis 原生只有向上冒泡，
        这里的向下广播是为上面那类场景显式补的一条路径，不改变 `emit` 的语义。
        """
        _assert_dispatch_thread("broadcast")
        for ctx in self._walk():
            for fn in ctx._bus.listeners(name):
                fn(*args, **kwargs)

    # ---------------- 事件（沿 Context 树向上冒泡）----------------
    def on(self, name: str, fn: Callable[..., Any]) -> Disposable:
        """监听事件。返回的 disposer 可手动调用；Context 卸载时也会自动调用。"""
        off = self._bus.on(name, fn)
        self._disposers.append(off)
        return off

    def once(self, name: str, fn: Callable[..., Any]) -> Disposable:
        holder: dict[str, Disposable] = {}

        def wrapper(*args: Any, **kwargs: Any) -> Any:
            holder.get("off", lambda: None)()
            return fn(*args, **kwargs)

        holder["off"] = self.on(name, wrapper)
        return holder["off"]

    def _chain(self) -> list["Context"]:
        out, node = [], self
        while node is not None:
            out.append(node)
            node = node.parent
        return out

    def emit(self, name: str, *args: Any, **kwargs: Any) -> None:
        """触发事件，**丢弃返回值**。近处（本作用域）优先于远处（祖先）。

        ⚠ 订阅者异常**不得短路兄弟订阅者**（2026-10-03 修）：
          旧实现在循环里裸调 `fn(...)` —— 第一个抛异常的订阅者会把异常一路抛给
          `emit` 的调用方，**排在它后面的订阅者全部收不到这次事件**。而通知类事件的
          订阅者彼此独立（留痕 / 计数 / 告警……），一个挂了不该让别的静默失联 ——
          那正是本项目最怕的"静默"。⇒ 逐个 try/except：异常留痕，分发继续。
        """
        _assert_dispatch_thread("emit")
        for ctx in self._chain():
            for fn in ctx._bus.listeners(name):
                try:
                    fn(*args, **kwargs)
                except Exception as exc:  # noqa: BLE001 —— 留痕后继续，见上
                    self._record_listener_error(name, fn, exc)

    def parallel(self, name: str, *args: Any, **kwargs: Any) -> list[Any]:
        """触发事件并**收集全部返回值**（用于"各插件各自投一票"这类场景）。"""
        _assert_dispatch_thread("parallel")
        return [fn(*args, **kwargs) for ctx in self._chain() for fn in ctx._bus.listeners(name)]

    def bail(self, name: str, *args: Any, **kwargs: Any) -> Any:
        """**短路**：第一个非 None 返回值即终止（用于"谁能处理谁处理"）。"""
        _assert_dispatch_thread("bail")
        for ctx in self._chain():
            for fn in ctx._bus.listeners(name):
                result = fn(*args, **kwargs)
                if result is not None:
                    return result
        return None

    def waterfall(self, name: str, *args: Any, **kwargs: Any) -> Any:
        """**串接**：上一个监听器的返回值作为下一个的入参（dsh 的中间件式改写）。"""
        _assert_dispatch_thread("waterfall")
        value = args[0] if args else None
        for ctx in reversed(self._chain()):
            for fn in ctx._bus.listeners(name):
                value = fn(value, *args[1:], **kwargs)
        return value

    # ---------------- 子插件挂载 ----------------
    def plugin(self, plugin: Any, config: dict[str, Any] | None = None) -> Fiber:
        """挂载一个子插件，返回其 Fiber（可 `.dispose()` 卸载）。"""
        name, apply_fn = _normalize_plugin(plugin)
        merged = {**getattr(plugin, "config", {}), **(config or {})}
        child = Context(self, name=name, config=merged)
        child.fiber = Fiber(child, name, merged)
        child._mount(merged, apply_fn=apply_fn)
        return child.fiber

    def _mount(self, config: dict[str, Any], apply_fn: Callable[..., Any] | None = None) -> None:
        if self.fiber is not None:
            self.fiber.state = Fiber.LOADING
        if apply_fn is None:
            return
        try:
            result = _call_apply(apply_fn, self, config)
            if callable(result):
                self.on_cleanup(result)
        except BaseException as exc:  # noqa: BLE001
            if self.fiber is not None:
                self.fiber.state = Fiber.FAILED
                self.fiber.error = exc
            self.dispose()
            raise PluginError(self.name, exc) from exc
        if self.fiber is not None:
            self.fiber.state = Fiber.ACTIVE

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Context {self.name} services={sorted(self._services)}>"


def _normalize_plugin(plugin: Any) -> tuple[str, Callable[..., Any]]:
    """把"插件"的多种写法归一成 (name, apply)。

    支持：Plugin 实例 / 带 apply 的模块或对象 / 裸函数（name 取函数名）。
    """
    if isinstance(plugin, Plugin):
        return plugin.name, plugin.apply
    name = getattr(plugin, "PLUGIN_NAME", None) or getattr(plugin, "__name__", None)
    apply_fn = getattr(plugin, "apply", None)
    if apply_fn is None and callable(plugin):
        apply_fn = plugin
    if apply_fn is None:
        raise TypeError(f"无法识别的插件对象: {plugin!r}（需要 apply(ctx, config) 或可调用）")
    return str(name or "anonymous"), apply_fn


def _call_apply(apply_fn: Callable[..., Any], ctx: "Context", config: dict[str, Any]) -> Any:
    """兼容 `apply(ctx)` 与 `apply(ctx, config)` 两种签名。"""
    try:
        sig = inspect.signature(apply_fn)
        params = [p for p in sig.parameters.values()
                  if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
        if len(params) >= 2:
            return apply_fn(ctx, config)
        return apply_fn(ctx)
    except (TypeError, ValueError):
        return apply_fn(ctx, config)


def mount_all(root: "Context", specs: Iterable[tuple[Any, dict[str, Any]]]) -> list[Fiber]:
    """按给定顺序挂载一批插件；**单个失败不影响其余**（源码隔离）。

    返回成功挂载的 Fiber 列表；失败者记进 `root` 的 "loader.errors"。
    """
    fibers: list[Fiber] = []
    errors: list[dict[str, str]] = list(root.try_get("loader.errors", []))
    for plugin, config in specs:
        try:
            fibers.append(root.plugin(plugin, config))
        except PluginError as exc:
            errors.append({"plugin": exc.plugin, "error": str(exc.cause), "traceback": exc.traceback})
    root.set("loader.errors", errors)
    return fibers
