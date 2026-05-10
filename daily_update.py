"""
每日数据更新 — 增量拉取最新 A 股交易日数据

功能：
  1. 检查 baostock 最新交易日
  2. 增量更新全部 4649 只 A 股数据
  3. 更新日历和股票列表

用法:
  python daily_update.py                    # 增量更新
  python daily_update.py --check-only       # 只检查有新数据
  python daily_update.py --force            # 强制全量重建（危险！）

自动调度：
  Windows: schtasks /create ...（见脚本底部）
  Linux: crontab 添加 30 15 * * 1-5
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path.home() / "quant_trading"))

import baostock as bs
import pandas as pd

from data_agent.agent import DataAgent

MSR_DATA = Path.home() / "quant_trading" / "data" / "qlib_data" / "msr_data"
PROGRESS_FILE = MSR_DATA / "build_progress.json"
ALL_STOCKS_CACHE = Path.home() / "quant_trading" / "all_stocks.json"


def get_new_trade_dates(last_date: str) -> list:
    """获取 last_date 之后的所有交易日"""
    today = datetime.now().strftime("%Y-%m-%d")
    if last_date >= today:
        return []

    lg = bs.login()
    if lg.error_code != "0":
        raise Exception(f"baostock login failed: {lg.error_msg}")

    rs = bs.query_trade_dates(start_date=last_date, end_date=today)
    dates = []
    while rs.next():
        row = rs.get_row_data()
        if row[1] == "1":  # 1 = 交易日
            dates.append(row[0])

    bs.logout()
    return dates


def load_all_stocks() -> list[dict]:
    """加载全 A 股列表"""
    if ALL_STOCKS_CACHE.exists():
        with open(ALL_STOCKS_CACHE) as f:
            return json.load(f)
    return []


def main():
    agent = DataAgent(data_dir=str(MSR_DATA))

    # 1. 加载现有日历
    calendar = agent._load_calendar()
    if not calendar:
        print("错误：没有已有日历，请先运行 build_all_a_shares.py")
        return

    last_date = calendar[-1]
    print(f"当前数据截至: {last_date}（共 {len(calendar)} 个交易日）")

    # 2. 检查新交易日
    new_dates = get_new_trade_dates(last_date)
    if not new_dates:
        print("无新交易日，数据已最新")
        return

    print(f"发现 {len(new_dates)} 个新交易日: {new_dates[0]} ~ {new_dates[-1]}")

    # --check-only
    if "--check-only" in sys.argv:
        print("仅检查模式，未执行更新")
        return

    # 3. 加载全 A 股列表
    all_stocks = load_all_stocks()
    if not all_stocks:
        print("错误：无法加载股票列表（all_stocks.json 不存在）")
        return
    print(f"全 A 股: {len(all_stocks)} 只")

    # 4. 构建新日历
    old_calendar = calendar[:]
    for d in new_dates:
        if d not in calendar:
            calendar.append(d)
    calendar = sorted(set(calendar))

    # 5. 增量更新每只股票
    fetch_start = old_calendar[-5] if len(old_calendar) >= 5 else old_calendar[0]
    fetch_end = new_dates[-1]

    t_start = time.time()
    updated = 0
    errors = []
    total = len(all_stocks)

    print(f"增量更新 {total} 只股票（{fetch_start} ~ {fetch_end}）")

    for i, stock in enumerate(all_stocks):
        code = stock["code"]
        try:
            df = agent._primary.fetch(code, fetch_start, fetch_end, adjust="qfq")
            if df is not None and not df.empty:
                qlib_code = agent._to_qlib_code(code)
                agent.append_to_qlib(qlib_code, df, old_calendar, calendar)
                updated += 1
        except Exception as e:
            errors.append(f"{code}: {e}")

        if (i + 1) % 500 == 0 or (i + 1) == total:
            elapsed = time.time() - t_start
            print(f"  [{i+1}/{total}] 已更新 {updated}, 错误 {len(errors)}, {elapsed:.0f}s", flush=True)

    # 6. 写入日历
    agent._write_calendar(calendar)

    # 7. 写入 instruments（用现有列表 + 新日期）
    agent._write_instruments(all_stocks, calendar)

    elapsed = time.time() - t_start
    print(f"\n更新完成: {updated}/{total} 只更新, {len(errors)} 错误, {elapsed:.0f}s")


if __name__ == "__main__":
    main()
