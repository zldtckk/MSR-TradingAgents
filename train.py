"""
Qlib 量化交易 — 精简版训练+回测
"""
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")

DATA_DIR = Path.home() / "quant_trading" / "data"


def main():
    import json
    import qlib
    from qlib.config import REG_CN
    from qlib.contrib.model.gbdt import LGBModel
    from qlib.contrib.strategy import TopkDropoutStrategy
    from qlib.contrib.evaluate import backtest_daily
    from qlib.workflow import R
    from qlib.workflow.record_temp import SignalRecord
    from qlib.utils import init_instance_by_config

    qlib.init(provider_uri=str(DATA_DIR / "qlib_data" / "cn_data"), region=REG_CN)

    dataset_config = {
        "class": "DatasetH",
        "module_path": "qlib.data.dataset",
        "kwargs": {
            "handler": {
                "class": "Alpha158",
                "module_path": "qlib.contrib.data.handler",
                "kwargs": {
                    "start_time": "2005-01-04",
                    "end_time": "2020-09-25",
                    "fit_start_time": "2005-01-04",
                    "fit_end_time": "2014-12-31",
                    "instruments": "csi300",
                },
            },
            "segments": {
                "train": ("2007-01-01", "2016-12-31"),
                "valid": ("2017-01-01", "2018-12-31"),
                "test": ("2019-01-01", "2020-09-25"),
            },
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
            "lambda_l1": 5,
            "lambda_l2": 5,
            "max_depth": 7,
            "num_leaves": 64,
            "num_threads": 4,
            "verbosity": -1,
        },
    }

    print("配置加载完成，开始训练 LightGBM ...")

    dataset = init_instance_by_config(dataset_config)
    model = init_instance_by_config(model_config)

    with R.start(experiment_name="qlib_quant"):
        model.fit(dataset)
        R.save_objects(model=model)
        recorder = R.get_recorder()

        sr = SignalRecord(model, dataset, recorder)
        sr.generate()
        print("预测完成")

        strategy = TopkDropoutStrategy(
            topk=50, n_drop=5, signal=recorder.load_object("pred.pkl"),
        )

        print("开始回测 ...")
        # backtest_daily 返回:
        #   indicator_df: 每日指标 DataFrame
        #   portfolio_dict: 投资组合状态 dict
        indicator_df, portfolio_dict = backtest_daily(
            strategy=strategy,
            start_time="2019-01-01",
            end_time="2020-09-18",
            account=100_000_000,
            benchmark="SH000300",
        )

        # 回测指标汇总
        print(f"\n{'='*40}")
        print("回测结果")
        print(f"{'='*40}")

        if isinstance(indicator_df, dict):
            # dict 类型
            for k, v in indicator_df.items():
                val = float(v) if hasattr(v, "item") else v
                print(f"  {k}: {val:.4f}" if isinstance(val, float) else f"  {k}: {val}")
        else:
            # DataFrame 类型
            print(f"类型: {type(indicator_df).__name__}")
            print(f"形状: {indicator_df.shape}")
            print(f"列: {list(indicator_df.columns)}")
            print(indicator_df.to_string(max_rows=20))

        # 保存结果
        result_file = Path.home() / "quant_trading" / "result.json"
        report = {
            "indicator_type": str(type(indicator_df).__name__),
            "portfolio_days": len(portfolio_dict),
            "start_cash": 100_000_000,
        }
        if isinstance(indicator_df, dict):
            report["indicators"] = {
                str(k): float(v) if hasattr(v, "item") else str(v)
                for k, v in indicator_df.items()
            }
        with open(result_file, "w") as f:
            json.dump(report, f, indent=2)
        print(f"\n结果已保存: {result_file}")


if __name__ == "__main__":
    import multiprocessing

    multiprocessing.freeze_support()
    main()
