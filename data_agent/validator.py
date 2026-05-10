"""
数据校验器 — 跨源交叉验证 + 数据完整性检查

核心原则:
  - 不同源的绝对价格不可比（前复权算法不同）
  - 涨跌幅 (return) 应一致，不管用哪种复权
  - 成交量、成交额是原始数据，应完全一致
  - 单源数据应满足: high >= max(open,close), low <= min(open,close), volume >= 0
"""
from __future__ import annotations

from typing import Optional

import numpy as np
import pandas as pd


class DataValidator:
    """数据校验器"""

    MAX_RETURN_DIFF_PCT = 0.2     # 涨跌幅差异 > 0.2% 则报警
    MAX_VOL_DIFF_PCT = 2.0        # 成交量差异 > 2% 则报警

    def cross_check(self, df_primary: pd.DataFrame, df_secondary: pd.DataFrame, symbol: str) -> dict:
        """跨源验证 — 比较涨跌幅（消除复权差异）

        Returns:
            {
                "status": "ok"|"warn"|"fail",
                "symbol": str,
                "checked_dates": int,
                "issues": [差异明细],
                "return_corr": float,    # 涨跌幅相关系数
                "details": {聚合指标},
            }
        """
        if df_primary.empty or df_secondary.empty:
            return {"status": "fail", "reason": "empty_data", "symbol": symbol}

        # 对齐日期
        merged = pd.merge(
            df_primary[["date", "close", "volume", "amount"]],
            df_secondary[["date", "close", "volume", "amount"]],
            on="date", suffixes=("_pri", "_sec"), how="inner",
        )
        if len(merged) < 2:
            return {"status": "fail", "reason": "insufficient_overlap", "symbol": symbol}

        # 计算涨跌幅 (return)
        merged["return_pri"] = merged["close_pri"].pct_change()
        merged["return_sec"] = merged["close_sec"].pct_change()
        merged = merged.dropna()

        issues = []
        for _, row in merged.iterrows():
            date = row["date"]

            # 比较涨跌幅（应该一致，不受复权影响）
            ret_diff = abs(row["return_pri"] - row["return_sec"]) * 100
            if ret_diff > self.MAX_RETURN_DIFF_PCT:
                issues.append({
                    "date": str(date)[:10],
                    "field": "return",
                    "primary_return": round(row["return_pri"] * 100, 3),
                    "secondary_return": round(row["return_sec"] * 100, 3),
                    "diff_pct": round(ret_diff, 3),
                })

            # 比较成交量（原始数据，应一致）
            if row["volume_pri"] > 0:
                vol_diff = abs(row["volume_pri"] - row["volume_sec"]) / row["volume_pri"] * 100
                if vol_diff > self.MAX_VOL_DIFF_PCT:
                    issues.append({
                        "date": str(date)[:10],
                        "field": "volume",
                        "primary_volume": int(row["volume_pri"]),
                        "secondary_volume": int(row["volume_sec"]),
                        "diff_pct": round(vol_diff, 2),
                    })

        # 涨跌幅相关性
        return_corr = float(merged["return_pri"].corr(merged["return_sec"]))

        # 判断状态
        n_issues = len(issues)
        if n_issues == 0:
            status = "ok"
        elif n_issues <= 5 and return_corr > 0.99:
            status = "warn"
        else:
            status = "fail"

        return {
            "status": status,
            "symbol": symbol,
            "checked_dates": len(merged),
            "issues": issues,
            "return_corr": round(return_corr, 6),
            "details": {
                "primary_last_close": float(merged["close_pri"].iloc[-1]),
                "secondary_last_close": float(merged["close_sec"].iloc[-1]),
                "primary_return_range": f"{merged['return_pri'].min()*100:.1f}% ~ {merged['return_pri'].max()*100:.1f}%",
                "secondary_return_range": f"{merged['return_sec'].min()*100:.1f}% ~ {merged['return_sec'].max()*100:.1f}%",
            },
        }

    def check_integrity(self, df: pd.DataFrame, symbol: str) -> dict:
        """单源数据完整性检查"""
        issues = []

        # 1. 必须有数据
        if df.empty:
            return {"status": "fail", "reason": "empty", "symbol": symbol}

        # 2. 日期连续性
        if len(df) >= 3:
            date_diffs = df["date"].diff().dropna().apply(lambda x: x.days)
            gaps = date_diffs[date_diffs > 3]
            if len(gaps) > 0:
                issues.append(f"{len(gaps)} date gaps detected")

        # 3. high >= max(open, close)
        invalid_hc = df[df["high"] < df[["open", "close"]].max(axis=1) - 0.001]
        if len(invalid_hc) > 0:
            issues.append(f"{len(invalid_hc)} rows where high < max(open,close)")

        # 4. low <= min(open, close)
        invalid_lc = df[df["low"] > df[["open", "close"]].min(axis=1) + 0.001]
        if len(invalid_lc) > 0:
            issues.append(f"{len(invalid_lc)} rows where low > min(open,close)")

        # 5. volume >= 0
        neg_vol = df[df["volume"] < 0]
        if len(neg_vol) > 0:
            issues.append(f"{len(neg_vol)} rows with negative volume")

        # 6. NaN 检查
        nan_count = df[["open", "high", "low", "close", "volume"]].isna().sum().sum()
        if nan_count > 0:
            issues.append(f"{nan_count} NaN values in OHLCV")

        return {
            "status": "ok" if len(issues) == 0 else "warn",
            "symbol": symbol,
            "rows": len(df),
            "issues": issues,
        }
