# -*- coding: utf-8 -*-
"""评测集校验器：结构校验 + 金标准回算校验。

用法:
    python validate_dataset.py --items data/items_v0.jsonl [--schema schema.json] [--db <qi_data.db>]
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

VALID_CATEGORIES = {
    "T1_point_value", "T2_range_stat", "T3_cross_compare", "T4_screening",
    "T5_multi_hop", "T6_backtest_metric", "T7_out_of_scope", "T8_ambiguity",
    "T9_time_boundary", "T10_financial",
}
REQUIRED_FIELDS = [
    "id", "category", "question", "gold", "required_citations",
    "expected_refusal", "hops", "difficulty", "scoring", "data_cutoff",
]


def structural_check(items: list[dict]) -> list[str]:
    errors = []
    seen = set()
    for i, it in enumerate(items):
        tag = it.get("id", f"#{i}")
        for f in REQUIRED_FIELDS:
            if f not in it:
                errors.append(f"{tag}: 缺少字段 {f}")
        if it.get("id") in seen:
            errors.append(f"{tag}: id 重复")
        seen.add(it.get("id"))
        if it.get("category") not in VALID_CATEGORIES:
            errors.append(f"{tag}: 未知类别 {it.get('category')}")
        gold = it.get("gold") or {}
        if gold.get("type") == "number":
            if not isinstance(gold.get("value"), (int, float)):
                errors.append(f"{tag}: number 型 gold.value 非数值")
            if not gold.get("tolerance"):
                errors.append(f"{tag}: number 型缺少 tolerance")
            if gold.get("unit") not in {"CNY", "percent", "count", "ratio", "none"}:
                errors.append(f"{tag}: 未知单位 {gold.get('unit')}")
        elif gold.get("type") == "list":
            if not isinstance(gold.get("value"), list) or not gold["value"]:
                errors.append(f"{tag}: list 型 gold.value 应为非空数组")
        elif gold.get("type") == "text":
            if not isinstance(gold.get("value"), str):
                errors.append(f"{tag}: text 型 gold.value 应为字符串")
        else:
            errors.append(f"{tag}: 未知 gold.type {gold.get('type')}")
        if it.get("expected_refusal") and it.get("scoring") != "auto":
            errors.append(f"{tag}: 应拒答类题目应为 auto 评分")
        if len(it.get("question", "")) < 6:
            errors.append(f"{tag}: 问题过短")
        if it.get("hops", 1) < 1:
            errors.append(f"{tag}: hops 应 >= 1")
    return errors


def verify_gold_against_db(items: list[dict], db_path: Path) -> list[str]:
    """对 gold_query 可执行的条目回算金标准，确保数字没有手填。"""
    errors = []
    con = sqlite3.connect(str(db_path))
    cur = con.cursor()
    for it in items:
        q = it.get("gold_query", "")
        if not q.upper().startswith("SELECT"):
            continue
        try:
            rows = cur.execute(q).fetchall()
        except Exception as e:
            errors.append(f"{it['id']}: gold_query 执行失败 {e}")
            continue
        gold = it["gold"]
        if gold["type"] == "number":
            if not rows:
                errors.append(f"{it['id']}: gold_query 返回空")
                continue
            db_val = float(rows[0][0])
            tol = 0.01 if gold["unit"] == "CNY" else 0.5
            if abs(db_val - float(gold["value"])) > max(tol, abs(db_val) * 0.01):
                errors.append(
                    f"{it['id']}: 金标准 {gold['value']} 与库内 {db_val:.4f} 不一致"
                )
        elif gold["type"] == "list":
            db_codes = sorted(str(r[0]) for r in rows)
            if db_codes != sorted(gold["value"]):
                errors.append(f"{it['id']}: 集合金标准与库内查询结果不一致")
    con.close()
    return errors


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--items", default="data/items_v0.jsonl")
    ap.add_argument("--db", default=None, help="提供则回算金标准")
    args = ap.parse_args()

    path = Path(args.items)
    items = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    errors = structural_check(items)
    if args.db:
        errors += verify_gold_against_db(items, Path(args.db))

    dist: dict[str, int] = {}
    for it in items:
        dist[it["category"]] = dist.get(it["category"], 0) + 1

    print(f"条目数: {len(items)}")
    for c in sorted(dist):
        print(f"  {c:<22} {dist[c]}")
    print(f"校验错误: {len(errors)}")
    for e in errors[:30]:
        print("  -", e)
    raise SystemExit(1 if errors else 0)


if __name__ == "__main__":
    main()
