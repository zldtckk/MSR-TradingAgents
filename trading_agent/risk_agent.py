"""
RiskAgent — 智能风控代理

在交易信号和执行之间做最后一道审核。
结合 RiskManager 规则检查 + 上下文感知，只做决策不做执行。

集成方式（Hydra）:
    from trading_agent.risk_agent import RiskAgent
    risk_agent = RiskAgent()

    # 在 Hydra tick() 下单前:
    decision = risk_agent.pre_trade_check(coin, size, price, account)
    if not decision.approved:
        print(f"  [风控] 拒绝: {decision.reason}")
        return  # 跳过下单
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

from .risk_manager import RiskManager, RiskConfig, RiskCheck, RiskLevel
from .models import AccountSummary


@dataclass
class RiskDecision:
    approved: bool
    reason: str = ""
    level: str = ""  # "pass", "warn", "reject"


@dataclass
class DailyState:
    """日内风控状态"""
    date: str = ""
    start_equity: float = 0.0
    current_equity: float = 0.0
    daily_pnl: float = 0.0
    trade_count: int = 0
    total_volume: float = 0.0
    rejected_count: int = 0


class RiskAgent:
    """智能风控代理 — 规则 + 上下文感知"""

    def __init__(
        self,
        config: Optional[RiskConfig] = None,
        max_daily_loss_usd: float = 25.0,
        max_daily_trades: int = 50,
        max_equity_drawdown: float = 0.15,   # 15% 总回撤红线
        emergency_stop_loss: float = 0.10,    # 10% 紧急清仓
    ):
        self._rm = RiskManager(config=config)
        self._config = config or RiskConfig()
        self._max_daily_loss = max_daily_loss_usd
        self._max_daily_trades = max_daily_trades
        self._max_equity_drawdown = max_equity_drawdown
        self._emergency_stop_loss = emergency_stop_loss
        self._daily = DailyState()
        self._reject_log: list[dict] = []

    # ── 公开 API ──

    def pre_trade_check(
        self,
        coin: str,
        size: float,
        price: float,
        account: AccountSummary,
        is_reduce_only: bool = False,
    ) -> RiskDecision:
        """下单前风控审核。

        Args:
            coin: 币种
            size: 下单数量（币本位）
            price: 当前价格
            account: 账户摘要
            is_reduce_only: 是否仅减仓

        Returns:
            RiskDecision — approved=True 才能下单
        """
        notional = abs(size) * price

        # 1. 日内检查
        d = self._check_daily_limits(notional)
        if d:
            return d

        # 2. 权益红线
        d = self._check_equity_floor(account)
        if d:
            return d

        # 3. RiskManager 规则检查（通过一个虚拟 order）
        from .models import Order, OrderSide, OrderType

        side = OrderSide.BUY if size > 0 else OrderSide.SELL
        order = Order(
            coin=coin,
            side=side,
            size=abs(size),
            order_type=OrderType.MARKET,
            reduce_only=is_reduce_only,
        )
        check = self._rm.check_order(order, account, price)

        if check.level == RiskLevel.REJECT:
            self._log_reject(coin, size, price, check.message)
            return RiskDecision(approved=False, reason=check.message, level="reject")

        if check.level == RiskLevel.WARN:
            # 对于警告级别的风控，减仓操作放行，开仓操作拦截
            if is_reduce_only:
                return RiskDecision(approved=True, reason=f"[WARN放行-减仓] {check.message}", level="warn")
            self._log_reject(coin, size, price, check.message)
            return RiskDecision(approved=False, reason=f"[WARN] {check.message}", level="warn")

        # 4. 通过
        self._record_trade(notional)
        return RiskDecision(approved=True, reason="OK", level="pass")

    def check_emergency(self, account: AccountSummary, avg_entry: float, current_price: float) -> RiskDecision:
        """紧急状态检查 — 每 tick 调用。

        检测：整体亏损是否触发紧急清仓。
        """
        if account.total_usd <= 0:
            return RiskDecision(approved=False, reason="账户权益清零", level="reject")

        drawdown = (account.total_usd - self._daily.start_equity) / self._daily.start_equity
        if drawdown < -self._max_equity_drawdown:
            return RiskDecision(
                approved=False,
                reason=f"紧急: 总回撤 {drawdown:.1%} 超红线 {self._max_equity_drawdown:.1%}",
                level="reject",
            )

        if abs(drawdown) > self._emergency_stop_loss and self._daily.start_equity > 0:
            return RiskDecision(
                approved=False,
                reason=f"紧急: 单日亏损 {drawdown:.1%} 触发 {self._emergency_stop_loss:.1%} 清仓线",
                level="reject",
            )

        return RiskDecision(approved=True, reason="OK", level="pass")

    def update_equity(self, equity: float):
        """每个 tick 更新权益"""
        self._daily.current_equity = equity
        self._daily.daily_pnl = equity - self._daily.start_equity

    def reset_daily(self, equity: float):
        """每日重置"""
        today = datetime.now().strftime("%Y-%m-%d")
        self._daily = DailyState(date=today, start_equity=equity, current_equity=equity)

    def status(self) -> str:
        """一行状态"""
        d = self._daily
        return (
            f"风控: PnL=${d.daily_pnl:+.2f} | "
            f"成交{d.trade_count}笔 | "
            f"拒绝{d.rejected_count}次 | "
            f"权益${d.current_equity:.2f}"
        )

    # ── 内部检查 ──

    def _check_daily_limits(self, notional: float) -> Optional[RiskDecision]:
        d = self._daily
        if d.daily_pnl < -self._max_daily_loss:
            return RiskDecision(
                approved=False,
                reason=f"日亏损 ${abs(d.daily_pnl):.2f} 超限 ${self._max_daily_loss}",
                level="reject",
            )
        if d.trade_count >= self._max_daily_trades:
            return RiskDecision(
                approved=False,
                reason=f"日交易 {d.trade_count} 笔达上限",
                level="reject",
            )
        return None

    def _check_equity_floor(self, account: AccountSummary) -> Optional[RiskDecision]:
        if account.total_usd <= 0:
            return RiskDecision(approved=False, reason="账户无余额", level="reject")
        return None

    def _record_trade(self, notional: float):
        self._daily.trade_count += 1
        self._daily.total_volume += notional

    def _log_reject(self, coin: str, size: float, price: float, reason: str):
        self._daily.rejected_count += 1
        self._reject_log.append({
            "time": datetime.now().strftime("%H:%M:%S"),
            "coin": coin,
            "size": round(size, 6),
            "price": price,
            "reason": reason,
        })
        # 只保留最近 20 条
        if len(self._reject_log) > 20:
            self._reject_log = self._reject_log[-20:]

    # ── 报告 ──

    def report(self) -> str:
        lines = []
        lines.append("=" * 48)
        lines.append(f"  风控日报  {self._daily.date}")
        lines.append("=" * 48)
        lines.append(f"  起始权益: ${self._daily.start_equity:.2f}")
        lines.append(f"  当前权益: ${self._daily.current_equity:.2f}")
        lines.append(f"  日盈亏:   ${self._daily.daily_pnl:+.2f}")
        lines.append(f"  成交笔数: {self._daily.trade_count}")
        lines.append(f"  拒绝笔数: {self._daily.rejected_count}")
        lines.append(f"  总交易额: ${self._daily.total_volume:.0f}")

        if self._reject_log:
            lines.append(f"\n  最近拒绝 ({len(self._reject_log)} 条):")
            for r in self._reject_log[-10:]:
                lines.append(f"  · {r['time']} {r['coin']} sz={r['size']} @ ${r['price']} — {r['reason']}")

        return "\n".join(lines)
