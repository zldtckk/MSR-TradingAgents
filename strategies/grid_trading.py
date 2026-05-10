from __future__ import annotations

import time
from typing import Optional

from trading_agent.models import OrderSide
from trading_agent.agent import TradingAgent
from .base import BaseStrategy, Signal, SignalType


class GridTradingStrategy(BaseStrategy):
    """网格交易策略 (Grid Trading)

    核心逻辑:
      在价格上下 N 层挂限价单:
        - 价格下跌时买入 (低位挂买单)
        - 价格上涨时卖出 (高位挂卖单)
        - 每成交一笔，在另一侧挂反向单

    盈利来源: 波动率 × 网格层数 × 价差
    优势: 不依赖方向判断, 震荡市稳定盈利

    参数:
        grid_layers: 网格层数 (每侧)
        grid_spread: 每层间距 (如 0.5%)
        layer_size: 每层仓位 (USD)
        upper_limit: 网格上限 (超出不挂单)
        lower_limit: 网格下限 (超出不挂单)
    """

    def __init__(
        self,
        coins: list[str] | None = None,
        grid_layers: int = 5,
        grid_spread: float = 0.005,  # 0.5% 间距
        layer_size_pct: float = 0.06,  # 每层占用资金比例
        upper_pct: float = 0.05,  # 网格上限 = 当前价 × (1 + upper_pct)
        lower_pct: float = 0.05,  # 网格下限 = 当前价 × (1 - lower_pct)
        min_order_value: float = 5.0,  # 最小订单金额 $5
    ):
        super().__init__(name="GridTrading", coins=coins or ["BTC", "ETH"], interval="1h")
        self.grid_layers = grid_layers
        self.grid_spread = grid_spread
        self.layer_size_pct = layer_size_pct
        self.upper_pct = upper_pct
        self.lower_pct = lower_pct
        self.min_order_value = min_order_value

        # 网格状态: coin -> [grid_levels]
        # 每个 level: {"price": float, "side": "buy"/"sell", "size": float, "active": bool}
        self._grids: dict[str, list[dict]] = {}
        self._last_rebalance: dict[str, float] = {}  # coin -> timestamp

    def warmup(self, agent) -> None:
        """预热: 初始化网格"""
        for coin in self.coins:
            try:
                md = agent.get_market_data(coin)
                if md and md.mid_px > 0:
                    self._build_grid(agent, coin, md.mid_px)
            except Exception as e:
                print(f"  [Grid] {coin} warmup: {e}")

    def generate_signals(self, agent) -> list[Signal]:
        signals: list[Signal] = []

        for coin in self.coins:
            try:
                md = agent.get_market_data(coin)
                if md is None or md.mid_px <= 0:
                    continue

                price = md.mid_px
                sig = self._check_grid(agent, coin, price)
                if sig:
                    signals.append(sig)

                # 每 24h 重建网格 (价格漂移后)
                last = self._last_rebalance.get(coin, 0)
                if time.time() - last > 86400:
                    self._build_grid(agent, coin, price)
                    self._last_rebalance[coin] = time.time()

            except Exception as e:
                print(f"  [Grid] {coin}: {e}")

        return signals

    def _build_grid(self, agent, coin: str, center_price: float):
        """在价格上下构建网格"""
        levels = []
        upper = center_price * (1 + self.upper_pct)
        lower = center_price * (1 - self.lower_pct)

        try:
            acct = agent.get_account()
            equity = acct.total_usd if acct else 500.0
        except Exception:
            equity = 500.0

        layer_value = equity * self.layer_size_pct

        # 下半部分: 买单 (从中心价向下)
        for i in range(self.grid_layers):
            price = center_price * (1 - (i + 0.5) * self.grid_spread)
            if price < lower or price <= 0:
                continue
            size = round(layer_value / price, 6)
            if size * price >= self.min_order_value:
                levels.append({
                    "price": round(price, 2),
                    "side": "buy",
                    "size": size,
                    "active": True,
                })

        # 上半部分: 卖单 (从中心价向上)
        for i in range(self.grid_layers):
            price = center_price * (1 + (i + 0.5) * self.grid_spread)
            if price > upper:
                continue
            size = round(layer_value / price, 6)
            if size * price >= self.min_order_value:
                levels.append({
                    "price": round(price, 2),
                    "side": "sell",
                    "size": size,
                    "active": True,
                })

        self._grids[coin] = levels
        # print(f"  [Grid] {coin}: {len(levels)} 层网格 (${lower:.0f}~${upper:.0f})")

    def _check_grid(self, agent, coin: str, price: float) -> Optional[Signal]:
        """检查价格是否触达网格层"""
        grid = self._grids.get(coin, [])
        if not grid:
            return None

        for level in grid:
            if not level.get("active", True):
                continue

            l_price = level["price"]
            l_side = level["side"]

            # 买单触达: 价格跌到买入价
            if l_side == "buy" and price <= l_price:
                level["active"] = False  # 该层已触发
                confidence = min(0.9, 0.5 + self.grid_spread * 50)
                return Signal(
                    coin=coin, signal_type=SignalType.LONG, confidence=round(confidence, 2),
                    reason=f"网格买入 @{l_price:.2f}",
                    size=level["size"],
                )

            # 卖单触达: 价格涨到卖出价
            if l_side == "sell" and price >= l_price:
                level["active"] = False
                confidence = min(0.9, 0.5 + self.grid_spread * 50)
                return Signal(
                    coin=coin, signal_type=SignalType.SHORT, confidence=round(confidence, 2),
                    reason=f"网格卖出 @{l_price:.2f}",
                    size=level["size"],
                )

        return None
