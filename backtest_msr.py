"""
MSR 回测 — 用最新数据跑 Qlib 策略

数据源: ~/quant_trading/data/qlib_data/msr_data/ (baostock 前复权, 2026-04-30)
策略:   Alpha158 + LightGBM + TopkDropout

时间段:
  训练  valid    测试
  2017  2018  2019~2020  (同之前, 横向对比)
  2019  2020  2021~2024  (看熊市表现)
"""
import warnings, sys
from pathlib import Path
warnings.filterwarnings("ignore")
sys.path.insert(0, str(Path.home() / "quant_trading"))

MSR_DATA = Path.home() / "quant_trading" / "data" / "qlib_data" / "msr_data"


def backtest_segment(train, valid, test, label, show_detail=True):
    """跑一段回测"""
    import qlib
    from qlib.config import REG_CN
    from qlib.utils import init_instance_by_config
    from qlib.contrib.model.gbdt import LGBModel
    from qlib.contrib.strategy import TopkDropoutStrategy
    from qlib.contrib.evaluate import backtest_daily
    from qlib.workflow import R
    from qlib.workflow.record_temp import SignalRecord

    qlib.init(provider_uri=str(MSR_DATA), region=REG_CN)

    dataset_config = {
        "class": "DatasetH",
        "module_path": "qlib.data.dataset",
        "kwargs": {
            "handler": {
                "class": "Alpha158",
                "module_path": "qlib.contrib.data.handler",
                "kwargs": {
                    "start_time": train[0],
                    "end_time": test[1],
                    "fit_start_time": train[0],
                    "fit_end_time": train[1],
                    "instruments": "csi300",
                },
            },
            "segments": {"train": train, "valid": valid, "test": test},
        },
    }

    model_config = {
        "class": "LGBModel",
        "module_path": "qlib.contrib.model.gbdt",
        "kwargs": {
            "loss": "mse",
            "colsample_bytree": 0.8,
            "learning_rate": 0.05,
            "subsample": 0.8,
            "lambda_l1": 5, "lambda_l2": 5,
            "max_depth": 7, "num_leaves": 64,
            "num_threads": 4, "verbosity": -1,
        },
    }

    dataset = init_instance_by_config(dataset_config)
    model = init_instance_by_config(model_config)

    print(f"\n{'='*60}")
    print(f"{label}")
    print(f"  训练: {train[0]} ~ {train[1]}")
    print(f"  验证: {valid[0]} ~ {valid[1]}")
    print(f"  测试: {test[0]} ~ {test[1]}")
    print(f"{'='*60}")

    with R.start(experiment_name="msr_backtest"):
        model.fit(dataset)
        recorder = R.get_recorder()

        sr = SignalRecord(model, dataset, recorder)
        sr.generate()

        strategy = TopkDropoutStrategy(
            topk=50, n_drop=5,
            signal=recorder.load_object("pred.pkl"),
        )

        indicator_df, _ = backtest_daily(
            strategy=strategy,
            start_time=test[0],
            end_time=test[1],
            account=100_000_000,
            benchmark="SH000300",
        )

        account = indicator_df["account"]
        bench = indicator_df["bench"]
        ret = indicator_df["return"]

        start_val = account.iloc[0]
        end_val = account.iloc[-1]
        total_return = (end_val / start_val - 1) * 100
        years = max(len(account) / 252, 0.5)
        ann_return = (end_val / start_val) ** (1 / years) - 1

        # 最大回撤
        max_dd = 0
        peak = account.iloc[0]
        for v in account:
            if v > peak:
                peak = v
            dd = (peak - v) / peak
            if dd > max_dd:
                max_dd = dd

        # 夏普
        sharpe = ret.mean() / ret.std() * (252 ** 0.5) if ret.std() > 0 else 0
        # 基准收益
        bench_return = (1 + bench).prod() - 1

        result = {
            "label": label,
            "total_return": round(total_return, 2),
            "ann_return": round(ann_return * 100, 2),
            "max_drawdown": round(max_dd * 100, 2),
            "sharpe": round(sharpe, 2),
            "bench_return": round(bench_return * 100, 2),
            "excess_return": round(total_return - bench_return * 100, 2),
            "trading_days": len(account),
        }

        print(f"\n【{label}】")
        print(f"  总收益率:   {total_return:+.2f}%")
        print(f"  年化收益:   {ann_return*100:+.2f}%")
        print(f"  最大回撤:   {max_dd*100:.2f}%")
        print(f"  夏普比:     {sharpe:.2f}")
        print(f"  沪深300:    {bench_return*100:+.2f}%")
        print(f"  超额收益:   {result['excess_return']:+.2f}%")

        return result


def main():
    print("=" * 60)
    print("MSR 回测 — 最新 Qlib 数据 (baostock, ~2026)")
    print("数据目录: " + str(MSR_DATA))
    print("=" * 60)

    results = []

    # 1. 历史牛熊对比 (2019~2020 牛市 vs 2021~2024 震荡熊)
    r1 = backtest_segment(
        train=("2007-01-01", "2016-12-31"),
        valid=("2017-01-01", "2018-12-31"),
        test=("2019-01-01", "2020-09-25"),
        label="历史验证: 2019-2020 牛市",
    )
    results.append(r1)

    r2 = backtest_segment(
        train=("2008-01-01", "2018-12-31"),
        valid=("2019-01-01", "2020-12-31"),
        test=("2021-01-01", "2024-12-31"),
        label="关键验证: 2021-2024 震荡熊市",
    )
    results.append(r2)

    # 2. 汇总
    print("\n" + "=" * 60)
    print("汇总")
    print("=" * 60)
    print(f"\n{'':20s} {'总收益':>10s} {'年化':>8s} {'回撤':>8s} {'夏普':>8s} {'超额':>8s}")
    print("-" * 70)
    for r in results:
        print(f"{r['label']:20s} {r['total_return']:>+8.2f}% {r['ann_return']:>+7.2f}% {r['max_drawdown']:>7.2f}% {r['sharpe']:>7.2f} {r['excess_return']:>+7.2f}%")


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    main()
