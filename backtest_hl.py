"""
backtest_hl.py — HyperLiquid 专用回测引擎

从 HyperLiquid 主网拉取历史 K 线 + 资金费率，对三套策略进行回测。

用法:
    python backtest_hl.py                          # 回测全部三个策略
    python backtest_hl.py --strategy funding        # 只回测费率混合
    python backtest_hl.py --strategy momentum      # 只回测双动量
    python backtest_hl.py --strategy reversion     # 只回测均值回归
    python backtest_hl.py --coin BTC --period 500  # 指定品种和周期
    python backtest_hl.py --no-chart               # 不显示图表（服务器环境）
"""
from __future__ import annotations

import sys
import json
import math
import time
import argparse
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

import numpy as np

sys.path.insert(0, str(Path.home() / "quant_trading"))

from trading_agent import TradingAgent
from strategies import (
    BaseStrategy,
    Signal,
    SignalType,
    FundingHybridStrategy,
    DualMomentumStrategy,
    MeanReversionStrategy,
    GridTradingStrategy,
    SmartMoneyFlowStrategy,
    KeltnerBreakoutStrategy,
)

# ──────────────────────────────────────────────
# 数据模型
# ──────────────────────────────────────────────


@dataclass
class Bar:
    """一根 K 线"""
    time: int  # ms timestamp
    open: float
    high: float
    low: float
    close: float
    volume: float
    funding_rate: float = 0.0  # 该小时的资金费率


@dataclass
class Trade:
    """模拟交易记录"""
    time: int
    coin: str
    side: str  # BUY / SELL
    size: float
    price: float
    pnl: float = 0.0
    reason: str = ""


@dataclass
class BacktestResult:
    """回测结果"""
    strategy_name: str
    coin: str
    initial_equity: float
    final_equity: float
    total_return: float
    max_drawdown: float
    sharpe_ratio: float
    win_rate: float
    total_trades: int
    profit_factor: float
    avg_win: float
    avg_loss: float
    equity_curve: list[float]
    trades: list[Trade]
    timestamps: list[int]
    funding_paid: float

# ──────────────────────────────────────────────
# 回测引擎
# ──────────────────────────────────────────────


class BacktestEngine:
    """回测引擎 — 负责数据拉取 + 模拟交易 + 指标计算"""

    FEE_RATE = 0.00035  # HyperLiquid taker fee: 0.035%

    def __init__(self, initial_equity: float = 500.0):
        self.initial_equity = initial_equity
        self._agent: Optional[TradingAgent] = None

    def connect(self) -> bool:
        """连接主网获取数据"""
        self._agent = TradingAgent(is_testnet=False)
        return self._agent.connect()

    def fetch_data(self, coin: str, bar_limit: int = 1500) -> list[Bar]:
        """拉取历史 K 线 + 资金费率"""
        if not self._agent:
            raise RuntimeError("not connected")

        # 1. 拉 K 线
        candles = self._agent._hl.get_candles(coin, "1h", bar_limit)
        print(f"  {coin}: {len(candles)} 根 K 线")

        if not candles:
            return []

        # 2. 拉资金费率历史
        start_time = candles[0].timestamp
        end_time = candles[-1].timestamp
        try:
            info = self._agent._hl.info
            raw_funding = info.funding_history(coin, start_time, end_time)
            print(f"  {coin}: {len(raw_funding)} 条资金费率记录")
        except Exception as e:
            print(f"  {coin}: 资金费率拉取失败 — {e}")
            raw_funding = []

        # 3. 构建 funding 映射 (time -> rate)
        funding_map: dict[int, float] = {}
        for f in raw_funding:
            t = f["time"] // 3600000 * 3600000  # 对齐到整点
            funding_map[t] = float(f["fundingRate"])

        # 4. 合并成 Bar
        bars = []
        for c in candles:
            t = c.timestamp // 3600000 * 3600000
            bars.append(Bar(
                time=c.timestamp,
                open=c.open,
                high=c.high,
                low=c.low,
                close=c.close,
                volume=c.volume,
                funding_rate=funding_map.get(t, 0.0),
            ))

        return bars

    def run(
        self,
        strategy: BaseStrategy,
        coin: str,
        bars: list[Bar],
        leverage: int = 1,
    ) -> BacktestResult:
        """在一组 bar 上运行策略（事件驱动模拟）"""
        if not bars:
            return self._empty_result(strategy.name, coin)

        # 状态
        equity = self.initial_equity
        position = 0.0  # 正=做多, 负=做空
        entry_price = 0.0
        position_value = 0.0

        equity_curve = [equity]
        trades: list[Trade] = []
        timestamps = [bars[0].time]

        total_funding_paid = 0.0

        # ── 预填充策略缓存 ──
        closes = [b.close for b in bars]
        if hasattr(strategy, '_ema_cache'):
            # 给至少 60 个 bar 做 EMA warmup
            strategy._ema_cache[coin] = closes[:max(60, strategy.trend_period + 10)]
        if hasattr(strategy, '_close_cache'):
            strategy._close_cache[coin] = closes[:max(60, max(getattr(strategy, 'momentum_windows', [20])) + 10)]
        if hasattr(strategy, '_cache'):
            strategy._cache[coin] = closes[:max(60, getattr(strategy, 'bb_period', 20) + 20)]

        # ── 创建上下文注入器 — 让策略在回测环境下工作 ──
        bt_ctx = _BacktestContext(closes, coin, bars[0].funding_rate)

        # 逐根 K 线模拟
        for i in range(1, len(bars)):
            bar = bars[i]

            # ── 资金费率支付 ──
            if abs(position) > 0 and bar.funding_rate != 0:
                funding_payment = -position * bar.close * bar.funding_rate * leverage
                equity += funding_payment
                total_funding_paid += funding_payment
                position_value = abs(position) * bar.close * leverage

            # ── 止损检查 (2%) ──
            if abs(position) > 0:
                if position > 0:
                    loss_pct = (bar.low - entry_price) / entry_price
                else:
                    loss_pct = (entry_price - bar.high) / entry_price
                if loss_pct < -0.02:
                    trade_pnl = loss_pct * position_value
                    equity += trade_pnl - position_value * self.FEE_RATE
                    trades.append(Trade(
                        time=bar.time, coin=coin, side="CLOSE",
                        size=abs(position), price=bar.close, pnl=trade_pnl, reason="止损"
                    ))
                    position = 0.0
                    entry_price = 0.0
                    position_value = 0.0
                    equity_curve.append(equity)
                    timestamps.append(bar.time)
                    continue

            # ── 更新上下文 ──
            bt_ctx._update(coin, bar.close, bar.funding_rate)

            # ── 生成信号 ──
            # 只有在 cache 预热足够后才开始生成信号
            if i > 60:
                try:
                    signals = strategy.on_tick(bt_ctx)
                except Exception as e:
                    signals = []
                    if i == 61:
                        print(f"    策略信号异常 (可忽略): {e}")
            else:
                signals = []

            for signal in signals:
                if signal.is_entry() and position == 0:
                    size = signal.size or (equity * 0.3 / bar.close)
                    side = "BUY" if signal.signal_type == SignalType.LONG else "SELL"
                    entry_price = bar.close * (1 + 0.0005)
                    position = size if signal.signal_type == SignalType.LONG else -size
                    position_value = size * entry_price * leverage
                    equity -= size * entry_price * self.FEE_RATE
                    trades.append(Trade(
                        time=bar.time, coin=coin, side=side, size=size,
                        price=entry_price, pnl=0.0, reason=signal.reason,
                    ))

                # 平反向仓 + 开新仓 (同向过滤)
                elif signal.is_entry() and position != 0:
                    is_long = position > 0
                    want_long = signal.signal_type == SignalType.LONG
                    if is_long != want_long:
                        # 平仓
                        close_pnl = ((entry_price - bar.close) / entry_price * position_value
                                     if position < 0
                                     else (bar.close - entry_price) / entry_price * position_value)
                        equity += close_pnl - position_value * self.FEE_RATE
                        trades.append(Trade(
                            time=bar.time, coin=coin,
                            side="COVER", size=abs(position),
                            price=bar.close, pnl=close_pnl, reason=f"反手:{signal.reason[:20]}"
                        ))
                        # 开新仓
                        size = signal.size or (equity * 0.3 / bar.close)
                        entry_price = bar.close * (1 + 0.0005)
                        position = size if want_long else -size
                        position_value = size * entry_price * leverage
                        equity -= size * entry_price * self.FEE_RATE
                        trades.append(Trade(
                            time=bar.time, coin=coin,
                            side="BUY" if want_long else "SELL", size=size,
                            price=entry_price, pnl=0.0, reason=signal.reason,
                        ))

            equity_curve.append(equity)
            timestamps.append(bar.time)

        # 最终平仓
        if abs(position) > 0:
            if position > 0:
                final_pnl = (bars[-1].close - entry_price) / entry_price * position_value
            else:
                final_pnl = (entry_price - bars[-1].close) / entry_price * position_value
            equity += final_pnl - position_value * self.FEE_RATE
            trades.append(Trade(
                time=bars[-1].time, coin=coin, side="CLOSE",
                size=abs(position), price=bars[-1].close, pnl=final_pnl, reason="最终平仓"
            ))
            equity_curve[-1] = equity

        return self._calc_metrics(
            strategy.name, coin, trades, equity_curve, timestamps, total_funding_paid
        )

    def _calc_metrics(
        self, name: str, coin: str,
        trades: list[Trade], equity_curve: list[float],
        timestamps: list[int], funding_paid: float,
    ) -> BacktestResult:
        """计算回测指标"""
        final_equity = equity_curve[-1] if equity_curve else self.initial_equity
        total_return = (final_equity / self.initial_equity - 1) * 100

        # 最大回撤
        peak = self.initial_equity
        max_dd = 0.0
        for eq in equity_curve:
            if eq > peak:
                peak = eq
            dd = (peak - eq) / peak * 100
            if dd > max_dd:
                max_dd = dd

        # 夏普比 (年化, 假设无风险利率 0%)
        if len(equity_curve) > 1:
            returns = [equity_curve[i] / equity_curve[i-1] - 1 for i in range(1, len(equity_curve))]
            avg_ret = np.mean(returns) if returns else 0
            std_ret = np.std(returns) if returns else 1
            # 年化: 每小时数据, 一年约 8760 小时
            sharpe = (avg_ret / std_ret * math.sqrt(8760)) if std_ret > 0 else 0
        else:
            sharpe = 0.0

        # 交易统计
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
            strategy_name=name,
            coin=coin,
            initial_equity=self.initial_equity,
            final_equity=final_equity,
            total_return=total_return,
            max_drawdown=max_dd,
            sharpe_ratio=sharpe,
            win_rate=win_rate,
            total_trades=total_trades,
            profit_factor=profit_factor,
            avg_win=avg_win,
            avg_loss=avg_loss,
            equity_curve=equity_curve,
            trades=trades,
            timestamps=timestamps,
            funding_paid=funding_paid,
        )

    def _empty_result(self, name: str, coin: str) -> BacktestResult:
        return BacktestResult(
            strategy_name=name, coin=coin,
            initial_equity=self.initial_equity,
            final_equity=self.initial_equity,
            total_return=0.0, max_drawdown=0.0,
            sharpe_ratio=0.0, win_rate=0.0,
            total_trades=0, profit_factor=0.0,
            avg_win=0.0, avg_loss=0.0,
            equity_curve=[self.initial_equity],
            trades=[], timestamps=[],
            funding_paid=0.0,
        )


# ──────────────────────────────────────────────
# 回测上下文 — 替代 TradingAgent，让策略在回测中正常生成信号
# ──────────────────────────────────────────────


class _BacktestContext:
    """回测上下文 — 替代 TradingAgent

    策略内部调用链路:
      on_tick(ctx) → generate_signals(ctx) → _evaluate(ctx, coin)
      → ctx.get_market_data(coin), ctx.get_all_mids(), ctx.get_account()
    """

    def __init__(self, closes: list[float], coin: str, funding_rate: float = 0.0):
        self._prices: dict[str, float] = {coin: closes[0] if closes else 0}
        self._funding: dict[str, float] = {coin: funding_rate}
        self._equity = 500.0

    def _update(self, coin: str, price: float, funding_rate: float):
        self._prices[coin] = price
        self._funding[coin] = funding_rate

    def get_market_data(self, coin: str):
        px = self._prices.get(coin, 0)
        fr = self._funding.get(coin, 0)
        return _MockMD(coin=coin, mid_px=px, funding_rate=fr)

    def get_all_mids(self) -> dict[str, str]:
        return {k: str(v) for k, v in self._prices.items()}

    def get_account(self):
        from trading_agent.models import AccountSummary
        return AccountSummary(
            address="bt", total_usd=self._equity,
            margin_used=0.0, margin_free=self._equity,
            positions=[], perp_pnl=0.0, spot_value=0.0,
        )

    @property
    def _hl(self):
        return self

    def get_candles(self, coin: str, interval: str, limit: int):
        return []  # 缓存已预热，不应调用到此


class _MockMD:
    """模拟 MarketData"""
    def __init__(self, coin: str, mid_px: float, funding_rate: float):
        self.coin = coin
        self.mid_px = mid_px
        self.bid_px = mid_px * 0.999
        self.ask_px = mid_px * 1.001
        self.funding_rate = funding_rate
        self.open_interest = 0.0
        self.volume_24h = 0.0


# ──────────────────────────────────────────────
# 报告 + 图表
# ──────────────────────────────────────────────


def print_results(results: list[BacktestResult]):
    """打印回测结果"""
    print(f"\n{'='*66}")
    print(f"  MSR 策略回测结果 — HyperLiquid 主网数据")
    print(f"{'='*66}")

    # 按策略分组
    by_strategy: dict[str, list[BacktestResult]] = {}
    for r in results:
        by_strategy.setdefault(r.strategy_name, []).append(r)

    for sname, sres in by_strategy.items():
        print(f"\n  ┌─ {sname} ───────────────────────────────────────┐")
        for r in sres:
            pnl_str = f"{r.total_return:+.2f}%"
            print(f"  │  {r.coin:5s}  |  收益 {pnl_str:>8s}  |  "
                  f"回撤 {r.max_drawdown:5.1f}%  |  夏普 {r.sharpe_ratio:.2f}  |  "
                  f"胜率 {r.win_rate:4.1f}%  |  交易 {r.total_trades:3d}  │")
        print(f"  └{'─'*50}┘")

    # 汇总
    print(f"\n  汇总统计:")
    all_returns = [r.total_return for r in results if abs(r.total_return) > 0.01]
    if all_returns:
        print(f"    平均收益: {np.mean(all_returns):+.2f}%")
        print(f"    最佳策略: {max(results, key=lambda r: r.total_return).strategy_name} "
              f"({max(results, key=lambda r: r.total_return).coin})  "
              f"{max(results, key=lambda r: r.total_return).total_return:+.2f}%")
        print(f"    最差策略: {min(results, key=lambda r: r.total_return).strategy_name} "
              f"({min(results, key=lambda r: r.total_return).coin})  "
              f"{min(results, key=lambda r: r.total_return).total_return:+.2f}%")

    print()


def plot_results(results: list[BacktestResult], save_path: Optional[str] = None):
    """绘制权益曲线"""
    try:
        import matplotlib.pyplot as plt
        import matplotlib
        matplotlib.rcParams['font.family'] = ['Microsoft YaHei', 'SimHei', 'sans-serif']
    except ImportError:
        print("  [图表] matplotlib 未安装，跳过")
        return

    n = len(results)
    fig, axes = plt.subplots(n, 1, figsize=(12, 4 * n), squeeze=False)
    fig.suptitle("MSR HyperLiquid 策略回测 — 权益曲线", fontsize=14, fontweight='bold')

    for i, r in enumerate(results):
        ax = axes[i][0]
        eq = r.equity_curve
        ts = r.timestamps

        if not eq or len(eq) < 2:
            ax.text(0.5, 0.5, "无数据", ha='center', va='center', transform=ax.transAxes)
            continue

        # 时间转日期字符串
        dates = [datetime.fromtimestamp(t / 1000).strftime('%m/%d') for t in ts] if ts else range(len(eq))

        ax.plot(dates, eq, label=f'{r.strategy_name} ({r.coin})', linewidth=1.5)
        ax.axhline(y=r.initial_equity, color='gray', linestyle='--', alpha=0.5, label='初始资金')

        # 标注
        pnl_color = 'green' if r.total_return >= 0 else 'red'
        ax.set_title(f"{r.strategy_name} — {r.coin}  "
                     f"收益 {r.total_return:+.2f}%  "
                     f"夏普 {r.sharpe_ratio:.2f}  "
                     f"回撤 {r.max_drawdown:.1f}%  "
                     f"胜率 {r.win_rate:.0f}%",
                     color=pnl_color, fontsize=11)

        ax.set_ylabel('Equity ($)')
        ax.grid(True, alpha=0.3)
        ax.legend(loc='lower right')

        # 标记交易点
        for t in r.trades:
            if t.time in ts:
                idx = ts.index(t.time)
                if idx < len(eq):
                    color = 'green' if t.pnl > 0 else 'red'
                    ax.scatter(idx, eq[idx], c=color, s=20, alpha=0.6, zorder=5)

        if len(dates) > 20:
            step = max(1, len(dates) // 15)
            ax.set_xticks(range(0, len(dates), step))
            ax.set_xticklabels([dates[i] for i in range(0, len(dates), step)], rotation=45, fontsize=8)

    plt.tight_layout()

    if save_path:
        plt.savefig(save_path, dpi=150, bbox_inches='tight')
        print(f"  图表已保存: {save_path}")

    plt.show()


def print_detailed_report(results: list[BacktestResult]):
    """打印详细的交易清单"""
    for r in results:
        if not r.trades:
            continue
        print(f"\n{'─'*60}")
        print(f"  {r.strategy_name} ({r.coin}) — 交易明细 ({len(r.trades)} 笔)")
        print(f"{'─'*60}")
        for t in r.trades:
            dt = datetime.fromtimestamp(t.time / 1000).strftime('%m/%d %H:%M')
            pnl_str = f"{t.pnl:+.2f}" if abs(t.pnl) > 0.001 else "  -"
            print(f"  {dt}  {t.side:6s}  {t.size:.4f}  @{t.price:.1f}  "
                  f"PnL={pnl_str:>7s}  {t.reason[:40]}")


# ──────────────────────────────────────────────
# Main
# ──────────────────────────────────────────────


def main():
    parser = argparse.ArgumentParser(description="MSR HyperLiquid 策略回测")
    parser.add_argument("--strategy", choices=["funding", "momentum", "reversion", "grid", "smartmoney", "keltner", "all", "old", "new"], default="new")
    parser.add_argument("--coin", default=None, help="品种 (默认全部)")
    parser.add_argument("--period", type=int, default=1000, help="回测 K 线数量 (默认 1000)")
    parser.add_argument("--no-chart", action="store_true", help="不显示图表")
    parser.add_argument("--detail", action="store_true", help="打印交易明细")
    parser.add_argument("--save", default=None, help="图表保存路径")
    args = parser.parse_args()

    # 配置
    all_coins = {
        "funding": ["BTC", "ETH", "SOL"],
        "momentum": ["BTC", "ETH", "SOL"],
        "reversion": ["BTC", "ETH"],
        "grid": ["BTC", "ETH", "SOL"],
        "smartmoney": ["BTC", "ETH", "SOL"],
        "keltner": ["BTC", "ETH", "SOL"],
    }

    strategies = []
    if args.strategy in ("old", "all", "funding"):
        strategies.append(("费率混合", FundingHybridStrategy(coins=all_coins["funding"])))
    if args.strategy in ("old", "all", "momentum"):
        strategies.append(("双动量趋势", DualMomentumStrategy(coins=all_coins["momentum"])))
    if args.strategy in ("old", "all", "reversion"):
        strategies.append(("均值回归", MeanReversionStrategy(coins=all_coins["reversion"])))
    if args.strategy in ("new", "all", "grid"):
        strategies.append(("网格交易", GridTradingStrategy(coins=all_coins["grid"])))
    if args.strategy in ("new", "all", "smartmoney"):
        strategies.append(("聪明钱流", SmartMoneyFlowStrategy(coins=all_coins["smartmoney"])))
    if args.strategy in ("new", "all", "keltner"):
        strategies.append(("Keltner突破", KeltnerBreakoutStrategy(coins=all_coins["keltner"])))

    # 引擎
    engine = BacktestEngine(initial_equity=500.0)
    if not engine.connect():
        print("连接失败")
        return

    all_results: list[BacktestResult] = []

    for sname, strategy in strategies:
        coins = strategy.coins if not args.coin else [args.coin]

        for coin in coins:
            print(f"\n  == {sname} ({coin}) == 拉取数据中...")

            bars = engine.fetch_data(coin, bar_limit=args.period)
            if not bars:
                print(f"    {coin}: 无数据，跳过")
                continue

            print(f"    运行回测...")
            result = engine.run(strategy, coin, bars)
            all_results.append(result)

            pnl_str = f"{result.total_return:+.2f}%"
            print(f"    结果: {pnl_str}  |  夏普 {result.sharpe_ratio:.2f}  "
                  f"|  回撤 {result.max_drawdown:.1f}%  |  "
                  f"胜率 {result.win_rate:.0f}%  |  交易 {result.total_trades} 次")

    # 输出
    if all_results:
        print_results(all_results)

        if args.detail:
            print_detailed_report(all_results)

        if not args.no_chart:
            save_path = args.save or str(Path.home() / "Desktop" / "MSR_回测曲线.png")
            plot_results(all_results, save_path=save_path)
    else:
        print("无回测结果")


if __name__ == "__main__":
    main()
