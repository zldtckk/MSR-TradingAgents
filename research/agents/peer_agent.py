"""
同业对比 Agent — A股 + 美股双市场支持

数据从 DataAgent 获取
"""
from __future__ import annotations

from datetime import datetime


class PeerAgent:
    """同业对比 Agent — A股(baostock) + 美股(yfinance sector)"""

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

    def summary(self, stock_code: str) -> str:
        data = self.analyze(stock_code)
        if data.get("status") != "ok":
            return f"同业数据不可用: {data.get('error', '无数据')}"

        market = data.get('market', '?')
        lines = [f"  报告日期: {data.get('report_date', '?')}  市场: {market}"]
        lines.append(f"  行业: {data['industry']}")

        t = data.get("target", {})
        if t:
            mc = t.get("market_cap")
            mc_str = _fmt_cap(mc, market) if mc else "N/A"
            lines.append(f"  目标公司: {t.get('name', '?')}")
            lines.append(f"    市值: {mc_str}   PE: {_v(t.get('pe'))}")

            if market == "US":
                if t.get("roe") is not None:
                    lines.append(f"    ROE: {_pct(t.get('roe'))}%")
                if t.get("revenue_growth") is not None:
                    lines.append(f"    营收增长: {_pct(t.get('revenue_growth'))}%")

        if market == "US":
            v = data.get("valuation", {})
            pe_vs = v.get("pe_vs_industry", {})
            if pe_vs:
                st = pe_vs["status"]
                icon = "+" if pe_vs["diff"] > 0 else ""
                lines.append(f"    PE vs 行业: {pe_vs['company']} vs {pe_vs['industry']} ({icon}{pe_vs['diff']:.1f} {st})")

            bm = data.get("benchmarks", {})
            if bm:
                parts = []
                if bm.get("forward_pe"):
                    parts.append(f"fwdPE={bm['forward_pe']:.1f}")
                if bm.get("beta"):
                    parts.append(f"beta={bm['beta']:.2f}")
                if bm.get("short_pct_float") is not None:
                    parts.append(f"short={_pct(bm['short_pct_float'])}%")
                if parts:
                    lines.append(f"    指标: {', '.join(parts)}")
                hi52 = bm.get("52w_high")
                lo52 = bm.get("52w_low")
                if hi52 and lo52:
                    lines.append(f"    52周: ${hi52:.2f} - ${lo52:.2f}")
        else:
            r = data.get("ranking", {})
            if r:
                lines.append(f"  行业排名:")
                for k, v in r.items():
                    lines.append(f"    {k}: {v.get('rank','?')}/{v.get('total','?')}")
            if data.get("peers"):
                lines.append(f"  同业前5:")
                lines.append(f"    {'代码':<10} {'市值':>12} {'PE':>8}")
                for p in data["peers"][:5]:
                    mc = _fmt_cap(p.get('market_cap'), market)
                    lines.append(f"    {p['code']:<10} {mc:>12} {_v(p.get('pe')):>8}")

        return "\n".join(lines)

    # ── A股 ──

    def _analyze_cn(self, stock_code: str, da) -> dict:
        raw_info = da.get_industry_info(stock_code)
        if raw_info.get("status") != "ok":
            return raw_info

        info = raw_info.get("info", {})
        industry = info.get("行业", info.get("industry", "未知"))

        target = da.get_stock_snapshot(stock_code)
        raw_peers = da.get_industry_stocks(industry)
        peer_codes = raw_peers.get("stocks", []) if raw_peers.get("status") == "ok" else []
        pe_map = raw_peers.get("pe_map", {})

        peers = []
        all_peers = []
        for code in peer_codes[:15]:
            snap = da.get_stock_snapshot(code) if code != stock_code else target
            if snap.get("status") == "ok":
                entry = {
                    "code": code,
                    "name": snap.get("name", code),
                    "market_cap": snap.get("market_cap"),
                    "pe": pe_map.get(code),
                }
                all_peers.append(entry)
                peers.append(entry)

        return {
            "status": "ok",
            "market": "CN",
            "stock_code": stock_code,
            "company_name": info.get("股票名称", stock_code),
            "report_date": datetime.now().strftime("%Y-%m-%d"),
            "industry": industry,
            "peers_count": len(all_peers),
            "target": {
                "name": target.get("name", stock_code),
                "market_cap": target.get("market_cap"),
                "pe": pe_map.get(stock_code),
            },
            "peers": peers,
            "ranking": {},
        }

    # ── 美股 ──

    def _analyze_us(self, symbol: str, da) -> dict:
        info = da.get_us_stock_info(symbol)
        industry = info.get("industry", info.get("sector", "Unknown"))
        sector = info.get("sector", "")

        price = da.get_stock_price(symbol)
        target = {
            "name": info.get("name", symbol),
            "market_cap": info.get("market_cap"),
            "pe": info.get("pe_ratio"),
            "pb": info.get("pb_ratio"),
            "roe": info.get("roe"),
            "debt_to_equity": info.get("debt_to_equity"),
            "revenue_growth": info.get("revenue_growth"),
            "profit_margin": info.get("profit_margin"),
        }

        # 从 yfinance 获取 sector/industry 层面的对比基准
        import yfinance as yf
        benchmarks = {}
        try:
            ticker = yf.Ticker(symbol)
            t_info = ticker.info

            # 行业平均估值
            benchmarks = {
                "sector_pe": t_info.get("sectorPe", None),
                "industry_pe": t_info.get("industryPe", None),
                "forward_pe": t_info.get("forwardPE", None),
                "peg_ratio": t_info.get("pegRatio", None),
                "short_ratio": t_info.get("shortRatio", None),
                "short_pct_float": t_info.get("shortPercentOfFloat", None),
                "dividend_yield": t_info.get("dividendYield", None),
                "beta": t_info.get("beta", None),
                "52w_high": t_info.get("fiftyTwoWeekHigh", None),
                "52w_low": t_info.get("fiftyTwoWeekLow", None),
            }

            # 行业名称补充
            industry = t_info.get("industry", industry)
            sector = t_info.get("sector", sector)
        except Exception:
            pass

        # 估值对比
        valuation = {}
        if target.get("pe") and benchmarks.get("industry_pe"):
            diff = target["pe"] - benchmarks["industry_pe"]
            valuation["pe_vs_industry"] = {
                "company": round(target["pe"], 2),
                "industry": round(benchmarks["industry_pe"], 2),
                "diff": round(diff, 2),
                "status": "premium" if diff > 0 else "discount",
            }

        return {
            "status": "ok",
            "market": "US",
            "stock_code": symbol,
            "company_name": info.get("name", symbol),
            "report_date": datetime.now().strftime("%Y-%m-%d"),
            "industry": f"{sector} / {industry}" if sector else industry,
            "target": target,
            "benchmarks": benchmarks,
            "valuation": valuation,
        }


def _v(val):
    if val is None:
        return "N/A"
    return val


def _pct(val) -> str:
    if val is None:
        return "N/A"
    try:
        v = float(val)
        if v < 1:
            return f"{v * 100:.2f}"
        return f"{v:.2f}"
    except (ValueError, TypeError):
        return str(val)


def _fmt_cap(mc, market: str) -> str:
    if mc is None:
        return "N/A"
    if market == "US":
        if mc >= 1e12:
            return f"${mc/1e12:.2f}T"
        return f"${mc/1e9:.2f}B"
    else:
        if mc >= 1e8:
            return f"{mc/1e8:.2f}亿"
        return f"{mc/1e4:.0f}万"
