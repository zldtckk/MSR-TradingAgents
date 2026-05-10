"""
资金费率套利策略 — 自动执行版

每小时检查一次，有信号自动交易。
被 CronCreate 定时调用。

用法:
  python funding_auto.py          # 单次检查+自动交易
  python funding_auto.py --no-trade  # 只检查不下单
"""
from __future__ import annotations

import sys, time, math, json
from pathlib import Path
from datetime import datetime

sys.path.insert(0, str(Path.home() / "quant_trading"))
from trading_agent import TradingAgent

# ── 配置 ──
COINS = ["BTC", "ETH", "SOL"]
Z_ENTRY = 1.5       # 入场 z-score 阈值
Z_EXIT = 0.6        # 平仓 z-score 阈值
POS_PCT = 0.15      # 单笔仓位 15%
LEVERAGE = 3
STOP_LOSS = 0.03    # 3% 止损


def get_current_rate(agent, coin: str) -> float:
    """从历史 API 获取最新费率（get_market_data 的 funding_rate=0）"""
    now = int(time.time() * 1000)
    history = agent._hl.info.funding_history(coin, now - 3600 * 1000, now)
    if history:
        return float(history[-1]["fundingRate"])
    return 0.0


def get_rates(agent, coin: str, hours: int = 48):
    now = int(time.time() * 1000)
    return [float(h["fundingRate"]) for h in agent._hl.info.funding_history(coin, now - hours * 3600 * 1000, now)]


def calc_zscore(rates):
    if len(rates) < 8:
        return 0.0
    recent = rates[-8:]
    mu = sum(recent) / len(recent)
    var = sum((r - mu) ** 2 for r in recent) / len(recent)
    std = math.sqrt(var) if var > 0 else 1e-10
    return (recent[-1] - mu) / std


def calc_ema_slope(rates, period=20):
    if len(rates) < period:
        return 0.0
    k = 2 / (period + 1)
    ema = rates[-period]
    for r in rates[-(period - 1):]:
        ema = r * k + ema * (1 - k)
    return ema - (sum(rates[-period:]) / period)


def should_stop(agent, coin, pos_size, entry_px):
    try:
        md = agent.get_market_data(coin)
        if not md:
            return False
        if pos_size > 0:
            return (md.mid_px - entry_px) / entry_px < -STOP_LOSS
        else:
            return (entry_px - md.mid_px) / entry_px < -STOP_LOSS
    except:
        return False


def main():
    no_trade = "--no-trade" in sys.argv

    agent = TradingAgent(is_testnet=True)
    if not agent.connect():
        print("连接失败")
        return 1

    acct = agent.get_account()
    equity = acct.total_usd if acct else 0
    print(f"\n===== {datetime.now().strftime('%Y-%m-%d %H:%M')} =====")
    print(f"账户: ${equity:.2f}")

    # 一次性获取所有中间价，减少 API 调用
    all_mids = agent.get_all_mids()

    positions = {}
    for p in (agent.get_positions() or []):
        if abs(p.size) >= 0.001:
            positions[p.coin] = p

    trades = []

    for coin in COINS:
        rate = get_current_rate(agent, coin)
        rates = get_rates(agent, coin)
        z = calc_zscore(rates)
        ema = calc_ema_slope(rates)
        pos = positions.get(coin)
        mid_price = float(all_mids.get(coin, 0))

        print(f"\n[{coin}] 费率={rate*100:.4f}%  z={z:.2f}  ema_slope={ema:.6f}")

        # ── 有持仓 ──
        if pos:
            entry = pos.entry_px or 0
            if pos.size > 0:
                unrealized = (mid_price - entry) / entry * 100 if entry else 0
            else:
                unrealized = (entry - mid_price) / entry * 100 if entry else 0

            # 检查止损（直接用 mid_price，省一次 API）
            if entry and mid_price:
                if pos.size > 0:
                    loss_hit = (mid_price - entry) / entry < -STOP_LOSS
                else:
                    loss_hit = (entry - mid_price) / entry < -STOP_LOSS
            else:
                loss_hit = False

            if loss_hit:
                print(f"  止损触发 ({unrealized:+.2f}%)")
                if not no_trade:
                    r = agent.close_position(coin)
                    trades.append(f"{coin}: 止损 {'OK' if r.success else 'FAIL'}")
                continue

            # 费率回归平仓
            if abs(z) < Z_EXIT:
                print(f"  费率回归 z={z:.2f} → 平仓 (浮盈{unrealized:+.2f}%)")
                if not no_trade:
                    r = agent.close_position(coin)
                    trades.append(f"{coin}: 费率回归平仓 {'OK' if r.success else 'FAIL'}")
                continue

            print(f"  持有中 (浮盈{unrealized:+.2f}%)")
            continue

        # ── 无持仓: 检查入场信号 ──
        signal = None
        if z > Z_ENTRY and ema > 0:
            signal = ("short", f"费率过热 z={z:.2f}")
        elif z < -Z_ENTRY and ema < 0:
            signal = ("long", f"费率过冷 z={z:.2f}")

        if not signal:
            print("  无信号")
            continue

        side, reason = signal
        sz_dec = agent._hl.get_sz_decimals(coin)
        size = round(equity * POS_PCT / mid_price, sz_dec) if mid_price > 0 else 0
        if size <= 0:
            continue

        print(f"  >> 开{side} {size} {coin} @ ${mid_price:.2f}  ({reason})")

        if no_trade:
            continue

        if side == "long":
            r = agent.market_buy(coin, size)
        else:
            r = agent.market_sell(coin, size)

        if r.success:
            try:
                agent.set_leverage(coin, LEVERAGE)
            except:
                pass
            trades.append(f"{coin}: 开{side} {size}")
            print("  开仓成功")
        else:
            trades.append(f"{coin}: 开仓失败 {r.error}")
            print(f"  开仓失败: {r.error}")

        # 下单后稍等，避免连续请求触发限流
        time.sleep(1.0)

    if trades:
        print(f"\n── 交易摘要 ──")
        for t in trades:
            print(f"  {t}")

    return 0


if __name__ == "__main__":
    exit(main())
