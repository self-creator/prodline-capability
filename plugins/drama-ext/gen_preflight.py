#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
gen_preflight.py —— 分镜开始制作前的配置预检（必过门禁，2026-10-09 用户指令）

「分镜开始制作之前一定要验证配置是否正确」——在 gen 烧卡之前把**配置层**的坑拦住：
  A. 模板可用性：两段式 $VAR 模板占位替换后必须能解析成合法工作流 JSON；
     必需变量（PROMPT/REF_IMAGE/WIDTH/HEIGHT/LENGTH/SEED/PREFIX）一个都不能缺。
  B. 双版本约定真实生效（无声母版 + 带音轨版）：
     1. 模板含 VAEDecodeAudio（H3 原生音频确实在生成）
     2. 音频确实接进了视频容器（CreateVideo/VHS_VideoCombine 的 audio 输入指向 VAEDecodeAudio 输出
        ——否则只会出无声母版，带音轨版根本不存在，下游 muxaudio 必炸）
     3. 模板含音频 VAE 加载（VAELoader vae_name 含 audio）
     4. $PREFIX 在位（产物命名可控，断电续传/复用才成立）
  C. 下游约定：--video-suffix 与 --audio-suffix 均非空、且互不相同
     （同名会让 muxaudio 把无声母版当镜音版拼进成片——静默出哑片）

内存最大化的启动参数由 drama.comfyBootCheck（boot 阶段）负责，本脚本不重复检。
退出码：0 全过；1 任一判据不过（fail-closed，不带病烧卡）。
"""
import argparse, json, sys
from pathlib import Path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--template", required=True)
    ap.add_argument("--video-suffix", default="")
    ap.add_argument("--audio-suffix", default="")
    ap.add_argument("--require-vars", default="PROMPT,REF_IMAGE,WIDTH,HEIGHT,LENGTH,SEED,PREFIX")
    ap.add_argument("--out", default="")  # 可选：结果落 JSON
    a = ap.parse_args()

    checks = []  # (name, ok, detail)

    tpl_path = Path(a.template)
    if not tpl_path.is_file():
        checks.append(("模板文件存在", False, a.template))
        _finish(checks, a.out)
        return
    raw = tpl_path.read_text(encoding="utf-8")
    checks.append(("模板文件存在", True, a.template))

    # A. 必需变量在位
    for v in [x for x in a.require_vars.split(",") if x]:
        tok = "$" + v
        checks.append((f"模板含 {tok}", tok in raw, "缺失" if tok not in raw else "在位"))

    # B. 占位替换后可解析（两段式格式完整性）
    wf_text = (raw.replace("$PROMPT", "x").replace("$REF_IMAGE", "x").replace("$PREFIX", "x")
                  .replace("$WIDTH", "1").replace("$HEIGHT", "1").replace("$LENGTH", "1")
                  .replace("$SEED", "1"))
    try:
        wf = json.loads(wf_text)
        checks.append(("模板占位替换后可解析", True, f"{len(wf)} 节点"))
    except Exception as e:
        checks.append(("模板占位替换后可解析", False, str(e)[:160]))
        _finish(checks, a.out)
        return

    nodes = {nid: nd.get("class_type", "") for nid, nd in wf.items()}

    def node_inputs(nid):
        return (wf.get(nid, {}) or {}).get("inputs", {}) or {}

    # B1. 音频解码节点
    audio_dec = [nid for nid, ct in nodes.items() if ct == "VAEDecodeAudio"]
    checks.append(("模板含 VAEDecodeAudio（音频在生成）", bool(audio_dec),
                   "节点 " + ",".join(audio_dec) if audio_dec else "缺失——H3 原生音频未被解码"))

    # B2. 音频接进视频容器（防"只出无声母版"）
    containers = {nid: ct for nid, ct in nodes.items() if ct in ("CreateVideo", "VHS_VideoCombine")}
    wired = False
    detail = "无视频容器节点"
    for nid, ct in containers.items():
        audio_in = node_inputs(nid).get("audio")
        src_ct = nodes.get(str(audio_in[0]) if isinstance(audio_in, list) else "", "")
        if src_ct == "VAEDecodeAudio":
            wired = True
            detail = f"{ct}#{nid}.audio ← VAEDecodeAudio#{audio_in[0]}"
            break
        detail = f"{ct}#{nid}.audio 接线异常: {audio_in}"
    checks.append(("音频已接进视频容器（带音轨版会真实产出）", wired, detail))

    # B3. 音频 VAE 在加载
    audio_vae = [nid for nid, nd in wf.items()
                 if nd.get("class_type") == "VAELoader"
                 and "audio" in str(nd.get("inputs", {}).get("vae_name", "")).lower()]
    checks.append(("模板含音频 VAE 加载", bool(audio_vae),
                   "节点 " + ",".join(audio_vae) if audio_vae else "缺失"))

    # C. 双版本后缀约定
    vs, asf = a.video_suffix, a.audio_suffix
    ok_c = bool(vs) and bool(asf) and vs != asf
    checks.append(("video-suffix/audio-suffix 非空且不同名", ok_c,
                   f"video={vs!r} audio={asf!r}" + ("" if ok_c else "（同名或缺省会让 muxaudio 拼错音轨）")))

    _finish(checks, a.out)


def _finish(checks, out):
    failed = [c for c in checks if not c[1]]
    for name, ok, detail in checks:
        print(f"[{'PASS' if ok else 'FAIL'}] {name} —— {detail}")
    if out:
        try:
            Path(out).parent.mkdir(parents=True, exist_ok=True)
            Path(out).write_text(json.dumps(
                {"ok": not failed, "checks": [{"name": n, "ok": o, "detail": d} for n, o, d in checks]},
                ensure_ascii=False, indent=1), encoding="utf-8")
        except Exception:
            pass
    print("[preflight] 全部通过" if not failed else f"[preflight] {len(failed)} 项不通过")
    sys.exit(0 if not failed else 1)


if __name__ == "__main__":
    main()
