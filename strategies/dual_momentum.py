from __future__ import annotations

from typing import Optional

from .base import BaseStrategy, Signal, SignalType


class DualMomentumStrategy(BaseStrategy):
    """双动量趋势策略 (Dual Momentum)

    绝对动量: 收盘价 > EMA(20) AND 斜率(EMA(20)) > 0 → 偏多
    相对动量: 品种 N 日收益率排名，前 2 做多，后 2 做空
    """

    def __init__(
        self,
        coins: list[str] | None = None,
        trend_period: int = 20,
        momentum_windows: list[int] | None = None,
        min_confidence: float = 0.4,
        position_size_pct: float = 0.25,
    ):
        super().__init__(name="DualMomentum", coins=coins or ["BTC", "ETH", "SOL", "DOGE", "BNB"], interval="1h")
        self.trend_period = trend_period
        self.momentum_windows = momentum_windows or [5, 10, 20]
        self.min_confidence = min_confidence
        self.position_size_pct = position_size_pct
        self._close_cache: dict[str, list[float]] = {}

    def warmup(self, agent) -> None:
        for coin in self.coins:
            try:
                need = max(self.momentum_windows) + self.trend_period + 10
                candles = agent._hl.get_candles(coin, self.interval, need)
                self._close_cache[coin] = [c.close for c in candles]
            except Exception as e:
                print(f"  [DualMomentum] {coin} warmup: {e}")

    def generate_signals(self, agent) -> list[Signal]:
        # 先拉最新价格补充缓存
        mids = agent.get_all_mids()
        for coin in self.coins:
            if coin in mids:
                px = float(mids[coin])
                if coin in self._close_cache:
                    self._close_cache[coin].append(px)
                    max_len = max(self.momentum_windows) + self.trend_period + 20
                    if len(self._close_cache[coin]) > max_len:
                        self._close_cache[coin] = self._close_cache[coin][-max_len:]

        # 计算绝对动量 & 相对动量
        abs_signals: dict[str, float] = {}
        returns: dict[str, float] = {}

        for coin in self.coins:
            closes = self._close_cache.get(coin, [])
            if len(closes) < self.trend_period + 5:
                continue

            # 绝对动量: EMA 斜率
            ema = self._ema(closes, self.trend_period)
            abs_signals[coin] = 1.0 if closes[-1] > ema and ema > self._ema(closes[:-1], self.trend_period) else -1.0

            # 相对动量: 多时间框架等权收益率
            rets = []
            for w in self.momentum_windows:
                if len(closes) >= w + 2:
                    ret = (closes[-1] - closes[-w - 1]) / closes[-w - 1]
                    rets.append(ret)
            returns[coin] = sum(rets) / len(rets) if rets else 0.0

        if not returns:
            return []

        # 相对动量排名
        ranked = sorted(returns, key=returns.get)  # 低→高
        n = len(ranked)
        rel_scores: dict[str, float] = {}
        for i, coin in enumerate(ranked):
            rel_scores[coin] = -1.0 + 2.0 * i / max(n - 1, 1)  # -1 ~ +1

        # 合成信号
        signals: list[Signal] = []
        for coin in self.coins:
            if coin not in abs_signals or coin not in returns:
                continue
            abs_score = abs_signals[coin]
            rel_score = rel_scores.get(coin, 0)
            combined = abs_score * 0.6 + rel_score * 0.4

            if combined > 0.3:
                signals.append(Signal(
                    coin=coin, signal_type=SignalType.LONG,
                    confidence=round(min(abs(combined), 1.0), 2),
                    reason=f"双动量做多 (abs={abs_score:.1f}, rel={rel_score:.1f})",
                    size=self._calc_size(agent, coin, float(mids.get(coin, 0))),
                ))
            elif combined < -0.3:
                signals.append(Signal(
                    coin=coin, signal_type=SignalType.SHORT,
                    confidence=round(min(abs(combined), 1.0), 2),
                    reason=f"双动量做空 (abs={abs_score:.1f}, rel={rel_score:.1f})",
                    size=self._calc_size(agent, coin, float(mids.get(coin, 0))),
                ))

        return signals

    def _calc_size(self, agent, coin: str, price: float) -> float:
        try:
            acct = agent.get_account()
            equity = acct.total_usd if acct else 500.0
        except Exception:
            equity = 500.0
        position_value = equity * self.position_size_pct / len(self.coins)
        return round(position_value / price, 4) if price > 0 else 0.0

    @staticmethod
    def _ema(closes: list[float], period: int) -> float:
        k = 2 / (period + 1)
        ema = closes[-period]
        for c in closes[-(period - 1):]:
            ema = c * k + ema * (1 - k)
        return ema
