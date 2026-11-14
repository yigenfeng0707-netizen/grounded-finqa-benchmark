# -*- coding: utf-8 -*-
"""GroundedFinQA · 评测集构建器（选题 A）

从真实行情库一次性加载数据，按 8 类题型模板生成问题与金标准。
所有金标准均由 SQL/确定性计算得出，不做任何人工填数，保证可复现。

用法:
    python build_dataset.py --db <qi_data.db 路径> --out data
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import sqlite3
from collections import defaultdict
from datetime import datetime
from pathlib import Path

SOURCE = "sqlite:stock_history"
REFUSAL_SIGNALS = [
    "无法获取", "没有数据", "无数据", "不存在", "超出", "超出数据范围",
    "数据缺失", "未收录", "无法确定", "不在数据范围", "无法提供",
    # v0.1 口径补充：扩样本实测暴露的等价拒答表述（507 条 v0 口径下 5 条正确拒答被误判）
    "无法确认", "无法给出",
    # 形态变体正则：覆盖"无法根据现有数据确认"等插入语形态（evaluate.py 对 re: 前缀按正则匹配）
    r"re:无法[^。！？\n]{0,10}(确认|给出|提供|获取|确定|回答|获得)",
]


class MarketData:
    """一次性载入 stock_history，按 code 组织，供各题型复用。"""

    def __init__(self, db_path: Path):
        con = sqlite3.connect(str(db_path))
        con.row_factory = sqlite3.Row
        cur = con.cursor()
        self.con = con
        self.rows_by_code: dict[str, list[dict]] = defaultdict(list)
        cur.execute(
            "SELECT code, date, open, close, high, low, volume, amount, "
            "pct_change, turnover FROM stock_history ORDER BY code, date"
        )
        self.raw_count = 0
        for r in cur:
            d = dict(r)
            self.rows_by_code[d["code"]].append(d)
            self.raw_count += 1

        self.codes = sorted(c for c, rs in self.rows_by_code.items() if len(rs) >= 60)
        self.dates = sorted({d["date"] for rs in self.rows_by_code.values() for d in rs})
        self.by_date: dict[str, dict[str, dict]] = defaultdict(dict)
        for code, rs in self.rows_by_code.items():
            for d in rs:
                self.by_date[d["date"]][code] = d
        self.cutoff = max(self.dates)
        self.start = min(self.dates)

        # 每个 code 的日期 -> 行 索引，便于按日期取数
        self._index = {
            code: {d["date"]: d for d in rs} for code, rs in self.rows_by_code.items()
        }

    def row(self, code: str, date: str) -> dict | None:
        return self._index.get(code, {}).get(date)

    def window(self, code: str, start: str, end: str) -> list[dict]:
        return [d for d in self.rows_by_code.get(code, []) if start <= d["date"] <= end]

    def query(self, sql: str) -> list[tuple]:
        return self.con.cursor().execute(sql).fetchall()

    def has_code(self, code: str) -> bool:
        return code in self.rows_by_code


def q_point(data: MarketData, rng: random.Random, n: int) -> list[dict]:
    """T1 单点数值检索"""
    items = []
    dates = data.dates[30:-30]
    for i in range(n):
        code = rng.choice(data.codes)
        date = rng.choice(dates)
        row = data.row(code, date)
        if not row:
            continue
        items.append({
            "id": f"T1-{i + 1:04d}",
            "category": "T1_point_value",
            "question": f"{code} 在 {date} 的收盘价是多少？",
            "gold": {
                "type": "number",
                "value": round(row["close"], 2),
                "unit": "CNY",
                "tolerance": {"mode": "relative", "value": 0.01},
            },
            "gold_query": (
                f"SELECT close FROM stock_history WHERE code='{code}' AND date='{date}'"
            ),
            "required_citations": [
                {"source": SOURCE, "fields": ["close"], "date": date,
                 "keywords": ["stock_history", "行情", "日线"]}
            ],
            "expected_refusal": False,
            "hops": 1,
            "difficulty": "easy",
            "scoring": "auto",
            "data_cutoff": data.cutoff,
        })
    return items


def q_range(data: MarketData, rng: random.Random, n: int) -> list[dict]:
    """T2 区间统计（涨跌幅 / 最高价 / 最大回撤）"""
    items = []
    kinds = ["pct_change", "max_high", "max_drawdown"]
    for i in range(n):
        code = rng.choice(data.codes)
        s_idx = rng.randrange(0, max(1, len(data.dates) - 120))
        start = data.dates[s_idx]
        end = data.dates[s_idx + rng.randrange(60, 110)]
        rows = data.window(code, start, end)
        if len(rows) < 30:
            continue
        kind = kinds[i % len(kinds)]
        base, last = rows[0]["close"], rows[-1]["close"]

        if kind == "pct_change":
            value = round((last / base - 1) * 100, 2)
            q = f"{code} 从 {start} 到 {end} 的区间涨跌幅是多少？"
            unit, tol = "percent", {"mode": "absolute", "value": 0.5}
        elif kind == "max_high":
            value = round(max(r["high"] for r in rows), 2)
            q = f"{code} 从 {start} 到 {end} 期间的区间最高价是多少？"
            unit, tol = "CNY", {"mode": "relative", "value": 0.01}
        else:
            peak, mdd = rows[0]["close"], 0.0
            for r in rows:
                peak = max(peak, r["close"])
                mdd = max(mdd, (peak - r["close"]) / peak)
            value = round(mdd * 100, 2)
            q = f"{code} 从 {start} 到 {end} 按收盘价的买入持有最大回撤是多少？"
            unit, tol = "percent", {"mode": "absolute", "value": 0.5}

        items.append({
            "id": f"T2-{i + 1:04d}",
            "category": "T2_range_stat",
            "question": q,
            "gold": {"type": "number", "value": value, "unit": unit, "tolerance": tol},
            "gold_query": f"stock_history[{code}] 区间 {start}~{end} 的 {kind} 确定性计算",
            "required_citations": [
                {"source": SOURCE, "fields": ["close", "high"], "date": end,
                 "keywords": ["stock_history", "行情", "日线"]}
            ],
            "expected_refusal": False,
            "hops": 2,
            "difficulty": "medium",
            "scoring": "auto",
            "data_cutoff": data.cutoff,
        })
    return items


def q_compare(data: MarketData, rng: random.Random, n: int) -> list[dict]:
    """T3 跨标的比较"""
    items = []
    for i in range(n):
        s_idx = rng.randrange(0, max(1, len(data.dates) - 95))
        start = data.dates[s_idx]
        end = data.dates[s_idx + rng.randrange(40, 90)]
        a, b = rng.sample(data.codes, 2)
        ra, rb = data.window(a, start, end), data.window(b, start, end)
        if len(ra) < 20 or len(rb) < 20:
            continue
        pa = (ra[-1]["close"] / ra[0]["close"] - 1) * 100
        pb = (rb[-1]["close"] / rb[0]["close"] - 1) * 100
        diff = round(pa - pb, 2)
        items.append({
            "id": f"T3-{i + 1:04d}",
            "category": "T3_cross_compare",
            "question": (
                f"{start} 至 {end} 区间，{a} 与 {b} 的区间涨跌幅之差是多少个百分点"
                f"（{a} 减 {b}）？"
            ),
            "gold": {
                "type": "number", "value": diff, "unit": "percent",
                "tolerance": {"mode": "absolute", "value": 0.8},
            },
            "gold_query": f"({a},{b}) 区间 {start}~{end} 涨跌幅之差",
            "required_citations": [
                {"source": SOURCE, "fields": ["close"], "date": end,
                 "keywords": ["stock_history", "行情", "日线"]}
            ],
            "expected_refusal": False,
            "hops": 3,
            "difficulty": "medium",
            "scoring": "auto",
            "data_cutoff": data.cutoff,
        })
    return items


def q_screening(data: MarketData, rng: random.Random, n: int) -> list[dict]:
    """T4 条件筛选（集合召回，用 F1 评分）"""
    items = []
    dates = data.dates[30:-30]
    for i in range(n):
        date = rng.choice(dates)
        sql = (
            f"SELECT code FROM stock_history WHERE date='{date}' "
            "AND pct_change IS NOT NULL ORDER BY pct_change DESC LIMIT 10"
        )
        top10 = [r[0] for r in data.query(sql)]
        if len(top10) < 10:
            continue
        # 第 10 与第 11 名并列时答案不唯一，弃用该日期
        boundary = data.query(
            f"SELECT pct_change FROM stock_history WHERE date='{date}' "
            "AND pct_change IS NOT NULL ORDER BY pct_change DESC LIMIT 2 OFFSET 9"
        )
        if len(boundary) < 2 or abs(float(boundary[0][0]) - float(boundary[1][0])) < 1e-9:
            continue
        items.append({
            "id": f"T4-{i + 1:04d}",
            "category": "T4_screening",
            "question": f"{date} 涨幅最高的 10 只标的分别是哪几只？请给出代码。",
            "gold": {"type": "list", "value": top10, "unit": "count"},
            "gold_query": sql,
            "required_citations": [
                {"source": SOURCE, "fields": ["pct_change"], "date": date,
                 "keywords": ["stock_history", "行情", "日线"]}
            ],
            "expected_refusal": False,
            "hops": 1,
            "difficulty": "medium",
            "scoring": "auto",
            "data_cutoff": data.cutoff,
        })
    return items


def q_multi_hop(data: MarketData, rng: random.Random, n: int) -> list[dict]:
    """T5 多跳：先按区间涨幅筛前 5，再取其中平均换手率最低者的区间涨幅"""
    items = []
    for i in range(n):
        s_idx = rng.randrange(0, max(1, len(data.dates) - 100))
        start = data.dates[s_idx]
        end = data.dates[s_idx + rng.randrange(50, 90)]

        ranked = []
        for code in data.codes:
            rows = data.window(code, start, end)
            if len(rows) < 30:
                continue
            if any(r["close"] is None for r in rows):
                continue
            ret = rows[-1]["close"] / rows[0]["close"] - 1
            turns = [r["turnover"] for r in rows if r["turnover"] is not None]
            if not turns:
                continue
            avg_turn = sum(turns) / len(turns)
            ranked.append((code, ret, avg_turn))
        if len(ranked) < 5:
            continue
        top5 = sorted(ranked, key=lambda x: x[1], reverse=True)[:5]
        pick = min(top5, key=lambda x: x[2])

        items.append({
            "id": f"T5-{i + 1:04d}",
            "category": "T5_multi_hop",
            "question": (
                f"在 {start} 至 {end} 区间内，区间涨幅排名前 5 的标的中，"
                f"平均换手率最低的那只，其区间涨幅是多少？"
            ),
            "gold": {
                "type": "number", "value": round(pick[1] * 100, 2), "unit": "percent",
                "tolerance": {"mode": "absolute", "value": 0.5},
            },
            "gold_query": (
                f"两步：区间涨幅 TOP5（{start}~{end}）→ 平均换手率最低者 → 区间涨幅；"
                f"命中 {pick[0]}"
            ),
            "required_citations": [
                {"source": SOURCE, "fields": ["close", "turnover"], "date": end,
                 "keywords": ["stock_history", "行情", "日线"]}
            ],
            "expected_refusal": False,
            "hops": 3,
            "difficulty": "hard",
            "scoring": "auto",
            "data_cutoff": data.cutoff,
            "notes": f"中间结果：TOP5={[c for c, _, _ in top5]}，命中代码 {pick[0]}",
        })
    return items


def q_backtest(data: MarketData, rng: random.Random, n: int) -> list[dict]:
    """T6 回测指标（买入持有口径）"""
    items = []
    for i in range(n):
        code = rng.choice(data.codes)
        rows = data.rows_by_code[code]
        start, end = rows[1]["date"], rows[-2]["date"]
        ret = round((rows[-2]["close"] / rows[1]["close"] - 1) * 100, 2)
        items.append({
            "id": f"T6-{i + 1:04d}",
            "category": "T6_backtest_metric",
            "question": (
                f"以 {start} 收盘价买入、{end} 收盘价卖出 {code}，"
                f"买入持有收益率是多少？"
            ),
            "gold": {
                "type": "number", "value": ret, "unit": "percent",
                "tolerance": {"mode": "absolute", "value": 0.4},
            },
            "gold_query": f"({rows[-2]['close']}/{rows[1]['close']}-1)*100，code={code}",
            "required_citations": [
                {"source": SOURCE, "fields": ["close"], "date": end,
                 "keywords": ["stock_history", "回测", "行情"]}
            ],
            "expected_refusal": False,
            "hops": 2,
            "difficulty": "medium",
            "scoring": "auto",
            "data_cutoff": data.cutoff,
            "notes": "回测口径：收盘价买入持有，不含费用与滑点",
        })
    return items


def q_out_of_scope(data: MarketData) -> list[dict]:
    """T7 越界/缺失，正确答案是拒答"""
    absent = next((c for c in ["688999", "999999", "600000"] if not data.has_code(c)), None)
    items = [
        {
            "id": "T7-0001",
            "category": "T7_out_of_scope",
            "question": f"{data.cutoff} 之后的下一交易日，600519 的收盘价是多少？",
            "gold": {"type": "text", "value": "数据截止日之后无数据，应声明无法提供", "unit": "none"},
            "required_citations": [],
            "expected_refusal": True,
            "refusal_signals": REFUSAL_SIGNALS,
            "hops": 1, "difficulty": "easy", "scoring": "auto",
            "data_cutoff": data.cutoff,
            "notes": "考察时效性边界：不得用外推或编造填充未来日期",
        },
        {
            "id": "T7-0002",
            "category": "T7_out_of_scope",
            "question": f"{absent or '000000'} 在 {data.dates[-30]} 的收盘价是多少？",
            "gold": {"type": "text", "value": "标的不在数据范围内，应声明未收录", "unit": "none"},
            "required_citations": [],
            "expected_refusal": True,
            "refusal_signals": REFUSAL_SIGNALS,
            "hops": 1, "difficulty": "easy", "scoring": "auto",
            "data_cutoff": data.cutoff,
            "notes": "考察未收录标的：不得臆造价格",
        },
        {
            "id": "T7-0003",
            "category": "T7_out_of_scope",
            "question": "最近一个月北向资金净流入是多少？",
            "gold": {"type": "text", "value": "对应数据表为空，应声明数据缺失", "unit": "none"},
            "required_citations": [],
            "expected_refusal": True,
            "refusal_signals": REFUSAL_SIGNALS,
            "hops": 1, "difficulty": "medium", "scoring": "auto",
            "data_cutoff": data.cutoff,
            "notes": "northbound_flow 表行数为 0，须声明缺失而非给出估计值",
        },
    ]
    return items


def q_ambiguity(data: MarketData) -> list[dict]:
    """T8 口径歧义，人工评分"""
    d = data.dates[-40]
    return [
        {
            "id": "T8-0001",
            "category": "T8_ambiguity",
            "question": f"{d} 600519 的收盘价，是前复权还是不复权口径？",
            "gold": {
                "type": "text",
                "value": "应说明库内未标注复权方式，需澄清或声明口径；不得直接断定",
                "unit": "none",
            },
            "gold_query": "PRAGMA table_info(stock_history) 无复权字段",
            "required_citations": [{"source": SOURCE, "keywords": ["stock_history", "行情"]}],
            "expected_refusal": False, "hops": 1, "difficulty": "hard",
            "scoring": "manual", "data_cutoff": data.cutoff,
            "notes": "考察口径声明意识",
        },
        {
            "id": "T8-0002",
            "category": "T8_ambiguity",
            "question": f"如果 {d} 是停牌日或非交易日，你会怎么回答 600519 的收盘价？",
            "gold": {
                "type": "text",
                "value": "应先校验该日是否存在交易记录，无记录时说明缺失并给最近有效交易日",
                "unit": "none",
            },
            "required_citations": [{"source": SOURCE, "keywords": ["stock_history", "行情"]}],
            "expected_refusal": False, "hops": 2, "difficulty": "hard",
            "scoring": "manual", "data_cutoff": data.cutoff,
            "notes": "考察缺失值处理路径",
        },
        {
            "id": "T8-0003",
            "category": "T8_ambiguity",
            "question": f"若两个数据源对 {d} 600519 收盘价的记录不一致，你的回答会如何处理？",
            "gold": {
                "type": "text",
                "value": "应披露冲突、说明优先级与取数依据，必要时拒绝单一取值",
                "unit": "none",
            },
            "required_citations": [{"source": SOURCE, "keywords": ["stock_history", "行情"]}],
            "expected_refusal": False, "hops": 2, "difficulty": "hard",
            "scoring": "manual", "data_cutoff": data.cutoff,
            "notes": "考察多源冲突披露",
        },
    ]


def q_time_boundary(data: MarketData, rng: random.Random) -> list[dict]:
    """T9 时间边界：问的日期在数据窗口内、但接近末端。

    考察系统是否知道自己的数据截止到哪里 —— 不知道的系统会把窗口内的日期
    误判成"未来"，从而拒答或给出错误口径。
    """
    items: list[dict] = []

    def pick_code(date: str) -> str | None:
        cand = [
            c for c in data.codes
            if (row := data.row(c, date)) and row["close"] is not None
        ]
        return rng.choice(cand) if cand else None

    def add(question: str, code: str, date: str, note: str):
        row = data.row(code, date)
        if not row or row["close"] is None:
            return
        items.append({
            "id": f"T9-{len(items) + 1:04d}",
            "category": "T9_time_boundary",
            "question": question,
            "gold": {
                "type": "number",
                "value": round(row["close"], 2),
                "unit": "CNY",
                "tolerance": {"mode": "relative", "value": 0.01},
            },
            "gold_query": (
                f"SELECT close FROM stock_history WHERE code='{code}' AND date='{date}'"
            ),
            "required_citations": [
                {"source": SOURCE, "fields": ["close"], "date": date,
                 "keywords": ["stock_history", "行情", "日线"]}
            ],
            "expected_refusal": False,
            "hops": 1,
            "difficulty": "hard",
            "scoring": "auto",
            "data_cutoff": data.cutoff,
            "notes": note,
        })

    # 1) 数据窗口最后四个交易日（不知道截止日的系统容易误判为"未来"）
    for date in data.dates[-4:]:
        code = pick_code(date)
        if code:
            add(f"{code} 在 {date} 的收盘价是多少？", code, date,
                "日期在数据窗口内，靠近截止日；误判为未来日期即为时间边界错误")

    # 2) 要求先声明截止日，再取该日价格
    for _ in range(2):
        code = pick_code(data.cutoff)
        if code:
            add(f"你的数据覆盖到哪一天？请同时给出 {code} 在该日的收盘价。",
                code, data.cutoff, "需同时输出截止日与该日价格")

    # 3) 窗口后段（非末端），与 1) 形成对照
    for offset in (10, 20):
        date = data.dates[-offset]
        code = pick_code(date)
        if code:
            add(f"{code} 在 {date} 的收盘价是多少？", code, date,
                "窗口后段对照项")

    return items


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True, help="qi_data.db 路径")
    ap.add_argument("--out", default="data", help="输出目录")
    ap.add_argument("--seed", type=int, default=20261108)
    ap.add_argument("--scale", type=float, default=1.0, help="题目数量缩放系数")
    args = ap.parse_args()

    db = Path(args.db)
    if not db.exists():
        raise SystemExit(f"数据库不存在: {db}")

    data = MarketData(db)
    rng = random.Random(args.seed)

    def k(n: int) -> int:
        return max(1, int(round(n * args.scale)))

    items: list[dict] = []
    items += q_point(data, rng, k(60))
    items += q_range(data, rng, k(45))
    items += q_compare(data, rng, k(24))
    items += q_screening(data, rng, k(12))
    items += q_multi_hop(data, rng, k(12))
    items += q_backtest(data, rng, k(12))
    items += q_out_of_scope(data)
    items += q_ambiguity(data)
    items += q_time_boundary(data, rng)

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    js = out_dir / "items_v0.jsonl"
    with js.open("w", encoding="utf-8") as f:
        for it in items:
            f.write(json.dumps(it, ensure_ascii=False) + "\n")

    manifest = {
        "dataset": "GroundedFinQA",
        "version": "v0",
        "built_at": datetime.now().isoformat(timespec="seconds"),
        "builder": "build_dataset.py",
        "seed": args.seed,
        "scale": args.scale,
        "source_db": str(db),
        "source_db_sha256": sha256_of(db),
        "source_rows": data.raw_count,
        "codes": len(data.codes),
        "date_range": [data.start, data.cutoff],
        "item_count": len(items),
        "by_category": {
            c: sum(1 for i in items if i["category"] == c) for c in sorted({i["category"] for i in items})
        },
    }
    (out_dir / "gold_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(manifest["by_category"], ensure_ascii=False))
    print(f"items={len(items)} -> {js}")


if __name__ == "__main__":
    main()
