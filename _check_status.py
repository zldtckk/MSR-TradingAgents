"""One-shot grid+trend check — runs 1 tick and exits"""
import sys, time, json
from pathlib import Path

sys.path.insert(0, str(Path.home() / "quant_trading"))
from trading_agent import TradingAgent

COIN = "ETH"
EMA_PERIOD = 20
TREND_THRESHOLD = 0.03

agent = TradingAgent(is_testnet=True)
if not agent.connect():
    print("Connect failed")
    sys.exit(1)

acct = agent.get_account()
equity = acct.total_usd if acct else 0

now = int(time.time() * 1000)
candles = agent._hl.info.candles_snapshot(COIN, "1m", now - 120*60*1000, now)
if not candles or len(candles) < EMA_PERIOD:
    print("No candle data")
    sys.exit(1)

closes = [float(c["c"]) for c in candles[-EMA_PERIOD:]]
k = 2 / (EMA_PERIOD + 1)
ema = closes[0]
for c in closes[1:]:
    ema = c * k + ema * (1 - k)

mid = float(agent.get_all_mids().get(COIN, 0))
dev = (mid - ema) / ema

mode = "TREND" if abs(dev) > TREND_THRESHOLD else "GRID"

print(f"\n=== Grid+Trend Check ===")
print(f"Account: ${equity:.2f}")
print(f"ETH mid={mid:.1f} ema={ema:.1f} dev={dev*100:+.2f}%")
print(f"Mode: {mode}")

# Count existing orders and positions
try:
    open_orders = agent._hl.info.open_orders(agent._hl.wallet.address)
    print(f"Open orders: {len(open_orders)}")
except:
    pass

for p in (agent.get_positions() or []):
    if abs(p.size) >= 0.001:
        print(f"Position: {p.coin} {p.size:.4f}@{p.entry_px}")
print("Done")
