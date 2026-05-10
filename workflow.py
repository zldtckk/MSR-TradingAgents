"""
Qlib 量化交易完整流水线
1. 下载 A 股数据 (CSI300)
2. 因子工程 (Alpha158)
3. 训练 LightGBM 模型
4. 回测
5. 分析报告
"""

import qlib
from qlib.config import REG_CN
from qlib.contrib.data.handler import Alpha158
from qlib.workflow import R
from qlib.workflow.record_temp import SignalRecord, PortAnaRecord
from qlib.contrib.strategy import TopkDropoutStrategy
from qlib.contrib.evaluate import backtest_daily
from qlib.utils import init_instance_by_config
from qlib.tests.data import GetData

import numpy as np
import pandas as pd
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")
PROJECT_DIR = Path(__file__).parent
DATA_DIR = PROJECT_DIR / "data"


def download_data():
    """下载 CSI300 日线数据 + 缓存"""
    print("=" * 50)
    print("下载 A 股数据 (CSI300)")
    print("=" * 50)
    qlib.tests.data.GetData().qlib_data(
        name="qlib_csi300",
        target_dir=DATA_DIR,
        region=REG_CN,
        interval="1d",
    )
    print(f"数据已下载到: {DATA_DIR}")


def init_qlib():
    """初始化 Qlib"""
    qlib.init(
        provider_uri=str(DATA_DIR / "qlib_csi300" / "qlib_csi300"),
        region=REG_CN,
    )
    print("Qlib 初始化完成")


def prepare_dataset():
    """配置数据集 (Alpha158 因子 + 滚动标签)"""
    handler_config = {
        "start_time": "2010-01-01",
        "end_time": "2024-12-31",
        "fit_start_time": "2010-01-01",
        "fit_end_time": "2020-12-31",
        "instruments": "csi300",
        "infer_processors": {
            "feature": [
                {
                    "class": "FilterCol",
                    "module_path": "qlib.contrib.data.handler",
                    "kwargs": {"col_list": ["RESI5", "RSQR5", "KLEN", "WVMA20"]},
                },
            ],
            "label": [
                {
                    "class": "RollingLabel",
                    "module_path": "qlib.contrib.data.handler",
                    "kwargs": {"days": 5},
                }
            ],
        },
        "label": ["Ref($close, -2) / Ref($close, -1) - 1"],
    }

    model_config = {
        "class": "LGBModel",
        "module_path": "qlib.contrib.model.gbdt",
        "kwargs": {
            "loss": "mse",
            "colsample_bytree": 0.8,
            "learning_rate": 0.1,
            "subsample": 0.8,
            "lambda_l1": 5,
            "lambda_l2": 5,
            "max_depth": 7,
            "num_leaves": 64,
            "num_threads": 4,
            "verbosity": -1,
        },
    }

    dataset_config = {
        "class": "DatasetH",
        "module_path": "qlib.data.dataset",
        "kwargs": {
            "handler": {
                "class": "Alpha158",
                "module_path": "qlib.contrib.data.handler",
                "kwargs": handler_config,
            },
            "segments": {
                "train": ("2010-01-01", "2020-12-31"),
                "valid": ("2021-01-01", "2022-12-31"),
                "test": ("2023-01-01", "2024-12-31"),
            },
        },
    }

    return dataset_config, model_config


def train_model(dataset_config, model_config):
    """训练 LightGBM 模型"""
    print("\n" + "=" * 50)
    print("训练 LightGBM 模型")
    print("=" * 50)

    # 初始化数据集
    dataset = init_instance_by_config(dataset_config)
    model = init_instance_by_config(model_config)

    with R.start(experiment_name="qlib_quant"):
        # 训练
        R.log_params(**model_config["kwargs"])
        model.fit(dataset)
        R.save_objects(model=model)

        # 预测
        recorder = R.get_recorder()
        sr = SignalRecord(model, dataset, recorder)
        sr.generate()

        # 回测
        strategy = TopkDropoutStrategy(
            topk=50,
            n_drop=5,
            signal=recorder.load_object("pred.pkl"),
        )
        portfolio_metric_dict, indicator_dict = backtest_daily(
            strategy=strategy,
            time_period="2023-01-01",
            time_period_end="2024-12-31",
            account=100_000_000,
            benchmark="SH000300",
        )

        # 分析
        par = PortAnaRecord(
            recorder,
            portfolio_metric_dict,
            indicator_dict,
            analysis_freq="year",
        )
        par.generate()

        print(f"回测指标: {indicator_dict}")
        print(f"实验记录保存在: {recorder.uri}")


if __name__ == "__main__":
    download_data()
    init_qlib()
    dataset_config, model_config = prepare_dataset()
    train_model(dataset_config, model_config)
