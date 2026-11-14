# -*- coding: utf-8 -*-
"""真实数据复跑：504 条评测集 × 三条件（S1 -> S3 -> S0），顺序执行，支持断点。

与 run_t78ext_3cond.py 口径一致（--sleep 1 --retries 1 --resume，无 time-grounding），
区别：--qi-db 显式指向 akshare 真实行情库。
provider 注记：S1 前 354 条为 aiping DeepSeek-V4.1-Flash-1017（402 余额耗尽前），
其余为 51kik deepseek-v4-flash-ga-260731（2026-11-10 起）。
"""
import os
import subprocess
import sys
from pathlib import Path

BENCH = Path(__file__).resolve().parent
ITEMS = BENCH + r"\data_real\items_v0.jsonl"
CFG = r"C:\Users\52637\Desktop\TokenAPI\providers.local.json"
QI_DB = BENCH + r"\data\qi_data_real.db"

RUNS = [
    ("s1", {"QI_DISABLE_COMPUTED": "1"}, "pred_real_s1.jsonl"),
    ("s3", {}, "pred_real_s3.jsonl"),
    ("s0", {"QI_DISABLE_POINT_QUERY": "1"}, "pred_real_s0.jsonl"),
]

N_ITEMS = sum(1 for l in open(ITEMS, encoding="utf-8") if l.strip())

for tag, env, out in RUNS:
    outp = BENCH + r"\runs_real" + "\\" + out
    Path(outp).parent.mkdir(parents=True, exist_ok=True)
    if Path(outp).exists() and sum(1 for l in open(outp, encoding="utf-8") if l.strip()) >= N_ITEMS:
        print(f"[skip] {tag} 已完成", flush=True)
        continue
    e = os.environ.copy()
    e.update(env)
    print(f"[run ] {tag} env={env}", flush=True)
    r = subprocess.run(
        [
            sys.executable, BENCH + r"\run_main_agent.py",
            "--items", ITEMS, "--llm-config", CFG,
            "--provider", "51kik", "--model", "deepseek-v4-flash-HS",
            "--qi-db", QI_DB,
            "--out", outp, "--sleep", "1", "--retries", "1", "--resume",
        ],
        env=e, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    tail = (r.stdout or "").strip().splitlines()[-1:]
    print(f"[done] {tag} rc={r.returncode} | " + " | ".join(tail), flush=True)
print("ALL DONE")
