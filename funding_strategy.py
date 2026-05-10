"""
资金费率套利策略 — testnet 验证版

逻辑:
  1. 检查 BTC/ETH 当前资金费率
  2. 用最近 24h 费率数据算 z-score
  3. z-score > 1.5 (多头过热) → 开空
     z-score < -1.5 (空头过热) → 开多
  4. EMA20 趋势过滤: 不与大趋势对抗
  5. 费率回归到 z-score < 0.5 时平仓
  6. 止损 3%

用法:
  python funding_strategy.py check    # 检查信号+显示,不下单
  python funding_strategy.py run      # 检查+自动交易
"""
from __future__ import annotations

import sys
import time
import json
import math
from pathlib import Path
from collections import deque
from datetime import datetime
from typing import Optional

sys.path.insert(0, str(Path.home() / "quant_trading"))

from trading_agent import TradingAgent, OrderSide


# ── 配置 ──
CONFIG = {
    "coins": ["BTC", "ETH"],
    "zscore_entry": 1.5,        # 入场阈值
    "zscore_exit": 0.5,         # 回归平仓阈值
    "ema_period": 20,           # 趋势过滤
    "max_position_pct": 0.15,   # 单笔仓位占权益 15%
    "leverage": 3,
    "stop_loss_pct": 0.03,      # 3% 止损
    "min_confidence": 0.4,
    "is_testnet": True,         # 默认 testnet
}


class FundingRateStrategy:
    """资金费率套利策略"""

    def __init__(self, agent: TradingAgent, config: dict = None):
        self.agent = agent
        self.config = {**CONFIG, **(config or {})}
        self.funding_history: dict[str, deque] = {}  # coin → deque of (time, rate)

    def _load_funding_history(self, coin: str, hours: int = 48) -> list[float]:
        """从 HL API 获取历史资金费率"""
        try:
            now = int(time.time() * 1000)
            start = now - hours * 3600 * 1000
            history = self.agent._hl.info.funding_history(coin, start, now)
            rates = [float(h["fundingRate"]) for h in history]
            return rates
        except Exception as e:
            print(f"  {coin}: 获取费率历史失败 — {e}")
            return []

    def _calc_zscore(self, rates: list[float]) -> float:
        """计算最近一次费率的 z-score"""
        if len(rates) < 8:
            return 0.0
        recent = rates[-8:]  # 用最近 8 次结算
        mu = sum(recent) / len(recent)
        var = sum((r - mu) ** 2 for r in recent) / len(recent)
        std = math.sqrt(var) if var > 0 else 1e-10
        return (recent[-1] - mu) / std

    def _calc_ema(self, rates: list[float], period: int = 20) -> float:
        """计算 EMA 斜率 (正 = 费率在上升)"""
        if len(rates) < period:
            return 0.0
        recent = rates[-period:]
        k = 2 / (period + 1)
        ema = recent[0]
        for r in recent[1:]:
            ema = r * k + ema * (1 - k)
        return ema

    def check(self, coin: str) -> Optional[dict]:
        """检查单个币种的交易信号"""
        md = self.agent.get_market_data(coin)
        if not md:
            return None

        # 获取费率历史
        rates = self._load_funding_history(coin)
        if not rates:
            return None

        current_rate = md.funding_rate
        zscore = self._calc_zscore(rates)
        ema_slope = self._calc_ema(rates)

        # 判断方向
        signal = None
        confidence = 0.0

        if zscore > self.config["zscore_entry"]:
            # 多头过热, 费率过高 → 开空
            confidence = min(0.8, 0.4 + (zscore - self.config["zscore_entry"]) / 5)
            if ema_slope > 0:
                confidence += 0.1  # 费率仍在上升趋势, 确认过热
            signal = {
                "side": "short",
                "reason": f"费率过热 z={zscore:.2f} 费率={current_rate*100:.4f}%",
                "confidence": round(min(confidence, 0.95), 2),
            }

        elif zscore < -self.config["zscore_entry"]:
            # 空头过热, 费率过低 → 开多
            confidence = min(0.8, 0.4 + (abs(zscore) - self.config["zscore_entry"]) / 5)
            if ema_slope < 0:
                confidence += 0.1  # 费率仍在下降趋势
            signal = {
                "side": "long",
                "reason": f"费率过冷 z={zscore:.2f} 费率={current_rate*100:.4f}%",
                "confidence": round(min(confidence, 0.95), 2),
            }

        return {
            "coin": coin,
            "current_rate": current_rate,
            "zscore": zscore,
            "ema_slope": ema_slope,
            "signal": signal,
            "rates_count": len(rates),
        }

    def should_exit(self, coin: str, position) -> Optional[str]:
        """检查是否应该平仓"""
        md = self.agent.get_market_data(coin)
        if not md:
            return None
        rates = self._load_funding_history(coin)
        if len(rates) < 8:
            return None
        zscore = self._calc_zscore(rates)

        # 费率回归 → 平仓
        if abs(zscore) < self.config["zscore_exit"]:
            return f"费率回归 z={zscore:.2f}"

        # 费率反向 → 平仓 (极端情况)
        if position > 0 and zscore < -2.5:
            return f"费率异常逆转 z={zscore:.2f}"
        if position < 0 and zscore > 2.5:
            return f"费率异常逆转 z={zscore:.2f}"

        return None

    def calc_size(self, coin: str, price: float) -> float:
        """计算仓位大小"""
        acct = self.agent.get_account()
        if not acct:
            return 0.0
        equity = acct.total_usd
        position_value = equity * self.config["max_position_pct"]
        coin_size = position_value / price
        return round(coin_size, 4)


def run_check(agent: TradingAgent, strategy: FundingRateStrategy):
    """只检查信号, 不下单"""
    print(f"\n{'='*60}")
    print(f"  资金费率策略检查 — {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    print(f"{'='*60}")

    for coin in CONFIG["coins"]:
        result = strategy.check(coin)
        if not result:
            print(f"  {coin}: 数据获取失败")
            continue

        rate_pct = result["current_rate"] * 100
        print(f"\n  [{coin}]")
        print(f"    当前费率: {rate_pct:.4f}%")
        print(f"    z-score:  {result['zscore']:.2f}")
        print(f"    EMA斜率:  {result['ema_slope']:.6f}")
        print(f"    数据点:   {result['rates_count']} 个")

        if result["signal"]:
            sig = result["signal"]
            print(f"    >> 信号: {sig['side'].upper()} (信心={sig['confidence']:.0%})")
            print(f"    原因: {sig['reason']}")
        else:
            print(f"    ✓ 无信号")

    # 检查当前持仓是否需要平仓
    positions = agent.get_positions()
    if positions:
        print(f"\n  ── 当前持仓 ──")
        for pos in positions:
            if abs(pos.size) < 0.001:
                continue
            exit_reason = strategy.should_exit(pos.coin, pos.size)
            status = f"→ 平仓信号: {exit_reason}" if exit_reason else "持有中"
            print(f"  {pos.coin}: {'LONG' if pos.size>0 else 'SHORT'} {abs(pos.size):.4f} {status}")
    else:
        print(f"\n  当前无持仓")


def run_trade(agent: TradingAgent, strategy: FundingRateStrategy):
    """检查信号+自动交易"""
    print(f"\n{'='*60}")
    print(f"  资金费率策略执行 — {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    print(f"{'='*60}")

    acct = agent.get_account()
    equity = acct.total_usd if acct else 0
    print(f"  账户权益: ${equity:.2f}")

    positions = {p.coin: p for p in (agent.get_positions() or []) if abs(p.size) > 0.001}
    results = []

    for coin in CONFIG["coins"]:
        result = strategy.check(coin)
        if not result:
            results.append(f"{coin}: 数据失败")
            continue

        rate_pct = result["current_rate"] * 100
        print(f"\n  [{coin}] 费率={rate_pct:.4f}% z={result['zscore']:.2f}")

        current_pos = positions.get(coin)

        # ── 有持仓: 检查是否需平仓 ──
        if current_pos:
            exit_reason = strategy.should_exit(coin, current_pos.size)
            if exit_reason:
                print(f"    平仓: {exit_reason}")
                r = agent.close_position(coin)
                print(f"    {'✓' if r.success else '✗'} {r.error or ''}")
                results.append(f"{coin}: 平仓 ({exit_reason})")
            else:
                # 检查止损
                md = agent.get_market_data(coin)
                if md:
                    entry = current_pos.entry_px or 0
                    change = (md.mid_px - entry) / entry if current_pos.size > 0 else (entry - md.mid_px) / entry
                    if change < -CONFIG["stop_loss_pct"]:
                        print(f"    止损触发 (跌幅 {change*100:.2f}%)")
                        r = agent.close_position(coin)
                        print(f"    {'✓' if r.success else '✗'} {r.error or ''}")
                        results.append(f"{coin}: 止损")
                    else:
                        print(f"    持有中 (浮盈 {change*100:+.2f}%)")
                        results.append(f"{coin}: 持有 ({change*100:+.2f}%)")
            continue

        # ── 无持仓: 检查是否开仓 ──
        if not result["signal"]:
            results.append(f"{coin}: 无信号")
            continue

        sig = result["signal"]
        if sig["confidence"] < CONFIG["min_confidence"]:
            results.append(f"{coin}: 信号强度不足 ({sig['confidence']:.0%})")
            continue

        md = agent.get_market_data(coin)
        if not md:
            continue

        size = strategy.calc_size(coin, md.mid_px)
        if size <= 0:
            results.append(f"{coin}: 仓位计算无效")
            continue

        print(f"    开{sig['side']} {size:.4f} {coin} @ ${md.mid_px:.2f}")
        print(f"    理由: {sig['reason']}")

        if sig["side"] == "long":
            r = agent.market_buy(coin, size)
        else:
            r = agent.market_sell(coin, size)

        if r.success:
            # 设杠杆
            try:
                agent.set_leverage(coin, CONFIG["leverage"])
            except Exception:
                pass
            print(f"    ✓ 开仓成功")
            results.append(f"{coin}: 开{sig['side']} {size:.4f}")
        else:
            print(f"    ✗ 开仓失败: {r.error}")
            results.append(f"{coin}: 开仓失败 ({r.error})")

    print(f"\n  ── 本轮摘要 ──")
    for r in results:
        print(f"  {r}")


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in ("check", "run"):
        print(__doc__)
        return

    mode = sys.argv[1]

    print(f"连接 HL {'testnet' if CONFIG['is_testnet'] else 'mainnet'}...")
    agent = TradingAgent(is_testnet=CONFIG["is_testnet"])
    if not agent.connect():
        print("连接失败")
        return

    strategy = FundingRateStrategy(agent)

    if mode == "check":
        run_check(agent, strategy)
    else:
        run_trade(agent, strategy)


if __name__ == "__main__":
    main()
