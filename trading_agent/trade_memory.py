"""
TradeMemory — 策略无关的交易记忆 + 复盘系统

所有执行交易的策略统一接入。记录每笔交易的完整生命周期，
支持周度/月度复盘和模式分析。

集成方式:
    from trading_agent.trade_memory import TradeMemory
    memory = TradeMemory()

    # 策略侧 — 记录
    memory.record_open(strategy, ticker, direction, size, price, layers=1)
    memory.record_layer(strategy, head_id, layer, size, price)
    memory.record_close(strategy, head_id, result, pnl, layers)

    # 复盘 — 生成报告
    report = memory.weekly_review()
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, asdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

MEMORY_DIR = Path.home() / ".tradingagents" / "memory"
TRADES_FILE = MEMORY_DIR / "trades.json"
REVIEW_DIR = MEMORY_DIR / "reviews"


@dataclass
class TradeEntry:
    """单笔交易记录"""
    strategy: str
    ticker: str
    direction: str          # "long" | "short"
    open_time: str          # ISO format
    open_price: float
    total_size: float
    total_cost: float
    layers: int             # total layers used
    layer_details: list = field(default_factory=list)  # [{"layer": 1, "size": X, "price": Y}, ...]
    close_time: str = ""    # filled on close
    close_price: float = 0.0
    result: str = ""        # "WON" | "DEAD"
    pnl: float = 0.0
    pnl_pct: float = 0.0
    holding_ticks: int = 0  # ~55s per tick
    resolved: bool = False


@dataclass
class WeeklyStats:
    week_start: str
    total_trades: int
    won: int
    dead: int
    win_rate: float
    total_pnl: float
    avg_pnl: float
    best_trade: float
    worst_trade: float
    avg_layers: float
    avg_holding_ticks: float
    by_strategy: dict = field(default_factory=dict)


class TradeMemory:
    """策略无关的交易记忆库"""

    def __init__(self, storage_dir: Path = None):
        self._dir = storage_dir or MEMORY_DIR
        self._dir.mkdir(parents=True, exist_ok=True)
        (self._dir / "reviews").mkdir(exist_ok=True)
        self._trades_file = self._dir / "trades.json"
        self._trades: list[TradeEntry] = []
        self._load()

    # ── 记录 API ──

    def record_open(
        self,
        strategy: str,
        ticker: str,
        direction: str,
        size: float,
        price: float,
        head_id: int = 0,
        layers: int = 1,
    ) -> int:
        """记录开仓。返回内部 ID 供后续更新。"""
        entry = TradeEntry(
            strategy=strategy,
            ticker=ticker,
            direction=direction,
            open_time=datetime.now().isoformat(),
            open_price=price,
            total_size=size,
            total_cost=size * price,
            layers=layers,
            layer_details=[{"layer": 1, "size": size, "price": price}],
        )
        self._trades.append(entry)
        self._save()
        return len(self._trades) - 1  # return index as ID

    def record_layer(self, trade_id: int, layer: int, size: float, price: float) -> None:
        """记录加仓层"""
        if trade_id < len(self._trades):
            t = self._trades[trade_id]
            t.layer_details.append({"layer": layer, "size": size, "price": price})
            t.total_size += size
            t.total_cost += size * price
            t.layers = layer
            self._save()

    def record_close(
        self,
        trade_id: int,
        result: str,
        pnl: float,
        close_price: float,
    ) -> None:
        """记录平仓结果"""
        if trade_id < len(self._trades):
            t = self._trades[trade_id]
            t.close_time = datetime.now().isoformat()
            t.close_price = close_price
            t.result = result
            t.pnl = round(pnl, 2)
            t.pnl_pct = round(pnl / t.total_cost * 100, 2) if t.total_cost else 0
            t.resolved = True

            # 估算持有 tick 数（每 tick ~55s）
            if t.open_time:
                try:
                    t_open = datetime.fromisoformat(t.open_time)
                    delta = (datetime.now() - t_open).total_seconds()
                    t.holding_ticks = max(1, int(delta / 55))
                except Exception:
                    pass

            self._save()

    # ── 批量（策略无关，直接接受 Hydra Head 对象）──

    def record_hydra_head(self, head) -> TradeEntry:
        """从 Hydra Head 对象直接记录一笔已完成交易"""
        avg_px = head.avg_px
        total_sz = head.total_sz
        total_cost = head.total_cost

        pnl = 0.0
        if head.result:
            # 从 "WON PnL=$X.XX" 格式提取
            try:
                pnl = float(head.result.split("$")[1])
            except (IndexError, ValueError):
                pass

        layers = head.current_layer
        entry = TradeEntry(
            strategy="hydra",
            ticker="ETH",
            direction="long",
            open_time=f"2026-05-{head.open_time}",  # approximate date
            open_price=avg_px,
            total_size=round(total_sz, 6),
            total_cost=round(total_cost, 2),
            layers=layers,
            layer_details=[
                {"layer": i + 1, "size": round(sz, 6), "price": round(px, 2)}
                for i, (sz, px) in enumerate(head.layers)
            ],
            close_time=datetime.now().isoformat(),
            result="WON" if head.status == "WON" else "DEAD",
            pnl=round(pnl, 2),
            pnl_pct=round(pnl / total_cost * 100, 2) if total_cost else 0,
            resolved=True,
        )
        self._trades.append(entry)
        self._save()
        return entry

    # ── 查询 ──

    def get_closed_trades(self, since_days: int = 7) -> list[TradeEntry]:
        """获取最近 N 天内已完成的交易"""
        cutoff = datetime.now() - timedelta(days=since_days)
        result = []
        for t in self._trades:
            if not t.resolved:
                continue
            try:
                if datetime.fromisoformat(t.close_time) > cutoff:
                    result.append(t)
            except Exception:
                pass
        return result

    def get_open_trades(self) -> list[TradeEntry]:
        """获取未完成的交易"""
        return [t for t in self._trades if not t.resolved]

    def all_trades(self) -> list[TradeEntry]:
        return list(self._trades)

    # ── 统计 ──

    def stats(self, since_days: int = 7) -> WeeklyStats:
        closed = self.get_closed_trades(since_days)
        if not closed:
            return WeeklyStats(
                week_start=datetime.now().strftime("%Y-%m-%d"),
                total_trades=0, won=0, dead=0, win_rate=0,
                total_pnl=0, avg_pnl=0, best_trade=0, worst_trade=0,
                avg_layers=0, avg_holding_ticks=0,
            )

        won = [t for t in closed if t.result == "WON"]
        dead = [t for t in closed if t.result == "DEAD"]

        # By strategy breakdown
        by_strat = {}
        for t in closed:
            s = t.strategy
            if s not in by_strat:
                by_strat[s] = {"trades": 0, "won": 0, "pnl": 0.0}
            by_strat[s]["trades"] += 1
            by_strat[s]["won"] += 1 if t.result == "WON" else 0
            by_strat[s]["pnl"] += t.pnl

        return WeeklyStats(
            week_start=(datetime.now() - timedelta(days=since_days)).strftime("%Y-%m-%d"),
            total_trades=len(closed),
            won=len(won),
            dead=len(dead),
            win_rate=round(len(won) / len(closed) * 100, 1) if closed else 0,
            total_pnl=round(sum(t.pnl for t in closed), 2),
            avg_pnl=round(sum(t.pnl for t in closed) / len(closed), 2),
            best_trade=round(max(t.pnl for t in closed), 2),
            worst_trade=round(min(t.pnl for t in closed), 2),
            avg_layers=round(sum(t.layers for t in closed) / len(closed), 1),
            avg_holding_ticks=round(sum(t.holding_ticks for t in closed) / len(closed), 0),
            by_strategy=by_strat,
        )

    # ── 复盘报告 ──

    def weekly_review(self) -> str:
        """生成周度复盘报告（纯数据，供 LLM 分析）"""
        s = self.stats(since_days=7)

        lines = []
        lines.append("=" * 60)
        lines.append(f"  交易复盘报告  |  {s.week_start} → {datetime.now().strftime('%Y-%m-%d')}")
        lines.append("=" * 60)

        lines.append(f"\n  ## 总览")
        lines.append(f"  交易笔数: {s.total_trades}")
        lines.append(f"  胜率:     {s.win_rate}% ({s.won}W / {s.dead}L)")
        lines.append(f"  总盈亏:   ${s.total_pnl:+.2f}")
        lines.append(f"  均笔盈亏: ${s.avg_pnl:+.2f}")
        lines.append(f"  最佳单笔: ${s.best_trade:+.2f}")
        lines.append(f"  最差单笔: ${s.worst_trade:+.2f}")
        lines.append(f"  平均层数: {s.avg_layers}")
        lines.append(f"  平均持有: ~{s.avg_holding_ticks:.0f} ticks")

        # 按策略
        if s.by_strategy:
            lines.append(f"\n  ## 按策略")
            for strat, data in s.by_strategy.items():
                wr = f"{data['won']/data['trades']*100:.0f}%" if data['trades'] > 0 else "—"
                lines.append(f"  {strat}: {data['trades']}笔 WR={wr} PnL=${data['pnl']:+.2f}")

        # 最近交易明细
        closed = self.get_closed_trades(since_days=7)
        if closed:
            lines.append(f"\n  ## 最近交易明细")
            for t in closed[-15:]:
                icon = "[W]" if t.result == "WON" else "[L]"
                lines.append(
                    f"  [{icon}] {t.strategy}/{t.ticker} {t.direction} "
                    f"layers={t.layers} PnL=${t.pnl:+.2f} ({t.pnl_pct:+.1f}%)"
                )

        # 分析摘要（供 LLM 进一步分析的关键问题）
        lines.append(f"\n  ## 待分析问题")
        if s.dead > 0:
            dead_trades = [t for t in closed if t.result == "DEAD"]
            avg_layers_dead = round(sum(t.layers for t in dead_trades) / len(dead_trades), 1)
            lines.append(f"  · {s.dead} 笔亏损，平均用了 {avg_layers_dead} 层")
            if avg_layers_dead >= 3:
                lines.append(f"    → 马丁打满3层仍然亏损，是否止盈目标过宽或入场时机有问题？")
            total_dead_pnl = abs(sum(t.pnl for t in dead_trades))
            lines.append(f"    → 总亏损 ${total_dead_pnl:.2f}")

        if s.won > 0:
            won_trades = [t for t in closed if t.result == "WON"]
            avg_layers_won = round(sum(t.layers for t in won_trades) / len(won_trades), 1)
            if avg_layers_won > 1.5:
                lines.append(f"  · 盈利交易平均用了 {avg_layers_won} 层，意味着大多数盈利需要加仓才实现")
            avg_holding = round(sum(t.holding_ticks for t in won_trades) / len(won_trades), 0)
            lines.append(f"  · 平均持有 {avg_holding} ticks (~{avg_holding * 55 // 60:.0f}min)")

        lines.append(f"\n{'═' * 60}")

        report = "\n".join(lines)

        # 保存到文件
        report_path = self._dir / "reviews" / f"weekly_{datetime.now().strftime('%Y%m%d')}.md"
        report_path.write_text(report, encoding="utf-8")

        return report

    # ── 持久化 ──

    def _load(self):
        if self._trades_file.exists():
            try:
                data = json.loads(self._trades_file.read_text(encoding="utf-8"))
                self._trades = [TradeEntry(**d) for d in data]
            except Exception:
                self._trades = []

    def _save(self):
        try:
            data = [asdict(t) for t in self._trades]
            self._trades_file.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception as e:
            print(f"[TradeMemory] Save error: {e}")

    def clear(self):
        self._trades = []
        self._save()
