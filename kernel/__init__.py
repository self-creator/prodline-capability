# -*- coding: utf-8 -*-
"""内核公开面（继续收窄）。

    from kernel import Context, Plugin, mount_all           # 写插件只用到这些
    from kernel.loader import discover, resolve_order, mount  # 装配器才会用
    from kernel.config import load_profile, plugin_settings   # 装配器才会用
"""
from kernel.context import (  # noqa: F401
    Context,
    Disposable,
    Fiber,
    Plugin,
    PluginError,
    ServiceExistsError,
    ServiceMissingError,
    mount_all,
)

__all__ = [
    "Context", "Disposable", "Fiber", "Plugin",
    "PluginError", "ServiceExistsError", "ServiceMissingError", "mount_all",
]

KERNEL_API = "1"
