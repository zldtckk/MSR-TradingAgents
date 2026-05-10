"""
Qlib 策略验证 - 直接看结果
"""
import warnings
warnings.filterwarnings("ignore")
from pathlib import Path
import numpy as np

DATA_DIR = Path.home() / "quant_trading" / "data"


def main():
    import qlib
    from qlib.config import REG_CN
    from qlib.data import D
    from qlib.contrib.model.gbdt import LGBModel
    from qlib.contrib.strategy import TopkDropoutStrategy
    from qlib.contrib.evaluate import backtest_daily
    from qlib.workflow import R
    from qlib.workflow.record_temp import SignalRecord
    from qlib.utils import init_instance_by_config

    qlib.init(provider_uri=str(DATA_DIR / "qlib_data" / "cn_data"), region=REG_CN)

    # 查看数据真实范围
    cal = D.calendar(start_time="2005-01-01", end_time="2025-01-01", freq="day")
    print(f"数据可用范围: {cal[0].strftime('%Y-%m-%d')} ~ {cal[-1].strftime('%Y-%m-%d')}")
    print(f"总交易日: {len(cal)}")

    # ========== 验证 1: 用已有保存的模型跑回测 ==========
    print("\n" + "=" * 60)
    print("验证 1: 使用已训练模型的回测结果")
    print("=" * 60)

    try:
        recorder = R.get_recorder(experiment_id="998265906889388877", recorder_id="44af7edba56147bd9d0e2e9017898aeb")
        pred = recorder.load_object("pred.pkl")
        print(f"加载已保存的预测: {len(pred)} 条记录")
    except Exception as e:
        print(f"加载失败: {e}")
        return

    # 真实策略
    strategy = TopkDropoutStrategy(topk=50, n_drop=5, signal=pred)
    indicator_df, portfolio_dict = backtest_daily(
        strategy=strategy,
        start_time="2019-01-01",
        end_time="2020-09-18",
        account=100_000_000,
        benchmark="SH000300",
    )

    # 计算关键指标
    account = indicator_df["account"]
    bench = indicator_df["bench"]
    ret = indicator_df["return"]

    start_val = account.iloc[0]
    end_val = account.iloc[-1]
    total_return = (end_val / start_val - 1) * 100
    years = len(account) / 252
    ann_return = (end_val / start_val) ** (1 / years) - 1
    max_drawdown = 0
    peak = account.iloc[0]
    for v in account:
        if v > peak:
            peak = v
        dd = (peak - v) / peak
        if dd > max_drawdown:
            max_drawdown = dd

    print(f"\n【策略表现】")
    print(f"  初始资金: {start_val:>12,.0f}")
    print(f"  最终资金: {end_val:>12,.0f}")
    print(f"  总收益率: {total_return:+.2f}%")
    print(f"  年化收益: {ann_return*100:+.2f}%")
    print(f"  最大回撤: {max_drawdown*100:.2f}%")
    print(f"  夏普比: {ret.mean()/ret.std()*np.sqrt(252):.2f}" if ret.std() > 0 else "  夏普比: N/A")

    # 买 Baseline: 同期沪深300
    print(f"\n【同期基准 (CSI300)】")
    bench_return = (1 + bench).prod() - 1
    print(f"  沪深300总收益: {bench_return*100:+.2f}%")

    # ========== 验证 2: 随机策略对比 ==========
    print("\n" + "=" * 60)
    print("验证 2: 对比随机选股（骰子比高低）")
    print("=" * 60)

    real_total = total_return
    random_results = []
    for i in range(10):
        rng = np.random.RandomState(i)
        fake_signal = pred.copy()
        fake_signal["score"] = rng.rand(len(fake_signal))
        s = TopkDropoutStrategy(topk=50, n_drop=5, signal=fake_signal)
        try:
            df, _ = backtest_daily(
                strategy=s,
                start_time="2019-01-01",
                end_time="2020-09-18",
                account=100_000_000,
                benchmark="SH000300",
            )
            r = (df["account"].iloc[-1] / df["account"].iloc[0] - 1) * 100
            random_results.append(r)
            print(f"  随机 #{i+1:2d}: {r:+.2f}%")
        except Exception as e:
            print(f"  随机 #{i+1:2d}: 失败 - {e}")

    if random_results:
        avg_r = np.mean(random_results)
        print(f"  ─────────────────────────────")
        print(f"  随机策略平均: {avg_r:+.2f}%")
        print(f"  真实策略:     {real_total:+.2f}%")
        print(f"  Qlib 跑赢随机: {real_total - avg_r:+.2f}%")

    # ========== 验证 3: 简单结论 ==========
    print("\n" + "=" * 60)
    print("结论")
    print("=" * 60)

    beats_random = real_total > np.percentile(random_results, 95) if len(random_results) >= 10 else "n/a"
    beats_benchmark = real_total > bench_return * 100

    print(f"  跑赢沪深300: {'Y' if beats_benchmark else 'N'} ({real_total:.2f}% vs {bench_return*100:.2f}%)")
    print(f"  跑赢随机选股(95分位): {'Y' if beats_random else 'N'}")
    print()
    print(f"  注意: 这只能说明 Qlib 的这套配置在这个时间段内有效")
    print(f"  实盘还需: 最新数据验证 + 实盘小资金测试")


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    main()
