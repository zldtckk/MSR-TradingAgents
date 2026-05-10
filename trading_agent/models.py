"""Trading Agent 数据模型"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class OrderSide(Enum):
    BUY = "buy"
    SELL = "sell"


class OrderType(Enum):
    MARKET = "market"
    LIMIT = "limit"
    TRIGGER = "trigger"
    TWAP = "twap"


class TimeInForce(Enum):
    GTC = "Gtc"  # Good till cancelled
    IOC = "Ioc"  # Immediate or cancel
    ALO = "Alo"  # Add liquidity only


@dataclass
class Order:
    coin: str
    side: OrderSide
    size: float
    order_type: OrderType = OrderType.MARKET
    limit_price: Optional[float] = None
    slippage: float = 0.05
    reduce_only: bool = False
    time_in_force: TimeInForce = TimeInForce.GTC
    cloid: Optional[str] = None  # client order ID
    is_spot: bool = False  # False = perp


@dataclass
class Position:
    coin: str
    size: float  # positive = long, negative = short
    entry_px: float
    leverage: int
    liquidation_px: float
    unrealized_pnl: float
    realized_pnl: float
    margin: float
    is_cross: bool = True


@dataclass
class AccountSummary:
    address: str
    total_usd: float  # total account value in USD
    margin_used: float
    margin_free: float
    positions: list[Position] = field(default_factory=list)
    perp_pnl: float = 0.0
    spot_value: float = 0.0


@dataclass
class MarketData:
    coin: str
    mid_px: float
    bid_px: float
    ask_px: float
    funding_rate: float
    open_interest: float
    volume_24h: float


@dataclass
class Candle:
    coin: str
    timestamp: int
    open: float
    high: float
    low: float
    close: float
    volume: float


@dataclass
class OrderResult:
    success: bool
    oid: Optional[int] = None
    cloid: Optional[str] = None
    error: Optional[str] = None
    response: Optional[dict] = None
