"""
hydra_live.py — 多子策略马丁格尔实盘 (Testnet)

核心逻辑:
  N 个独立子策略（头），每个运行独立马丁
  本地追踪每个头的加仓层级 → 计算聚合目标仓位 → 下单补差额
  每头设 3% 止盈 + 5% 硬止损
  胜率只需 30% 即可保本

用法:
  python hydra_live.py                 # 启动实盘
  python hydra_live.py --no-trade      # 只监控不下单
  python hydra_live.py --heads 15      # 15 个头
"""
from __future__ import annotations

import os, sys, time, math, json, atexit
from pathlib import Path
from datetime import datetime
from dataclasses import dataclass, field

sys.path.insert(0, str(Path.home() / "quant_trading"))
from trading_agent import TradingAgent
from trading_agent.trade_memory import TradeMemory

# ── PID 锁 ──
LOCK_FILE = Path.home() / "quant_trading" / ".hydra.lock"
if LOCK_FILE.exists():
    old_pid = LOCK_FILE.read_text().strip()
    print(f"[lock] Hydra already running (PID={old_pid}), exiting")
    sys.exit(0)
LOCK_FILE.write_text(str(os.getpid()))
atexit.register(lambda: LOCK_FILE.unlink(missing_ok=True))

# ── 配置 ──
COIN = "ETH"
CHECK_INTERVAL = 55       # tick 间隔（秒）
MAX_TICKS = 999999

# ── 策略参数（可通过命令行覆盖）──
NUM_HEADS = 5
CAPITAL_PER_HEAD = 80.0   # $80 / 头
MAX_LAYERS = 3            # 最大加仓层数 (init=$11.43 > $10 min)
MARTINGALE_FACTOR = 2.0   # 加仓倍数
PROFIT_TARGET = 0.03      # 止盈 3%
HARD_STOP = 0.05          # 硬止损 5%（最后一层）
GRID_STEP = 0.015         # 加仓间距 1.5%

# ── 配额跟踪 ──
_quota = {"requests": 0, "volume": 0.0, "skipped": 0}

def _record_api(n=1):
    _quota["requests"] += n

def _record_vol(usd):
    _quota["volume"] += usd

def _quota_ok():
    return _quota["requests"] <= 2 * _quota["volume"] + 200


@dataclass
class Head:
    """单个 Hydra 头部"""
    hid: int
    open_time: str
    layers: list[tuple[float, float]] = field(default_factory=list)  # [(size_coin, entry_px)]
    status: str = "ACTIVE"
    result: str = ""
    trade_id: int = -1  # TradeMemory ID for replay & review

    @property
    def total_sz(self) -> float:
        return sum(sz for sz, _ in self.layers)

    @property
    def avg_px(self) -> float:
        total_sz = self.total_sz
        return sum(sz * px for sz, px in self.layers) / total_sz if total_sz > 0 else 0

    @property
    def total_cost(self) -> float:
        return sum(sz * px for sz, px in self.layers)

    @property
    def current_layer(self) -> int:
        return len(self.layers)


class HydraLive:
    """Hydra 实盘状态机"""

    def __init__(self, agent: TradingAgent, heads: int = NUM_HEADS,
                 head_cap: float = CAPITAL_PER_HEAD, max_layers: int = MAX_LAYERS):
        self.agent = agent
        self.heads_cfg = heads
        self.head_cap = head_cap
        self.max_layers = max_layers
        self.active: dict[int, Head] = {}
        self.history: list[Head] = []
        self._next_id = 0
        self.memory = TradeMemory()

        # 计算初始仓位
        # 让总马丁序列之和 = head_cap（近似）
        # layer sizes: init * (1 + m + m^2 + ... + m^(n-1)) = head_cap
        factor_sum = sum(MARTINGALE_FACTOR ** i for i in range(max_layers))
        self.init_sz_usd = head_cap / factor_sum  # 首次仓位金额
        print(f"  初始仓位: ${self.init_sz_usd:.2f} / 头")

    # ── 头部管理 ──

    def spawn(self, price: float) -> Head | None:
        """开新头"""
        if len(self.active) >= self.heads_cfg:
            return None
        sz = self.init_sz_usd / price
        self._next_id += 1
        h = Head(
            hid=self._next_id,
            open_time=datetime.now().strftime("%H:%M:%S"),
            layers=[(sz, price)],
        )
        # TradeMemory: record open
        h.trade_id = self.memory.record_open(
            "hydra", COIN, "long", sz, price, head_id=self._next_id, layers=1,
        )
        self.active[self._next_id] = h
        return h

    def add_layer(self, h: Head, price: float):
        """马丁加仓"""
        last_sz = h.layers[-1][0]
        new_sz = last_sz * MARTINGALE_FACTOR
        h.layers.append((new_sz, price))
        # TradeMemory: record layer
        if h.trade_id >= 0:
            self.memory.record_layer(h.trade_id, h.current_layer, new_sz, price)

    def close_head(self, h: Head, status: str, pnl: float):
        """关闭头部"""
        h.status = status
        h.result = f"{status} PnL=${pnl:.2f}"
        # TradeMemory: record close
        if h.trade_id >= 0:
            close_price = h.avg_px * (1 + PROFIT_TARGET) if status == "WON" else h.avg_px * (1 - HARD_STOP)
            self.memory.record_close(h.trade_id, status, pnl, close_price)
        self.history.append(h)
        del self.active[h.hid]

    # ── 聚合目标仓位 ──

    def target_position(self) -> float:
        """计算所有活跃头的聚合目标仓位（ETH 数量）"""
        return sum(h.total_sz for h in self.active.values())

    def avg_entry(self) -> float:
        """所有活跃头的加权平均入场价"""
        total_sz = self.target_position()
        if total_sz <= 0:
            return 0
        return sum(h.total_cost for h in self.active.values()) / total_sz

    # ── 主 tick ──

    def tick(self, price: float) -> list[str]:
        """处理一个 tick，返回事件列表"""
        events = []

        # 检查每个活跃头
        for hid in list(self.active.keys()):
            h = self.active[hid]
            avg = h.avg_px
            sz = h.total_sz
            last_px = h.layers[-1][1]
            last_sz = h.layers[-1][0]

            # ── 止盈 ──
            if price >= avg * (1 + PROFIT_TARGET):
                pnl = sz * (price - avg)
                self.close_head(h, "WON", pnl)
                events.append(f"HEAD#{hid} WIN +${pnl:.2f}")
                continue

            # ── 硬止损（最后一层触发）──
            if h.current_layer >= self.max_layers and price <= avg * (1 - HARD_STOP):
                pnl = sz * (price - avg)
                self.close_head(h, "DEAD", pnl)
                events.append(f"HEAD#{hid} DEAD -${abs(pnl):.2f}")
                continue

            # ── 加仓 ──
            if h.current_layer < self.max_layers and price <= last_px * (1 - GRID_STEP):
                # 检查资金
                new_sz = last_sz * MARTINGALE_FACTOR
                total_after = h.total_cost + new_sz * price
                if total_after <= self.head_cap:
                    self.add_layer(h, price)
                    events.append(f"HEAD#{hid} LAYER{h.current_layer} +{new_sz:.4f} {COIN}")
                else:
                    # 不够加仓 → 爆头
                    pnl = sz * (price - avg)
                    self.close_head(h, "DEAD", pnl)
                    events.append(f"HEAD#{hid} DEAD(nofund) -${abs(pnl):.2f}")

        # ── 开新头 ──
        while len(self.active) < self.heads_cfg:
            h = self.spawn(price)
            if h:
                events.append(f"SPAWN #{h.hid} {h.layers[0][0]:.4f} {COIN}")

        return events

    def stats(self, price: float) -> str:
        """一行状态摘要"""
        active_n = len(self.active)
        won_n = sum(1 for h in self.history if h.status == "WON")
        dead_n = sum(1 for h in self.history if h.status == "DEAD")
        total = won_n + dead_n
        wr = f"{won_n/total*100:.0f}%" if total > 0 else "—"
        target = self.target_position()
        avg = self.avg_entry()
        upnl = target * (price - avg) if target > 0 else 0
        return (f"heads: {active_n}act/{won_n}won/{dead_n}dead({wr}) "
                f"target={target:.4f}{COIN} avg=${avg:.1f} upnl=${upnl:+.2f}")


# ── 主流程 ──

def main():
    no_trade = "--no-trade" in sys.argv
    arg_heads = next((int(a.split("=")[1]) for a in sys.argv if a.startswith("--heads=")), None)

    agent = TradingAgent(is_testnet=True)
    if not agent.connect():
        print("连接失败")
        return 1

    sz_dec = agent._hl.get_sz_decimals(COIN)
    print(f"[init] {COIN} szDecimals={sz_dec}")

    hydra = HydraLive(agent, heads=arg_heads or NUM_HEADS, head_cap=CAPITAL_PER_HEAD)

    acct = agent.get_account()
    equity = acct.total_usd if acct else 0
    print(f"[init] 账户权益: ${equity:.2f}")
    print(f"[init] 子策略: {hydra.heads_cfg}  |  每头上限: ${hydra.head_cap}")
    print(f"[init] 马丁: {hydra.max_layers}层 x{MARTINGALE_FACTOR}  |  止盈 {PROFIT_TARGET*100}% / 止损 {HARD_STOP*100}%")
    print(f"[init] 模式: {'监控(不下单)' if no_trade else '实盘交易'}")
    print(f"{'='*60}")

    tick_count = 0

    # 初始 — 开满所有头（合并成一笔，省 API）
    mids = agent.get_all_mids()
    price = float(mids.get(COIN, 0))
    if not no_trade and price > 0:
        total_sz = 0.0
        for _ in range(hydra.heads_cfg):
            h = hydra.spawn(price)
            if h:
                total_sz += h.layers[0][0]
        total_sz = round(total_sz, sz_dec)
        if total_sz > 0:
            r = agent.market_buy(COIN, total_sz)
            if r.success:
                _record_vol(total_sz * price)
                print(f"  INIT {hydra.heads_cfg} heads, {total_sz:.4f} {COIN} @ ${price:.1f}")
            else:
                print(f"  INIT FAIL: {r.error}")
                # 全败了，清空
                hydra.active.clear()
        # 初始下单后冷却，避免风控拦
        time.sleep(15)

    try:
        while tick_count < MAX_TICKS:
            try:
                tick_count += 1
                now = datetime.now().strftime("%H:%M:%S")

                # 配额检查
                if not _quota_ok():
                    _quota["skipped"] += 1
                    print(f"  [{now}] T{tick_count} SKIP (quota)")
                    time.sleep(CHECK_INTERVAL)
                    continue

                _record_api(3)
                acct = agent.get_account()
                equity = acct.total_usd if acct else 0
                mids = agent.get_all_mids()
                price = float(mids.get(COIN, 0))
                if not price:
                    time.sleep(CHECK_INTERVAL)
                    continue

                # ── 拉取实际持仓 ──
                pos = None
                for p in (acct.positions if acct else []):
                    if p.coin == COIN and abs(p.size) > 0.0001:
                        pos = p
                        break
                actual_pos = pos.size if pos else 0

                # ── Tick Hydra ──
                events = hydra.tick(price)
                target_pos = hydra.target_position()

                # ── 校准仓位 ──
                delta = target_pos - actual_pos
                # 去掉噪音（最小交易量以下忽略）
                if abs(delta) > 0.001 and not no_trade:
                    delta = round(delta, sz_dec)
                    if abs(delta) > 0:
                        if delta > 0:
                            r = agent.market_buy(COIN, abs(delta))
                        else:
                            r = agent.market_sell(COIN, abs(delta))
                        if r.success:
                            _record_vol(abs(delta) * price)
                        else:
                            events.append(f"ORDER FAIL: {r.error}")

                # ── 输出 ──
                line = f"  [{now}] T{tick_count} {COIN} ${price:.1f} eq=${equity:.2f} "
                line += f"pos={actual_pos:.4f} target={target_pos:.4f}"
                if events:
                    line += " | " + " ".join(events)
                line += " | " + hydra.stats(price)
                print(line)

                # ── 止损边界检查 ──
                # 如果整体亏损超过总资金 10%，全部平仓
                if target_pos > 0 and price < hydra.avg_entry() * 0.9:
                    print("  !! 整体亏损超 10%，紧急平仓 !!")
                    if not no_trade:
                        agent.close_position(COIN)
                    hydra.active.clear()
                    _record_api(1)

            except Exception as tick_err:
                print(f"  [ERR] T{tick_count}: {tick_err}")

            time.sleep(CHECK_INTERVAL)

    except KeyboardInterrupt:
        print("\n\n停止中...")

    print(f"\n{'='*60}")
    print(f"  Stopped — {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    print(f"  Ticks: {tick_count}  |  Skipped: {_quota['skipped']}")
    print(f"  Heads: {len(hydra.history)}")
    won = sum(1 for h in hydra.history if h.status == "WON")
    dead = sum(1 for h in hydra.history if h.status == "DEAD")
    total = won + dead
    print(f"  Won: {won}  Dead: {dead}  WR: {won/total*100:.1f}%" if total > 0 else "  No trades")
    total_pnl = sum(h.total_sz * (0) for h in hydra.history)  # placeholder

    # TradeMemory 复盘摘要
    print(f"\n{'─' * 40}")
    s = hydra.memory.stats(since_days=9999)
    print(f"  [TradeMemory] 全部历史: {s.total_trades}笔 WR={s.win_rate}% PnL=${s.total_pnl:+.2f}")
    print(f"  [TradeMemory] 均笔: ${s.avg_pnl:+.2f}  最佳: ${s.best_trade:+.2f}  最差: ${s.worst_trade:+.2f}")
    hydra.memory.weekly_review()

    print(f"{'='*60}")
    return 0


if __name__ == "__main__":
    exit(main())
