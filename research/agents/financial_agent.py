"""
财报解读 Agent — A股 + 美股双市场支持

数据从 DataAgent 获取。
输出遵循 Schema: 数值字段存 float，显示字段存 _display 后缀。
"""
from __future__ import annotations

from datetime import datetime

import pandas as pd

from ..schemas import as_number, format_amount, format_pct


class FinancialAgent:
    """财报解读 Agent — A股(baostock) + 美股(yfinance)"""

    def __init__(self, data_agent=None):
        self._data_agent = data_agent

    def analyze(self, stock_code: str) -> dict:
        da = self._data_agent
        if da is None:
            return {"status": "error", "error": "No DataAgent", "stock_code": stock_code}

        today = datetime.now().strftime("%Y-%m-%d")

        if da.is_us_stock(stock_code):
            return self._analyze_us(stock_code, da, today)
        else:
            return self._analyze_cn(stock_code, da, today)

    def summary(self, stock_code: str) -> str:
        data = self.analyze(stock_code)
        if data.get("status") != "ok":
            return f"财报数据不可用: {data.get('error', '无数据')}"

        data_date = data.get('data_date', '?')
        market = data.get('market', '?')
        currency = "$" if market == "US" else "元"
        lines = [f"  市场: {market} | 数据日期: {data_date} | 最新价: {data.get('latest_price', 'N/A')} {currency}"]

        abs_ = data.get("abstract", {})

        if abs_:
            y = abs_.get("latest_year", {})
            if y:
                lines.append(f"  最新年报 ({y.get('period','?')}):")
                lines.append(f"    营收: {y.get('revenue_display', _v(y.get('revenue')))}")
                lines.append(f"    净利润: {y.get('net_profit_display', _v(y.get('net_profit')))}")
                lines.append(f"    毛利率: {_v(y.get('gross_margin'))}%")

            q = abs_.get("latest_quarter", {})
            if q:
                lines.append(f"  最新季度 ({q.get('period','?')}):")
                lines.append(f"    营收: {q.get('revenue_display', _v(q.get('revenue')))}")
                lines.append(f"    净利润: {q.get('net_profit_display', _v(q.get('net_profit')))}")

        ind = data.get("indicators", {}).get("latest", {})
        if ind:
            lines.append(f"  核心指标:")
            lines.append(f"    ROE: {_v(ind.get('roe'))}%")
            if ind.get('roa') is not None:
                lines.append(f"    ROA: {_v(ind.get('roa'))}%")
            lines.append(f"    负债率: {_v(ind.get('debt_ratio'))}%")

        return "\n".join(lines)

    # ── A股 ──

    def _analyze_cn(self, stock_code: str, da, today: str) -> dict:
        raw_abs = da.get_financial_abstract(stock_code)
        abstract = {}
        if raw_abs.get("status") == "ok":
            abstract = self._parse_abstract(raw_abs["data"])

        raw_ind = da.get_financial_indicators(stock_code)
        indicators = {}
        if raw_ind.get("status") == "ok":
            indicators = self._parse_indicators(raw_ind["data"])

        df_kline = da._primary.fetch(stock_code, "2026-01-01", today, adjust="qfq")

        latest_price = None
        latest_date = None
        if df_kline is not None and not df_kline.empty:
            latest_price = round(float(df_kline["close"].iloc[-1]), 2)
            latest_date = str(df_kline["date"].iloc[-1])[:10]

        return {
            "status": "ok",
            "market": "CN",
            "stock_code": stock_code,
            "data_date": latest_date,
            "report_date": today,
            "source": f"{raw_abs.get('source','?')} + {raw_ind.get('source','?')}",
            "abstract": abstract,
            "indicators": indicators,
            "latest_price": latest_price,
        }

    # ── 美股 ──

    def _analyze_us(self, symbol: str, da, today: str) -> dict:
        import yfinance as yf

        price = da.get_stock_price(symbol)
        latest_price = price.get("close")
        latest_date = price.get("date")

        try:
            ticker = yf.Ticker(symbol)
            info = ticker.info

            # financials
            abstract = {}
            try:
                income = ticker.financials  # annual
                if not income.empty:
                    latest_fy = income.columns[0]
                    fy_str = str(latest_fy)[:10] if hasattr(latest_fy, 'strftime') else str(latest_fy)
                    row = income.iloc[:, 0]
                    rev = float(row.get("Total Revenue", 0) or 0)
                    np_val = float(row.get("Net Income", 0) or 0)
                    abstract["latest_year"] = {
                        "period": fy_str[:4] + "年报",
                        "revenue": rev,
                        "revenue_display": format_amount(rev, "US"),
                        "net_profit": np_val,
                        "net_profit_display": format_amount(np_val, "US"),
                        "gross_margin": _calc_gm(income, 0),
                    }
            except Exception:
                pass

            try:
                q_income = ticker.quarterly_financials
                if not q_income.empty:
                    q_row = q_income.iloc[:, 0]
                    q_date = str(q_income.columns[0])[:10]
                    rev = float(q_row.get("Total Revenue", 0) or 0)
                    np_val = float(q_row.get("Net Income", 0) or 0)
                    abstract["latest_quarter"] = {
                        "period": q_date,
                        "revenue": rev,
                        "revenue_display": format_amount(rev, "US"),
                        "net_profit": np_val,
                        "net_profit_display": format_amount(np_val, "US"),
                    }
            except Exception:
                pass

            indicators = {"latest": {
                "roe": _pct(info.get("returnOnEquity")),
                "roa": _pct(info.get("returnOnAssets")),
                "debt_ratio": _pct(info.get("debtToEquity")),
            }}
        except Exception as e:
            abstract = {}
            indicators = {}
            print(f"[FinancialAgent] yfinance error: {e}")

        return {
            "status": "ok",
            "market": "US",
            "stock_code": symbol,
            "data_date": latest_date,
            "report_date": today,
            "source": "yfinance",
            "abstract": abstract,
            "indicators": indicators,
            "latest_price": round(latest_price, 2) if latest_price else None,
        }

    # ── A股解析 (保留不变) ──

    def _parse_abstract(self, df: pd.DataFrame) -> dict:
        known = [
            "序号", "指标名称",
            "20260331", "20251231", "20250930", "20250630",
            "20250331", "20241231", "20240930", "20240630",
            "20240331", "20231231", "20230930", "20230630", "20230331",
            "20221231", "20220930", "20220630", "20220331",
            "20211231", "20210930", "20210630", "20210331",
        ]
        col_map = {}
        for i, name in enumerate(known):
            if i < len(df.columns):
                col_map[df.columns[i]] = name
        df = df.rename(columns=col_map)
        df["指标名称"] = df["指标名称"].astype(str).str.strip()

        result = {}
        net_profit_row = df[df["指标名称"].str.contains("净利润", na=False)]
        revenue_row = df[df["指标名称"].str.contains("营收|收入", na=False)]

        if not net_profit_row.empty:
            row = net_profit_row.iloc[0]
            if "20251231" in row.index:
                np_val = round(float(row["20251231"]) / 1e8, 2)
                result["latest_year"] = {
                    "period": "2025年报",
                    "net_profit": np_val,
                    "net_profit_display": f"{np_val}亿",
                }
            if "20260331" in row.index:
                np_val = round(float(row["20260331"]) / 1e8, 2)
                result["latest_quarter"] = {
                    "period": "2026Q1",
                    "net_profit": np_val,
                    "net_profit_display": f"{np_val}亿",
                }

        if not revenue_row.empty:
            row = revenue_row.iloc[0]
            if "20251231" in row.index and "latest_year" in result:
                rev_val = round(float(row["20251231"]) / 1e8, 2)
                result["latest_year"]["revenue"] = rev_val
                result["latest_year"]["revenue_display"] = f"{rev_val}亿"
            if "20260331" in row.index and "latest_quarter" in result:
                rev_val = round(float(row["20260331"]) / 1e8, 2)
                result["latest_quarter"]["revenue"] = rev_val
                result["latest_quarter"]["revenue_display"] = f"{rev_val}亿"

        gm_row = df[df["指标名称"].str.contains("毛利率", na=False)]
        if not gm_row.empty:
            row = gm_row.iloc[0]
            if "20251231" in row.index and "latest_year" in result:
                result["latest_year"]["gross_margin"] = round(float(row["20251231"]), 2)

        cf_row = df[df["指标名称"].str.contains("经营现金流", na=False)]
        if not cf_row.empty:
            row = cf_row.iloc[0]
            if "20251231" in row.index and "latest_year" in result:
                cf_val = round(float(row["20251231"]) / 1e8, 2)
                result["latest_year"]["operating_cf"] = cf_val
                result["latest_year"]["operating_cf_display"] = f"{cf_val}亿"

        return result

    def _parse_indicators(self, df: pd.DataFrame) -> dict:
        if df.empty:
            return {}
        if "日期" in df.columns:
            date_col = "日期"
        elif "报告期" in df.columns:
            date_col = "报告期"
        else:
            date_col = df.columns[0]

        latest = df.sort_values(date_col, ascending=False)
        if latest.empty:
            return {}
        row = latest.iloc[0]
        indicators = {}
        for col in df.columns:
            col_s = str(col)
            if "ROE" in col_s.upper() or "净资产收益率" in col_s:
                try:
                    v = row[col]
                    indicators["roe"] = round(float(v) * 100, 2) if pd.notna(v) else None
                except (ValueError, TypeError):
                    pass
            if "ROA" in col_s.upper() or "总资产报酬率" in col_s:
                try:
                    v = row[col]
                    indicators["roa"] = round(float(v) * 100, 2) if pd.notna(v) else None
                except (ValueError, TypeError):
                    pass
            if "负债" in col_s and "率" in col_s:
                try:
                    v = row[col]
                    indicators["debt_ratio"] = round(float(v) * 100, 2) if pd.notna(v) else None
                except (ValueError, TypeError):
                    pass
        return {"latest": indicators}


def _v(val):
    if val is None:
        return "N/A"
    if isinstance(val, float):
        return f"{val:.2f}"
    return str(val)


def _fmt_usd(val) -> str:
    if val is None or val == 0:
        return "N/A"
    v = float(val)
    if abs(v) >= 1e9:
        return f"${v/1e9:.2f}B"
    elif abs(v) >= 1e6:
        return f"${v/1e6:.1f}M"
    return f"${v:.0f}"


def _pct(val) -> float | None:
    if val is None:
        return None
    return round(float(val) * 100, 2)


def _calc_gm(income_df, col_idx: int) -> float:
    try:
        row = income_df.iloc[:, col_idx]
        rev = row.get("Total Revenue", 0)
        cogs = row.get("Cost Of Revenue", 0) or row.get("Cost of Goods Sold", 0)
        if rev and cogs:
            return round((rev - cogs) / rev * 100, 2)
    except Exception:
        pass
    return None
