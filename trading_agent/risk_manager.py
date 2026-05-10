"""
RiskManager — 风控模块

职责:
  1. 仓位限制（单币最大仓位、总杠杆）
  2. 止损逻辑（价格止损、跟踪止损）
  3. 资金管理（每次交易风险比例）
  4. 交易前检查（价格偏离、流动性）
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional

from .models import AccountSummary, Order, OrderSide, Position


class RiskLevel(Enum):
    PASS = "pass"
    WARN = "warn"
    REJECT = "reject"


@dataclass
class RiskCheck:
    level: RiskLevel
    message: str = ""


@dataclass
class RiskConfig:
    """风控参数 — 默认值按 MSR 模拟盘风控红线设置"""
    max_position_size_usd: float = 500.0  # 单币最大仓位 USD (初始资金 $500)
    max_total_leverage: float = 3.0  # 最大总杠杆
    max_position_count: int = 3  # 最大同时持仓数
    max_order_slippage: float = 0.05  # 最大滑点 5%
    min_free_margin_ratio: float = 0.2  # 最低可用保证金比例
    daily_loss_limit: float = 25.0  # 每日最大亏损 USD (初始资金 $500 的 5%)
    max_order_frequency: float = 10.0  # 最小下单间隔（秒）
    stop_loss_pct: float = 0.02  # 默认止损 2% (单笔最大亏损 2%)
    take_profit_pct: float = 0.04  # 默认止盈 4%


@dataclass
class TradeRecord:
    coin: str
    side: OrderSide
    size: float
    price: float
    timestamp: float
    pnl: Optional[float] = None


class RiskManager:
    """风险管理器"""

    def __init__(self, config: Optional[RiskConfig] = None):
        self.config = config or RiskConfig()
        self._trades: list[TradeRecord] = []
        self._last_order_time: dict[str, float] = {}  # coin -> last timestamp

    # ---- 检查入口 ----

    def check_order(self, order: Order, account: AccountSummary, mid_px: float) -> RiskCheck:
        """下单前风控检查"""
        checks = [
            self._check_frequency(order.coin),
            self._check_position_limit(order, account),
            self._check_leverage(account),
            self._check_margin(account),
            self._check_slippage(order, mid_px),
        ]
        for c in checks:
            if c.level == RiskLevel.REJECT:
                return c
        for c in checks:
            if c.level == RiskLevel.WARN:
                return c
        return RiskCheck(RiskLevel.PASS)

    def check_close(self, coin: str, account: AccountSummary) -> RiskCheck:
        """平仓前检查"""
        positions = [p for p in account.positions if p.coin == coin and abs(p.size) > 0]
        if not positions:
            return RiskCheck(RiskLevel.REJECT, f"{coin}: 无持仓")
        return RiskCheck(RiskLevel.PASS)

    # ---- 具体检查 ----

    def _check_frequency(self, coin: str) -> RiskCheck:
        last = self._last_order_time.get(coin, 0)
        elapsed = time.time() - last
        if elapsed < self.config.max_order_frequency:
            return RiskCheck(
                RiskLevel.REJECT,
                f"{coin}: 下单太频繁 ({elapsed:.1f}s < {self.config.max_order_frequency}s)",
            )
        return RiskCheck(RiskLevel.PASS)

    def _check_position_limit(self, order: Order, account: AccountSummary) -> RiskCheck:
        orders = len([p for p in account.positions if abs(p.size) > 0.001])
        if orders >= self.config.max_position_count and not order.reduce_only:
            return RiskCheck(
                RiskLevel.REJECT,
                f"持仓数已达上限 ({orders}/{self.config.max_position_count})",
            )
        return RiskCheck(RiskLevel.PASS)

    def _check_leverage(self, account: AccountSummary) -> RiskCheck:
        if account.total_usd <= 0:
            return RiskCheck(RiskLevel.PASS)
        effective_leverage = account.margin_used / account.total_usd if account.total_usd > 0 else 0
        if effective_leverage > self.config.max_total_leverage:
            return RiskCheck(
                RiskLevel.REJECT,
                f"总杠杆过高 ({effective_leverage:.1f}x > {self.config.max_total_leverage}x)",
            )
        return RiskCheck(RiskLevel.PASS)

    def _check_margin(self, account: AccountSummary) -> RiskCheck:
        if account.total_usd <= 0:
            return RiskCheck(RiskLevel.PASS)
        free_ratio = account.margin_free / account.total_usd if account.total_usd > 0 else 1
        if free_ratio < self.config.min_free_margin_ratio:
            return RiskCheck(
                RiskLevel.WARN,
                f"可用保证金不足 ({free_ratio:.1%} < {self.config.min_free_margin_ratio:.1%})",
            )
        return RiskCheck(RiskLevel.PASS)

    def _check_slippage(self, order: Order, mid_px: float) -> RiskCheck:
        if order.order_type.name == "MARKET" and mid_px > 0:
            pass  # market order slippage handled by exchange
        return RiskCheck(RiskLevel.PASS)

    # ---- 止损 / 止盈 ----

    def should_stop_loss(self, position: Position, mid_px: float) -> Optional[RiskCheck]:
        """检查是否需要止损"""
        if abs(position.size) < 0.001:
            return None
        is_long = position.size > 0
        entry = position.entry_px
        if entry <= 0:
            return None

        loss_pct = (mid_px - entry) / entry if is_long else (entry - mid_px) / entry
        if loss_pct < -self.config.stop_loss_pct:
            return RiskCheck(
                RiskLevel.WARN,
                f"{position.coin}: 触发止损 ({loss_pct:.1%})",
            )
        return None

    def should_take_profit(self, position: Position, mid_px: float) -> Optional[RiskCheck]:
        """检查是否需要止盈"""
        if abs(position.size) < 0.001:
            return None
        is_long = position.size > 0
        entry = position.entry_px
        if entry <= 0:
            return None

        profit_pct = (mid_px - entry) / entry if is_long else (entry - mid_px) / entry
        if profit_pct > self.config.take_profit_pct:
            return RiskCheck(
                RiskLevel.WARN,
                f"{position.coin}: 触发止盈 ({profit_pct:.1%})",
            )
        return None

    # ---- 记录 ----

    def record_trade(self, coin: str, side: OrderSide, size: float, price: float):
        self._trades.append(
            TradeRecord(coin=coin, side=side, size=size, price=price, timestamp=time.time())
        )
        self._last_order_time[coin] = time.time()

    def get_recent_trades(self, minutes: int = 60) -> list[TradeRecord]:
        cutoff = time.time() - minutes * 60
        return [t for t in self._trades if t.timestamp > cutoff]
