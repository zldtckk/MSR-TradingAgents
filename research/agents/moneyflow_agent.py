"""
资金流向 Agent — A股 + 美股双市场支持

A股: 东方财富个股资金流向（主力/大单/中单/小单）
美股: yfinance 机构持仓 + 大股东 + 成交量分析

输出遵循 Schema: 数值字段存 float，显示字段存 _display 后缀。
"""
from __future__ import annotations

from datetime import datetime

import pandas as pd

from ..schemas import as_number, format_amount


class MoneyFlowAgent:
    """资金流向 Agent — A股(东方财富) + 美股(yfinance 机构/成交量)"""

    def __init__(self, data_agent=None):
        self._data_agent = data_agent

    def analyze(self, stock_code: str) -> dict:
        da = self._data_agent
        if da is None:
            return {"status": "error", "error": "No DataAgent", "stock_code": stock_code}

        if da.is_us_stock(stock_code):
            return self._analyze_us(stock_code, da)
        else:
            return self._analyze_cn(stock_code, da)

    def _analyze_cn(self, stock_code: str, da) -> dict:
        result = {"stock_code": stock_code}

        raw_flow = da.get_money_flow(stock_code)
        if raw_flow.get("status") == "ok":
            result["individual_flow"] = self._parse_flow(raw_flow["data"])
        else:
            result["individual_flow"] = {"status": "error", "error": raw_flow.get("error", "无数据")}

        result["source"] = raw_flow.get("source", "东方财富")
        result["report_date"] = datetime.now().strftime("%Y-%m-%d")
        result["status"] = "ok"
        result["market"] = "CN"
        return result

    def _analyze_us(self, symbol: str, da) -> dict:
        try:
            import yfinance as yf

            ticker = yf.Ticker(symbol)
            info = ticker.info

            # 机构持仓
            holders = []
            inst_pct = None
            try:
                inst = ticker.institutional_holders
                if inst is not None and not inst.empty:
                    inst_sorted = inst.sort_values("Shares", ascending=False).head(10)
                    for _, row in inst_sorted.iterrows():
                        holders.append({
                            "holder": str(row.get("Holder", "")),
                            "shares": int(row.get("Shares", 0)),
                            "pct": round(float(row.get("pctHeld", 0)) * 100, 2),
                            "value": int(row.get("Value", 0)),
                            "date": str(row.get("Date Reported", ""))[:10],
                        })
                    inst_pct = round(float(info.get("heldPercentInstitutions", 0)) * 100, 2)
            except Exception:
                pass

            # 大股东
            major = []
            insider_pct = None
            try:
                mj = ticker.major_holders
                if mj is not None and not mj.empty:
                    for _, row in mj.iterrows():
                        major.append({
                            "category": row.iloc[0],
                            "pct": round(float(row.iloc[1]) * 100, 2),
                        })
                    insider_pct = round(float(info.get("heldPercentInsiders", 0)) * 100, 2)
            except Exception:
                pass

            # 成交量分析（从最近行情数据）
            volume_analysis = {}
            price = da.get_stock_price(symbol)
            if price.get("status") == "ok":
                volume_analysis["latest_price"] = round(price["close"], 2)
                volume_analysis["latest_volume"] = int(price.get("volume", 0))
                # 最近几天的成交量趋势
                df = da.fetch_stock(symbol, "2026-04-20", datetime.now().strftime("%Y-%m-%d"))
                if df is not None and not df.empty and "volume" in df.columns:
                    vols = df["volume"].tail(10)
                    avg_vol = float(vols.mean())
                    latest_vol = float(vols.iloc[-1])
                    volume_analysis["avg_volume_10d"] = int(avg_vol)
                    volume_analysis["vol_ratio"] = round(latest_vol / avg_vol, 2) if avg_vol > 0 else 1.0
                    # OBV 趋势
                    if "close" in df.columns:
                        df_copy = df.tail(20).copy()
                        df_copy["direction"] = df_copy["close"].diff().apply(
                            lambda x: 1 if x > 0 else (-1 if x < 0 else 0)
                        )
                        df_copy["obv_inc"] = df_copy["direction"] * df_copy["volume"]
                        obv_trend = df_copy["obv_inc"].sum()
                        volume_analysis["obv_trend"] = "accumulating" if obv_trend > 0 else "distributing"

            return {
                "status": "ok",
                "market": "US",
                "stock_code": symbol,
                "report_date": datetime.now().strftime("%Y-%m-%d"),
                "source": "yfinance",
                "holders": holders,
                "inst_pct": inst_pct,
                "insider_pct": insider_pct,
                "major_holders": major,
                "volume_analysis": volume_analysis,
            }
        except Exception as e:
            return {"status": "error", "error": str(e), "stock_code": symbol}

    def summary(self, stock_code: str) -> str:
        data = self.analyze(stock_code)
        report_date = data.get('report_date', '?')
        lines = [f"  报告日期: {report_date}"]

        if data.get("status") != "ok":
            return f"  资金流向数据不可用: {data.get('error', '无数据')}"

        if data.get("market") == "US":
            va = data.get("volume_analysis", {})
            if va:
                lines.append(f"  最新价: ${va.get('latest_price', 'N/A')}")
                lines.append(f"  最新成交量: {_fmt_vol(va.get('latest_volume', 0))}")
                vol_ratio = va.get("vol_ratio", 1)
                label = "放量" if vol_ratio > 1.2 else ("缩量" if vol_ratio < 0.8 else "正常")
                lines.append(f"  量比(10日均): {vol_ratio:.2f} ({label})")
                if va.get("obv_trend"):
                    lines.append(f"  OBV趋势: {va['obv_trend']}")

            inst_pct = data.get("inst_pct")
            if inst_pct is not None:
                lines.append(f"  机构持股: {inst_pct}%")
            insider_pct = data.get("insider_pct")
            if insider_pct is not None:
                lines.append(f"  内部人持股: {insider_pct}%")

            mj = data.get("major_holders", [])
            if mj:
                lines.append("  大股东分布:")
                for m in mj[:4]:
                    lines.append(f"    {m['category']}: {m['pct']:.2f}%")

            holders = data.get("holders", [])
            if holders:
                lines.append("  机构持仓(Top 5):")
                for h in holders[:5]:
                    lines.append(f"    {h['holder']}: {_fmt_shares(h['shares'])} ({h['pct']:.2f}%)")
        else:
            flow = data.get("individual_flow", {})
            if flow and "status" not in flow:
                latest = flow.get("latest", {})
                if latest:
                    lines.append("  最新资金流向:")
                    mn = latest.get("main_net")
                    mn_disp = latest.get("main_net_display", f"{mn:.2f}" if mn else "N/A")
                    lines.append(f"    主力净流入: {mn_disp}")
                    sn = latest.get("small_net")
                    sn_disp = latest.get("small_net_display", f"{sn:.2f}" if sn else "N/A")
                    lines.append(f"    小单净流入: {sn_disp}")

        return "\n".join(lines) if len(lines) > 1 else "资金流向数据不可用"

    # ── 解析 ──

    def _parse_flow(self, df: pd.DataFrame) -> dict:
        cols = list(df.columns)
        result = {"latest": {}, "trend_5day": []}

        recent = df.head(5)
        for _, row in recent.iterrows():
            entry = {}
            for i, col in enumerate(cols):
                entry[col] = row.iloc[i]
            result["trend_5day"].append(entry)

        if not recent.empty:
            row = recent.iloc[0]
            for i, col in enumerate(cols):
                val = row.iloc[i]
                col_s = str(col)
                num, display = self._parse_flow_val(val)
                if "主力" in col_s and "净流入" in col_s:
                    result["latest"]["main_net"] = num
                    result["latest"]["main_net_display"] = display
                elif "小单" in col_s and "净流入" in col_s:
                    result["latest"]["small_net"] = num
                    result["latest"]["small_net_display"] = display
                elif "中单" in col_s and "净流入" in col_s:
                    result["latest"]["medium_net"] = num
                    result["latest"]["medium_net_display"] = display
                elif "大单" in col_s and "净流入" in col_s:
                    result["latest"]["large_net"] = num
                    result["latest"]["large_net_display"] = display

        return result

    @staticmethod
    def _parse_flow_val(val) -> tuple:
        """返回 (float数值, str显示)。

        比如 val=152000000 → (1.52, "1.52亿")
        """
        try:
            v = float(val)
            if abs(v) >= 1e8:
                return round(v / 1e8, 2), f"{v/1e8:.2f}亿"
            elif abs(v) >= 1e4:
                return round(v / 1e4, 2), f"{v/1e4:.2f}万"
            return round(v, 2), f"{v:.2f}"
        except (ValueError, TypeError):
            return 0.0, str(val)


def _fmt_vol(n: int) -> str:
    if n >= 1e9:
        return f"{n/1e9:.2f}B"
    elif n >= 1e6:
        return f"{n/1e6:.1f}M"
    elif n >= 1e3:
        return f"{n/1e3:.1f}K"
    return str(n)


def _fmt_shares(n: int) -> str:
    if n >= 1e9:
        return f"{n/1e9:.2f}B"
    elif n >= 1e6:
        return f"{n/1e6:.1f}M"
    elif n >= 1e3:
        return f"{n/1e3:.1f}K"
    return str(n)
