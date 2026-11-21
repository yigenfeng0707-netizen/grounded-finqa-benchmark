"""
GroundedFinQA - T10 财务指标题型生成器
======================================
从 financials 表金标准重算自动标注 T10_financial 题目（值题 + 同比增速题），
双通道校验：生成时计算的期望值必须与 gold_query SQL 回算一致，不一致即弃。

产物：
  data_real/items_t10.jsonl       新增 T10 题（60 条）
  data_real/items_v1_601.jsonl    541 + T10 合并全集（口径：601 条）
  data/qi_data_real.db            同步 financials 表（评测接地用）

用法：python build_t10_financials.py
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).parent
SRC_DB = HERE.parent / "quantinsight-deploy" / "streamlit_app" / "data" / "qi_data.db"
REAL_DB = HERE / "data" / "qi_data_real.db"
BASE_541 = HERE / "data" / "items_v0_541.jsonl"

# 公司名与实体链接一致（semantic/build_entities.CORE_STOCKS 同源）
CORE_NAMES = {
    "600519": "贵州茅台", "300750": "宁德时代", "601318": "中国平安",
    "600036": "招商银行", "000858": "五粮液", "002594": "比亚迪",
    "600276": "恒瑞医药", "601899": "紫金矿业", "002475": "立讯精密",
    "603259": "药明康德", "600030": "中信证券", "601398": "工商银行",
    "600000": "浦发银行", "000001": "平安银行", "600887": "伊利股份",
    "000333": "美的集团", "600406": "国电南瑞", "601012": "隆基绿能",
    "600089": "特变电工", "002230": "科大讯飞", "600585": "海螺水泥",
    "601166": "兴业银行", "600690": "海尔智家", "000651": "格力电器",
    "601888": "中国中免", "002241": "歌尔股份", "300059": "东方财富",
    "600016": "民生银行", "601288": "农业银行", "600919": "江苏银行",
    "601628": "中国人寿", "601601": "中国太保", "002304": "洋河股份",
    "000568": "泸州老窖", "600809": "山西汾酒", "002714": "牧原股份",
    "300498": "温氏股份", "600196": "复星医药", "600436": "片仔癀",
    "000538": "云南白药", "601919": "中远海控", "601006": "大秦铁路",
    "600104": "上汽集团", "300274": "阳光电源", "603501": "韦尔股份",
    "000725": "京东方A", "002415": "海康威视", "300124": "汇川技术",
    "600941": "中国移动", "601857": "中国石油", "600028": "中国石化",
}

METRIC_LABELS = {"revenue": ("营业收入", "营收"),
                 "net_profit_parent": ("归母净利润", "归属于母公司股东的净利润")}


def latest_two_annual(conn, code: str, metric: str):
    """取该标的两期年报值（倒序），不足两期返回 None。"""
    rows = conn.execute(
        "SELECT period, value FROM financials "
        "WHERE code=? AND metric_key=? AND period LIKE '%-12-31' "
        "AND value IS NOT NULL ORDER BY period DESC LIMIT 2",
        (code, metric)).fetchall()
    return (rows[0], rows[1]) if len(rows) == 2 else None


def make_value_item(idx, code, name, period, metric, value):
    label, alias = METRIC_LABELS[metric]
    q = (f"{name}{period[:4]}年年报的{alias}是多少？单位：元。")
    gold_query = (f"SELECT value FROM financials WHERE code='{code}' "
                  f"AND period='{period}' AND metric_key='{metric}'")
    return {
        "id": f"T10-{idx:04d}", "category": "T10_financial", "question": q,
        "gold": {"type": "number", "value": round(value, 4), "unit": "CNY",
                 "tolerance": {"mode": "relative", "value": 0.01}},
        "gold_query": gold_query,
        "required_citations": [{"source": "sqlite:financials", "fields": [metric],
                                "date": period, "keywords": [name]}],
        "expected_refusal": False, "hops": 1, "difficulty": "easy",
        "scoring": "auto", "data_cutoff": period,
        "notes": "T10 财务指标题：金标准由 financials 表重算，双通道校验",
    }


def make_growth_item(idx, code, name, period, metric, value, prev_value):
    label, alias = METRIC_LABELS[metric]
    prev_period = None
    # 前一期年报年份从 gold_query 推（由调用方传入 prev_value 的 period）
    q = (f"{name}最近两年年报的{alias}同比增速是多少？单位：%。")
    return None  # 占位：实际构造在 build_growth 中


def build_growth_item(idx, code, name, cur_period, prev_period, metric,
                      value, prev_value):
    label, alias = METRIC_LABELS[metric]
    growth = (value / prev_value - 1) * 100 if prev_value else None
    if growth is None or abs(growth) > 500:  # 基数过小的异常增速不入集
        return None
    q = (f"{name}{cur_period[:4]}年年报的{alias}同比增速是多少？单位：%。")
    gold_query = (
        f"SELECT (a.value / b.value - 1) * 100 FROM financials a JOIN financials b "
        f"ON a.code = b.code AND a.metric_key = b.metric_key "
        f"WHERE a.code='{code}' AND a.period='{cur_period}' "
        f"AND a.metric_key='{metric}' AND b.period='{prev_period}'")
    return {
        "id": f"T10-{idx:04d}", "category": "T10_financial", "question": q,
        "gold": {"type": "number", "value": round(growth, 4), "unit": "percent",
                 "tolerance": {"mode": "relative", "value": 0.01}},
        "gold_query": gold_query,
        "required_citations": [{"source": "sqlite:financials",
                                "fields": [metric],
                                "date": cur_period, "keywords": [name]}],
        "expected_refusal": False, "hops": 2, "difficulty": "medium",
        "scoring": "auto", "data_cutoff": cur_period,
        "notes": "T10 同比增速题：双期年报金标准重算，双通道校验",
    }


def verify_gold(db_path: Path, item: dict) -> bool:
    """通道 2：执行 gold_query 与 gold.value 比对（1% 相对容差）。"""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        row = conn.execute(item["gold_query"]).fetchone()
    finally:
        conn.close()
    if row is None or row[0] is None:
        return False
    db_val = float(row[0])
    gold = float(item["gold"]["value"])
    if gold == 0:
        return abs(db_val) < 1e-9
    return abs(db_val - gold) / abs(gold) <= 0.001


def main() -> int:
    if not SRC_DB.exists():
        sys.exit(f"找不到源库：{SRC_DB}")
    if not REAL_DB.exists():
        sys.exit(f"找不到评测库：{REAL_DB}")

    # 1) 同步 financials → qi_data_real.db（评测接地用）
    src = sqlite3.connect(f"file:{SRC_DB}?mode=ro", uri=True)
    dst = sqlite3.connect(str(REAL_DB))
    dst.execute("""CREATE TABLE IF NOT EXISTS financials (
        code TEXT NOT NULL, period TEXT NOT NULL, metric_key TEXT NOT NULL,
        value REAL, unit TEXT DEFAULT '元',
        source TEXT DEFAULT 'akshare.stock_financial_abstract',
        updated_at TEXT, PRIMARY KEY (code, period, metric_key))""")
    rows = src.execute("SELECT code, period, metric_key, value, unit, source, "
                       "updated_at FROM financials").fetchall()
    dst.executemany(
        """INSERT INTO financials (code, period, metric_key, value, unit, source, updated_at)
           VALUES (?,?,?,?,?,?,?)
           ON CONFLICT(code, period, metric_key) DO UPDATE SET
             value=excluded.value, unit=excluded.unit, updated_at=excluded.updated_at""",
        rows)
    dst.commit()
    print(f"financials 同步 → qi_data_real.db：{len(rows)} 行")

    # 2) 生成题目（值题 40 + 增速 20，确定性取样）
    items = []
    value_pool, growth_pool = [], []
    for code in sorted(CORE_NAMES):
        name = CORE_NAMES[code]
        for metric in ("revenue", "net_profit_parent"):
            pair = latest_two_annual(src, code, metric)
            if not pair:
                continue
            (cur_p, cur_v), (prev_p, prev_v) = pair
            value_pool.append((code, name, cur_p, metric, cur_v))
            g = build_growth_item(0, code, name, cur_p, prev_p, metric,
                                  cur_v, prev_v)
            if g:
                growth_pool.append((g, code, name, cur_p, prev_p, metric,
                                    cur_v, prev_v))
    # 值题：每标的取 revenue 优先，均匀取 40
    value_pool.sort(key=lambda x: x[0])
    picked_values = [v for v in value_pool if v[3] == "revenue"][:20] + \
                    [v for v in value_pool if v[3] == "net_profit_parent"][:20]
    for i, (code, name, period, metric, value) in enumerate(picked_values, 1):
        items.append(make_value_item(i, code, name, period, metric, value))
    # 增速题：取 20
    for i, (g, code, name, cur_p, prev_p, metric, cur_v, prev_v) in \
            enumerate(growth_pool[:20], len(items) + 1):
        g["id"] = f"T10-{i:04d}"
        items.append(g)
    print(f"T10 生成：值题 {sum(1 for x in items if '同比' not in x['question'])} + "
          f"增速 {sum(1 for x in items if '同比' in x['question'])} = {len(items)}")

    # 3) 双通道校验（对评测库回算）
    kept = []
    for it in items:
        if verify_gold(REAL_DB, it):
            kept.append(it)
        else:
            print(f"  [弃] {it['id']} gold_query 回算不一致: {it['question'][:40]}")
    print(f"双通道校验通过：{len(kept)}/{len(items)}")

    # 4) 落盘 + 合并 601
    t10_path = HERE / "data_real" / "items_t10.jsonl"
    t10_path.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in kept),
                        encoding="utf-8")
    base = [json.loads(l) for l in BASE_541.open(encoding="utf-8")]
    merged = base + kept
    out = HERE / "data_real" / "items_v1_601.jsonl"
    out.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in merged),
                   encoding="utf-8")
    print(f"合并全集：{out}（{len(merged)} 条 = 541 + {len(kept)}）")
    src.close()
    dst.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
