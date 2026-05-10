from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional

from trading_agent.models import OrderSide


class SignalType(Enum):
    LONG = "long"
    SHORT = "short"
    CLOSE_LONG = "close_long"
    CLOSE_SHORT = "close_short"
    HOLD = "hold"


@dataclass
class Signal:
    """交易信号"""
    coin: str
    signal_type: SignalType
    confidence: float  # 0.0 ~ 1.0
    reason: str = ""
    size: Optional[float] = None
    limit_price: Optional[float] = None
    timestamp: float = field(default_factory=time.time)

    def is_entry(self) -> bool:
        return self.signal_type in (SignalType.LONG, SignalType.SHORT)

    def is_exit(self) -> bool:
        return self.signal_type in (SignalType.CLOSE_LONG, SignalType.CLOSE_SHORT)

    def to_order_side(self) -> OrderSide:
        if self.signal_type in (SignalType.LONG, SignalType.CLOSE_SHORT):
            return OrderSide.BUY
        return OrderSide.SELL


class BaseStrategy:
    """策略基类"""

    def __init__(
        self,
        name: str,
        coins: list[str],
        interval: str = "1h",
    ):
        self.name = name
        self.coins = coins
        self.interval = interval
        self._last_signal: dict[str, Signal] = {}

    def warmup(self, agent) -> None:
        """策略初始化（拉取历史数据等）"""
        ...

    def generate_signals(self, agent) -> list[Signal]:
        """生成交易信号 — 子类必须实现"""
        raise NotImplementedError

    def on_trade(self, signal: Signal, result) -> None:
        """交易回调"""
        self._last_signal[signal.coin] = signal

    def on_tick(self, agent) -> list[Signal]:
        """每 tick 调用：generate + 过滤重复信号"""
        signals = self.generate_signals(agent)

        # 过滤：已持仓的品种不重复开同向仓
        final = []
        for s in signals:
            last = self._last_signal.get(s.coin)
            if last and last.signal_type == s.signal_type and time.time() - last.timestamp < 3600:
                continue
            final.append(s)

        return final

    def __repr__(self) -> str:
        return f"{self.name}(coins={self.coins}, interval={self.interval})"
