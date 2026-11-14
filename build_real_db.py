# -*- coding: utf-8 -*-
"""用 akshare 真实行情重建 qi_data 同 schema 数据库（真实数据复跑实验）。

标的池：中证 800（000906）成分股（800 只）
窗口：最近 243 个交易日（与 synthetic 库等长）
复权：前复权（qfq），manifest 记录口径
表结构：逐表复制原库 DDL，其余表保持为空（与原库状态一致）
断点续跑：stock_history 已有 code 自动跳过，可反复运行
输出：
    benchmark/data/qi_data_real.db
    benchmark/data/qi_data_real_manifest.json

用法:
    python build_real_db.py            # 增量抓取
    python build_real_db.py --status   # 只看进度
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import time
from datetime import datetime
from pathlib import Path

import akshare as ak

HERE = Path(__file__).resolve().parent
SRC_DB = HERE.parent.parent / "quantinsight-deploy" / "streamlit_app" / "data" / "qi_data.db"
OUT_DB = HERE / "data" / "qi_data_real.db"
OUT_MANIFEST = HERE / "data" / "qi_data_real_manifest.json"

UNIVERSE_INDEX = "000906"  # 中证800
WINDOW_DAYS = 243
SLEEP = 0.25
RETRIES = 3

# akshare 列名 -> stock_history 列名
COL_MAP = {
    "日期": "date", "开盘": "open", "收盘": "close", "最高": "high",
    "最低": "low", "成交量": "volume", "成交额": "amount",
    "涨跌幅": "pct_change", "换手率": "turnover",
}


def get_universe() -> list[dict]:
    """中证800成分 -> [{code, name}]，代码补零到 6 位。"""
    df = ak.index_stock_cons_csindex(symbol=UNIVERSE_INDEX)
    out = []
    for _, r in df.iterrows():
        code = str(r["成分券代码"]).zfill(6)
        out.append({"code": code, "name": str(r["成分券名称"])})
    # 去重保序
    seen, uniq = set(), []
    for d in out:
        if d["code"] not in seen:
            seen.add(d["code"])
            uniq.append(d)
    return uniq


def build_calendar(universe: list[dict]) -> list[str]:
    """用一只基准股（贵州茅台）确定最近 243 个交易日窗口。"""
    end = datetime.now().strftime("%Y%m%d")
    start = "20240101"
    df = ak.stock_zh_a_hist(symbol="600519", period="daily",
                            start_date=start, end_date=end, adjust="qfq")
    dates = sorted(df["日期"].astype(str).tolist())
    window = dates[-WINDOW_DAYS:]
    if len(window) < WINDOW_DAYS:
        raise SystemExit(f"交易日不足: {len(window)}")
    return window


def create_schema(con: sqlite3.Connection) -> None:
    """逐表复制原库 DDL。"""
    src = sqlite3.connect(str(SRC_DB))
    ddls = src.execute(
        "SELECT name, sql FROM sqlite_master WHERE type='table' AND sql IS NOT NULL"
    ).fetchall()
    src.close()
    for name, ddl in ddls:
        if name.startswith("sqlite_"):  # 内部表（sqlite_sequence）不可显式创建
            continue
        con.execute(ddl)
    con.commit()


def existing_codes(con: sqlite3.Connection) -> set[str]:
    return {r[0] for r in con.execute("SELECT DISTINCT code FROM stock_history")}


def fetch_one(code: str, start: str, end: str) -> list[tuple]:
    """单只标的日线 -> [(code, date, open, close, high, low, volume, amount, pct_change, turnover)]"""
    last_err = None
    for attempt in range(RETRIES):
        try:
            df = ak.stock_zh_a_hist(symbol=code, period="daily",
                                    start_date=start, end_date=end, adjust="qfq")
            if df is None or df.empty:
                return []
            rows = []
            for _, r in df.iterrows():
                date = str(r["日期"])
                rows.append((
                    code, date,
                    r["开盘"], r["收盘"], r["最高"], r["最低"],
                    r["成交量"], r["成交额"], r["涨跌幅"], r["换手率"],
                ))
            return rows
        except Exception as e:  # noqa: BLE001
            last_err = e
            time.sleep(1.5 * (attempt + 1))
    print(f"[fail] {code}: {type(last_err).__name__}: {last_err}", flush=True)
    return []


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--status", action="store_true", help="只看进度不抓取")
    args = ap.parse_args()

    OUT_DB.parent.mkdir(parents=True, exist_ok=True)
    fresh = not OUT_DB.exists()
    con = sqlite3.connect(str(OUT_DB))
    if fresh:
        create_schema(con)

    done = existing_codes(con)
    universe = get_universe()
    print(f"[universe] 中证800 {len(universe)} 只，已入库 {len(done)} 只", flush=True)

    if args.status:
        con.close()
        return

    calendar = build_calendar(universe)
    start, end = calendar[0].replace("-", ""), calendar[-1].replace("-", "")
    print(f"[window] {calendar[0]} ~ {calendar[-1]} ({len(calendar)} 交易日)", flush=True)

    n_rows = 0
    failed = []
    t0 = time.time()
    for i, u in enumerate(universe):
        code = u["code"]
        if code in done:
            continue
        rows = fetch_one(code, start, end)
        if rows:
            # 只保留窗口内的交易日
            wset = set(calendar)
            rows = [r for r in rows if r[1] in wset]
            con.executemany(
                "INSERT OR REPLACE INTO stock_history "
                "(code, date, open, close, high, low, volume, amount, pct_change, turnover) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
            con.commit()
            n_rows += len(rows)
        else:
            failed.append({"code": code, "name": u["name"]})
        if (i + 1) % 20 == 0:
            total = len(existing_codes(con))
            el = time.time() - t0
            eta = el / max(1, i + 1) * (len(universe) - i - 1)
            print(f"[{i + 1}/{len(universe)}] 已入库 {total} 只，新增 {n_rows} 行，"
                  f"ETA {eta / 60:.1f} min", flush=True)
        time.sleep(SLEEP)

    # data_meta
    total_rows = con.execute("SELECT COUNT(*) FROM stock_history").fetchone()[0]
    con.execute(
        "INSERT OR REPLACE INTO data_meta (table_name, last_updated, row_count, source) "
        "VALUES (?, ?, ?, ?)",
        ("stock_history", datetime.now().isoformat(timespec="seconds"), total_rows,
         f"akshare.stock_zh_a_hist qfq {UNIVERSE_INDEX} {start}~{end}"))
    con.commit()

    total_codes = len(existing_codes(con))
    con.close()

    manifest = {
        "built_at": datetime.now().isoformat(timespec="seconds"),
        "source": "akshare stock_zh_a_hist (EastMoney), adjust=qfq (前复权)",
        "universe": f"中证800 (CSI {UNIVERSE_INDEX}) 成分股",
        "universe_size": len(universe),
        "codes_loaded": total_codes,
        "failed_codes": failed,
        "window": {"start": calendar[0], "end": calendar[-1], "trading_days": len(calendar)},
        "rows": total_rows,
        "unit_note": "pct_change/turnover 为百分数值（如 0.38 表示 0.38%），volume 手数、amount 元",
        "db_sha256": file_sha256(OUT_DB),
        "db_size_bytes": OUT_DB.stat().st_size,
    }
    OUT_MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=2),
                            encoding="utf-8")
    print(f"[done] codes={total_codes}, rows={total_rows}, failed={len(failed)}", flush=True)
    print(f"[done] manifest -> {OUT_MANIFEST}", flush=True)


if __name__ == "__main__":
    main()
