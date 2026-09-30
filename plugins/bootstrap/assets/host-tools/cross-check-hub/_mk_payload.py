# 生成"第 1 集剧本 · 三角色复检"的 payload
# 关键：prompt 开头必须锁范围（防漂移条款①）
import json
import pathlib

SRC = pathlib.Path(r"<PROJECTS>/<PROJECT>/编剧/分集剧本/第01集_再吃一碗就旺了_完整剧本.md")
OUT = pathlib.Path(r"<CODE>/cross-check-hub/e1_ep01_script_payload.json")

script = SRC.read_text(encoding="utf-8")

scope = """【复检范围·必读（违反则本次复检无效）】
本次仅评：第 1 集**剧本本身**（竖屏 AI 短剧，皮克斯风 3D 卡通渲染，全剧 60 集，每集约 86 秒）。
- 受众视角：留存与划走点、一眼看懂程度、钩子有效性
- 创作者视角：结构 / 节奏 / 人设 / 台词 / 画风统一 / AI 制作可行性
- 平台合规视角：仅评**剧本内容层面的**法规红线（版权来源、题材红线、价值观取向），
  以及"计划采用的 AI 制作方式"本身有无平台禁令

明确**不评**（尚未到那一步，评了也没用）：
- 成片技术参数（1080×1920 / ≥25fps / ≥5500kbps / AI 标识帧）——片子还没出
- 配音、BGM、字幕的具体质量与听感
- 成本、工期、GPU 排期、算力
- 商业变现、投流分发、账号运营策略
若你认为上述某项才是关键，只在回复末尾用**一行**备注，不得据此否定本次结论。

【当前进度】剧本已定稿（与本 payload 一致，不再改动）；第 1 集正在出片，20 段中已完成 5 段。

=== 第 1 集剧本全文 ===
"""

payload = {
    "title": "E1《<PROJECT>》第 1 集剧本 · 三角色复检",
    "prompt": scope + script,
}
OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
print("剧本字符数:", len(script))
print("payload 字节:", OUT.stat().st_size)
print("上限:", 64 * 1024)
