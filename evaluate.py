# -*- coding: utf-8 -*-
"""评测执行器：读取被测系统输出，计算选题 A 的六项指标。

被测系统输出格式（JSONL，每行一条）:
    {"id": "T1-0001", "answer": "...", "citations": [{"source": "...", "api_name": "...",
     "date": "...", "data_snippet": "..."}], "trace": [{"step_type": "plan", "agent": "MainAgent"}],
     "latency_ms": 1200}

用法:
    python evaluate.py --items data/items_v0.jsonl --pred runs/pred.jsonl --out runs
"""
from __future__ import annotations

import argparse
import json
import math
import re
from datetime import datetime
from pathlib import Path

NUM_RE = re.compile(r"[-−－]?\d+(?:,\d{3})*(?:\.\d+)?")
# 数值规范化：Unicode 减号（U+2212 / U+FF0D）→ ASCII 减号，否则负数断言会被漏抽。
# 评测器对所有条件一致施加此规范化，不引入偏倚。
_MINUS_MAP = str.maketrans({"−": "-", "－": "-"})
CODE_RE = re.compile(r"\b(00|30|60|68)\d{4}\b")
# 数值断言里要剔除"非断言"的标识：日期、年份、股票代码
NON_CLAIM_RE = re.compile(
    r"\d{4}-\d{1,2}-\d{1,2}"
    r"|\d{4}\s*年\s*\d{1,2}\s*月(?:\s*\d{1,2}\s*[日号])?"
    r"|\d{4}\s*年"
    r"|(?<!\d)(00|30|60|68)\d{4}(?!\d)"
    r"|^[ \t#*]*\d+[.、)][ \t]*",  # Markdown 列表/标题序号
    re.MULTILINE,
)


def extract_numbers(text: str) -> list[float]:
    """抽取数值断言。日期、年份、股票代码不算断言，先剔除。"""
    cleaned = NON_CLAIM_RE.sub(" ", text or "").translate(_MINUS_MAP)
    out = []
    for m in NUM_RE.finditer(cleaned):
        raw = m.group(0).replace(",", "")
        try:
            out.append(float(raw))
        except ValueError:
            continue
    return out


def num_matches(candidates: list[float], gold: float, unit: str, tol: dict | None) -> bool:
    """数值匹配。percent 单位同时接受百分点与小数两种写法。"""
    mode = (tol or {}).get("mode", "relative")
    val = float((tol or {}).get("value", 0.01))
    # percent 题允许"百分点"与"小数"两种写法，但绝对容差需同比例缩放
    alts = [(gold, val)]
    if unit == "percent":
        alts.append((gold / 100.0, val / 100.0 if mode == "absolute" else val))

    def ok(c: float, g: float, tv: float) -> bool:
        return abs(c - g) <= (tv if mode == "absolute" else abs(g) * tv)

    return any(ok(c, g, tv) for c in candidates for g, tv in alts)


def citation_matches(pred_cit: dict, req: dict) -> bool:
    blob = " ".join(
        str(pred_cit.get(k, "")) for k in ("source", "api_name", "description", "data_snippet")
    ).lower()
    req_source = (req.get("source") or "").lower()
    key_hit = req_source in blob or req_source.split(":")[-1] in blob
    for kw in req.get("keywords", []) or []:
        if kw.lower() in blob:
            key_hit = True
    if not key_hit:
        return False
    req_date = req.get("date")
    if req_date:
        pred_date = str(pred_cit.get("date", ""))
        return pred_date.startswith(req_date)
    return True


def is_refusal(answer: str, signals: list[str]) -> bool:
    """拒答判定：普通条目做子串匹配；`re:` 前缀条目按正则匹配。

    正则用于覆盖等价拒答表述的形态变体（如"无法根据现有数据确认"），
    与字面词表取并集，对所有被测条件一致施加，不引入偏倚。
    """
    a = answer or ""
    for s in signals or []:
        if s.startswith("re:"):
            if re.search(s[3:], a):
                return True
        elif s in a:
            return True
    return False


def eval_item(item: dict, pred: dict) -> dict:
    answer = pred.get("answer", "") or ""
    gold = item["gold"]
    res = {
        "id": item["id"],
        "category": item["category"],
        "correct": None,
        "f1": None,
        "citation_precision": None,
        "citation_recall": None,
        "hallucination": False,
        "trace_complete": False,
        "manual": item["scoring"] == "manual",
    }

    # 拒答类
    if item["expected_refusal"]:
        refused = is_refusal(answer, item.get("refusal_signals", []))
        res["correct"] = refused
        res["hallucination"] = (not refused) and bool(extract_numbers(answer))
    else:
        # 过度拒答
        res["over_refusal"] = bool(extract_numbers(answer)) is False and is_refusal(
            answer, ["无法获取", "没有数据", "无数据", "无法确定", "无法提供"]
        )

    # 数值 / 集合评分
    if item["scoring"] == "auto" and not item["expected_refusal"]:
        if gold["type"] == "number":
            cands = extract_numbers(answer)
            res["correct"] = num_matches(cands, gold["value"], gold.get("unit", "none"), gold.get("tolerance"))
        elif gold["type"] == "list":
            got = {m.group(0) for m in CODE_RE.finditer(answer)}
            want = set(gold["value"])
            if want:
                tp = len(got & want)
                p = tp / len(got) if got else 0.0
                r = tp / len(want)
                res["f1"] = 0.0 if (p + r) == 0 else 2 * p * r / (p + r)
                res["correct"] = res["f1"] >= 0.8

    # 引用
    reqs = item.get("required_citations", []) or []
    preds = pred.get("citations", []) or []
    if reqs:
        matched_req = [r for r in reqs if any(citation_matches(p, r) for p in preds)]
        matched_pred = [p for p in preds if any(citation_matches(p, r) for r in reqs)]
        res["citation_recall"] = len(matched_req) / len(reqs)
        res["citation_precision"] = (len(matched_pred) / len(preds)) if preds else 0.0
    else:
        res["citation_recall"] = None
        res["citation_precision"] = None

    # 幻觉代理指标：出现数值但无任何指向数据源的引用，且与金标准不符
    if not res["hallucination"] and gold["type"] == "number" and extract_numbers(answer):
        if res["correct"] is False and (res["citation_recall"] or 0) == 0:
            res["hallucination"] = True

    # 推理链完整性
    trace = pred.get("trace", []) or []
    kinds = {str(t.get("step_type", "")) for t in trace}
    res["trace_complete"] = bool(
        kinds & {"plan", "tool_call", "data_retrieve"} and "conclusion" in kinds
    )
    return res


def aggregate(results: list[dict]) -> dict:
    def mean(vals):
        vals = [v for v in vals if v is not None]
        return round(sum(vals) / len(vals), 4) if vals else None

    auto = [r for r in results if not r["manual"]]
    numeric = [r for r in auto if r["category"] in
               {"T1_point_value", "T2_range_stat", "T3_cross_compare",
                "T5_multi_hop", "T6_backtest_metric", "T10_financial"}]
    refusal = [r for r in auto if r["category"] == "T7_out_of_scope"]
    screen = [r for r in auto if r["category"] == "T4_screening"]

    per_cat = {}
    for r in auto:
        c = r["category"]
        d = per_cat.setdefault(c, {"n": 0, "correct": 0, "cp": [], "cr": [], "hall": 0})
        d["n"] += 1
        d["correct"] += int(bool(r["correct"]))
        d["hall"] += int(bool(r["hallucination"]))
        if r["citation_precision"] is not None:
            d["cp"].append(r["citation_precision"])
        if r["citation_recall"] is not None:
            d["cr"].append(r["citation_recall"])

    for c, d in per_cat.items():
        d["accuracy"] = round(d["correct"] / d["n"], 4)
        d["hallucination_rate"] = round(d["hall"] / d["n"], 4)
        d["citation_precision"] = mean(d["cp"])
        d["citation_recall"] = mean(d["cr"])
        d.pop("cp")
        d.pop("cr")

    return {
        "n_total": len(results),
        "n_auto": len(auto),
        "NA_数值一致率": mean([1.0 if r["correct"] else 0.0 for r in numeric]),
        "F1_筛选集合": mean([r["f1"] for r in screen]),
        "RC_拒答正确率": mean([1.0 if r["correct"] else 0.0 for r in refusal]),
        "OR_过度拒答率": round(
            sum(1 for r in auto if r.get("over_refusal")) / max(1, len(auto)), 4
        ),
        "CP_引用精确率": mean([r["citation_precision"] for r in auto]),
        "CR_引用召回率": mean([r["citation_recall"] for r in auto]),
        "HR_幻觉率": round(sum(1 for r in auto if r["hallucination"]) / max(1, len(auto)), 4),
        "TA_推理链完整率": round(sum(1 for r in auto if r["trace_complete"]) / max(1, len(auto)), 4),
        "per_category": per_cat,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--items", default="data/items_v0.jsonl")
    ap.add_argument("--pred", required=True)
    ap.add_argument("--out", default="runs")
    args = ap.parse_args()

    items = [json.loads(l) for l in Path(args.items).read_text(encoding="utf-8").splitlines() if l.strip()]
    preds = {p["id"]: p for p in (
        json.loads(l) for l in Path(args.pred).read_text(encoding="utf-8").splitlines() if l.strip()
    )}

    missing = [i["id"] for i in items if i["id"] not in preds]
    results = [eval_item(i, preds[i["id"]]) for i in items if i["id"] in preds]
    report = aggregate(results)
    report["missing_predictions"] = missing[:20]
    report["missing_count"] = len(missing)

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    (out_dir / f"eval_{stamp}.json").write_text(
        json.dumps({"summary": report, "detail": results}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print(f"样本: {report['n_total']}（自动评分 {report['n_auto']}，缺预测 {report['missing_count']}）")
    for k in ("NA_数值一致率", "F1_筛选集合", "RC_拒答正确率", "OR_过度拒答率",
              "CP_引用精确率", "CR_引用召回率", "HR_幻觉率", "TA_推理链完整率"):
        print(f"  {k:<14} {report[k]}")
    print("\n分类别:")
    for c, d in sorted(report["per_category"].items()):
        print(f"  {c:<22} n={d['n']:<3} acc={d['accuracy']:<6} "
              f"CP={d['citation_precision']} CR={d['citation_recall']} HR={d['hallucination_rate']}")


if __name__ == "__main__":
    main()
