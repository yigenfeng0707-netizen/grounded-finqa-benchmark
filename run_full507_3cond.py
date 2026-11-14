# -*- coding: utf-8 -*-
"""507 条扩展集三条件复跑：S1(点查) -> S3(点查+计算) -> S0(全关)，顺序执行，支持断点。"""
import os
import subprocess
import sys
from pathlib import Path

BENCH = Path(__file__).resolve().parent
ITEMS = BENCH + r"\data\items_v0.jsonl"
CFG = r"C:\Users\52637\Desktop\TokenAPI\providers.local.json"

# (tag, env, out)  —— S2 时间接地不进全量（T9 消融已单独证明），S3=S1+计算
RUNS = [
    ("s1", {"QI_DISABLE_COMPUTED": "1"}, "pred_ds41_full507_s1.jsonl"),
    ("s3", {}, "pred_ds41_full507_s3.jsonl"),
    ("s0", {"QI_DISABLE_POINT_QUERY": "1"}, "pred_ds41_full507_s0.jsonl"),
]

for tag, env, out in RUNS:
    outp = BENCH + r"\runs" + "\\" + out
    if Path(outp).exists() and sum(1 for l in open(outp, encoding="utf-8") if l.strip()) >= 507:
        print(f"[skip] {tag} 已完成", flush=True)
        continue
    e = os.environ.copy()
    e.update(env)
    print(f"[run ] {tag} env={env}", flush=True)
    r = subprocess.run(
        [
            sys.executable, BENCH + r"\run_main_agent.py",
            "--items", ITEMS, "--llm-config", CFG,
            "--provider", "aiping", "--model", "DeepSeek-V4.1-Flash-1017",
            "--out", outp, "--sleep", "1", "--retries", "1", "--resume",
        ],
        env=e, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    tail = (r.stdout or "").strip().splitlines()[-1:]
    print(f"[done] {tag} rc={r.returncode} | " + " | ".join(tail), flush=True)
print("ALL DONE")
