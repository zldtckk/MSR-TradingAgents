"""
交易 CLI — HyperLiquid 交易命令行入口

用法:
  python trade.py status                    # 查看账户状态
  python trade.py market BTC 0.001          # 市价买入 0.001 BTC
  python trade.py sell ETH 0.01             # 市价卖出 0.01 ETH
  python trade.py limit BTC 0.001 85000     # 限价单
  python trade.py close BTC                 # 平 BTC 仓
  python trade.py positions                 # 查看持仓
  python trade.py mids                      # 查看所有价格
  python trade.py leverage BTC 3            # 设杠杆
  python trade.py --testnet market BTC 0.001  # 测试网交易
"""
from __future__ import annotations

import sys
import json
from pathlib import Path

sys.path.insert(0, str(Path.home() / "quant_trading"))

from trading_agent import TradingAgent, OrderSide


def get_agent(is_testnet: bool = False) -> TradingAgent:
    agent = TradingAgent(is_testnet=is_testnet)
    if not agent.connect():
        print("连接失败")
        sys.exit(1)
    return agent


def main():
    args = [a for a in sys.argv[1:] if a != "--testnet"]
    is_testnet = "--testnet" in sys.argv

    if len(args) < 1:
        print(__doc__)
        return

    cmd = args[0]
    agent = get_agent(is_testnet)

    if cmd == "status":
        print(agent.report())

    elif cmd == "positions":
        positions = agent.get_positions()
        if not positions:
            print("无持仓")
        for p in positions:
            side = "LONG" if p.size > 0 else "SHORT"
            print(f"{p.coin:8s} {side:5s} {abs(p.size):>10.4f}  entry={p.entry_px:.2f}  "
                  f"liq={p.liquidation_px:.2f}  UPnL={p.unrealized_pnl:+.2f}")

    elif cmd == "mids":
        mids = agent.get_all_mids()
        for coin, px in sorted(mids.items()):
            try:
                print(f"{coin:8s} {float(px):>12.4f}")
            except (ValueError, TypeError):
                print(f"{coin:8s} {px}")

    elif cmd == "market" and len(args) >= 3:
        coin = args[1].upper()
        size = float(args[2])
        r = agent.market_buy(coin, size)
        print(f"{'成功' if r.success else '失败'}: {r.error or r.response}")

    elif cmd == "sell" and len(args) >= 3:
        coin = args[1].upper()
        size = float(args[2])
        r = agent.market_sell(coin, size)
        print(f"{'成功' if r.success else '失败'}: {r.error or r.response}")

    elif cmd == "limit" and len(args) >= 4:
        coin = args[1].upper()
        size = float(args[2])
        price = float(args[3])
        side_str = args[4].upper() if len(args) >= 5 else "BUY"
        if side_str == "BUY":
            r = agent.limit_buy(coin, size, price)
        else:
            r = agent.limit_sell(coin, size, price)
        print(f"{'成功' if r.success else '失败'}: {r.error or r.response}")

    elif cmd == "close" and len(args) >= 2:
        coin = args[1].upper()
        r = agent.close_position(coin)
        print(f"{'成功' if r.success else '失败'}: {r.error or r.response}")

    elif cmd == "cancel":
        coin = args[1].upper() if len(args) >= 2 else None
        results = agent.cancel_all(coin)
        print(f"取消 {len(results)} 个订单")

    elif cmd == "leverage" and len(args) >= 3:
        coin = args[1].upper()
        leverage = int(args[2])
        r = agent.set_leverage(coin, leverage)
        print(f"{'成功' if r.success else '失败'}: {r.error or r.response}")

    else:
        print(f"未知命令: {cmd}")
        print(__doc__)


if __name__ == "__main__":
    main()
