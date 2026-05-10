"""
读取 Qlib 实验记录，显示回测指标
"""
from pathlib import Path
import warnings
warnings.filterwarnings("ignore")

DATA_DIR = Path.home() / "quant_trading" / "data"
MLRUNS_DIR = Path.home() / "quant_trading" / "mlruns"


def show_results():
    import qlib
    from qlib.config import REG_CN
    from qlib.workflow import R

    qlib.init(
        provider_uri=str(DATA_DIR / "qlib_data" / "cn_data"),
        region=REG_CN,
    )

    # 列出所有实验
    experiments = R.list_experiments()
    print(f"共 {len(experiments)} 个实验")

    for exp_id, exp_name in experiments.items():
        print(f"\n{'='*50}")
        print(f"实验: {exp_name} (ID: {exp_id})")
        print(f"{'='*50}")

        recorder_list = R.list_recorders(exp_name)
        if not recorder_list:
            print("  无记录")
            continue

        for rid in recorder_list:
            try:
                recorder = R.get_recorder(experiment_name=exp_name, recorder_id=rid)
                metrics = recorder.list_metrics()
                print(f"  记录 {rid}: metrics = {metrics}")
            except Exception as e:
                print(f"  记录 {rid}: 读取失败 - {e}")


def show_portfolio_analysis():
    """从保存的 mlruns 中读取回测组合分析"""
    import sqlite3
    import json

    db_path = MLRUNS_DIR / "mlruns.db"
    if not db_path.exists():
        print(f"MLflow DB 不存在: {db_path}")
        return

    conn = sqlite3.connect(str(db_path))
    cursor = conn.cursor()

    # 查询实验
    cursor.execute("SELECT experiment_id, name FROM experiments")
    experiments = cursor.fetchall()
    print(f"MLflow 实验:\n{'-'*30}")
    for exp_id, name in experiments:
        print(f"  {exp_id}: {name}")

    cursor.execute("""
        SELECT r.run_uuid, r.experiment_id, m.key, m.value
        FROM runs r
        JOIN metrics m ON r.run_uuid = m.run_uuid
        ORDER BY r.experiment_id, r.run_uuid, m.key
    """)
    rows = cursor.fetchall()

    if rows:
        print(f"\n指标:\n{'-'*30}")
        current_run = None
        for run_uuid, exp_id, key, value in rows:
            if run_uuid != current_run:
                print(f"\n  Run: {run_uuid[:8]}... (exp: {exp_id})")
                current_run = run_uuid
            print(f"    {key}: {value}")

    conn.close()


if __name__ == "__main__":
    show_results()
    print("\n\n")
    show_portfolio_analysis()
