"""
研报解读 Agent — A股 + 美股双市场支持

A股: 东方财富券商研报
美股: yfinance 分析师评级/目标价/盈利预测
"""
from __future__ import annotations

from datetime import datetime

import pandas as pd


class ReportAgent:
    """研报解读 Agent — A股(东方财富) + 美股(yfinance analyst)"""

    def __init__(self, data_agent=None):
        self._data_agent = data_agent

    def analyze(self, stock_code: str) -> dict:
        """拉取并分析券商研报/分析师评级"""
        da = self._data_agent
        if da is None:
            return {"status": "error", "error": "No DataAgent provided", "stock_code": stock_code}

        if da.is_us_stock(stock_code):
            return self._analyze_us(stock_code, da)
        else:
            return self._analyze_cn(stock_code, da)

    def _analyze_cn(self, stock_code: str, da) -> dict:
        raw = da.get_research_reports(stock_code)
        if raw.get("status") != "ok":
            return raw

        df = raw["data"]

        # 重命名列
        known_names = [
            "序号", "股票代码", "股票名称", "研究报告名称",
            "研究员", "机构", "评级", "评级上次",
            "预测2026净利润", "预测2026PE",
            "预测2027净利润", "预测2027PE",
            "预测2028净利润", "预测2028PE",
            "行业", "日期", "PDF链接",
        ]
        col_map = {}
        for i, name in enumerate(known_names):
            if i < len(df.columns):
                col_map[df.columns[i]] = name
        df = df.rename(columns=col_map)

        # 评级分布
        rating_counts = {}
        if "评级" in df.columns:
            rating_counts = df["评级"].value_counts().to_dict()

        # 目标价提取
        target_prices = self._extract_target_prices(df)

        # 最新10条
        date_col = "日期"
        latest = df.sort_values(date_col, ascending=False).head(10)
        reports = []
        for _, row in latest.iterrows():
            r = {}
            for col in known_names:
                if col in row.index:
                    val = row[col]
                    try:
                        if pd.isna(val):
                            val = None
                    except Exception:
                        pass
                    r[col] = val
            reports.append(r)

        # 盈利预测共识
        consensus = {}
        for label in ["预测2026净利润", "预测2027净利润", "预测2028净利润",
                       "预测2026PE", "预测2027PE", "预测2028PE"]:
            if label in df.columns:
                vals = pd.to_numeric(df[label], errors="coerce").dropna()
                if not vals.empty:
                    consensus[label] = {
                        "mean": round(float(vals.mean()), 2),
                        "min": round(float(vals.min()), 2),
                        "max": round(float(vals.max()), 2),
                        "count": int(len(vals)),
                    }

        return {
            "status": "ok",
            "stock_code": stock_code,
            "report_date": datetime.now().strftime("%Y-%m-%d"),
            "total_reports": len(df),
            "source": raw.get("source", "未知"),
            "latest_reports": reports,
            "rating_distribution": rating_counts,
            "consensus": consensus,
            "target_prices": target_prices,
        }

    # ── 美股 ──

    def _analyze_us(self, symbol: str, da) -> dict:
        try:
            import yfinance as yf

            ticker = yf.Ticker(symbol)
            info = ticker.info

            # 分析师目标价
            target_prices = []
            try:
                pt = ticker.analyst_price_targets
                if pt:
                    target_prices = [
                        {"label": "current", "price": getattr(pt, "current", None)},
                        {"label": "mean", "price": getattr(pt, "mean", None)},
                        {"label": "high", "price": getattr(pt, "high", None)},
                        {"label": "low", "price": getattr(pt, "low", None)},
                    ]
                    target_prices = [t for t in target_prices if t["price"] is not None]
            except Exception:
                pass

            # 分析师评级分布
            rating_counts = {}
            latest_recs = []
            try:
                recs = ticker.recommendations
                if recs is not None and not recs.empty:
                    # yfinance 返回 consensus 表格: period, strongBuy, buy, hold, sell, strongSell
                    cols = list(recs.columns)
                    if "strongBuy" in cols or "buy" in cols:
                        for _, row in recs.iterrows():
                            period = str(row.get("period", ""))
                            entry = {"period": period}
                            for grade in ["strongBuy", "buy", "hold", "sell", "strongSell"]:
                                if grade in row.index:
                                    v = int(row.get(grade, 0))
                                    entry[grade] = v
                                    if period == "0m":
                                        rating_counts[grade] = v
                            latest_recs.append(entry)
                        latest_recs.sort(key=lambda x: x.get("period", ""))
                    else:
                        # 旧格式: Firm, To Grade, From Grade
                        for idx, row in recs.iterrows():
                            latest_recs.append({
                                "date": str(idx)[:10],
                                "firm": str(row.get("Firm", "")),
                                "action": str(row.get("To Grade", "")),
                            })
            except Exception:
                pass

            # 盈利预测
            consensus = {}
            try:
                est = ticker.earnings_estimate
                if est is not None and not est.empty:
                    latest_est = est.iloc[-1]
                    consensus = {
                        "avg_estimate": round(float(latest_est.get("avgEstimates", 0)), 4) if "avgEstimates" in latest_est else None,
                        "low_estimate": round(float(latest_est.get("lowEstimates", 0)), 4) if "lowEstimates" in latest_est else None,
                        "high_estimate": round(float(latest_est.get("highEstimates", 0)), 4) if "highEstimates" in latest_est else None,
                        "num_analysts": int(latest_est.get("numberOfAnalysts", 0)),
                        "growth": round(float(latest_est.get("growth", 0)), 4) if "growth" in latest_est else None,
                    }
                    consensus["quarter"] = str(est.index[-1])[:10]
            except Exception:
                pass

            count_str = f"{info.get('numberOfAnalystOpinions', '?')} coverage"

            result = {
                "status": "ok",
                "market": "US",
                "stock_code": symbol,
                "report_date": datetime.now().strftime("%Y-%m-%d"),
                "total_reports": info.get("numberOfAnalystOpinions", 0),
                "count_str": count_str,
                "source": "yfinance",
                "latest_reports": latest_recs,
                "rating_distribution": rating_counts,
                "consensus": consensus,
                "target_prices": target_prices,
            }
            return result
        except Exception as e:
            return {"status": "error", "error": str(e), "stock_code": symbol}

    def summary(self, stock_code: str) -> str:
        data = self.analyze(stock_code)
        if data.get("status") != "ok":
            return f"研报数据不可用: {data.get('error', '无数据')}"

        report_date = data.get('report_date', '?')
        market = data.get('market', 'CN')
        lines = [f"  报告日期: {report_date} | 来源: {data['source']}"]

        if market == "US":
            lines.append(f"  分析师覆盖: {data.get('count_str', '?')}")

            tp = data.get("target_prices", [])
            if tp:
                parts = [f"{t['label']}=${t['price']:.2f}" for t in tp if t.get("price")]
                if parts:
                    lines.append(f"  目标价: {', '.join(parts)}")

            cons = data.get("consensus", {})
            if cons and cons.get("avg_estimate"):
                lines.append(f"  下季EPS预测: avg={cons.get('avg_estimate')}, "
                             f"range={cons.get('low_estimate')}~{cons.get('high_estimate')}, "
                             f"growth={cons.get('growth', '?')}")

            recs = data.get("latest_reports", [])
            if recs:
                # 新格式: consensus (period, strongBuy, buy, hold, sell, strongSell)
                if recs and "strongBuy" in recs[0]:
                    lines.append("  分析师共识:")
                    cur = recs[0]  # 0m = current
                    lines.append(f"    强烈买入:{cur.get('strongBuy',0)} 买入:{cur.get('buy',0)} "
                                 f"持有:{cur.get('hold',0)} 卖出:{cur.get('sell',0)} "
                                 f"强烈卖出:{cur.get('strongSell',0)}")
                else:
                    lines.append("  最新评级变动:")
                    for r in recs[:5]:
                        lines.append(f"    [{r.get('date','?')}] {r.get('firm','?')}: {r.get('action','?')}")
        else:
            lines.append(f"  近期研报: {data['total_reports']} 份")
            rating = data["rating_distribution"]
            if rating:
                lines.append("  评级: " + ", ".join(f"{k} {v}份" for k, v in sorted(rating.items())))
            consensus = data["consensus"]
            if consensus:
                lines.append("  盈利预测(均值):")
                for k, v in consensus.items():
                    if "净利润" in k:
                        lines.append(f"    {k}: {v['mean']:.2f}亿 ({v['min']:.2f}~{v['max']:.2f})")
            lines.append("  最新研报:")
            for r in data["latest_reports"][:3]:
                name = r.get("研究报告名称", "?")
                org = r.get("机构", "?")
                dt = str(r.get("日期", "?"))[:10]
                lines.append(f"    [{dt}] {org}: {str(name)[:60]}")

        return "\n".join(lines)

    def _extract_target_prices(self, df: pd.DataFrame) -> list:
        targets = []
        if "研究报告名称" in df.columns:
            import re
            for _, row in df.iterrows():
                name = str(row.get("研究报告名称", ""))
                m = re.search(r"目标[价格][：:]?\s*(\d+\.?\d*)", name)
                if m:
                    try:
                        targets.append({
                            "price": float(m.group(1)),
                            "org": str(row.get("机构", "?")),
                            "date": str(row.get("日期", "?"))[:10],
                        })
                    except ValueError:
                        pass
        return targets
