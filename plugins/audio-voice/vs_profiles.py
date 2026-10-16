# -*- coding: utf-8 -*-
"""
VoiceStudio（CosyVoice 3）零样本克隆音色建档
================================================

把项目侧 GSV 音色表（{角色:{ref_audio,prompt_text}}）里的每个角色，
经 VoiceStudio OpenAI 兼容接口 POST /profiles(kind=clone) 建立克隆音色，
产出 voicestudio 引擎的音色表（{engines:{voicestudio:{cast:{角色:{profile_id,...}}}}}）。

⭐ 进程隔离走 API：只调 HTTP，不 import / 不链接 VoiceStudio 源码 ——
   AGPL 合规边界（应用本体 AGPL-3.0，触发传染条件是「修改 + 网络提供服务」，
   本脚本只是它的一个普通 HTTP 客户端，与本仓库无代码级耦合）。

与 GSV 定角链（make_seed_voice.py / audition_cast.py / cast_roles.py）并列：
  那些脚本造的是「参考音 + prompt_text」零样本克隆料；本脚本把同一批参考音
  在 VoiceStudio 侧登记为克隆音色（profile_id），供 synth_rigid.py 走
  engine=voicestudio 时按 profile_id 合成（OpenAI 兼容 /v1/audio/speech）。

用法：
  python vs_profiles.py --voice-map <gsv_cast.json> --out <vs_cast.json> \
      [--api-url http://127.0.0.1:3900] [--kind clone] [--force]

幂等：--out 已存在且某角色已有 profile_id 时跳过重建（重跑不重复建克隆档）。
      克隆档一旦建好，除非 --force，否则永远复用（profile_id 是稳定句柄）。

输入 voice-map 兼容两形态（与 synth_rigid.py / VoicePlugin.loadVoiceMap 一致）：
  ① 扁平  {角色:{ref_audio,prompt_text,speed_factor?}}
  ② 嵌套  {engines:{gpt-sovits:{cast:{角色:{...}}}}}
输出固定为嵌套 {engines:{voicestudio:{cast:{角色:{profile_id,ref_audio,prompt_text,speed_factor?}}}}}。
"""

# --- 路径真相源（由 tools/decouple_paths.py 注入；单一真相源 = <能力仓库根>/proj.py）---
def _proj_mod():
    import sys as _s
    from pathlib import Path as _P
    for _p in _P(__file__).resolve().parents:
        if (_p / "proj.py").exists():
            if str(_p) not in _s.path:
                _s.path.insert(0, str(_p))
            import proj
            return proj
    return None
# --- 注入结束 ---

import argparse
import json
import os
import sys
import time
from pathlib import Path


def _post_json(api_url, path, data):
    try:
        import requests
        return requests.post(api_url + path, json=data,
                             proxies={"http": None, "https": None}, timeout=60)
    except ImportError:
        raise RuntimeError("本脚本需要 requests（multipart 上传），请先安装或用带 requests 的解释器")


def _post_profile(api_url, who, ref_audio, prompt_text, kind):
    """POST /profiles(kind=clone) 建立克隆音色，返回 (profile_id, resp_json)。"""
    import requests
    name = os.path.basename(ref_audio)
    with open(ref_audio, "rb") as fh:
        files = {"ref_audio": (name, fh, "audio/wav")}
        data = {"name": who, "ref_text": prompt_text or "",
                "kind": kind, "language": "zh"}
        r = requests.post(api_url + "/profiles", files=files, data=data,
                          proxies={"http": None, "https": None}, timeout=600)
    if r.status_code != 200:
        raise RuntimeError("POST /profiles 返回 HTTP %s: %s" % (r.status_code, r.text[:300]))
    try:
        body = r.json()
    except Exception:
        raise RuntimeError("POST /profiles 返回非 JSON: %s" % r.text[:300])
    pid = body.get("id")
    if not pid:
        raise RuntimeError("POST /profiles 响应缺 id: %s" % json.dumps(body, ensure_ascii=False)[:300])
    return pid, body


def _flat_cast(vmap):
    """把输入音色表归一成扁平 {who:{...}}。"""
    if isinstance(vmap, dict) and "engines" in vmap:
        eng = vmap["engines"]
        # 优先 gpt-sovits，其次任意含 cast 的引擎（gsv 是参考音来源）
        for key in ("gpt-sovits", "gpt_sovits"):
            g = eng.get(key)
            if isinstance(g, dict) and isinstance(g.get("cast"), dict):
                return g["cast"]
        for g in eng.values():
            if isinstance(g, dict) and isinstance(g.get("cast"), dict):
                return g["cast"]
    return vmap


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--voice-map", required=True, dest="voice_map",
                    help="GSV 音色表 JSON（{角色:{ref_audio,prompt_text}} 或 engines 嵌套）")
    ap.add_argument("--out", required=True, help="voicestudio 音色表落点（engines.voicestudio.cast）")
    ap.add_argument("--api-url", default="http://127.0.0.1:3900", dest="api_url",
                    help="VoiceStudio backend base（默认 http://127.0.0.1:3900）")
    ap.add_argument("--kind", default="clone", help="profile 类型（clone=零样本克隆，默认）")
    ap.add_argument("--force", action="store_true", help="无视已有 profile_id，全部重建")
    args = ap.parse_args()

    api_url = args.api_url.rstrip("/")

    vmap = json.loads(Path(args.voice_map).read_text(encoding="utf-8"))
    cast = _flat_cast(vmap)
    if not cast:
        print("   ✗ 音色表为空，无法建档"); return 2

    # 幂等：读已有 --out 里已登记的 profile_id（重跑不重复烧卡）
    existing = {}
    out_path = Path(args.out)
    if out_path.exists() and not args.force:
        try:
            prev = json.loads(out_path.read_text(encoding="utf-8"))
            pc = _flat_cast(prev)
            for who, e in pc.items():
                if isinstance(e, dict) and e.get("profile_id"):
                    existing[who] = e.get("profile_id")
        except Exception:
            existing = {}

    out_cast = {}
    created = 0
    reused = 0
    errors = []
    for who, ent in cast.items():
        if not isinstance(ent, dict):
            errors.append("角色 %s 条目不是对象" % who); continue
        ref_audio = ent.get("ref_audio") or ent.get("ref_audio_path")
        prompt_text = ent.get("prompt_text") or ent.get("ref_text") or ""
        if not ref_audio or not os.path.isfile(ref_audio):
            errors.append("角色 %s 参考音不存在: %s" % (who, ref_audio)); continue

        pid = existing.get(who)
        if pid:
            reused += 1
        else:
            try:
                pid, _ = _post_profile(api_url, who, ref_audio, prompt_text, args.kind)
                created += 1
                time.sleep(0.5)
            except Exception as e:
                errors.append("角色 %s 克隆建档失败: %s" % (who, e)); continue

        rec = {"profile_id": pid, "ref_audio": ref_audio, "prompt_text": prompt_text}
        if ent.get("speed_factor") is not None:
            rec["speed_factor"] = float(ent["speed_factor"])
        out_cast[who] = rec

    if not out_cast:
        print("   ✗ 无任何角色建档成功"); return 2

    result = {"engines": {"voicestudio": {"cast": out_cast}}}
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    print("角色建档: %d 新建, %d 复用, %d 失败" % (created, reused, len(errors)))
    for e in errors:
        print("   !! " + e)
    print("voicestudio 音色表已写: %s" % args.out)

    # 机读摘要：Java 侧读它记账（建档失败=硬伤，必须由 action FAIL）
    print("[vs_profiles] SUMMARY " + json.dumps(
        {"total": len(out_cast), "created": created, "reused": reused,
         "failed": len(errors)}, ensure_ascii=False), flush=True)
    return 0 if not errors else 2


if __name__ == "__main__":
    sys.exit(main())
