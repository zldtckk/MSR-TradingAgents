"""
Trading Agent — 交易部门

连接 HyperLiquid API，执行策略交易信号。
与 Research（策略研发）和 Strategy Hunter（策略挖掘）部门配合使用。

用法:
    from trading_agent import TradingAgent
    agent = TradingAgent(private_key="0x...")
    agent.connect()
    agent.market_buy("BTC", 0.01)
    print(agent.report())
"""
__version__ = "0.1.0"

from .agent import TradingAgent
from .models import (
    AccountSummary,
    Candle,
    MarketData,
    Order,
    OrderResult,
    OrderSide,
    OrderType,
    Position,
    TimeInForce,
)
from .risk_manager import RiskConfig, RiskManager

__all__ = [
    "TradingAgent",
    "RiskManager",
    "RiskConfig",
    "Order",
    "OrderResult",
    "OrderSide",
    "OrderType",
    "TimeInForce",
    "Position",
    "AccountSummary",
    "MarketData",
    "Candle",
]
