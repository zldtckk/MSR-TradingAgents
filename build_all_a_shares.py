"""
全 A 股数据构建 — 从 baostock 拉取所有 A 股股票写入 Qlib 格式

运行: py -3 build_all_a_shares.py
后台: py -3 build_all_a_shares.py > build_all.log 2>&1 &

支持断点续传（按股票代码记录进度）。
"""
import sys, time, json, os
from pathlib import Path
sys.path.insert(0, str(Path.home() / "quant_trading"))

import pandas as pd
import numpy as np
import baostock as bs

from data_agent.agent import DataAgent

MSR_DATA = Path.home() / "quant_trading" / "data" / "qlib_data" / "msr_data"
PROGRESS_FILE = MSR_DATA / "build_progress.json"


def get_all_a_shares(cache_file: str = None):
    """获取全 A 股列表（排除北交所）

    Args:
        cache_file: 如果提供，先尝试从 JSON 文件加载缓存
    """
    import re

    # 尝试从缓存加载
    if cache_file and Path(cache_file).exists():
        with open(cache_file) as f:
            cached = json.load(f)
        if cached:
            print(f"从缓存加载: {len(cached)} 只股票")
            return cached

    lg = bs.login()
    if lg.error_code != "0":
        raise Exception(f"Login failed: {lg.error_msg}")

    rs = bs.query_all_stock("2026-04-30")
    stocks = []
    while rs.next():
        row = rs.get_row_data()
        code, status, name = row[0], row[1], row[2]
        if status != "1":
            continue
        parts = code.split(".")
        exchange, bare = parts[0], parts[1]
        if exchange == "sh" and re.match(r"^(600|601|603|605|688)\d{3}$", bare):
            stocks.append({"code": bare, "name": name, "exchange": "sh"})
        elif exchange == "sz" and re.match(r"^(000|001|002|300)\d{3}$", bare):
            stocks.append({"code": bare, "name": name, "exchange": "sz"})

    bs.logout()

    # 保存缓存
    if cache_file:
        with open(cache_file, "w") as f:
            json.dump(stocks, f)
        print(f"缓存保存: {len(stocks)} 只股票 -> {cache_file}")

    return stocks


def load_progress():
    """加载构建进度"""
    if PROGRESS_FILE.exists():
        with open(PROGRESS_FILE) as f:
            return json.load(f)
    return {"completed": [], "failed": [], "started_at": time.time()}


def save_progress(progress):
    with open(PROGRESS_FILE, "w") as f:
        json.dump(progress, f)


def main():
    agent = DataAgent(data_dir=str(MSR_DATA))

    # 1. 加载已有日历
    cal = agent._load_calendar()
    print(f"日历: {len(cal)} 天, {cal[0]} ~ {cal[-1]}", flush=True)

    # 2. 获取全 A 股列表（从缓存加载）
    all_stocks = get_all_a_shares(cache_file="all_stocks.json")
    print(f"全 A 股: {len(all_stocks)} 只", flush=True)

    # 3. 加载进度
    progress = load_progress()
    completed_set = set(progress["completed"])
    failed_set = set(progress["failed"])
    to_process = [s for s in all_stocks if s["code"] not in completed_set | failed_set]

    print(f"已完成: {len(completed_set)}, 失败: {len(failed_set)}, 待处理: {len(to_process)}", flush=True)
    if not to_process:
        print("全部完成!", flush=True)
        return

    # 4. 逐只拉取写入
    t_start = time.time()
    success = 0
    errors = []
    batch_size = 100

    for i, stock in enumerate(to_process):
        bare_code = stock["code"]
        name = stock.get("name", "")
        t0 = time.time()

        try:
            df = agent._primary.fetch(bare_code, "2005-01-01", "2026-05-04", adjust="qfq")
            if df is not None and not df.empty:
                qlib_code = agent._to_qlib_code(bare_code)
                agent._write_stock_to_qlib(qlib_code, df, cal)
                progress["completed"].append(bare_code)
                success += 1
            else:
                progress["failed"].append(bare_code)
        except Exception as e:
            progress["failed"].append(bare_code)
            errors.append(f"{bare_code}: {e}")

        # 每 50 只保存进度 + 打印状态
        if (i + 1) % batch_size == 0 or (i + 1) == len(to_process):
            save_progress(progress)
            elapsed = time.time() - t_start
            pct = (i + 1) / len(to_process) * 100
            rate = (i + 1) / elapsed
            eta = (len(to_process) - i - 1) / rate if rate > 0 else 0
            total_done = len(progress["completed"])
            print(f"  [{i+1}/{len(to_process)}] {pct:.0f}%  done={total_done}  err={len(progress['failed'])}  "
                  f"{elapsed:.0f}s elapsed  ETA {eta:.0f}s", flush=True)

    # 5. 写入日历（确保）
    agent._write_calendar(cal)

    # 6. 写入全部到 instruments
    agent._write_instruments(all_stocks, cal)

    total = time.time() - t_start
    print(f"\n{'='*50}", flush=True)
    print(f"全 A 构建完成", flush=True)
    print(f"  成功: {success}/{len(to_process)}, 累计: {len(progress['completed'])}/{len(all_stocks)}", flush=True)
    print(f"  耗时: {total:.0f}s ({total/60:.1f}min)", flush=True)
    print(f"  错误: {len(errors)}", flush=True)
    if errors:
        print(f"  前 5 个错误: {errors[:5]}", flush=True)
    print(f"{'='*50}", flush=True)

    # 清理进度文件（全部完成）
    if len(progress["completed"]) >= len(all_stocks) * 0.95:
        PROGRESS_FILE.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
