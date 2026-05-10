"""
backtest_nunchi.py — Nunchi-trade 18 策略综合回测

对 agent-cli 的 18 个策略进行回测:
  - 信号类策略 (6个): 用 HyperLiquid 历史 OHLCV + 资金费率数据
  - 做市/套利类 (12个): 用 agent-cli mock 模式运行

输出: 报告到桌面
"""
from __future__ import annotations

import os
import sys
import math
import json
import time
import argparse
import subprocess
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional
from collections import deque

import numpy as np

sys.path.insert(0, str(Path.home() / "quant_trading"))

# ──────────────────────────────────────────────
# 导入 Nunchi 策略
# ──────────────────────────────────────────────
from common.models import MarketSnapshot, StrategyDecision

from strategies.trend_follower import TrendFollowerStrategy
from strategies.momentum_breakout import MomentumBreakoutStrategy
from strategies.mean_reversion import MeanReversionStrategy
from strategies.funding_momentum import FundingMomentumStrategy
from strategies.oi_divergence import OIDivergenceStrategy
from strategies.simplified_ensemble import SimplifiedEnsembleStrategy

SIGNAL_STRATEGIES = {
    "trend_follower": TrendFollowerStrategy,
    "momentum_breakout": MomentumBreakoutStrategy,
    "mean_reversion": MeanReversionStrategy,
    "funding_momentum": FundingMomentumStrategy,
    "oi_divergence": OIDivergenceStrategy,
    "simplified_ensemble": SimplifiedEnsembleStrategy,
}

# 仅 mock 模式测试的策略
MOCK_ONLY_STRATEGIES = [
    "simple_mm", "avellaneda_mm", "engine_mm", "regime_mm",
    "grid_mm", "liquidation_mm", "funding_arb", "basis_arb",
    "aggressive_taker", "hedge_agent", "rfq_agent", "claude_agent",
]

# ──────────────────────────────────────────────
# 数据模型
# ──────────────────────────────────────────────

@dataclass
class Bar:
    time: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    funding_rate: float = 0.0


@dataclass
class Trade:
    time: int
    side: str
    size: float
    price: float
    pnl: float = 0.0
    reason: str = ""


@dataclass
class BacktestResult:
    strategy: str
    coin: str
    initial_eq: float
    final_eq: float
    total_return: float
    max_drawdown: float
    sharpe: float
    win_rate: float
    total_trades: int
    profit_factor: float
    avg_win: float
    avg_loss: float
    trades: list[Trade]
    equity_curve: list[float]
    timestamps: list[int]
    funding_paid: float = 0.0
    mock_pnl: float = 0.0
    mock_fill_rate: float = 0.0


# ──────────────────────────────────────────────
# 数据获取
# ──────────────────────────────────────────────

def fetch_bars(coin: str, limit: int = 1500) -> list[Bar]:
    """从 HyperLiquid 主网拉取 K 线 + 资金费率"""
    from trading_agent import TradingAgent
    agent = TradingAgent(is_testnet=False)
    if not agent.connect():
        print(f"  {coin}: 连接失败")
        return []

    candles = agent._hl.get_candles(coin, "1h", limit)
    print(f"  {coin}: {len(candles)} candles")

    if not candles:
        return []

    start_time = candles[0].timestamp
    end_time = candles[-1].timestamp
    try:
        info = agent._hl.info
        raw_funding = info.funding_history(coin, start_time, end_time)
        print(f"  {coin}: {len(raw_funding)} funding records")
    except Exception as e:
        print(f"  {coin}: funding fetch failed — {e}")
        raw_funding = []

    funding_map = {}
    for f in raw_funding:
        t = f["time"] // 3600000 * 3600000
        funding_map[t] = float(f["fundingRate"])

    bars = []
    for c in candles:
        t = c.timestamp // 3600000 * 3600000
        bars.append(Bar(
            time=c.timestamp, open=c.open, high=c.high,
            low=c.low, close=c.close, volume=c.volume,
            funding_rate=funding_map.get(t, 0.0),
        ))

    return bars


# ──────────────────────────────────────────────
# 回测引擎 — 适配 Nunchi 策略
# ──────────────────────────────────────────────

FEE_RATE = 0.00035


class NunchiBacktest:
    """回测引擎 — 用 candle 数据驱动 agent-cli 策略的 on_tick"""

    def __init__(self, strategy_name: str, initial_equity: float = 1000.0):
        self.strategy_name = strategy_name
        self.initial_equity = initial_equity

    def run(self, coin: str, bars: list[Bar]) -> BacktestResult:
        if not bars:
            return self._empty(coin)

        # 初始化策略实例 — 仓位 size 用 coins 数量, 按 $1000 等额计算
        # 对于 BTC 等高价币, 0.01 就够; 策略的 size 是 coin 数量
        base_coin_size = max(0.01, self.initial_equity * 0.1 / bars[0].close)
        strategy_cls = SIGNAL_STRATEGIES[self.strategy_name]
        strategy = strategy_cls(size=base_coin_size)

        # 状态
        equity = self.initial_equity
        position = 0.0
        entry_price = 0.0
        position_value = 0.0

        equity_curve = [equity]
        trades: list[Trade] = []
        timestamps = [bars[0].time]

        total_funding_paid = 0.0

        # 策略内部缓冲 (close/high/low 等由 on_tick 自行管理)
        # 只需要模拟 MarketSnapshot 即可

        for i in range(1, len(bars)):
            bar = bars[i]

            # ── 资金费率 ──
            if abs(position) > 0 and bar.funding_rate != 0:
                funding_payment = -position * bar.close * bar.funding_rate * 3
                equity += funding_payment
                total_funding_paid += funding_payment
                position_value = abs(position) * bar.close * 3

            # ── 止损 (2%) ──
            if abs(position) > 0:
                loss_pct = ((bar.low - entry_price) / entry_price
                           if position > 0
                           else (entry_price - bar.high) / entry_price)
                if loss_pct < -0.02:
                    trade_pnl = loss_pct * position_value
                    equity += trade_pnl - position_value * FEE_RATE
                    trades.append(Trade(
                        time=bar.time, side="CLOSE",
                        size=abs(position), price=bar.close,
                        pnl=trade_pnl, reason="stop_loss"
                    ))
                    position = 0.0
                    entry_price = 0.0
                    position_value = 0.0
                    equity_curve.append(equity)
                    timestamps.append(bar.time)
                    continue

            # ── 构建 MarketSnapshot (模拟 tick 数据用 candle close) ──
            snapshot = MarketSnapshot(
                instrument=f"{coin}-PERP",
                mid_price=bar.close,
                bid=bar.close * 0.9995,
                ask=bar.close * 1.0005,
                volume_24h=bar.volume,
                funding_rate=bar.funding_rate,
                open_interest=1.0,  # 无 OI 数据时用占位
            )

            # ── 模拟的 StrategyContext ──
            class MockCtx:
                position_qty = position

            ctx = MockCtx()

            # ── 调用策略逻辑 ──
            try:
                decisions = strategy.on_tick(snapshot, ctx)
            except Exception as e:
                decisions = []

            for dec in decisions:
                if not hasattr(dec, 'action') or dec.action != "place_order":
                    continue

                side = getattr(dec, 'side', 'buy')
                sz = getattr(dec, 'size', 0.5)
                is_buy = side == "buy"

                if position == 0:
                    # 开仓 — 限制仓位大小不超过权益的 30%
                    pos_size = min(sz, equity * 0.3 / bar.close)
                    if pos_size <= 0:
                        continue
                    entry_price = bar.close * 1.0005 if is_buy else bar.close * 0.9995
                    position = pos_size if is_buy else -pos_size
                    position_value = pos_size * entry_price * 3
                    equity -= pos_size * entry_price * FEE_RATE
                    trades.append(Trade(
                        time=bar.time, side="BUY" if is_buy else "SELL",
                        size=pos_size, price=entry_price, pnl=0.0,
                        reason=getattr(dec, 'meta', {}).get('signal', 'entry')[:20],
                    ))

                elif (position > 0 and not is_buy) or (position < 0 and is_buy):
                    # 反手: 先平再开
                    close_pnl = ((entry_price - bar.close) / entry_price * position_value
                                if position < 0
                                else (bar.close - entry_price) / entry_price * position_value)
                    equity += close_pnl - position_value * FEE_RATE
                    trades.append(Trade(
                        time=bar.time, side="COVER",
                        size=abs(position), price=bar.close,
                        pnl=close_pnl,
                        reason=f"reverse:{getattr(dec, 'meta', {}).get('signal', 'exit')[:20]}",
                    ))
                    if equity <= 0:
                        position = 0; entry_price = 0; position_value = 0
                        equity_curve.append(0); timestamps.append(bar.time)
                        continue
                    entry_price = bar.close * 1.0005 if is_buy else bar.close * 0.9995
                    pos_size = min(sz, equity * 0.3 / bar.close)
                    position = pos_size if is_buy else -pos_size
                    position_value = pos_size * entry_price * 3
                    equity -= pos_size * entry_price * FEE_RATE
                    trades.append(Trade(
                        time=bar.time, side="BUY" if is_buy else "SELL",
                        size=pos_size, price=entry_price, pnl=0.0,
                        reason=getattr(dec, 'meta', {}).get('signal', 're_entry')[:20],
                    ))

            equity_curve.append(equity)
            timestamps.append(bar.time)

        # 最终平仓
        if abs(position) > 0:
            if position > 0:
                final_pnl = (bars[-1].close - entry_price) / entry_price * position_value
            else:
                final_pnl = (entry_price - bars[-1].close) / entry_price * position_value
            equity += final_pnl - position_value * FEE_RATE
            trades.append(Trade(
                time=bars[-1].time, side="CLOSE",
                size=abs(position), price=bars[-1].close,
                pnl=final_pnl, reason="final_close",
            ))
            equity_curve[-1] = equity

        return self._metrics(coin, trades, equity_curve, timestamps, total_funding_paid)

    def _metrics(self, coin, trades, eq_curve, timestamps, funding_paid):
        final_eq = eq_curve[-1] if eq_curve else self.initial_equity
        total_return = (final_eq / self.initial_equity - 1) * 100

        peak = self.initial_equity
        max_dd = 0.0
        for eq in eq_curve:
            if eq > peak:
                peak = eq
            dd = (peak - eq) / peak * 100
            if dd > max_dd:
                max_dd = dd

        if len(eq_curve) > 1:
            returns = [eq_curve[i] / eq_curve[i-1] - 1 for i in range(1, len(eq_curve))]
            avg_ret = np.mean(returns) if returns else 0
            std_ret = np.std(returns) if returns else 1
            sharpe = (avg_ret / std_ret * math.sqrt(8760)) if std_ret > 0 else 0
        else:
            sharpe = 0.0

        closed = [t for t in trades if abs(t.pnl) > 0.001]
        wins = [t for t in closed if t.pnl > 0]
        losses = [t for t in closed if t.pnl <= 0]
        total_trades = len(closed)
        win_rate = len(wins) / total_trades * 100 if total_trades > 0 else 0
        profit_factor = (
            sum(t.pnl for t in wins) / abs(sum(t.pnl for t in losses))
            if losses and sum(t.pnl for t in losses) != 0
            else float('inf') if wins else 0
        )
        avg_win = sum(t.pnl for t in wins) / len(wins) if wins else 0
        avg_loss = sum(t.pnl for t in losses) / len(losses) if losses else 0

        return BacktestResult(
            strategy=self.strategy_name, coin=coin,
            initial_eq=self.initial_equity, final_eq=final_eq,
            total_return=total_return, max_drawdown=max_dd,
            sharpe=sharpe, win_rate=win_rate,
            total_trades=total_trades, profit_factor=profit_factor,
            avg_win=avg_win, avg_loss=avg_loss,
            trades=trades, equity_curve=eq_curve,
            timestamps=timestamps, funding_paid=funding_paid,
        )

    def _empty(self, coin):
        return BacktestResult(
            strategy=self.strategy_name, coin=coin,
            initial_eq=self.initial_equity, final_eq=self.initial_equity,
            total_return=0.0, max_drawdown=0.0, sharpe=0.0,
            win_rate=0.0, total_trades=0, profit_factor=0.0,
            avg_win=0.0, avg_loss=0.0, trades=[], equity_curve=[self.initial_equity],
            timestamps=[], funding_paid=0.0,
        )


# ──────────────────────────────────────────────
# Mock 模式运行器 (做市/套利策略)
# ──────────────────────────────────────────────

def run_mock_strategy(name: str, ticks: int = 20) -> dict:
    """通过命令行运行 hl run --mock 并解析结果"""
    hl_bin = str(Path.home() / "quant_trading/.venv/Scripts/hl.exe")
    env = {
        "HL_PRIVATE_KEY": os.environ.get("HYPERLIQUID_PRIVATE_KEY", ""),
        "HL_TESTNET": "true",
        "PATH": str(Path.home() / "quant_trading/.venv/Scripts") + ";" + os.environ.get("PATH", ""),
    }
    cmd = [hl_bin, "run", name, "--mock", "--max-ticks", str(ticks)]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=300, env=env)
        output = result.stdout + result.stderr
    except Exception as e:
        return {"name": name, "pnl": 0, "filled": 0, "placed": 0, "error": str(e)}

    pnl = 0.0
    placed = 0
    filled = 0
    for line in output.split("\n"):
        if "PnL:" in line:
            import re
            m = re.search(r'[+-]?\$?[\d,.]+', line.split("PnL:")[-1])
            if m:
                try:
                    pnl = float(m.group().replace("$", "").replace(",", ""))
                except:
                    pass
        if "placed," in line:
            m = re.search(r'(\d+)\s+placed', line)
            if m:
                placed = int(m.group(1))
            m = re.search(r'(\d+)\s+filled', line)
            if m:
                filled = int(m.group(1))
        if "Shutdown Summary" in line:
            m = re.search(r'[\d.]+', line)
            # Try parsing next lines

    # More robust parsing from shutdown summary
    lines = output.split("\n")
    for i, line in enumerate(lines):
        if "Orders:" in line:
            m_placed = __import__('re').search(r'(\d+)\s+placed', line)
            m_filled = __import__('re').search(r'(\d+)\s+filled', line)
            if m_placed: placed = int(m_placed.group(1))
            if m_filled: filled = int(m_filled.group(1))
        if "PnL:" in line:
            m = __import__('re').search(r'[+-]?\$?([\d.]+)', line.split("PnL:")[-1])
            if m: pnl = float(m.group(1))

    return {
        "name": name,
        "pnl": pnl,
        "placed": placed,
        "filled": filled,
        "fill_rate": (filled / placed * 100) if placed > 0 else 0,
        "error": None,
    }


# ──────────────────────────────────────────────
# 报告生成
# ──────────────────────────────────────────────

def generate_report(results: list[BacktestResult], mock_results: list[dict]):
    """生成回测报告到桌面"""
    desktop = Path.home() / "Desktop"
    report_path = desktop / "MSR_Nunchi回测报告.md"

    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    lines = [
        f"# Nunchi-trade 18 策略回测报告",
        f"",
        f"**生成时间**: {now}",
        f"**数据源**: HyperLiquid 主网 1h K 线 (回测) + Mock 模拟 (做市/套利)",
        f"**初始资金**: $1,000",
        f"",
        f"---",
        f"",
        f"## 一、信号类策略回测结果（OHLCV 历史数据）",
        f"",
        f"| 策略 | 币种 | 收益率 | 夏普比 | 最大回撤 | 胜率 | 交易次数 | 盈亏比 |",
        f"|------|------|--------|--------|----------|------|----------|--------|",
    ]

    # 按策略分组
    by_strategy = {}
    for r in results:
        by_strategy.setdefault(r.strategy, []).append(r)

    for sname, sres in sorted(by_strategy.items()):
        for r in sres:
            pf_str = f"{r.profit_factor:.2f}" if r.profit_factor != float('inf') else "∞"
            lines.append(
                f"| {sname} | {r.coin} | {r.total_return:+.2f}% | "
                f"{r.sharpe:.2f} | {r.max_drawdown:.2f}% | "
                f"{r.win_rate:.1f}% | {r.total_trades} | {pf_str} |"
            )

        # 策略汇总 (取平均)
        avg_ret = np.mean([r.total_return for r in sres])
        avg_sharpe = np.mean([r.sharpe for r in sres])
        avg_dd = np.mean([r.max_drawdown for r in sres])
        total_trades = sum(r.total_trades for r in sres)
        avg_wr = np.mean([r.win_rate for r in sres if r.total_trades > 0])
        lines.append(
            f"| **{sname} 平均** | **ALL** | **{avg_ret:+.2f}%** | "
            f"**{avg_sharpe:.2f}** | **{avg_dd:.2f}%** | "
            f"**{avg_wr:.1f}%** | **{total_trades}** | |"
        )
        lines.append("")

    lines.extend([
        f"## 二、信号策略详情",
        f"",
    ])

    strategy_descriptions = {
        "trend_follower": "EMA7/26 交叉 + ADX > 15 趋势确认入场, ADX < 12 或 ATR 跟踪止损离场",
        "momentum_breakout": "20周期高低点突破 + 成交量放大 1.5x 确认入场, 跟踪止损离场",
        "mean_reversion": "SMA20 偏离 > 15bps 时反向开仓, 回归均值离场",
        "funding_momentum": "资金费率 z-score 极端值 + EMA 趋势确认入场, 费率回归或 ATR 止损离场",
        "oi_divergence": "价格与 OI 同向变化 + 成交量确认入场, OI 背离或 RSI 极端离场",
        "simplified_ensemble": "6信号集成投票 (动量+EMA+RSI+MACD+布林带), 4/6 阈值, ATR 跟踪止损",
    }

    for sname, sres in sorted(by_strategy.items()):
        desc = strategy_descriptions.get(sname, "")
        lines.append(f"### {sname}")
        lines.append(f"")
        lines.append(f"**逻辑**: {desc}")
        lines.append(f"")
        # 每笔交易明细
        for r in sres:
            lines.append(f"**{r.coin}** — {r.total_trades} 笔交易, 收益率 {r.total_return:+.2f}%, 最终权益 ${r.final_eq:.2f}")
            if r.trades:
                lines.append(f"")
                lines.append("| # | 时间 | 方向 | 价格 | PnL | 原因 |")
                lines.append("|---|------|------|------|-----|------|")
                for j, t in enumerate(r.trades[-20:]):  # 最近20笔
                    ttime = datetime.fromtimestamp(t.time / 1000).strftime("%m-%d %H:%M") if t.time > 1e10 else str(t.time)
                    lines.append(
                        f"| {j+1} | {ttime} | {t.side} | ${t.price:.2f} | "
                        f"{t.pnl:+.2f} | {t.reason[:30]} |"
                    )
            lines.append(f"")

    lines.extend([
        f"## 三、做市/套利类策略 (Mock 模拟)",
        f"",
        f"这些策略需要 L2 盘口数据，使用 agent-cli mock 模式运行 20 tick。",
        f"",
        f"| 策略 | PnL | 下单数 | 成交数 | 成交率 |",
        f"|------|-----|--------|--------|--------|",
    ])

    for m in mock_results:
        err = f" ({m['error']})" if m.get('error') else ""
        lines.append(
            f"| {m['name']} | ${m['pnl']:+.2f}{err} | {m['placed']} | "
            f"{m['filled']} | {m['fill_rate']:.0f}% |"
        )

    lines.extend([
        f"",
        f"## 四、总结",
        f"",
    ])

    # 找出最佳策略
    best_strat = max(results, key=lambda r: r.total_return) if results else None
    worst_strat = min(results, key=lambda r: r.total_return) if results else None

    if best_strat:
        lines.append(f"- **最佳信号策略**: {best_strat.strategy}({best_strat.coin}) — 收益率 {best_strat.total_return:+.2f}%")
    if worst_strat:
        lines.append(f"- **最差信号策略**: {worst_strat.strategy}({worst_strat.coin}) — 收益率 {worst_strat.total_return:+.2f}%")

    # 盈利策略统计
    profit_strats = [r for r in results if r.total_return > 0]
    lines.append(f"- 信号策略盈利比例: {len(profit_strats)}/{len(results)} ({len(profit_strats)/len(results)*100:.0f}% 如果 results)")
    lines.append(f"- 做市策略需 L2 盘口数据才能准确回测，mock 结果仅供参考")

    lines.append(f"")
    lines.append(f"---")
    lines.append(f"*报告由 MSR 策略猎手部门生成*")

    report_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"\n报告已保存: {report_path}")
    return report_path


# ──────────────────────────────────────────────
# Main
# ──────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Nunchi 18 策略回测")
    parser.add_argument("--coins", default="BTC,ETH,SOL", help="回测币种")
    parser.add_argument("--period", type=int, default=1500, help="K 线数量")
    parser.add_argument("--mock-ticks", type=int, default=20, help="Mock 测试 tick 数")
    parser.add_argument("--skip-mock", action="store_true", help="跳过 mock 测试")
    parser.add_argument("--strategy", help="只测试指定策略名")
    args = parser.parse_args()

    coins = [c.strip() for c in args.coins.split(",")]

    # ── 信号策略回测 ──
    signal_results = []

    if not args.strategy or args.strategy in SIGNAL_STRATEGIES:
        strats_to_test = [args.strategy] if args.strategy else list(SIGNAL_STRATEGIES.keys())

        # Fetch data
        bars_cache = {}
        for coin in coins:
            print(f"\n拉取 {coin} 数据...")
            bars = fetch_bars(coin, args.period)
            if bars:
                bars_cache[coin] = bars

        if not bars_cache:
            print("错误: 没有获取到任何数据")
            return

        # Run backtests
        for sname in strats_to_test:
            for coin in coins:
                if coin not in bars_cache:
                    continue
                bars = bars_cache[coin]
                print(f"\n回测 {sname} on {coin} ({len(bars)} bars)...")
                bt = NunchiBacktest(sname)
                result = bt.run(coin, bars)
                signal_results.append(result)
                print(f"  收益率: {result.total_return:+.2f}% | "
                      f"夏普: {result.sharpe:.2f} | "
                      f"回撤: {result.max_drawdown:.2f}% | "
                      f"交易: {result.total_trades} | "
                      f"胜率: {result.win_rate:.1f}%")

    # ── Mock 测试 ──
    mock_results = []
    if not args.skip_mock and (not args.strategy or args.strategy in MOCK_ONLY_STRATEGIES):
        mock_list = [args.strategy] if args.strategy else MOCK_ONLY_STRATEGIES
        print(f"\n{'='*50}")
        print(f"运行 Mock 测试 ({len(mock_list)} 个策略)...")
        for name in mock_list:
            print(f"  {name}...", end=" ", flush=True)
            result = run_mock_strategy(name, args.mock_ticks)
            mock_results.append(result)
            print(f"PnL=${result['pnl']:+.2f} fill={result['fill_rate']:.0f}%")

    # ── 生成报告 ──
    report_path = generate_report(signal_results, mock_results)

    # 打印摘要
    print(f"\n{'='*60}")
    print(f"  回测完成!")
    print(f"  信号策略: {len(signal_results)} 组")
    print(f"  Mock 策略: {len(mock_results)} 个")
    print(f"  报告: {report_path}")
    print(f"{'='*60}")


if __name__ == "__main__":
    main()
