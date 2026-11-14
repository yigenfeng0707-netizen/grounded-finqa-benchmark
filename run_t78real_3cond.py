# -*- coding: utf-8 -*-
"""T7/T8 真实库扩展条目（34 条）三条件复跑：S1 -> S3 -> S0，顺序执行，支持断点。

provider 口径（2026-11-11 起）：minekuai deepseek-v4.1-flash-1017 —— 与主实验（aiping 同模型）完全同口径！
（51kik 余额 402 / aiping 余额 402 均耗尽；venus/intern-ai 为跨模型备选未采用。
 首次跑批被 51kik 402 兜底模板污染，备份 pred_real_t78ext_s{0,1,3}.jsonl.bak402 后清洗。
 minekuai 首请求可能 60s 冷启动超时，run_main_agent 的重试机制会自动补。）
"""
import os
import subprocess
import sys
from pathlib import Path

BENCH = Path(__file__).resolve().parent
ITEMS = BENCH + r"\data_real\items_v0_t78ext_real.jsonl"
CFG = r"C:\Users\52637\Desktop\TokenAPI\providers.local.json"

RUNS = [
    ("s1", {"QI_DISABLE_COMPUTED": "1"}, "pred_real_t78ext_s1.jsonl"),
    ("s3", {}, "pred_real_t78ext_s3.jsonl"),
    ("s0", {"QI_DISABLE_POINT_QUERY": "1"}, "pred_real_t78ext_s0.jsonl"),
]

for tag, env, out in RUNS:
    outp = BENCH + r"\runs_real" + "\\" + out
    if Path(outp).exists() and sum(1 for l in open(outp, encoding="utf-8") if l.strip()) >= 34:
        print(f"[skip] {tag} 已完成", flush=True)
        continue
    e = os.environ.copy()
    e.update(env)
    print(f"[run ] {tag} env={env}", flush=True)
    r = subprocess.run(
        [
            sys.executable, BENCH + r"\run_main_agent.py",
            "--items", ITEMS, "--llm-config", CFG,
            "--provider", "minekuai", "--model", "deepseek-v4.1-flash-1017",
            "--out", outp, "--sleep", "3", "--retries", "1", "--resume",
        ],
        env=e, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    tail = (r.stdout or "").strip().splitlines()[-1:]
    print(f"[done] {tag} rc={r.returncode} | " + " | ".join(tail), flush=True)
print("ALL DONE")
