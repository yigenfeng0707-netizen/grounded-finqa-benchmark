# -*- coding: utf-8 -*-
"""T10 财务题型 S3 回归评测：60 条 × LongCat，接地全开（S3 口径）。

区别于 run_real_3cond.py（541 存量口径）：
  - items = data_real/items_t10.jsonl（60 条财务题）
  - provider = longcat（51kik 已 402 死亡，2026-11-21 起）
  - qi-db 显式指向评测库（financials 已同步）
输出：runs_real/pred_t10_s3.jsonl
"""
import os
import subprocess
import sys
from pathlib import Path

BENCH = Path(__file__).resolve().parent
ITEMS = BENCH / "data_real" / "items_t10.jsonl"
CFG = Path(r"C:\Users\52637\Desktop\TokenAPI\providers.local.json")
QI_DB = BENCH / "data" / "qi_data_real.db"
OUT = BENCH / "runs_real" / "pred_t10_s3.jsonl"
APP_DIR = BENCH.parent / "quantinsight-deploy" / "streamlit_app"

N_ITEMS = sum(1 for l in open(ITEMS, encoding="utf-8") if l.strip())
Path(OUT).parent.mkdir(parents=True, exist_ok=True)

done = 0
if OUT.exists():
    done = sum(1 for l in open(OUT, encoding="utf-8") if l.strip())
if done >= N_ITEMS:
    print(f"[skip] {OUT.name} 已完成 {done}/{N_ITEMS}")
else:
    print(f"[run ] T10 S3：{N_ITEMS} 条（断点续跑 {done}）", flush=True)
    r = subprocess.run(
        [
            sys.executable, str(BENCH / "run_main_agent.py"),
            "--app-dir", str(APP_DIR),
            "--items", str(ITEMS), "--llm-config", str(CFG),
            "--provider", "longcat", "--model", "LongCat-2.5",
            "--qi-db", str(QI_DB),
            "--out", str(OUT), "--sleep", "1", "--retries", "1", "--resume",
        ],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    tail = (r.stdout or "").strip().splitlines()[-1:]
    print(f"[done] rc={r.returncode} | " + " | ".join(tail), flush=True)
    if r.returncode != 0:
        print((r.stderr or "")[-1500:])
print("ALL DONE")
