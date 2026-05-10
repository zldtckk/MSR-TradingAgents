"""
Testnet Live Trading Runner — runs funding rate arbitrage via TradingAgent.

Uses the same strategy as funding_auto.py but loops continuously
(checks every 60s) instead of running once.

Usage:
  python testnet_runner.py              # run continuously
  python testnet_runner.py --no-trade   # monitoring only
  python testnet_runner.py --once       # single check then exit
"""
from __future__ import annotations

import sys, time, math, json
from pathlib import Path
from datetime import datetime

sys.path.insert(0, str(Path.home() / "quant_trading"))
from trading_agent import TradingAgent

# ── Config ──
COINS = ["BTC", "ETH", "SOL"]
Z_ENTRY = 1.5
Z_EXIT = 0.6
POS_PCT = 0.15       # 15% of equity per position
LEVERAGE = 3
STOP_LOSS = 0.03     # 3%
CHECK_INTERVAL = 60  # seconds between checks
TRADE_LOG = Path.home() / "Desktop" / "testnet_trades.jsonl"


def get_current_rate(agent, coin: str) -> float:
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


def log_trade(entry: dict):
    TRADE_LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(TRADE_LOG, "a") as f:
        f.write(json.dumps(entry, default=str) + "\n")


def main():
    no_trade = "--no-trade" in sys.argv
    once = "--once" in sys.argv

    agent = TradingAgent(is_testnet=True)
    if not agent.connect():
        print("Connection failed")
        return 1

    check_count = 0
    print(f"\n{'='*60}")
    print(f"  TESTNET LIVE RUNNER — {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    print(f"  Mode: {'MONITOR ONLY' if no_trade else 'LIVE TRADING'}")
    print(f"{'='*60}")

    while True:
        check_count += 1
        try:
            acct = agent.get_account()
            equity = acct.total_usd if acct else 0
            now_str = datetime.now().strftime('%H:%M:%S')
            print(f"\n[{now_str}] Check #{check_count} | Equity: ${equity:.2f}")

            # Get current positions
            positions = {}
            for p in (agent.get_positions() or []):
                if abs(p.size) >= 0.001:
                    positions[p.coin] = p

            trades_this_round = []

            for coin in COINS:
                rate = get_current_rate(agent, coin)
                rates = get_rates(agent, coin)
                z = calc_zscore(rates)
                ema = calc_ema_slope(rates)
                pos = positions.get(coin)

                rate_pct = rate * 100
                print(f"  [{coin}] rate={rate_pct:.4f}% z={z:.2f} ema={ema:.6f}", end="")

                # ── Has position ──
                if pos:
                    entry = pos.entry_px or 0
                    md = agent.get_market_data(coin)
                    if md:
                        if pos.size > 0:
                            unrealized = (md.mid_px - entry) / entry * 100 if entry else 0
                        else:
                            unrealized = (entry - md.mid_px) / entry * 100 if entry else 0
                    else:
                        unrealized = 0.0

                    # Stop loss
                    if entry and (
                        (pos.size > 0 and (md and (md.mid_px - entry) / entry < -STOP_LOSS)) or
                        (pos.size < 0 and (md and (entry - md.mid_px) / entry < -STOP_LOSS))
                    ):
                        print(f" STOP ({unrealized:+.2f}%)")
                        if not no_trade:
                            r = agent.close_position(coin)
                            log_trade({"time": now_str, "coin": coin, "action": "stop_loss",
                                       "pnl_pct": round(unrealized, 2), "success": r.success})
                        continue

                    # Z-score reversion exit
                    if abs(z) < Z_EXIT:
                        print(f" EXIT z={z:.2f} ({unrealized:+.2f}%)")
                        if not no_trade:
                            r = agent.close_position(coin)
                            log_trade({"time": now_str, "coin": coin, "action": "zscore_exit",
                                       "z": round(z, 2), "pnl_pct": round(unrealized, 2), "success": r.success})
                        continue

                    print(f" HOLD ({unrealized:+.2f}%)")
                    continue

                # ── No position: check entry signal ──
                signal = None
                if z > Z_ENTRY and ema > 0:
                    signal = ("short", f"rate hot z={z:.2f}")
                elif z < -Z_ENTRY and ema < 0:
                    signal = ("long", f"rate cold z={z:.2f}")

                if not signal:
                    print(" no signal")
                    continue

                side, reason = signal
                price = float(agent.get_all_mids().get(coin, 0))
                size = round(equity * POS_PCT / price, 4) if price > 0 else 0
                if size <= 0:
                    print(" size=0")
                    continue

                min_size = 10.0 / price if price > 0 else 0.01  # $10 minimum order
                size = max(size, round(min_size, 4))

                print(f" >> OPEN {side} {size} {coin} @ ${price:.2f} ({reason})")

                if not no_trade:
                    if side == "long":
                        r = agent.market_buy(coin, size)
                    else:
                        r = agent.market_sell(coin, size)

                    if r.success:
                        log_trade({"time": now_str, "coin": coin, "action": f"open_{side}",
                                   "size": size, "price": price, "reason": reason})
                        print("   filled")
                    else:
                        print(f"   FAILED: {r.error}")

            # Summary
            if trades_this_round:
                print(f"  Trades: {', '.join(trades_this_round)}")

            if once:
                break

            time.sleep(CHECK_INTERVAL)

        except KeyboardInterrupt:
            print("\nShutdown requested")
            break
        except Exception as e:
            print(f"\n  ERROR: {e}")
            time.sleep(CHECK_INTERVAL)

    # Final summary
    print(f"\n{'='*60}")
    print(f"  RUNNER STOPPED — {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    total_trades = 0
    if TRADE_LOG.exists():
        with open(TRADE_LOG) as f:
            total_trades = sum(1 for _ in f)
    print(f"  Total trades logged: {total_trades}")
    print(f"  Log: {TRADE_LOG}")
    print(f"{'='*60}")

    return 0


if __name__ == "__main__":
    exit(main())
