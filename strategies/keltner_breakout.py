from __future__ import annotations

from typing import Optional

from .base import BaseStrategy, Signal, SignalType


class KeltnerBreakoutStrategy(BaseStrategy):
    """ATR 突破跟踪策略 (Keltner Breakout)

    核心逻辑:
      Keltner Channel = EMA(20) ± 2 × ATR(14)
      - 价格突破上轨 + 成交量确认 → 做多
      - 价格跌破下轨 + 成交量确认 → 做空
      - 3×ATR 跟踪止损保护利润

    与双动量的区别:
      - 用 ATR 自适应通道而非固定 EMA
      - 成交量作为确认过滤
      - ATR 跟踪止损而非固定比例

    参数:
        ema_period: 中轨 EMA 周期
        atr_period: ATR 周期
        channel_mult: 通道倍数
        volume_confirmation: 是否需要成交量确认
        trail_mult: 跟踪止损倍数
    """

    def __init__(
        self,
        coins: list[str] | None = None,
        ema_period: int = 20,
        atr_period: int = 14,
        channel_mult: float = 2.0,
        volume_confirmation: bool = True,
        trail_mult: float = 3.0,
        min_confidence: float = 0.35,
        position_size_pct: float = 0.25,
    ):
        super().__init__(name="KeltnerBreakout", coins=coins or ["BTC", "ETH", "SOL"], interval="1h")
        self.ema_period = ema_period
        self.atr_period = atr_period
        self.channel_mult = channel_mult
        self.volume_confirmation = volume_confirmation
        self.trail_mult = trail_mult
        self.min_confidence = min_confidence
        self.position_size_pct = position_size_pct

        # K 线缓存
        self._close_cache: dict[str, list[float]] = {}
        self._high_cache: dict[str, list[float]] = {}
        self._low_cache: dict[str, list[float]] = {}
        self._vol_cache: dict[str, list[float]] = {}

    def warmup(self, agent) -> None:
        need = max(self.ema_period, self.atr_period) + 20
        for coin in self.coins:
            try:
                candles = agent._hl.get_candles(coin, self.interval, need)
                self._close_cache[coin] = [c.close for c in candles]
                self._high_cache[coin] = [c.high for c in candles]
                self._low_cache[coin] = [c.low for c in candles]
                self._vol_cache[coin] = [c.volume for c in candles]
            except Exception as e:
                print(f"  [Keltner] {coin} warmup: {e}")

    def generate_signals(self, agent) -> list[Signal]:
        signals: list[Signal] = []
        mids = agent.get_all_mids()

        for coin in self.coins:
            try:
                price = float(mids.get(coin, 0))
                if price <= 0:
                    continue

                # 更新缓存
                self._push_price(coin, price)

                sig = self._evaluate(agent, coin, price)
                if sig and sig.confidence >= self.min_confidence:
                    signals.append(sig)
            except Exception as e:
                print(f"  [Keltner] {coin}: {e}")

        return signals

    def _push_price(self, coin: str, price: float):
        """推入最新收盘价"""
        if coin in self._close_cache:
            self._close_cache[coin].append(price)

    def _evaluate(self, agent, coin: str, price: float) -> Optional[Signal]:
        closes = self._close_cache.get(coin, [])
        highs = self._high_cache.get(coin, [])
        lows = self._low_cache.get(coin, [])
        vols = self._vol_cache.get(coin, [])

        if len(closes) < self.ema_period + self.atr_period + 5:
            return None

        # 计算 EMA(20)
        ema = self._ema(closes, self.ema_period)

        # 计算 ATR(14)
        atr = self._atr(closes, highs, lows, self.atr_period)

        if ema is None or atr is None or atr <= 0:
            return None

        # Keltner Channel
        upper = ema + self.channel_mult * atr
        lower = ema - self.channel_mult * atr

        # 成交量确认
        avg_vol = sum(vols[-self.atr_period:]) / self.atr_period
        current_vol = vols[-1] if vols else 0
        vol_ok = current_vol > avg_vol * 0.8 if self.volume_confirmation else True

        # 突破位置强度
        upper_dist = (price - upper) / upper if upper > 0 else 0
        lower_dist = (lower - price) / lower if lower > 0 else 0

        # 做多: 突破上轨
        if price > upper and upper_dist > 0.001 and vol_ok:
            confidence = min(0.9, 0.4 + upper_dist * 20)
            return Signal(
                coin=coin, signal_type=SignalType.LONG,
                confidence=round(confidence, 2),
                reason=f"Keltner上轨突破 (upper={upper:.1f}, ATR={atr:.1f})",
                size=self._calc_size(agent, coin, price),
            )

        # 做空: 跌破下轨
        if price < lower and lower_dist > 0.001 and vol_ok:
            confidence = min(0.9, 0.4 + lower_dist * 20)
            return Signal(
                coin=coin, signal_type=SignalType.SHORT,
                confidence=round(confidence, 2),
                reason=f"Keltner下轨跌破 (lower={lower:.1f}, ATR={atr:.1f})",
                size=self._calc_size(agent, coin, price),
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

    @staticmethod
    def _ema(closes: list[float], period: int) -> Optional[float]:
        if len(closes) < period:
            return None
        k = 2 / (period + 1)
        ema_val = closes[-period]
        for c in closes[-(period - 1):]:
            ema_val = c * k + ema_val * (1 - k)
        return ema_val

    @staticmethod
    def _atr(closes: list[float], highs: list[float], lows: list[float], period: int) -> Optional[float]:
        if len(closes) < period + 1 or len(highs) < period + 1 or len(lows) < period + 1:
            return None

        trs = []
        for i in range(-period, 0):
            h, l, pc = highs[i], lows[i], closes[i - 1]
            tr = max(h - l, abs(h - pc), abs(l - pc))
            trs.append(tr)

        return sum(trs) / len(trs)
