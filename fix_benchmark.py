"""
快捷修复：给已有的 msr_data 加上基准指数 SH000300
"""
import sys, warnings
from pathlib import Path
warnings.filterwarnings("ignore")
sys.path.insert(0, str(Path.home() / "quant_trading"))

import pandas as pd
import baostock as bs
import numpy as np

from data_agent.agent import DataAgent

MSR_DATA = Path.home() / "quant_trading" / "data" / "qlib_data" / "msr_data"

agent = DataAgent(data_dir=str(MSR_DATA))

# 1. 加载已有日历
cal = agent._load_calendar()
print(f"已有日历: {len(cal)} 天, {cal[0]} ~ {cal[-1]}")

# 2. 直接通过 baostock 拉取指数数据 (sh.000300)
lg = bs.login()
if lg.error_code != "0":
    print(f"baostock login failed: {lg.error_msg}")
    exit(1)

rs = bs.query_history_k_data_plus(
    "sh.000300",
    "date,open,high,low,close,volume,amount",
    start_date="2005-01-01",
    end_date="2026-05-04",
    frequency="d",
    adjustflag="1",  # 指数不需要复权
)
rows = []
while rs.next():
    rows.append(rs.get_row_data())
bs.logout()

print(f"SH000300 数据: {len(rows)} 行")

if not rows:
    print("错误: 无法获取指数数据")
    exit(1)

df = pd.DataFrame(rows, columns=["date", "open", "high", "low", "close", "volume", "amount"])
for c in ["open", "high", "low", "close", "volume", "amount"]:
    df[c] = pd.to_numeric(df[c], errors="coerce")
df["date"] = pd.to_datetime(df["date"])
df = df.sort_values("date").reset_index(drop=True)
print(f"  范围: {df['date'].iloc[0]} ~ {df['date'].iloc[-1]}")
print(f"  最新: close={df['close'].iloc[-1]:.2f}")

# 3. 写入 Qlib 格式
agent._write_stock_to_qlib("SH000300", df, cal)
print("SH000300 特征文件写入完成")

# 4. 更新 instruments（追加 SH000300）
inst_path = MSR_DATA / "instruments" / "all.txt"
with open(inst_path, "a") as f:
    f.write(f"SH000300\t2005-01-04\t{cal[-1]}\n")
print("instruments/all.txt 已更新")

csi300_path = MSR_DATA / "instruments" / "csi300.txt"
with open(csi300_path, "a") as f:
    f.write(f"SH000300\t2005-01-04\t{cal[-1]}\n")
print("instruments/csi300.txt 已更新")

print("\n完成！现在可以跑回测了。")
