# -*- coding: utf-8 -*-
"""服务：cli —— 命令注册表（插件把"可执行能力"登记进来）。

插件的 `index.py` 里写：

    def apply(ctx, config):
        ctx.get("cli").command(
            "qc-gate", "--all", handler, plugin="qc-gate",
            summary="对成片跑 L1–L5 质检", example="capability.py run qc-gate -- --all",
        )

于是 `capability.py run qc-gate -- --all` 会转发到 handler(argv) -> int。

为什么用"注册"而不是"约定文件名"：文件名约定会把**位置**变成契约
（挪个文件就断了），而注册是**声明式**的 —— 插件可以被挂到任意位置、
也可以整块卸载（卸载后命令自动消失，因为注册是可逆副作用）。
"""
from __future__ import annotations

from typing import Callable


class Command:
    def __init__(self, name: str, summary: str, handler: Callable[[list[str]], int],
                 plugin: str = "", example: str = "") -> None:
        self.name = name
        self.summary = summary
        self.handler = handler
        self.plugin = plugin
        self.example = example


class Cli:
    def __init__(self) -> None:
        self._commands: dict[str, Command] = {}

    def command(self, name: str, summary: str, handler: Callable[[list[str]], int],
                plugin: str = "", example: str = "") -> Command:
        if name in self._commands:
            raise ValueError(f"命令重名: {name}（已被 {self._commands[name].plugin or '未知插件'} 注册）")
        cmd = Command(name, summary, handler, plugin, example)
        self._commands[name] = cmd
        return cmd

    def commands(self) -> dict[str, Command]:
        return dict(self._commands)

    def run(self, name: str, argv: list[str]) -> int:
        cmd = self._commands.get(name)
        if cmd is None:
            known = ", ".join(sorted(self._commands)) or "(空)"
            print(f"✗ 未注册的命令: {name}\n  已注册: {known}")
            return 2
        return int(cmd.handler(argv) or 0)


def apply(ctx, config):
    ctx.provide("cli", Cli())
