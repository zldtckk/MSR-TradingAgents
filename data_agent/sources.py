"""
数据源适配器 — 统一接口封装不同数据源

每个数据源实现:
  fetch(symbol, start_date, end_date, adjust) -> pd.DataFrame
    symbol: "300476"
    adjust: "qfq" (前复权), "hfq" (后复权), None (不复权)
    return: columns = [date, open, high, low, close, volume, amount]
"""
from __future__ import annotations

import abc
import time
from datetime import datetime, timedelta
from typing import Optional

import pandas as pd


class DataSource(abc.ABC):
    """数据源基类"""

    name: str = "base"

    @abc.abstractmethod
    def fetch(
        self,
        symbol: str,
        start_date: str,
        end_date: str,
        adjust: str = "qfq",
    ) -> pd.DataFrame:
        ...

    def __str__(self):
        return f"DataSource({self.name})"


class BaostockSource(DataSource):
    """baostock — 首选数据源"""

    name = "baostock"

    def __init__(self):
        self._logged_in = False

    def _ensure_login(self):
        if not self._logged_in:
            import baostock as bs
            lg = bs.login()
            if lg.error_code != "0":
                raise ConnectionError(f"baostock login failed: {lg.error_msg}")
            self._logged_in = True

    def fetch(
        self,
        symbol: str,
        start_date: str,
        end_date: str,
        adjust: str = "qfq",
    ) -> pd.DataFrame:
        self._ensure_login()
        import baostock as bs

        # 确定交易所前缀
        code_s = str(symbol).strip()
        if code_s.startswith("6") or code_s.startswith("9"):
            bs_code = f"sh.{code_s}"
        else:
            bs_code = f"sz.{code_s}"

        # adjust: 1=不复权, 2=前复权, 3=后复权
        adjust_map = {None: "1", "qfq": "2", "hfq": "3"}
        adjust_code = adjust_map.get(adjust, "2")

        rs = bs.query_history_k_data_plus(
            bs_code,
            "date,open,high,low,close,volume,amount,peTTM,pctChg",
            start_date=start_date,
            end_date=end_date,
            frequency="d",
            adjustflag=adjust_code,
        )
        rows = []
        while rs.next():
            rows.append(rs.get_row_data())

        if not rows:
            return pd.DataFrame()

        df = pd.DataFrame(rows, columns=["date", "open", "high", "low", "close", "volume", "amount", "pe", "pct_chg"])
        for c in ["open", "high", "low", "close", "volume", "amount", "pe", "pct_chg"]:
            df[c] = pd.to_numeric(df[c], errors="coerce")
        df["date"] = pd.to_datetime(df["date"])
        df = df.sort_values("date").reset_index(drop=True)
        return df

    def get_csi300(self) -> list:
        """获取当前 CSI300 成分股列表"""
        self._ensure_login()
        import baostock as bs

        rs = bs.query_hs300_stocks()
        stocks = []
        while rs.next():
            row = rs.get_row_data()
            # row[0] = date, row[1] = "sh.600000"
            code_raw = row[1]  # "sh.600000"
            # 提取纯数字代码
            code = code_raw.replace("sh.", "").replace("sz.", "").strip()
            stocks.append({"code": code, "name": code_raw, "raw": code_raw})
        return stocks

    def get_trade_dates(self, start_date: str, end_date: str) -> list:
        """获取交易日历"""
        self._ensure_login()
        import baostock as bs

        rs = bs.query_trade_dates(start_date=start_date, end_date=end_date)
        dates = []
        while rs.next():
            row = rs.get_row_data()
            if row[1] == "1":  # 1=交易日
                dates.append(row[0])
        return dates

    def close(self):
        if self._logged_in:
            import baostock as bs
            bs.logout()
            self._logged_in = False


class AkshareSource(DataSource):
    """akshare (东方财富源) — 验证/备用"""

    name = "akshare"

    def fetch(
        self,
        symbol: str,
        start_date: str,
        end_date: str,
        adjust: str = "qfq",
    ) -> pd.DataFrame:
        import akshare as ak

        adjust_map = {None: "", "qfq": "qfq", "hfq": "hfq"}
        adj = adjust_map.get(adjust, "qfq")

        df = ak.stock_zh_a_hist(
            symbol=symbol,
            period="daily",
            start_date=start_date.replace("-", ""),
            end_date=end_date.replace("-", ""),
            adjust=adj,
        )
        if df.empty:
            return df

        df = df.rename(columns={
            "日期": "date", "开盘": "open", "最高": "high",
            "最低": "low", "收盘": "close", "成交量": "volume",
            "成交额": "amount", "涨跌幅": "pct_chg",
        })
        # akshare 成交量单位是「手」，转成「股」
        df["volume"] = df["volume"] * 100
        df["date"] = pd.to_datetime(df["date"])
        df = df.sort_values("date").reset_index(drop=True)
        return df[["date", "open", "high", "low", "close", "volume", "amount"]]

    def close(self):
        pass


class YFinanceSource(DataSource):
    """yfinance — 美股数据源"""

    name = "yfinance"

    def fetch(
        self,
        symbol: str,
        start_date: str,
        end_date: str,
        adjust: str = "qfq",
    ) -> pd.DataFrame:
        import yfinance as yf

        ticker = yf.Ticker(symbol)
        df = ticker.history(start=start_date, end=end_date, auto_adjust=True)

        if df.empty:
            return pd.DataFrame()

        df = df.reset_index()
        df = df.rename(columns={
            "Date": "date", "Open": "open", "High": "high",
            "Low": "low", "Close": "close", "Volume": "volume",
        })
        df["date"] = pd.to_datetime(df["date"]).dt.tz_localize(None)
        df["amount"] = 0.0  # yfinance 不提供成交额

        keep_cols = ["date", "open", "high", "low", "close", "volume", "amount"]
        df = df[[c for c in keep_cols if c in df.columns]]
        return df.sort_values("date").reset_index(drop=True)

    def get_info(self, symbol: str) -> dict:
        """获取公司基本信息"""
        import yfinance as yf
        try:
            ticker = yf.Ticker(symbol)
            info = ticker.info
            return {
                "name": info.get("longName") or info.get("shortName", symbol),
                "sector": info.get("sector", ""),
                "industry": info.get("industry", ""),
                "market_cap": info.get("marketCap"),
                "pe_ratio": info.get("trailingPE"),
                "eps": info.get("trailingEps"),
                "dividend_yield": info.get("dividendYield"),
                "beta": info.get("beta"),
                "description": (info.get("longBusinessSummary") or "")[:500],
            }
        except Exception:
            return {"name": symbol, "error": "info fetch failed"}

    def close(self):
        pass
