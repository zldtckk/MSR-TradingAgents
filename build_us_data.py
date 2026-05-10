"""
build_us_data.py — 美股数据管道

从 yfinance 下载美股日线数据，转成 Qlib .bin 格式。

用法:
    python build_us_data.py                          # 全量构建
    python build_us_data.py --update                 # 增量更新
    python build_us_data.py --symbols AAPL,MSFT      # 指定品种
    python build_us_data.py --status                 # 查看数据状态
    python build_us_data.py --list-all               # 查看可用美股池
"""
from __future__ import annotations

import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path.home() / "quant_trading"))

DATA_DIR = Path.home() / "quant_trading" / "data" / "qlib_data" / "us_data"
FIELDS = ["open", "high", "low", "close", "volume", "change", "factor"]

# 初始品种池
DEFAULT_SYMBOLS = [
    # 指数 ETF
    "SPY", "QQQ", "IWM", "DIA",
    # 科技
    "AAPL", "MSFT", "GOOGL", "AMZN", "NVDA", "META", "TSLA",
    "AMD", "INTC", "CRM", "ADBE", "NFLX",
    # 金融
    "JPM", "GS", "BAC", "V", "MA",
    # 消费
    "WMT", "COST", "HD", "NKE", "DIS",
    # 能源
    "XOM", "CVX",
    # 医疗
    "JNJ", "UNH", "PFE",
    # 中概
    "BABA", "JD", "BIDU", "PDD", "NIO",
]

# 可能用到的热门币相关美股
CRYPTO_RELATED = ["COIN", "MSTR", "RIOT", "MARA", "GBTC"]


def _ensure_dirs():
    (DATA_DIR / "calendars").mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "instruments").mkdir(parents=True, exist_ok=True)


def fetch_yfinance(symbol: str, period: str = "10y") -> pd.DataFrame | None:
    """从 yfinance 下载日线数据"""
    import yfinance as yf

    try:
        ticker = yf.Ticker(symbol)
        df = ticker.history(period=period)
    except Exception as e:
        print(f"  {symbol}: 下载失败 — {e}")
        return None

    if df is None or df.empty:
        print(f"  {symbol}: 无数据")
        return None

    df = df.reset_index()
    # yfinance Date 列可能是带时区的
    date_col = "Date" if "Date" in df.columns else df.columns[0]
    df["date"] = pd.to_datetime(df[date_col]).dt.strftime("%Y%m%d")
    df = df.rename(columns={
        "Open": "open", "High": "high", "Low": "low",
        "Close": "close", "Volume": "volume",
    })
    df["change"] = df["close"].pct_change().fillna(0)
    df["factor"] = 1.0  # yfinance 已前复权
    df["symbol"] = symbol

    # 保留必要列
    cols = [c for c in ["date", "open", "high", "low", "close", "volume", "change", "factor", "symbol"]
            if c in df.columns]
    return df[cols]


def build_us_data(symbols: list[str] | None = None, max_years: str = "10y"):
    """全量构建美股数据"""
    symbols = symbols or DEFAULT_SYMBOLS
    _ensure_dirs()

    all_dates: set[str] = set()
    total = len(symbols)
    success = 0

    for i, sym in enumerate(symbols, 1):
        print(f"\n  [{i}/{total}] {sym} — 下载中...")
        df = fetch_yfinance(sym, period=max_years)
        if df is None:
            continue

        dates = df["date"].tolist()
        all_dates.update(dates)
        _write_qlib_bin(sym.lower(), df)
        success += 1
        print(f"     ✓ {len(df)} 条日线 ({dates[0]} ~ {dates[-1]})")

    if all_dates:
        _write_calendar(sorted(all_dates))
        _write_instruments(symbols)
    print(f"\n  ✓ 美股数据就绪: {DATA_DIR}")
    print(f"     日历: {len(all_dates)} 个交易日")
    print(f"     品种: {success}/{total} 个成功")


def update_us_data(symbols: list[str] | None = None):
    """增量更新 — 只拉最近 30 天"""
    symbols = symbols or DEFAULT_SYMBOLS
    _ensure_dirs()

    for sym in symbols:
        print(f"  ► {sym} — 增量...")
        df = fetch_yfinance(sym, period="1mo")
        if df is None:
            continue

        bin_path = DATA_DIR / "features" / sym.lower()
        if bin_path.exists() and list(bin_path.glob("*.day.bin")):
            _append_qlib_bin(sym.lower(), df)
        else:
            _write_qlib_bin(sym.lower(), df)
        print(f"     ✓")

    print(f"\n  ✓ 增量更新完成")


def _write_qlib_bin(symbol: str, df: pd.DataFrame):
    """写入 Qlib .bin 格式"""
    cal_path = DATA_DIR / "calendars" / "day.txt"
    if cal_path.exists():
        with open(cal_path) as f:
            calendar = [line.strip() for line in f if line.strip()]
    else:
        calendar = sorted(df["date"].tolist())

    feature_dir = DATA_DIR / "features" / symbol.lower()
    feature_dir.mkdir(parents=True, exist_ok=True)

    date_to_row = {d: i for i, d in enumerate(calendar)}

    for field in FIELDS:
        if field not in df.columns:
            continue

        values = []
        start_idx = 0
        started = False
        for d in calendar:
            row = df[df["date"] == d]
            if not row.empty:
                val = float(row.iloc[0][field])
                if np.isnan(val):
                    val = float("nan")
                if not started:
                    start_idx = date_to_row[d]
                    started = True
                values.append(val)
            elif started:
                values.append(float("nan"))

        if not started:
            continue

        arr = np.array([float(start_idx)] + values, dtype=np.float32)
        with open(feature_dir / f"{field}.day.bin", "wb") as f:
            f.write(arr.tobytes())


def _append_qlib_bin(symbol: str, df: pd.DataFrame):
    """追加新数据"""
    cal_path = DATA_DIR / "calendars" / "day.txt"
    if not cal_path.exists():
        _write_qlib_bin(symbol, df)
        return

    with open(cal_path) as f:
        calendar = [line.strip() for line in f if line.strip()]

    feature_dir = DATA_DIR / "features" / symbol.lower()
    if not feature_dir.exists():
        _write_qlib_bin(symbol, df)
        return

    for field in FIELDS:
        bin_file = feature_dir / f"{field}.day.bin"
        if not bin_file.exists():
            continue

        with open(bin_file, "rb") as f:
            raw = np.frombuffer(f.read(), dtype=np.float32)
        start_idx = int(raw[0])
        old_values = raw[1:].tolist()

        new_values = list(old_values)
        for d in calendar[len(old_values):]:
            row = df[df["date"] == d]
            if not row.empty and field in row.columns:
                new_values.append(float(row.iloc[0][field]))
            else:
                new_values.append(float("nan"))

        arr = np.array([float(start_idx)] + new_values, dtype=np.float32)
        with open(bin_file, "wb") as f:
            f.write(arr.tobytes())


def _write_calendar(dates: list[str]):
    cal_path = DATA_DIR / "calendars" / "day.txt"
    with open(cal_path, "w") as f:
        for d in dates:
            f.write(f"{d}\n")
    print(f"  日历: {len(dates)} 天 → {cal_path}")


def _write_instruments(symbols: list[str]):
    inv_path = DATA_DIR / "instruments" / "all.txt"
    cal_path = DATA_DIR / "calendars" / "day.txt"
    if cal_path.exists():
        with open(cal_path) as f:
            lines = [l.strip() for l in f if l.strip()]
        start = lines[0] if lines else "20150101"
        end = lines[-1] if lines else "20260505"
    else:
        start, end = "20150101", "20260505"

    with open(inv_path, "w") as f:
        f.write("code,start_date,end_date,type\n")
        for sym in symbols:
            f.write(f"{sym.lower()},{start},{end},us\n")


def list_available():
    """列出常用美股"""
    print("\n  默认品种池:")
    for i, sym in enumerate(DEFAULT_SYMBOLS, 1):
        print(f"    {i:2d}. {sym}")
    print(f"\n  币关联股:")
    for sym in CRYPTO_RELATED:
        print(f"    {sym}")
    print(f"\n  共 {len(DEFAULT_SYMBOLS) + len(CRYPTO_RELATED)} 个可用品种")


def status():
    """查看数据状态"""
    cal_path = DATA_DIR / "calendars" / "day.txt"
    if not cal_path.exists():
        print("  us_data: 未构建")
        return

    with open(cal_path) as f:
        cal = [l.strip() for l in f if l.strip()]

    inv_path = DATA_DIR / "instruments" / "all.txt"
    stocks = 0
    if inv_path.exists():
        df = pd.read_csv(inv_path)
        stocks = len(df)

    features = list((DATA_DIR / "features").glob("*/*.day.bin"))
    print(f"  us_data:")
    print(f"    日历: {cal[0] if cal else '?'} ~ {cal[-1] if cal else '?'} ({len(cal)} 天)")
    print(f"    品种: {stocks}")
    print(f"    数据文件: {len(features)}")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="美股数据管道")
    parser.add_argument("--update", action="store_true", help="增量更新")
    parser.add_argument("--symbols", default=None, help="品种 (逗号分隔)")
    parser.add_argument("--status", action="store_true", help="数据状态")
    parser.add_argument("--list-all", action="store_true", help="列出可用美股")
    parser.add_argument("--max-years", default="10y", help="历史年限 (默认 10y)")
    args = parser.parse_args()

    symbols = args.symbols.split(",") if args.symbols else None

    if args.list_all:
        list_available()
    elif args.status:
        status()
    elif args.update:
        update_us_data(symbols)
    else:
        build_us_data(symbols, max_years=args.max_years)
