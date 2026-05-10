"""
MSR 模拟盘交易训练 — HyperLiquid Testnet

三阶段计划:
  Phase 1 (第 1-3 天): 费率混合策略 (简化版) — BTC/ETH
  Phase 2 (第 4-7 天): 费率混合 + 均值回归 双策略
  Phase 3 (第 8-14 天): 三策略并行，择优执行

用法:
  python run_sim.py                    # 交互式 Phase 1 循环
  python run_sim.py --phase 1          # 指定阶段
  python run_sim.py --once             # 单次信号检查 + 交易
  python run_sim.py --status           # 查看账户状态与持仓
  python run_sim.py --monitor          # 持续监控模式 (每 60s)
"""
from __future__ import annotations

import sys
import time
import json
import argparse
from datetime import datetime
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path.home() / "quant_trading"))

from trading_agent import TradingAgent, RiskConfig, OrderSide
from strategies import (
    FundingHybridStrategy,
    MeanReversionStrategy,
    DualMomentumStrategy,
    Signal,
    SignalType,
)

# ---- 风控（MSR 报告红线） ----
RISK_CONFIG = RiskConfig(
    max_position_size_usd=500.0,
    max_total_leverage=3.0,
    max_position_count=3,
    daily_loss_limit=25.0,
    max_order_frequency=10.0,
    stop_loss_pct=0.02,
    take_profit_pct=0.04,
)

COINS_MAIN = ["BTC", "ETH"]
COINS_ALL = ["BTC", "ETH", "SOL"]

PHASE_CONFIG = {
    1: {
        "name": "Phase 1 — 费率混合策略(简化版)",
        "strategies": ["funding_hybrid"],
        "coins": COINS_MAIN,
        "description": "跑通流程，熟悉平台",
    },
    2: {
        "name": "Phase 2 — 费率混合 + 均值回归",
        "strategies": ["funding_hybrid", "mean_reversion"],
        "coins": COINS_MAIN,
        "description": "双策略交叉验证信号",
    },
    3: {
        "name": "Phase 3 — 三策略并行",
        "strategies": ["funding_hybrid", "mean_reversion", "dual_momentum"],
        "coins": COINS_ALL,
        "description": "确定主策略，参数优化",
    },
}


class SimRunner:
    """模拟盘交易训练主管"""

    def __init__(self, phase: int = 1):
        self.phase = phase
        self.config = PHASE_CONFIG[phase]
        self.agent = TradingAgent(is_testnet=True, risk_config=RISK_CONFIG)
        self.strategies: list = []
        self._trade_log: list[dict] = []
        self._day = 1
        self._start_time = time.time()

    # ---- 初始化 ----

    def connect(self) -> bool:
        print(f"\n{'='*56}")
        print(f"  MSR 模拟盘交易训练 — {self.config['name']}")
        print(f"  目标: {self.config['description']}")
        print(f"{'='*56}\n")

        if not self.agent.connect():
            print("连接失败！")
            return False
        return True

    def init_strategies(self):
        """初始化当前阶段策略"""
        self.strategies = []
        for name in self.config["strategies"]:
            coins = self.config["coins"]
            if name == "funding_hybrid":
                s = FundingHybridStrategy(coins=coins)
            elif name == "mean_reversion":
                s = MeanReversionStrategy(coins=coins)
            elif name == "dual_momentum":
                s = DualMomentumStrategy(coins=coins)
            else:
                continue

            print(f"  初始化策略: {s.name} ...")
            s.warmup(self.agent)
            self.strategies.append(s)
            print(f"    OK")

        print(f"  共 {len(self.strategies)} 个策略就绪\n")

    # ---- 核心循环 ----

    def run_once(self) -> list[Signal]:
        """单次信号生成 + 交易执行"""
        all_signals: list[Signal] = []

        for strategy in self.strategies:
            try:
                signals = strategy.on_tick(self.agent)
                # 风控检查
                filtered = self._risk_filter(signals)
                all_signals.extend(filtered)

                for s in filtered:
                    self._execute_signal(s)
                    strategy.on_trade(s, None)

            except Exception as e:
                print(f"  [ERROR] {strategy.name}: {e}")

        return all_signals

    def run_loop(self, interval: int = 120):
        """持续运行循环"""
        print(f"  启动循环 (每 {interval}s 检查一次, Ctrl+C 停止)\n")

        try:
            while True:
                now = datetime.now().strftime("%H:%M:%S")
                print(f"\n[{now}] === 信号检查 ===")

                signals = self.run_once()

                if not signals:
                    print("  无交易信号")

                # 止损检查
                stop_signals = self.agent.check_positions()
                for s in stop_signals:
                    coin = s.message.split(":")[0]
                    print(f"  ⚠ 止损触发: {s.message}")
                    self.agent.close_position(coin)

                self._print_status()

                # 检查日亏损
                self._check_daily_loss()

                # 休眠
                if interval > 0:
                    time.sleep(interval)
                else:
                    break

        except KeyboardInterrupt:
            print("\n\n  循环已停止")

    # ---- 信号执行 ----

    def _risk_filter(self, signals: list[Signal]) -> list[Signal]:
        """过滤: 已有反向持仓的不开仓"""
        try:
            positions = self.agent.get_positions()
            pos_map = {p.coin: p for p in positions if abs(p.size) > 0.001}
        except Exception:
            pos_map = {}

        filtered = []
        for s in signals:
            if not s.is_entry():
                filtered.append(s)
                continue

            pos = pos_map.get(s.coin)
            if pos is None:
                filtered.append(s)
                continue

            # 已有同向持仓 → 跳过
            if s.signal_type == SignalType.LONG and pos.size > 0:
                continue
            if s.signal_type == SignalType.SHORT and pos.size < 0:
                continue

            filtered.append(s)

        return filtered

    def _execute_signal(self, signal: Signal):
        """执行单个信号"""
        if signal.is_entry():
            side = "BUY" if signal.signal_type == SignalType.LONG else "SELL"
            coin = signal.coin
            size = signal.size or 0.001
            print(f"  >> {side} {coin} {size:.4f}  (conf={signal.confidence}, {signal.reason})")

            try:
                if signal.signal_type == SignalType.LONG:
                    result = self.agent.market_buy(coin, size, slippage=0.02)
                else:
                    result = self.agent.market_sell(coin, size, slippage=0.02)

                self._trade_log.append({
                    "time": time.time(),
                    "coin": coin,
                    "side": side,
                    "size": size,
                    "success": result.success,
                    "error": result.error,
                })
                status = "✓" if result.success else "✗"
                print(f"     {status} {result.error or '成交'}")

            except Exception as e:
                print(f"     ✗ 执行异常: {e}")

        elif signal.is_exit():
            print(f"  >> CLOSE {signal.coin} ({signal.reason})")
            try:
                result = self.agent.close_position(signal.coin)
                print(f"     {'✓' if result.success else '✗'} {result.error or '平仓'}")
            except Exception as e:
                print(f"     ✗ 平仓异常: {e}")

    # ---- 状态与报告 ----

    def _print_status(self):
        """打印简明状态"""
        try:
            acct = self.agent.get_account()
            if not acct:
                return
            print(f"\n  账户: ${acct.total_usd:.2f} | "
                  f"保证金: ${acct.margin_used:.2f} | "
                  f"可用: ${acct.margin_free:.2f} | "
                  f"持仓: {len(acct.positions)}")

            for p in acct.positions:
                side = "L" if p.size > 0 else "S"
                print(f"    {p.coin:6s} {side} {abs(p.size):.4f} "
                      f"entry={p.entry_px:.1f} UPnL={p.unrealized_pnl:+.2f}")

            # 信号统计
            if hasattr(self.agent._risk, "_trades"):
                recent = self.agent._risk.get_recent_trades(60)
                if recent:
                    print(f"  近1h交易: {len(recent)} 笔")
        except Exception:
            pass

    def _check_daily_loss(self):
        """检查日亏损是否超限"""
        try:
            recent = self.agent._risk.get_recent_trades(60 * 24)
            total_pnl = sum(t.pnl or 0 for t in recent)
            limit = self.agent._risk.config.daily_loss_limit
            if total_pnl < -limit:
                print(f"\n  ⚠ 警告: 今日亏损 ${total_pnl:.2f} 超过限制 ${limit:.0f}")
        except Exception:
            pass

    def report(self) -> str:
        """生成运行报告"""
        try:
            acct = self.agent.get_account()
        except Exception:
            acct = None

        lines = [f"\n{'='*56}",
                 f"  MSR 模拟盘报告 — {self.config['name']}",
                 f"  {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
                 f"{'='*56}"]

        if acct:
            lines.append(f"\n  初始资金: $500.00")
            lines.append(f"  当前权益: ${acct.total_usd:.2f}")
            lines.append(f"  总盈亏: ${acct.total_usd - 500:.2f}")
            lines.append(f"  持仓数: {len(acct.positions)}")

            if acct.positions:
                for p in acct.positions:
                    side = "LONG" if p.size > 0 else "SHORT"
                    lines.append(f"    {p.coin:6s} {side:5s} {abs(p.size):.4f} "
                                 f"@{p.entry_px:.1f} UPnL={p.unrealized_pnl:+.2f}")

        lines.append(f"\n  运行时间: {(time.time() - self._start_time) / 60:.0f} 分钟")
        lines.append(f"  交易次数: {len(self._trade_log)}")
        lines.append(f"  策略: {', '.join(s.name for s in self.strategies)}")
        lines.append(f"\n{'='*56}")

        return "\n".join(lines)


# ---- CLI ----

def main():
    parser = argparse.ArgumentParser(description="MSR 模拟盘交易训练")
    parser.add_argument("--phase", type=int, default=1, choices=[1, 2, 3], help="阶段 (默认 1)")
    parser.add_argument("--once", action="store_true", help="单次检查")
    parser.add_argument("--monitor", action="store_true", help="持续监控")
    parser.add_argument("--interval", type=int, default=120, help="监控间隔秒数 (默认 120)")
    parser.add_argument("--status", action="store_true", help="查看账户状态")
    args = parser.parse_args()

    runner = SimRunner(phase=args.phase)

    if args.status:
        if not runner.connect():
            return
        print(runner.agent.report())
        return

    if not runner.connect():
        return

    runner.init_strategies()

    if args.once:
        signals = runner.run_once()
        if not signals:
            print("  无交易信号")
        runner._print_status()
        print(runner.report())

    elif args.monitor:
        runner.run_loop(interval=args.interval)

    else:
        # 交互式默认: 一次检查 + 进入循环
        print("\n>>> 首次信号检查")
        runner.run_once()
        runner._print_status()
        print(f"\n>>> 进入持续监控 (每 {args.interval}s)")
        runner.run_loop(interval=args.interval)


if __name__ == "__main__":
    main()
