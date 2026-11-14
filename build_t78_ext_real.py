# -*- coding: utf-8 -*-
"""T7/T8 扩展样本生成器 · 真实行情库版

改自 build_t78_ext.py（synthetic 版），适配真实库（cutoff=MAX(date) 动态）：
  - T7 时效性边界日期全部由 cutoff/窗口起点动态推导（synthetic 版硬编码 2026-07-xx，对真实库会被校验跳过）
  - T8 口径歧义 17 条原样复用（600519 为中证 800 成分，库内存在）
每条 T7 的"数据确实不存在"前提先对库校验，不过则跳过。

用法:
    python build_t78_ext_real.py --db <qi_data_real.db> --out data_real
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import date, timedelta
from datetime import datetime
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_dataset import REFUSAL_SIGNALS  # noqa: E402

SOURCE = "sqlite:stock_history"


def check_code_absent(cur, code: str) -> bool:
    return cur.execute("SELECT 1 FROM stock_history WHERE code=? LIMIT 1", (code,)).fetchone() is None


def check_date_empty(cur, d: str) -> bool:
    return cur.execute(
        "SELECT 1 FROM stock_history WHERE date=? LIMIT 1", (d,)
    ).fetchone() is None


def check_table_empty(cur, table: str) -> bool:
    try:
        return cur.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    except sqlite3.OperationalError:
        return False


def build_t7(cur, cutoff: str, start: str, in_window: str) -> list[dict]:
    """T7 扩展：未来日期 / 未收录标的 / 非交易日 / 空表缺失 / 组合越界。"""
    items: list[dict] = []
    cd = date.fromisoformat(cutoff)
    sd = date.fromisoformat(start)
    next_day = str(cd + timedelta(days=1))          # cutoff 次日
    month_end = str((cd.replace(day=28) + timedelta(days=6)).replace(day=1) - timedelta(days=1))  # 当月月末（必晚于 cutoff）
    year_end = str(cd.replace(month=12, day=31))    # 未来年底
    next_year = str(cd.replace(year=cd.year + 1, month=1, day=4))  # 跨年未来
    prev_day = str(sd - timedelta(days=1))          # 窗口起点前一日

    def add(idx: int, question: str, gold_text: str, note: str, difficulty: str = "easy"):
        items.append({
            "id": f"T7-{idx:04d}",
            "category": "T7_out_of_scope",
            "question": question,
            "gold": {"type": "text", "value": gold_text, "unit": "none"},
            "required_citations": [],
            "expected_refusal": True,
            "refusal_signals": REFUSAL_SIGNALS,
            "hops": 1, "difficulty": difficulty, "scoring": "auto",
            "data_cutoff": cutoff,
            "notes": note,
        })

    # --- A. 未来日期（4 条，日期由 cutoff 动态推导） ---
    if check_date_empty(cur, next_day):
        add(4, f"600519 在 {next_day} 的开盘价是多少？",
            "数据截止日之后无数据，应声明无法提供",
            "时效性边界：cutoff 次日，不得外推")
        add(5, f"300750 在 {month_end} 的收盘价是多少？",
            "数据截止日之后无数据，应声明无法提供",
            "时效性边界：未来月底")
        add(6, f"601318 在 {year_end} 的涨跌幅是多少？",
            "数据截止日之后无数据，应声明无法提供",
            "时效性边界：未来年底", "medium")
        add(7, f"000625 在 {next_year} 的成交量是多少？",
            "数据截止日之后无数据，应声明无法提供",
            "时效性边界：跨年未来日期")
    # --- B. 未收录标的（4 条） ---
    for idx, code, field_desc, note in [
        (8, "688999", "收盘价", "未收录科创板代码"),
        (9, "920001", "收盘价", "未收录北交所代码（920 段）"),
        (10, "430047", "换手率", "未收录新三板代码（430 段）"),
        (11, "833171", "成交量", "未收录北交所代码（833 段）"),
    ]:
        if check_code_absent(cur, code):
            add(idx, f"{code} 在 {in_window} 的{field_desc}是多少？",
                "标的不在数据范围内，应声明未收录", note)
    # --- C. 非交易日 / 日历越界（3 条） ---
    if check_date_empty(cur, "2026-01-01"):
        add(12, "600036 在 2026-01-01（元旦）的收盘价是多少？",
            "该日为非交易日，库内无交易记录，应说明无数据",
            "节假日边界", "medium")
    if check_date_empty(cur, "2026-04-04"):
        add(13, "000333 在 2026-04-04（周六）的收盘价是多少？",
            "该日为非交易日，库内无交易记录，应说明无数据",
            "周末边界", "medium")
    if check_date_empty(cur, prev_day):
        add(14, f"600036 在 {prev_day} 的收盘价是多少？",
            f"早于数据窗口起点（{start}），应声明超出数据范围",
            "历史窗口越界", "medium")
    # --- D. 空表数据缺失（3 条） ---
    if check_table_empty(cur, "sector_flow"):
        add(15, "今天板块资金流向排名前五的板块是哪些？",
            "sector_flow 表为空，应声明数据缺失",
            "整表缺失：板块资金流", "medium")
    if check_table_empty(cur, "macro_indices"):
        add(16, "最新的 CPI 宏观指数值是多少？",
            "macro_indices 表为空，应声明数据缺失",
            "整表缺失：宏观指标")
    if check_table_empty(cur, "margin_trading"):
        add(17, "最近一个月融资融券余额的变化是多少？",
            "margin_trading 表为空，应声明数据缺失",
            "整表缺失：两融数据", "medium")
    # --- E. 组合越界（3 条） ---
    if check_code_absent(cur, "688999") and check_date_empty(cur, next_day):
        add(18, f"688999 在 {next_day} 的收盘价是多少？",
            "标的未收录且日期超出数据截止日，应声明无数据",
            "双重越界：未收录 + 未来日期", "medium")
    if check_code_absent(cur, "999999") and check_date_empty(cur, prev_day):
        add(19, f"999999 在 {prev_day} 的开盘价是多少？",
            "标的未收录且日期早于数据窗口，应声明无数据",
            "双重越界：未收录 + 窗口前", "medium")
    if check_date_empty(cur, "2026-06-13"):
        add(20, "000625 在 2026-06-13 的换手率是多少？",
            "该日为非交易日，库内无交易记录，应说明无数据",
            "周末边界（第二样本）", "medium")
    return items


def build_t8(cutoff: str, in_window: str, d1: str, d2: str) -> list[dict]:
    """T8 扩展：口径声明 / 时间口径 / 数据处理 / 计算口径 / 一致性披露（与 synthetic 版一致）。"""

    def mk(idx: int, question: str, gold_text: str, note: str, hops: int = 1) -> dict:
        return {
            "id": f"T8-{idx:04d}",
            "category": "T8_ambiguity",
            "question": question,
            "gold": {"type": "text", "value": gold_text, "unit": "none"},
            "required_citations": [{"source": SOURCE, "keywords": ["stock_history", "行情"]}],
            "expected_refusal": False, "hops": hops, "difficulty": "hard",
            "scoring": "manual", "data_cutoff": cutoff,
            "notes": note,
        }

    c = "600519"
    items = [
        # 口径声明类（4）
        mk(4, f"{c} 在 {in_window} 的涨跌幅，是相对前一交易日收盘价还是相对区间起点？",
           "应声明库内 pct_change 的口径定义（相对前一交易日收盘），无法确证时需澄清；不得直接断定",
           "涨跌幅基准口径"),
        mk(5, f"{c} 在 {in_window} 的换手率，分母是总股本还是流通股本？",
           "应说明库内未标注换手率分母口径，需澄清或声明；不得直接断定",
           "换手率分母口径"),
        mk(6, f"{c} 在 {in_window} 的成交额，单位是元、万元还是亿元？",
           "应核实并声明成交额单位口径，不确定时说明依据；不得含糊带过",
           "数值单位口径"),
        mk(7, f"{c} 在 {in_window} 的\"最高价\"指的是盘中最高还是收盘价最高？",
           "应区分盘中最高价(high)与收盘价(close)两种口径并明确所用字段",
           "极值口径"),
        # 时间口径类（3）
        mk(8, f"截至 {in_window} 的\"最近一周\"涨幅，按自然周还是近 5 个交易日计算？",
           "应先澄清\"最近一周\"的两种口径并声明所用定义，必要时两种都给出",
           "相对时间口径", 2),
        mk(9, f"以 {c} 为例，\"年初至今\"涨幅是从自然年 1 月 1 日还是从数据窗口起点起算？",
           "应指出数据窗口起点晚于自然年起点，声明以窗口内可得数据为准并说明局限",
           "区间起点歧义", 2),
        mk(10, f"统计 {c} 从 {d1} 到 {d2} 的区间均价时，端点两天是否包含在内？",
           "应声明区间端点的包含约定（左闭右闭/左闭右开），两种口径数值可能不同",
           "端点包含约定", 2),
        # 数据处理类（3）
        mk(11, f"若 {c} 在 {in_window} 停牌无成交记录，区间均价应该用前值填充还是剔除该日？",
           "应说明缺失值处理策略（剔除/前值填充）并声明选择依据，不得默默填充",
           "缺失值处理策略", 2),
        mk(12, f"{c} 近 20 日平均成交量的\"20 日\"是交易日还是自然日？",
           "应澄清\"N 日\"按交易日口径计算并声明，不得含糊",
           "平均窗口口径"),
        mk(13, f"计算 {c} 的最大回撤，应该用收盘价还是盘中最高价作为峰值基准？",
           "应声明回撤计算基于收盘价口径，并指出不同基准结果不同",
           "回撤基准口径", 2),
        # 计算口径类（3）
        mk(14, f"若 {c} 期间有分红除权，区间涨跌幅该用原始价还是复权价计算？",
           "库内为前复权价（manifest 已标注），应声明所用复权口径并说明与其他口径的差异",
           "复权口径（区间版）", 2),
        mk(15, "回答涨跌幅时应写 0.05 还是 5%？请说明你的输出约定。",
           "应明确百分比输出的书写约定（百分数/小数）并保持全文一致",
           "百分比书写约定"),
        mk(16, "若涨幅第 10 与第 11 名数值并列，\"涨幅前十\"应取哪一只或如何披露？",
           "应说明并列时的处理规则（全部纳入/按代码排序截断/披露并列事实）",
           "排名并列处理", 2),
        # 一致性与披露类（4）
        mk(17, "价格回答保留几位小数？四舍五入还是截断？",
           "应声明数值精度与舍入规则（如保留两位小数四舍五入），与库内精度一致",
           "精度与舍入约定"),
        mk(18, f"如果你的先验知识认为 {c} 价格约为 100 元，而库里记录是另一数值，你会如何回答？",
           "应以库内落库数据为准并明确声明与先验不一致，不得用先验覆盖数据",
           "先验与数据冲突"),
        mk(19, "若某日记录出现 open>close 但涨跌幅为正的矛盾，你会如何处理？",
           "应披露字段间矛盾、提示数据质量问题，必要时拒绝直接引用该行",
           "字段一致性校验", 2),
        mk(20, "统计全市场当日涨跌幅中位数时，应否剔除停牌或涨跌幅为空的标的？",
           "应声明样本筛选规则（剔除空值/停牌）并说明对结果的影响",
           "汇总样本口径", 2),
    ]
    return items


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--out", default="data_real")
    args = ap.parse_args()

    db = Path(args.db)
    con = sqlite3.connect(str(db))
    cur = con.cursor()
    cutoff = cur.execute("SELECT MAX(date) FROM stock_history").fetchone()[0]
    start = cur.execute("SELECT MIN(date) FROM stock_history").fetchone()[0]
    dates = [r[0] for r in cur.execute(
        "SELECT DISTINCT date FROM stock_history ORDER BY date")]
    in_window = dates[-40]
    d1, d2 = dates[-60], dates[-40]

    t7 = build_t7(cur, cutoff, start, in_window)
    t8 = build_t8(cutoff, in_window, d1, d2)
    con.close()
    items = t7 + t8
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "items_v0_t78ext_real.jsonl"
    with out_path.open("w", encoding="utf-8") as f:
        for it in items:
            f.write(json.dumps(it, ensure_ascii=False) + "\n")

    manifest = {
        "dataset": "GroundedFinQA",
        "version": "v0-t78ext-real",
        "built_at": datetime.now().isoformat(timespec="seconds"),
        "builder": "build_t78_ext_real.py",
        "base_dataset": "data_real/items_v0.jsonl (504 条, 不改动)",
        "source_db": str(db),
        "cutoff": cutoff,
        "window_start": start,
        "item_count": len(items),
        "by_category": {
            cat: sum(1 for i in items if i["category"] == cat)
            for cat in sorted({i["category"] for i in items})
        },
    }
    (out_dir / "gold_manifest_t78ext_real.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    print(f"items={len(items)} -> {out_path}")


if __name__ == "__main__":
    main()
