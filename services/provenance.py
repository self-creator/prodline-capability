# -*- coding: utf-8 -*-
"""服务：provenance —— 派生物溯源（"取用版"必须说得出自己是从哪个源来的）。

要解决的问题（2026-09-30 踩出）：装配用的"取用版"（如 `1-9a-trim_红果规格.mp4`）
是从源素材派生出来的，**源素材重出后派生物不会自动跟着更新** ——
于是装配会静默地用了一个过期版本，门禁还可能报绿（"假绿"）。

修法：派生时把**源文件的 md5** 记进 sidecar；装配前比对。
不一致 → 拒收，而不是"接着用"。

⚠ 这里只做**记录与比对**，不做"自动重建"。理由：重建是要花 GPU 的动作，
   判据只能判"该不该拦"，不该顺手替人做决定。
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path


def md5_of(path: Path) -> str:
    digest = hashlib.md5()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


class Provenance:
    """sidecar 记录的派生关系：`派生物名 → {source, md5, ts}`。"""

    def __init__(self, state_path: Path) -> None:
        self.state_path = Path(state_path)

    def load(self) -> dict:
        try:
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def save(self, data: dict) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(self.state_path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(tmp, self.state_path)

    def record(self, derived: str, source: Path) -> str:
        """登记一条派生关系，返回源文件 md5。派生动作**完成之后**必须调用。"""
        source = Path(source)
        digest = md5_of(source)
        data = self.load()
        data[derived] = {"source": str(source), "md5": digest, "ts": _now()}
        self.save(data)
        return digest

    def verify(self, derived: str, source: Path | None = None) -> tuple[bool, str]:
        """校验派生物是否仍然新鲜。`source` 省略时用登记过的路径。"""
        data = self.load()
        entry = data.get(derived)
        if not entry:
            return False, f"{derived} 未登记派生关系 → 无法判断是否新鲜"
        src = Path(source) if source else Path(entry.get("source", ""))
        if not src.exists():
            return False, f"{derived} 的源文件已不存在: {src}"
        current = md5_of(src)
        if current != entry.get("md5"):
            return False, (f"{derived} **已过期**：源 {src.name} 的 md5 变了"
                           f"（登记 {entry.get('md5','')[:8]} → 现在 {current[:8]}）→ 须重出派生物")
        return True, f"{derived} 与源 {src.name} 一致（md5 {current[:8]}）"


def _now() -> str:
    import time
    return time.strftime("%Y-%m-%d %H:%M:%S")


def apply(ctx, config):
    paths = ctx.get("paths")
    state = Path(config.get("state_path") or (paths.workspace / "_derived_state.json"))
    ctx.provide("provenance", Provenance(state))
