# -*- coding: utf-8 -*-
"""探查 E1 全部素材的真实时长/帧数/分辨率，为装配提供依据。"""
import subprocess, json, glob, os

FFP = r"D:\soft\MinimaxH3-ONNX\.h3-workbench\bin\ffprobe.exe"
BASE = r"<PROJECTS>\<PROJECT>\成片\E1"


def probe(path):
    cmd = [FFP, "-v", "error", "-select_streams", "v:0",
           "-show_entries",
           "stream=codec_name,width,height,r_frame_rate,avg_frame_rate,nb_frames,duration",
           "-show_entries", "format=duration,nb_streams",
           "-of", "json", path]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8").stdout
        d = json.loads(out)
    except Exception as e:
        return {"file": os.path.basename(path), "err": str(e)}
    st = (d.get("streams") or [{}])[0]
    fm = d.get("format") or {}
    return {
        "file": os.path.basename(path),
        "codec": st.get("codec_name"),
        "wh": f'{st.get("width")}x{st.get("height")}',
        "fps": st.get("avg_frame_rate") or st.get("r_frame_rate"),
        "nb": st.get("nb_frames"),
        "s_dur": st.get("duration"),
        "f_dur": fm.get("duration"),
        "nb_streams": fm.get("nb_streams"),
    }


def count_frames(path):
    """真正数一遍帧数（容器时长不可信时用）。"""
    cmd = [FFP, "-v", "error", "-select_streams", "v:0", "-count_frames",
           "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0", path]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
    return (r.stdout or "").strip()


print("=" * 78)
print("A. 红果规格版（交付版）")
print("=" * 78)
for n in ["1-3", "1-4B", "1-5a-ref", "1-6a", "1-7a", "1-7b", "1-5a"]:
    p = os.path.join(BASE, f"{n}_红果规格.mp4")
    if os.path.exists(p):
        info = probe(p)
        info["真帧数"] = count_frames(p)
        print(json.dumps(info, ensure_ascii=False))

print()
print("=" * 78)
print("B. clean 去原声版")
print("=" * 78)
for p in sorted(glob.glob(os.path.join(BASE, "clean", "*.mp4"))):
    info = probe(p)
    info["真帧数"] = count_frames(p)
    print(json.dumps(info, ensure_ascii=False))

print()
print("=" * 78)
print("C. raw 生成原片")
print("=" * 78)
for p in sorted(glob.glob(os.path.join(BASE, "*_raw.mp4"))):
    info = probe(p)
    info["真帧数"] = count_frames(p)
    print(json.dumps(info, ensure_ascii=False))

print()
print("=" * 78)
print("D. 静帧 PNG")
print("=" * 78)
for p in sorted(glob.glob(os.path.join(BASE, "*_静帧.png"))):
    print(json.dumps(probe(p), ensure_ascii=False))
