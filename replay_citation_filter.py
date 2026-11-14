# -*- coding: utf-8 -*-
"""引用相关性过滤器重放：把系统侧 citation_filter 应用到已录制的预测上。

说明：过滤器是系统的一部分（ai/citation_filter.py，编排器合成阶段调用）。
本脚本把同一确定性函数重放在已录制的 S0/S1/S3 输出上，答案文本与 trace 完全
不变，只收缩引用集合 —— 避免 3×507 重跑引入的 LLM 非确定性，保证前后对比
中 NA/F1/RC/HR 逐条一致，CP 的变化可完全归因于过滤器。

用法:
    python replay_citation_filter.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

BENCH = Path(__file__).resolve().parent
sys.path.insert(0, str(BENCH))

from qi_components.citation_filter import filter_citations  # noqa: E402

RUNS = [
    ("pred_ds41_full507_s1.jsonl", "pred_ds41_full507_s1_cpf.jsonl"),
    ("pred_ds41_full507_s3.jsonl", "pred_ds41_full507_s3_cpf.jsonl"),
    ("pred_ds41_full507_s0.jsonl", "pred_ds41_full507_s0_cpf.jsonl"),
]

items_path = BENCH / "data" / "items_v0.jsonl"
items = {json.loads(l)["id"]: json.loads(l)
         for l in items_path.read_text(encoding="utf-8").splitlines() if l.strip()}

for src, dst in RUNS:
    src_p, dst_p = BENCH / "runs" / src, BENCH / "runs" / dst
    n_before = n_after = 0
    with dst_p.open("w", encoding="utf-8") as f:
        for line in src_p.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            pred = json.loads(line)
            item = items.get(pred["id"])
            q = item["question"] if item else ""
            cites = pred.get("citations") or []
            n_before += len(cites)
            pred["citations"] = filter_citations(q, cites)
            n_after += len(pred["citations"])
            f.write(json.dumps(pred, ensure_ascii=False) + "\n")
    print(f"{src}: citations {n_before} -> {n_after} -> {dst}")
print("REPLAY DONE")
