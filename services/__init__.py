# -*- coding: utf-8 -*-
"""共享服务（Cordis 里的 "Service"）。

⚠ 这里是**契约**，不是工具函数仓库。判定标准：
     "两个以上插件需要**同一份**语义时，才配进 services/。"
   只有单个插件用的东西，就应该留在那个插件里 —— 否则 services/ 会退化成
   一个所有人都往里丢东西的杂物间，插件也就不成其为插件了。

每个服务自己也是一个插件（`apply(ctx)`），因此**可以整块替换**：
在 `cordis.local.toml` 里 `[plugins.paths] enabled = false` 就能把这个服务摘掉，
由另一个插件顶上（前提是它同样 provide "paths"）。这就是 dsh 说的
*"选、换、扩任意一个能力，都不用改源码"*。
"""
from __future__ import annotations

# 装载顺序 = 依赖顺序：paths 最先（谁都可能要路径），cli 最后（要收集各插件的命令）
CORE_SERVICES: list[tuple[str, str, list[str], list[str]]] = [
    # (模块名,            提供(delivers)的服务名清单,            inject,        requires)
    ("paths",        ["paths"],                    [],                    []),
    ("logging",      ["logging"],                  ["paths"],             []),
    ("process",      ["process"],                  ["paths"],             []),
    ("locks",        ["locks"],                    ["paths", "process"],  []),
    ("provenance",   ["provenance"],               ["paths"],             []),
    ("media",        ["media"],                    ["paths", "process"],  []),
    # events 要排在各"会发事件"的插件之前（插件在 apply 时立刻 ctx.on 订阅，
    # 订阅是幂等的；这里排前的意义是**服务可见性**：先注册，后订阅）。
    ("events",       ["events"],                   ["paths"],             []),
    ("cli",          ["cli"],                      ["paths", "logging"],  []),
]
