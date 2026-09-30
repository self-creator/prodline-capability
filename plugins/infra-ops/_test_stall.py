"""停滞判据改进回归测试（纯 CPU，不占 GPU）。

Verifies：阶段指纹能区分「真停滞」与「进度条冻住但任务在推进」。
样本取自 2026-09-30 的 1-7a 事故原始日志。
"""
import importlib.util
import sys
from pathlib import Path

RUNQ = Path(__file__).resolve().parent.parent / "queue-runner" / "run_queue.py"
spec = importlib.util.spec_from_file_location("run_queue_t", RUNQ)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

fp = m._phase_fingerprint

# ---- 事故真实样本（queue.log 逐行摘录）----
ACCIDENT = [
    "Ref2VA: main_block_04_attention_qkv",
    "Ref2VA: main_block_09_attention_qkv",
    "Ref2VA: main_block_14_attention_qkv",
    "Ref2VA: main_block_26_attention_output",
    "Ref2VA: main_block_35_attention_output",
]
# ---- 正常推进样本（1-4A 当前正在跑，progress 在涨）----
NORMAL = [
    "Ref2VA: main_block_00_attention_qkv",
    "Ref2VA: main_block_02_attention_qkv",
    "Ref2VA: main_block_03_attention_qkv",
]
# ---- 「同阶段不同动态数字」：必须指纹相同（否则停滞检测完全失效）----
SAME_PHASE = [
    "仍在运行 · Ref2VA / main_block_27_mlp · 已耗时 2874 秒 · GPU 100% · CPU 105%",
    "仍在运行 · Ref2VA / main_block_27_mlp · 已耗时 2904 秒 · GPU 0% · CPU 108%",
    "仍在运行 · Ref2VA / main_block_27_mlp · 已耗时 2934 秒 · GPU 100% · CPU 112%",
]

fails = []

# 1) 事故样本：指纹必须**各不相同** → 判为「在推进」，不会被掐死
fps = [fp(s) for s in ACCIDENT]
if len(set(fps)) != len(fps):
    fails.append(f"事故样本指纹重复（应各不相同）: {fps}")
else:
    print("✓ 1-7a 事故样本：5 个 block 指纹各不相同 → 判为推进（不再误杀）")
    for s, f in zip(ACCIDENT, fps):
        print(f"    {s:45s} → {f}")

# 2) 正常样本同样各不相同
fps2 = [fp(s) for s in NORMAL]
if len(set(fps2)) != len(fps2):
    fails.append(f"正常样本指纹重复: {fps2}")
else:
    print(f"✓ 正常推进样本：指纹互不相同（{len(fps2)} 个）")

# 3) 同阶段 + 动态数字变化 → 指纹必须**相同**（关键回归点）
fps3 = set(fp(s) for s in SAME_PHASE)
if len(fps3) != 1:
    fails.append(f"同阶段指纹不一致（动态数字未剥离）: {fps3}")
else:
    print(f"✓ 同阶段·不同耗时/GPU：指纹一致 → {fps3.pop()!r} (停滞检测仍然有效)")

# 4) 空 message / 未知格式 → 返回 ''（安全退化）
for bad in ["", None, "正在加载模型…", "   "]:
    r = fp(bad)
    if r != "":
        fails.append(f"未知格式应返回 ''，实际 {r!r}（输入 {bad!r}）")
print("✓ 未知/空 message：返回 ''（安全退化为只按 progress 判定）")

# 5) Video VAE / refiner / Segment 阶段也能识别
EXTRA = [
    ("Video VAE: Persistent transformer block", "vae"),
    ("Ref2VA: main_token_refiner_block_00_attention", "refiner"),
    ("Segment 1/6, sampling step 4/4", "segment"),
]
for s, tag in EXTRA:
    if not fp(s):
        fails.append(f"{tag} 阶段指纹提取失败: {s}")
    else:
        print(f"✓ {tag:8s} → {fp(s)}")

print()
if fails:
    print("✗ 未通过：")
    for f in fails:
        print("   -", f)
    sys.exit(1)
print("全部通过。")
