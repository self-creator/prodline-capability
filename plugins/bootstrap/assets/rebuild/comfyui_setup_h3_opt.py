# -*- coding: utf-8 -*-
"""
H3 内存优化落地（等三模型下载完成后执行）：
  1) 两个 H3 工作流的 CLIPLoader(节点128) 换成 nvfp4 AWQ 编码器  [备份 .bak]
  2) 在两个工作流尾部注入 🎈VRAM-Cleanup / 🎈RAM-Cleanup 节点
  3) 安装官方 Wan2.2-TI2V-5B 模板并适配竖屏 704x1280（快编引擎）
"""
import os
import sys
from pathlib import Path


def _soft_root() -> Path:
    """软件安装根 —— 优先环境变量 PRODLINE_SOFT；其次借能力仓库的 `proj.py`
    （本副本就住在它下面）；都没有才降级为占位符（装到别处请显式设 PRODLINE_SOFT）。"""
    env = os.environ.get("PRODLINE_SOFT")
    if env:
        return Path(env)
    for p in Path(__file__).resolve().parents:
        if (p / "proj.py").exists():
            sys.path.insert(0, str(p))
            import proj
            return Path(proj.SOFT)
    return Path(r"<软件根>")


SOFT = _soft_root()

import json
import shutil
import sys
import time
from pathlib import Path

WF_DIR = SOFT / "ComfyUI" / "user" / "default" / "workflows"
NVFP4 = "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors"
INT8 = "qwen3vl_32b_minimax_h3_int8_convrot.safetensors"
STAMP = time.strftime("%Y%m%d-%H%M%S")

H3_WORKFLOWS = ["Qwen3.8+MiniMaxH3.json", "Qwen3.8+MiniMaxH3-GGUF.json"]


def log(*a):
    print(*a, flush=True)


def patch_clip_encoder(path: Path) -> bool:
    d = json.loads(path.read_text(encoding="utf-8"))
    nodes = d.get("nodes")
    if not isinstance(nodes, list):
        log(f"  !! {path.name} 不是 UI 格式，跳过")
        return False

    hit = 0
    for n in nodes:
        if n.get("type") != "CLIPLoader":
            continue
        w = n.get("widgets_values") or []
        if w and isinstance(w[0], str) and "minimax_h3" in w[0]:
            old = w[0]
            w[0] = NVFP4
            n["widgets_values"] = w
            hit += 1
            log(f"  节点 {n.get('id')} {old}  ->  {NVFP4}")
    if not hit:
        log("  !! 未找到 H3 的 CLIPLoader")
        return False

    bak = path.with_suffix(path.suffix + f".bak-{STAMP}")
    shutil.copy2(path, bak)
    path.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    log(f"  已写入 {path.name}（备份 {bak.name}）")
    return True


def next_ids(d):
    ids = [n.get("id", 0) for n in d.get("nodes", [])]
    lk = [l[0] for l in (d.get("links") or []) if l and isinstance(l[0], int)]
    return (max(ids) if ids else 0), (max(lk) if lk else 0)


def make_cleanup_node(nid, ntype, pos, order):
    """构造一个悬空的清理节点（OUTPUT_NODE，无需连线即可执行）。"""
    if ntype == "RAMCleanup":
        widgets = [True, False, True, 3]      # 清文件缓存 / 不清其他进程(避免影响在跑的作业) / 清DLL / 重试3
        title = "🎈RAM-Cleanup"
        outs = []
    else:
        widgets = [True, True]                 # 卸载模型 / 清缓存
        title = "🎈VRAM-Cleanup"
        outs = []
    return {
        "id": nid,
        "type": ntype,
        "pos": list(pos),
        "size": [260, 110],
        "flags": {},
        "order": order,
        "mode": 0,
        "inputs": [],
        "outputs": outs,
        "properties": {"Node name for S&R": ntype},
        "widgets_values": widgets,
        "title": title,
    }


def inject_cleanup(path: Path) -> bool:
    d = json.loads(path.read_text(encoding="utf-8"))
    nodes = d.get("nodes")
    if not isinstance(nodes, list):
        return False
    if any(n.get("type") in ("RAMCleanup", "VRAMCleanup") for n in nodes):
        log("  已含清理节点，跳过注入")
        return True

    maxid, _ = next_ids(d)
    order = max([n.get("order", 0) for n in nodes] or [0]) + 1
    d["nodes"].append(make_cleanup_node(maxid + 1, "VRAMCleanup", (60, 60), order))
    d["nodes"].append(make_cleanup_node(maxid + 2, "RAMCleanup", (60, 220), order + 1))
    d.setdefault("last_node_id", maxid + 2)
    d["last_node_id"] = max(d.get("last_node_id", 0), maxid + 2)

    path.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    log(f"  已注入 🎈VRAM-Cleanup(id={maxid+1}) / 🎈RAM-Cleanup(id={maxid+2})")
    return True


def install_ti2v_template(src: Path) -> bool:
    if not src.exists():
        log(f"  !! 模板源不存在: {src}")
        return False
    d = json.loads(src.read_text(encoding="utf-8"))
    changed = []
    for n in d.get("nodes", []):
        if n.get("type") == "Wan22ImageToVideoLatent":
            w = n.get("widgets_values") or []
            if len(w) >= 3:
                w[0], w[1] = 704, 1280        # 竖屏 9:16（原 1280x704 横屏）
                n["widgets_values"] = w
                changed.append(f"latent {w[0]}x{w[1]}x{w[2]}")
        if n.get("type") == "SaveVideo":
            w = n.get("widgets_values") or []
            if len(w) >= 1:
                w[0] = "video/wan5b_kuaibian"
                n["widgets_values"] = w
        if n.get("type") == "MarkdownNote":
            continue
    out = WF_DIR / "Wan2.2-5B_快编引擎_竖屏.json"
    if out.exists():
        shutil.copy2(out, out.with_suffix(f".json.bak-{STAMP}"))
    out.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    log(f"  已写入 {out.name}  ({', '.join(changed) or '未改动构图'})")
    return True


def main():
    log("=" * 66)
    log("【1】H3 工作流：换 nvfp4 AWQ 文本编码器")
    for name in H3_WORKFLOWS:
        p = WF_DIR / name
        log(f"-> {name}")
        if p.exists():
            patch_clip_encoder(p)
        else:
            log("  不存在，跳过")

    log("=" * 66)
    log("【2】注入 🎈 内存清理节点")
    for name in H3_WORKFLOWS:
        p = WF_DIR / name
        if p.exists():
            log(f"-> {name}")
            inject_cleanup(p)

    log("=" * 66)
    log("【3】安装 Wan2.2-TI2V-5B 快编引擎模板（竖屏）")
    install_ti2v_template(Path(os.environ.get("PRODLINE_PKGS", r"<安装包根>")) / "_ti2v.json")
    log("=" * 66)
    log("完成。")


if __name__ == "__main__":
    main()
