from __future__ import annotations

import statistics
from typing import Optional

from trading_agent.models import OrderSide
from .base import BaseStrategy, Signal, SignalType


class FundingHybridStrategy(BaseStrategy):
    """资金费率混合策略 (Funding Rate Hybrid)

    结合资金费率情绪 + 趋势方向做多维度判断。

    情景 1 — 趋势延续:
      price > EMA(50) AND funding > 0 → 做多
      price < EMA(50) AND funding < 0 → 做空

    情景 2 — 极端反转:
      funding > 0.05% (极度偏多) → 做空 (逆向)
      funding < -0.05% (极度偏空) → 做多 (逆向)

    情景 3 — 中性:
      funding 接近 0 → 不交易或仅按趋势
    """

    def __init__(
        self,
        coins: list[str] | None = None,
        trend_period: int = 50,
        funding_warm_threshold: float = 0.000005,   # 0.0005% — 温和 (HL 典型费率范围)
        funding_extreme_threshold: float = 0.000025, # 0.0025% — 极端
        min_confidence: float = 0.3,
        position_size_pct: float = 0.3,  # 每信号占用资金比例
    ):
        super().__init__(
            name="FundingRateHybrid",
            coins=coins or ["BTC", "ETH", "SOL"],
            interval="1h",
        )
        self.trend_period = trend_period
        self.funding_warm = funding_warm_threshold
        self.funding_extreme = funding_extreme_threshold
        self.min_confidence = min_confidence
        self.position_size_pct = position_size_pct

        # EMA 缓存
        self._ema_cache: dict[str, list[float]] = {}

    def warmup(self, agent) -> None:
        """拉取历史 K 线计算 EMA"""
        for coin in self.coins:
            try:
                candles = agent._hl.get_candles(coin, self.interval, self.trend_period + 10)
                closes = [c.close for c in candles]
                self._ema_cache[coin] = closes
            except Exception as e:
                print(f"  [WARMUP] {coin}: {e}")

    def generate_signals(self, agent) -> list[Signal]:
        signals: list[Signal] = []

        for coin in self.coins:
            try:
                signal = self._evaluate(agent, coin)
                if signal and signal.confidence >= self.min_confidence:
                    signals.append(signal)
            except Exception as e:
                print(f"  [{self.name}] {coin} 评估异常: {e}")

        return signals

    def _evaluate(self, agent, coin: str) -> Optional[Signal]:
        """评估单个品种"""
        # 1. 获取行情
        md = agent.get_market_data(coin)
        if md is None:
            return None
        price = md.mid_px
        funding = md.funding_rate

        # 2. 计算 EMA(50)
        ema = self._calc_ema(agent, coin, price)
        if ema is None:
            return None

        # 3. 判断趋势方向
        trending_up = price > ema
        # trending_down = price < ema

        # 4. 逻辑矩阵
        abs_funding = abs(funding)

        # ---- 情景 2: 极端反转 (高置信度) ----
        if abs_funding >= self.funding_extreme:
            if funding > 0:
                # 资金费率极度为正 → 多头拥挤 → 做空
                confidence = min(1.0, 0.5 + (abs_funding - self.funding_extreme) * 500)
                return Signal(
                    coin=coin, signal_type=SignalType.SHORT, confidence=round(confidence, 2),
                    reason=f"极端正费率 {funding*100:.3f}% → 做空(反转)",
                    size=self._calc_size(agent, coin, price),
                )
            else:
                confidence = min(1.0, 0.5 + (abs_funding - self.funding_extreme) * 500)
                return Signal(
                    coin=coin, signal_type=SignalType.LONG, confidence=round(confidence, 2),
                    reason=f"极端负费率 {funding*100:.3f}% → 做多(反转)",
                    size=self._calc_size(agent, coin, price),
                )

        # ---- 情景 1: 趋势延续 ----
        if trending_up and funding > self.funding_warm:
            confidence = 0.4 + abs(funding) * 300  # 费率越高越有信心
            return Signal(
                coin=coin, signal_type=SignalType.LONG, confidence=round(min(confidence, 0.9), 2),
                reason=f"价格>EMA({self.trend_period}) + 正费率 {funding*100:.3f}% → 做多(趋势)",
                size=self._calc_size(agent, coin, price),
            )

        if price < ema and funding < -self.funding_warm:
            confidence = 0.4 + abs(funding) * 300
            return Signal(
                coin=coin, signal_type=SignalType.SHORT, confidence=round(min(confidence, 0.9), 2),
                reason=f"价格<EMA({self.trend_period}) + 负费率 {funding*100:.3f}% → 做空(趋势)",
                size=self._calc_size(agent, coin, price),
            )

        # ---- 情景 3: 中性 — 不交易 ----
        return None

    def _calc_ema(self, agent, coin: str, price: float) -> Optional[float]:
        """计算 EMA(50) — 优先用缓存，不足时补充"""
        if coin not in self._ema_cache or len(self._ema_cache[coin]) < self.trend_period:
            try:
                candles = agent._hl.get_candles(coin, self.interval, self.trend_period + 10)
                self._ema_cache[coin] = [c.close for c in candles]
            except Exception:
                return None

        closes = self._ema_cache[coin]
        if len(closes) < self.trend_period:
            return None

        # 用最近的 trend_period 个收盘价算 EMA
        k = 2 / (self.trend_period + 1)
        ema = closes[-self.trend_period]
        for c in closes[-(self.trend_period - 1):]:
            ema = c * k + ema * (1 - k)

        # 更新缓存（推入最新价，保持大小）
        self._ema_cache[coin].append(price)
        if len(self._ema_cache[coin]) > self.trend_period + 50:
            self._ema_cache[coin] = self._ema_cache[coin][-self.trend_period - 10:]

        return ema

    def _calc_size(self, agent, coin: str, price: float) -> float:
        """计算仓位大小（基于账户净值）"""
        try:
            acct = agent.get_account()
            equity = acct.total_usd if acct else 500.0
        except Exception:
            equity = 500.0

        position_value = equity * self.position_size_pct / len(self.coins)
        size = position_value / price if price > 0 else 0
        # 保留 3-4 位小数
        return round(size, 4)
