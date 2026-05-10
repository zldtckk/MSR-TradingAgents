from __future__ import annotations

import time
import statistics
from typing import Optional

from .base import BaseStrategy, Signal, SignalType


class SmartMoneyFlowStrategy(BaseStrategy):
    """聪明钱订单流策略 (Smart Money Order Flow)

    核心逻辑:
      监控盘口失衡 (Order Book Imbalance) 和成交量异动。
      当盘口出现极度失衡 + 成交量放大时，跟随大单方向。

    指标:
      - 盘口失衡率 = (买单量 - 卖单量) / (买单量 + 卖单量)  ([-1, +1])
      - 成交量异动 = 当前量 / 过去 N 小时平均量
      - 价格位置: 相对于最近 24h 高低点

    开仓条件 (做多):
      1. 盘口失衡率 > +0.3 (买单远大于卖单)
      2. 成交量异动 > 1.5 (放量)
      3. 价格处于 24h 区间中低位 (有上涨空间)

    开仓条件 (做空):
      1. 盘口失衡率 < -0.3 (卖单远大于买单)
      2. 成交量异动 > 1.5 (放量)
      3. 价格处于 24h 区间中高位 (有下跌空间)

    优势:
      - 抓聪明钱动向 (Senpi 实盘最佳)
      - 不依赖技术指标滞后性
      - 结合量价确认减少假信号
    """

    def __init__(
        self,
        coins: list[str] | None = None,
        imbalance_threshold: float = 0.3,
        volume_spike_threshold: float = 1.5,
        volume_lookback: int = 24,  # 24h 均量窗口
        min_confidence: float = 0.35,
        position_size_pct: float = 0.25,
    ):
        super().__init__(name="SmartMoneyFlow", coins=coins or ["BTC", "ETH", "SOL"], interval="1h")
        self.imbalance_threshold = imbalance_threshold
        self.volume_spike_threshold = volume_spike_threshold
        self.volume_lookback = volume_lookback
        self.min_confidence = min_confidence
        self.position_size_pct = position_size_pct

        # 历史成交量缓存
        self._vol_cache: dict[str, list[float]] = {}

    def warmup(self, agent) -> None:
        for coin in self.coins:
            try:
                candles = agent._hl.get_candles(coin, "1h", self.volume_lookback + 10)
                self._vol_cache[coin] = [c.volume for c in candles]
            except Exception as e:
                print(f"  [SmartMoney] {coin} warmup: {e}")

    def generate_signals(self, agent) -> list[Signal]:
        signals: list[Signal] = []

        for coin in self.coins:
            try:
                sig = self._evaluate(agent, coin)
                if sig and sig.confidence >= self.min_confidence:
                    signals.append(sig)
            except Exception as e:
                print(f"  [SmartMoney] {coin}: {e}")

        return signals

    def _evaluate(self, agent, coin: str) -> Optional[Signal]:
        # 1. 获取行情 + L2 盘口
        md = agent.get_market_data(coin)
        if md is None or md.mid_px <= 0:
            return None

        price = md.mid_px
        volume_24h = md.volume_24h

        # 2. 计算盘口失衡
        imbalance = self._calc_imbalance(agent, coin)
        if imbalance is None:
            return None

        # 3. 计算成交量异动
        vol_ratio = self._calc_volume_ratio(agent, coin, volume_24h)
        if vol_ratio is None:
            vol_ratio = 1.0

        # 4. 价格位置: 从缓存中算 24h 范围
        price_pos = self._calc_price_position(coin, price)

        # 5. 综合判断
        buy_score = 0.0
        sell_score = 0.0

        # 盘口得分
        if imbalance > self.imbalance_threshold:
            buy_score += (imbalance - self.imbalance_threshold) * 1.5
        elif imbalance < -self.imbalance_threshold:
            sell_score += (abs(imbalance) - self.imbalance_threshold) * 1.5

        # 成交量得分
        if vol_ratio > self.volume_spike_threshold:
            vol_score = min(0.3, (vol_ratio - self.volume_spike_threshold) * 0.3)
            if buy_score > 0:
                buy_score += vol_score
            if sell_score > 0:
                sell_score += vol_score

        # 价格位置加分
        if price_pos is not None:
            if buy_score > 0 and price_pos < 0.5:
                buy_score += 0.2 * (1 - price_pos * 2)
            if sell_score > 0 and price_pos > 0.5:
                sell_score += 0.2 * (price_pos * 2 - 1)

        # 生成信号
        if buy_score > sell_score and buy_score > 0.3:
            return Signal(
                coin=coin, signal_type=SignalType.LONG,
                confidence=round(min(buy_score, 1.0), 2),
                reason=f"聪明钱做多 (失衡={imbalance:.2f}, 量比={vol_ratio:.1f})",
                size=self._calc_size(agent, coin, price),
            )

        if sell_score > buy_score and sell_score > 0.3:
            return Signal(
                coin=coin, signal_type=SignalType.SHORT,
                confidence=round(min(sell_score, 1.0), 2),
                reason=f"聪明钱做空 (失衡={imbalance:.2f}, 量比={vol_ratio:.1f})",
                size=self._calc_size(agent, coin, price),
            )

        return None

    def _calc_imbalance(self, agent, coin: str) -> Optional[float]:
        """计算盘口失衡率

        从 L2 盘口取前 10 档计算:
          imbalance = (bid_sz - ask_sz) / (bid_sz + ask_sz)
        """
        try:
            l2 = agent._hl.get_l2_snapshot(coin)
            bids = l2.get("levels", [[], []])[0][:10]
            asks = l2.get("levels", [[], []])[1][:10]

            bid_sz = sum(float(b.get("sz", 0)) for b in bids)
            ask_sz = sum(float(a.get("sz", 0)) for a in asks)

            total = bid_sz + ask_sz
            if total <= 0:
                return 0.0
            return (bid_sz - ask_sz) / total
        except Exception:
            return 0.0

    def _calc_volume_ratio(self, agent, coin: str, current_vol: float) -> Optional[float]:
        """当前量 / 过去 N 小时平均量"""
        vol_cache = self._vol_cache.get(coin, [])
        if len(vol_cache) < self.volume_lookback:
            return None

        avg_vol = statistics.mean(vol_cache[-self.volume_lookback:])
        if avg_vol <= 0:
            return 1.0
        return current_vol / avg_vol if current_vol > 0 else 1.0

    def _calc_price_position(self, coin: str, price: float) -> Optional[float]:
        """价格在 24h 区间中的位置 [0, 1]"""
        vol_cache = self._vol_cache.get(coin, [])
        if len(vol_cache) < 1:
            return None

        # 用成交量对应的 K 线数量估算 24h
        n = min(24, len(vol_cache))
        candles = getattr(self, "_close_cache", {}).get(coin, [])
        if len(candles) < n:
            return 0.5

        recent = candles[-n:]
        low = min(recent)
        high = max(recent)
        if high <= low:
            return 0.5
        return (price - low) / (high - low)

    def _calc_size(self, agent, coin: str, price: float) -> float:
        try:
            acct = agent.get_account()
            equity = acct.total_usd if acct else 500.0
        except Exception:
            equity = 500.0
        position_value = equity * self.position_size_pct / len(self.coins)
        return round(position_value / price, 4) if price > 0 else 0.0
