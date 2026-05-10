"""
MSR 数据构建脚本

1. 用 DataAgent 从 baostock 拉 CSI300 全量数据 → 写入 Qlib 格式
2. 数据写入 ~/quant_trading/data/qlib_data/msr_data/
"""
import sys, time, warnings
from pathlib import Path
warnings.filterwarnings("ignore")
sys.path.insert(0, str(Path.home() / "quant_trading"))

MSR_DATA = Path.home() / "quant_trading" / "data" / "qlib_data" / "msr_data"


def build(limit=None):
    """构建 Qlib 数据集

    Args:
        limit: 限制处理股票数（测试用）
    """
    from data_agent import DataAgent
    from data_agent.sources import BaostockSource

    agent = DataAgent(data_dir=str(MSR_DATA))

    t_start = time.time()

    # 1. 获取 CSI300 列表
    print("获取 CSI300 成分股...")
    bs = BaostockSource()
    stocks = bs.get_csi300()
    print(f"  {len(stocks)} 只股票")
    bs.close()

    if limit:
        stocks = stocks[:limit]
        print(f"  限制处理: {limit} 只")

    # 2. 获取全量交易日历
    print("获取交易日历 (2005~2026)...")
    all_dates = agent._primary.get_trade_dates("2005-01-01", "2026-05-04")
    print(f"  {len(all_dates)} 个交易日")

    # 3. 逐只股票拉取 + 写入
    success = 0
    errors = []
    all_dates_sorted = sorted(set(all_dates))

    for i, stock in enumerate(stocks):
        code = stock["code"]
        name = stock.get("name", "")
        t0 = time.time()

        try:
            df = agent._primary.fetch(code, "2005-01-01", "2026-05-04", adjust="qfq")
            if df.empty:
                continue

            qlib_code = agent._to_qlib_code(code)
            agent._write_stock_to_qlib(qlib_code, df, all_dates_sorted)
            success += 1

        except Exception as e:
            errors.append(f"{code}({name}): {e}")

        if (i + 1) % 30 == 0 or (i + 1) == len(stocks):
            elapsed = time.time() - t_start
            pct = (i + 1) / len(stocks) * 100
            rate = (i + 1) / elapsed
            eta = (len(stocks) - i - 1) / rate if rate > 0 else 0
            print(f"  [{i+1}/{len(stocks)}] {pct:.0f}%  ({elapsed:.0f}s elapsed, ETA {eta:.0f}s)")

    # 4. 写入日历
    agent._write_calendar(all_dates_sorted)
    print(f"\n日历写入: {len(all_dates_sorted)} 天")

    # 5. 写入基准指数 (SH000300 CSI300 Index)
    print("\n写入基准指数 SH000300...")
    try:
        # 从 baostock 拉取指数数据
        bs = BaostockSource()
        df_idx = bs.fetch("000300", "2005-01-01", "2026-05-04", adjust=None)
        if not df_idx.empty:
            agent._write_stock_to_qlib("SH000300", df_idx, all_dates_sorted)
            print(f"  SH000300 写入完成: {len(df_idx)} 行")
        bs.close()
    except Exception as e:
        print(f"  SH000300 写入失败: {e}")

    # 6. 写入成分股 (含 SH000300)
    all_instruments = stocks + [{"code": "000300", "name": "CSI300 Index"}]
    agent._write_instruments(all_instruments, all_dates_sorted)
    print(f"成分股写入: {len(all_instruments)} 只")

    total = time.time() - t_start
    print(f"\n{'='*50}")
    print(f"数据构建完成")
    print(f"  状态: {success}/{len(stocks)} 成功, {len(errors)} 错误")
    print(f"  耗时: {total:.0f}s ({total/60:.1f}min)")
    print(f"  目录: {MSR_DATA}")
    if errors:
        print(f"  错误: {errors[:5]}...")
    print(f"{'='*50}")

    return agent


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    build()
