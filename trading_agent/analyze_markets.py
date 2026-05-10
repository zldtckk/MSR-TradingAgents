"""HyperLiquid 市场分析 — 主流交易品种"""
from __future__ import annotations

import sys
from pathlib import Path
sys.path.insert(0, str(Path.home() / "quant_trading"))

from trading_agent.clients.hyperliquid_client import HyperLiquidClient


def main():
    client = HyperLiquidClient()
    client.connect()

    data = client.info.meta_and_asset_ctxs()
    universe = data[0]["universe"]
    ctxs = data[1]

    markets = []
    for i, asset in enumerate(universe):
        ctx = ctxs[i]
        try:
            name = asset["name"]
            mid = float(ctx.get("midPx") or 0)
            funding = float(ctx.get("funding") or 0)
            oi = float(ctx.get("openInterest") or 0)
            vol = float(ctx.get("dayNtlVlm") or 0)
            prev = float(ctx.get("prevDayPx") or 0)
            base_vol = float(ctx.get("dayBaseVlm") or 0)
            leverage = asset.get("maxLeverage", 10)
            if vol > 0 or oi > 0:
                markets.append({
                    "name": name, "mid": mid, "funding": funding,
                    "oi": oi, "vol": vol, "prev": prev,
                    "base_vol": base_vol, "leverage": leverage,
                })
        except Exception as e:
            pass

    markets.sort(key=lambda x: x["vol"], reverse=True)
    total_vol = sum(m["vol"] for m in markets)

    print(f"HyperLiquid 永续合约市场分析")
    print(f"{'='*70}")
    print(f"活跃合约数: {len(markets)}")
    print(f"24h 总成交额: ${total_vol:,.0f}")
    print()

    # 头部品种
    hdr = f"{'#':>3s} {'币种':>8s} {'价格':>10s} {'24h成交额':>16s} {'占比':>7s} {'持仓量(OI)':>14s} {'资金费率':>10s} {'涨跌幅':>8s}"
    print(hdr)
    print("-" * len(hdr))
    for rank, m in enumerate(markets[:20], 1):
        change = ((m["mid"] - m["prev"]) / m["prev"] * 100) if m["prev"] > 0 else 0
        share = m["vol"] / total_vol * 100 if total_vol > 0 else 0
        funding_bps = m["funding"] * 10000
        print(f"{rank:>3d} {m['name']:>8s} {m['mid']:>10.2f} ${m['vol']:>13,.0f} {share:>6.2f}% ${m['oi']:>11,.0f} {funding_bps:>+8.4f}bp {change:>+7.4f}%")

    # 按持仓量排序
    print("\n\n按持仓量排序（头部品种）:")
    markets_by_oi = sorted(markets, key=lambda x: x["oi"], reverse=True)
    print(f"{'#':>3s} {'币种':>8s} {'持仓量(OI)':>16s} {'24h成交额':>16s}")
    print("-" * 48)
    for rank, m in enumerate(markets_by_oi[:20], 1):
        print(f"{rank:>3d} {m['name']:>8s} ${m['oi']:>13,.0f} ${m['vol']:>13,.0f}")

    # 成交量集中度
    top5_vol = sum(m["vol"] for m in markets[:5])
    top10_vol = sum(m["vol"] for m in markets[:10])
    top20_vol = sum(m["vol"] for m in markets[:20])
    print(f"\n\n成交量集中度:")
    print(f"  Top 5:  {top5_vol/total_vol*100:.1f}%")
    print(f"  Top 10: {top10_vol/total_vol*100:.1f}%")
    print(f"  Top 20: {top20_vol/total_vol*100:.1f}%")

    # 推荐的关注品种
    print(f"\n\n重点关注品种:")
    print(f"{'='*50}")

    # 主流币 (按成交量综合排序)
    majors = [m for m in markets if m["vol"] / total_vol > 0.01]  # >1% 成交量占比
    print(f"主流币种（成交量占比 >1%，共 {len(majors)} 个）:")
    for m in majors:
        print(f"  {m['name']:>8s}  ${m['mid']:<10.2f}  24h成交 ${m['vol']:>12,.0f}  持仓 ${m['oi']:>12,.0f}")


if __name__ == "__main__":
    main()
