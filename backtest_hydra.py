"""
backtest_hydra.py — 多子策略马丁格尔回测

核心逻辑（来自视频启发）：
  N 个独立子策略（头），每个运行独立马丁
  每头设硬止损上限（子策略爆仓 = 已知成本）
  每头设盈利目标（达标退出）
  期望：均值回归保证 >50% 胜率，只需 30% 存活即可保本

用法:
  python backtest_hydra.py                    # ETH 回测
  python backtest_hydra.py --coin BTC         # BTC 回测
  python backtest_hydra.py --heads 20         # 20 个头
"""
from __future__ import annotations

import sys
import math
import json
import time
import argparse
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

import numpy as np

sys.path.insert(0, str(Path.home() / "quant_trading"))

# ── 配置 ──
NUM_HEADS = 10              # 子策略数量
CAPITAL_PER_HEAD = 50.0     # 每头最大资金 ($)
INITIAL_SIZE_USD = 5.0      # 首次开仓金额 ($)
MARTINGALE_FACTOR = 2.0     # 加仓倍数
MAX_LAYERS = 4              # 最大加仓层数
PROFIT_TARGET = 0.03        # 止盈 (3%)
HARD_STOP = 0.05            # 硬止损 (5%, 仅最后一层触发)
GRID_STEP = 0.015           # 加仓间距 (1.5%)
FEE_RATE = 0.00035          # HyperLiquid taker 0.035%
LEVERAGE = 1                # 1x 杠杆

# ── 数据获取 ──


@dataclass
class Bar:
    time: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    funding_rate: float = 0.0


def fetch_bars(coin: str, limit: int = 1500) -> list[Bar]:
    """从 HyperLiquid 主网拉取 K 线 + 资金费率"""
    from trading_agent import TradingAgent
    agent = TradingAgent(is_testnet=False)
    if not agent.connect():
        print(f"连接失败")
        return []

    candles = agent._hl.get_candles(coin, "1h", limit)
    print(f"  {coin}: {len(candles)} 根 K 线")

    if not candles:
        return []

    start_time = candles[0].timestamp
    end_time = candles[-1].timestamp
    try:
        raw_funding = agent._hl.info.funding_history(coin, start_time, end_time)
        print(f"  {coin}: {len(raw_funding)} 条资金费率")
    except Exception as e:
        print(f"  资金费率获取失败: {e}")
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


# ── Hydra 头部状态机 ──


@dataclass
class HeadRecord:
    """单个 Hydra 头部"""
    id: int
    open_time: int
    close_time: int = 0
    layers: list[tuple[float, float]] = field(default_factory=list)  # [(size, price)]
    status: str = "ACTIVE"  # ACTIVE | WON | DEAD
    pnl: float = 0.0
    result: str = ""


class HydraState:
    """多子策略状态机"""

    def __init__(self, initial_capital: float = 500.0, num_heads: int = 10,
                 capital_per_head: float = 50.0, init_size_usd: float = 5.0,
                 max_layers: int = 4, martingale_factor: float = 2.0,
                 profit_target: float = 0.03, hard_stop: float = 0.05,
                 grid_step: float = 0.015):
        self.initial_capital = initial_capital
        self.equity = initial_capital
        self.free_capital = initial_capital
        self.active_heads: dict[int, HeadRecord] = {}
        self.closed_heads: list[HeadRecord] = []
        self._next_id = 0
        self.equity_curve: list[float] = [initial_capital]
        # 策略参数
        self.num_heads = num_heads
        self.capital_per_head = capital_per_head
        self.init_size_usd = init_size_usd
        self.max_layers = max_layers
        self.martingale_factor = martingale_factor
        self.profit_target = profit_target
        self.hard_stop = hard_stop
        self.grid_step = grid_step

    @property
    def num_active(self) -> int:
        return len(self.active_heads)

    @property
    def num_available_slots(self) -> int:
        used_capital = sum(
            sum(sz * px for sz, px in h.layers) for h in self.active_heads.values()
        )
        return int((self.equity - used_capital) / self.capital_per_head)

    def spawn_head(self, price: float, timestamp: int) -> bool:
        """尝试开新头"""
        if self.free_capital < self.capital_per_head:
            return False
        size = self.init_size_usd / price
        self._next_id += 1
        head = HeadRecord(
            id=self._next_id,
            open_time=timestamp,
            layers=[(size, price)],
        )
        self.active_heads[self._next_id] = head
        self.free_capital -= self.capital_per_head
        self.equity -= size * price * FEE_RATE
        return True

    def avg_entry(self, head: HeadRecord) -> float:
        """计算加权平均入场价"""
        total_sz = sum(sz for sz, _ in head.layers)
        total_cost = sum(sz * px for sz, px in head.layers)
        return total_cost / total_sz if total_sz > 0 else 0

    def total_size(self, head: HeadRecord) -> float:
        return sum(sz for sz, _ in head.layers)

    def tick(self, bar: Bar):
        """处理一根 K 线"""
        to_remove: list[int] = []

        for hid, head in list(self.active_heads.items()):
            avg_px = self.avg_entry(head)
            total_sz = self.total_size(head)
            current_layer = len(head.layers)
            last_px = head.layers[-1][1] if head.layers else bar.close
            last_sz = head.layers[-1][0] if head.layers else 0

            # 用 bar high/low 判断触发顺序
            if total_sz > 0:
                drawdown = (bar.low - avg_px) / avg_px
            else:
                drawdown = (avg_px - bar.high) / avg_px

            profit = (bar.high - avg_px) / avg_px

            # ── 止盈检查 ──
            if bar.high >= avg_px * (1 + self.profit_target):
                close_px = avg_px * (1 + self.profit_target)
                head_pnl = total_sz * (close_px - avg_px)
                head_pnl -= total_sz * close_px * FEE_RATE * 2  # 开+平手续费
                self.equity += head_pnl
                self.free_capital += self.capital_per_head + head_pnl
                head.status = "WON"
                head.pnl = head_pnl
                head.close_time = bar.time
                head.result = f"止盈 +${head_pnl:.2f}"
                to_remove.append(hid)
                continue

            # ── 硬止损检查 (只对最后一层) ──
            if current_layer >= self.max_layers and bar.low <= avg_px * (1 - self.hard_stop):
                close_px = avg_px * (1 - self.hard_stop)
                head_pnl = total_sz * (close_px - avg_px)
                head_pnl -= total_sz * close_px * FEE_RATE * 2
                self.equity += head_pnl
                self.free_capital += max(0, self.capital_per_head + head_pnl)
                head.status = "DEAD"
                head.pnl = head_pnl
                head.close_time = bar.time
                head.result = f"爆头 -${abs(head_pnl):.2f}"
                to_remove.append(hid)
                continue

            # ── 加仓检查 (未到最大层数, 价格跌破上一层的 -grid_step) ──
            if current_layer < self.max_layers and bar.low <= last_px * (1 - self.grid_step):
                new_sz = last_sz * self.martingale_factor
                new_px = last_px * (1 - self.grid_step)
                cost = new_sz * new_px

                # 检查是否超过头部资金上限
                used = sum(sz * px for sz, px in head.layers)
                if used + cost <= self.capital_per_head:
                    head.layers.append((new_sz, new_px))
                    self.equity -= new_sz * new_px * FEE_RATE
                else:
                    # 资金不够加下一层 → 强制止损
                    head_pnl = total_sz * (bar.close - avg_px)
                    head_pnl -= total_sz * bar.close * FEE_RATE * 2
                    self.equity += head_pnl
                    self.free_capital += max(0, self.capital_per_head + head_pnl)
                    head.status = "DEAD"
                    head.pnl = head_pnl
                    head.close_time = bar.time
                    head.result = f"资金不足爆头 -${abs(head_pnl):.2f}"
                    to_remove.append(hid)

        # 移除已关闭的头
        for hid in to_remove:
            closed = self.active_heads.pop(hid)
            self.closed_heads.append(closed)

        # ── 开新头（有空位时）──
        slots = self.num_available_slots
        for _ in range(min(slots, self.num_heads - self.num_active)):
            self.spawn_head(bar.close, bar.time)

        # 记录权益曲线（含浮盈）
        unrealized = 0.0
        for head in self.active_heads.values():
            avg = self.avg_entry(head)
            sz = self.total_size(head)
            unrealized += sz * (bar.close - avg) - sz * bar.close * FEE_RATE
        self.equity_curve.append(self.equity + unrealized)


# ── 指标计算 ──


def calc_metrics(
    equity_curve: list[float],
    closed_heads: list[HeadRecord],
    initial_capital: float,
) -> dict:
    """计算回测指标"""
    eq = np.array(equity_curve)
    returns = np.diff(eq) / eq[:-1]

    # 最大回撤
    peak = np.maximum.accumulate(eq)
    drawdowns = (eq - peak) / peak
    max_dd = float(np.min(drawdowns))

    # Sharpe
    ann_return = (eq[-1] / eq[0] - 1) / (len(eq) / (365 * 24))
    ann_vol = float(np.std(returns) * np.sqrt(365 * 24)) if len(returns) > 0 else 0
    sharpe = ann_return / ann_vol if ann_vol > 0 else 0

    total_return = (eq[-1] - initial_capital) / initial_capital

    won = [h for h in closed_heads if h.status == "WON"]
    dead = [h for h in closed_heads if h.status == "DEAD"]
    win_rate = len(won) / len(closed_heads) if closed_heads else 0

    avg_win = np.mean([h.pnl for h in won]) if won else 0
    avg_loss = np.mean([abs(h.pnl) for h in dead]) if dead else 0

    profit_factor = (
        sum(h.pnl for h in won) / abs(sum(h.pnl for h in dead))
        if dead and sum(h.pnl for h in dead) != 0
        else float("inf")
    )

    return {
        "initial_equity": initial_capital,
        "final_equity": round(eq[-1], 2),
        "total_return": round(total_return * 100, 2),
        "max_drawdown": round(max_dd * 100, 2),
        "sharpe": round(sharpe, 2),
        "win_rate": round(win_rate * 100, 2),
        "total_heads": len(closed_heads),
        "won_heads": len(won),
        "dead_heads": len(dead),
        "profit_factor": round(profit_factor, 2),
        "avg_win": round(avg_win, 2),
        "avg_loss": round(avg_loss, 2),
    }


# ── 主流程 ──


def main():
    parser = argparse.ArgumentParser(description="Hydra 多子策略马丁回测")
    parser.add_argument("--coin", default="ETH", help="币种 (default: ETH)")
    parser.add_argument("--heads", type=int, default=NUM_HEADS, help="子策略数量")
    parser.add_argument("--capital", type=float, default=500.0, help="初始资金")
    parser.add_argument("--head-cap", type=float, default=CAPITAL_PER_HEAD, help="每头资金上限")
    parser.add_argument("--layers", type=int, default=MAX_LAYERS, help="最大加仓层数")
    parser.add_argument("--profit", type=float, default=PROFIT_TARGET, help="止盈%")
    parser.add_argument("--stop", type=float, default=HARD_STOP, help="硬止损%")
    parser.add_argument("--step", type=float, default=GRID_STEP, help="加仓间距%")
    args = parser.parse_args()

    # 计算初始开仓金额
    head_cap = args.head_cap
    layers = args.layers
    init_size_usd = head_cap / (2 ** layers - 1) * 0.8

    print("=" * 60)
    print("  Hydra 多子策略马丁格尔 — 回测")
    print("=" * 60)
    print(f"  币种: {args.coin}")
    print(f"  子策略数: {args.heads}")
    print(f"  每头资金: ${head_cap}")
    print(f"  初始仓位: ${init_size_usd:.2f} / 头")
    print(f"  加仓层数: {layers}  倍数: {MARTINGALE_FACTOR}x")
    print(f"  止盈: {args.profit*100}%  硬止损: {args.stop*100}%")
    print(f"  加仓间距: {args.step*100}%")
    print(f"  初始资金: ${args.capital}")
    print()

    # 取数据
    print("[1/3] 拉取数据...")
    bars = fetch_bars(args.coin, limit=1500)
    if len(bars) < 100:
        print("  数据不足")
        return 1
    duration_days = (bars[-1].time - bars[0].time) / (1000 * 3600 * 24)
    print(f"  数据量: {len(bars)} 根 K 线, 跨度 {duration_days:.0f} 天")
    print(f"  价格范围: ${bars[0].close:.1f} ~ ${bars[-1].close:.1f}")

    # 跑回测
    print("\n[2/3] 运行 Hydra 策略...")
    state = HydraState(
        initial_capital=args.capital,
        num_heads=args.heads,
        capital_per_head=head_cap,
        init_size_usd=init_size_usd,
        max_layers=layers,
        martingale_factor=MARTINGALE_FACTOR,
        profit_target=args.profit,
        hard_stop=args.stop,
        grid_step=args.step,
    )

    # 初始开满
    for _ in range(args.heads):
        state.spawn_head(bars[0].close, bars[0].time)

    for i, bar in enumerate(bars[1:], 1):
        state.tick(bar)
        if i % 500 == 0:
            active = state.num_active
            won = sum(1 for h in state.closed_heads if h.status == "WON")
            dead = sum(1 for h in state.closed_heads if h.status == "DEAD")
            print(f"  [{i}/{len(bars)}] active={active} won={won} dead={dead} "
                  f"eq=${state.equity:.2f}")

    # 收尾 — 强平所有活跃头
    last_bar = bars[-1]
    for head in list(state.active_heads.values()):
        avg_px = state.avg_entry(head)
        total_sz = state.total_size(head)
        pnl = total_sz * (last_bar.close - avg_px)
        pnl -= total_sz * last_bar.close * FEE_RATE * 2
        state.equity += pnl
        head.status = "WON" if pnl > 0 else "DEAD"
        head.pnl = pnl
        head.close_time = last_bar.time
        head.result = f"收盘强平 {'+' if pnl > 0 else ''}${pnl:.2f}"
        state.closed_heads.append(head)
    state.active_heads.clear()
    state.equity_curve.append(state.equity)

    # 指标
    print("\n[3/3] 计算指标...")
    metrics = calc_metrics(state.equity_curve, state.closed_heads, args.capital)

    print("\n" + "=" * 60)
    print("  回测结果")
    print("=" * 60)
    print(f"  最终权益: ${metrics['final_equity']:.2f}")
    print(f"  总收益率: {metrics['total_return']:+.2f}%")
    print(f"  最大回撤: {metrics['max_drawdown']:.2f}%")
    print(f"  Sharpe:   {metrics['sharpe']:.2f}")
    print(f"  ---")
    print(f"  总头部数: {metrics['total_heads']}")
    print(f"  获胜: {metrics['won_heads']}  失败: {metrics['dead_heads']}")
    print(f"  胜率: {metrics['win_rate']:.1f}%")
    print(f"  盈亏比: {metrics['profit_factor']:.2f}")
    print(f"  平均盈利: ${metrics['avg_win']:.2f}")
    print(f"  平均亏损: ${metrics['avg_loss']:.2f}")
    print("=" * 60)

    # 判断可行性
    if metrics['win_rate'] >= 30 and metrics['total_return'] > -5:
        verdict = "可行 — 胜率足够覆盖尾部风险"
    elif metrics['win_rate'] >= 30:
        verdict = "边际 — 胜率达标但收益不理想，需调参"
    else:
        verdict = "不推荐 — 胜率不足以覆盖尾部风险"
    print(f"\n  判定: {verdict}")

    # 保存结果
    out_path = Path.home() / "Desktop" / f"hydra_backtest_{args.coin}.json"
    result = {
        "strategy": "Hydra",
        "coin": args.coin,
        "params": {
            "num_heads": args.heads,
            "capital_per_head": head_cap,
            "max_layers": layers,
            "martingale_factor": MARTINGALE_FACTOR,
            "profit_target": args.profit,
            "hard_stop": args.stop,
            "grid_step": args.step,
        },
        "metrics": metrics,
        "verdict": verdict,
        "timestamp": datetime.now().isoformat(),
    }
    out_path.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"  结果已保存: {out_path}")

    return 0


if __name__ == "__main__":
    exit(main())
