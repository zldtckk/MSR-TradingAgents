from __future__ import annotations

from typing import Optional

from .base import BaseStrategy, Signal, SignalType


class MeanReversionStrategy(BaseStrategy):
    """波动率过滤均值回归 (Volatility-Filtered Mean Reversion)

    BB(20,2) 触轨 + RSI 超买超卖 → 反向开仓
    ATR 过滤避开强趋势
    """

    def __init__(
        self,
        coins: list[str] | None = None,
        bb_period: int = 20,
        bb_std: float = 2.0,
        rsi_period: int = 14,
        rsi_overbought: float = 70,
        rsi_oversold: float = 30,
        atr_threshold: float = 0.05,
        min_confidence: float = 0.4,
        position_size_pct: float = 0.2,
    ):
        super().__init__(
            name="MeanReversion",
            coins=coins or ["BTC", "ETH"],
            interval="1h",
        )
        self.bb_period = bb_period
        self.bb_std = bb_std
        self.rsi_period = rsi_period
        self.rsi_overbought = rsi_overbought
        self.rsi_oversold = rsi_oversold
        self.atr_threshold = atr_threshold
        self.min_confidence = min_confidence
        self.position_size_pct = position_size_pct
        self._cache: dict[str, list[float]] = {}

    def warmup(self, agent) -> None:
        for coin in self.coins:
            try:
                candles = agent._hl.get_candles(coin, self.interval, self.bb_period + self.rsi_period + 20)
                self._cache[coin] = [c.close for c in candles]
            except Exception:
                pass

    def generate_signals(self, agent) -> list[Signal]:
        signals: list[Signal] = []
        mids = agent.get_all_mids()

        for coin in self.coins:
            try:
                if coin in mids:
                    px = float(mids[coin])
                    if coin in self._cache:
                        self._cache[coin].append(px)

                closes = self._cache.get(coin, [])
                if len(closes) < self.bb_period + self.rsi_period + 5:
                    continue

                signal = self._evaluate(agent, coin, closes)
                if signal and signal.confidence >= self.min_confidence:
                    signals.append(signal)
            except Exception:
                continue

        return signals

    def _evaluate(self, agent, coin: str, closes: list[float]) -> Optional[Signal]:
        recent = closes[-(self.bb_period + max(5, self.rsi_period)):]

        # 布林带
        sma = sum(recent[-self.bb_period:]) / self.bb_period
        variance = sum((c - sma) ** 2 for c in recent[-self.bb_period:]) / self.bb_period
        std = variance ** 0.5
        upper = sma + self.bb_std * std
        lower = sma - self.bb_std * std

        # ATR 波动率过滤
        high_idx = min(14, len(recent) - 1)
        atr = sum(abs(recent[-i] - recent[-i-1]) for i in range(1, high_idx + 1)) / high_idx
        atr_pct = atr / sma if sma > 0 else 0
        if atr_pct > self.atr_threshold:
            # 波动率过高 → 不交易
            return None

        # RSI
        gains, losses = 0.0, 0.0
        rsi_closes = recent[-(self.rsi_period + 1):]
        for i in range(1, len(rsi_closes)):
            diff = rsi_closes[-i] - rsi_closes[-i - 1]
            if diff > 0:
                gains += diff
            else:
                losses -= diff
        avg_gain = gains / self.rsi_period if gains > 0 else 0.001
        avg_loss = losses / self.rsi_period if losses > 0 else 0.001
        rs = avg_gain / avg_loss
        rsi = 100 - 100 / (1 + rs)

        current = closes[-1]

        # 信号逻辑
        if current >= upper and rsi >= self.rsi_overbought:
            confidence = min(0.8, 0.4 + (rsi - self.rsi_overbought) / 50)
            return Signal(
                coin=coin, signal_type=SignalType.SHORT, confidence=round(confidence, 2),
                reason=f"BB上轨+RSI超买 ({rsi:.0f}) → 做空(回归)",
                size=self._calc_size(agent, coin, current),
            )

        if current <= lower and rsi <= self.rsi_oversold:
            confidence = min(0.8, 0.4 + (self.rsi_oversold - rsi) / 50)
            return Signal(
                coin=coin, signal_type=SignalType.LONG, confidence=round(confidence, 2),
                reason=f"BB下轨+RSI超卖 ({rsi:.0f}) → 做多(回归)",
                size=self._calc_size(agent, coin, current),
            )

        return None

    def _calc_size(self, agent, coin: str, price: float) -> float:
        try:
            acct = agent.get_account()
            equity = acct.total_usd if acct else 500.0
        except Exception:
            equity = 500.0
        position_value = equity * self.position_size_pct / len(self.coins)
        return round(position_value / price, 4) if price > 0 else 0.0
