"""
TradingAgent — 交易主管

整合 HyperLiquid 客户端 + 风控，对外提供统一的交易接口。

用法:
    agent = TradingAgent(private_key="0x...")
    agent.connect()
    agent.market_buy("BTC", 0.01)
    print(agent.report())
"""
from __future__ import annotations

import json
import time
from typing import Optional

from .clients import HyperLiquidClient
from .models import (
    AccountSummary,
    MarketData,
    Order,
    OrderResult,
    OrderSide,
    OrderType,
    Position,
    TimeInForce,
)
from .risk_manager import RiskCheck, RiskConfig, RiskLevel, RiskManager


class TradingAgent:
    """交易主管 — 统一的交易入口"""

    def __init__(
        self,
        private_key: Optional[str] = None,
        is_testnet: bool = False,
        risk_config: Optional[RiskConfig] = None,
    ):
        self._hl = HyperLiquidClient(private_key=private_key, is_testnet=is_testnet)
        self._risk = RiskManager(risk_config or RiskConfig())
        self._account: Optional[AccountSummary] = None
        self._connected = False

    # ---- 连接 ----

    def connect(self) -> bool:
        """连接并初始化"""
        self._hl.connect()
        self._connected = True  # 公开 API 始终可用

        if self._hl.is_connected():
            self._account = self._hl.get_account_summary()
            print(f"账户总值: ${self._account.total_usd:.2f}")
            print(f"持仓数: {len(self._account.positions)}")
        else:
            print("只读模式：行情查询可用，交易需要设置 HYPERLIQUID_PRIVATE_KEY")

        return True

    def is_connected(self) -> bool:
        return self._connected

    # ---- 交易执行 ----

    def market_buy(self, coin: str, size: float, slippage: float = 0.05) -> OrderResult:
        """市价买入"""
        return self._execute(Order(coin=coin, side=OrderSide.BUY, size=size, slippage=slippage))

    def market_sell(self, coin: str, size: float, slippage: float = 0.05) -> OrderResult:
        """市价卖出"""
        return self._execute(Order(coin=coin, side=OrderSide.SELL, size=size, slippage=slippage))

    def limit_buy(self, coin: str, size: float, price: float, tif: TimeInForce = TimeInForce.GTC) -> OrderResult:
        """限价买入"""
        return self._execute(
            Order(
                coin=coin,
                side=OrderSide.BUY,
                size=size,
                order_type=OrderType.LIMIT,
                limit_price=price,
                time_in_force=tif,
            )
        )

    def limit_sell(self, coin: str, size: float, price: float, tif: TimeInForce = TimeInForce.GTC) -> OrderResult:
        """限价卖出"""
        return self._execute(
            Order(
                coin=coin,
                side=OrderSide.SELL,
                size=size,
                order_type=OrderType.LIMIT,
                limit_price=price,
                time_in_force=tif,
            )
        )

    def close_position(self, coin: str, size: Optional[float] = None) -> OrderResult:
        """平仓"""
        self._refresh_account()

        if self._account:
            pos = next((p for p in self._account.positions if p.coin == coin and abs(p.size) > 0.001), None)
            if pos is None:
                return OrderResult(success=False, error=f"{coin} 无持仓")

            is_long = pos.size > 0
            close_size = abs(size or pos.size)
            return self._execute(
                Order(
                    coin=coin,
                    side=OrderSide.SELL if is_long else OrderSide.BUY,
                    size=close_size,
                    reduce_only=True,
                )
            )

        return OrderResult(success=False, error="无法获取账户信息")

    def cancel_all(self, coin: Optional[str] = None) -> list[OrderResult]:
        """取消所有订单"""
        return self._hl.cancel_all_orders(coin)

    def set_leverage(self, coin: str, leverage: int, is_cross: bool = True) -> OrderResult:
        """设置杠杆"""
        return self._hl.set_leverage(coin, leverage, is_cross)

    # ---- 账户 & 市场 ----

    def get_account(self) -> Optional[AccountSummary]:
        """获取最新账户信息"""
        self._refresh_account()
        return self._account

    def get_positions(self) -> list[Position]:
        """获取持仓"""
        self._refresh_account()
        return self._account.positions if self._account else []

    def get_market_data(self, coin: str) -> Optional[MarketData]:
        """获取行情"""
        return self._hl.get_market_data(coin)

    def get_all_mids(self) -> dict[str, str]:
        return self._hl.get_all_mids()

    def get_dex_mids(self, dex: str = "xyz") -> dict[str, str]:
        """获取 HIP-3 DEX 行情（股票/商品/指数等）"""
        return self._hl.get_dex_mids(dex)

    def list_dexes(self) -> dict:
        """列出所有 DEX 及其品种"""
        return self._hl.list_dexes()

    def get_dex_assets(self, dex: str = "xyz") -> list[dict]:
        """获取指定 DEX 的品种列表"""
        return self._hl.get_dex_assets(dex)

    # ---- 风险检查 ----

    def check_risk(self, order: Order) -> RiskCheck:
        """下单前风检查"""
        self._refresh_account()
        if not self._account:
            return RiskCheck(RiskLevel.REJECT, "无法获取账户信息")

        mid_px = 0.0
        try:
            md = self.get_market_data(order.coin)
            mid_px = md.mid_px if md else 0.0
        except Exception:
            pass

        return self._risk.check_order(order, self._account, mid_px)

    def check_positions(self) -> list[RiskCheck]:
        """检查所有持仓的止损止盈"""
        self._refresh_account()
        signals = []
        if not self._account:
            return signals

        for pos in self._account.positions:
            if abs(pos.size) < 0.001:
                continue
            try:
                md = self.get_market_data(pos.coin)
                if md is None:
                    continue
                sl = self._risk.should_stop_loss(pos, md.mid_px)
                tp = self._risk.should_take_profit(pos, md.mid_px)
                if sl:
                    signals.append(sl)
                if tp:
                    signals.append(tp)
            except Exception:
                continue

        return signals

    # ---- 报告 ----

    def report(self) -> str:
        """生成账户报告"""
        self._refresh_account()
        if not self._account:
            return "未连接 / 无法获取账户信息"

        lines = ["=" * 56, "Trading Agent 报告", "=" * 56]
        lines.append(f"地址: {self._account.address}")
        lines.append(f"账户总值: ${self._account.total_usd:.2f}")
        lines.append(f"已用保证金: ${self._account.margin_used:.2f}")
        lines.append(f"可用: ${self._account.margin_free:.2f}")
        lines.append(f"永续 PnL: ${self._account.perp_pnl:.2f}")

        positions = self._account.positions
        lines.append(f"\n持仓 ({len(positions)}):")
        if positions:
            for p in positions:
                side = "LONG" if p.size > 0 else "SHORT"
                lines.append(
                    f"  {p.coin:8s} {side:5s} {abs(p.size):>8.4f}  "
                    f"entry={p.entry_px:.2f}  liq={p.liquidation_px:.2f}  "
                    f"UPnL={p.unrealized_pnl:+.2f}"
                )
        else:
            lines.append("  (空)")

        recent = self._risk.get_recent_trades(60)
        if recent:
            lines.append(f"\n近 1h 交易 ({len(recent)}):")
            for t in recent[-5:]:
                lines.append(f"  {t.coin} {t.side.value.upper()} {t.size:.4f} @ {t.price:.2f}")

        lines.append(f"\n风控: 最大杠杆 {self._risk.config.max_total_leverage}x, "
                      f"单币最大 ${self._risk.config.max_position_size_usd:.0f}")

        return "\n".join(lines)

    # ---- 内部 ----

    def _execute(self, order: Order) -> OrderResult:
        if not self._connected:
            return OrderResult(success=False, error="未连接，请先调用 connect()")

        # 风控检查（市价单才检查）
        if order.order_type == OrderType.MARKET and not order.reduce_only:
            risk = self.check_risk(order)
            if risk.level == RiskLevel.REJECT:
                return OrderResult(success=False, error=f"风控拒绝: {risk.message}")

        # 执行
        pre_positions = {}
        if not order.reduce_only:
            self._refresh_account()
            if self._account:
                for p in self._account.positions:
                    pre_positions[p.coin] = p.size

        if order.order_type == OrderType.LIMIT:
            result = self._hl.limit_order(order)
        else:
            result = self._hl.market_order(order)

        # 记录 & 交易所核实（仅市价单需要核实持仓，限价单 resting 即成功）
        if result.success and order.order_type == OrderType.MARKET:
            time.sleep(0.5)
            self._refresh_account()
            actual_pos = None
            if self._account:
                for p in self._account.positions:
                    if p.coin == order.coin and abs(p.size) >= 0.001:
                        actual_pos = p
                        break

            if order.reduce_only:
                prev = pre_positions.get(order.coin, 0)
                curr = actual_pos.size if actual_pos else 0
                if abs(curr) >= abs(prev) and prev != 0:
                    print(f"[verify] 平仓未生效: prev={prev:.4f} curr={curr:.4f}")
                    result = OrderResult(success=False, error="平仓未生效，仓位未变化", response=result.response)
            elif actual_pos is None:
                print(f"[verify] 开仓失败: {order.coin} 交易所无持仓")
                result = OrderResult(success=False, error="交易所未检测到新持仓", response=result.response)

        if result.success:
            mid = 0.0
            try:
                md = self.get_market_data(order.coin)
                mid = md.mid_px if md else 0.0
            except Exception:
                pass
            self._risk.record_trade(order.coin, order.side, order.size, mid)

        return result

    def _refresh_account(self):
        """刷新账户缓存"""
        if not self._connected:
            return
        try:
            self._account = self._hl.get_account_summary()
        except Exception:
            pass
