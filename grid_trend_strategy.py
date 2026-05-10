"""
Grid + Trend 双模式交易策略 — Testnet Live

逻辑:
  1. 价格在 EMA20 ± 3% → 震荡网格, 每0.5%挂单, 低买高卖
  2. 价格突破 EMA20 ± 3% → 趋势模式, 关网格, 顺势开仓
  3. 价格回归 EMA20 → 平趋势仓, 重新开网格

用法:
  python grid_trend_strategy.py            # 跑起来 (grid 每 tick 刷新挂单)
  python grid_trend_strategy.py --no-trade # 只监控不下单
"""
from __future__ import annotations

import os, sys, time, math, json, atexit
from pathlib import Path
from datetime import datetime

sys.path.insert(0, str(Path.home() / "quant_trading"))
from trading_agent import TradingAgent

# PID 锁 — 防止多开
LOCK_FILE = Path.home() / "quant_trading" / ".grid_trend.lock"
if LOCK_FILE.exists():
    old_pid = LOCK_FILE.read_text().strip()
    print(f"[lock] Found existing PID {old_pid}, exiting to prevent duplicate")
    sys.exit(0)
LOCK_FILE.write_text(str(os.getpid()))
atexit.register(lambda: LOCK_FILE.unlink(missing_ok=True))

COIN = "ETH"
GRID_PCT = 0.005
GRID_LAYERS = 6
EMA_PERIOD = 20
TREND_THRESHOLD = 0.03
TREND_POS_PCT = 0.15
CHECK_INTERVAL = 55
STOP_LOSS = 0.05
MAX_TICKS = 999999     # 限制运行 tick 数, --once 等效于 1
TRADE_LOG = Path.home() / "Desktop" / "grid_trend_trades.jsonl"


# ── 配额跟踪（测试网限流：累积请求 ≤ 2×累积交易量）──
_quota = {"requests": 0, "volume": 0.0, "skipped": 0}


def _record_api_call(n: int = 1):
    _quota["requests"] += n


def _record_volume(usd: float):
    _quota["volume"] += usd


def _quota_ok() -> bool:
    """请求数未超过 2× 交易量 + 安全缓冲"""
    return _quota["requests"] <= 2 * _quota["volume"] + 200


def log_trade(entry: dict):
    entry["time"] = datetime.now().strftime("%H:%M:%S")
    TRADE_LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(TRADE_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, default=str) + "\n")


def get_ema(agent, coin: str) -> float | None:
    now = int(time.time() * 1000)
    candles = agent._hl.info.candles_snapshot(coin, "1m", now - 120 * 60 * 1000, now)
    if not candles or len(candles) < EMA_PERIOD:
        return None
    closes = [float(c["c"]) for c in candles[-EMA_PERIOD:]]
    k = 2 / (EMA_PERIOD + 1)
    ema = closes[0]
    for c in closes[1:]:
        ema = c * k + ema * (1 - k)
    return ema


UNIFIED_STOP_LOSS = 0.03  # 统一止损线 3%（资金费率策略 + Grid Trend 共用）


def check_all_stop_losses(agent, mids: dict) -> list[str]:
    """统一止损：检查全部持仓，任一持仓亏损超过 3% 即平仓。"""
    closed = []
    for p in (agent.get_positions() or []):
        if abs(p.size) < 0.001:
            continue
        coin = p.coin
        mid_s = mids.get(coin)
        if not mid_s or not p.entry_px:
            continue
        mid = float(mid_s)
        entry = p.entry_px
        if p.size > 0:
            pnl_pct = (mid - entry) / entry
        else:
            pnl_pct = (entry - mid) / entry
        if pnl_pct < -UNIFIED_STOP_LOSS:
            r = agent.close_position(coin)
            if r.success:
                _record_volume(abs(p.size) * mid)
                log_trade({"action": "unified_stop_loss", "coin": coin,
                           "entry": entry, "exit": mid, "loss_pct": round(pnl_pct * 100, 2)})
                closed.append(f"{coin} STOP {pnl_pct*100:+.2f}%")
            else:
                closed.append(f"{coin} STOP_FAIL {r.error}")
    return closed


def get_pos(agent, coin: str):
    """Get current position for coin, or None."""
    for p in (agent.get_positions() or []):
        if p.coin == coin and abs(p.size) >= 0.001:
            return p
    return None


def place_grid(agent, coin: str, mid: float):
    """Place grid orders around mid price."""
    agent.cancel_all(coin)
    count = 0
    for i in range(1, GRID_LAYERS + 1):
        buy_px = round(mid * (1 - i * GRID_PCT), 1)
        sell_px = round(mid * (1 + i * GRID_PCT), 1)
        size = round(0.05, 4)  # ~$120 per order at current prices

        rb = agent.limit_buy(coin, size, buy_px)
        if rb.success:
            count += 1
        rs = agent.limit_sell(coin, size, sell_px)
        if rs.success:
            count += 1
    return count


def main():
    no_trade = "--no-trade" in sys.argv
    if "--once" in sys.argv:
        global MAX_TICKS
        MAX_TICKS = 1

    agent = TradingAgent(is_testnet=True)
    if not agent.connect():
        print("连接失败")
        return 1

    print(f"\n{'='*60}")
    print(f"  Grid+Trend Strategy — Testnet LIVE")
    print(f"  Time: {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    print(f"  Mode: {'MONITOR ONLY' if no_trade else 'LIVE'}")
    print(f"  Coin: {COIN} | EMA{EMA_PERIOD} ± {TREND_THRESHOLD*100}%")
    print(f"  Grid: {GRID_LAYERS}x{GRID_PCT*100}% per side")
    print(f"{'='*60}")

    mode = "grid"
    trend_side = None
    tick_count = 0

    if not no_trade:
        try:
            print("  [init] 获取行情...", flush=True)
            mid = float(agent.get_all_mids().get(COIN, 0))
            print(f"  [init] ETH mid={mid}", flush=True)
            if mid:
                count = place_grid(agent, COIN, mid)
                print(f"  初始网格: {count} 个挂单 @ ${mid:.1f}")
                log_trade({"action": "start", "coin": COIN, "mode": "grid", "mid": mid, "orders": count})
        except Exception as init_err:
            print(f"  [ERR] 初始挂单失败: {init_err}")

    try:
        while tick_count < MAX_TICKS:
            try:
                tick_count += 1
                now = datetime.now().strftime('%H:%M:%S')

                # 配额检查：超限则跳过这轮查询
                if not _quota_ok():
                    _quota["skipped"] += 1
                    print(f"  [{now}] T{tick_count} SKIP (quota: req={_quota['requests']} vol=${_quota['volume']:.0f})")
                    time.sleep(CHECK_INTERVAL)
                    continue

                _record_api_call(3)  # account + mids + candles
                acct = agent.get_account()
                equity = acct.total_usd if acct else 0
                mids = agent.get_all_mids()
                mid = float(mids.get(COIN, 0))
                ema = get_ema(agent, COIN)

                line = f"  [{now}] T{tick_count} {COIN} ${mid:.1f} eq=${equity:.2f}"

                if not ema or not mid:
                    print(f"{line} | waiting for data...")
                    time.sleep(CHECK_INTERVAL)
                    continue

                # ── 统一止损检查（全部持仓，3%）──
                stops = check_all_stop_losses(agent, mids)
                if stops:
                    line += " | " + " ".join(stops)

                deviation = (mid - ema) / ema
                line += f" dev={deviation*100:+.2f}% mode={mode}"

                # ── Mode switch check ──
                if mode == "grid" and abs(deviation) > TREND_THRESHOLD:
                    # Switch to trend
                    side = "long" if deviation > 0 else "short"
                    if not no_trade:
                        agent.cancel_all(COIN)
                        acct2 = agent.get_account()
                        eq2 = acct2.total_usd if acct2 else 0
                        size = round(eq2 * TREND_POS_PCT / mid, 4) if mid > 0 else 0.01
                        size = max(size, 0.005)
                        r = agent.market_buy(COIN, size) if side == "long" else agent.market_sell(COIN, size)
                        if r.success:
                            mode = "trend"
                            trend_side = side
                            _record_volume(size * mid)
                            log_trade({"action": f"trend_open_{side}", "coin": COIN, "size": size,
                                       "price": mid, "deviation_pct": round(deviation * 100, 2)})
                            line += f" >> TREND {side} {size} @ ${mid}"
                        else:
                            line += f" >> trend_open FAILED: {r.error}"
                    else:
                        mode = "trend"
                        trend_side = side
                        line += f" >> TREND {side} (no-trade)"

                elif mode == "trend" and abs(deviation) < TREND_THRESHOLD * 0.5:
                    # Switch back to grid
                    if not no_trade:
                        pos = get_pos(agent, COIN)
                        if pos:
                            r = agent.close_position(COIN)
                            if r.success:
                                _record_volume(abs(pos.size) * mid)
                                log_trade({"action": "trend_close", "coin": COIN,
                                           "entry": pos.entry_px, "exit": mid})
                                line += f" trend_close @ ${mid}"
                            else:
                                line += f" close FAILED"
                        # Re-place grid
                        count = place_grid(agent, COIN, mid)
                        mode = "grid"
                        trend_side = None
                        line += f" >> GRID {count} orders"
                    else:
                        mode = "grid"
                        trend_side = None
                        line += f" >> GRID (no-trade)"

                # ── Trend mode: check stop loss ──
                elif mode == "trend":
                    pos = get_pos(agent, COIN)
                    if pos and pos.entry_px:
                        entry = pos.entry_px
                        change = (mid - entry) / entry if trend_side == "long" else (entry - mid) / entry
                        line += f" pos={trend_side} {abs(pos.size):.4f}@${entry} pnl={change*100:+.2f}%"
                        if change < -STOP_LOSS:
                            if not no_trade:
                                r = agent.close_position(COIN)
                                if r.success:
                                    _record_volume(abs(pos.size) * mid)
                                    log_trade({"action": "stop_loss", "coin": COIN,
                                               "entry": entry, "exit": mid, "loss_pct": round(change * 100, 2)})
                                    count = place_grid(agent, COIN, mid)
                                    mode = "grid"
                                    trend_side = None
                                    line += f" STOP_LOSS → GRID {count} orders"
                                else:
                                    line += f" stop_loss FAILED"
                            else:
                                mode = "grid"
                                trend_side = None
                                line += f" STOP_LOSS → GRID (no-trade)"
                    else:
                        line += " pos=none"

                # ── Grid mode: refresh orders ──
                elif mode == "grid" and not no_trade:
                    count = place_grid(agent, COIN, mid)
                    line += f" grid={count}"

            except Exception as tick_err:
                line = f"  [{now}] T{tick_count} ERR: {tick_err}"
                print(f"[ERR] tick {tick_count}: {tick_err}", flush=True)

            print(line)
            time.sleep(CHECK_INTERVAL)

    except KeyboardInterrupt:
        print(f"\n\n停止中...")
        if not no_trade:
            if mode == "trend":
                r = agent.close_position(COIN)
                print(f"  平趋势仓: {'OK' if r.success else 'FAIL'}")
            agent.cancel_all(COIN)
            print(f"  撤单完成")

    print(f"\n{'='*60}")
    print(f"  Stopped — {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    print(f"  Ticks: {tick_count} | Skipped: {_quota['skipped']}")
    print(f"  API reqs: {_quota['requests']} | Vol: ${_quota['volume']:.2f}")
    total = 0
    if TRADE_LOG.exists():
        with open(TRADE_LOG, encoding="utf-8") as f:
            total = sum(1 for _ in f)
    print(f"  Trades logged: {total}")
    print(f"  Log: {TRADE_LOG}")
    print(f"{'='*60}")
    return 0


if __name__ == "__main__":
    exit(main())
