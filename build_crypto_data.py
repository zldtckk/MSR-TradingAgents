"""
build_crypto_data.py — 虚拟币数据管道

从 Binance (ccxt) 下载 BTC/ETH/SOL 日线数据，转成 Qlib .bin 格式。

用法:
    python build_crypto_data.py                    # 全量构建
    python build_crypto_data.py --update           # 增量更新
    python build_crypto_data.py --pairs BTC,ETH    # 指定品种
    python build_crypto_data.py --status           # 查看数据状态
"""
from __future__ import annotations

import os
import struct
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path.home() / "quant_trading"))

DATA_DIR = Path.home() / "quant_trading" / "data" / "qlib_data" / "crypto_data"
PAIRS = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
FIELDS = ["open", "high", "low", "close", "volume", "change", "factor"]


def _ensure_dirs():
    (DATA_DIR / "calendars").mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "instruments").mkdir(parents=True, exist_ok=True)


def _timestamp_to_qlib_date(ts: int) -> str:
    """毫秒时间戳 → YYYYMMDD"""
    dt = datetime.fromtimestamp(ts / 1000, tz=timezone.utc)
    return dt.strftime("%Y%m%d")


def fetch_binance_ohlcv(symbol: str, limit: int = 1000) -> pd.DataFrame:
    """从 Binance 拉取日线数据"""
    import ccxt

    exchange = ccxt.binance({"enableRateLimit": True})
    ohlcv = exchange.fetch_ohlcv(symbol, "1d", limit=limit)
    df = pd.DataFrame(ohlcv, columns=["timestamp", "open", "high", "low", "close", "volume"])
    df["date"] = df["timestamp"].apply(_timestamp_to_qlib_date)
    df["change"] = df["close"].pct_change().fillna(0)
    df["factor"] = 1.0
    return df


def build_crypto_data(pairs: list[str] | None = None, max_candles: int = 2000):
    """全量构建"""
    pairs = pairs or PAIRS
    _ensure_dirs()

    all_dates: set[str] = set()

    for pair in pairs:
        coin = pair.replace("USDT", "")
        print(f"\n  ► {pair} — 下载中...")
        try:
            df = fetch_binance_ohlcv(pair, limit=max_candles)
            print(f"     {len(df)} 条日线 ({df['date'].iloc[0]} ~ {df['date'].iloc[-1]})")
        except Exception as e:
            print(f"     ✗ 下载失败: {e}")
            continue

        dates = df["date"].tolist()
        all_dates.update(dates)
        _write_qlib_bin(coin.lower(), df)
        print(f"     ✓ Qlib 格式写入完成")

    # 写日历 + 品种列表
    _write_calendar(sorted(all_dates))
    _write_instruments(pairs)
    print(f"\n  ✓ 数据就绪: {DATA_DIR}")
    print(f"     日历: {len(all_dates)} 个交易日")
    print(f"     品种: {len(pairs)}")


def update_crypto_data(pairs: list[str] | None = None):
    """增量更新 — 只拉最近 30 天"""
    pairs = pairs or PAIRS
    _ensure_dirs()

    for pair in pairs:
        coin = pair.replace("USDT", "")
        print(f"\n  ► {pair} — 增量更新...")
        try:
            df = fetch_binance_ohlcv(pair, limit=30)
        except Exception as e:
            print(f"     ✗ 下载失败: {e}")
            continue

        bin_path = DATA_DIR / "features" / coin.lower()
        existing_files = list(bin_path.glob("*.day.bin")) if bin_path.exists() else []

        if existing_files:
            # 读已有数据，追加新行
            _append_qlib_bin(coin.lower(), df)
        else:
            _write_qlib_bin(coin.lower(), df)

        print(f"     ✓ {len(df)} 条")

    print(f"\n  ✓ 增量更新完成")


def _write_qlib_bin(coin: str, df: pd.DataFrame):
    """写入 Qlib .bin 格式文件

    Qlib bin 格式:
      [float32 start_index] + [N float32 values]
    start_index = 日历行号
    """
    cal_path = DATA_DIR / "calendars" / "day.txt"
    if cal_path.exists():
        with open(cal_path) as f:
            calendar = [line.strip() for line in f if line.strip()]
    else:
        calendar = sorted(df["date"].tolist())

    feature_dir = DATA_DIR / "features" / coin.lower()
    feature_dir.mkdir(parents=True, exist_ok=True)

    # 对齐到日历
    date_to_row = {d: i for i, d in enumerate(calendar)}

    for field in FIELDS:
        if field not in df.columns:
            continue

        # 准备数据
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

        # 写入 .bin
        arr = np.array([float(start_idx)] + values, dtype=np.float32)
        bin_file = feature_dir / f"{field}.day.bin"
        with open(bin_file, "wb") as f:
            f.write(arr.tobytes())


def _append_qlib_bin(coin: str, df: pd.DataFrame):
    """追加新数据到已有 .bin 文件"""
    cal_path = DATA_DIR / "calendars" / "day.txt"
    if not cal_path.exists():
        _write_qlib_bin(coin, df)
        return

    with open(cal_path) as f:
        calendar = [line.strip() for line in f if line.strip()]

    feature_dir = DATA_DIR / "features" / coin.lower()
    if not feature_dir.exists():
        _write_qlib_bin(coin, df)
        return

    existing_dates = set(df["date"].tolist())

    for field in FIELDS:
        bin_file = feature_dir / f"{field}.day.bin"
        if not bin_file.exists():
            continue

        # 读已有数据
        with open(bin_file, "rb") as f:
            raw = np.frombuffer(f.read(), dtype=np.float32)
        start_idx = int(raw[0])
        old_values = raw[1:].tolist()

        # 扩展数据
        new_values = list(old_values)
        for d in calendar[len(old_values):]:
            row = df[df["date"] == d]
            if not row.empty and field in row.columns:
                new_values.append(float(row.iloc[0][field]))
            else:
                new_values.append(float("nan"))

        # 写回
        arr = np.array([float(start_idx)] + new_values, dtype=np.float32)
        with open(bin_file, "wb") as f:
            f.write(arr.tobytes())


def _write_calendar(dates: list[str]):
    """写入交易日历"""
    cal_path = DATA_DIR / "calendars" / "day.txt"
    with open(cal_path, "w") as f:
        for d in dates:
            f.write(f"{d}\n")
    print(f"  日历: {len(dates)} 天 → {cal_path}")


def _write_instruments(pairs: list[str]):
    """写入品种列表"""
    inv_path = DATA_DIR / "instruments" / "all.txt"
    cal_path = DATA_DIR / "calendars" / "day.txt"
    if cal_path.exists():
        with open(cal_path) as f:
            lines = [l.strip() for l in f if l.strip()]
        start = lines[0] if lines else "20170101"
        end = lines[-1] if lines else "20260505"
    else:
        start, end = "20170101", "20260505"

    with open(inv_path, "w") as f:
        f.write("code,start_date,end_date,type\n")
        for pair in pairs:
            coin = pair.replace("USDT", "").lower()
            f.write(f"{coin},{start},{end},crypto\n")


def status():
    """查看数据状态"""
    cal_path = DATA_DIR / "calendars" / "day.txt"
    if not cal_path.exists():
        print("  crypto_data: 未构建")
        return

    with open(cal_path) as f:
        cal = [l.strip() for l in f if l.strip()]

    inv_path = DATA_DIR / "instruments" / "all.txt"
    stocks = 0
    if inv_path.exists():
        df = pd.read_csv(inv_path)
        stocks = len(df)

    sample_feature = list((DATA_DIR / "features").glob("*/*.day.bin"))
    print(f"  crypto_data:")
    print(f"    日历: {cal[0] if cal else '?'} ~ {cal[-1] if cal else '?'} ({len(cal)} 天)")
    print(f"    品种: {stocks}")
    print(f"    数据文件: {len(sample_feature)}")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="虚拟币数据管道")
    parser.add_argument("--update", action="store_true", help="增量更新")
    parser.add_argument("--pairs", default=None, help="品种 (逗号分隔)")
    parser.add_argument("--status", action="store_true", help="数据状态")
    parser.add_argument("--max-candles", type=int, default=2000, help="最大拉取 K 线数")
    args = parser.parse_args()

    pairs = args.pairs.split(",") if args.pairs else None

    if args.status:
        status()
    elif args.update:
        update_crypto_data(pairs)
    else:
        build_crypto_data(pairs, max_candles=args.max_candles)
