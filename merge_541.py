# -*- coding: utf-8 -*-
"""合并 507（引用过滤重放）+ 34（T7/T8 扩展，原生开启过滤）-> 541 条终评文件。

产物:
    data/items_v0_541.jsonl
    runs/pred_ds41_full541_s{0,1,3}.jsonl
"""
from __future__ import annotations

import json
from pathlib import Path

BENCH = Path(__file__).resolve().parent

PAIRS = {
    "s1": ("pred_ds41_full507_s1_cpf.jsonl", "pred_ds41_t78ext_s1.jsonl"),
    "s3": ("pred_ds41_full507_s3_cpf.jsonl", "pred_ds41_t78ext_s3.jsonl"),
    "s0": ("pred_ds41_full507_s0_cpf.jsonl", "pred_ds41_t78ext_s0.jsonl"),
}

# 合并 items
items_out = BENCH / "data" / "items_v0_541.jsonl"
seen = set()
with items_out.open("w", encoding="utf-8") as f:
    for name in ("items_v0.jsonl", "items_v0_t78ext.jsonl"):
        for line in (BENCH / "data" / name).read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            it = json.loads(line)
            if it["id"] in seen:
                raise SystemExit(f"重复 id: {it['id']}")
            seen.add(it["id"])
            f.write(json.dumps(it, ensure_ascii=False) + "\n")
print(f"items -> {items_out} ({len(seen)} 条)")

# 合并 preds
for tag, (f507, fext) in PAIRS.items():
    out = BENCH / "runs" / f"pred_ds41_full541_{tag}.jsonl"
    n = 0
    with out.open("w", encoding="utf-8") as f:
        for name in (f507, fext):
            p = BENCH / "runs" / name
            if not p.exists():
                print(f"[warn] 缺 {p}")
                continue
            for line in p.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    f.write(line + "\n")
                    n += 1
    print(f"{tag}: {n} 条 -> {out}")
print("MERGE DONE")
